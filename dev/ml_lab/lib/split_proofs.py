"""Proof helpers for ML lab split artifacts."""

from __future__ import annotations

from typing import Any

import pandas as pd

from dev.ml_lab.lib.fingerprints import (
    SemanticFingerprintInput,
    normalize_semantic_payload,
    semantic_fingerprint,
    sha256_hex,
    stable_json_dumps,
)
from dev.ml_lab.lib.manifests import SplitManifest, UpstreamArtifactRef


TEMPORAL_ASSIGNMENT_PROOF_COLUMNS = (
    "split_id",
    "dataset_id",
    "export_id",
    "group_key",
    "group_value",
    "split",
    "assignment_policy",
    "assignment_timestamp_utc",
)

TEMPORAL_ASSIGNMENT_PAYLOAD_COLUMNS = (
    "pool_address",
    *TEMPORAL_ASSIGNMENT_PROOF_COLUMNS,
)


def _json_scalar(value: object) -> object:
    """Return a stable JSON scalar for dataframe payload values."""

    if value is None:
        return None
    try:
        if bool(pd.isna(value)):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value
    return str(value)


def temporal_assignment_payload_fingerprint(
    assignments: pd.DataFrame,
    *,
    group_key: str,
) -> str:
    """Return the stable fingerprint for temporal split assignment proof rows."""

    expected_columns = (group_key, *TEMPORAL_ASSIGNMENT_PROOF_COLUMNS)
    required_columns = set(expected_columns)
    missing_columns = sorted(required_columns - set(assignments.columns))
    if missing_columns:
        raise ValueError(
            "temporal split assignment payload missing fingerprint columns: "
            f"{missing_columns}"
        )
    extra_columns = sorted(set(assignments.columns) - required_columns)
    if extra_columns:
        raise ValueError(
            "temporal split assignment payload contains undeclared columns: "
            f"{extra_columns}"
        )
    fingerprint_columns = expected_columns
    frame = assignments.loc[:, list(fingerprint_columns)].copy()
    frame = frame.sort_values(list(fingerprint_columns), kind="mergesort")
    records: list[dict[str, object]] = []
    for record in frame.to_dict(orient="records"):
        records.append({key: _json_scalar(value) for key, value in record.items()})
    return sha256_hex(stable_json_dumps({"rows": records}))


def _ref_fingerprints(refs: tuple[UpstreamArtifactRef, ...]) -> dict[str, str]:
    """Return a deterministic mapping for upstream artifact refs."""

    return {
        f"{ref.artifact_kind}:{ref.artifact_id}": ref.artifact_fingerprint
        for ref in refs
    }


def temporal_split_artifact_fingerprint(split_manifest: SplitManifest) -> str:
    """Return the expected fingerprint for a P5 temporal split manifest."""

    manifest_payload: dict[str, Any] = {
        "dataset_id": split_manifest.dataset_id,
        "export_id": split_manifest.export_id,
        "split_id": split_manifest.split_id,
        "label_view_id": split_manifest.label_view_id,
        "group_key": split_manifest.group_key,
        "assignment_policy": split_manifest.assignment_policy,
        "validation_evidence_kind": split_manifest.validation_evidence_kind,
        "seed": split_manifest.seed,
        "deterministic_policy": split_manifest.deterministic_policy,
        "stratify_fields": split_manifest.stratify_fields,
        "partition_ratios": split_manifest.partition_ratios,
        "partition_counts": split_manifest.partition_counts,
        "assignment_row_count": split_manifest.assignment_row_count,
        "assignment_payload_fingerprint": (
            split_manifest.assignment_payload_fingerprint
        ),
        "timestamp_source": (
            None
            if split_manifest.timestamp_source is None
            else split_manifest.timestamp_source.model_dump(mode="json")
        ),
        "boundary_policy": (
            None
            if split_manifest.boundary_policy is None
            else split_manifest.boundary_policy.model_dump(mode="json")
        ),
        "timezone_normalization": split_manifest.timezone_normalization,
        "null_timestamp_policy": split_manifest.null_timestamp_policy,
        "null_timestamp_count": split_manifest.null_timestamp_count,
        "malformed_timestamp_count": split_manifest.malformed_timestamp_count,
        "excluded_count": split_manifest.excluded_count,
        "partition_time_ranges": {
            partition: value.model_dump(mode="json")
            for partition, value in split_manifest.partition_time_ranges.items()
        },
        "target_free_assignment_audit": (
            None
            if split_manifest.target_free_assignment_audit is None
            else split_manifest.target_free_assignment_audit.model_dump(mode="json")
        ),
        "loaded_source_tables": split_manifest.loaded_source_tables,
    }
    upstream_fingerprints = _ref_fingerprints(split_manifest.upstream_artifacts)
    upstream_fingerprints.update(
        {
            f"timestamp:{key}": value
            for key, value in _ref_fingerprints(
                split_manifest.upstream_timestamp_artifacts
            ).items()
        }
    )
    return semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(
                manifest_payload,
            ),
            upstream_artifact_fingerprints=upstream_fingerprints,
            execution_parameters={
                "artifact_kind": split_manifest.artifact_kind,
                "artifact_id": split_manifest.artifact_id,
            },
            producer_code_fingerprint=(
                split_manifest.producer.producer_code_fingerprint
            ),
        )
    )
