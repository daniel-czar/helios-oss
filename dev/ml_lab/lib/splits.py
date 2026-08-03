"""Run 3b deterministic split materialization for the ML lab workspace."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path

import pandas as pd

from dev.ml_lab.lib.artifacts import write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    RAW_POOL_METADATA_TABLE,
    RAW_POOL_MEMBERSHIP_TABLE,
    build_producer_manifest,
    ensure_path_absent,
    load_split_spec_file,
    read_dataset_export_manifest,
    read_label_view_manifest,
    read_parquet,
    utc_now_iso,
    write_parquet_dataframe,
)
from dev.ml_lab.lib.fingerprints import (
    SemanticFingerprintInput,
    normalize_semantic_payload,
    semantic_fingerprint,
)
from dev.ml_lab.lib.manifests import SplitManifest, UpstreamArtifactRef
from dev.ml_lab.lib.manifests import (
    DatasetExportManifest,
    ProducerCodeManifest,
    SplitBoundaryManifest,
    SplitBoundaryPolicyManifest,
    SplitPartitionTimeRange,
    SplitTimestampSourceManifest,
    TargetFreeAssignmentAudit,
)
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    SCRIPTS_ROOT,
    dataset_export_table_file_path,
    label_view_data_path,
    split_data_path,
    split_manifest_path,
    split_path,
)
from dev.ml_lab.lib.split_proofs import (
    temporal_assignment_payload_fingerprint,
    temporal_split_artifact_fingerprint,
)
from dev.ml_lab.lib.specs.splits import SplitSpec


class SplitMaterializationError(ValueError):
    """Raised when split materialization cannot complete cleanly."""


def _pool_membership_frame(
    *,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path,
) -> pd.DataFrame:
    """Load the frozen pool-membership table as one row per pool."""

    frame = read_parquet(
        dataset_export_table_file_path(
            dataset_id,
            export_id,
            "raw",
            RAW_POOL_MEMBERSHIP_TABLE,
            ml_lab_root=ml_lab_root,
        )
    )
    if "pool_address" not in frame.columns:
        raise SplitMaterializationError(
            "frozen membership table is missing 'pool_address'"
        )
    return (
        frame.loc[:, ["pool_address"]]
        .dropna()
        .drop_duplicates()
        .sort_values("pool_address")
        .reset_index(drop=True)
    )


def _temporal_pool_membership_frame(
    *,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path,
) -> pd.DataFrame:
    """Load pool membership for temporal assignment without silently dropping rows."""

    frame = read_parquet(
        dataset_export_table_file_path(
            dataset_id,
            export_id,
            "raw",
            RAW_POOL_MEMBERSHIP_TABLE,
            ml_lab_root=ml_lab_root,
        )
    )
    if "pool_address" not in frame.columns:
        raise SplitMaterializationError(
            "frozen membership table is missing 'pool_address'"
        )
    if frame["pool_address"].isna().any():
        raise SplitMaterializationError(
            "frozen membership table contains null pool_address values"
        )
    duplicate_rows = frame.loc[
        frame["pool_address"].duplicated(keep=False),
        "pool_address",
    ]
    if not duplicate_rows.empty:
        duplicate_addresses = sorted(str(value) for value in duplicate_rows.unique())
        raise SplitMaterializationError(
            "frozen membership table contains duplicate pool_address rows: "
            f"{duplicate_addresses}"
        )
    return (
        frame.loc[:, ["pool_address"]]
        .sort_values("pool_address")
        .reset_index(drop=True)
    )


def _temporal_pool_metadata_frame(
    *,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path,
) -> pd.DataFrame:
    """Load pool metadata timestamps required for temporal assignment."""

    frame = read_parquet(
        dataset_export_table_file_path(
            dataset_id,
            export_id,
            "raw",
            RAW_POOL_METADATA_TABLE,
            ml_lab_root=ml_lab_root,
        )
    )
    required_columns = {"pool_address", "created_time"}
    missing_columns = sorted(required_columns - set(frame.columns))
    if missing_columns:
        raise SplitMaterializationError(
            f"frozen pool_metadata table is missing columns: {missing_columns}"
        )
    if frame["pool_address"].isna().any():
        raise SplitMaterializationError(
            "frozen pool_metadata table contains null pool_address values"
        )
    duplicate_pools = sorted(
        str(pool_address)
        for pool_address in frame.loc[
            frame["pool_address"].duplicated(keep=False),
            "pool_address",
        ].unique()
    )
    if duplicate_pools:
        raise SplitMaterializationError(
            f"frozen pool_metadata table has duplicate pool_address rows: {duplicate_pools}"
        )
    return frame.loc[:, ["pool_address", "created_time"]].copy()


def _parse_utc_timestamp(value: object, *, pool_address: str) -> pd.Timestamp:
    """Parse one split-assignment timestamp as timezone-aware UTC."""

    if value is None or bool(pd.isna(value)):
        raise SplitMaterializationError(
            f"pool '{pool_address}' has null created_time timestamp"
        )
    try:
        timestamp = pd.Timestamp(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise SplitMaterializationError(
            f"pool '{pool_address}' has malformed created_time timestamp"
        ) from exc
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise SplitMaterializationError(
            f"pool '{pool_address}' has timezone-naive created_time timestamp"
        )
    return timestamp.tz_convert("UTC")


def _utc_iso(timestamp: pd.Timestamp) -> str:
    """Return a stable RFC3339 UTC string for one parsed timestamp."""

    return timestamp.tz_convert("UTC").isoformat().replace("+00:00", "Z")


def _stable_hash(pool_address: str, *, seed: int) -> int:
    """Return a deterministic integer hash for one grouped pool key."""

    payload = f"{seed}:{pool_address}".encode("utf-8")
    return int(hashlib.sha256(payload).hexdigest()[:16], 16)


def _allocate_partition_sizes(
    total_count: int,
    *,
    partition_names: list[str],
    partition_ratios: list[float],
) -> dict[str, int]:
    """Allocate deterministic partition sizes using largest remainder."""

    raw_counts = [total_count * ratio for ratio in partition_ratios]
    assigned_counts = [math.floor(count) for count in raw_counts]
    remainder = total_count - sum(assigned_counts)
    remainders = sorted(
        (
            raw_count - assigned_count,
            partition_index,
        )
        for partition_index, (raw_count, assigned_count) in enumerate(
            zip(raw_counts, assigned_counts, strict=True)
        )
    )
    # Allocate leftover rows to the largest fractional remainders, preserving
    # partition order as the tiebreak so singleton strata prefer earlier splits.
    for _, partition_index in sorted(
        remainders,
        key=lambda item: (-item[0], item[1]),
    )[:remainder]:
        assigned_counts[partition_index] += 1
    return dict(zip(partition_names, assigned_counts, strict=True))


def _stratify_frame(
    membership_frame: pd.DataFrame,
    *,
    split_spec: SplitSpec,
    label_view_frame: pd.DataFrame | None,
) -> pd.DataFrame:
    """Attach stratification fields to the membership frame when requested."""

    if not split_spec.stratify_fields:
        result = membership_frame.copy()
        result["__stratum_key"] = "__all__"
        return result
    if label_view_frame is None:
        raise SplitMaterializationError(
            "split stratify_fields require a label-view artifact"
        )
    required_columns = ["pool_address", *split_spec.stratify_fields]
    missing_columns = sorted(set(required_columns) - set(label_view_frame.columns))
    if missing_columns:
        raise SplitMaterializationError(
            f"label view is missing split stratify fields: {missing_columns}"
        )
    label_subset = label_view_frame.loc[:, required_columns].drop_duplicates(
        subset=["pool_address"]
    )
    joined = membership_frame.merge(label_subset, on="pool_address", how="left")
    joined["__stratum_key"] = joined.loc[:, split_spec.stratify_fields].apply(
        lambda row: "|".join(
            "<NA>" if pd.isna(value) else str(value) for value in row.tolist()
        ),
        axis=1,
    )
    return joined


def _assign_partitions(
    grouped_frame: pd.DataFrame,
    *,
    split_spec: SplitSpec,
) -> pd.DataFrame:
    """Assign one partition to each grouped pool deterministically."""

    partition_names = [partition.name for partition in split_spec.partitions]
    if split_spec.seed is None:
        raise SplitMaterializationError("seeded_hash_ratio split is missing seed")
    partition_ratios = [
        partition.ratio
        for partition in split_spec.partitions
        if partition.ratio is not None
    ]
    if len(partition_ratios) != len(partition_names):
        raise SplitMaterializationError(
            "seeded_hash_ratio split is missing partition ratios"
        )
    seed = split_spec.seed
    assigned_groups: list[pd.DataFrame] = []

    for stratum_key, stratum_frame in grouped_frame.groupby(
        "__stratum_key",
        sort=True,
        dropna=False,
    ):
        ordered = stratum_frame.copy()
        ordered["__hash"] = ordered["pool_address"].map(
            lambda pool_address: _stable_hash(str(pool_address), seed=seed)
        )
        ordered = ordered.sort_values(
            ["__hash", "pool_address"],
            ascending=[True, True],
            kind="mergesort",
        ).reset_index(drop=True)
        allocation = _allocate_partition_sizes(
            len(ordered),
            partition_names=partition_names,
            partition_ratios=partition_ratios,
        )

        start = 0
        partition_values: list[str] = []
        for partition_name in partition_names:
            count = allocation[partition_name]
            end = start + count
            partition_values.extend([partition_name] * count)
            start = end
        ordered["split"] = partition_values
        ordered["stratum_key"] = stratum_key
        assigned_groups.append(ordered)

    if not assigned_groups:
        return pd.DataFrame(columns=["pool_address", "split", "stratum_key"])

    assigned = pd.concat(assigned_groups, ignore_index=True)
    return assigned.sort_values(
        ["split", "pool_address"],
        ascending=[True, True],
        kind="mergesort",
    ).reset_index(drop=True)


def _temporal_boundary_pairs(
    split_spec: SplitSpec,
) -> list[tuple[str, pd.Timestamp | None]]:
    """Return temporal boundaries normalized to UTC."""

    if split_spec.temporal is None:
        raise SplitMaterializationError("chronological_cut split is missing temporal")
    pairs: list[tuple[str, pd.Timestamp | None]] = []
    for boundary in split_spec.temporal.boundary_policy.boundaries:
        timestamp = (
            None
            if boundary.end_exclusive_utc is None
            else pd.Timestamp(boundary.end_exclusive_utc).tz_convert("UTC")
        )
        pairs.append((boundary.partition, timestamp))
    return pairs


def _assign_temporal_partition(
    timestamp: pd.Timestamp,
    *,
    boundaries: list[tuple[str, pd.Timestamp | None]],
) -> str:
    """Return the fixed-boundary partition for one UTC timestamp."""

    for partition_name, end_exclusive in boundaries:
        if end_exclusive is None or timestamp < end_exclusive:
            return partition_name
    raise SplitMaterializationError(
        f"temporal boundaries do not cover timestamp {_utc_iso(timestamp)}"
    )


def _temporal_assignments(
    *,
    split_spec: SplitSpec,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path,
) -> pd.DataFrame:
    """Materialize chronological split assignments from frozen metadata only."""

    membership_frame = _temporal_pool_membership_frame(
        dataset_id=dataset_id,
        export_id=export_id,
        ml_lab_root=ml_lab_root,
    )
    metadata_frame = _temporal_pool_metadata_frame(
        dataset_id=dataset_id,
        export_id=export_id,
        ml_lab_root=ml_lab_root,
    )
    joined = membership_frame.merge(
        metadata_frame,
        on="pool_address",
        how="left",
        validate="one_to_one",
        indicator=True,
    )
    missing_metadata = sorted(
        str(pool_address)
        for pool_address in joined.loc[
            joined["_merge"] != "both",
            "pool_address",
        ].tolist()
    )
    if missing_metadata:
        raise SplitMaterializationError(
            "membership pools missing pool_metadata created_time rows: "
            f"{missing_metadata}"
        )

    parsed_timestamps: list[pd.Timestamp] = []
    for row in joined.itertuples(index=False):
        pool_address = str(getattr(row, "pool_address"))
        parsed_timestamps.append(
            _parse_utc_timestamp(
                getattr(row, "created_time"),
                pool_address=pool_address,
            )
        )

    boundaries = _temporal_boundary_pairs(split_spec)
    assigned = joined.loc[:, ["pool_address"]].copy()
    assigned["__assignment_ts"] = parsed_timestamps
    assigned["assignment_timestamp_utc"] = [
        _utc_iso(timestamp) for timestamp in parsed_timestamps
    ]
    assigned["split"] = [
        _assign_temporal_partition(timestamp, boundaries=boundaries)
        for timestamp in parsed_timestamps
    ]
    assigned = assigned.sort_values(
        ["__assignment_ts", "pool_address"],
        ascending=[True, True],
        kind="mergesort",
    ).reset_index(drop=True)

    if split_spec.temporal is None:
        raise SplitMaterializationError("chronological_cut split is missing temporal")
    minimum_counts = split_spec.temporal.boundary_policy.minimum_partition_counts
    if minimum_counts:
        partition_counts = assigned["split"].value_counts().to_dict()
        underfilled = {
            partition: minimum_count
            for partition, minimum_count in minimum_counts.items()
            if int(partition_counts.get(partition, 0)) < minimum_count
        }
        if underfilled:
            raise SplitMaterializationError(
                "temporal assignment does not satisfy minimum_partition_counts: "
                f"{underfilled}"
            )
    return assigned


def _partition_time_ranges(
    assignments: pd.DataFrame,
    *,
    partition_names: list[str],
) -> dict[str, SplitPartitionTimeRange]:
    """Return observed UTC timestamp ranges for each declared partition."""

    ranges: dict[str, SplitPartitionTimeRange] = {}
    for partition_name in partition_names:
        partition_frame = assignments.loc[assignments["split"] == partition_name]
        if partition_frame.empty:
            ranges[partition_name] = SplitPartitionTimeRange(
                min_timestamp_utc=None,
                max_timestamp_utc=None,
                row_count=0,
            )
            continue
        timestamps = partition_frame["__assignment_ts"]
        ranges[partition_name] = SplitPartitionTimeRange(
            min_timestamp_utc=_utc_iso(timestamps.min()),
            max_timestamp_utc=_utc_iso(timestamps.max()),
            row_count=int(len(partition_frame)),
        )
    return ranges


def _build_split_producer(
    *,
    repo_root: Path,
) -> tuple[ProducerCodeManifest, str | None]:
    """Build the producer manifest for split materialization."""

    return build_producer_manifest(
        entrypoint_path=SCRIPTS_ROOT / "make_pool_splits.py",
        producer_module_paths=(
            Path(__file__),
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "specs" / "splits.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "bootstrap_common.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "paths.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "manifests.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "split_proofs.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "artifacts.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "fingerprints.py",
        ),
        repo_root=repo_root,
    )


def _make_chronological_pool_splits(
    split_spec: SplitSpec,
    *,
    dataset_id: str,
    export_id: str,
    export_manifest: DatasetExportManifest,
    ml_lab_root: Path,
    repo_root: Path,
) -> SplitManifest:
    """Materialize one chronological fixed-UTC pool-level split artifact."""

    if split_spec.temporal is None:
        raise SplitMaterializationError("chronological_cut split is missing temporal")

    split_root = split_path(
        dataset_id,
        split_spec.split_id,
        ml_lab_root=ml_lab_root,
    )
    ensure_path_absent(split_root)

    assignments = _temporal_assignments(
        split_spec=split_spec,
        dataset_id=dataset_id,
        export_id=export_id,
        ml_lab_root=ml_lab_root,
    )
    partition_names = [partition.name for partition in split_spec.partitions]
    partition_counts = {
        partition_name: int((assignments["split"] == partition_name).sum())
        for partition_name in partition_names
    }
    partition_ranges = _partition_time_ranges(
        assignments,
        partition_names=partition_names,
    )

    output_assignments = assignments.drop(columns=["__assignment_ts"]).copy()
    output_assignments.insert(0, "split_id", split_spec.split_id)
    output_assignments.insert(1, "dataset_id", dataset_id)
    output_assignments.insert(2, "export_id", export_id)
    output_assignments["group_key"] = split_spec.group_key
    output_assignments["group_value"] = output_assignments["pool_address"]
    output_assignments["assignment_policy"] = "chronological_cut"

    split_root.mkdir(parents=True, exist_ok=False)
    write_parquet_dataframe(
        output_assignments,
        split_data_path(
            dataset_id,
            split_spec.split_id,
            ml_lab_root=ml_lab_root,
        ),
    )

    producer, producer_git_sha = _build_split_producer(repo_root=repo_root)
    upstream_artifacts = (
        UpstreamArtifactRef(
            artifact_kind=export_manifest.artifact_kind,
            artifact_id=export_manifest.export_id,
            artifact_fingerprint=export_manifest.artifact_fingerprint,
        ),
    )
    timestamp_source = SplitTimestampSourceManifest(
        source_kind=split_spec.temporal.timestamp_source.source_kind,
        table_name=split_spec.temporal.timestamp_source.table_name,
        column=split_spec.temporal.timestamp_source.column,
        join_key=split_spec.temporal.timestamp_source.join_key,
    )
    boundary_policy = SplitBoundaryPolicyManifest(
        mode=split_spec.temporal.boundary_policy.mode,
        boundaries=tuple(
            SplitBoundaryManifest(
                partition=boundary.partition,
                end_exclusive_utc=(
                    None
                    if boundary.end_exclusive_utc is None
                    else _utc_iso(pd.Timestamp(boundary.end_exclusive_utc))
                ),
            )
            for boundary in split_spec.temporal.boundary_policy.boundaries
        ),
        minimum_partition_counts=(
            split_spec.temporal.boundary_policy.minimum_partition_counts
        ),
    )
    audit = TargetFreeAssignmentAudit(
        passed=True,
        loaded_timestamp_sources=("raw.pool_metadata.created_time",),
        loaded_raw_sources=("raw.pool_membership", "raw.pool_metadata"),
        loaded_representation_sources=(),
        loaded_feature_sources=(),
        loaded_label_sources=(),
        loaded_target_sources=(),
        loaded_research_view_sources=(),
        assignment_completed_before_feature_build=True,
        assignment_completed_before_evaluation=True,
    )
    assignment_payload_fingerprint = temporal_assignment_payload_fingerprint(
        output_assignments,
        group_key=split_spec.group_key,
    )
    manifest = SplitManifest(
        dataset_id=dataset_id,
        export_id=export_id,
        split_id=split_spec.split_id,
        label_view_id=None,
        group_key=split_spec.group_key,
        assignment_policy="chronological_cut",
        validation_evidence_kind="temporal_holdout",
        seed=None,
        deterministic_policy="fixed_utc_chronological_cut",
        stratify_fields=(),
        partition_ratios={},
        partition_counts=partition_counts,
        assignment_row_count=int(len(output_assignments)),
        assignment_payload_fingerprint=assignment_payload_fingerprint,
        timestamp_source=timestamp_source,
        boundary_policy=boundary_policy,
        timezone_normalization="UTC",
        null_timestamp_policy=split_spec.temporal.null_timestamp_policy,
        null_timestamp_count=0,
        malformed_timestamp_count=0,
        excluded_count=0,
        partition_time_ranges=partition_ranges,
        target_free_assignment_audit=audit,
        upstream_timestamp_artifacts=upstream_artifacts,
        loaded_source_tables=("raw.pool_membership", "raw.pool_metadata"),
        upstream_artifacts=upstream_artifacts,
        produced_at_utc=utc_now_iso(),
        artifact_fingerprint="pending_temporal_split_fingerprint",
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    manifest = manifest.model_copy(
        update={"artifact_fingerprint": temporal_split_artifact_fingerprint(manifest)}
    )
    write_manifest(
        manifest,
        split_manifest_path(
            dataset_id,
            split_spec.split_id,
            ml_lab_root=ml_lab_root,
        ),
    )
    return manifest


def make_pool_splits(
    split_spec: SplitSpec,
    *,
    dataset_id: str,
    export_id: str,
    label_view_id: str | None = None,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> SplitManifest:
    """Materialize one deterministic pool-level split artifact."""

    if dataset_id != split_spec.dataset_id:
        raise SplitMaterializationError(
            f"dataset override '{dataset_id}' does not match split spec '{split_spec.dataset_id}'"
        )
    if export_id != split_spec.export_id:
        raise SplitMaterializationError(
            f"export override '{export_id}' does not match split spec '{split_spec.export_id}'"
        )

    if (
        split_spec.label_view_id is not None
        and label_view_id is not None
        and label_view_id != split_spec.label_view_id
    ):
        raise SplitMaterializationError(
            f"label-view override '{label_view_id}' does not match split spec '{split_spec.label_view_id}'"
        )

    resolved_label_view_id = split_spec.label_view_id or label_view_id
    if split_spec.stratify_fields and resolved_label_view_id is None:
        raise SplitMaterializationError(
            "split stratify_fields require --label-view or label_view_id on the split spec"
        )

    export_manifest = read_dataset_export_manifest(
        dataset_id,
        export_id,
        ml_lab_root=ml_lab_root,
    )
    if split_spec.assignment_policy == "chronological_cut":
        if label_view_id is not None:
            raise SplitMaterializationError(
                "--label-view is not valid for chronological_cut temporal splits"
            )
        return _make_chronological_pool_splits(
            split_spec,
            dataset_id=dataset_id,
            export_id=export_id,
            export_manifest=export_manifest,
            ml_lab_root=ml_lab_root,
            repo_root=repo_root,
        )

    label_view_manifest = None
    label_view_frame = None
    if resolved_label_view_id is not None:
        label_view_manifest = read_label_view_manifest(
            dataset_id,
            resolved_label_view_id,
            ml_lab_root=ml_lab_root,
        )
        if label_view_manifest.export_id != export_id:
            raise SplitMaterializationError(
                f"label view '{resolved_label_view_id}' is rooted on export '{label_view_manifest.export_id}', not '{export_id}'"
            )
        label_view_frame = read_parquet(
            label_view_data_path(
                dataset_id,
                resolved_label_view_id,
                ml_lab_root=ml_lab_root,
            )
        )

    split_root = split_path(
        dataset_id,
        split_spec.split_id,
        ml_lab_root=ml_lab_root,
    )
    ensure_path_absent(split_root)
    split_root.mkdir(parents=True, exist_ok=False)

    membership_frame = _pool_membership_frame(
        dataset_id=dataset_id,
        export_id=export_id,
        ml_lab_root=ml_lab_root,
    )
    stratified = _stratify_frame(
        membership_frame,
        split_spec=split_spec,
        label_view_frame=label_view_frame,
    )
    assignments = _assign_partitions(
        stratified,
        split_spec=split_spec,
    )
    assignments.insert(0, "split_id", split_spec.split_id)
    assignments.insert(1, "dataset_id", dataset_id)
    assignments.insert(2, "export_id", export_id)
    assignments["group_key"] = split_spec.group_key
    assignments["group_value"] = assignments["pool_address"]
    if split_spec.seed is None:
        raise SplitMaterializationError("seeded_hash_ratio split is missing seed")
    seed = split_spec.seed
    assignments["seed"] = seed

    write_parquet_dataframe(
        assignments,
        split_data_path(
            dataset_id,
            split_spec.split_id,
            ml_lab_root=ml_lab_root,
        ),
    )

    producer, producer_git_sha = _build_split_producer(repo_root=repo_root)
    upstream_artifacts = [
        UpstreamArtifactRef(
            artifact_kind=export_manifest.artifact_kind,
            artifact_id=export_manifest.export_id,
            artifact_fingerprint=export_manifest.artifact_fingerprint,
        )
    ]
    upstream_fingerprints = {
        "dataset_export": export_manifest.artifact_fingerprint,
    }
    if label_view_manifest is not None:
        upstream_artifacts.append(
            UpstreamArtifactRef(
                artifact_kind=label_view_manifest.artifact_kind,
                artifact_id=label_view_manifest.label_view_id,
                artifact_fingerprint=label_view_manifest.artifact_fingerprint,
            )
        )
        upstream_fingerprints["label_view"] = label_view_manifest.artifact_fingerprint

    partition_counts = {
        partition_name: int(count)
        for partition_name, count in assignments["split"]
        .value_counts()
        .sort_index()
        .items()
    }
    partition_ratios = {
        partition.name: partition.ratio
        for partition in split_spec.partitions
        if partition.ratio is not None
    }
    artifact_fingerprint = semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(
                split_spec.model_dump(mode="json", exclude_none=True)
            ),
            upstream_artifact_fingerprints=upstream_fingerprints,
            execution_parameters={
                "export_id": export_id,
                "label_view_id": resolved_label_view_id,
                "group_key": split_spec.group_key,
                "assignment_policy": "seeded_hash_ratio",
                "validation_evidence_kind": "seeded_holdout",
                "seed": seed,
                "partition_counts": partition_counts,
            },
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )

    manifest = SplitManifest(
        dataset_id=dataset_id,
        export_id=export_id,
        split_id=split_spec.split_id,
        label_view_id=resolved_label_view_id,
        group_key=split_spec.group_key,
        assignment_policy="seeded_hash_ratio",
        validation_evidence_kind="seeded_holdout",
        seed=seed,
        deterministic_policy="seeded_hash_bucket",
        stratify_fields=tuple(split_spec.stratify_fields),
        partition_ratios=partition_ratios,
        partition_counts=partition_counts,
        assignment_row_count=int(len(assignments)),
        upstream_artifacts=tuple(upstream_artifacts),
        produced_at_utc=utc_now_iso(),
        artifact_fingerprint=artifact_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    write_manifest(
        manifest,
        split_manifest_path(
            dataset_id,
            split_spec.split_id,
            ml_lab_root=ml_lab_root,
        ),
    )
    return manifest


def make_pool_splits_from_spec_file(
    split_spec_path: Path,
    *,
    dataset_id: str,
    export_id: str,
    label_view_id: str | None = None,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> SplitManifest:
    """Load a split spec from disk and materialize split assignments."""

    split_spec = load_split_spec_file(split_spec_path)
    return make_pool_splits(
        split_spec,
        dataset_id=dataset_id,
        export_id=export_id,
        label_view_id=label_view_id,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
