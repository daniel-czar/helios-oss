"""Generic standalone prod-dense Pull helpers for ML Lab datasets."""

from __future__ import annotations

import csv
import importlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType
from typing import Callable, Mapping, Protocol, Sequence, cast

from dev.ml_lab.lib.bootstrap_common import (
    ensure_path_absent,
    load_dataset_spec_file,
    utc_now_iso,
    write_json_file,
)
from dev.ml_lab.lib.dense_activity_contract import check_dense_activity_contract
from dev.ml_lab.lib.label_sources import file_sha256
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    dataset_export_manifest_path,
    dataset_path,
    representation_manifest_path,
    repo_relative_path,
    target_matrix_manifest_path,
)
from dev.ml_lab.lib.prod_dense_15s_export import (
    DEFAULT_STATE_LOOKBACK_HOURS,
    DEFAULT_STATEMENT_TIMEOUT,
    PsycopgProdDense15sDataSource,
    export_prod_dense_15s,
)
from dev.ml_lab.lib.representations import materialize_dense_grid
from dev.ml_lab.lib.specs.loaders import load_yaml_file
from dev.ml_lab.lib.specs.targets import TargetRecipeSpec
from dev.ml_lab.lib.targets import materialize_target_matrix_from_recipe_file
from helios.constants import PUMPSWAP_AMM_PROGRAM_DEFAULT

REPRESENTATION_ID = "dense_grid_15s_v1"
SOURCE_BUNDLE_KIND = "prod_db_dense_15s_v1"
TARGET_HORIZON_BUFFER = timedelta(minutes=60)


class DensePullError(ValueError):
    """Raised when a standalone dense Pull cannot complete safely."""


class DensePullChunkLike(Protocol):
    """Minimal chunk contract shared by Pull A-D and later standalone Pulls."""

    export_id: str
    population_start_ts: datetime
    population_end_ts: datetime

    @property
    def export_start_ts(self) -> datetime:
        """Return the export start timestamp."""

    @property
    def export_end_ts(self) -> datetime:
        """Return the export end timestamp."""


@dataclass(frozen=True)
class DensePullChunk:
    """One export chunk for a standalone prod-dense Pull."""

    export_id: str
    population_start_ts: datetime
    population_end_ts: datetime

    @property
    def export_start_ts(self) -> datetime:
        """Return the export start timestamp for source-table reads."""

        return floor_to_15s(self.population_start_ts)

    @property
    def export_end_ts(self) -> datetime:
        """Return the aligned export end timestamp including target horizon."""

        return ceil_to_15s(self.population_end_ts + TARGET_HORIZON_BUFFER)


@dataclass(frozen=True)
class DensePullConfig:
    """Config loaded from one per-Pull module."""

    module_name: str
    dataset_id: str
    population_view_id: str
    population_window_id: str
    program_id: str
    chunks: tuple[DensePullChunkLike, ...]
    target_horizon_buffer: timedelta
    representation_id: str = REPRESENTATION_ID
    source_bundle_kind: str = SOURCE_BUNDLE_KIND


MembershipRowsByExportId = Mapping[str, Sequence[Mapping[str, object]]]
MembershipLoader = Callable[
    [DensePullConfig, DensePullChunkLike], Sequence[Mapping[str, object]]
]


def utc_iso(timestamp: datetime) -> str:
    """Return a stable UTC ISO string."""

    return timestamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_utc_iso(value: str) -> datetime:
    """Parse one UTC ISO timestamp."""

    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def floor_to_15s(timestamp: datetime) -> datetime:
    """Floor one timestamp to a canonical 15-second boundary."""

    utc_timestamp = timestamp.astimezone(timezone.utc)
    seconds = utc_timestamp.second - (utc_timestamp.second % 15)
    return utc_timestamp.replace(second=seconds, microsecond=0)


def ceil_to_15s(timestamp: datetime) -> datetime:
    """Ceil one timestamp to a canonical 15-second boundary."""

    floored = floor_to_15s(timestamp)
    if floored == timestamp.astimezone(timezone.utc).replace(microsecond=0):
        return floored
    return floored + timedelta(seconds=15)


def load_dense_pull_config(
    chunks_module_name: str,
    *,
    dataset_id: str | None = None,
    population_view_id: str | None = None,
) -> DensePullConfig:
    """Load and validate one per-Pull config module."""

    module = importlib.import_module(chunks_module_name)
    chunks = _chunks_from_module(module)
    resolved_dataset_id = dataset_id or _required_str(module, "DATASET_ID")
    resolved_population_view_id = population_view_id or _required_str(
        module,
        "POPULATION_VIEW_ID",
    )
    population_window_id = str(
        getattr(
            module,
            "POPULATION_WINDOW_ID",
            resolved_population_view_id,
        )
    )
    program_id = str(
        getattr(
            module,
            "PROGRAM_ID",
            getattr(
                module, "PUMPSWAP_AMM_PROGRAM_DEFAULT", PUMPSWAP_AMM_PROGRAM_DEFAULT
            ),
        )
    )
    target_horizon_buffer = cast(
        timedelta,
        getattr(module, "TARGET_HORIZON_BUFFER", TARGET_HORIZON_BUFFER),
    )
    representation_id = str(getattr(module, "REPRESENTATION_ID", REPRESENTATION_ID))
    source_bundle_kind = str(getattr(module, "SOURCE_BUNDLE_KIND", SOURCE_BUNDLE_KIND))
    return DensePullConfig(
        module_name=chunks_module_name,
        dataset_id=resolved_dataset_id,
        population_view_id=resolved_population_view_id,
        population_window_id=population_window_id,
        program_id=program_id,
        chunks=chunks,
        target_horizon_buffer=target_horizon_buffer,
        representation_id=representation_id,
        source_bundle_kind=source_bundle_kind,
    )


def build_dense_pull_plan(
    config: DensePullConfig,
    *,
    only_export_id: str | None = None,
) -> dict[str, object]:
    """Build a serializable execution plan without touching the DB."""

    chunks = _selected_chunks(config, only_export_id=only_export_id)
    return {
        "schema_version": "v1",
        "dataset_id": config.dataset_id,
        "population_view_id": config.population_view_id,
        "population_window_id": config.population_window_id,
        "program_id": config.program_id,
        "module_name": config.module_name,
        "source_bundle_kind": config.source_bundle_kind,
        "representation_id": config.representation_id,
        "target_horizon_buffer_seconds": int(
            config.target_horizon_buffer.total_seconds()
        ),
        "chunk_count": len(chunks),
        "chunks": [_chunk_plan_payload(chunk) for chunk in chunks],
    }


def population_input_root(
    config: DensePullConfig,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> Path:
    """Return the Pull population-input artifact root."""

    return (
        dataset_path(config.dataset_id, ml_lab_root=ml_lab_root)
        / "population_inputs"
        / config.population_view_id
    )


def chunk_pool_lists_root(
    config: DensePullConfig,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> Path:
    """Return the directory containing chunk pool-list CSVs."""

    return population_input_root(config, ml_lab_root=ml_lab_root) / "chunk_pool_lists"


def chunk_pool_list_path(
    config: DensePullConfig,
    export_id: str,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> Path:
    """Return the pool-list CSV path for one chunk export."""

    return chunk_pool_lists_root(config, ml_lab_root=ml_lab_root) / f"{export_id}.csv"


def chunk_membership_audit_path(
    config: DensePullConfig,
    export_id: str,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> Path:
    """Return the membership audit CSV path for one chunk export."""

    return (
        population_input_root(config, ml_lab_root=ml_lab_root)
        / "chunk_membership_audit"
        / f"{export_id}.csv"
    )


def chunk_manifest_path(
    config: DensePullConfig,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> Path:
    """Return the chunk manifest path."""

    return (
        population_input_root(config, ml_lab_root=ml_lab_root) / "chunk_manifest.json"
    )


def prepare_dense_pull_pool_lists(
    config: DensePullConfig,
    *,
    statement_timeout: str = DEFAULT_STATEMENT_TIMEOUT,
    only_export_id: str | None = None,
    membership_rows_by_export_id: MembershipRowsByExportId | None = None,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    """Create chunk pool lists for one standalone dense Pull."""

    manifest_path = chunk_manifest_path(config, ml_lab_root=ml_lab_root)
    ensure_path_absent(manifest_path)

    loader = _membership_loader(
        config,
        statement_timeout=statement_timeout,
        rows_by_export_id=membership_rows_by_export_id,
    )
    try:
        chunks_payload: list[dict[str, object]] = []
        all_pool_addresses: list[str] = []
        selected_chunks = _selected_chunks(config, only_export_id=only_export_id)
        for chunk in selected_chunks:
            rows = [dict(row) for row in loader(config, chunk)]
            pool_addresses = [str(row["pool_address"]) for row in rows]
            if len(pool_addresses) != len(set(pool_addresses)):
                raise DensePullError(
                    f"chunk '{chunk.export_id}' contains duplicate pool addresses"
                )
            pool_list_path = chunk_pool_list_path(
                config,
                chunk.export_id,
                ml_lab_root=ml_lab_root,
            )
            audit_path = chunk_membership_audit_path(
                config,
                chunk.export_id,
                ml_lab_root=ml_lab_root,
            )
            _write_pool_list(pool_list_path, pool_addresses)
            _write_membership_audit(audit_path, rows)
            all_pool_addresses.extend(pool_addresses)
            created_times = [
                cast(datetime, row["created_time"])
                for row in rows
                if row.get("created_time") is not None
            ]
            chunks_payload.append(
                {
                    "export_id": chunk.export_id,
                    "population_start_ts": utc_iso(chunk.population_start_ts),
                    "population_end_ts": utc_iso(chunk.population_end_ts),
                    "export_start_ts": utc_iso(chunk.export_start_ts),
                    "export_end_ts": utc_iso(chunk.export_end_ts),
                    "pool_count": len(pool_addresses),
                    "created_time_min": (
                        utc_iso(min(created_times)) if created_times else None
                    ),
                    "created_time_max": (
                        utc_iso(max(created_times)) if created_times else None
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
    finally:
        close_loader = getattr(loader, "close", None)
        if callable(close_loader):
            close_loader()

    duplicate_addresses = _duplicates(all_pool_addresses)
    if duplicate_addresses:
        raise DensePullError(
            "duplicate pool addresses across dense Pull chunks: "
            + ", ".join(duplicate_addresses[:10])
        )

    manifest: dict[str, object] = {
        "schema_version": "v1",
        "dataset_id": config.dataset_id,
        "population_view_id": config.population_view_id,
        "population_window_id": config.population_window_id,
        "program_id": config.program_id,
        "population_start_ts": utc_iso(
            min(chunk.population_start_ts for chunk in selected_chunks)
        ),
        "population_end_ts": utc_iso(
            max(chunk.population_end_ts for chunk in selected_chunks)
        ),
        "target_horizon_buffer_seconds": int(
            config.target_horizon_buffer.total_seconds()
        ),
        "statement_timeout": statement_timeout,
        "chunk_count": len(chunks_payload),
        "pool_count": len(all_pool_addresses),
        "chunks": chunks_payload,
        "produced_at_utc": utc_now_iso(),
    }
    write_json_file(manifest_path, manifest)
    return manifest


def load_chunk_manifest(
    config: DensePullConfig,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> dict[str, object]:
    """Load one dense Pull chunk manifest."""

    path = chunk_manifest_path(config, ml_lab_root=ml_lab_root)
    if not path.exists():
        raise FileNotFoundError(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("dataset_id") != config.dataset_id:
        raise DensePullError(f"{path}: unexpected dataset_id")
    if payload.get("population_view_id") != config.population_view_id:
        raise DensePullError(f"{path}: unexpected population_view_id")
    return cast(dict[str, object], payload)


def run_dense_pull_data_readiness(
    config: DensePullConfig,
    *,
    dataset_spec_path: Path,
    target_recipe_path: Path,
    statement_timeout: str = DEFAULT_STATEMENT_TIMEOUT,
    state_lookback_hours: int = DEFAULT_STATE_LOOKBACK_HOURS,
    only_export_id: str | None = None,
    reuse_existing_pool_lists: bool = False,
    skip_targets: bool = False,
    write_summary: bool = True,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    """Run standalone Pull export, representation, validation, and optional targets."""

    if reuse_existing_pool_lists:
        chunk_manifest = load_chunk_manifest(config, ml_lab_root=ml_lab_root)
    else:
        chunk_manifest = prepare_dense_pull_pool_lists(
            config,
            statement_timeout=statement_timeout,
            only_export_id=only_export_id,
            ml_lab_root=ml_lab_root,
            repo_root=repo_root,
        )

    dataset_spec = load_dataset_spec_file(dataset_spec_path)
    if dataset_spec.dataset_id != config.dataset_id:
        raise DensePullError(
            f"dataset spec must describe {config.dataset_id}, got {dataset_spec.dataset_id}"
        )
    if dataset_spec.source_bundle.kind != config.source_bundle_kind:
        raise DensePullError(
            f"dataset spec source_bundle must be {config.source_bundle_kind}"
        )

    selected_export_ids = {
        chunk.export_id
        for chunk in _selected_chunks(config, only_export_id=only_export_id)
    }
    validation_outputs: list[dict[str, object]] = []
    for chunk_payload in _manifest_chunk_rows(chunk_manifest):
        export_id = str(chunk_payload["export_id"])
        if export_id not in selected_export_ids:
            continue
        pool_list_path = repo_root / str(chunk_payload["pool_list_path"])
        source = PsycopgProdDense15sDataSource.from_app_config(
            statement_timeout=statement_timeout
        )
        try:
            export_summary = export_prod_dense_15s(
                dataset_spec,
                export_id=export_id,
                pool_list_path=pool_list_path,
                start_ts=parse_utc_iso(str(chunk_payload["export_start_ts"])),
                end_ts=parse_utc_iso(str(chunk_payload["export_end_ts"])),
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
            dataset_id=config.dataset_id,
            export_id=export_id,
            ml_lab_root=ml_lab_root,
        )
        representation_manifest = materialize_dense_grid(
            dataset_spec,
            dataset_id=config.dataset_id,
            export_id=export_id,
            representation_id=config.representation_id,
            ml_lab_root=ml_lab_root,
            repo_root=repo_root,
        )
        post_validation = check_dense_activity_contract(
            dataset_spec,
            dataset_id=config.dataset_id,
            export_id=export_id,
            representation_id=config.representation_id,
            ml_lab_root=ml_lab_root,
        )
        output: dict[str, object] = {
            "export_id": export_id,
            "export_row_counts": export_summary.row_counts,
            "pre_dense_activity_contract": pre_validation.__dict__,
            "post_dense_activity_contract": post_validation.__dict__,
            "representation_row_count": representation_manifest.build_parameters.get(
                "row_count"
            ),
        }
        if not skip_targets:
            target_manifest = materialize_target_matrix_from_recipe_file(
                target_recipe_path,
                dataset_id=config.dataset_id,
                export_id=export_id,
                ml_lab_root=ml_lab_root,
                repo_root=repo_root,
            )
            output.update(
                {
                    "target_matrix_id": target_manifest.target_matrix_id,
                    "target_row_count": target_manifest.row_count,
                    "target_all_null_row_count": target_manifest.all_null_row_count,
                    "target_all_null_reason_counts": (
                        target_manifest.all_null_reason_counts
                    ),
                }
            )
        validation_outputs.append(output)

    summary = {
        "schema_version": "v1",
        "dataset_id": config.dataset_id,
        "population_view_id": config.population_view_id,
        "source_bundle_kind": config.source_bundle_kind,
        "representation_id": config.representation_id,
        "target_recipe_path": (
            None if skip_targets else repo_relative_path(target_recipe_path)
        ),
        "chunk_manifest": chunk_manifest,
        "validation_outputs": validation_outputs,
        "produced_at_utc": utc_now_iso(),
    }
    if write_summary:
        _write_standalone_readiness_summary(
            config,
            summary,
            ml_lab_root=ml_lab_root,
        )
    return summary


def write_dense_pull_standalone_summary(
    config: DensePullConfig,
    *,
    target_recipe_path: Path,
    only_export_id: str | None = None,
    skip_targets: bool = False,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> dict[str, object]:
    """Write the optional standalone summary from already-built artifacts."""

    chunk_manifest = load_chunk_manifest(config, ml_lab_root=ml_lab_root)
    selected_export_ids = {
        chunk.export_id
        for chunk in _selected_chunks(config, only_export_id=only_export_id)
    }
    target_matrix_id: str | None = None
    if not skip_targets:
        target_recipe = TargetRecipeSpec.model_validate(
            load_yaml_file(target_recipe_path)
        )
        target_matrix_id = target_recipe.target_matrix_id

    validation_outputs: list[dict[str, object]] = []
    for chunk_payload in _manifest_chunk_rows(chunk_manifest):
        export_id = str(chunk_payload["export_id"])
        if export_id not in selected_export_ids:
            continue
        export_manifest = _read_json_file(
            dataset_export_manifest_path(
                config.dataset_id,
                export_id,
                ml_lab_root=ml_lab_root,
            )
        )
        representation_manifest = _read_json_file(
            representation_manifest_path(
                config.dataset_id,
                export_id,
                config.representation_id,
                ml_lab_root=ml_lab_root,
            )
        )
        representation_build = cast(
            Mapping[str, object],
            representation_manifest.get("build_parameters", {}),
        )
        output: dict[str, object] = {
            "export_id": export_id,
            "export_row_counts": export_manifest.get("row_counts", {}),
            "source_provenance": export_manifest.get("source_provenance", {}),
            "representation_row_count": representation_build.get("row_count"),
            "representation_build_parameters": dict(representation_build),
        }
        if target_matrix_id is not None:
            target_manifest = _read_json_file(
                target_matrix_manifest_path(
                    config.dataset_id,
                    export_id,
                    target_matrix_id,
                    ml_lab_root=ml_lab_root,
                )
            )
            output.update(
                {
                    "target_matrix_id": target_manifest.get("target_matrix_id"),
                    "target_row_count": target_manifest.get("row_count"),
                    "target_all_null_row_count": target_manifest.get(
                        "all_null_row_count"
                    ),
                    "target_all_null_reason_counts": target_manifest.get(
                        "all_null_reason_counts",
                        {},
                    ),
                }
            )
        validation_outputs.append(output)

    summary = {
        "schema_version": "v1",
        "dataset_id": config.dataset_id,
        "population_view_id": config.population_view_id,
        "source_bundle_kind": config.source_bundle_kind,
        "representation_id": config.representation_id,
        "target_recipe_path": (
            None if skip_targets else repo_relative_path(target_recipe_path)
        ),
        "chunk_manifest": chunk_manifest,
        "validation_outputs": validation_outputs,
        "produced_at_utc": utc_now_iso(),
    }
    _write_standalone_readiness_summary(
        config,
        summary,
        ml_lab_root=ml_lab_root,
    )
    return summary


def _write_standalone_readiness_summary(
    config: DensePullConfig,
    summary: Mapping[str, object],
    *,
    ml_lab_root: Path,
) -> None:
    """Write the optional standalone readiness summary."""

    summary_path = dataset_path(config.dataset_id, ml_lab_root=ml_lab_root) / (
        "standalone_readiness_summary.json"
    )
    ensure_path_absent(summary_path)
    write_json_file(summary_path, dict(summary))


def _read_json_file(path: Path) -> dict[str, object]:
    """Read one JSON object file."""

    if not path.exists():
        raise FileNotFoundError(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise DensePullError(f"{path}: expected a JSON object")
    return cast(dict[str, object], payload)


def _required_str(module: ModuleType, name: str) -> str:
    """Read one required string from a config module."""

    value = getattr(module, name, None)
    if not isinstance(value, str) or not value:
        raise DensePullError(f"{module.__name__} must define non-empty {name}")
    return value


def _chunks_from_module(module: ModuleType) -> tuple[DensePullChunkLike, ...]:
    """Read chunk definitions from a Pull config module."""

    raw_chunks = getattr(module, "CHUNKS", getattr(module, "PULL_AD_CHUNKS", None))
    if raw_chunks is None:
        raise DensePullError(f"{module.__name__} must define CHUNKS")
    chunks = tuple(cast(Sequence[DensePullChunkLike], raw_chunks))
    if not chunks:
        raise DensePullError(f"{module.__name__} must define at least one chunk")
    export_ids = [chunk.export_id for chunk in chunks]
    duplicates = _duplicates(export_ids)
    if duplicates:
        raise DensePullError("duplicate chunk export ids: " + ", ".join(duplicates))
    return chunks


def _selected_chunks(
    config: DensePullConfig,
    *,
    only_export_id: str | None,
) -> tuple[DensePullChunkLike, ...]:
    """Return configured chunks, optionally narrowed to one export id."""

    if only_export_id is None:
        return config.chunks
    selected = tuple(
        chunk for chunk in config.chunks if chunk.export_id == only_export_id
    )
    if not selected:
        raise DensePullError(
            f"unknown export id for {config.dataset_id}: {only_export_id}"
        )
    return selected


def _chunk_plan_payload(chunk: DensePullChunkLike) -> dict[str, object]:
    """Return one serializable chunk plan payload."""

    return {
        "export_id": chunk.export_id,
        "population_start_ts": utc_iso(chunk.population_start_ts),
        "population_end_ts": utc_iso(chunk.population_end_ts),
        "export_start_ts": utc_iso(chunk.export_start_ts),
        "export_end_ts": utc_iso(chunk.export_end_ts),
    }


def _write_pool_list(path: Path, pool_addresses: Sequence[str]) -> None:
    """Write one pool-list CSV for the prod dense exporter."""

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["pool_address"])
        for pool_address in pool_addresses:
            writer.writerow([pool_address])


def _write_membership_audit(
    path: Path,
    rows: Sequence[Mapping[str, object]],
) -> None:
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
                    "created_time": utc_iso(created_time),
                }
            )


def _membership_loader(
    config: DensePullConfig,
    *,
    statement_timeout: str,
    rows_by_export_id: MembershipRowsByExportId | None,
) -> MembershipLoader:
    """Return a membership loader for tests or live prod DB access."""

    if rows_by_export_id is not None:

        def static_loader(
            _config: DensePullConfig,
            chunk: DensePullChunkLike,
        ) -> Sequence[Mapping[str, object]]:
            return rows_by_export_id.get(chunk.export_id, ())

        return static_loader
    return _PsycopgMembershipLoader(config, statement_timeout=statement_timeout)


class _PsycopgMembershipLoader:
    """Live membership loader backed by the configured Helios database."""

    def __init__(self, config: DensePullConfig, *, statement_timeout: str) -> None:
        """Open a read-only DB connection for membership queries."""

        import psycopg2

        from helios.config import AppConfig

        cfg = AppConfig()
        self._config = config
        self._connection = psycopg2.connect(
            cfg.DATABASE_URL,
            application_name=f"ml_lab_{config.dataset_id}_prepare",
        )
        self._connection.set_session(readonly=True, autocommit=False)
        with self._connection.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = %s", (statement_timeout,))

    def __call__(
        self,
        _config: DensePullConfig,
        chunk: DensePullChunkLike,
    ) -> Sequence[Mapping[str, object]]:
        """Read one chunk's PumpSwap pool membership from prod DB."""

        import psycopg2.extras

        with self._connection.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        ) as cursor:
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
                    self._config.program_id,
                    chunk.population_start_ts,
                    chunk.population_end_ts,
                ),
            )
            return [dict(row) for row in cursor.fetchall()]

    def close(self) -> None:
        """Release DB resources."""

        self._connection.rollback()
        self._connection.close()


def _manifest_chunk_rows(manifest: Mapping[str, object]) -> list[dict[str, object]]:
    """Return typed chunk manifest rows."""

    raw_chunks = manifest.get("chunks")
    if not isinstance(raw_chunks, list):
        raise DensePullError("chunk manifest must contain a chunks list")
    return [cast(dict[str, object], chunk) for chunk in raw_chunks]


def _duplicates(values: Sequence[str]) -> list[str]:
    """Return duplicate strings in first-seen order."""

    seen: set[str] = set()
    duplicates: list[str] = []
    for value in values:
        if value in seen and value not in duplicates:
            duplicates.append(value)
        seen.add(value)
    return duplicates
