"""Freeze offline ML-lab dataset exports from the accepted backfill sources."""

from __future__ import annotations

import csv
import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from dev.ml_lab.lib.artifacts import write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    CURATED_R_REALIZABLE_TABLE,
    CURATED_SCAM_FLAGS_TABLE,
    CURATED_TRAINING_LABELS_TABLE,
    RAW_AUTO_LABELS_TABLE,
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
from dev.ml_lab.lib.specs.datasets import DatasetSpec, LocalBackfillSourceBundleSpec

PARTITIONED_EXPORT_TABLES = frozenset(
    {RAW_WINDOWS_GRID_TABLE, RAW_POOL_TIMESERIES_TABLE}
)
SUPPORTED_SOURCE_TABLES = (
    RAW_POOL_METADATA_TABLE,
    RAW_POOL_TIMESERIES_TABLE,
    RAW_WINDOWS_GRID_TABLE,
    RAW_AUTO_LABELS_TABLE,
)


class DatasetFreezeError(ValueError):
    """Raised when Run 3a dataset freeze cannot complete cleanly."""


@dataclass(frozen=True)
class LocalBackfillSourceBundle:
    """Resolved source bundle rooted on the pinned membership oracle."""

    membership_oracle_path: Path
    dataset_root: Path
    visual_charts_pools_root: Path
    auto_labels_merged_path: Path
    same_slot_replay_reference_path: Path
    r_realizable_reference_path: Path
    scam_flags_reference_path: Path
    training_labels_reference_path: Path


def _resolve_source_path(path_value: str, *, repo_root: Path = REPO_ROOT) -> Path:
    """Resolve one repo-relative or absolute source path."""

    path = Path(path_value).expanduser()
    if path.is_absolute():
        return path.resolve()
    return (repo_root / path).resolve()


def load_membership_oracle(path: Path) -> list[str]:
    """Load the canonical pool-address membership list."""

    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "pool_address" not in reader.fieldnames:
            raise DatasetFreezeError(
                f"membership oracle must include 'pool_address': {path}"
            )
        pool_addresses = [
            row["pool_address"].strip()
            for row in reader
            if row.get("pool_address", "").strip()
        ]
    if not pool_addresses:
        raise DatasetFreezeError(f"membership oracle is empty: {path}")
    return pool_addresses


def resolve_local_backfill_source_bundle(
    dataset_spec: DatasetSpec,
    *,
    repo_root: Path = REPO_ROOT,
) -> LocalBackfillSourceBundle:
    """Resolve the existing offline backfill assets for one dataset spec."""

    membership_oracle_path = _resolve_source_path(
        dataset_spec.membership_oracle_path,
        repo_root=repo_root,
    )
    dataset_root = membership_oracle_path.parent
    source_bundle = dataset_spec.source_bundle
    if not isinstance(source_bundle, LocalBackfillSourceBundleSpec):
        raise DatasetFreezeError(
            "freeze_dataset only supports source_bundle.kind='local_backfill_visual_charts'; "
            "use export_prod_dense_15s.py for source_bundle.kind='prod_db_dense_15s_v1'"
        )
    bundle = LocalBackfillSourceBundle(
        membership_oracle_path=membership_oracle_path,
        dataset_root=dataset_root,
        visual_charts_pools_root=_resolve_source_path(
            source_bundle.visual_charts_pools_root,
            repo_root=repo_root,
        ),
        auto_labels_merged_path=_resolve_source_path(
            source_bundle.auto_labels_merged_path,
            repo_root=repo_root,
        ),
        same_slot_replay_reference_path=_resolve_source_path(
            source_bundle.same_slot_replay_reference_path,
            repo_root=repo_root,
        ),
        r_realizable_reference_path=_resolve_source_path(
            source_bundle.r_realizable_reference_path,
            repo_root=repo_root,
        ),
        scam_flags_reference_path=_resolve_source_path(
            source_bundle.scam_flags_reference_path,
            repo_root=repo_root,
        ),
        training_labels_reference_path=_resolve_source_path(
            source_bundle.training_labels_reference_path,
            repo_root=repo_root,
        ),
    )

    required_paths = {
        "membership oracle": bundle.membership_oracle_path,
        "visual charts root": bundle.visual_charts_pools_root,
        "auto labels": bundle.auto_labels_merged_path,
        "same-slot replay reference": bundle.same_slot_replay_reference_path,
        "r_realizable reference": bundle.r_realizable_reference_path,
        "scam flags reference": bundle.scam_flags_reference_path,
        "training labels reference": bundle.training_labels_reference_path,
    }
    missing = [
        f"{label}: {path}"
        for label, path in required_paths.items()
        if not path.exists()
    ]
    if missing:
        raise DatasetFreezeError(
            "dataset spec does not resolve to a complete offline source bundle:\n"
            + "\n".join(missing)
        )
    return bundle


def _pool_source_paths(
    bundle: LocalBackfillSourceBundle,
    pool_address: str,
) -> dict[str, Path]:
    """Return the expected per-pool source paths for one pool."""

    pool_root = bundle.visual_charts_pools_root / pool_address
    return {
        RAW_POOL_METADATA_TABLE: pool_root / "pool_meta.json",
        RAW_WINDOWS_GRID_TABLE: pool_root / f"{pool_address}_windows_15s_grid.csv",
        RAW_POOL_TIMESERIES_TABLE: pool_root / f"{pool_address}_pool_timeseries.csv",
    }


def _hash_path_contents(logical_id: str, path: Path, hasher: Any) -> None:
    """Feed one logical source ID and content into a stable content hash."""

    hasher.update(logical_id.encode("utf-8"))
    hasher.update(b"\0")
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
    hasher.update(b"\0")


def fingerprint_source_bundle(
    bundle: LocalBackfillSourceBundle,
    pool_addresses: list[str],
) -> tuple[str, int]:
    """Return a content fingerprint for the current offline source bundle."""

    logical_sources: list[tuple[str, Path]] = [
        ("membership_oracle", bundle.membership_oracle_path),
        ("auto_labels_merged", bundle.auto_labels_merged_path),
        ("same_slot_replay_reference", bundle.same_slot_replay_reference_path),
        ("r_realizable_reference", bundle.r_realizable_reference_path),
        ("scam_flags_reference", bundle.scam_flags_reference_path),
        ("training_labels_reference", bundle.training_labels_reference_path),
    ]
    for pool_address in pool_addresses:
        for table_name, path in _pool_source_paths(bundle, pool_address).items():
            logical_sources.append((f"pool/{pool_address}/{table_name}", path))

    hasher = hashlib.sha256()
    existing_sources = sorted(
        (
            logical_id,
            path.resolve(),
        )
        for logical_id, path in logical_sources
        if path.exists()
    )
    for logical_id, path in existing_sources:
        _hash_path_contents(logical_id, path, hasher)
    return hasher.hexdigest(), len(existing_sources)


def _read_reference_csv(path: Path) -> pd.DataFrame:
    """Read a small reference CSV into a dataframe."""

    return pd.read_csv(path)


def _load_auto_labels_reference(
    bundle: LocalBackfillSourceBundle,
    pool_addresses: list[str],
) -> pd.DataFrame:
    """Load one pool-list-driven auto-label reference table."""

    with bundle.auto_labels_merged_path.open(encoding="utf-8") as handle:
        payload = json.load(handle)

    pools_payload = payload.get("pools", {})
    if not isinstance(pools_payload, dict):
        raise DatasetFreezeError(
            f"auto_labels_merged.json must contain a 'pools' mapping: {bundle.auto_labels_merged_path}"
        )

    version = str(payload.get("version", "unknown"))
    generated_at_utc = (
        str(payload.get("generated_at_utc"))
        if payload.get("generated_at_utc") is not None
        else None
    )

    sidecar_frame = _read_reference_csv(bundle.same_slot_replay_reference_path).copy()
    if "pool_address" not in sidecar_frame.columns:
        raise DatasetFreezeError(
            "same-slot replay reference must include 'pool_address'"
        )
    if sidecar_frame["pool_address"].duplicated().any():
        raise DatasetFreezeError(
            "same-slot replay reference must not contain duplicate pool_address rows"
        )
    sidecar_frame["pool_address"] = sidecar_frame["pool_address"].astype(str)
    sidecar_frame = sidecar_frame.set_index("pool_address", drop=False)

    rows: list[dict[str, Any]] = []
    for pool_address in pool_addresses:
        entry = pools_payload.get(pool_address, {})
        auto_tags = entry.get("auto_tags", []) if isinstance(entry, dict) else []
        reasons = entry.get("reasons", {}) if isinstance(entry, dict) else {}
        tags_list = (
            [str(tag) for tag in auto_tags] if isinstance(auto_tags, list) else []
        )
        sidecar_row: dict[str, Any] = {}
        if pool_address in sidecar_frame.index:
            sidecar_payload = sidecar_frame.loc[pool_address].to_dict()
            same_slot_source = sidecar_payload.get("same_slot_window_source")
            if pd.isna(same_slot_source):
                same_slot_source = ""
            same_slot_missing_reason = sidecar_payload.get(
                "same_slot_window_missing_reason"
            )
            if pd.isna(same_slot_missing_reason):
                same_slot_missing_reason = ""
            sidecar_row = {
                "same_slot_window_max_single_tx_usd": sidecar_payload.get(
                    "same_slot_window_max_single_tx_usd"
                ),
                "same_slot_window_source": same_slot_source,
                "same_slot_window_missing_reason": same_slot_missing_reason,
                "discovery_slot_used": sidecar_payload.get("discovery_slot_used"),
                "window_slots_used": sidecar_payload.get("window_slots_used"),
            }
        else:
            sidecar_row = {
                "same_slot_window_max_single_tx_usd": None,
                "same_slot_window_source": "",
                "same_slot_window_missing_reason": "missing_sidecar_row",
                "discovery_slot_used": None,
                "window_slots_used": None,
            }
        rows.append(
            {
                "pool_address": pool_address,
                "auto_tags": ",".join(sorted(tags_list)),
                "auto_tags_json": json.dumps(sorted(tags_list)),
                "reasons_json": json.dumps(reasons, sort_keys=True),
                "source_version": version,
                "source_generated_at_utc": generated_at_utc,
                "missing_from_auto_labels": pool_address not in pools_payload,
                **sidecar_row,
            }
        )
    return pd.DataFrame(rows)


def _load_pool_metadata_rows(
    bundle: LocalBackfillSourceBundle,
    pool_addresses: list[str],
) -> tuple[pd.DataFrame, list[str]]:
    """Load one flattened pool-metadata table."""

    rows: list[dict[str, Any]] = []
    missing_pool_meta: list[str] = []

    for pool_address in pool_addresses:
        meta_path = _pool_source_paths(bundle, pool_address)[RAW_POOL_METADATA_TABLE]
        if not meta_path.exists():
            missing_pool_meta.append(pool_address)
            rows.append({"pool_address": pool_address})
            continue

        with meta_path.open(encoding="utf-8") as handle:
            payload = json.load(handle)

        pool_meta = payload.get("pool_meta", {})
        token_meta = payload.get("token_meta", {})
        rows.append(
            {
                "pool_address": pool_address,
                "pool_id": payload.get("pool_id"),
                "inception_utc": payload.get("inception_utc"),
                "minutes": payload.get("minutes"),
                "baseline_minutes": payload.get("baseline_minutes"),
                "visual_generated_at_utc": payload.get("generated_at_utc"),
                "dex_type": payload.get("dex_type"),
                "created_time": (
                    pool_meta.get("created_time")
                    if isinstance(pool_meta, dict)
                    else None
                ),
                "program_id": (
                    pool_meta.get("program_id") if isinstance(pool_meta, dict) else None
                ),
                "token1_address": (
                    pool_meta.get("token1_address")
                    if isinstance(pool_meta, dict)
                    else None
                ),
                "token2_address": (
                    pool_meta.get("token2_address")
                    if isinstance(pool_meta, dict)
                    else None
                ),
                "status": (
                    pool_meta.get("status") if isinstance(pool_meta, dict) else None
                ),
                "pool_meta_json": json.dumps(pool_meta, sort_keys=True),
                "token_meta_json": json.dumps(token_meta, sort_keys=True),
            }
        )

    return pd.DataFrame(rows), missing_pool_meta


def _read_partition_source_csv(path: Path, *, pool_address: str) -> pd.DataFrame:
    """Read one per-pool source CSV and attach the pool address."""

    frame = pd.read_csv(path)
    if "pool_address" not in frame.columns:
        frame.insert(0, "pool_address", pool_address)
    else:
        frame["pool_address"] = frame["pool_address"].fillna(pool_address)
    return frame


def _write_partitioned_source_tables(
    bundle: LocalBackfillSourceBundle,
    pool_addresses: list[str],
    *,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path,
) -> tuple[dict[str, int], dict[str, list[str]]]:
    """Export the per-pool source tables under canonical raw paths."""

    row_counts: dict[str, int] = {
        RAW_WINDOWS_GRID_TABLE: 0,
        RAW_POOL_TIMESERIES_TABLE: 0,
    }
    missing_by_table: dict[str, list[str]] = {
        RAW_WINDOWS_GRID_TABLE: [],
        RAW_POOL_TIMESERIES_TABLE: [],
    }

    for pool_address in pool_addresses:
        source_paths = _pool_source_paths(bundle, pool_address)
        for table_name in PARTITIONED_EXPORT_TABLES:
            source_path = source_paths[table_name]
            if not source_path.exists():
                missing_by_table[table_name].append(pool_address)
                continue

            frame = _read_partition_source_csv(source_path, pool_address=pool_address)
            if table_name == RAW_WINDOWS_GRID_TABLE:
                frame = frame.sort_values(["window_start", "window_end"]).reset_index(
                    drop=True
                )
            else:
                frame = frame.sort_values(["timestamp"]).reset_index(drop=True)
            output_path = dataset_export_table_partition_path(
                dataset_id,
                export_id,
                "raw",
                table_name,
                pool_address,
                ml_lab_root=ml_lab_root,
            )
            write_parquet_dataframe(frame, output_path)
            row_counts[table_name] += int(len(frame))

    return row_counts, missing_by_table


def freeze_dataset(
    dataset_spec: DatasetSpec,
    *,
    export_id: str | None = None,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> DatasetExportManifest:
    """Freeze one immutable Run 3a dataset export."""

    chosen_export_id = export_id or dataset_spec.default_export_id
    if chosen_export_id not in dataset_spec.export_ids:
        raise DatasetFreezeError(
            f"export_id '{chosen_export_id}' is not declared on dataset '{dataset_spec.dataset_id}'"
        )

    unsupported_source_tables = sorted(
        set(dataset_spec.required_source_tables) - set(SUPPORTED_SOURCE_TABLES)
    )
    if unsupported_source_tables:
        raise DatasetFreezeError(
            "dataset spec declares unsupported Run 3a source tables: "
            + ", ".join(unsupported_source_tables)
        )

    export_root = dataset_export_path(
        dataset_spec.dataset_id,
        chosen_export_id,
        ml_lab_root=ml_lab_root,
    )
    ensure_path_absent(export_root)

    bundle = resolve_local_backfill_source_bundle(dataset_spec, repo_root=repo_root)
    pool_addresses = load_membership_oracle(bundle.membership_oracle_path)
    source_data_fingerprint, source_file_count = fingerprint_source_bundle(
        bundle,
        pool_addresses,
    )

    export_root.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(
        bundle.membership_oracle_path,
        dataset_export_membership_oracle_copy_path(
            dataset_spec.dataset_id,
            chosen_export_id,
            ml_lab_root=ml_lab_root,
        ),
    )

    membership_frame = pd.DataFrame({"pool_address": pool_addresses})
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

    pool_metadata_frame, missing_pool_meta = _load_pool_metadata_rows(
        bundle,
        pool_addresses,
    )
    write_parquet_dataframe(
        pool_metadata_frame,
        dataset_export_table_file_path(
            dataset_spec.dataset_id,
            chosen_export_id,
            "raw",
            RAW_POOL_METADATA_TABLE,
            ml_lab_root=ml_lab_root,
        ),
    )

    auto_labels_frame = _load_auto_labels_reference(bundle, pool_addresses)
    write_parquet_dataframe(
        auto_labels_frame,
        dataset_export_table_file_path(
            dataset_spec.dataset_id,
            chosen_export_id,
            "raw",
            RAW_AUTO_LABELS_TABLE,
            ml_lab_root=ml_lab_root,
        ),
    )

    partition_row_counts, missing_partitions = _write_partitioned_source_tables(
        bundle,
        pool_addresses,
        dataset_id=dataset_spec.dataset_id,
        export_id=chosen_export_id,
        ml_lab_root=ml_lab_root,
    )

    curated_tables: dict[str, pd.DataFrame] = {
        CURATED_R_REALIZABLE_TABLE: _read_reference_csv(
            bundle.r_realizable_reference_path
        ),
        CURATED_SCAM_FLAGS_TABLE: _read_reference_csv(bundle.scam_flags_reference_path),
        CURATED_TRAINING_LABELS_TABLE: _read_reference_csv(
            bundle.training_labels_reference_path
        ),
    }
    for table_name, frame in curated_tables.items():
        write_parquet_dataframe(
            frame,
            dataset_export_table_file_path(
                dataset_spec.dataset_id,
                chosen_export_id,
                "curated",
                table_name,
                ml_lab_root=ml_lab_root,
            ),
        )

    source_provenance = {
        "source_bundle_kind": dataset_spec.source_bundle.kind,
        "dataset_root": repo_relative_path(bundle.dataset_root, repo_root=repo_root),
        "membership_oracle_source_path": repo_relative_path(
            bundle.membership_oracle_path,
            repo_root=repo_root,
        ),
        "visual_charts_pools_root": repo_relative_path(
            bundle.visual_charts_pools_root,
            repo_root=repo_root,
        ),
        "auto_labels_merged_path": repo_relative_path(
            bundle.auto_labels_merged_path,
            repo_root=repo_root,
        ),
        "same_slot_replay_reference_path": repo_relative_path(
            bundle.same_slot_replay_reference_path,
            repo_root=repo_root,
        ),
        "r_realizable_reference_path": repo_relative_path(
            bundle.r_realizable_reference_path,
            repo_root=repo_root,
        ),
        "scam_flags_reference_path": repo_relative_path(
            bundle.scam_flags_reference_path,
            repo_root=repo_root,
        ),
        "training_labels_reference_path": repo_relative_path(
            bundle.training_labels_reference_path,
            repo_root=repo_root,
        ),
        "source_data_fingerprint": source_data_fingerprint,
        "source_file_count": source_file_count,
        "missing_pool_meta_count": len(missing_pool_meta),
        "missing_windows_grid_count": len(missing_partitions[RAW_WINDOWS_GRID_TABLE]),
        "missing_pool_timeseries_count": len(
            missing_partitions[RAW_POOL_TIMESERIES_TABLE]
        ),
    }
    write_json_file(
        dataset_export_source_provenance_path(
            dataset_spec.dataset_id,
            chosen_export_id,
            ml_lab_root=ml_lab_root,
        ),
        {
            **source_provenance,
            "missing_pool_meta": missing_pool_meta,
            "missing_windows_grid_pools": missing_partitions[RAW_WINDOWS_GRID_TABLE],
            "missing_pool_timeseries_pools": missing_partitions[
                RAW_POOL_TIMESERIES_TABLE
            ],
        },
    )

    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=SCRIPTS_ROOT / "freeze_dataset.py",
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
    artifact_fingerprint = semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(
                dataset_spec.normalized_payload()
            ),
            execution_parameters={
                "export_id": chosen_export_id,
                "source_bundle_kind": source_provenance["source_bundle_kind"],
                "source_data_fingerprint": source_data_fingerprint,
            },
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )

    row_counts = {
        RAW_POOL_MEMBERSHIP_TABLE: int(len(membership_frame)),
        RAW_POOL_METADATA_TABLE: int(len(pool_metadata_frame)),
        RAW_AUTO_LABELS_TABLE: int(len(auto_labels_frame)),
        **partition_row_counts,
        CURATED_R_REALIZABLE_TABLE: int(
            len(curated_tables[CURATED_R_REALIZABLE_TABLE])
        ),
        CURATED_SCAM_FLAGS_TABLE: int(len(curated_tables[CURATED_SCAM_FLAGS_TABLE])),
        CURATED_TRAINING_LABELS_TABLE: int(
            len(curated_tables[CURATED_TRAINING_LABELS_TABLE])
        ),
    }
    source_table_names = (
        RAW_POOL_MEMBERSHIP_TABLE,
        RAW_POOL_METADATA_TABLE,
        RAW_WINDOWS_GRID_TABLE,
        RAW_POOL_TIMESERIES_TABLE,
        RAW_AUTO_LABELS_TABLE,
        CURATED_R_REALIZABLE_TABLE,
        CURATED_SCAM_FLAGS_TABLE,
        CURATED_TRAINING_LABELS_TABLE,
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
        source_table_names=source_table_names,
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
    return manifest


def freeze_dataset_from_spec_file(
    dataset_spec_path: Path,
    *,
    export_id: str | None = None,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> DatasetExportManifest:
    """Load a dataset spec from disk and freeze its export."""

    dataset_spec = load_dataset_spec_file(dataset_spec_path)
    return freeze_dataset(
        dataset_spec,
        export_id=export_id,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
