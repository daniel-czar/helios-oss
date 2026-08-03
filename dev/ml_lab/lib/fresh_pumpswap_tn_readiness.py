"""Fresh PumpSwap minute-only T+n readiness materialization helpers."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
from typing import Any, Iterable, Sequence, cast

import pandas as pd

from dev.ml_lab.lib.artifacts import read_manifest, write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    RAW_POOL_MEMBERSHIP_TABLE,
    RAW_POOL_METADATA_TABLE,
    RAW_POOL_TIMESERIES_TABLE,
    RAW_WINDOWS_GRID_TABLE,
    build_producer_manifest,
    ensure_path_absent,
    load_label_spec_file,
    load_target_recipe_file,
    load_timing_profile_source_file,
    read_dataset_export_manifest,
    read_label_source_manifest,
    read_target_matrix_manifest,
    utc_now_iso,
    write_json_file,
    write_parquet_dataframe,
)
from dev.ml_lab.lib.fingerprints import (
    SemanticFingerprintInput,
    semantic_fingerprint,
)
from dev.ml_lab.lib.fresh_pumpswap_pull_ad import (
    DATASET_ID,
    LABEL_SOURCE_ID,
    POPULATION_VIEW_ID,
    POPULATION_WINDOW_ID,
    REPRESENTATION_ID,
    TARGET_MATRIX_ID,
    WINNER_DISCRIMINATOR_LABELS,
    chunk_manifest_path,
    population_view_data_path,
)
from dev.ml_lab.lib.label_sources import label_source_data_fingerprint
from dev.ml_lab.lib.labeling import materialize_label_view
from dev.ml_lab.lib.manifests import (
    DatasetExportManifest,
    DerivedRepresentationManifest,
    LabelViewManifest,
    LabelSourceManifest,
    ReviewQueueManifest,
    UpstreamArtifactRef,
)
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    SCRIPTS_ROOT,
    dataset_export_manifest_path,
    dataset_export_path,
    dataset_export_source_provenance_path,
    dataset_export_table_file_path,
    dataset_export_table_partition_path,
    dataset_path,
    label_source_data_path,
    label_source_manifest_path,
    label_source_path,
    label_view_data_path,
    label_view_manifest_path,
    label_view_path,
    repo_relative_path,
    representation_manifest_path,
    representation_pool_data_path,
    review_queue_data_path,
    review_queue_manifest_path,
    review_queue_path,
    target_matrix_data_path,
    target_matrix_path,
)
from dev.ml_lab.lib.specs.timing_profiles import FreshPumpSwapTimingProfileSpec
from dev.ml_lab.lib.targets import (
    _compute_pool_targets,
    _load_pool_membership,
    _load_pool_metadata_map,
    _target_input_alignment_tolerance,
    materialize_target_matrix_from_recipe_file,
)

TN_UNION_EXPORT_ID = "pull_ad_tn_union_v1"
TN_TARGET_MATRIX_ID = "r_realizable_60s_v2"
TN_LABEL_VIEW_ID = "fresh_pumpswap_tn_label_matrix_v1"
TN_TIMING_PROFILE_SOURCE_ID = "fresh_pumpswap_tn_v1"
TN_TARGET_DIAGNOSTICS_ID = "fresh_pumpswap_tn_target_diagnostics_v1"
TN_MIGRATION_REPORT_ID = "fresh_pumpswap_tn_migration_report_v1"
TN_MANUAL_DELTA_REVIEW_ID = "fresh_pumpswap_tn_manual_delta_review_v1"
TN_MANUAL_DELTA_LABEL_SOURCE_ID = "fresh_pumpswap_tn_manual_delta_labels_v1"
TN_RESOLVED_LABEL_VIEW_ID = "fresh_pumpswap_tn_resolved_label_matrix_v1"
TN_TRUSTED_LABELS = frozenset({"organic", "manipulated", "unclear"})
TN_EXPECTED_PROFILE_IDS = (
    "fresh_pumpswap_t2_v1",
    "fresh_pumpswap_t3_v1",
    "fresh_pumpswap_t5_v1",
)
TN_EXPECTED_CUTOFFS = (2, 3, 5)
TN_REQUIRED_REVIEW_COLUMNS = (
    "queue_rank",
    "review_queue_id",
    "pool_address",
    "created_time",
    "timing_profile_ids",
    "decision_offset_minutes_list",
    "target_fields",
    "max_target_value",
    "winner_floor",
    "original_labeled_winner_cutoff",
    "candidate_reasons",
    "r_realizable_60s_at_2min",
    "r_realizable_60s_at_3min",
    "r_realizable_60s_at_5min",
    "t2_population_bucket",
    "t3_population_bucket",
    "t5_population_bucket",
    "remaining_upside_delta_t3_vs_t2",
    "remaining_upside_delta_t5_vs_t2",
    "existing_label_value",
    "existing_label_source_id",
    "existing_label_comment",
    "label_reuse_status",
    "evidence_path",
    "evidence_missing",
)
TN_MANUAL_DELTA_COLUMNS = (
    "tn_manual_label",
    "tn_manual_comment",
    "tn_manual_reviewer",
    "tn_manual_reviewed_at_utc",
    "tn_manual_queue_id",
    "tn_manual_candidate_reasons",
    "tn_manual_timing_profile_ids",
)


class FreshPumpSwapTnReadinessError(ValueError):
    """Raised when T+n readiness materialization cannot complete safely."""


@dataclass(frozen=True)
class PopulationMaterializationResult:
    """Result for one timing-profile population materialization."""

    profile: FreshPumpSwapTimingProfileSpec
    view_id: str
    frame: pd.DataFrame
    manifest: dict[str, object]


def _json_safe_value(value: Any) -> object:
    """Return one value as a deterministic JSON-compatible scalar."""

    if value is None:
        return None
    if pd.isna(value):
        return None
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _frame_fingerprint(frame: pd.DataFrame, *, sort_columns: Sequence[str]) -> str:
    """Return a deterministic fingerprint for one dataframe."""

    ordered = frame.sort_values(list(sort_columns), kind="mergesort").reset_index(
        drop=True
    )
    records = [
        {str(column): _json_safe_value(row[column]) for column in ordered.columns}
        for row in ordered.to_dict(orient="records")
    ]
    payload = json.dumps(records, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _file_sha256(path: Path) -> str:
    """Return the SHA-256 hash for one file."""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json_object(path: Path) -> dict[str, object]:
    """Read one JSON object from disk."""

    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise FreshPumpSwapTnReadinessError(f"{path}: expected JSON object")
    return payload


def _validate_unique_pool_chunk(frame: pd.DataFrame, *, context: str) -> None:
    """Require one row per pool-address/chunk pair and one chunk per pool."""

    required = {"pool_address", "chunk_export_id"}
    missing = sorted(required - set(frame.columns))
    if missing:
        raise FreshPumpSwapTnReadinessError(f"{context} missing columns: {missing}")
    if frame["pool_address"].isna().any() or frame["chunk_export_id"].isna().any():
        raise FreshPumpSwapTnReadinessError(f"{context} contains null keys")
    pair_keys = (
        frame["pool_address"].astype(str) + "|" + frame["chunk_export_id"].astype(str)
    )
    if pair_keys.duplicated(keep=False).any():
        raise FreshPumpSwapTnReadinessError(
            f"{context} contains duplicate pool_address/chunk_export_id rows"
        )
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
        raise FreshPumpSwapTnReadinessError(
            f"{context} contains duplicate pool_address rows: {duplicates[:10]}"
        )


def _load_chunk_manifest(*, ml_lab_root: Path) -> dict[str, object]:
    """Load the existing Pull A-D chunk manifest."""

    path = chunk_manifest_path(ml_lab_root=ml_lab_root)
    payload = _read_json_object(path)
    if payload.get("dataset_id") != DATASET_ID:
        raise FreshPumpSwapTnReadinessError(f"{path}: unexpected dataset_id")
    if payload.get("population_view_id") != POPULATION_VIEW_ID:
        raise FreshPumpSwapTnReadinessError(f"{path}: unexpected population_view_id")
    chunks = payload.get("chunks")
    if not isinstance(chunks, list) or not chunks:
        raise FreshPumpSwapTnReadinessError(f"{path}: chunks must be non-empty")
    return payload


def _chunk_rows(chunk_manifest: dict[str, object]) -> list[dict[str, object]]:
    """Return typed chunk rows from a chunk manifest."""

    raw_chunks = chunk_manifest["chunks"]
    if not isinstance(raw_chunks, list):
        raise FreshPumpSwapTnReadinessError("chunk manifest chunks must be a list")
    chunks: list[dict[str, object]] = []
    for raw_chunk in raw_chunks:
        if not isinstance(raw_chunk, dict):
            raise FreshPumpSwapTnReadinessError("chunk manifest rows must be objects")
        chunks.append(cast(dict[str, object], raw_chunk))
    return chunks


def _read_parquet(path: Path) -> pd.DataFrame:
    """Read one parquet file with a clearer error path."""

    if not path.exists():
        raise FileNotFoundError(f"missing parquet artifact: {path}")
    return pd.read_parquet(path)


def _chunk_membership_frame(
    chunk: dict[str, object],
    *,
    ml_lab_root: Path,
    repo_root: Path,
) -> pd.DataFrame:
    """Read expected chunk membership from the immutable chunk pool list."""

    export_id = str(chunk["export_id"])
    pool_list_path_raw = chunk.get("pool_list_path")
    if isinstance(pool_list_path_raw, str):
        pool_list_path = repo_root / pool_list_path_raw
        membership = pd.read_csv(pool_list_path)
    else:
        membership = _read_parquet(
            dataset_export_table_file_path(
                DATASET_ID,
                export_id,
                "raw",
                RAW_POOL_MEMBERSHIP_TABLE,
                ml_lab_root=ml_lab_root,
            )
        ).loc[:, ["pool_address"]]

    if "pool_address" not in membership.columns:
        raise FreshPumpSwapTnReadinessError(f"{export_id}: missing pool_address")
    result = membership.loc[:, ["pool_address"]].copy()
    result["pool_address"] = result["pool_address"].astype(str)
    result["chunk_export_id"] = export_id
    result["population_window_id"] = POPULATION_WINDOW_ID
    result["chunk_start_ts"] = str(chunk.get("population_start_ts", ""))
    result["chunk_end_ts"] = str(chunk.get("population_end_ts", ""))
    declared_count = int(cast(int, chunk["pool_count"]))
    if len(result) != declared_count:
        raise FreshPumpSwapTnReadinessError(
            f"{export_id}: chunk membership row count {len(result)} does not match "
            f"declared pool_count {declared_count}"
        )
    return result


def _expected_pull_ad_membership(
    chunk_manifest: dict[str, object],
    *,
    ml_lab_root: Path,
    repo_root: Path,
) -> pd.DataFrame:
    """Return expected Pull A-D pool/chunk membership."""

    frames = [
        _chunk_membership_frame(chunk, ml_lab_root=ml_lab_root, repo_root=repo_root)
        for chunk in _chunk_rows(chunk_manifest)
    ]
    expected = pd.concat(frames, ignore_index=True)
    _validate_unique_pool_chunk(expected, context="Pull A-D chunk manifest")
    return expected


def _pool_chunk_pairs(frame: pd.DataFrame) -> set[tuple[str, str]]:
    """Return pool/chunk pairs from one dataframe."""

    return set(
        zip(
            frame["pool_address"].astype(str),
            frame["chunk_export_id"].astype(str),
            strict=True,
        )
    )


def _assert_pool_chunk_equality(
    actual: pd.DataFrame,
    expected: pd.DataFrame,
    *,
    context: str,
) -> None:
    """Fail unless two frames have the same pool/chunk row set."""

    actual_pairs = _pool_chunk_pairs(actual)
    expected_pairs = _pool_chunk_pairs(expected)
    if actual_pairs == expected_pairs:
        return
    missing = sorted(expected_pairs - actual_pairs)[:10]
    extra = sorted(actual_pairs - expected_pairs)[:10]
    raise FreshPumpSwapTnReadinessError(
        f"{context} row-set mismatch: missing={missing}, extra={extra}"
    )


def _link_or_copy_file(source: Path, destination: Path) -> None:
    """Hardlink one immutable payload when possible, copying as a fallback."""

    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, destination)
    except OSError:
        shutil.copy2(source, destination)


def _source_export_ids(chunks: Sequence[dict[str, object]]) -> tuple[str, ...]:
    """Return source export ids from chunk rows."""

    return tuple(str(chunk["export_id"]) for chunk in chunks)


def _build_upstream_ref(
    manifest: DatasetExportManifest | LabelSourceManifest,
) -> UpstreamArtifactRef:
    """Return an upstream-artifact reference for a manifest."""

    return UpstreamArtifactRef(
        artifact_kind=manifest.artifact_kind,
        artifact_id=manifest.artifact_id,
        artifact_fingerprint=manifest.artifact_fingerprint,
    )


def _copy_partitioned_payloads(
    *,
    source_export_id: str,
    pool_addresses: Iterable[str],
    table_name: str,
    ml_lab_root: Path,
) -> None:
    """Compose one union partitioned raw table from source chunk payloads."""

    for pool_address in pool_addresses:
        source = dataset_export_table_partition_path(
            DATASET_ID,
            source_export_id,
            "raw",
            table_name,
            pool_address,
            ml_lab_root=ml_lab_root,
        )
        if not source.exists():
            raise FileNotFoundError(f"missing source partition: {source}")
        destination = dataset_export_table_partition_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            "raw",
            table_name,
            pool_address,
            ml_lab_root=ml_lab_root,
        )
        _link_or_copy_file(source, destination)


def _copy_representation_payloads(
    *,
    source_export_id: str,
    pool_addresses: Iterable[str],
    ml_lab_root: Path,
) -> None:
    """Compose the union dense-grid representation from source payloads."""

    for pool_address in pool_addresses:
        source = representation_pool_data_path(
            DATASET_ID,
            source_export_id,
            REPRESENTATION_ID,
            pool_address,
            ml_lab_root=ml_lab_root,
        )
        if not source.exists():
            raise FileNotFoundError(
                f"missing source representation partition: {source}"
            )
        destination = representation_pool_data_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            REPRESENTATION_ID,
            pool_address,
            ml_lab_root=ml_lab_root,
        )
        _link_or_copy_file(source, destination)


def _materialize_union_representation_manifest(
    *,
    union_manifest: DatasetExportManifest,
    source_representation_fingerprints: dict[str, str],
    row_count: int,
    ml_lab_root: Path,
    repo_root: Path,
) -> DerivedRepresentationManifest:
    """Write the derived-representation manifest for the logical union export."""

    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=SCRIPTS_ROOT / "materialize_fresh_pumpswap_tn_readiness.py",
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
            normalized_spec_payload={
                "dataset_id": DATASET_ID,
                "export_id": TN_UNION_EXPORT_ID,
                "representation_id": REPRESENTATION_ID,
                "source_kind": "pull_ad_chunk_representation_union_v1",
            },
            upstream_artifact_fingerprints={
                "dataset_export": union_manifest.artifact_fingerprint,
                **source_representation_fingerprints,
            },
            execution_parameters={
                "row_count": row_count,
                "source_export_ids": sorted(source_representation_fingerprints),
            },
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )
    manifest = DerivedRepresentationManifest(
        dataset_id=DATASET_ID,
        export_id=TN_UNION_EXPORT_ID,
        representation_id=REPRESENTATION_ID,
        source_export_id=TN_UNION_EXPORT_ID,
        representation_kind="dense_grid_15s",
        build_parameters={
            "composition": "pull_ad_chunk_hardlink_union_v1",
            "cadence_seconds": 15,
            "row_count": row_count,
            "source_export_ids": sorted(source_representation_fingerprints),
        },
        upstream_artifacts=(_build_upstream_ref(union_manifest),),
        produced_at_utc=utc_now_iso(),
        artifact_fingerprint=artifact_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    write_manifest(
        manifest,
        representation_manifest_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            REPRESENTATION_ID,
            ml_lab_root=ml_lab_root,
        ),
    )
    return manifest


def materialize_pull_ad_tn_union_export(
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> DatasetExportManifest:
    """Compose the immutable Pull A-D chunks into one logical union export."""

    chunk_manifest = _load_chunk_manifest(ml_lab_root=ml_lab_root)
    chunks = _chunk_rows(chunk_manifest)
    expected_membership = _expected_pull_ad_membership(
        chunk_manifest,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )

    legacy_population_path = population_view_data_path(ml_lab_root=ml_lab_root)
    legacy_population = _read_parquet(legacy_population_path)
    _assert_pool_chunk_equality(
        legacy_population.loc[:, ["pool_address", "chunk_export_id"]],
        expected_membership.loc[:, ["pool_address", "chunk_export_id"]],
        context="legacy Pull A-D population view vs chunk manifest",
    )

    union_root = dataset_export_path(
        DATASET_ID,
        TN_UNION_EXPORT_ID,
        ml_lab_root=ml_lab_root,
    )
    ensure_path_absent(union_root)
    union_root.mkdir(parents=True, exist_ok=False)

    membership_frames: list[pd.DataFrame] = []
    metadata_frames: list[pd.DataFrame] = []
    row_counts: Counter[str] = Counter()
    upstream_fingerprints: dict[str, str] = {}
    representation_fingerprints: dict[str, str] = {}
    representation_row_count = 0
    source_provenance_by_export: dict[str, object] = {}

    for chunk in chunks:
        export_id = str(chunk["export_id"])
        export_manifest = read_dataset_export_manifest(
            DATASET_ID,
            export_id,
            ml_lab_root=ml_lab_root,
        )
        upstream_fingerprints[f"dataset_export:{export_id}"] = (
            export_manifest.artifact_fingerprint
        )
        source_provenance_by_export[export_id] = export_manifest.source_provenance
        for table_name, count in export_manifest.row_counts.items():
            row_counts[table_name] += int(count)

        membership = _read_parquet(
            dataset_export_table_file_path(
                DATASET_ID,
                export_id,
                "raw",
                RAW_POOL_MEMBERSHIP_TABLE,
                ml_lab_root=ml_lab_root,
            )
        ).loc[:, ["pool_address"]]
        membership["pool_address"] = membership["pool_address"].astype(str)
        membership["chunk_export_id"] = export_id
        membership["population_window_id"] = POPULATION_WINDOW_ID
        membership_frames.append(membership)

        metadata = _read_parquet(
            dataset_export_table_file_path(
                DATASET_ID,
                export_id,
                "raw",
                RAW_POOL_METADATA_TABLE,
                ml_lab_root=ml_lab_root,
            )
        ).copy()
        metadata["chunk_export_id"] = export_id
        metadata_frames.append(metadata)

        pool_addresses = membership["pool_address"].astype(str).tolist()
        if RAW_WINDOWS_GRID_TABLE in export_manifest.source_table_names:
            _copy_partitioned_payloads(
                source_export_id=export_id,
                pool_addresses=pool_addresses,
                table_name=RAW_WINDOWS_GRID_TABLE,
                ml_lab_root=ml_lab_root,
            )
        if RAW_POOL_TIMESERIES_TABLE in export_manifest.source_table_names:
            _copy_partitioned_payloads(
                source_export_id=export_id,
                pool_addresses=pool_addresses,
                table_name=RAW_POOL_TIMESERIES_TABLE,
                ml_lab_root=ml_lab_root,
            )

        rep_manifest_path = representation_manifest_path(
            DATASET_ID,
            export_id,
            REPRESENTATION_ID,
            ml_lab_root=ml_lab_root,
        )
        if rep_manifest_path.exists():
            rep_manifest = read_manifest(rep_manifest_path)
            if not isinstance(rep_manifest, DerivedRepresentationManifest):
                raise FreshPumpSwapTnReadinessError(
                    f"{rep_manifest_path}: expected derived representation manifest"
                )
            representation_fingerprints[export_id] = rep_manifest.artifact_fingerprint
            representation_row_count += int(
                rep_manifest.build_parameters.get("row_count", 0)
            )
            _copy_representation_payloads(
                source_export_id=export_id,
                pool_addresses=pool_addresses,
                ml_lab_root=ml_lab_root,
            )

    membership_frame = pd.concat(membership_frames, ignore_index=True)
    metadata_frame = pd.concat(metadata_frames, ignore_index=True)
    _validate_unique_pool_chunk(membership_frame, context=TN_UNION_EXPORT_ID)
    _assert_pool_chunk_equality(
        membership_frame,
        expected_membership,
        context="logical union export vs chunk manifest",
    )
    row_counts[RAW_POOL_MEMBERSHIP_TABLE] = len(membership_frame)
    row_counts[RAW_POOL_METADATA_TABLE] = len(metadata_frame)

    write_parquet_dataframe(
        membership_frame,
        dataset_export_table_file_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            "raw",
            RAW_POOL_MEMBERSHIP_TABLE,
            ml_lab_root=ml_lab_root,
        ),
    )
    write_parquet_dataframe(
        metadata_frame,
        dataset_export_table_file_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            "raw",
            RAW_POOL_METADATA_TABLE,
            ml_lab_root=ml_lab_root,
        ),
    )
    membership_oracle_path = (
        dataset_export_path(DATASET_ID, TN_UNION_EXPORT_ID, ml_lab_root=ml_lab_root)
        / "membership_oracle.csv"
    )
    membership_frame.loc[:, ["pool_address"]].to_csv(
        membership_oracle_path, index=False
    )

    source_export_ids = _source_export_ids(chunks)
    source_table_names = tuple(sorted(row_counts))
    chunk_manifest_sha256 = _file_sha256(chunk_manifest_path(ml_lab_root=ml_lab_root))
    source_provenance = {
        "source_bundle_kind": "prod_db_dense_15s_v1",
        "closed_window_source": "volume_windows_15s",
        "state_source": "pool_timeseries",
        "state_join_policy": "asof_lte_window_end",
        "composition": "pull_ad_chunk_logical_union_v1",
        "source_export_ids": list(source_export_ids),
        "population_window_id": POPULATION_WINDOW_ID,
        "source_chunk_manifest_path": repo_relative_path(
            chunk_manifest_path(ml_lab_root=ml_lab_root).resolve(),
            repo_root=repo_root,
        ),
        "source_chunk_manifest_sha256": chunk_manifest_sha256,
        "source_chunk_provenance": source_provenance_by_export,
    }
    write_json_file(
        dataset_export_source_provenance_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            ml_lab_root=ml_lab_root,
        ),
        source_provenance,
    )

    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=SCRIPTS_ROOT / "materialize_fresh_pumpswap_tn_readiness.py",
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
            normalized_spec_payload={
                "dataset_id": DATASET_ID,
                "export_id": TN_UNION_EXPORT_ID,
                "source_export_ids": list(source_export_ids),
                "source_table_names": list(source_table_names),
            },
            upstream_artifact_fingerprints=upstream_fingerprints,
            execution_parameters={
                "row_counts": dict(sorted(row_counts.items())),
                "source_chunk_manifest_sha256": chunk_manifest_sha256,
                "population_window_id": POPULATION_WINDOW_ID,
            },
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )
    manifest = DatasetExportManifest(
        dataset_id=DATASET_ID,
        export_id=TN_UNION_EXPORT_ID,
        membership_oracle_path=repo_relative_path(
            membership_oracle_path.resolve(),
            repo_root=repo_root,
        ),
        row_counts=dict(sorted(row_counts.items())),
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
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            ml_lab_root=ml_lab_root,
        ),
    )

    if representation_fingerprints:
        if set(representation_fingerprints) != set(source_export_ids):
            missing = sorted(set(source_export_ids) - set(representation_fingerprints))
            raise FreshPumpSwapTnReadinessError(
                "cannot compose partial representation union; missing "
                f"source representations for {missing}"
            )
        _materialize_union_representation_manifest(
            union_manifest=manifest,
            source_representation_fingerprints=representation_fingerprints,
            row_count=representation_row_count,
            ml_lab_root=ml_lab_root,
            repo_root=repo_root,
        )
    return manifest


def _materialize_union_existing_label_source(
    *,
    union_manifest: DatasetExportManifest,
    chunk_manifest: dict[str, object],
    ml_lab_root: Path,
    repo_root: Path,
) -> LabelSourceManifest:
    """Create a union-export existing-label artifact from chunk label sources."""

    artifact_root = label_source_path(
        DATASET_ID,
        TN_UNION_EXPORT_ID,
        LABEL_SOURCE_ID,
        ml_lab_root=ml_lab_root,
    )
    ensure_path_absent(artifact_root)
    artifact_root.mkdir(parents=True, exist_ok=False)

    label_frames: list[pd.DataFrame] = []
    upstream_refs: list[UpstreamArtifactRef] = [_build_upstream_ref(union_manifest)]
    upstream_fingerprints = {"dataset_export": union_manifest.artifact_fingerprint}
    for chunk in _chunk_rows(chunk_manifest):
        export_id = str(chunk["export_id"])
        labels = _read_parquet(
            label_source_data_path(
                DATASET_ID,
                export_id,
                LABEL_SOURCE_ID,
                ml_lab_root=ml_lab_root,
            )
        )
        membership = _read_parquet(
            dataset_export_table_file_path(
                DATASET_ID,
                export_id,
                "raw",
                RAW_POOL_MEMBERSHIP_TABLE,
                ml_lab_root=ml_lab_root,
            )
        )
        matched = labels.loc[
            labels["pool_address"]
            .astype(str)
            .isin(set(membership["pool_address"].astype(str)))
        ].copy()
        label_frames.append(matched)

        source_manifest = read_manifest(
            label_source_manifest_path(
                DATASET_ID,
                export_id,
                LABEL_SOURCE_ID,
                ml_lab_root=ml_lab_root,
            )
        )
        if not isinstance(source_manifest, LabelSourceManifest):
            raise FreshPumpSwapTnReadinessError(
                f"{export_id}: expected label-source manifest for {LABEL_SOURCE_ID}"
            )
        upstream_refs.append(_build_upstream_ref(source_manifest))
        upstream_fingerprints[f"label_source:{export_id}"] = (
            source_manifest.artifact_fingerprint
        )

    normalized = pd.concat(label_frames, ignore_index=True)
    if normalized.empty:
        normalized = pd.DataFrame(
            columns=[
                "pool_address",
                "label_pool_date",
                "organic_manipulated_label",
                "organic_manipulated_comment",
            ]
        )
    normalized["pool_address"] = normalized["pool_address"].astype(str)
    if normalized["pool_address"].duplicated(keep=False).any():
        duplicates = sorted(
            normalized.loc[
                normalized["pool_address"].duplicated(keep=False), "pool_address"
            ]
            .astype(str)
            .unique()
            .tolist()
        )
        raise FreshPumpSwapTnReadinessError(
            f"union label source has duplicate pool addresses: {duplicates[:10]}"
        )
    normalized = normalized.loc[
        :,
        [
            "pool_address",
            "label_pool_date",
            "organic_manipulated_label",
            "organic_manipulated_comment",
        ],
    ].sort_values("pool_address", kind="mergesort")
    write_parquet_dataframe(
        normalized,
        label_source_data_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            LABEL_SOURCE_ID,
            ml_lab_root=ml_lab_root,
        ),
    )

    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=SCRIPTS_ROOT / "materialize_fresh_pumpswap_tn_readiness.py",
        producer_module_paths=(
            Path(__file__),
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "label_sources.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "bootstrap_common.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "paths.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "manifests.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "artifacts.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "fingerprints.py",
        ),
        repo_root=repo_root,
    )
    data_fingerprint = label_source_data_fingerprint(normalized)
    content_hash = _file_sha256(chunk_manifest_path(ml_lab_root=ml_lab_root))
    artifact_fingerprint = semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload={
                "label_source_id": LABEL_SOURCE_ID,
                "dataset_id": DATASET_ID,
                "export_id": TN_UNION_EXPORT_ID,
                "source_kind": "stitched_chunk_label_source_union_v1",
            },
            upstream_artifact_fingerprints=upstream_fingerprints,
            execution_parameters={
                "row_count": int(len(normalized)),
                "data_fingerprint": data_fingerprint,
            },
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )
    manifest = LabelSourceManifest(
        dataset_id=DATASET_ID,
        export_id=TN_UNION_EXPORT_ID,
        label_source_id=LABEL_SOURCE_ID,
        source_kind="stitched_chunk_label_source_union_v1",
        original_path=repo_relative_path(
            chunk_manifest_path(ml_lab_root=ml_lab_root).resolve(),
            repo_root=repo_root,
        ),
        content_hash=content_hash,
        data_fingerprint=data_fingerprint,
        join_key="pool_address",
        output_columns=(
            "label_pool_date",
            "organic_manipulated_label",
            "organic_manipulated_comment",
        ),
        column_mapping={
            "label_pool_date": "label_pool_date",
            "organic_manipulated_label": "organic_manipulated_label",
            "organic_manipulated_comment": "organic_manipulated_comment",
        },
        dedupe_policy="fail",
        parser_version="stitched_chunk_label_source_union_v1",
        upstream_artifacts=tuple(upstream_refs),
        row_count=int(len(normalized)),
        unmatched_row_count=0,
        produced_at_utc=utc_now_iso(),
        artifact_fingerprint=artifact_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    write_manifest(
        manifest,
        label_source_manifest_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            LABEL_SOURCE_ID,
            ml_lab_root=ml_lab_root,
        ),
    )
    return manifest


def _load_timing_profiles(
    timing_profile_source_path: Path,
) -> tuple[FreshPumpSwapTimingProfileSpec, ...]:
    """Load and validate the exact T+2/T+3/T+5 timing profile set."""

    source = load_timing_profile_source_file(timing_profile_source_path)
    if source.timing_profile_source_id != TN_TIMING_PROFILE_SOURCE_ID:
        raise FreshPumpSwapTnReadinessError(
            "unexpected timing_profile_source_id "
            f"{source.timing_profile_source_id!r}"
        )
    profiles = tuple(
        sorted(source.profiles, key=lambda profile: profile.decision_offset_minutes)
    )
    profile_ids = tuple(profile.timing_profile_id for profile in profiles)
    cutoffs = tuple(profile.decision_offset_minutes for profile in profiles)
    if profile_ids != TN_EXPECTED_PROFILE_IDS or cutoffs != TN_EXPECTED_CUTOFFS:
        raise FreshPumpSwapTnReadinessError(
            "T+n readiness v1 must contain exactly T+2/T+3/T+5 profiles"
        )
    return profiles


def _target_diagnostics_root(*, ml_lab_root: Path) -> Path:
    """Return the target diagnostics artifact root."""

    return (
        target_matrix_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            TN_TARGET_MATRIX_ID,
            ml_lab_root=ml_lab_root,
        )
        / "diagnostics"
        / TN_TARGET_DIAGNOSTICS_ID
    )


def _target_diagnostics_data_path(*, ml_lab_root: Path) -> Path:
    """Return the target diagnostics parquet path."""

    return (
        _target_diagnostics_root(ml_lab_root=ml_lab_root)
        / "data"
        / ("diagnostics.parquet")
    )


def _target_diagnostics_manifest_path(*, ml_lab_root: Path) -> Path:
    """Return the target diagnostics manifest path."""

    return _target_diagnostics_root(ml_lab_root=ml_lab_root) / "manifest.json"


def _target_diagnostics_summary_path(*, ml_lab_root: Path) -> Path:
    """Return the target diagnostics summary path."""

    return _target_diagnostics_root(ml_lab_root=ml_lab_root) / "summary.json"


def _target_null_reason_by_pool(
    *,
    target_recipe_path: Path,
    ml_lab_root: Path,
) -> dict[str, str]:
    """Return per-pool all-null target reasons from the target materializer."""

    recipe = load_target_recipe_file(target_recipe_path)
    export_manifest = read_dataset_export_manifest(
        DATASET_ID,
        TN_UNION_EXPORT_ID,
        ml_lab_root=ml_lab_root,
    )
    pool_metadata_map = _load_pool_metadata_map(
        dataset_id=DATASET_ID,
        export_id=TN_UNION_EXPORT_ID,
        ml_lab_root=ml_lab_root,
    )
    timestamp_alignment_tolerance = _target_input_alignment_tolerance(export_manifest)
    reasons: dict[str, str] = {}
    for pool_address in _load_pool_membership(
        dataset_id=DATASET_ID,
        export_id=TN_UNION_EXPORT_ID,
        ml_lab_root=ml_lab_root,
    ):
        pool_row = _compute_pool_targets(
            recipe,
            dataset_id=DATASET_ID,
            export_id=TN_UNION_EXPORT_ID,
            pool_address=pool_address,
            pool_metadata=pool_metadata_map.get(pool_address),
            timestamp_alignment_tolerance=timestamp_alignment_tolerance,
            ml_lab_root=ml_lab_root,
        )
        if pool_row.null_row_reason is not None:
            reasons[pool_address] = pool_row.null_row_reason
    return reasons


def _missing_reason(
    row: pd.Series,
    *,
    target_field: str,
    target_fields: Sequence[str],
    all_null_reason_by_pool: dict[str, str],
) -> str:
    """Return a stable missing-target reason for one target field."""

    if pd.notna(row[target_field]):
        return "not_missing"
    if all(pd.isna(row[field]) for field in target_fields):
        return all_null_reason_by_pool.get(
            str(row["pool_address"]),
            "all_profile_targets_missing_unclassified",
        )
    return "cutoff_specific_no_realizable_peak"


def _values_equal_with_nulls(left: pd.Series, right: pd.Series) -> pd.Series:
    """Return elementwise exact equality with NaN treated as equal."""

    return left.eq(right) | (left.isna() & right.isna())


def _stitched_v1_targets(
    chunk_manifest: dict[str, object],
    *,
    ml_lab_root: Path,
) -> pd.DataFrame:
    """Return v1 target rows stitched across Pull A-D chunks."""

    frames: list[pd.DataFrame] = []
    for chunk in _chunk_rows(chunk_manifest):
        export_id = str(chunk["export_id"])
        frame = _read_parquet(
            target_matrix_data_path(
                DATASET_ID,
                export_id,
                TARGET_MATRIX_ID,
                ml_lab_root=ml_lab_root,
            )
        ).loc[
            :,
            [
                "pool_address",
                "r_realizable_60s_at_2min",
                "r_realizable_60s_at_5min",
            ],
        ]
        frame["chunk_export_id"] = export_id
        frames.append(frame)
    stitched = pd.concat(frames, ignore_index=True)
    _validate_unique_pool_chunk(stitched, context="stitched v1 targets")
    return stitched


def materialize_fresh_pumpswap_tn_target_diagnostics(
    profiles: Sequence[FreshPumpSwapTimingProfileSpec],
    *,
    chunk_manifest: dict[str, object],
    target_recipe_path: Path,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    """Materialize row-level T+n target diagnostics and parity checks."""

    diagnostics_root = _target_diagnostics_root(ml_lab_root=ml_lab_root)
    ensure_path_absent(diagnostics_root)
    diagnostics_root.mkdir(parents=True, exist_ok=False)

    membership = _read_parquet(
        dataset_export_table_file_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            "raw",
            RAW_POOL_MEMBERSHIP_TABLE,
            ml_lab_root=ml_lab_root,
        )
    ).loc[:, ["pool_address", "chunk_export_id"]]
    _validate_unique_pool_chunk(membership, context="T+n union membership")
    targets = _read_parquet(
        target_matrix_data_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            TN_TARGET_MATRIX_ID,
            ml_lab_root=ml_lab_root,
        )
    )
    target_fields = [profile.target_field for profile in profiles]
    target_frame = membership.merge(targets, on="pool_address", validate="one_to_one")
    all_null_reason_by_pool = _target_null_reason_by_pool(
        target_recipe_path=target_recipe_path,
        ml_lab_root=ml_lab_root,
    )
    stitched_v1 = _stitched_v1_targets(chunk_manifest, ml_lab_root=ml_lab_root)
    _assert_pool_chunk_equality(
        target_frame.loc[:, ["pool_address", "chunk_export_id"]],
        stitched_v1.loc[:, ["pool_address", "chunk_export_id"]],
        context="v2 union target row set vs stitched v1 row set",
    )
    parity_join = target_frame.merge(
        stitched_v1,
        on=["pool_address", "chunk_export_id"],
        how="inner",
        suffixes=("_v2", "_v1"),
        validate="one_to_one",
    )
    parity_checks: dict[str, object] = {}
    for field in ("r_realizable_60s_at_2min", "r_realizable_60s_at_5min"):
        matches = _values_equal_with_nulls(
            parity_join[f"{field}_v2"],
            parity_join[f"{field}_v1"],
        )
        mismatch_count = int((~matches).sum())
        if mismatch_count:
            examples = parity_join.loc[
                ~matches,
                ["pool_address", "chunk_export_id", f"{field}_v2", f"{field}_v1"],
            ].head(10)
            raise FreshPumpSwapTnReadinessError(
                f"{field} v2 parity failed for {mismatch_count} rows: "
                f"{examples.to_dict(orient='records')}"
            )
        parity_checks[field] = {
            "matched": True,
            "row_count": int(len(parity_join)),
            "mismatch_count": mismatch_count,
        }

    rows: list[dict[str, object]] = []
    for profile in profiles:
        for row in target_frame.to_dict(orient="records"):
            target_value = row.get(profile.target_field)
            is_missing = bool(pd.isna(target_value))
            row_series = pd.Series(row)
            rows.append(
                {
                    "pool_address": str(row["pool_address"]),
                    "source_export_id": str(row["chunk_export_id"]),
                    "target_matrix_id": TN_TARGET_MATRIX_ID,
                    "target_field": profile.target_field,
                    "cutoff_minutes": profile.decision_offset_minutes,
                    "is_target_missing": is_missing,
                    "missing_target_reason": _missing_reason(
                        row_series,
                        target_field=profile.target_field,
                        target_fields=target_fields,
                        all_null_reason_by_pool=all_null_reason_by_pool,
                    ),
                    "target_input_alignment_status": (
                        "target_missing" if is_missing else "target_present"
                    ),
                }
            )
    diagnostics = pd.DataFrame(rows)
    write_parquet_dataframe(
        diagnostics,
        _target_diagnostics_data_path(ml_lab_root=ml_lab_root),
    )
    missing_counts = (
        diagnostics.groupby(
            [
                "target_field",
                "cutoff_minutes",
                "is_target_missing",
                "missing_target_reason",
            ],
            dropna=False,
        )
        .size()
        .reset_index(name="row_count")
        .sort_values(["target_field", "missing_target_reason"])
    )
    missing_counts_path = diagnostics_root / "missing_target_reason_counts.csv"
    missing_counts.to_csv(missing_counts_path, index=False)

    artifact_fingerprint = _frame_fingerprint(
        diagnostics,
        sort_columns=["target_field", "pool_address"],
    )
    summary = {
        "diagnostics_id": TN_TARGET_DIAGNOSTICS_ID,
        "row_count": int(len(diagnostics)),
        "target_fields": target_fields,
        "parity_checks": parity_checks,
        "missing_counts": missing_counts.to_dict(orient="records"),
        "all_null_reason_row_count": len(all_null_reason_by_pool),
    }
    manifest = {
        "schema_version": "v1",
        "artifact_kind": "target_diagnostics_sidecar",
        "dataset_id": DATASET_ID,
        "export_id": TN_UNION_EXPORT_ID,
        "target_matrix_id": TN_TARGET_MATRIX_ID,
        "diagnostics_id": TN_TARGET_DIAGNOSTICS_ID,
        "source_export_ids": _source_export_ids(_chunk_rows(chunk_manifest)),
        "row_count": int(len(diagnostics)),
        "data_path": repo_relative_path(
            _target_diagnostics_data_path(ml_lab_root=ml_lab_root).resolve(),
            repo_root=repo_root,
        ),
        "missing_counts_path": repo_relative_path(
            missing_counts_path.resolve(),
            repo_root=repo_root,
        ),
        "parity_checks": parity_checks,
        "all_null_reason_row_count": len(all_null_reason_by_pool),
        "artifact_fingerprint": artifact_fingerprint,
        "produced_at_utc": utc_now_iso(),
    }
    write_json_file(
        _target_diagnostics_manifest_path(ml_lab_root=ml_lab_root), manifest
    )
    write_json_file(_target_diagnostics_summary_path(ml_lab_root=ml_lab_root), summary)
    return manifest


def _normalize_label(value: object) -> str:
    """Normalize a trusted organic/manipulated/unclear label value."""

    return str(value).strip().lower() if pd.notna(value) else ""


def _bucket_for_profile(
    *,
    profile: FreshPumpSwapTimingProfileSpec,
    label: object,
    target_value: object,
    preserve_legacy_missing_bucket: bool,
) -> str:
    """Assign one timing-aware population bucket."""

    normalized_label = _normalize_label(label)
    target_numeric = pd.to_numeric(pd.Series([target_value]), errors="coerce").iloc[0]
    has_target = pd.notna(target_numeric)
    target_float = float(target_numeric) if has_target else float("nan")

    if not has_target and not preserve_legacy_missing_bucket:
        return "missing_target"
    if normalized_label == "organic":
        if (
            has_target
            and target_float >= profile.bucket_thresholds.original_labeled_winner_cutoff
        ):
            return "organic_winner"
        return "organic_labeled_below_winner_cutoff"
    if normalized_label == "manipulated":
        if (
            has_target
            and target_float >= profile.bucket_thresholds.original_labeled_winner_cutoff
        ):
            return "manipulated_winner"
        return "manipulated_labeled_below_winner_cutoff"
    if normalized_label == "unclear":
        return "unclear_labeled"
    if has_target and target_float >= profile.bucket_thresholds.near_winner:
        return "near_winner_unlabeled"
    if has_target and target_float >= profile.bucket_thresholds.hard_loser:
        return "hard_loser"
    if has_target and target_float >= profile.bucket_thresholds.medium_loser:
        return "medium_loser"
    return "easy_loser"


def _value_counts(series: pd.Series) -> dict[str, int]:
    """Return stable value counts with explicit unlabeled null handling."""

    counts = (
        series.fillna("unlabeled")
        .astype(str)
        .replace({"": "unlabeled"})
        .value_counts(dropna=False)
        .sort_index()
    )
    return {str(key): int(value) for key, value in counts.items()}


def _population_view_id(profile: FreshPumpSwapTimingProfileSpec) -> str:
    """Return the population view id for one timing profile."""

    return f"fresh_pumpswap_t{profile.decision_offset_minutes}_population_v1"


def _winner_cohort_view_id(profile: FreshPumpSwapTimingProfileSpec) -> str:
    """Return the winner-discriminator view id for one timing profile."""

    return f"fresh_pumpswap_t{profile.decision_offset_minutes}_winner_discriminator_v1"


def _research_view_root(view_id: str, *, ml_lab_root: Path) -> Path:
    """Return one Fresh PumpSwap research-view artifact root."""

    return (
        dataset_path(DATASET_ID, ml_lab_root=ml_lab_root) / "research_views" / view_id
    )


def _population_data_path(view_id: str, *, ml_lab_root: Path) -> Path:
    """Return one timing population parquet path."""

    return (
        _research_view_root(view_id, ml_lab_root=ml_lab_root)
        / "data"
        / ("population.parquet")
    )


def _cohort_data_path(view_id: str, *, ml_lab_root: Path) -> Path:
    """Return one timing winner-cohort parquet path."""

    return (
        _research_view_root(view_id, ml_lab_root=ml_lab_root)
        / "data"
        / ("cohort.parquet")
    )


def materialize_fresh_pumpswap_tn_populations(
    profiles: Sequence[FreshPumpSwapTimingProfileSpec],
    *,
    chunk_manifest: dict[str, object],
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> tuple[PopulationMaterializationResult, ...]:
    """Materialize timing-aware population views for T+2/T+3/T+5."""

    membership = _read_parquet(
        dataset_export_table_file_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            "raw",
            RAW_POOL_MEMBERSHIP_TABLE,
            ml_lab_root=ml_lab_root,
        )
    )
    metadata = _read_parquet(
        dataset_export_table_file_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            "raw",
            RAW_POOL_METADATA_TABLE,
            ml_lab_root=ml_lab_root,
        )
    )
    targets = _read_parquet(
        target_matrix_data_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            TN_TARGET_MATRIX_ID,
            ml_lab_root=ml_lab_root,
        )
    )
    labels = _read_parquet(
        label_source_data_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            LABEL_SOURCE_ID,
            ml_lab_root=ml_lab_root,
        )
    )
    diagnostics = _read_parquet(_target_diagnostics_data_path(ml_lab_root=ml_lab_root))
    expected_membership = _expected_pull_ad_membership(
        chunk_manifest,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )

    base = (
        membership.loc[
            :,
            [
                "pool_address",
                "chunk_export_id",
                "population_window_id",
            ],
        ]
        .merge(
            metadata.loc[:, ["pool_address", "created_time"]],
            on="pool_address",
            how="left",
            validate="one_to_one",
        )
        .merge(targets, on="pool_address", how="left", validate="one_to_one")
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
    base["created_time"] = pd.to_datetime(
        base["created_time"], utc=True, format="mixed"
    )
    chunk_bounds = expected_membership.loc[
        :, ["pool_address", "chunk_start_ts", "chunk_end_ts"]
    ]
    base = base.merge(
        chunk_bounds, on="pool_address", how="left", validate="one_to_one"
    )

    results: list[PopulationMaterializationResult] = []
    for profile in profiles:
        view_id = _population_view_id(profile)
        view_root = _research_view_root(view_id, ml_lab_root=ml_lab_root)
        ensure_path_absent(view_root)
        view_root.mkdir(parents=True, exist_ok=False)

        target_diagnostics = diagnostics.loc[
            diagnostics["target_field"].eq(profile.target_field),
            [
                "pool_address",
                "is_target_missing",
                "missing_target_reason",
            ],
        ]
        frame = base.merge(
            target_diagnostics,
            on="pool_address",
            how="left",
            validate="one_to_one",
        ).copy()
        frame["timing_profile_id"] = profile.timing_profile_id
        frame["decision_offset_minutes"] = profile.decision_offset_minutes
        frame["feature_cutoff_minutes"] = profile.feature_cutoff_minutes
        frame["target_matrix_id"] = TN_TARGET_MATRIX_ID
        frame["target_field"] = profile.target_field
        frame["target_value"] = pd.to_numeric(
            frame[profile.target_field], errors="coerce"
        )
        preserve_legacy_missing_bucket = profile.decision_offset_minutes == 2
        frame["population_bucket"] = [
            _bucket_for_profile(
                profile=profile,
                label=label,
                target_value=target_value,
                preserve_legacy_missing_bucket=preserve_legacy_missing_bucket,
            )
            for label, target_value in zip(
                frame["organic_manipulated_label"],
                frame["target_value"],
                strict=True,
            )
        ]
        frame["created_time"] = frame["created_time"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        output_columns = [
            "pool_address",
            "created_time",
            "population_window_id",
            "chunk_export_id",
            "chunk_start_ts",
            "chunk_end_ts",
            "timing_profile_id",
            "decision_offset_minutes",
            "feature_cutoff_minutes",
            "target_matrix_id",
            "target_field",
            profile.target_field,
            "target_value",
            "is_target_missing",
            "missing_target_reason",
            "organic_manipulated_label",
            "organic_manipulated_comment",
            "label_pool_date",
            "population_bucket",
        ]
        frame = frame.loc[:, output_columns].sort_values(
            ["created_time", "pool_address"], kind="mergesort"
        )
        _assert_pool_chunk_equality(
            frame.loc[:, ["pool_address", "chunk_export_id"]],
            expected_membership,
            context=f"{view_id} denominator vs Pull A-D manifest",
        )
        write_parquet_dataframe(
            frame, _population_data_path(view_id, ml_lab_root=ml_lab_root)
        )

        label_counts = _value_counts(frame["organic_manipulated_label"])
        bucket_counts = _value_counts(frame["population_bucket"])
        missing_counts = _value_counts(frame["missing_target_reason"])
        manifest = {
            "schema_version": "v1",
            "artifact_kind": "fresh_pumpswap_timing_population_view",
            "dataset_id": DATASET_ID,
            "export_id": TN_UNION_EXPORT_ID,
            "population_view_id": view_id,
            "population_window_id": POPULATION_WINDOW_ID,
            "timing_profile_id": profile.timing_profile_id,
            "decision_offset_minutes": profile.decision_offset_minutes,
            "feature_cutoff_minutes": profile.feature_cutoff_minutes,
            "closed_window_count": profile.closed_window_count,
            "target_matrix_id": TN_TARGET_MATRIX_ID,
            "target_field": profile.target_field,
            "winner_floor": profile.winner_floor,
            "bucket_thresholds": profile.bucket_thresholds.model_dump(mode="json"),
            "preserve_legacy_missing_bucket": preserve_legacy_missing_bucket,
            "row_count": int(len(frame)),
            "label_counts": label_counts,
            "bucket_counts": bucket_counts,
            "missing_target_reason_counts": missing_counts,
            "output_columns": list(frame.columns),
            "data_path": repo_relative_path(
                _population_data_path(view_id, ml_lab_root=ml_lab_root).resolve(),
                repo_root=repo_root,
            ),
            "artifact_fingerprint": _frame_fingerprint(
                frame,
                sort_columns=["pool_address"],
            ),
            "produced_at_utc": utc_now_iso(),
        }
        summary = {
            "row_count": int(len(frame)),
            "label_counts": label_counts,
            "bucket_counts": bucket_counts,
            "missing_target_reason_counts": missing_counts,
        }
        write_json_file(view_root / "manifest.json", manifest)
        write_json_file(view_root / "summary.json", summary)
        results.append(
            PopulationMaterializationResult(
                profile=profile,
                view_id=view_id,
                frame=frame,
                manifest=manifest,
            )
        )

    _validate_t2_population_parity(results, ml_lab_root=ml_lab_root)
    return tuple(results)


def _validate_t2_population_parity(
    results: Sequence[PopulationMaterializationResult],
    *,
    ml_lab_root: Path,
) -> None:
    """Validate shared-column parity between legacy and sibling T+2 views."""

    t2_result = next(
        result for result in results if result.profile.decision_offset_minutes == 2
    )
    legacy = _read_parquet(population_view_data_path(ml_lab_root=ml_lab_root))
    sibling = t2_result.frame.copy()
    shared_columns = [
        "pool_address",
        "created_time",
        "population_window_id",
        "chunk_export_id",
        "r_realizable_60s_at_2min",
        "organic_manipulated_label",
        "organic_manipulated_comment",
        "label_pool_date",
        "population_bucket",
    ]
    joined = legacy.loc[:, shared_columns].merge(
        sibling.loc[:, shared_columns],
        on=["pool_address", "chunk_export_id"],
        how="inner",
        suffixes=("_legacy", "_tn"),
        validate="one_to_one",
    )
    if len(joined) != len(legacy):
        raise FreshPumpSwapTnReadinessError("T+2 population parity row-set mismatch")
    for column in shared_columns:
        if column in {"pool_address", "chunk_export_id"}:
            continue
        left = joined[f"{column}_legacy"]
        right = joined[f"{column}_tn"]
        matches = _values_equal_with_nulls(left, right)
        if not bool(matches.all()):
            mismatch_count = int((~matches).sum())
            raise FreshPumpSwapTnReadinessError(
                f"T+2 population parity failed for {column}: {mismatch_count} rows"
            )


def materialize_fresh_pumpswap_tn_winner_cohorts(
    population_results: Sequence[PopulationMaterializationResult],
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> tuple[dict[str, object], ...]:
    """Materialize timing-aware organic-vs-manipulated winner cohorts."""

    manifests: list[dict[str, object]] = []
    for result in population_results:
        profile = result.profile
        view_id = _winner_cohort_view_id(profile)
        output_root = _research_view_root(view_id, ml_lab_root=ml_lab_root)
        ensure_path_absent(output_root)
        output_root.mkdir(parents=True, exist_ok=False)

        population = result.frame.copy()
        normalized_label = (
            population["organic_manipulated_label"]
            .fillna("")
            .astype(str)
            .str.strip()
            .str.lower()
        )
        target_value = pd.to_numeric(population["target_value"], errors="coerce")
        included_mask = (
            normalized_label.isin(WINNER_DISCRIMINATOR_LABELS)
            & target_value.notna()
            & target_value.ge(profile.winner_floor)
        )
        cohort = population.loc[included_mask].copy()
        cohort["winner_discriminator_selection_rule_id"] = view_id
        cohort["winner_discriminator_r_floor"] = profile.winner_floor
        cohort["winner_discriminator_class"] = normalized_label.loc[
            included_mask
        ].to_numpy()
        cohort["winner_discriminator_binary_label"] = (
            cohort["winner_discriminator_class"].eq("organic").astype(int)
        )
        if cohort["is_target_missing"].any():
            raise FreshPumpSwapTnReadinessError(
                f"{view_id}: winner cohort includes missing-target rows"
            )
        cohort = cohort.sort_values(
            ["winner_discriminator_class", "target_value", "pool_address"],
            ascending=[True, False, True],
        ).reset_index(drop=True)
        output_columns = [
            "pool_address",
            "created_time",
            "population_window_id",
            "chunk_export_id",
            "timing_profile_id",
            "decision_offset_minutes",
            "feature_cutoff_minutes",
            "target_matrix_id",
            "target_field",
            profile.target_field,
            "target_value",
            "is_target_missing",
            "missing_target_reason",
            "organic_manipulated_label",
            "organic_manipulated_comment",
            "label_pool_date",
            "population_bucket",
            "winner_discriminator_selection_rule_id",
            "winner_discriminator_r_floor",
            "winner_discriminator_class",
            "winner_discriminator_binary_label",
        ]
        cohort = cohort.loc[:, output_columns]
        write_parquet_dataframe(
            cohort, _cohort_data_path(view_id, ml_lab_root=ml_lab_root)
        )
        label_counts = _value_counts(cohort["winner_discriminator_class"])
        summary = {
            "source_row_count": int(len(population)),
            "included_row_count": int(len(cohort)),
            "included_label_counts": label_counts,
            "included_null_target_count": int(cohort["target_value"].isna().sum()),
            "included_unlabeled_count": int(
                (
                    ~cohort["winner_discriminator_class"].isin(
                        WINNER_DISCRIMINATOR_LABELS
                    )
                ).sum()
            ),
        }
        manifest = {
            "schema_version": "v1",
            "artifact_kind": "fresh_pumpswap_timing_winner_discriminator_cohort",
            "dataset_id": DATASET_ID,
            "export_id": TN_UNION_EXPORT_ID,
            "source_population_view_id": result.view_id,
            "cohort_view_id": view_id,
            "timing_profile_id": profile.timing_profile_id,
            "target_field": profile.target_field,
            "target_matrix_id": TN_TARGET_MATRIX_ID,
            "practical_winner_floor": profile.winner_floor,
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
                "target_floor_inclusive": profile.winner_floor,
            },
            "summary": summary,
            "output_columns": list(cohort.columns),
            "data_path": repo_relative_path(
                _cohort_data_path(view_id, ml_lab_root=ml_lab_root).resolve(),
                repo_root=repo_root,
            ),
            "artifact_fingerprint": _frame_fingerprint(
                cohort,
                sort_columns=["pool_address"],
            ),
            "produced_at_utc": utc_now_iso(),
        }
        write_json_file(output_root / "manifest.json", manifest)
        write_json_file(output_root / "summary.json", summary)
        manifests.append(manifest)
    return tuple(manifests)


def _wide_population_frame(
    population_results: Sequence[PopulationMaterializationResult],
) -> pd.DataFrame:
    """Return one wide per-pool timing comparison frame."""

    base_columns = [
        "pool_address",
        "created_time",
        "population_window_id",
        "chunk_export_id",
        "organic_manipulated_label",
        "organic_manipulated_comment",
        "label_pool_date",
    ]
    t2 = next(
        result
        for result in population_results
        if result.profile.decision_offset_minutes == 2
    )
    wide = t2.frame.loc[:, base_columns].copy()
    for result in population_results:
        suffix = f"t{result.profile.decision_offset_minutes}"
        piece = result.frame.loc[
            :,
            [
                "pool_address",
                "target_value",
                "population_bucket",
                "is_target_missing",
                "missing_target_reason",
            ],
        ].rename(
            columns={
                "target_value": f"target_{suffix}",
                "population_bucket": f"{suffix}_population_bucket",
                "is_target_missing": f"is_target_missing_{suffix}",
                "missing_target_reason": f"missing_target_reason_{suffix}",
            }
        )
        wide = wide.merge(piece, on="pool_address", how="left", validate="one_to_one")
    wide["remaining_upside_delta_t3_vs_t2"] = wide["target_t3"] - wide["target_t2"]
    wide["remaining_upside_delta_t5_vs_t2"] = wide["target_t5"] - wide["target_t2"]
    return wide


def _trusted_label_mask(frame: pd.DataFrame) -> pd.Series:
    """Return rows with trusted existing labels."""

    return (
        frame["organic_manipulated_label"]
        .fillna("")
        .astype(str)
        .str.strip()
        .str.lower()
        .isin(TN_TRUSTED_LABELS)
    )


def _migration_counts(
    wide: pd.DataFrame,
    *,
    profile_suffix: str,
    winner_floor: float,
) -> dict[str, int]:
    """Return winner gained/lost counts against T+2 for one later profile."""

    t2_winner = wide["target_t2"].notna() & wide["target_t2"].ge(winner_floor)
    later = wide[f"target_{profile_suffix}"]
    later_winner = later.notna() & later.ge(winner_floor)
    return {
        "winner_like_gained_vs_t2": int((~t2_winner & later_winner).sum()),
        "winner_like_lost_vs_t2": int((t2_winner & ~later_winner).sum()),
        "winner_like_shared_with_t2": int((t2_winner & later_winner).sum()),
    }


def materialize_fresh_pumpswap_tn_migration_report(
    population_results: Sequence[PopulationMaterializationResult],
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    """Materialize the static T+2/T+3/T+5 migration report artifact."""

    report_root = _research_view_root(TN_MIGRATION_REPORT_ID, ml_lab_root=ml_lab_root)
    ensure_path_absent(report_root)
    report_root.mkdir(parents=True, exist_ok=False)
    wide = _wide_population_frame(population_results)
    write_parquet_dataframe(wide, report_root / "data" / "migration.parquet")

    bucket_tables: list[pd.DataFrame] = []
    for later_suffix in ("t3", "t5"):
        table = (
            wide.groupby(
                ["t2_population_bucket", f"{later_suffix}_population_bucket"],
                dropna=False,
            )
            .size()
            .reset_index(name="row_count")
            .rename(
                columns={f"{later_suffix}_population_bucket": "to_population_bucket"}
            )
        )
        table["from_timing_profile"] = "fresh_pumpswap_t2_v1"
        table["to_timing_profile"] = f"fresh_pumpswap_{later_suffix}_v1"
        table = table.rename(columns={"t2_population_bucket": "from_population_bucket"})
        bucket_tables.append(table)
    bucket_migration = pd.concat(bucket_tables, ignore_index=True).loc[
        :,
        [
            "from_timing_profile",
            "to_timing_profile",
            "from_population_bucket",
            "to_population_bucket",
            "row_count",
        ],
    ]
    bucket_migration_path = report_root / "bucket_migration.csv"
    bucket_migration.to_csv(bucket_migration_path, index=False)

    target_columns_path = report_root / "target_columns.csv"
    wide.loc[
        :,
        [
            "pool_address",
            "chunk_export_id",
            "target_t2",
            "target_t3",
            "target_t5",
            "remaining_upside_delta_t3_vs_t2",
            "remaining_upside_delta_t5_vs_t2",
            "organic_manipulated_label",
            "t2_population_bucket",
            "t3_population_bucket",
            "t5_population_bucket",
        ],
    ].to_csv(target_columns_path, index=False)

    winner_floor = next(iter(population_results)).profile.winner_floor
    trusted = _trusted_label_mask(wide)
    label_values = (
        wide["organic_manipulated_label"].fillna("").astype(str).str.strip().str.lower()
    )
    profile_summaries: dict[str, object] = {}
    for result in population_results:
        suffix = f"t{result.profile.decision_offset_minutes}"
        target = wide[f"target_{suffix}"]
        winner_like = target.notna() & target.ge(winner_floor)
        near_actionable = target.notna() & target.ge(winner_floor)
        profile_summaries[result.profile.timing_profile_id] = {
            "denominator_row_count": int(len(wide)),
            "denominator_mismatch": False,
            "outcome_winner_like_count": int(winner_like.sum()),
            "clean_organic_winner_count": int(
                (winner_like & label_values.eq("organic")).sum()
            ),
            "manipulated_winner_count": int(
                (winner_like & label_values.eq("manipulated")).sum()
            ),
            "unclear_labeled_count": int(label_values.eq("unclear").sum()),
            "unlabeled_near_actionable_count": int((near_actionable & ~trusted).sum()),
            "missing_target_count": int(wide[f"is_target_missing_{suffix}"].sum()),
            "bucket_counts": _value_counts(wide[f"{suffix}_population_bucket"]),
        }

    missing_diagnostics = _read_parquet(
        _target_diagnostics_data_path(ml_lab_root=ml_lab_root)
    )
    missing_counts = (
        missing_diagnostics.groupby(
            ["target_field", "cutoff_minutes", "missing_target_reason"],
            dropna=False,
        )
        .size()
        .reset_index(name="row_count")
        .to_dict(orient="records")
    )
    trusted_counts = _value_counts(wide["organic_manipulated_label"])
    summary = {
        "report_id": TN_MIGRATION_REPORT_ID,
        "row_count": int(len(wide)),
        "denominator_preservation": {
            result.profile.timing_profile_id: int(len(result.frame))
            for result in population_results
        },
        "winner_migration": {
            "fresh_pumpswap_t3_v1": _migration_counts(
                wide,
                profile_suffix="t3",
                winner_floor=winner_floor,
            ),
            "fresh_pumpswap_t5_v1": _migration_counts(
                wide,
                profile_suffix="t5",
                winner_floor=winner_floor,
            ),
        },
        "profile_summaries": profile_summaries,
        "target_missing_counts": missing_counts,
        "trusted_label_reuse_counts": trusted_counts,
        "trusted_labels_reused_count": int(trusted.sum()),
        "label_missing_count": int((~trusted).sum()),
        "unclear_reused_count": int(label_values.eq("unclear").sum()),
    }
    manifest = {
        "schema_version": "v1",
        "artifact_kind": "fresh_pumpswap_tn_migration_report",
        "dataset_id": DATASET_ID,
        "export_id": TN_UNION_EXPORT_ID,
        "report_id": TN_MIGRATION_REPORT_ID,
        "target_matrix_id": TN_TARGET_MATRIX_ID,
        "row_count": int(len(wide)),
        "summary": summary,
        "data_path": repo_relative_path(
            (report_root / "data" / "migration.parquet").resolve(),
            repo_root=repo_root,
        ),
        "bucket_migration_path": repo_relative_path(
            bucket_migration_path.resolve(),
            repo_root=repo_root,
        ),
        "target_columns_path": repo_relative_path(
            target_columns_path.resolve(),
            repo_root=repo_root,
        ),
        "artifact_fingerprint": _frame_fingerprint(
            wide,
            sort_columns=["pool_address"],
        ),
        "produced_at_utc": utc_now_iso(),
    }
    write_json_file(report_root / "summary.json", summary)
    write_json_file(report_root / "manifest.json", manifest)
    return manifest


def _pipe(values: Iterable[object]) -> str:
    """Return a stable pipe-delimited string from values."""

    return "|".join(str(value) for value in values if str(value) != "")


def _queue_candidate_reasons(row: pd.Series) -> list[str]:
    """Return manual-queue candidate reasons for one unlabeled pool."""

    t2 = row["target_t2"]
    t3 = row["target_t3"]
    t5 = row["target_t5"]
    later_values = [value for value in (t3, t5) if pd.notna(value)]
    if not later_values:
        return []
    later_actionable = any(value >= 3.49 for value in later_values)
    if not later_actionable:
        return []
    winner_like = any(value >= 3.78069219681134 for value in later_values)
    near_actionable = (not winner_like) and any(value >= 3.49 for value in later_values)
    migrated = (pd.isna(t2) or float(t2) < 3.49) and any(
        value >= 3.49 for value in later_values
    )
    reasons: list[str] = []
    if winner_like and (pd.isna(t2) or float(t2) < 3.78069219681134):
        reasons.append("new_winner_like_vs_t2")
        reasons.append("winner_like_only_at_later_timing")
    elif winner_like:
        reasons.append("later_winner_like_unlabeled")
    if near_actionable:
        reasons.append("near_actionable_unlabeled")
    if migrated:
        reasons.append("bucket_migrated_toward_actionable")
    return reasons


def materialize_fresh_pumpswap_tn_manual_delta_review_queue(
    population_results: Sequence[PopulationMaterializationResult],
    *,
    label_view_manifest_fingerprint: str,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    """Materialize the pool-address-grained manual delta review queue."""

    queue_root = review_queue_path(
        DATASET_ID,
        TN_MANUAL_DELTA_REVIEW_ID,
        ml_lab_root=ml_lab_root,
    )
    ensure_path_absent(queue_root)
    queue_root.mkdir(parents=True, exist_ok=False)

    wide = _wide_population_frame(population_results)
    trusted = _trusted_label_mask(wide)
    queue_base = wide.loc[~trusted].copy()
    queue_base["candidate_reasons_list"] = [
        _queue_candidate_reasons(row) for _, row in queue_base.iterrows()
    ]
    queue_base = queue_base.loc[queue_base["candidate_reasons_list"].map(bool)].copy()

    target_fields_by_suffix = {
        "t3": "r_realizable_60s_at_3min",
        "t5": "r_realizable_60s_at_5min",
    }
    records: list[dict[str, object]] = []
    for _, row in queue_base.iterrows():
        triggered_suffixes = [
            suffix
            for suffix in ("t3", "t5")
            if pd.notna(row[f"target_{suffix}"])
            and float(row[f"target_{suffix}"]) >= 3.49
        ]
        timing_ids = [f"fresh_pumpswap_{suffix}_v1" for suffix in triggered_suffixes]
        decision_offsets = [suffix.removeprefix("t") for suffix in triggered_suffixes]
        target_fields = [
            target_fields_by_suffix[suffix] for suffix in triggered_suffixes
        ]
        later_values = [
            float(row[f"target_{suffix}"])
            for suffix in ("t3", "t5")
            if pd.notna(row[f"target_{suffix}"])
        ]
        records.append(
            {
                "review_queue_id": TN_MANUAL_DELTA_REVIEW_ID,
                "pool_address": row["pool_address"],
                "created_time": row["created_time"],
                "timing_profile_ids": _pipe(timing_ids),
                "decision_offset_minutes_list": _pipe(decision_offsets),
                "target_fields": _pipe(target_fields),
                "max_target_value": max(later_values) if later_values else None,
                "winner_floor": 3.49,
                "original_labeled_winner_cutoff": 3.78069219681134,
                "candidate_reasons": _pipe(row["candidate_reasons_list"]),
                "r_realizable_60s_at_2min": row["target_t2"],
                "r_realizable_60s_at_3min": row["target_t3"],
                "r_realizable_60s_at_5min": row["target_t5"],
                "t2_population_bucket": row["t2_population_bucket"],
                "t3_population_bucket": row["t3_population_bucket"],
                "t5_population_bucket": row["t5_population_bucket"],
                "remaining_upside_delta_t3_vs_t2": row[
                    "remaining_upside_delta_t3_vs_t2"
                ],
                "remaining_upside_delta_t5_vs_t2": row[
                    "remaining_upside_delta_t5_vs_t2"
                ],
                "existing_label_value": row["organic_manipulated_label"],
                "existing_label_source_id": LABEL_SOURCE_ID,
                "existing_label_comment": row["organic_manipulated_comment"],
                "label_reuse_status": "manual_delta_required",
                "evidence_path": "",
                "evidence_missing": True,
            }
        )

    queue = pd.DataFrame(
        records,
        columns=[
            column for column in TN_REQUIRED_REVIEW_COLUMNS if column != "queue_rank"
        ],
    )
    if queue.empty:
        queue = pd.DataFrame(columns=list(TN_REQUIRED_REVIEW_COLUMNS))
    else:
        queue = queue.sort_values(
            ["max_target_value", "pool_address"],
            ascending=[False, True],
            kind="mergesort",
        ).reset_index(drop=True)
        queue.insert(0, "queue_rank", range(1, len(queue) + 1))
        queue = queue.loc[:, list(TN_REQUIRED_REVIEW_COLUMNS)]
    if queue["pool_address"].astype(str).duplicated(keep=False).any():
        raise FreshPumpSwapTnReadinessError(
            "manual delta queue duplicated pool_address"
        )
    write_parquet_dataframe(
        queue,
        review_queue_data_path(
            DATASET_ID,
            TN_MANUAL_DELTA_REVIEW_ID,
            ml_lab_root=ml_lab_root,
        ),
    )
    queue_csv_path = queue_root / "queue.csv"
    queue.to_csv(queue_csv_path, index=False)

    union_manifest = read_dataset_export_manifest(
        DATASET_ID,
        TN_UNION_EXPORT_ID,
        ml_lab_root=ml_lab_root,
    )
    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=SCRIPTS_ROOT / "materialize_fresh_pumpswap_tn_readiness.py",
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
    artifact_fingerprint = _frame_fingerprint(
        queue,
        sort_columns=["pool_address"] if not queue.empty else ["review_queue_id"],
    )
    manifest = ReviewQueueManifest(
        dataset_id=DATASET_ID,
        export_id=TN_UNION_EXPORT_ID,
        review_queue_id=TN_MANUAL_DELTA_REVIEW_ID,
        label_view_id=TN_LABEL_VIEW_ID,
        selection_predicates=(
            "trusted existing organic/manipulated/unclear label is missing",
            "any non-missing T+3/T+5 target >= 3.49",
        ),
        priority_fields=("max_target_value:desc", "pool_address:asc"),
        summary_fields=TN_REQUIRED_REVIEW_COLUMNS,
        evidence_policy="linked_bundle_if_available",
        evidence_missing_count=(
            int(queue["evidence_missing"].sum()) if not queue.empty else 0
        ),
        upstream_artifacts=(
            UpstreamArtifactRef(
                artifact_kind="dataset_export",
                artifact_id=TN_UNION_EXPORT_ID,
                artifact_fingerprint=union_manifest.artifact_fingerprint,
            ),
            UpstreamArtifactRef(
                artifact_kind="label_view",
                artifact_id=TN_LABEL_VIEW_ID,
                artifact_fingerprint=label_view_manifest_fingerprint,
            ),
        ),
        row_count=int(len(queue)),
        produced_at_utc=utc_now_iso(),
        artifact_fingerprint=artifact_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    write_manifest(
        manifest,
        review_queue_manifest_path(
            DATASET_ID,
            TN_MANUAL_DELTA_REVIEW_ID,
            ml_lab_root=ml_lab_root,
        ),
    )
    label_values = (
        wide["organic_manipulated_label"].fillna("").astype(str).str.strip().str.lower()
    )
    summary = {
        "review_queue_id": TN_MANUAL_DELTA_REVIEW_ID,
        "row_count": int(len(queue)),
        "queue_csv_path": repo_relative_path(
            queue_csv_path.resolve(), repo_root=repo_root
        ),
        "trusted_labels_reused_count": int(trusted.sum()),
        "queue_required_count": int(len(queue)),
        "label_missing_count": int((~trusted).sum()),
        "unclear_reused_count": int(label_values.eq("unclear").sum()),
        "candidate_reason_counts": (
            Counter(
                reason
                for reasons in queue.get("candidate_reasons", pd.Series(dtype=str))
                .fillna("")
                .astype(str)
                for reason in reasons.split("|")
                if reason
            )
        ),
    }
    summary["candidate_reason_counts"] = dict(
        sorted(cast(Counter[str], summary["candidate_reason_counts"]).items())
    )
    write_json_file(queue_root / "summary.json", summary)
    return manifest.model_dump(mode="json", exclude_none=True)


def _normal_label_series(series: pd.Series) -> pd.Series:
    """Normalize label-like string values with blanks preserved as missing."""

    return series.fillna("").astype(str).str.strip().str.lower()


def _validate_manual_delta_labels(frame: pd.DataFrame) -> None:
    """Validate imported manual delta labels before resolution."""

    missing_columns = sorted(
        {"pool_address", *TN_MANUAL_DELTA_COLUMNS} - set(frame.columns)
    )
    if missing_columns:
        raise FreshPumpSwapTnReadinessError(
            f"manual delta labels missing columns: {missing_columns}"
        )
    if frame["pool_address"].astype(str).duplicated(keep=False).any():
        raise FreshPumpSwapTnReadinessError(
            "manual delta labels contain duplicate pool_address rows"
        )
    manual_labels = _normal_label_series(frame["tn_manual_label"])
    invalid = sorted(
        set(manual_labels.loc[manual_labels.ne("")]) - set(TN_TRUSTED_LABELS)
    )
    if invalid:
        raise FreshPumpSwapTnReadinessError(
            f"manual delta labels contain unsupported values: {invalid}"
        )


def _resolved_label_frame(
    *,
    winner_floor: float,
    ml_lab_root: Path,
) -> pd.DataFrame:
    """Return the post-review resolved T+n label frame."""

    membership = _read_parquet(
        dataset_export_table_file_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            "raw",
            RAW_POOL_MEMBERSHIP_TABLE,
            ml_lab_root=ml_lab_root,
        )
    ).loc[:, ["pool_address"]]
    targets = _read_parquet(
        target_matrix_data_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            TN_TARGET_MATRIX_ID,
            ml_lab_root=ml_lab_root,
        )
    )
    existing_labels = _read_parquet(
        label_source_data_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            LABEL_SOURCE_ID,
            ml_lab_root=ml_lab_root,
        )
    )
    delta_labels = _read_parquet(
        label_source_data_path(
            DATASET_ID,
            TN_UNION_EXPORT_ID,
            TN_MANUAL_DELTA_LABEL_SOURCE_ID,
            ml_lab_root=ml_lab_root,
        )
    )
    _validate_manual_delta_labels(delta_labels)

    frame = (
        membership.merge(targets, on="pool_address", how="left", validate="one_to_one")
        .merge(
            existing_labels.loc[
                :,
                [
                    "pool_address",
                    "organic_manipulated_label",
                    "organic_manipulated_comment",
                ],
            ],
            on="pool_address",
            how="left",
            validate="one_to_one",
        )
        .merge(
            delta_labels.loc[:, ["pool_address", *TN_MANUAL_DELTA_COLUMNS]],
            on="pool_address",
            how="left",
            validate="one_to_one",
        )
    )
    existing_normalized = _normal_label_series(frame["organic_manipulated_label"])
    manual_normalized = _normal_label_series(frame["tn_manual_label"])
    existing_trusted = existing_normalized.isin(TN_TRUSTED_LABELS)
    manual_present = manual_normalized.ne("")
    conflict_mask = existing_trusted & manual_present
    if conflict_mask.any():
        examples = (
            frame.loc[
                conflict_mask,
                ["pool_address", "organic_manipulated_label", "tn_manual_label"],
            ]
            .head(10)
            .to_dict(orient="records")
        )
        raise FreshPumpSwapTnReadinessError(
            "manual delta labels may fill only rows with no trusted existing label; "
            f"conflicts={examples}"
        )

    frame["tn_resolved_organic_manipulated_label"] = None
    frame.loc[existing_trusted, "tn_resolved_organic_manipulated_label"] = (
        existing_normalized.loc[existing_trusted]
    )
    delta_fill = ~existing_trusted & manual_present
    frame.loc[delta_fill, "tn_resolved_organic_manipulated_label"] = (
        manual_normalized.loc[delta_fill]
    )
    frame["tn_resolved_label_source"] = "missing"
    frame.loc[existing_trusted, "tn_resolved_label_source"] = "existing"
    frame.loc[delta_fill, "tn_resolved_label_source"] = "delta"

    resolved = _normal_label_series(frame["tn_resolved_organic_manipulated_label"])
    for cutoff in TN_EXPECTED_CUTOFFS:
        target_field = f"r_realizable_60s_at_{cutoff}min"
        outcome_field = f"outcome_winner_t{cutoff}"
        clean_field = f"clean_organic_winner_t{cutoff}"
        manipulated_field = f"manipulated_winner_t{cutoff}"
        target = pd.to_numeric(frame[target_field], errors="coerce")
        outcome = target.notna() & target.ge(winner_floor)
        frame[outcome_field] = outcome.astype("int64")
        frame[clean_field] = (outcome & resolved.eq("organic")).astype("int64")
        frame[manipulated_field] = (outcome & resolved.eq("manipulated")).astype(
            "int64"
        )

    output_columns = [
        "pool_address",
        "r_realizable_60s_at_2min",
        "r_realizable_60s_at_3min",
        "r_realizable_60s_at_5min",
        "organic_manipulated_label",
        "organic_manipulated_comment",
        *TN_MANUAL_DELTA_COLUMNS,
        "tn_resolved_organic_manipulated_label",
        "tn_resolved_label_source",
        "outcome_winner_t2",
        "outcome_winner_t3",
        "outcome_winner_t5",
        "clean_organic_winner_t2",
        "clean_organic_winner_t3",
        "clean_organic_winner_t5",
        "manipulated_winner_t2",
        "manipulated_winner_t3",
        "manipulated_winner_t5",
    ]
    return frame.loc[:, output_columns].sort_values(
        "pool_address",
        kind="mergesort",
    )


def materialize_fresh_pumpswap_tn_resolved_label_matrix(
    *,
    winner_floor: float,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> LabelViewManifest:
    """Materialize post-review resolved labels after manual delta import."""

    label_root = label_view_path(
        DATASET_ID,
        TN_RESOLVED_LABEL_VIEW_ID,
        ml_lab_root=ml_lab_root,
    )
    ensure_path_absent(label_root)
    label_root.mkdir(parents=True, exist_ok=False)

    frame = _resolved_label_frame(winner_floor=winner_floor, ml_lab_root=ml_lab_root)
    write_parquet_dataframe(
        frame,
        label_view_data_path(
            DATASET_ID,
            TN_RESOLVED_LABEL_VIEW_ID,
            ml_lab_root=ml_lab_root,
        ),
    )

    union_manifest = read_dataset_export_manifest(
        DATASET_ID,
        TN_UNION_EXPORT_ID,
        ml_lab_root=ml_lab_root,
    )
    target_manifest = read_target_matrix_manifest(
        DATASET_ID,
        TN_UNION_EXPORT_ID,
        TN_TARGET_MATRIX_ID,
        ml_lab_root=ml_lab_root,
    )
    existing_label_manifest = read_label_source_manifest(
        DATASET_ID,
        TN_UNION_EXPORT_ID,
        LABEL_SOURCE_ID,
        ml_lab_root=ml_lab_root,
    )
    delta_label_manifest = read_label_source_manifest(
        DATASET_ID,
        TN_UNION_EXPORT_ID,
        TN_MANUAL_DELTA_LABEL_SOURCE_ID,
        ml_lab_root=ml_lab_root,
    )
    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=SCRIPTS_ROOT / "materialize_fresh_pumpswap_tn_readiness.py",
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
            normalized_spec_payload={
                "label_view_id": TN_RESOLVED_LABEL_VIEW_ID,
                "dataset_id": DATASET_ID,
                "export_id": TN_UNION_EXPORT_ID,
                "resolution_policy": "existing_trusted_label_wins_delta_fills_missing",
                "winner_floor": winner_floor,
            },
            upstream_artifact_fingerprints={
                "dataset_export": union_manifest.artifact_fingerprint,
                "target_matrix": target_manifest.artifact_fingerprint,
                "existing_label_source": existing_label_manifest.artifact_fingerprint,
                "manual_delta_label_source": delta_label_manifest.artifact_fingerprint,
            },
            execution_parameters={
                "row_count": int(len(frame)),
                "data_fingerprint": _frame_fingerprint(
                    frame,
                    sort_columns=["pool_address"],
                ),
            },
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )
    manifest = LabelViewManifest(
        dataset_id=DATASET_ID,
        export_id=TN_UNION_EXPORT_ID,
        label_view_id=TN_RESOLVED_LABEL_VIEW_ID,
        output_columns=tuple(frame.columns),
        primary_outcome_field="outcome_winner_t2",
        weak_label_fields=("tn_resolved_organic_manipulated_label",),
        label_source_merge_semantics=(
            {
                "source_kind": "label_resolution",
                "source_id": TN_MANUAL_DELTA_LABEL_SOURCE_ID,
                "resolution_policy": (
                    "existing trusted organic/manipulated/unclear labels win; "
                    "manual delta labels fill only missing trusted labels; "
                    "conflicts fail closed"
                ),
                "derived_columns": [
                    "tn_resolved_organic_manipulated_label",
                    "tn_resolved_label_source",
                    "outcome_winner_t2",
                    "outcome_winner_t3",
                    "outcome_winner_t5",
                    "clean_organic_winner_t2",
                    "clean_organic_winner_t3",
                    "clean_organic_winner_t5",
                    "manipulated_winner_t2",
                    "manipulated_winner_t3",
                    "manipulated_winner_t5",
                ],
            },
        ),
        upstream_artifacts=(
            UpstreamArtifactRef(
                artifact_kind=union_manifest.artifact_kind,
                artifact_id=union_manifest.export_id,
                artifact_fingerprint=union_manifest.artifact_fingerprint,
            ),
            UpstreamArtifactRef(
                artifact_kind=target_manifest.artifact_kind,
                artifact_id=target_manifest.target_matrix_id,
                artifact_fingerprint=target_manifest.artifact_fingerprint,
            ),
            UpstreamArtifactRef(
                artifact_kind=existing_label_manifest.artifact_kind,
                artifact_id=existing_label_manifest.label_source_id,
                artifact_fingerprint=existing_label_manifest.artifact_fingerprint,
            ),
            UpstreamArtifactRef(
                artifact_kind=delta_label_manifest.artifact_kind,
                artifact_id=delta_label_manifest.label_source_id,
                artifact_fingerprint=delta_label_manifest.artifact_fingerprint,
            ),
        ),
        row_count=int(len(frame)),
        produced_at_utc=utc_now_iso(),
        artifact_fingerprint=artifact_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    write_manifest(
        manifest,
        label_view_manifest_path(
            DATASET_ID,
            TN_RESOLVED_LABEL_VIEW_ID,
            ml_lab_root=ml_lab_root,
        ),
    )
    write_json_file(
        label_root / "summary.json",
        {
            "label_view_id": TN_RESOLVED_LABEL_VIEW_ID,
            "row_count": int(len(frame)),
            "resolved_label_source_counts": _value_counts(
                frame["tn_resolved_label_source"]
            ),
            "resolved_label_counts": _value_counts(
                frame["tn_resolved_organic_manipulated_label"]
            ),
        },
    )
    return manifest


def _maybe_materialize_post_review_resolved_labels(
    *,
    winner_floor: float,
    ml_lab_root: Path,
    repo_root: Path,
) -> dict[str, object]:
    """Materialize resolved labels if the reviewer-authored import is present."""

    delta_manifest_path = label_source_manifest_path(
        DATASET_ID,
        TN_UNION_EXPORT_ID,
        TN_MANUAL_DELTA_LABEL_SOURCE_ID,
        ml_lab_root=ml_lab_root,
    )
    delta_data_path = label_source_data_path(
        DATASET_ID,
        TN_UNION_EXPORT_ID,
        TN_MANUAL_DELTA_LABEL_SOURCE_ID,
        ml_lab_root=ml_lab_root,
    )
    if not delta_manifest_path.exists() or not delta_data_path.exists():
        return {
            "status": "blocked_until_manual_delta_label_import",
            "label_source_id": TN_MANUAL_DELTA_LABEL_SOURCE_ID,
            "resolved_label_view_id": TN_RESOLVED_LABEL_VIEW_ID,
            "required_manifest_path": repo_relative_path(
                delta_manifest_path.resolve(),
                repo_root=repo_root,
            ),
            "required_data_path": repo_relative_path(
                delta_data_path.resolve(),
                repo_root=repo_root,
            ),
        }
    manifest = materialize_fresh_pumpswap_tn_resolved_label_matrix(
        winner_floor=winner_floor,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
    return manifest.model_dump(mode="json", exclude_none=True)


def materialize_fresh_pumpswap_tn_readiness(
    *,
    timing_profile_source_path: Path,
    target_recipe_path: Path,
    label_spec_path: Path,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    """Materialize the full no-experiment Fresh PumpSwap T+n readiness bundle."""

    profiles = _load_timing_profiles(timing_profile_source_path)
    chunk_manifest = _load_chunk_manifest(ml_lab_root=ml_lab_root)
    union_manifest = materialize_pull_ad_tn_union_export(
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
    target_manifest = materialize_target_matrix_from_recipe_file(
        target_recipe_path,
        dataset_id=DATASET_ID,
        export_id=TN_UNION_EXPORT_ID,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
    diagnostics_manifest = materialize_fresh_pumpswap_tn_target_diagnostics(
        profiles,
        chunk_manifest=chunk_manifest,
        target_recipe_path=target_recipe_path,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
    label_source_manifest = _materialize_union_existing_label_source(
        union_manifest=union_manifest,
        chunk_manifest=chunk_manifest,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
    label_spec = load_label_spec_file(label_spec_path)
    label_view_manifest = materialize_label_view(
        label_spec,
        dataset_id=DATASET_ID,
        export_id=TN_UNION_EXPORT_ID,
        representation_id=REPRESENTATION_ID,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
    population_results = materialize_fresh_pumpswap_tn_populations(
        profiles,
        chunk_manifest=chunk_manifest,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
    cohort_manifests = materialize_fresh_pumpswap_tn_winner_cohorts(
        population_results,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
    migration_manifest = materialize_fresh_pumpswap_tn_migration_report(
        population_results,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
    queue_manifest = materialize_fresh_pumpswap_tn_manual_delta_review_queue(
        population_results,
        label_view_manifest_fingerprint=label_view_manifest.artifact_fingerprint,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
    resolved_label_status = _maybe_materialize_post_review_resolved_labels(
        winner_floor=profiles[0].winner_floor,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
    return {
        "union_export": union_manifest.model_dump(mode="json", exclude_none=True),
        "target_matrix": target_manifest.model_dump(mode="json", exclude_none=True),
        "target_diagnostics": diagnostics_manifest,
        "label_source": label_source_manifest.model_dump(
            mode="json", exclude_none=True
        ),
        "label_view": label_view_manifest.model_dump(mode="json", exclude_none=True),
        "population_views": [result.manifest for result in population_results],
        "winner_cohorts": list(cohort_manifests),
        "migration_report": migration_manifest,
        "manual_delta_review_queue": queue_manifest,
        "post_review_label_resolution": resolved_label_status,
    }
