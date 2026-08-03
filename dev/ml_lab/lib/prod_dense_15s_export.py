"""Read-only production DB dense 15s export for ML Lab datasets."""

from __future__ import annotations

import csv
from decimal import Decimal
import hashlib
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

import pandas as pd

from dev.ml_lab.lib.artifacts import write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    RAW_POOL_MEMBERSHIP_TABLE,
    RAW_POOL_METADATA_TABLE,
    RAW_POOL_TIMESERIES_TABLE,
    RAW_WINDOWS_GRID_TABLE,
    build_producer_manifest,
    ensure_path_absent,
    load_dataset_spec_file,
    utc_now_iso,
    write_json_file,
    write_parquet_dataframe,
)
from dev.ml_lab.lib.fingerprints import (
    SemanticFingerprintInput,
    normalize_semantic_payload,
    semantic_fingerprint,
)
from dev.ml_lab.lib.manifests import DatasetExportManifest
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    SCRIPTS_ROOT,
    dataset_export_manifest_path,
    dataset_export_membership_oracle_copy_path,
    dataset_export_path,
    dataset_export_source_provenance_path,
    dataset_export_table_file_path,
    dataset_export_table_partition_path,
    repo_relative_path,
    repo_root_for_ml_lab_root,
)
from dev.ml_lab.lib.specs.datasets import DatasetSpec, ProdDbDense15sSourceBundleSpec

FIFTEEN_SECONDS = pd.Timedelta(seconds=15)
DEFAULT_STATEMENT_TIMEOUT = "30s"
DEFAULT_STATE_LOOKBACK_HOURS = 24

WINDOW_ACTIVITY_COLUMNS = (
    "pool_address",
    "window_start",
    "window_end",
    "swap_count",
    "unique_traders",
    "volume_usd",
    "buy_volume_usd",
    "sell_volume_usd",
    "closing_price",
    "volume_window_present",
    "swap_count_source",
    "unique_traders_source",
    "volume_usd_source",
)
POOL_TIMESERIES_ACTIVITY_RENAMES = {
    "tx_count_15s": "pt_tx_count_15s_snapshot",
    "unique_traders_15s": "pt_unique_traders_15s_snapshot",
    "volume_15s_usd": "pt_volume_15s_usd_snapshot",
    "buy_volume_15s_usd": "pt_buy_volume_15s_usd_snapshot",
    "sell_volume_15s_usd": "pt_sell_volume_15s_usd_snapshot",
    "new_traders_15s": "pt_new_traders_15s_snapshot",
}


class ProdDense15sExportError(ValueError):
    """Raised when a prod dense 15s export cannot complete safely."""


class ProdDense15sDataSource(Protocol):
    """Data source contract for a read-only prod dense 15s export."""

    def load_pool_metadata(self, pool_addresses: list[str]) -> pd.DataFrame:
        """Return pool metadata rows for the requested pool addresses."""

    def load_volume_windows(
        self,
        pool_addresses: list[str],
        *,
        start_ts: datetime,
        end_ts: datetime,
    ) -> pd.DataFrame:
        """Return sparse 15s volume-window rows for the requested interval."""

    def load_pool_timeseries(
        self,
        pool_addresses: list[str],
        *,
        start_ts: datetime,
        end_ts: datetime,
        state_lookback_hours: int,
    ) -> pd.DataFrame:
        """Return state snapshots needed for as-of dense-grid materialization."""

    def close(self) -> None:
        """Release any source resources."""


@dataclass(frozen=True)
class ProdDense15sExportSummary:
    """Summary of one prod dense 15s export or dry run."""

    dataset_id: str
    export_id: str
    row_counts: dict[str, int]
    source_data_fingerprint: str
    artifact_fingerprint: str | None
    dry_run: bool


class PsycopgProdDense15sDataSource:
    """Read production dense 15s source tables through one read-only psycopg2 connection."""

    def __init__(self, connection: Any, *, statement_timeout: str) -> None:
        """Initialize the read-only data source.

        Args:
            connection: Open psycopg2 connection.
            statement_timeout: PostgreSQL statement timeout, for example `30s`.
        """

        self._connection = connection
        with self._connection.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = %s", (statement_timeout,))

    @classmethod
    def from_app_config(
        cls,
        *,
        statement_timeout: str = DEFAULT_STATEMENT_TIMEOUT,
    ) -> "PsycopgProdDense15sDataSource":
        """Open the configured Helios database as a read-only prod export source."""

        import psycopg2

        from helios.config import AppConfig

        cfg = AppConfig()
        connection = psycopg2.connect(
            cfg.DATABASE_URL,
            application_name="ml_lab_prod_dense_15s_export",
        )
        connection.set_session(readonly=True, autocommit=False)
        return cls(connection, statement_timeout=statement_timeout)

    def _query(self, query: str, params: tuple[object, ...]) -> pd.DataFrame:
        """Execute one read-only query and return a dataframe."""

        import psycopg2.extras

        with self._connection.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        ) as cursor:
            cursor.execute(query, params)
            rows = [dict(row) for row in cursor.fetchall()]
        return pd.DataFrame(rows)

    def load_pool_metadata(self, pool_addresses: list[str]) -> pd.DataFrame:
        """Return pool metadata rows for the requested pool addresses."""

        return self._query(
            """
            SELECT
              pool_address,
              program_id,
              token1_address,
              token1_account,
              token2_address,
              token2_account,
              main_token_mint,
              settlement_mint,
              base_mint,
              quote_mint,
              created_time,
              status,
              status_changed_at,
              potentially_established,
              creator,
              created_at,
              updated_at,
              last_collection_ts
            FROM pools
            WHERE pool_address = ANY(%s)
            ORDER BY pool_address
            """,
            (pool_addresses,),
        )

    def load_volume_windows(
        self,
        pool_addresses: list[str],
        *,
        start_ts: datetime,
        end_ts: datetime,
    ) -> pd.DataFrame:
        """Return sparse 15s volume-window rows for the requested interval."""

        return self._query(
            """
            SELECT
              pool_id AS pool_address,
              window_start,
              window_end,
              swap_count,
              unique_traders,
              volume_usd,
              buy_volume_usd,
              sell_volume_usd,
              closing_price
            FROM volume_windows_15s
            WHERE pool_id = ANY(%s)
              AND window_start >= %s
              AND window_start < %s
            ORDER BY pool_id, window_start
            """,
            (pool_addresses, start_ts, end_ts),
        )

    def load_pool_timeseries(
        self,
        pool_addresses: list[str],
        *,
        start_ts: datetime,
        end_ts: datetime,
        state_lookback_hours: int,
    ) -> pd.DataFrame:
        """Return state snapshots needed for as-of dense-grid materialization."""

        lookback_start = start_ts - timedelta(hours=state_lookback_hours)
        return self._query(
            """
            SELECT
              pool_address,
              timestamp,
              token1_price_vs_token2,
              token2_price_vs_token1,
              liquidity_usd,
              volume_24h,
              transaction_count_24h,
              lifecycle_stage,
              created_at,
              slot,
              tx_count_15s,
              unique_traders_15s,
              base_reserve_raw,
              quote_reserve_raw,
              collection_method,
              volume_15s_usd,
              buy_volume_15s_usd,
              sell_volume_15s_usd,
              unique_traders_24h,
              new_traders_15s
            FROM pool_timeseries
            WHERE pool_address = ANY(%s)
              AND timestamp >= %s
              AND timestamp <= %s
            ORDER BY pool_address, timestamp
            """,
            (pool_addresses, lookback_start, end_ts),
        )

    def close(self) -> None:
        """Roll back and close the read-only connection."""

        self._connection.rollback()
        self._connection.close()


def parse_utc_timestamp(value: str) -> datetime:
    """Parse one timestamp argument as timezone-aware UTC."""

    normalized = value.replace("Z", "+00:00")
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def load_pool_list(path: Path) -> list[str]:
    """Load a pool-address list from CSV or one-address-per-line text."""

    with path.open(newline="", encoding="utf-8") as handle:
        sample = handle.read(4096)
        handle.seek(0)
        first_line = sample.splitlines()[0] if sample.splitlines() else ""
        has_csv_header = "pool_address" in first_line.split(",")
        if has_csv_header:
            dict_reader = csv.DictReader(handle)
            pool_addresses = [
                row["pool_address"].strip()
                for row in dict_reader
                if row.get("pool_address", "").strip()
            ]
        else:
            row_reader = csv.reader(handle)
            pool_addresses = [
                row[0].strip()
                for row in row_reader
                if row and row[0].strip() and row[0].strip() != "pool_address"
            ]

    deduped: list[str] = []
    seen: set[str] = set()
    for pool_address in pool_addresses:
        if pool_address in seen:
            continue
        seen.add(pool_address)
        deduped.append(pool_address)
    if not deduped:
        raise ProdDense15sExportError(f"pool list is empty: {path}")
    return deduped


def validate_time_range(start_ts: datetime, end_ts: datetime) -> None:
    """Validate that one export interval is a non-empty aligned 15s range."""

    if end_ts <= start_ts:
        raise ProdDense15sExportError("end_ts must be later than start_ts")
    for label, timestamp in (("start_ts", start_ts), ("end_ts", end_ts)):
        if timestamp.second % 15 != 0 or timestamp.microsecond != 0:
            raise ProdDense15sExportError(f"{label} must be aligned to a 15s boundary")


def _empty_frame(columns: tuple[str, ...] | list[str]) -> pd.DataFrame:
    """Return an empty dataframe with stable columns."""

    return pd.DataFrame(columns=list(columns))


def _stringify_decimal_object_columns(frame: pd.DataFrame) -> pd.DataFrame:
    """Serialize Decimal object columns as exact strings before parquet writes."""

    normalized = frame.copy()
    for column_name in normalized.select_dtypes(include=["object"]).columns:
        series = normalized[column_name]
        if not series.map(lambda value: isinstance(value, Decimal)).any():
            continue
        normalized[column_name] = series.map(
            lambda value: str(value) if isinstance(value, Decimal) else value
        )
    return normalized


def _normalize_volume_windows(frame: pd.DataFrame) -> pd.DataFrame:
    """Normalize sparse volume-window rows from the prod DB source."""

    if frame.empty:
        return _empty_frame(
            [
                "pool_address",
                "window_start",
                "window_end",
                "swap_count",
                "unique_traders",
                "volume_usd",
                "buy_volume_usd",
                "sell_volume_usd",
                "closing_price",
            ]
        )
    normalized = frame.copy()
    if "pool_id" in normalized.columns and "pool_address" not in normalized.columns:
        normalized = normalized.rename(columns={"pool_id": "pool_address"})
    normalized["pool_address"] = normalized["pool_address"].astype(str)
    normalized["window_start"] = pd.to_datetime(
        normalized["window_start"],
        utc=True,
    )
    normalized["window_end"] = pd.to_datetime(normalized["window_end"], utc=True)
    return normalized


def _normalize_pool_timeseries(frame: pd.DataFrame) -> pd.DataFrame:
    """Normalize pool-timeseries rows and quarantine 15s snapshot activity fields."""

    if frame.empty:
        return _empty_frame(["pool_address", "timestamp"])
    normalized = frame.copy()
    normalized["pool_address"] = normalized["pool_address"].astype(str)
    normalized["timestamp"] = pd.to_datetime(normalized["timestamp"], utc=True)
    normalized = normalized.rename(
        columns={
            source: target
            for source, target in POOL_TIMESERIES_ACTIVITY_RENAMES.items()
            if source in normalized.columns
        }
    )
    normalized = _stringify_decimal_object_columns(normalized)
    return normalized.sort_values(["pool_address", "timestamp"]).reset_index(drop=True)


def _normalize_pool_metadata(
    frame: pd.DataFrame,
    *,
    pool_addresses: list[str],
) -> pd.DataFrame:
    """Normalize and validate pool metadata for a prod export."""

    if "pool_address" not in frame.columns:
        raise ProdDense15sExportError("pool metadata query is missing pool_address")
    normalized = frame.copy()
    normalized["pool_address"] = normalized["pool_address"].astype(str)
    missing = sorted(set(pool_addresses) - set(normalized["pool_address"].tolist()))
    if missing:
        raise ProdDense15sExportError(
            "pool metadata missing requested pools: " + ", ".join(missing[:5])
        )
    return normalized.sort_values("pool_address").reset_index(drop=True)


def _dense_window_template(
    pool_address: str,
    *,
    start_ts: datetime,
    end_ts: datetime,
) -> pd.DataFrame:
    """Return one pool's dense 15s window template."""

    starts = pd.date_range(
        start=start_ts,
        end=end_ts - timedelta(seconds=15),
        freq="15s",
        tz="UTC",
    )
    if starts.empty:
        raise ProdDense15sExportError("time range produced no 15s windows")
    return pd.DataFrame(
        {
            "pool_address": pool_address,
            "window_start": starts,
            "window_end": starts + FIFTEEN_SECONDS,
        }
    )


def _build_windows_for_pool(
    pool_address: str,
    volume_windows: pd.DataFrame,
    *,
    start_ts: datetime,
    end_ts: datetime,
) -> pd.DataFrame:
    """Build one pool's dense closed-window activity table."""

    template = _dense_window_template(pool_address, start_ts=start_ts, end_ts=end_ts)
    pool_windows = volume_windows.loc[
        volume_windows["pool_address"] == pool_address
    ].copy()
    if pool_windows.empty:
        merged = template
    else:
        merged = template.merge(
            pool_windows.drop(columns=["window_end"]),
            how="left",
            on=["pool_address", "window_start"],
        )

    for column_name in (
        "swap_count",
        "unique_traders",
        "volume_usd",
        "buy_volume_usd",
        "sell_volume_usd",
    ):
        if column_name not in merged.columns:
            merged[column_name] = pd.NA
    merged["volume_window_present"] = merged["swap_count"].notna()
    for column_name in ("swap_count", "unique_traders"):
        merged[column_name] = (
            pd.to_numeric(merged[column_name], errors="coerce")
            .fillna(0)
            .astype("int64")
        )
    for column_name in ("volume_usd", "buy_volume_usd", "sell_volume_usd"):
        merged[column_name] = pd.to_numeric(
            merged[column_name],
            errors="coerce",
        ).fillna(0.0)

    for column_name, source_name in (
        ("swap_count_source", "volume_windows_15s.swap_count"),
        ("unique_traders_source", "volume_windows_15s.unique_traders"),
        ("volume_usd_source", "volume_windows_15s.volume_usd"),
    ):
        merged[column_name] = [
            source_name if present else "default_zero"
            for present in merged["volume_window_present"].tolist()
        ]

    for column_name in WINDOW_ACTIVITY_COLUMNS:
        if column_name not in merged.columns:
            merged[column_name] = pd.NA
    return merged.loc[:, list(WINDOW_ACTIVITY_COLUMNS)].sort_values(
        ["window_start", "window_end"]
    )


def _frame_fingerprint(logical_id: str, frame: pd.DataFrame) -> bytes:
    """Return deterministic bytes for one dataframe in a source-data fingerprint."""

    ordered = frame.sort_index(axis=1)
    payload = ordered.to_csv(index=False, na_rep="")
    return f"{logical_id}\0{payload}\0".encode("utf-8")


def _artifact_fingerprint(
    dataset_spec: DatasetSpec,
    *,
    export_id: str,
    start_ts: datetime,
    end_ts: datetime,
    state_lookback_hours: int,
    source_data_fingerprint: str,
    producer_code_fingerprint: str,
) -> str:
    """Return the semantic artifact fingerprint for one prod export."""

    return semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(
                dataset_spec.normalized_payload()
            ),
            execution_parameters={
                "export_id": export_id,
                "source_bundle_kind": dataset_spec.source_bundle.kind,
                "start_ts": start_ts.isoformat(),
                "end_ts": end_ts.isoformat(),
                "state_lookback_hours": state_lookback_hours,
                "source_data_fingerprint": source_data_fingerprint,
            },
            producer_code_fingerprint=producer_code_fingerprint,
        )
    )


def export_prod_dense_15s(
    dataset_spec: DatasetSpec,
    *,
    export_id: str | None,
    pool_list_path: Path,
    start_ts: datetime,
    end_ts: datetime,
    source: ProdDense15sDataSource,
    dry_run: bool = False,
    statement_timeout: str = DEFAULT_STATEMENT_TIMEOUT,
    state_lookback_hours: int = DEFAULT_STATE_LOOKBACK_HOURS,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> ProdDense15sExportSummary:
    """Export a prod DB dense 15s dataset using closed-window activity semantics."""

    if not isinstance(dataset_spec.source_bundle, ProdDbDense15sSourceBundleSpec):
        raise ProdDense15sExportError(
            "export_prod_dense_15s requires source_bundle.kind='prod_db_dense_15s_v1'"
        )
    chosen_export_id = export_id or dataset_spec.default_export_id
    if chosen_export_id not in dataset_spec.export_ids:
        raise ProdDense15sExportError(
            f"export_id '{chosen_export_id}' is not declared on dataset '{dataset_spec.dataset_id}'"
        )
    validate_time_range(start_ts, end_ts)
    pool_addresses = load_pool_list(pool_list_path)

    export_root = dataset_export_path(
        dataset_spec.dataset_id,
        chosen_export_id,
        ml_lab_root=ml_lab_root,
    )
    if not dry_run:
        ensure_path_absent(export_root)

    pool_metadata = _normalize_pool_metadata(
        source.load_pool_metadata(pool_addresses),
        pool_addresses=pool_addresses,
    )
    volume_windows = _normalize_volume_windows(
        source.load_volume_windows(pool_addresses, start_ts=start_ts, end_ts=end_ts)
    )
    pool_timeseries = _normalize_pool_timeseries(
        source.load_pool_timeseries(
            pool_addresses,
            start_ts=start_ts,
            end_ts=end_ts,
            state_lookback_hours=state_lookback_hours,
        )
    )
    membership_frame = pd.DataFrame({"pool_address": pool_addresses})

    windows_by_pool: dict[str, pd.DataFrame] = {
        pool_address: _build_windows_for_pool(
            pool_address,
            volume_windows,
            start_ts=start_ts,
            end_ts=end_ts,
        )
        for pool_address in pool_addresses
    }
    timeseries_by_pool: dict[str, pd.DataFrame] = {
        pool_address: pool_timeseries.loc[
            pool_timeseries["pool_address"] == pool_address
        ].copy()
        for pool_address in pool_addresses
    }

    row_counts = {
        RAW_POOL_MEMBERSHIP_TABLE: int(len(membership_frame)),
        RAW_POOL_METADATA_TABLE: int(len(pool_metadata)),
        RAW_WINDOWS_GRID_TABLE: sum(
            int(len(frame)) for frame in windows_by_pool.values()
        ),
        RAW_POOL_TIMESERIES_TABLE: sum(
            int(len(frame)) for frame in timeseries_by_pool.values()
        ),
    }

    hasher = hashlib.sha256()
    hasher.update(_frame_fingerprint(RAW_POOL_MEMBERSHIP_TABLE, membership_frame))
    hasher.update(_frame_fingerprint(RAW_POOL_METADATA_TABLE, pool_metadata))
    for pool_address in pool_addresses:
        hasher.update(
            _frame_fingerprint(
                f"{RAW_WINDOWS_GRID_TABLE}/{pool_address}",
                windows_by_pool[pool_address],
            )
        )
        hasher.update(
            _frame_fingerprint(
                f"{RAW_POOL_TIMESERIES_TABLE}/{pool_address}",
                timeseries_by_pool[pool_address],
            )
        )
    source_data_fingerprint = hasher.hexdigest()

    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=SCRIPTS_ROOT / "export_prod_dense_15s.py",
        producer_module_paths=(
            Path(__file__),
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "bootstrap_common.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "paths.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "manifests.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "artifacts.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "fingerprints.py",
        ),
        repo_root=repo_root,
    )
    artifact_fingerprint = _artifact_fingerprint(
        dataset_spec,
        export_id=chosen_export_id,
        start_ts=start_ts,
        end_ts=end_ts,
        state_lookback_hours=state_lookback_hours,
        source_data_fingerprint=source_data_fingerprint,
        producer_code_fingerprint=producer.producer_code_fingerprint,
    )

    if dry_run:
        return ProdDense15sExportSummary(
            dataset_id=dataset_spec.dataset_id,
            export_id=chosen_export_id,
            row_counts=row_counts,
            source_data_fingerprint=source_data_fingerprint,
            artifact_fingerprint=artifact_fingerprint,
            dry_run=True,
        )

    export_root.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(
        pool_list_path,
        dataset_export_membership_oracle_copy_path(
            dataset_spec.dataset_id,
            chosen_export_id,
            ml_lab_root=ml_lab_root,
        ),
    )
    write_parquet_dataframe(
        membership_frame,
        dataset_export_table_file_path(
            dataset_spec.dataset_id,
            chosen_export_id,
            "raw",
            RAW_POOL_MEMBERSHIP_TABLE,
            ml_lab_root=ml_lab_root,
        ),
    )
    write_parquet_dataframe(
        pool_metadata,
        dataset_export_table_file_path(
            dataset_spec.dataset_id,
            chosen_export_id,
            "raw",
            RAW_POOL_METADATA_TABLE,
            ml_lab_root=ml_lab_root,
        ),
    )
    for pool_address in pool_addresses:
        write_parquet_dataframe(
            windows_by_pool[pool_address],
            dataset_export_table_partition_path(
                dataset_spec.dataset_id,
                chosen_export_id,
                "raw",
                RAW_WINDOWS_GRID_TABLE,
                pool_address,
                ml_lab_root=ml_lab_root,
            ),
        )
        write_parquet_dataframe(
            timeseries_by_pool[pool_address],
            dataset_export_table_partition_path(
                dataset_spec.dataset_id,
                chosen_export_id,
                "raw",
                RAW_POOL_TIMESERIES_TABLE,
                pool_address,
                ml_lab_root=ml_lab_root,
            ),
        )

    source_provenance: dict[str, object] = {
        "source_bundle_kind": dataset_spec.source_bundle.kind,
        "closed_window_source": dataset_spec.source_bundle.closed_window_source,
        "state_source": dataset_spec.source_bundle.state_source,
        "state_join_policy": dataset_spec.source_bundle.state_join_policy,
        "membership_oracle_source_path": repo_relative_path(
            pool_list_path.resolve(),
            repo_root=repo_root,
        ),
        "start_ts": start_ts.isoformat(),
        "end_ts": end_ts.isoformat(),
        "state_lookback_hours": state_lookback_hours,
        "statement_timeout": statement_timeout,
        "pool_count": len(pool_addresses),
        "source_data_fingerprint": source_data_fingerprint,
        "canonical_activity_columns": {
            "swap_count_15s": "volume_windows_15s.swap_count",
            "unique_traders_15s": "volume_windows_15s.unique_traders",
            "volume_15s_usd": "volume_windows_15s.volume_usd",
            "buy_volume_15s_usd": "volume_windows_15s.buy_volume_usd",
            "sell_volume_15s_usd": "volume_windows_15s.sell_volume_usd",
        },
        "snapshot_activity_columns_renamed": dict(POOL_TIMESERIES_ACTIVITY_RENAMES),
    }
    write_json_file(
        dataset_export_source_provenance_path(
            dataset_spec.dataset_id,
            chosen_export_id,
            ml_lab_root=ml_lab_root,
        ),
        source_provenance,
    )

    manifest = DatasetExportManifest(
        dataset_id=dataset_spec.dataset_id,
        export_id=chosen_export_id,
        membership_oracle_path=repo_relative_path(
            dataset_export_membership_oracle_copy_path(
                dataset_spec.dataset_id,
                chosen_export_id,
                ml_lab_root=ml_lab_root,
            ),
            repo_root=repo_root_for_ml_lab_root(ml_lab_root),
        ),
        row_counts=row_counts,
        source_table_names=(
            RAW_POOL_MEMBERSHIP_TABLE,
            RAW_POOL_METADATA_TABLE,
            RAW_WINDOWS_GRID_TABLE,
            RAW_POOL_TIMESERIES_TABLE,
        ),
        source_provenance=source_provenance,
        extracted_at_utc=utc_now_iso(),
        artifact_fingerprint=artifact_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    write_manifest(
        manifest,
        dataset_export_manifest_path(
            dataset_spec.dataset_id,
            chosen_export_id,
            ml_lab_root=ml_lab_root,
        ),
    )
    return ProdDense15sExportSummary(
        dataset_id=dataset_spec.dataset_id,
        export_id=chosen_export_id,
        row_counts=row_counts,
        source_data_fingerprint=source_data_fingerprint,
        artifact_fingerprint=artifact_fingerprint,
        dry_run=False,
    )


def export_prod_dense_15s_from_spec_file(
    dataset_spec_path: Path,
    *,
    export_id: str | None,
    pool_list_path: Path,
    start_ts: datetime,
    end_ts: datetime,
    source: ProdDense15sDataSource,
    dry_run: bool = False,
    statement_timeout: str = DEFAULT_STATEMENT_TIMEOUT,
    state_lookback_hours: int = DEFAULT_STATE_LOOKBACK_HOURS,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> ProdDense15sExportSummary:
    """Load a dataset spec and export one prod dense 15s dataset."""

    dataset_spec = load_dataset_spec_file(dataset_spec_path)
    return export_prod_dense_15s(
        dataset_spec,
        export_id=export_id,
        pool_list_path=pool_list_path,
        start_ts=start_ts,
        end_ts=end_ts,
        source=source,
        dry_run=dry_run,
        statement_timeout=statement_timeout,
        state_lookback_hours=state_lookback_hours,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
