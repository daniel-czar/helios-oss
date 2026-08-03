"""Fresh PumpSwap Pull A-D data-readiness helpers."""

from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence, TypeVar, cast

import pandas as pd

from dev.ml_lab.lib.artifacts import read_manifest
from dev.ml_lab.lib.bootstrap_common import (
    RAW_POOL_MEMBERSHIP_TABLE,
    RAW_POOL_METADATA_TABLE,
    ensure_path_absent,
    load_dataset_spec_file,
    read_parquet,
    utc_now_iso,
    write_json_file,
    write_parquet_dataframe,
)
from dev.ml_lab.lib.dense_activity_contract import check_dense_activity_contract
from dev.ml_lab.lib.label_sources import (
    file_sha256,
    import_label_source_from_spec_file,
)
from dev.ml_lab.lib.manifests import (
    DatasetExportManifest,
    LabelSourceManifest,
    TargetMatrixManifest,
)
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    SCRIPTS_ROOT,
    dataset_export_table_file_path,
    dataset_path,
    label_source_data_path,
    label_source_manifest_path,
    repo_relative_path,
    target_matrix_data_path,
    target_matrix_manifest_path,
)
from dev.ml_lab.lib.prod_dense_15s_export import (
    DEFAULT_STATE_LOOKBACK_HOURS,
    DEFAULT_STATEMENT_TIMEOUT,
    PsycopgProdDense15sDataSource,
    export_prod_dense_15s,
)
from dev.ml_lab.lib.representations import materialize_dense_grid
from dev.ml_lab.lib.targets import materialize_target_matrix_from_recipe_file
from helios.constants import PUMPSWAP_AMM_PROGRAM_DEFAULT

ManifestT = TypeVar("ManifestT")
DATASET_ID = "fresh_pumpswap_pull_ad_v1"
POPULATION_VIEW_ID = "fresh_pumpswap_pull_ad_population_v1"
WINNER_DISCRIMINATOR_VIEW_ID = "fresh_pumpswap_winner_discriminator_v1"
LABEL_SOURCE_ID = "fresh_pumpswap_organic_manipulated_stripped_v1"
TARGET_MATRIX_ID = "r_realizable_60s_v1"
REPRESENTATION_ID = "dense_grid_15s_v1"
POPULATION_WINDOW_ID = "exact_pull_a_d"
WINNER_CUTOFF = 3.78069219681134
WINNER_DISCRIMINATOR_R_FLOOR = 3.49
NEAR_WINNER_CUTOFF = 3.5
HARD_LOSER_CUTOFF = 2.5
MEDIUM_LOSER_CUTOFF = 1.5
TARGET_HORIZON_BUFFER = timedelta(minutes=60)
PULL_AD_START = datetime(2026, 4, 24, 0, 0, 0, tzinfo=timezone.utc)
PULL_AD_END = datetime(2026, 5, 1, 17, 19, 7, tzinfo=timezone.utc)
POPULATION_BUCKETS: tuple[str, ...] = (
    "organic_winner",
    "manipulated_winner",
    "near_winner_unlabeled",
    "hard_loser",
    "medium_loser",
    "easy_loser",
    "organic_labeled_below_winner_cutoff",
    "manipulated_labeled_below_winner_cutoff",
    "unclear_labeled",
)
WINNER_DISCRIMINATOR_LABELS: tuple[str, str] = ("organic", "manipulated")
# Hand-curated cohort exclusions live in the private data layer next to the
# dataset they qualify (absent file == no explicit exclusions). Keeping the
# addresses out of source keeps address->label linkage inside the data layer.
WINNER_DISCRIMINATOR_EXCLUSIONS_RELPATH = (
    Path("datasets")
    / "fresh_pumpswap_pull_ad_v1"
    / "cohorts"
    / "winner_discriminator_excluded_pools.txt"
)


def load_winner_discriminator_exclusions(ml_lab_root: Path) -> tuple[str, ...]:
    """Load explicitly excluded pool addresses from the private data layer.

    Returns an empty tuple when the exclusion file is absent (e.g. in
    distributions that withhold the data layer).
    """

    path = ml_lab_root / WINNER_DISCRIMINATOR_EXCLUSIONS_RELPATH
    if not path.exists():
        return ()
    return tuple(
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    )


LABELED_BELOW_ORIGINAL_WINNER_BUCKETS: tuple[str, str] = (
    "organic_labeled_below_winner_cutoff",
    "manipulated_labeled_below_winner_cutoff",
)


class FreshPumpSwapPullAdError(ValueError):
    """Raised when the Pull A-D data-readiness lane cannot complete safely."""


@dataclass(frozen=True)
class PullAdChunk:
    """One export chunk for the exact Pull A-D population."""

    export_id: str
    population_start_ts: datetime
    population_end_ts: datetime

    @property
    def export_start_ts(self) -> datetime:
        """Return the export start timestamp for source-table reads."""

        return _floor_to_15s(self.population_start_ts)

    @property
    def export_end_ts(self) -> datetime:
        """Return the aligned export end timestamp including target horizon."""

        return _ceil_to_15s(self.population_end_ts + TARGET_HORIZON_BUFFER)


PULL_AD_CHUNKS: tuple[PullAdChunk, ...] = (
    PullAdChunk(
        export_id="pull_ad_20260424",
        population_start_ts=datetime(2026, 4, 24, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 4, 25, 0, 0, 0, tzinfo=timezone.utc),
    ),
    PullAdChunk(
        export_id="pull_ad_20260425",
        population_start_ts=datetime(2026, 4, 25, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 4, 26, 0, 0, 0, tzinfo=timezone.utc),
    ),
    PullAdChunk(
        export_id="pull_ad_20260426",
        population_start_ts=datetime(2026, 4, 26, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 4, 27, 0, 0, 0, tzinfo=timezone.utc),
    ),
    PullAdChunk(
        export_id="pull_ad_20260427",
        population_start_ts=datetime(2026, 4, 27, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 4, 28, 0, 0, 0, tzinfo=timezone.utc),
    ),
    PullAdChunk(
        export_id="pull_ad_20260428",
        population_start_ts=datetime(2026, 4, 28, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 4, 29, 0, 0, 0, tzinfo=timezone.utc),
    ),
    PullAdChunk(
        export_id="pull_ad_20260429",
        population_start_ts=datetime(2026, 4, 29, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 4, 30, 0, 0, 0, tzinfo=timezone.utc),
    ),
    PullAdChunk(
        export_id="pull_ad_20260430",
        population_start_ts=datetime(2026, 4, 30, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 1, 0, 0, 0, tzinfo=timezone.utc),
    ),
    PullAdChunk(
        export_id="pull_ad_20260501_partial",
        population_start_ts=datetime(2026, 5, 1, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=PULL_AD_END,
    ),
)


def _utc_iso(timestamp: datetime) -> str:
    """Return a stable UTC ISO string."""

    return timestamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_utc_iso(value: str) -> datetime:
    """Parse a UTC ISO string from a manifest."""

    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _floor_to_15s(timestamp: datetime) -> datetime:
    """Floor one timestamp to a canonical 15-second boundary."""

    utc_timestamp = timestamp.astimezone(timezone.utc)
    seconds = utc_timestamp.second - (utc_timestamp.second % 15)
    return utc_timestamp.replace(second=seconds, microsecond=0)


def _ceil_to_15s(timestamp: datetime) -> datetime:
    """Ceil one timestamp to a canonical 15-second boundary."""

    floored = _floor_to_15s(timestamp)
    if floored == timestamp.astimezone(timezone.utc).replace(microsecond=0):
        return floored
    return floored + timedelta(seconds=15)


def population_input_root(*, ml_lab_root: Path = ML_LAB_ROOT) -> Path:
    """Return the Pull A-D population-input artifact root."""

    return (
        dataset_path(DATASET_ID, ml_lab_root=ml_lab_root)
        / "population_inputs"
        / (POPULATION_VIEW_ID)
    )


def chunk_pool_lists_root(*, ml_lab_root: Path = ML_LAB_ROOT) -> Path:
    """Return the directory containing chunk pool-list CSVs."""

    return population_input_root(ml_lab_root=ml_lab_root) / "chunk_pool_lists"


def chunk_pool_list_path(export_id: str, *, ml_lab_root: Path = ML_LAB_ROOT) -> Path:
    """Return the pool-list CSV path for one chunk export."""

    return chunk_pool_lists_root(ml_lab_root=ml_lab_root) / f"{export_id}.csv"


def chunk_membership_audit_path(
    export_id: str,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> Path:
    """Return the membership audit CSV path for one chunk export."""

    return (
        population_input_root(ml_lab_root=ml_lab_root)
        / "chunk_membership_audit"
        / f"{export_id}.csv"
    )


def chunk_manifest_path(*, ml_lab_root: Path = ML_LAB_ROOT) -> Path:
    """Return the Pull A-D chunk manifest path."""

    return population_input_root(ml_lab_root=ml_lab_root) / "chunk_manifest.json"


def population_view_root(*, ml_lab_root: Path = ML_LAB_ROOT) -> Path:
    """Return the unioned research population view root."""

    return (
        dataset_path(DATASET_ID, ml_lab_root=ml_lab_root)
        / "research_views"
        / (POPULATION_VIEW_ID)
    )


def population_view_data_path(*, ml_lab_root: Path = ML_LAB_ROOT) -> Path:
    """Return the unioned research population parquet path."""

    return population_view_root(ml_lab_root=ml_lab_root) / "data" / "population.parquet"


def population_view_manifest_path(*, ml_lab_root: Path = ML_LAB_ROOT) -> Path:
    """Return the unioned research population manifest path."""

    return population_view_root(ml_lab_root=ml_lab_root) / "manifest.json"


def population_view_summary_path(*, ml_lab_root: Path = ML_LAB_ROOT) -> Path:
    """Return the unioned research population summary path."""

    return population_view_root(ml_lab_root=ml_lab_root) / "summary.json"


def winner_discriminator_view_root(*, ml_lab_root: Path = ML_LAB_ROOT) -> Path:
    """Return the winner-only discriminator cohort artifact root."""

    return (
        dataset_path(DATASET_ID, ml_lab_root=ml_lab_root)
        / "research_views"
        / WINNER_DISCRIMINATOR_VIEW_ID
    )


def winner_discriminator_data_path(*, ml_lab_root: Path = ML_LAB_ROOT) -> Path:
    """Return the winner-only discriminator cohort parquet path."""

    return (
        winner_discriminator_view_root(ml_lab_root=ml_lab_root)
        / "data"
        / "cohort.parquet"
    )


def winner_discriminator_manifest_path(*, ml_lab_root: Path = ML_LAB_ROOT) -> Path:
    """Return the winner-only discriminator cohort manifest path."""

    return winner_discriminator_view_root(ml_lab_root=ml_lab_root) / "manifest.json"


def winner_discriminator_summary_path(*, ml_lab_root: Path = ML_LAB_ROOT) -> Path:
    """Return the winner-only discriminator cohort summary path."""

    return winner_discriminator_view_root(ml_lab_root=ml_lab_root) / "summary.json"


def winner_discriminator_diagnostics_root(
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> Path:
    """Return the winner-only discriminator diagnostics directory."""

    return winner_discriminator_view_root(ml_lab_root=ml_lab_root) / "diagnostics"


def _query_chunk_membership(
    connection: Any,
    chunk: PullAdChunk,
) -> list[dict[str, object]]:
    """Read one chunk's PumpSwap pool membership from prod DB."""

    import psycopg2.extras

    with connection.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cursor:
        cursor.execute(
            """
            SELECT pool_address, created_time
            FROM pools
            WHERE program_id = %s
              AND created_time >= %s
              AND created_time < %s
            ORDER BY pool_address
            """,
            (
                PUMPSWAP_AMM_PROGRAM_DEFAULT,
                chunk.population_start_ts,
                chunk.population_end_ts,
            ),
        )
        return [dict(row) for row in cursor.fetchall()]


def _write_pool_list(path: Path, pool_addresses: Sequence[str]) -> None:
    """Write one pool-list CSV for the prod dense exporter."""

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["pool_address"])
        for pool_address in pool_addresses:
            writer.writerow([pool_address])


def _write_membership_audit(path: Path, rows: Sequence[dict[str, object]]) -> None:
    """Write chunk membership rows with creation timestamps for audit."""

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["pool_address", "created_time"])
        writer.writeheader()
        for row in rows:
            created_time = cast(datetime, row["created_time"])
            writer.writerow(
                {
                    "pool_address": str(row["pool_address"]),
                    "created_time": _utc_iso(created_time),
                }
            )


def prepare_pull_ad_pool_lists(
    *,
    statement_timeout: str = DEFAULT_STATEMENT_TIMEOUT,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    """Create exact Pull A-D chunk pool lists from the configured prod DB."""

    import psycopg2

    from helios.config import AppConfig

    manifest_path = chunk_manifest_path(ml_lab_root=ml_lab_root)
    ensure_path_absent(manifest_path)

    cfg = AppConfig()
    connection = psycopg2.connect(
        cfg.DATABASE_URL,
        application_name="ml_lab_fresh_pumpswap_pull_ad_prepare",
    )
    connection.set_session(readonly=True, autocommit=False)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = %s", (statement_timeout,))

        chunks_payload: list[dict[str, object]] = []
        all_pool_addresses: list[str] = []
        for chunk in PULL_AD_CHUNKS:
            rows = _query_chunk_membership(connection, chunk)
            pool_addresses = [str(row["pool_address"]) for row in rows]
            if len(pool_addresses) != len(set(pool_addresses)):
                raise FreshPumpSwapPullAdError(
                    f"chunk '{chunk.export_id}' contains duplicate pool addresses"
                )
            pool_list_path = chunk_pool_list_path(
                chunk.export_id,
                ml_lab_root=ml_lab_root,
            )
            audit_path = chunk_membership_audit_path(
                chunk.export_id,
                ml_lab_root=ml_lab_root,
            )
            _write_pool_list(pool_list_path, pool_addresses)
            _write_membership_audit(audit_path, rows)
            all_pool_addresses.extend(pool_addresses)
            created_times = [cast(datetime, row["created_time"]) for row in rows]
            chunks_payload.append(
                {
                    "export_id": chunk.export_id,
                    "population_start_ts": _utc_iso(chunk.population_start_ts),
                    "population_end_ts": _utc_iso(chunk.population_end_ts),
                    "export_start_ts": _utc_iso(chunk.export_start_ts),
                    "export_end_ts": _utc_iso(chunk.export_end_ts),
                    "pool_count": len(pool_addresses),
                    "created_time_min": (
                        _utc_iso(min(created_times)) if created_times else None
                    ),
                    "created_time_max": (
                        _utc_iso(max(created_times)) if created_times else None
                    ),
                    "pool_list_path": repo_relative_path(
                        pool_list_path.resolve(),
                        repo_root=repo_root,
                    ),
                    "pool_list_sha256": file_sha256(pool_list_path),
                    "membership_audit_path": repo_relative_path(
                        audit_path.resolve(),
                        repo_root=repo_root,
                    ),
                    "membership_audit_sha256": file_sha256(audit_path),
                }
            )
        duplicate_addresses = _duplicates(all_pool_addresses)
        if duplicate_addresses:
            raise FreshPumpSwapPullAdError(
                "duplicate pool addresses across Pull A-D chunks: "
                + ", ".join(duplicate_addresses[:10])
            )
        manifest: dict[str, object] = {
            "schema_version": "v1",
            "dataset_id": DATASET_ID,
            "population_view_id": POPULATION_VIEW_ID,
            "population_window_id": POPULATION_WINDOW_ID,
            "program_id": PUMPSWAP_AMM_PROGRAM_DEFAULT,
            "population_start_ts": _utc_iso(PULL_AD_START),
            "population_end_ts": _utc_iso(PULL_AD_END),
            "target_horizon_buffer_seconds": int(TARGET_HORIZON_BUFFER.total_seconds()),
            "statement_timeout": statement_timeout,
            "chunk_count": len(chunks_payload),
            "pool_count": len(all_pool_addresses),
            "chunks": chunks_payload,
            "produced_at_utc": utc_now_iso(),
        }
        write_json_file(manifest_path, manifest)
        connection.rollback()
        return manifest
    finally:
        connection.close()


def _duplicates(values: Iterable[str]) -> list[str]:
    """Return sorted duplicate values."""

    seen: set[str] = set()
    duplicated: set[str] = set()
    for value in values:
        if value in seen:
            duplicated.add(value)
        seen.add(value)
    return sorted(duplicated)


def _load_chunk_manifest(*, ml_lab_root: Path) -> dict[str, object]:
    """Load and validate the prepared Pull A-D chunk manifest."""

    path = chunk_manifest_path(ml_lab_root=ml_lab_root)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise FreshPumpSwapPullAdError(f"{path}: expected JSON object")
    if payload.get("dataset_id") != DATASET_ID:
        raise FreshPumpSwapPullAdError(f"{path}: unexpected dataset_id")
    if payload.get("population_view_id") != POPULATION_VIEW_ID:
        raise FreshPumpSwapPullAdError(f"{path}: unexpected population_view_id")
    raw_chunks = payload.get("chunks")
    if not isinstance(raw_chunks, list) or not raw_chunks:
        raise FreshPumpSwapPullAdError(f"{path}: chunks must be a non-empty list")
    return payload


def _require_manifest_type(
    manifest: object,
    expected_type: type[ManifestT],
    path: Path,
) -> ManifestT:
    """Validate one typed manifest instance."""

    if not isinstance(manifest, expected_type):
        raise FreshPumpSwapPullAdError(
            f"{path}: expected {expected_type.__name__}, got {type(manifest).__name__}"
        )
    return manifest


def _read_dataset_export_manifest(
    export_id: str,
    *,
    ml_lab_root: Path,
) -> DatasetExportManifest:
    """Read one chunk export manifest."""

    path = population_export_manifest_path(export_id, ml_lab_root=ml_lab_root)
    return _require_manifest_type(read_manifest(path), DatasetExportManifest, path)


def population_export_manifest_path(
    export_id: str,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> Path:
    """Return one chunk export manifest path."""

    return (
        dataset_path(DATASET_ID, ml_lab_root=ml_lab_root)
        / "exports"
        / export_id
        / ("manifest.json")
    )


def _read_target_manifest(
    export_id: str,
    *,
    ml_lab_root: Path,
) -> TargetMatrixManifest:
    """Read one chunk target-matrix manifest."""

    path = target_matrix_manifest_path(
        DATASET_ID,
        export_id,
        TARGET_MATRIX_ID,
        ml_lab_root=ml_lab_root,
    )
    return _require_manifest_type(read_manifest(path), TargetMatrixManifest, path)


def _read_label_source_manifest(
    export_id: str,
    *,
    ml_lab_root: Path,
) -> LabelSourceManifest:
    """Read one chunk label-source manifest."""

    path = label_source_manifest_path(
        DATASET_ID,
        export_id,
        LABEL_SOURCE_ID,
        ml_lab_root=ml_lab_root,
    )
    return _require_manifest_type(read_manifest(path), LabelSourceManifest, path)


def _validate_unique_pool_addresses(frame: pd.DataFrame, *, context: str) -> None:
    """Fail when a dataframe is not one row per pool address."""

    if "pool_address" not in frame.columns:
        raise FreshPumpSwapPullAdError(f"{context} is missing pool_address")
    if frame["pool_address"].isna().any():
        raise FreshPumpSwapPullAdError(f"{context} has null pool_address rows")
    if frame["pool_address"].astype(str).duplicated(keep=False).any():
        duplicates = sorted(
            frame.loc[
                frame["pool_address"].astype(str).duplicated(keep=False),
                "pool_address",
            ]
            .astype(str)
            .unique()
            .tolist()
        )
        raise FreshPumpSwapPullAdError(
            f"{context} has duplicate pool_address rows: {duplicates[:10]}"
        )


def _bucket_row(label: object, r_value: object) -> str:
    """Assign one population bucket."""

    normalized_label = str(label).strip().lower() if pd.notna(label) else ""
    r_numeric = pd.to_numeric(pd.Series([r_value]), errors="coerce").iloc[0]
    has_r = pd.notna(r_numeric)
    r_float = float(r_numeric) if has_r else float("nan")

    if normalized_label == "organic":
        if has_r and r_float >= WINNER_CUTOFF:
            return "organic_winner"
        return "organic_labeled_below_winner_cutoff"
    if normalized_label == "manipulated":
        if has_r and r_float >= WINNER_CUTOFF:
            return "manipulated_winner"
        return "manipulated_labeled_below_winner_cutoff"
    if normalized_label == "unclear":
        return "unclear_labeled"
    if has_r and r_float >= NEAR_WINNER_CUTOFF:
        return "near_winner_unlabeled"
    if has_r and r_float >= HARD_LOSER_CUTOFF:
        return "hard_loser"
    if has_r and r_float >= MEDIUM_LOSER_CUTOFF:
        return "medium_loser"
    return "easy_loser"


def _frame_fingerprint(frame: pd.DataFrame) -> str:
    """Return a deterministic fingerprint for the final population frame."""

    payload = frame.sort_values("pool_address").to_csv(index=False, na_rep="")
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _read_chunk_frame(
    chunk_payload: dict[str, object],
    *,
    expected_recipe_parameters: dict[str, object] | None,
    expected_label_data_fingerprint: str | None,
    ml_lab_root: Path,
) -> tuple[pd.DataFrame, dict[str, object], str, dict[str, object]]:
    """Read and validate one chunk's materialized artifacts."""

    export_id = str(chunk_payload["export_id"])
    declared_pool_count = int(cast(int, chunk_payload["pool_count"]))
    export_manifest = _read_dataset_export_manifest(export_id, ml_lab_root=ml_lab_root)
    target_manifest = _read_target_manifest(export_id, ml_lab_root=ml_lab_root)
    label_manifest = _read_label_source_manifest(export_id, ml_lab_root=ml_lab_root)

    if target_manifest.target_recipe_id != TARGET_MATRIX_ID:
        raise FreshPumpSwapPullAdError(
            f"{export_id}: unexpected target recipe {target_manifest.target_recipe_id}"
        )
    if target_manifest.recipe_parameters != (
        expected_recipe_parameters or target_manifest.recipe_parameters
    ):
        raise FreshPumpSwapPullAdError(
            f"{export_id}: r_realizable_60s_v1 recipe parameters drifted"
        )
    if label_manifest.data_fingerprint != (
        expected_label_data_fingerprint or label_manifest.data_fingerprint
    ):
        raise FreshPumpSwapPullAdError(
            f"{export_id}: imported label-source data fingerprint drifted"
        )

    membership = read_parquet(
        dataset_export_table_file_path(
            DATASET_ID,
            export_id,
            "raw",
            RAW_POOL_MEMBERSHIP_TABLE,
            ml_lab_root=ml_lab_root,
        )
    )
    metadata = read_parquet(
        dataset_export_table_file_path(
            DATASET_ID,
            export_id,
            "raw",
            RAW_POOL_METADATA_TABLE,
            ml_lab_root=ml_lab_root,
        )
    )
    target = read_parquet(
        target_matrix_data_path(
            DATASET_ID,
            export_id,
            TARGET_MATRIX_ID,
            ml_lab_root=ml_lab_root,
        )
    )
    labels = read_parquet(
        label_source_data_path(
            DATASET_ID,
            export_id,
            LABEL_SOURCE_ID,
            ml_lab_root=ml_lab_root,
        )
    )

    for frame, context in (
        (membership, f"{export_id} membership"),
        (metadata, f"{export_id} metadata"),
        (target, f"{export_id} target"),
        (labels, f"{export_id} label source"),
    ):
        _validate_unique_pool_addresses(frame, context=context)

    if len(membership) != declared_pool_count:
        raise FreshPumpSwapPullAdError(
            f"{export_id}: membership row count {len(membership)} does not match "
            f"chunk manifest pool_count {declared_pool_count}"
        )
    if target_manifest.membership_pool_count != declared_pool_count:
        raise FreshPumpSwapPullAdError(
            f"{export_id}: target membership count does not match chunk pool_count"
        )

    frame = (
        membership.loc[:, ["pool_address"]]
        .merge(
            metadata.loc[:, ["pool_address", "created_time"]],
            on="pool_address",
            how="left",
            validate="one_to_one",
        )
        .merge(
            target.loc[:, ["pool_address", "r_realizable_60s_at_2min"]],
            on="pool_address",
            how="left",
            validate="one_to_one",
        )
        .merge(
            labels.loc[
                :,
                [
                    "pool_address",
                    "label_pool_date",
                    "organic_manipulated_label",
                    "organic_manipulated_comment",
                ],
            ],
            on="pool_address",
            how="left",
            validate="one_to_one",
        )
    )

    frame["created_time"] = pd.to_datetime(
        frame["created_time"],
        utc=True,
        format="mixed",
    )
    start_ts = _parse_utc_iso(str(chunk_payload["population_start_ts"]))
    end_ts = _parse_utc_iso(str(chunk_payload["population_end_ts"]))
    out_of_window = (frame["created_time"] < start_ts) | (
        frame["created_time"] >= end_ts
    )
    if bool(out_of_window.any()):
        raise FreshPumpSwapPullAdError(
            f"{export_id}: metadata created_time rows fall outside chunk window"
        )

    frame["population_window_id"] = POPULATION_WINDOW_ID
    frame["chunk_export_id"] = export_id
    frame["chunk_start_ts"] = _utc_iso(start_ts)
    frame["chunk_end_ts"] = _utc_iso(end_ts)
    frame["population_bucket"] = [
        _bucket_row(label, r_value)
        for label, r_value in zip(
            frame["organic_manipulated_label"],
            frame["r_realizable_60s_at_2min"],
            strict=True,
        )
    ]
    frame["created_time"] = frame["created_time"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    frame = frame.loc[
        :,
        [
            "pool_address",
            "created_time",
            "population_window_id",
            "chunk_export_id",
            "chunk_start_ts",
            "chunk_end_ts",
            "r_realizable_60s_at_2min",
            "organic_manipulated_label",
            "organic_manipulated_comment",
            "label_pool_date",
            "population_bucket",
        ],
    ]

    upstream = {
        "dataset_export": export_manifest.artifact_fingerprint,
        "target_matrix": target_manifest.artifact_fingerprint,
        "label_source": label_manifest.artifact_fingerprint,
    }
    chunk_summary: dict[str, object] = {
        "export_id": export_id,
        "pool_count": declared_pool_count,
        "target_all_null_row_count": target_manifest.all_null_row_count,
        "target_all_null_reason_counts": target_manifest.all_null_reason_counts,
        "label_source_row_count": label_manifest.row_count,
        "label_source_unmatched_row_count": label_manifest.unmatched_row_count,
        "label_source_matched_row_count": (
            label_manifest.row_count - label_manifest.unmatched_row_count
        ),
    }
    return (
        frame,
        target_manifest.recipe_parameters,
        label_manifest.data_fingerprint,
        {"upstream": upstream, "summary": chunk_summary},
    )


def materialize_fresh_pumpswap_population_view(
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    """Union chunked Pull A-D artifacts into one research population view."""

    manifest_payload = _load_chunk_manifest(ml_lab_root=ml_lab_root)
    view_root = population_view_root(ml_lab_root=ml_lab_root)
    ensure_path_absent(view_root)

    chunk_frames: list[pd.DataFrame] = []
    chunk_summaries: list[dict[str, object]] = []
    upstream_fingerprints: dict[str, str] = {}
    recipe_parameters: dict[str, object] | None = None
    label_data_fingerprint: str | None = None
    for raw_chunk in cast(list[object], manifest_payload["chunks"]):
        if not isinstance(raw_chunk, dict):
            raise FreshPumpSwapPullAdError("chunk manifest rows must be objects")
        chunk_payload = cast(dict[str, object], raw_chunk)
        frame, recipe_parameters, label_data_fingerprint, chunk_info = (
            _read_chunk_frame(
                chunk_payload,
                expected_recipe_parameters=recipe_parameters,
                expected_label_data_fingerprint=label_data_fingerprint,
                ml_lab_root=ml_lab_root,
            )
        )
        chunk_frames.append(frame)
        chunk_summaries.append(cast(dict[str, object], chunk_info["summary"]))
        for key, value in cast(dict[str, str], chunk_info["upstream"]).items():
            upstream_fingerprints[f"{chunk_payload['export_id']}:{key}"] = value

    population = pd.concat(chunk_frames, ignore_index=True)
    _validate_unique_pool_addresses(population, context=POPULATION_VIEW_ID)
    raw_pool_count = manifest_payload.get("pool_count")
    if not isinstance(raw_pool_count, int):
        raise FreshPumpSwapPullAdError("chunk manifest pool_count must be an integer")
    expected_row_count = raw_pool_count
    if len(population) != expected_row_count:
        raise FreshPumpSwapPullAdError(
            f"population row_count {len(population)} does not match chunk manifest "
            f"pool_count {expected_row_count}"
        )

    population = population.sort_values("created_time").reset_index(drop=True)
    artifact_fingerprint = _frame_fingerprint(population)
    label_counts = _value_counts(population["organic_manipulated_label"])
    bucket_counts = _bucket_value_counts(population["population_bucket"])

    view_root.mkdir(parents=True, exist_ok=False)
    write_parquet_dataframe(
        population, population_view_data_path(ml_lab_root=ml_lab_root)
    )

    summary = {
        "row_count": int(len(population)),
        "label_counts": label_counts,
        "bucket_counts": bucket_counts,
        "chunk_summaries": chunk_summaries,
    }
    manifest = {
        "schema_version": "v1",
        "artifact_kind": "research_population_view",
        "dataset_id": DATASET_ID,
        "population_view_id": POPULATION_VIEW_ID,
        "population_window_id": POPULATION_WINDOW_ID,
        "program_id": PUMPSWAP_AMM_PROGRAM_DEFAULT,
        "target_matrix_id": TARGET_MATRIX_ID,
        "target_recipe_parameters": recipe_parameters or {},
        "label_source_id": LABEL_SOURCE_ID,
        "label_source_data_fingerprint": label_data_fingerprint,
        "winner_cutoff": WINNER_CUTOFF,
        "bucket_policy": {
            "near_winner_cutoff": NEAR_WINNER_CUTOFF,
            "hard_loser_cutoff": HARD_LOSER_CUTOFF,
            "medium_loser_cutoff": MEDIUM_LOSER_CUTOFF,
        },
        "row_count": int(len(population)),
        "label_counts": label_counts,
        "bucket_counts": bucket_counts,
        "output_columns": list(population.columns),
        "data_path": repo_relative_path(
            population_view_data_path(ml_lab_root=ml_lab_root).resolve(),
            repo_root=repo_root,
        ),
        "chunk_manifest_path": repo_relative_path(
            chunk_manifest_path(ml_lab_root=ml_lab_root).resolve(),
            repo_root=repo_root,
        ),
        "chunk_summaries": chunk_summaries,
        "upstream_fingerprints": upstream_fingerprints,
        "artifact_fingerprint": artifact_fingerprint,
        "producer": {
            "entrypoint_path": repo_relative_path(
                (SCRIPTS_ROOT / "materialize_fresh_pumpswap_population.py").resolve(),
                repo_root=repo_root,
            ),
            "producer_code_fingerprint": hashlib.sha256(
                Path(__file__).read_bytes()
            ).hexdigest(),
        },
        "produced_at_utc": utc_now_iso(),
    }
    write_json_file(population_view_manifest_path(ml_lab_root=ml_lab_root), manifest)
    write_json_file(population_view_summary_path(ml_lab_root=ml_lab_root), summary)
    return manifest


def materialize_fresh_pumpswap_winner_discriminator_cohort(
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    """Materialize the first winner-only organic-vs-manipulated cohort.

    This is an experiment/sample-selection view only. It does not alter
    `r_realizable_60s_v1` or the full-population bucket policy.
    """

    source_path = population_view_data_path(ml_lab_root=ml_lab_root)
    if not source_path.exists():
        raise FileNotFoundError(f"missing source population view: {source_path}")

    output_root = winner_discriminator_view_root(ml_lab_root=ml_lab_root)
    ensure_path_absent(output_root)

    population = read_parquet(source_path)
    required_columns = {
        "pool_address",
        "created_time",
        "population_window_id",
        "chunk_export_id",
        "r_realizable_60s_at_2min",
        "organic_manipulated_label",
        "organic_manipulated_comment",
        "label_pool_date",
        "population_bucket",
    }
    missing_columns = sorted(required_columns - set(population.columns))
    if missing_columns:
        raise FreshPumpSwapPullAdError(
            f"source population is missing required columns: {missing_columns}"
        )

    population = population.copy()
    population["r_realizable_60s_at_2min"] = pd.to_numeric(
        population["r_realizable_60s_at_2min"],
        errors="coerce",
    )
    normalized_label = (
        population["organic_manipulated_label"]
        .fillna("")
        .astype(str)
        .str.strip()
        .str.lower()
    )
    eligible_label = normalized_label.isin(WINNER_DISCRIMINATOR_LABELS)
    has_target = population["r_realizable_60s_at_2min"].notna()
    meets_floor = population["r_realizable_60s_at_2min"] >= WINNER_DISCRIMINATOR_R_FLOOR
    included_mask = eligible_label & has_target & meets_floor

    excluded_pool_addresses = load_winner_discriminator_exclusions(ml_lab_root)
    explicitly_excluded = population["pool_address"].isin(excluded_pool_addresses)
    if bool((included_mask & explicitly_excluded).any()):
        offenders = sorted(
            population.loc[included_mask & explicitly_excluded, "pool_address"]
        )
        raise FreshPumpSwapPullAdError(
            f"explicitly excluded null-target pool(s) were included: {offenders}"
        )

    cohort = population.loc[included_mask].copy()
    cohort["winner_discriminator_selection_rule_id"] = WINNER_DISCRIMINATOR_VIEW_ID
    cohort["winner_discriminator_r_floor"] = WINNER_DISCRIMINATOR_R_FLOOR
    cohort["winner_discriminator_class"] = normalized_label.loc[
        included_mask
    ].to_numpy()
    cohort["winner_discriminator_binary_label"] = (
        cohort["winner_discriminator_class"].eq("organic").astype(int)
    )

    included_null_target_count = int(cohort["r_realizable_60s_at_2min"].isna().sum())
    included_unlabeled_count = int(
        (~cohort["winner_discriminator_class"].isin(WINNER_DISCRIMINATOR_LABELS)).sum()
    )
    if included_null_target_count:
        raise FreshPumpSwapPullAdError("winner cohort includes null target rows")
    if included_unlabeled_count:
        raise FreshPumpSwapPullAdError("winner cohort includes unlabeled rows")

    cohort = cohort.sort_values(
        ["winner_discriminator_class", "r_realizable_60s_at_2min", "pool_address"],
        ascending=[True, False, True],
    ).reset_index(drop=True)
    cohort = cohort.loc[
        :,
        [
            "pool_address",
            "created_time",
            "population_window_id",
            "chunk_export_id",
            "r_realizable_60s_at_2min",
            "organic_manipulated_label",
            "organic_manipulated_comment",
            "label_pool_date",
            "population_bucket",
            "winner_discriminator_selection_rule_id",
            "winner_discriminator_r_floor",
            "winner_discriminator_class",
            "winner_discriminator_binary_label",
        ],
    ]

    labeled_below_original = population["population_bucket"].isin(
        LABELED_BELOW_ORIGINAL_WINNER_BUCKETS
    )
    included_labeled_below = population.loc[
        labeled_below_original & included_mask,
        [
            "pool_address",
            "organic_manipulated_label",
            "r_realizable_60s_at_2min",
            "population_bucket",
        ],
    ].sort_values(["organic_manipulated_label", "r_realizable_60s_at_2min"])
    excluded_labeled_below = population.loc[
        labeled_below_original & ~included_mask,
        [
            "pool_address",
            "organic_manipulated_label",
            "r_realizable_60s_at_2min",
            "population_bucket",
        ],
    ].sort_values(
        ["organic_manipulated_label", "r_realizable_60s_at_2min"],
        na_position="last",
    )

    diagnostics_root = winner_discriminator_diagnostics_root(ml_lab_root=ml_lab_root)
    diagnostics_root.mkdir(parents=True, exist_ok=False)
    included_labeled_below_path = (
        diagnostics_root / "included_labeled_below_original_cutoff.csv"
    )
    excluded_labeled_below_path = (
        diagnostics_root / "excluded_labeled_below_original_cutoff.csv"
    )
    included_labeled_below.to_csv(included_labeled_below_path, index=False)
    excluded_labeled_below.to_csv(excluded_labeled_below_path, index=False)

    output_root.mkdir(parents=True, exist_ok=True)
    write_parquet_dataframe(
        cohort,
        winner_discriminator_data_path(ml_lab_root=ml_lab_root),
    )
    artifact_fingerprint = _frame_fingerprint(cohort)
    label_counts = _value_counts(cohort["winner_discriminator_class"])

    source_manifest = json.loads(
        population_view_manifest_path(ml_lab_root=ml_lab_root).read_text(
            encoding="utf-8"
        )
    )
    summary = {
        "source_row_count": int(len(population)),
        "included_row_count": int(len(cohort)),
        "included_label_counts": label_counts,
        "included_null_target_count": included_null_target_count,
        "included_unlabeled_count": included_unlabeled_count,
        "included_unclear_count": int(
            cohort["organic_manipulated_label"]
            .fillna("")
            .astype(str)
            .eq("unclear")
            .sum()
        ),
        "excluded_labeled_below_practical_floor_count": int(
            (eligible_label & has_target & ~meets_floor).sum()
        ),
        "excluded_null_target_labeled_count": int((eligible_label & ~has_target).sum()),
        "excluded_unlabeled_count": int((~eligible_label).sum()),
        "included_labeled_below_original_cutoff_count": int(
            len(included_labeled_below)
        ),
        "excluded_labeled_below_original_cutoff_count": int(
            len(excluded_labeled_below)
        ),
    }
    manifest = {
        "schema_version": "v1",
        "artifact_kind": "winner_only_discriminator_cohort",
        "dataset_id": DATASET_ID,
        "source_population_view_id": POPULATION_VIEW_ID,
        "cohort_view_id": WINNER_DISCRIMINATOR_VIEW_ID,
        "target_field": "r_realizable_60s_at_2min",
        "target_matrix_id": TARGET_MATRIX_ID,
        "r_realizable_60s_v1_semantics_changed": False,
        "original_labeling_winner_cutoff": WINNER_CUTOFF,
        "practical_winner_floor": WINNER_DISCRIMINATOR_R_FLOOR,
        "class_definition": {
            "positive_class": "organic",
            "negative_class": "manipulated",
            "source_field": "organic_manipulated_label",
            "binary_label_field": "winner_discriminator_binary_label",
            "does_not_use_population_bucket_as_class_definition": True,
        },
        "inclusion_policy": {
            "organic_manipulated_label": list(WINNER_DISCRIMINATOR_LABELS),
            "target_must_be_non_null": True,
            "target_floor_inclusive": WINNER_DISCRIMINATOR_R_FLOOR,
        },
        "exclusion_policy": {
            "exclude_null_target_rows": True,
            "exclude_unclear_labels": True,
            "exclude_unlabeled_rows": True,
            "exclude_labeled_rows_below_practical_floor": True,
            "explicitly_excluded_pool_addresses": sorted(excluded_pool_addresses),
        },
        "summary": summary,
        "output_columns": list(cohort.columns),
        "data_path": repo_relative_path(
            winner_discriminator_data_path(ml_lab_root=ml_lab_root).resolve(),
            repo_root=repo_root,
        ),
        "diagnostics": {
            "included_labeled_below_original_cutoff_path": repo_relative_path(
                included_labeled_below_path.resolve(),
                repo_root=repo_root,
            ),
            "excluded_labeled_below_original_cutoff_path": repo_relative_path(
                excluded_labeled_below_path.resolve(),
                repo_root=repo_root,
            ),
        },
        "source_population_artifact_fingerprint": source_manifest.get(
            "artifact_fingerprint"
        ),
        "artifact_fingerprint": artifact_fingerprint,
        "produced_at_utc": utc_now_iso(),
    }

    write_json_file(
        winner_discriminator_manifest_path(ml_lab_root=ml_lab_root), manifest
    )
    write_json_file(winner_discriminator_summary_path(ml_lab_root=ml_lab_root), summary)
    return manifest


def _value_counts(series: pd.Series) -> dict[str, int]:
    """Return stable value counts with unlabeled null handling."""

    counts = (
        series.fillna("unlabeled")
        .astype(str)
        .replace({"": "unlabeled"})
        .value_counts(dropna=False)
        .sort_index()
    )
    return {str(key): int(value) for key, value in counts.items()}


def _bucket_value_counts(series: pd.Series) -> dict[str, int]:
    """Return bucket counts with zero-count expected buckets included."""

    counts = _value_counts(series)
    for bucket in POPULATION_BUCKETS:
        counts.setdefault(bucket, 0)
    return dict(sorted(counts.items()))


def run_pull_ad_data_readiness(
    *,
    dataset_spec_path: Path,
    label_source_spec_path: Path,
    target_recipe_path: Path,
    statement_timeout: str = DEFAULT_STATEMENT_TIMEOUT,
    state_lookback_hours: int = DEFAULT_STATE_LOOKBACK_HOURS,
    reuse_existing_pool_lists: bool = False,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    """Run the full data-readiness ladder and stop before training."""

    if reuse_existing_pool_lists:
        chunk_manifest = _load_chunk_manifest(ml_lab_root=ml_lab_root)
    else:
        chunk_manifest = prepare_pull_ad_pool_lists(
            statement_timeout=statement_timeout,
            ml_lab_root=ml_lab_root,
            repo_root=repo_root,
        )
    dataset_spec = load_dataset_spec_file(dataset_spec_path)
    if dataset_spec.dataset_id != DATASET_ID:
        raise FreshPumpSwapPullAdError(
            f"dataset spec must describe {DATASET_ID}, got {dataset_spec.dataset_id}"
        )

    validation_outputs: list[dict[str, object]] = []
    for raw_chunk in cast(list[object], chunk_manifest["chunks"]):
        chunk_payload = cast(dict[str, object], raw_chunk)
        export_id = str(chunk_payload["export_id"])
        pool_list_path = repo_root / str(chunk_payload["pool_list_path"])
        source = PsycopgProdDense15sDataSource.from_app_config(
            statement_timeout=statement_timeout
        )
        try:
            export_summary = export_prod_dense_15s(
                dataset_spec,
                export_id=export_id,
                pool_list_path=pool_list_path,
                start_ts=_parse_utc_iso(str(chunk_payload["export_start_ts"])),
                end_ts=_parse_utc_iso(str(chunk_payload["export_end_ts"])),
                source=source,
                statement_timeout=statement_timeout,
                state_lookback_hours=state_lookback_hours,
                ml_lab_root=ml_lab_root,
                repo_root=repo_root,
            )
        finally:
            source.close()

        pre_validation = check_dense_activity_contract(
            dataset_spec,
            dataset_id=DATASET_ID,
            export_id=export_id,
            ml_lab_root=ml_lab_root,
        )
        materialize_dense_grid(
            dataset_spec,
            dataset_id=DATASET_ID,
            export_id=export_id,
            representation_id=REPRESENTATION_ID,
            ml_lab_root=ml_lab_root,
            repo_root=repo_root,
        )
        post_validation = check_dense_activity_contract(
            dataset_spec,
            dataset_id=DATASET_ID,
            export_id=export_id,
            representation_id=REPRESENTATION_ID,
            ml_lab_root=ml_lab_root,
        )
        target_manifest = materialize_target_matrix_from_recipe_file(
            target_recipe_path,
            dataset_id=DATASET_ID,
            export_id=export_id,
            ml_lab_root=ml_lab_root,
            repo_root=repo_root,
        )
        label_manifest = import_label_source_from_spec_file(
            label_source_spec_path,
            export_id=export_id,
            ml_lab_root=ml_lab_root,
            repo_root=repo_root,
        )
        validation_outputs.append(
            {
                "export_id": export_id,
                "export_row_counts": export_summary.row_counts,
                "pre_dense_activity_contract": pre_validation.__dict__,
                "post_dense_activity_contract": post_validation.__dict__,
                "target_row_count": target_manifest.row_count,
                "target_all_null_row_count": target_manifest.all_null_row_count,
                "target_all_null_reason_counts": (
                    target_manifest.all_null_reason_counts
                ),
                "label_source_row_count": label_manifest.row_count,
                "label_source_unmatched_row_count": label_manifest.unmatched_row_count,
            }
        )

    population_manifest = materialize_fresh_pumpswap_population_view(
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
    return {
        "chunk_manifest": chunk_manifest,
        "validation_outputs": validation_outputs,
        "population_manifest": population_manifest,
    }
