"""Run 3b review-queue materialization for the ML lab workspace."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from dev.ml_lab.lib.artifacts import write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    RAW_POOL_TIMESERIES_TABLE,
    RAW_WINDOWS_GRID_TABLE,
    build_producer_manifest,
    ensure_path_absent,
    load_review_queue_spec_file,
    read_dataset_export_manifest,
    read_label_view_manifest,
    read_parquet,
    read_representation_manifest,
    utc_now_iso,
    write_parquet_dataframe,
)
from dev.ml_lab.lib.fingerprints import (
    SemanticFingerprintInput,
    normalize_semantic_payload,
    semantic_fingerprint,
)
from dev.ml_lab.lib.manifests import ReviewQueueManifest, UpstreamArtifactRef
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    SCRIPTS_ROOT,
    dataset_export_table_partition_path,
    label_view_data_path,
    repo_relative_path,
    representation_pool_data_path,
    review_queue_data_path,
    review_queue_manifest_path,
    review_queue_path,
)
from dev.ml_lab.lib.specs.review_queues import (
    ReviewQueueEvidencePolicy,
    ReviewQueueSpec,
    SelectionRuleSpec,
)


class ReviewQueueMaterializationError(ValueError):
    """Raised when review-queue materialization cannot complete cleanly."""


def _apply_selection_rule(
    frame: pd.DataFrame,
    rule: SelectionRuleSpec,
) -> pd.Series:
    """Return the boolean mask for one review-queue selection rule."""

    if rule.field not in frame.columns:
        raise ReviewQueueMaterializationError(
            f"review queue selection field '{rule.field}' is missing from the label view"
        )
    series = frame[rule.field]
    if rule.operator == "eq":
        return series == rule.value
    if rule.operator == "ne":
        return series != rule.value
    if rule.operator == "gt":
        return series > rule.value
    if rule.operator == "ge":
        return series >= rule.value
    if rule.operator == "lt":
        return series < rule.value
    if rule.operator == "le":
        return series <= rule.value
    if rule.operator == "in":
        if not isinstance(rule.value, list):
            raise ReviewQueueMaterializationError(
                "review queue operator 'in' requires a list value"
            )
        return series.isin(rule.value)
    raise AssertionError(f"unhandled review queue operator: {rule.operator}")


def _apply_selection_rules(
    frame: pd.DataFrame,
    *,
    selection_rules: list[SelectionRuleSpec],
) -> pd.DataFrame:
    """Filter the label-view frame using deterministic selection semantics."""

    if not selection_rules:
        return frame.copy()
    mask = pd.Series(True, index=frame.index)
    for rule in selection_rules:
        mask &= _apply_selection_rule(frame, rule).fillna(False)
    return frame.loc[mask].copy()


def _ordered_queue_frame(
    frame: pd.DataFrame,
    *,
    review_queue_spec: ReviewQueueSpec,
) -> pd.DataFrame:
    """Return the selected queue rows in deterministic priority order."""

    if "pool_address" not in frame.columns:
        raise ReviewQueueMaterializationError(
            "label view is missing the required 'pool_address' column"
        )
    sort_fields = [rule.field for rule in review_queue_spec.priority_order]
    ascending = [rule.direction == "asc" for rule in review_queue_spec.priority_order]
    sort_fields.append("pool_address")
    ascending.append(True)
    ordered = frame.sort_values(
        sort_fields,
        ascending=ascending,
        kind="mergesort",
        na_position="last",
    ).reset_index(drop=True)
    ordered.insert(0, "queue_rank", range(1, len(ordered) + 1))
    return ordered


def _resolve_evidence_reference(
    *,
    dataset_id: str,
    export_id: str,
    pool_address: str,
    evidence_policy: ReviewQueueEvidencePolicy,
    representation_id: str | None,
    ml_lab_root: Path,
    repo_root: Path,
) -> tuple[str | None, str | None, bool]:
    """Resolve the best available evidence path for one queue row."""

    if evidence_policy != "linked_bundle_if_available":
        raise ReviewQueueMaterializationError(
            f"unsupported evidence policy '{evidence_policy}'"
        )

    if representation_id:
        representation_path = representation_pool_data_path(
            dataset_id,
            export_id,
            representation_id,
            pool_address,
            ml_lab_root=ml_lab_root,
        )
        if representation_path.exists():
            return (
                "dense_grid_pool_parquet",
                repo_relative_path(representation_path, repo_root=repo_root),
                False,
            )

    windows_path = dataset_export_table_partition_path(
        dataset_id,
        export_id,
        "raw",
        RAW_WINDOWS_GRID_TABLE,
        pool_address,
        ml_lab_root=ml_lab_root,
    )
    if windows_path.exists():
        return (
            "windows_15s_grid_source",
            repo_relative_path(windows_path, repo_root=repo_root),
            False,
        )

    timeseries_path = dataset_export_table_partition_path(
        dataset_id,
        export_id,
        "raw",
        RAW_POOL_TIMESERIES_TABLE,
        pool_address,
        ml_lab_root=ml_lab_root,
    )
    if timeseries_path.exists():
        return (
            "pool_timeseries",
            repo_relative_path(timeseries_path, repo_root=repo_root),
            False,
        )

    return None, None, True


def _attach_evidence_columns(
    queue_frame: pd.DataFrame,
    *,
    dataset_id: str,
    export_id: str,
    evidence_policy: ReviewQueueEvidencePolicy,
    review_queue_id: str,
    label_view_id: str,
    ml_lab_root: Path,
    repo_root: Path,
) -> pd.DataFrame:
    """Add deterministic evidence columns and queue metadata."""

    with_evidence = queue_frame.copy()
    evidence_kinds: list[str | None] = []
    evidence_paths: list[str | None] = []
    evidence_missing_flags: list[bool] = []

    for row in with_evidence.to_dict(orient="records"):
        pool_address = str(row["pool_address"])
        source_representation_id = (
            str(row["source_representation_id"])
            if row.get("source_representation_id") is not None
            and not pd.isna(row.get("source_representation_id"))
            else None
        )
        evidence_kind, evidence_path, evidence_missing = _resolve_evidence_reference(
            dataset_id=dataset_id,
            export_id=export_id,
            pool_address=pool_address,
            evidence_policy=evidence_policy,
            representation_id=source_representation_id,
            ml_lab_root=ml_lab_root,
            repo_root=repo_root,
        )
        evidence_kinds.append(evidence_kind)
        evidence_paths.append(evidence_path)
        evidence_missing_flags.append(evidence_missing)

    if "review_queue_id" in with_evidence.columns:
        with_evidence["review_queue_id"] = review_queue_id
    else:
        with_evidence.insert(1, "review_queue_id", review_queue_id)
    if "label_view_id" in with_evidence.columns:
        with_evidence["label_view_id"] = label_view_id
    else:
        with_evidence.insert(2, "label_view_id", label_view_id)
    with_evidence["source_export_id"] = export_id
    with_evidence["evidence_kind"] = evidence_kinds
    with_evidence["evidence_path"] = evidence_paths
    with_evidence["evidence_missing"] = evidence_missing_flags
    return with_evidence


def build_review_queue(
    review_queue_spec: ReviewQueueSpec,
    *,
    label_view_id: str,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> ReviewQueueManifest:
    """Materialize one deterministic review queue from frozen artifacts."""

    if label_view_id != review_queue_spec.label_view_id:
        raise ReviewQueueMaterializationError(
            f"label-view override '{label_view_id}' does not match review queue spec '{review_queue_spec.label_view_id}'"
        )

    label_view_manifest = read_label_view_manifest(
        review_queue_spec.dataset_id,
        label_view_id,
        ml_lab_root=ml_lab_root,
    )
    export_manifest = read_dataset_export_manifest(
        review_queue_spec.dataset_id,
        label_view_manifest.export_id,
        ml_lab_root=ml_lab_root,
    )
    queue_root = review_queue_path(
        review_queue_spec.dataset_id,
        review_queue_spec.review_queue_id,
        ml_lab_root=ml_lab_root,
    )
    ensure_path_absent(queue_root)
    queue_root.mkdir(parents=True, exist_ok=False)

    label_frame = read_parquet(
        label_view_data_path(
            review_queue_spec.dataset_id,
            label_view_id,
            ml_lab_root=ml_lab_root,
        )
    )
    selected = _apply_selection_rules(
        label_frame,
        selection_rules=review_queue_spec.selection,
    )
    ordered = _ordered_queue_frame(selected, review_queue_spec=review_queue_spec)
    queue_frame = _attach_evidence_columns(
        ordered,
        dataset_id=review_queue_spec.dataset_id,
        export_id=label_view_manifest.export_id,
        evidence_policy=review_queue_spec.evidence_policy,
        review_queue_id=review_queue_spec.review_queue_id,
        label_view_id=label_view_id,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
    write_parquet_dataframe(
        queue_frame,
        review_queue_data_path(
            review_queue_spec.dataset_id,
            review_queue_spec.review_queue_id,
            ml_lab_root=ml_lab_root,
        ),
    )

    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=SCRIPTS_ROOT / "build_review_queue.py",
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

    upstream_artifact_map: dict[str, UpstreamArtifactRef] = {
        f"{export_manifest.artifact_kind}:{export_manifest.export_id}": UpstreamArtifactRef(
            artifact_kind=export_manifest.artifact_kind,
            artifact_id=export_manifest.export_id,
            artifact_fingerprint=export_manifest.artifact_fingerprint,
        ),
        f"{label_view_manifest.artifact_kind}:{label_view_manifest.label_view_id}": UpstreamArtifactRef(
            artifact_kind=label_view_manifest.artifact_kind,
            artifact_id=label_view_manifest.label_view_id,
            artifact_fingerprint=label_view_manifest.artifact_fingerprint,
        ),
    }
    representation_ids = sorted(
        {
            str(value)
            for value in queue_frame.get(
                "source_representation_id", pd.Series(dtype=str)
            )
            .dropna()
            .tolist()
        }
    )
    for representation_id in representation_ids:
        try:
            representation_manifest = read_representation_manifest(
                review_queue_spec.dataset_id,
                label_view_manifest.export_id,
                representation_id,
                ml_lab_root=ml_lab_root,
            )
        except FileNotFoundError:
            continue
        upstream_artifact_map[
            f"{representation_manifest.artifact_kind}:{representation_manifest.representation_id}"
        ] = UpstreamArtifactRef(
            artifact_kind=representation_manifest.artifact_kind,
            artifact_id=representation_manifest.representation_id,
            artifact_fingerprint=representation_manifest.artifact_fingerprint,
        )

    evidence_missing_count = int(queue_frame["evidence_missing"].sum())
    artifact_fingerprint = semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(
                review_queue_spec.model_dump(mode="json", exclude_none=True)
            ),
            upstream_artifact_fingerprints={
                "dataset_export": export_manifest.artifact_fingerprint,
                "label_view": label_view_manifest.artifact_fingerprint,
                **{
                    f"derived_representation:{artifact_ref.artifact_id}": artifact_ref.artifact_fingerprint
                    for artifact_ref in upstream_artifact_map.values()
                    if artifact_ref.artifact_kind == "derived_representation"
                },
            },
            execution_parameters={
                "export_id": label_view_manifest.export_id,
                "label_view_id": label_view_id,
                "review_queue_id": review_queue_spec.review_queue_id,
                "selected_row_count": int(len(queue_frame)),
                "evidence_policy": review_queue_spec.evidence_policy,
                "evidence_missing_count": evidence_missing_count,
            },
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )

    manifest = ReviewQueueManifest(
        dataset_id=review_queue_spec.dataset_id,
        export_id=label_view_manifest.export_id,
        review_queue_id=review_queue_spec.review_queue_id,
        label_view_id=label_view_id,
        selection_predicates=tuple(
            f"{rule.field} {rule.operator} {rule.value!r}"
            for rule in review_queue_spec.selection
        ),
        priority_fields=tuple(
            f"{rule.field}:{rule.direction}"
            for rule in review_queue_spec.priority_order
        ),
        summary_fields=tuple(review_queue_spec.summary_fields),
        evidence_policy=review_queue_spec.evidence_policy,
        evidence_missing_count=evidence_missing_count,
        upstream_artifacts=tuple(upstream_artifact_map.values()),
        row_count=int(len(queue_frame)),
        produced_at_utc=utc_now_iso(),
        artifact_fingerprint=artifact_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    write_manifest(
        manifest,
        review_queue_manifest_path(
            review_queue_spec.dataset_id,
            review_queue_spec.review_queue_id,
            ml_lab_root=ml_lab_root,
        ),
    )
    return manifest


def build_review_queue_from_spec_file(
    review_queue_spec_path: Path,
    *,
    label_view_id: str,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> ReviewQueueManifest:
    """Load a review-queue spec from disk and materialize the queue."""

    review_queue_spec = load_review_queue_spec_file(review_queue_spec_path)
    return build_review_queue(
        review_queue_spec,
        label_view_id=label_view_id,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
