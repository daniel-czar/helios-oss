"""Prediction-stage execution for the Phase 5 pipeline executor."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence, cast

import pandas as pd

from dev.ml_lab.lib.artifacts import read_manifest, write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    build_producer_manifest,
    read_parquet,
    utc_now_iso,
    write_json_file,
    write_parquet_dataframe,
)
from dev.ml_lab.lib.cache import (
    artifact_id_from_fingerprint,
    cached_model_manifest_is_reusable,
    cached_prediction_manifest_is_reusable,
)
from dev.ml_lab.lib.fingerprints import (
    SemanticFingerprintInput,
    normalize_semantic_payload,
    semantic_fingerprint,
)
from dev.ml_lab.lib.manifests import (
    DecisionArtifactManifest,
    FeatureFrameManifest,
    LabelViewManifest,
    ModelArtifactManifest,
    PredictionArtifactManifest,
    PredictionHeadManifest,
    ProducerCodeManifest,
    UpstreamArtifactRef,
)
from dev.ml_lab.lib.models import load_model_bundle, save_model_bundle
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    model_artifact_path,
    model_artifact_data_path,
    model_artifact_manifest_path,
    prediction_artifact_path,
    prediction_artifact_data_path,
    prediction_artifact_manifest_path,
    relational_transform_sidecar_path,
    relational_transform_sidecar_root,
    run_metrics_path,
    repo_relative_path,
    repo_root_for_ml_lab_root,
)
from dev.ml_lab.lib.relational_runtime import RelationalSidecarFrame
from dev.ml_lab.lib.preprocessing import (
    partition_safety_by_split,
)
from dev.ml_lab.lib.specs.relational import (
    RelationalRuntimeFeatureSpec,
    expanded_relational_output_column_names,
    relational_contract_payload,
)
from dev.ml_lab.lib.runtime_inputs import load_feature_frame
from dev.ml_lab.lib.specs.loaders import LoadedSpecSet
from dev.ml_lab.lib.specs.models import ModelSpec
from dev.ml_lab.lib.specs.pipelines import PipelineSpec
from dev.ml_lab.lib.specs.stages import PredictionStageSpec
from dev.ml_lab.lib.specs.tasks import TaskSpec
from dev.ml_lab.lib.tasks import (
    feature_columns,
    prepare_stage_frame,
    resolve_stage_tasks,
)
from dev.ml_lab.lib.training import (
    StageTrainingArtifacts,
    TrainingExecutionError,
    execute_training_policy,
)
from dev.ml_lab.lib.types import ArtifactReuseStatus


class PredictionStageExecutionError(ValueError):
    """Raised when a prediction stage cannot execute cleanly."""


_SUPPORTED_KMEANS_OVERLAY_TYPES = ("binary", "boolean")


@dataclass(frozen=True)
class PredictionStageResult:
    """Execution result for one prediction stage."""

    model_manifest: ModelArtifactManifest | None
    model_materialization_status: ArtifactReuseStatus | None
    prediction_manifest: PredictionArtifactManifest
    prediction_materialization_status: ArtifactReuseStatus
    prediction_frame: pd.DataFrame
    tasks_by_head: dict[str, TaskSpec]
    training_artifacts: StageTrainingArtifacts
    relational_sidecar_summaries: dict[str, object]


def build_prediction_stage_producer_manifest(
    *,
    repo_root: Path = REPO_ROOT,
) -> tuple[ProducerCodeManifest, str | None]:
    """Return the producer manifest used for prediction-stage identity."""

    return build_producer_manifest(
        entrypoint_path=REPO_ROOT / "dev" / "ml_lab" / "scripts" / "run_pipeline.py",
        producer_module_paths=(
            Path(__file__),
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "models.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "training.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "preprocessing.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "calibration.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "conformal.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "tasks.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "cache.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "fingerprints.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "manifests.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "paths.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "relational_faiss.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "relational_kmeans.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "relational_runtime.py",
        ),
        repo_root=repo_root,
    )


def _selected_pool_addresses(
    decision_frames: Sequence[pd.DataFrame],
) -> set[str] | None:
    """Return the surviving pool population from upstream decision artifacts."""

    selected_sets: list[set[str]] = []
    for frame in decision_frames:
        if "selected" not in frame.columns:
            raise PredictionStageExecutionError(
                "decision artifact is missing the 'selected' column"
            )
        selected_sets.append(
            set(
                frame.loc[frame["selected"].astype(bool), "pool_address"]
                .astype(str)
                .tolist()
            )
        )
    if not selected_sets:
        return None
    surviving = selected_sets[0]
    for selected_set in selected_sets[1:]:
        surviving = surviving & selected_set
    return surviving


def _read_model_manifest(path: Path) -> ModelArtifactManifest | None:
    """Read an existing model manifest when it already exists."""

    if not path.exists():
        return None
    manifest = read_manifest(path)
    if not isinstance(manifest, ModelArtifactManifest):
        raise PredictionStageExecutionError(f"{path}: expected a model manifest")
    return manifest


def _read_prediction_manifest(path: Path) -> PredictionArtifactManifest | None:
    """Read an existing prediction manifest when it already exists."""

    if not path.exists():
        return None
    manifest = read_manifest(path)
    if not isinstance(manifest, PredictionArtifactManifest):
        raise PredictionStageExecutionError(f"{path}: expected a prediction manifest")
    return manifest


def _output_head_manifests(
    stage: PredictionStageSpec,
) -> tuple[PredictionHeadManifest, ...]:
    """Return the manifest-ready output-head descriptors for one stage."""

    return tuple(
        PredictionHeadManifest(
            head_id=output_head.head_id,
            task_id=output_head.task_id,
            output_kind=output_head.output_kind,
        )
        for output_head in stage.output_heads
    )


def _label_lineage(
    tasks_by_head: Mapping[str, TaskSpec],
    *,
    pipeline: PipelineSpec,
    label_manifests_by_id: Mapping[str, LabelViewManifest],
) -> tuple[list[UpstreamArtifactRef], dict[str, str], str | None]:
    """Return label lineage refs, fingerprint map, and a primary label-view ID."""

    upstream_refs: list[UpstreamArtifactRef] = []
    upstream_fingerprints: dict[str, str] = {}
    primary_label_view_id: str | None = None
    for task in tasks_by_head.values():
        label_view_id = task.label_view_id or pipeline.default_label_view_id
        if label_view_id is None:
            continue
        label_manifest = label_manifests_by_id[label_view_id]
        upstream_refs.append(
            UpstreamArtifactRef(
                artifact_kind=label_manifest.artifact_kind,
                artifact_id=label_manifest.label_view_id,
                artifact_fingerprint=label_manifest.artifact_fingerprint,
            )
        )
        upstream_fingerprints[f"label_view:{label_view_id}"] = (
            label_manifest.artifact_fingerprint
        )
        if primary_label_view_id is None:
            primary_label_view_id = label_view_id
    deduped_refs: dict[tuple[str, str], UpstreamArtifactRef] = {}
    for ref in upstream_refs:
        deduped_refs[(ref.artifact_kind, ref.artifact_id)] = ref
    return list(deduped_refs.values()), upstream_fingerprints, primary_label_view_id


def _should_persist_model_artifact(stage: PredictionStageSpec) -> bool:
    """Return whether this stage should persist a reusable model artifact."""

    return bool(stage.training_policy.final_refit)


def _normalized_stage_payload_for_fingerprint(
    stage: PredictionStageSpec,
) -> dict[str, object]:
    """Return the stage payload without empty relational declarations."""

    payload = stage.model_dump(mode="json", exclude_none=True)
    if payload.get("relational_runtime_features") == []:
        payload.pop("relational_runtime_features", None)
    return payload


def _cluster_label_output_name(
    transform_spec: RelationalRuntimeFeatureSpec,
) -> str | None:
    """Return the declared cluster-label output column, if present."""

    for output_spec in transform_spec.output_columns:
        if output_spec.kind == "cluster_label":
            assert output_spec.name is not None
            return output_spec.name
    return None


def _scalar_output_name(
    transform_spec: RelationalRuntimeFeatureSpec,
    *,
    output_kind: str,
) -> str | None:
    """Return the declared scalar output column for one output kind, if present."""

    for output_spec in transform_spec.output_columns:
        if output_spec.kind == output_kind:
            assert output_spec.name is not None
            return output_spec.name
    return None


def _nearest_distance_output_name(
    transform_spec: RelationalRuntimeFeatureSpec,
) -> str | None:
    """Return the declared nearest-centroid-distance output column, if present."""

    return _scalar_output_name(
        transform_spec,
        output_kind="nearest_centroid_distance",
    )


def _margin_output_name(
    transform_spec: RelationalRuntimeFeatureSpec,
) -> str | None:
    """Return the declared centroid-margin output column, if present."""

    return _scalar_output_name(transform_spec, output_kind="centroid_margin")


def _matching_sidecar_frame(
    *,
    relational_sidecar_frames: Sequence[RelationalSidecarFrame],
    transform_spec: RelationalRuntimeFeatureSpec,
) -> pd.DataFrame | None:
    """Return one combined sidecar frame for a transform when runtime data exists."""

    matching_frames = [
        sidecar_frame.frame.copy()
        for sidecar_frame in relational_sidecar_frames
        if sidecar_frame.transform_id == transform_spec.transform_id
    ]
    if not matching_frames:
        return None
    combined_frame = pd.concat(matching_frames, ignore_index=True, sort=False)
    sort_columns = [
        column_name
        for column_name in ("split", "pool_address", "neighbor_rank")
        if column_name in combined_frame.columns
    ]
    if sort_columns:
        combined_frame = combined_frame.sort_values(
            sort_columns,
            ascending=[True] * len(sort_columns),
            kind="mergesort",
        )
    return combined_frame.reset_index(drop=True)


def _cluster_assignments_frame(
    *,
    audit_frame: pd.DataFrame,
    transform_spec: RelationalRuntimeFeatureSpec,
) -> pd.DataFrame:
    """Return one row-level K-means assignment frame for a transform."""

    cluster_label_column = _cluster_label_output_name(transform_spec)
    if cluster_label_column is None:
        raise PredictionStageExecutionError(
            f"transform '{transform_spec.transform_id}' must declare an audit-only "
            "cluster_label output to write K-means assignment sidecars"
        )

    requested_columns = [
        "pool_address",
        "split",
        "prediction_role",
        "fold_index",
        "relational_state_fingerprint",
        "relational_fit_population_label",
        *transform_spec.input_columns,
        *expanded_relational_output_column_names(transform_spec),
    ]
    label_field = (
        transform_spec.sidecar.label_field
        if transform_spec.sidecar is not None
        else None
    )
    if label_field is not None:
        requested_columns.append(label_field)

    available_columns = [
        column_name
        for column_name in requested_columns
        if column_name in audit_frame.columns
    ]
    assignments_frame = audit_frame.loc[:, available_columns].copy()
    assignments_frame[cluster_label_column] = pd.to_numeric(
        assignments_frame[cluster_label_column], errors="coerce"
    ).astype(int)
    return assignments_frame.sort_values(
        ["split", "pool_address"],
        ascending=[True, True],
        kind="mergesort",
    ).reset_index(drop=True)


def _feature_summary_payload(
    cluster_frame: pd.DataFrame,
    *,
    input_columns: Sequence[str],
) -> dict[str, float]:
    """Return reviewer-legible per-feature means for one cluster."""

    summary: dict[str, float] = {}
    for column_name in input_columns:
        if column_name not in cluster_frame.columns:
            continue
        values = pd.to_numeric(cluster_frame[column_name], errors="coerce").dropna()
        if not values.empty:
            summary[column_name] = float(values.mean())
    return summary


def _unsupported_overlay_summary(
    *,
    label_field: str | None,
    reason: str,
    observed_dtype: str | None = None,
) -> dict[str, object]:
    """Return one explicit non-computed overlay-summary payload."""

    summary: dict[str, object] = {
        "status": "not_computed",
        "reason": reason,
        "supported_overlay_types": list(_SUPPORTED_KMEANS_OVERLAY_TYPES),
    }
    if label_field is not None:
        summary["field"] = label_field
    if observed_dtype is not None:
        summary["observed_dtype"] = observed_dtype
    return summary


def _binary_overlay_values(
    frame: pd.DataFrame,
    *,
    label_field: str | None,
) -> tuple[pd.Series | None, str | None, dict[str, object] | None]:
    """Return validated binary/boolean overlay values and their overlay type."""

    if label_field is None:
        return (
            None,
            None,
            _unsupported_overlay_summary(
                label_field=None,
                reason="not_requested",
            ),
        )
    if label_field not in frame.columns:
        return (
            None,
            None,
            _unsupported_overlay_summary(
                label_field=label_field,
                reason="label_field_missing",
            ),
        )

    raw_values = frame[label_field].dropna()
    if raw_values.empty:
        return (
            None,
            None,
            _unsupported_overlay_summary(
                label_field=label_field,
                reason="no_non_null_overlay_values",
                observed_dtype=str(frame[label_field].dtype),
            ),
        )

    if pd.api.types.is_bool_dtype(raw_values):
        return raw_values.astype(int), "boolean", None

    if not pd.api.types.is_numeric_dtype(raw_values):
        return (
            None,
            None,
            _unsupported_overlay_summary(
                label_field=label_field,
                reason="unsupported_categorical_string_overlay",
                observed_dtype=str(frame[label_field].dtype),
            ),
        )

    numeric_values = pd.to_numeric(raw_values, errors="coerce").dropna()
    if len(numeric_values) != len(raw_values):
        return (
            None,
            None,
            _unsupported_overlay_summary(
                label_field=label_field,
                reason="non_numeric_overlay_values",
                observed_dtype=str(frame[label_field].dtype),
            ),
        )
    unique_values = {float(value) for value in numeric_values.unique().tolist()}
    if not unique_values.issubset({0.0, 1.0}):
        return (
            None,
            None,
            _unsupported_overlay_summary(
                label_field=label_field,
                reason="unsupported_non_binary_numeric_overlay",
                observed_dtype=str(frame[label_field].dtype),
            ),
        )
    return numeric_values.astype(float), "binary", None


def _binary_overlay_summary(
    frame: pd.DataFrame,
    *,
    label_field: str | None,
) -> dict[str, object]:
    """Return a state-safe binary/boolean overlay summary."""

    overlay_values, overlay_type, omission_summary = _binary_overlay_values(
        frame,
        label_field=label_field,
    )
    if omission_summary is not None:
        return omission_summary
    assert overlay_values is not None
    assert overlay_type is not None

    positive_count = int(overlay_values.sum())
    count = int(overlay_values.count())
    return {
        "status": "computed",
        "field": label_field,
        "overlay_type": overlay_type,
        "positive_rate": float(overlay_values.mean()),
        "positive_count": positive_count,
        "negative_count": int(count - positive_count),
        "count": count,
        "supported_overlay_types": list(_SUPPORTED_KMEANS_OVERLAY_TYPES),
    }


def _label_positive_rate_from_overlay(summary: Mapping[str, object]) -> float | None:
    """Return the legacy positive-rate field when an overlay summary computed."""

    if summary.get("status") != "computed":
        return None
    raw_positive_rate = summary.get("positive_rate")
    if not isinstance(raw_positive_rate, int | float):
        return None
    return float(raw_positive_rate)


def _required_overlay_number(summary: Mapping[str, object], *, key: str) -> float:
    """Return one required numeric value from a computed overlay summary."""

    raw_value = summary.get(key)
    if not isinstance(raw_value, int | float):
        raise PredictionStageExecutionError(
            f"computed K-means overlay summary is missing numeric '{key}'"
        )
    return float(raw_value)


def _kmeans_silhouette_summary() -> dict[str, object]:
    """Return explicit silhouette omission provenance for current K-means reports."""

    return {
        "status": "not_computed",
        "reason": "comparable_transformed_geometry_not_persisted",
        "requires": "persisted comparable transformed geometry for the scored rows",
    }


def _cluster_payloads_for_state(
    *,
    state_frame: pd.DataFrame,
    transform_spec: RelationalRuntimeFeatureSpec,
    label_field: str | None,
    overall_label_positive_rate: float | None,
) -> tuple[dict[str, int], dict[str, object]]:
    """Return cluster summaries scoped to one fitted-state boundary."""

    cluster_label_column = _cluster_label_output_name(transform_spec)
    if cluster_label_column is None:
        raise PredictionStageExecutionError(
            f"transform '{transform_spec.transform_id}' is missing cluster assignments"
        )

    nearest_distance_column = _nearest_distance_output_name(transform_spec)
    margin_column = _margin_output_name(transform_spec)
    clusters: dict[str, object] = {}
    cluster_sizes: dict[str, int] = {}
    for cluster_id, cluster_frame in state_frame.groupby(
        cluster_label_column,
        sort=True,
    ):
        cluster_key = str(int(cluster_id))
        cluster_sizes[cluster_key] = int(len(cluster_frame))
        cluster_payload: dict[str, object] = {
            "row_count": int(len(cluster_frame)),
            "split_counts": {
                str(split_name): int(count)
                for split_name, count in cluster_frame["split"]
                .astype(str)
                .value_counts()
                .sort_index()
                .items()
            },
            "prediction_roles": sorted(
                cluster_frame["prediction_role"].dropna().astype(str).unique().tolist()
            ),
            "feature_means": _feature_summary_payload(
                cluster_frame,
                input_columns=transform_spec.input_columns,
            ),
        }
        if (
            nearest_distance_column is not None
            and nearest_distance_column in cluster_frame
        ):
            nearest_distance_values = pd.to_numeric(
                cluster_frame[nearest_distance_column],
                errors="coerce",
            ).dropna()
            if not nearest_distance_values.empty:
                cluster_payload["nearest_distance_mean"] = float(
                    nearest_distance_values.mean()
                )
        if margin_column is not None and margin_column in cluster_frame:
            margin_values = pd.to_numeric(
                cluster_frame[margin_column],
                errors="coerce",
            ).dropna()
            if not margin_values.empty:
                cluster_payload["centroid_margin_mean"] = float(margin_values.mean())
        label_overlay_summary = _binary_overlay_summary(
            cluster_frame,
            label_field=label_field,
        )
        cluster_payload["label_overlay_summary"] = label_overlay_summary
        label_positive_rate = _label_positive_rate_from_overlay(label_overlay_summary)
        if label_positive_rate is not None:
            cluster_payload["label_positive_rate"] = label_positive_rate
            cluster_payload["label_positive_count"] = int(
                _required_overlay_number(
                    label_overlay_summary,
                    key="positive_count",
                )
            )
            cluster_payload["label_count"] = int(
                _required_overlay_number(label_overlay_summary, key="count")
            )
            if overall_label_positive_rate is not None:
                cluster_payload["label_enrichment_vs_overall"] = (
                    float(label_positive_rate / overall_label_positive_rate)
                    if overall_label_positive_rate > 0.0
                    else None
                )
        clusters[cluster_key] = cluster_payload
    return cluster_sizes, clusters


def _kmeans_cohort_report_payload(
    *,
    assignments_frame: pd.DataFrame,
    transform_spec: RelationalRuntimeFeatureSpec,
) -> dict[str, object]:
    """Return one aggregate K-means cohort report payload."""

    cluster_label_column = _cluster_label_output_name(transform_spec)
    if cluster_label_column is None:
        raise PredictionStageExecutionError(
            f"transform '{transform_spec.transform_id}' is missing cluster assignments"
        )

    label_field = (
        transform_spec.sidecar.label_field
        if transform_spec.sidecar is not None
        else None
    )
    overlay_summary = _binary_overlay_summary(
        assignments_frame,
        label_field=label_field,
    )
    overall_label_positive_rate = _label_positive_rate_from_overlay(overlay_summary)
    state_groups: dict[str, dict[str, object]] = {}
    state_key_column = "relational_state_fingerprint"
    if (
        state_key_column in assignments_frame.columns
        and assignments_frame[state_key_column].notna().any()
    ):
        grouped_state_frames = assignments_frame.groupby(
            state_key_column,
            sort=True,
            dropna=False,
        )
    else:
        grouped_state_frames = [("__single_state__", assignments_frame)]

    total_cluster_count = 0
    for raw_state_key, state_frame in grouped_state_frames:
        state_key = str(raw_state_key)
        state_overlay_summary = _binary_overlay_summary(
            state_frame,
            label_field=label_field,
        )
        state_overall_label_positive_rate = _label_positive_rate_from_overlay(
            state_overlay_summary
        )
        cluster_sizes, clusters = _cluster_payloads_for_state(
            state_frame=state_frame,
            transform_spec=transform_spec,
            label_field=label_field,
            overall_label_positive_rate=state_overall_label_positive_rate,
        )
        state_payload: dict[str, object] = {
            "relational_state_fingerprint": state_key,
            "row_count": int(len(state_frame)),
            "cluster_count": int(len(cluster_sizes)),
            "cluster_sizes": cluster_sizes,
            "overall_label_positive_rate": state_overall_label_positive_rate,
            "label_overlay_summary": state_overlay_summary,
            "clusters": clusters,
            "split_counts": {
                str(split_name): int(count)
                for split_name, count in state_frame["split"]
                .astype(str)
                .value_counts()
                .sort_index()
                .items()
            },
            "prediction_roles": sorted(
                state_frame["prediction_role"].dropna().astype(str).unique().tolist()
            ),
        }
        if "relational_fit_population_label" in state_frame.columns:
            fit_population_labels = sorted(
                state_frame["relational_fit_population_label"]
                .dropna()
                .astype(str)
                .unique()
                .tolist()
            )
            if len(fit_population_labels) == 1:
                state_payload["fit_population_label"] = fit_population_labels[0]
            elif fit_population_labels:
                state_payload["fit_population_labels"] = fit_population_labels
        if "fold_index" in state_frame.columns:
            fold_indices = sorted(
                {
                    int(fold_index)
                    for fold_index in state_frame["fold_index"].dropna().tolist()
                }
            )
            if fold_indices:
                state_payload["fold_indices"] = fold_indices
        state_groups[state_key] = state_payload
        total_cluster_count += len(cluster_sizes)

    report: dict[str, object] = {
        "transform_id": transform_spec.transform_id,
        "method": transform_spec.method,
        "row_count": int(len(assignments_frame)),
        "cluster_count": int(total_cluster_count),
        "state_group_count": int(len(state_groups)),
        "label_field": label_field,
        "overall_label_positive_rate": overall_label_positive_rate,
        "label_overlay_summary": overlay_summary,
        "silhouette": _kmeans_silhouette_summary(),
        "input_columns": list(transform_spec.input_columns),
        "state_groups": state_groups,
    }
    if len(state_groups) == 1:
        only_state = next(iter(state_groups.values()))
        report["cluster_sizes"] = dict(
            cast(dict[str, int], only_state["cluster_sizes"])
        )
        report["clusters"] = dict(cast(dict[str, object], only_state["clusters"]))
    return report


def _query_split_counts(frame: pd.DataFrame) -> dict[str, int]:
    """Return query-level split counts for a retrieval sidecar frame."""

    query_frame = frame.loc[:, ["pool_address", "split"]].drop_duplicates()
    return {
        str(split_name): int(count)
        for split_name, count in query_frame["split"]
        .astype(str)
        .value_counts()
        .sort_index()
        .items()
    }


def _faiss_transform_source_metadata(
    transform_spec: RelationalRuntimeFeatureSpec,
) -> tuple[str | None, str | None]:
    """Return the declared FAISS label source metadata for one transform."""

    label_fields = {
        output_spec.label_field
        for output_spec in transform_spec.output_columns
        if output_spec.label_field is not None
    }
    target_task_ids = {
        output_spec.target_task_id
        for output_spec in transform_spec.output_columns
        if output_spec.target_task_id is not None
    }
    if transform_spec.sidecar is not None:
        if transform_spec.sidecar.label_field is not None:
            label_fields.add(transform_spec.sidecar.label_field)
        if transform_spec.sidecar.target_task_id is not None:
            target_task_ids.add(transform_spec.sidecar.target_task_id)
    label_field = next(iter(label_fields)) if label_fields else None
    target_task_id = next(iter(target_task_ids)) if target_task_ids else None
    return label_field, target_task_id


def _faiss_retrieval_summary_payload(
    *,
    retrieval_frame: pd.DataFrame,
    transform_spec: RelationalRuntimeFeatureSpec,
) -> dict[str, object]:
    """Return one aggregate FAISS retrieval summary payload."""

    label_field, target_task_id = _faiss_transform_source_metadata(transform_spec)
    mean_distance_column = _scalar_output_name(
        transform_spec,
        output_kind="mean_neighbor_distance",
    )
    local_density_column = _scalar_output_name(
        transform_spec,
        output_kind="local_density",
    )
    neighbor_ratio_column = _scalar_output_name(
        transform_spec,
        output_kind="neighbor_label_ratio",
    )
    state_groups: dict[str, dict[str, object]] = {}
    state_key_column = "relational_state_fingerprint"
    if (
        state_key_column in retrieval_frame.columns
        and retrieval_frame[state_key_column].notna().any()
    ):
        grouped_state_frames = retrieval_frame.groupby(
            state_key_column,
            sort=True,
            dropna=False,
        )
    else:
        grouped_state_frames = [("__single_state__", retrieval_frame)]

    for raw_state_key, state_frame in grouped_state_frames:
        query_frame = state_frame.drop_duplicates(subset=["pool_address"], keep="first")
        query_mean_neighbor_distances = (
            pd.to_numeric(query_frame[mean_distance_column], errors="coerce").dropna()
            if mean_distance_column is not None
            and mean_distance_column in query_frame.columns
            else pd.to_numeric(
                state_frame.groupby("pool_address", sort=False)[
                    "neighbor_distance"
                ].mean(),
                errors="coerce",
            ).dropna()
        )
        query_local_densities = (
            pd.to_numeric(query_frame[local_density_column], errors="coerce").dropna()
            if local_density_column is not None
            and local_density_column in query_frame.columns
            else (1.0 / query_mean_neighbor_distances.clip(lower=1e-9))
        )
        state_payload: dict[str, object] = {
            "relational_state_fingerprint": str(raw_state_key),
            "row_count": int(len(state_frame)),
            "query_row_count": int(len(query_frame)),
            "split_counts": _query_split_counts(state_frame),
            "prediction_roles": (
                sorted(
                    query_frame["prediction_role"]
                    .dropna()
                    .astype(str)
                    .unique()
                    .tolist()
                )
                if "prediction_role" in query_frame.columns
                else []
            ),
            "mean_neighbor_distance_mean": float(query_mean_neighbor_distances.mean()),
            "local_density_mean": float(query_local_densities.mean()),
        }
        if (
            neighbor_ratio_column is not None
            and neighbor_ratio_column in query_frame.columns
        ):
            ratio_values = pd.to_numeric(
                query_frame[neighbor_ratio_column],
                errors="coerce",
            ).dropna()
            if not ratio_values.empty:
                state_payload["neighbor_label_ratio_mean"] = float(ratio_values.mean())
        if "label_source_kind" in state_frame.columns:
            source_kinds = sorted(
                state_frame["label_source_kind"].dropna().astype(str).unique().tolist()
            )
            if len(source_kinds) == 1:
                state_payload["label_source_kind"] = source_kinds[0]
        if "target_task_id" in state_frame.columns:
            target_task_ids = sorted(
                state_frame["target_task_id"].dropna().astype(str).unique().tolist()
            )
            if len(target_task_ids) == 1:
                state_payload["target_task_id"] = target_task_ids[0]
        for source_column, payload_key in (
            ("relational_fit_requested_row_count", "requested_fit_row_count"),
            ("relational_fit_eligible_row_count", "eligible_fit_row_count"),
            ("relational_fit_excluded_row_count", "excluded_fit_row_count"),
            ("relational_archive_row_count", "archive_row_count"),
        ):
            if source_column in state_frame.columns:
                values = pd.to_numeric(
                    state_frame[source_column], errors="coerce"
                ).dropna()
                if not values.empty:
                    state_payload[payload_key] = int(values.iloc[0])
        if "relational_fit_population_label" in state_frame.columns:
            fit_population_labels = sorted(
                state_frame["relational_fit_population_label"]
                .dropna()
                .astype(str)
                .unique()
                .tolist()
            )
            if len(fit_population_labels) == 1:
                state_payload["fit_population_label"] = fit_population_labels[0]
            elif fit_population_labels:
                state_payload["fit_population_labels"] = fit_population_labels
        if "fold_index" in state_frame.columns:
            fold_indices = sorted(
                {
                    int(fold_index)
                    for fold_index in state_frame["fold_index"].dropna().tolist()
                }
            )
            if fold_indices:
                state_payload["fold_indices"] = fold_indices
        state_groups[str(raw_state_key)] = state_payload

    summary: dict[str, object] = {
        "transform_id": transform_spec.transform_id,
        "method": transform_spec.method,
        "row_count": int(len(retrieval_frame)),
        "query_row_count": int(retrieval_frame["pool_address"].astype(str).nunique()),
        "k": int(transform_spec.params.get("k", 0)),
        "label_field": label_field,
        "label_source_kind": (
            "task_target"
            if target_task_id is not None
            else "label_field" if label_field is not None else None
        ),
        "target_task_id": target_task_id,
        "input_columns": list(transform_spec.input_columns),
        "state_group_count": int(len(state_groups)),
        "state_groups": state_groups,
        "split_counts": _query_split_counts(retrieval_frame),
    }
    if len(state_groups) == 1:
        only_state = next(iter(state_groups.values()))
        summary["mean_neighbor_distance_mean"] = float(
            cast(float, only_state["mean_neighbor_distance_mean"])
        )
        summary["local_density_mean"] = float(
            cast(float, only_state["local_density_mean"])
        )
        if "neighbor_label_ratio_mean" in only_state:
            summary["neighbor_label_ratio_mean"] = float(
                cast(float, only_state["neighbor_label_ratio_mean"])
            )
        if "fit_population_label" in only_state:
            summary["fit_population_label"] = str(
                cast(str, only_state["fit_population_label"])
            )
        for key in (
            "requested_fit_row_count",
            "eligible_fit_row_count",
            "excluded_fit_row_count",
            "archive_row_count",
        ):
            if key in only_state:
                summary[key] = int(cast(int, only_state[key]))
    return summary


def _kmeans_sidecar_summary_payload(
    *,
    run_id: str,
    stage_id: str,
    transform_spec: RelationalRuntimeFeatureSpec,
    cohort_report: dict[str, object] | None,
    ml_lab_root: Path,
    include_run_local_paths: bool,
) -> dict[str, object]:
    """Return the report-facing sidecar summary for one transform."""

    repo_root = repo_root_for_ml_lab_root(ml_lab_root)
    assignments_path = (
        relational_transform_sidecar_path(
            run_id,
            stage_id,
            transform_spec.transform_id,
            ml_lab_root=ml_lab_root,
            file_name="cluster_assignments.parquet",
        )
        if include_run_local_paths
        else None
    )
    cohort_report_path = (
        relational_transform_sidecar_path(
            run_id,
            stage_id,
            transform_spec.transform_id,
            ml_lab_root=ml_lab_root,
            file_name="cohort_report.json",
        )
        if include_run_local_paths
        else None
    )
    return {
        "transform_id": transform_spec.transform_id,
        "method": transform_spec.method,
        "sink": (
            transform_spec.sidecar.sink
            if transform_spec.sidecar is not None
            else "run_local"
        ),
        "assignments_path": (
            repo_relative_path(assignments_path, repo_root=repo_root)
            if assignments_path is not None
            else None
        ),
        "cohort_report_path": (
            repo_relative_path(cohort_report_path, repo_root=repo_root)
            if cohort_report_path is not None and cohort_report is not None
            else None
        ),
        "cohort_report": cohort_report,
    }


def _faiss_sidecar_summary_payload(
    *,
    run_id: str,
    stage_id: str,
    transform_spec: RelationalRuntimeFeatureSpec,
    retrieval_summary: dict[str, object] | None,
    ml_lab_root: Path,
    include_run_local_paths: bool,
) -> dict[str, object]:
    """Return the report-facing FAISS sidecar summary for one transform."""

    repo_root = repo_root_for_ml_lab_root(ml_lab_root)
    retrieval_rows_path = (
        relational_transform_sidecar_path(
            run_id,
            stage_id,
            transform_spec.transform_id,
            ml_lab_root=ml_lab_root,
            file_name="retrieval_rows.parquet",
        )
        if include_run_local_paths
        else None
    )
    retrieval_summary_path = (
        relational_transform_sidecar_path(
            run_id,
            stage_id,
            transform_spec.transform_id,
            ml_lab_root=ml_lab_root,
            file_name="retrieval_summary.json",
        )
        if include_run_local_paths
        else None
    )
    return {
        "transform_id": transform_spec.transform_id,
        "method": transform_spec.method,
        "sink": (
            transform_spec.sidecar.sink
            if transform_spec.sidecar is not None
            else "run_local"
        ),
        "retrieval_rows_path": (
            repo_relative_path(
                retrieval_rows_path,
                repo_root=repo_root,
            )
            if retrieval_rows_path is not None
            else None
        ),
        "retrieval_summary_path": (
            repo_relative_path(retrieval_summary_path, repo_root=repo_root)
            if retrieval_summary_path is not None and retrieval_summary is not None
            else None
        ),
        "retrieval_summary": retrieval_summary,
    }


def _read_sidecar_json_payload(path: Path) -> dict[str, object] | None:
    """Read one sidecar JSON payload when it exists and is well-formed."""

    if not path.exists():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise PredictionStageExecutionError(f"{path} must contain a JSON object")
    return {str(key): value for key, value in payload.items()}


def _source_run_stage_sidecar_summary(
    *,
    source_run_id: str,
    stage_id: str,
    transform_spec: RelationalRuntimeFeatureSpec,
    ml_lab_root: Path,
) -> dict[str, object] | None:
    """Load one prior stage-report sidecar summary for reuse-time report hydration."""

    metrics_path = run_metrics_path(source_run_id, ml_lab_root=ml_lab_root)
    if not metrics_path.exists():
        return None
    metrics_payload = json.loads(metrics_path.read_text(encoding="utf-8"))
    if not isinstance(metrics_payload, dict):
        raise PredictionStageExecutionError(
            f"{metrics_path} must contain a JSON object"
        )
    stage_reports = metrics_payload.get("stage_reports")
    if not isinstance(stage_reports, dict):
        return None
    raw_stage_report = stage_reports.get(stage_id)
    if not isinstance(raw_stage_report, dict):
        return None
    relational_summary = raw_stage_report.get("relational_summary")
    if not isinstance(relational_summary, dict):
        return None
    raw_sidecars = relational_summary.get("sidecars")
    if not isinstance(raw_sidecars, dict):
        return None
    raw_summary = raw_sidecars.get(transform_spec.transform_id)
    if not isinstance(raw_summary, dict):
        return None

    normalized_summary = {str(key): value for key, value in raw_summary.items()}
    normalized_summary["transform_id"] = transform_spec.transform_id
    normalized_summary["method"] = transform_spec.method
    if transform_spec.sidecar is not None:
        normalized_summary["sink"] = transform_spec.sidecar.sink
        if not transform_spec.sidecar.writes_run_local_files:
            for path_key in (
                "assignments_path",
                "cohort_report_path",
                "retrieval_rows_path",
                "retrieval_summary_path",
            ):
                normalized_summary[path_key] = None
    return normalized_summary


def _stage_evaluator_only_sidecar_summary(
    *,
    source_run_id: str,
    target_run_id: str,
    stage_id: str,
    transform_spec: RelationalRuntimeFeatureSpec,
    ml_lab_root: Path,
) -> dict[str, object]:
    """Return one evaluator-only summary without writing run-local sidecar files."""

    summary_from_stage_report = _source_run_stage_sidecar_summary(
        source_run_id=source_run_id,
        stage_id=stage_id,
        transform_spec=transform_spec,
        ml_lab_root=ml_lab_root,
    )
    if summary_from_stage_report is not None:
        return summary_from_stage_report

    source_root = relational_transform_sidecar_root(
        source_run_id,
        stage_id,
        transform_spec.transform_id,
        ml_lab_root=ml_lab_root,
    )
    if transform_spec.method == "kmeans_centroid_features":
        cohort_report = _read_sidecar_json_payload(source_root / "cohort_report.json")
        return _kmeans_sidecar_summary_payload(
            run_id=target_run_id,
            stage_id=stage_id,
            transform_spec=transform_spec,
            cohort_report=cohort_report,
            ml_lab_root=ml_lab_root,
            include_run_local_paths=False,
        )
    if transform_spec.method == "faiss_neighbor_features":
        retrieval_summary = _read_sidecar_json_payload(
            source_root / "retrieval_summary.json"
        )
        return _faiss_sidecar_summary_payload(
            run_id=target_run_id,
            stage_id=stage_id,
            transform_spec=transform_spec,
            retrieval_summary=retrieval_summary,
            ml_lab_root=ml_lab_root,
            include_run_local_paths=False,
        )
    raise PredictionStageExecutionError(
        f"unsupported relational sidecar method '{transform_spec.method}'"
    )


def _copy_existing_relational_sidecars(
    *,
    source_run_id: str,
    target_run_id: str,
    stage: PredictionStageSpec,
    ml_lab_root: Path,
) -> dict[str, object]:
    """Copy prior run-local sidecars into the current run when artifacts are reused."""

    summaries: dict[str, object] = {}
    for transform_spec in stage.relational_runtime_features:
        if (
            transform_spec.sidecar is not None
            and not transform_spec.sidecar.writes_run_local_files
        ):
            summaries[transform_spec.transform_id] = (
                _stage_evaluator_only_sidecar_summary(
                    source_run_id=source_run_id,
                    target_run_id=target_run_id,
                    stage_id=stage.id,
                    transform_spec=transform_spec,
                    ml_lab_root=ml_lab_root,
                )
            )
            continue
        source_root = relational_transform_sidecar_root(
            source_run_id,
            stage.id,
            transform_spec.transform_id,
            ml_lab_root=ml_lab_root,
        )
        if not source_root.exists():
            continue
        target_root = relational_transform_sidecar_root(
            target_run_id,
            stage.id,
            transform_spec.transform_id,
            ml_lab_root=ml_lab_root,
        )
        target_root.mkdir(parents=True, exist_ok=True)
        for source_path in source_root.iterdir():
            if source_path.is_file():
                shutil.copy2(source_path, target_root / source_path.name)
        if transform_spec.method == "kmeans_centroid_features":
            cohort_report: dict[str, object] | None = None
            cohort_report_path = target_root / "cohort_report.json"
            if cohort_report_path.exists():
                cohort_report = json.loads(
                    cohort_report_path.read_text(encoding="utf-8")
                )
            summaries[transform_spec.transform_id] = _kmeans_sidecar_summary_payload(
                run_id=target_run_id,
                stage_id=stage.id,
                transform_spec=transform_spec,
                cohort_report=cohort_report,
                ml_lab_root=ml_lab_root,
                include_run_local_paths=True,
            )
        elif transform_spec.method == "faiss_neighbor_features":
            retrieval_summary: dict[str, object] | None = None
            retrieval_summary_path = target_root / "retrieval_summary.json"
            if retrieval_summary_path.exists():
                retrieval_summary = json.loads(
                    retrieval_summary_path.read_text(encoding="utf-8")
                )
            summaries[transform_spec.transform_id] = _faiss_sidecar_summary_payload(
                run_id=target_run_id,
                stage_id=stage.id,
                transform_spec=transform_spec,
                retrieval_summary=retrieval_summary,
                ml_lab_root=ml_lab_root,
                include_run_local_paths=True,
            )
    return summaries


def _materialize_relational_sidecars(
    *,
    stage: PredictionStageSpec,
    relational_audit_frame: pd.DataFrame | None,
    relational_sidecar_frames: Sequence[RelationalSidecarFrame],
    source_run_id: str,
    run_id: str,
    ml_lab_root: Path,
) -> dict[str, object]:
    """Write or copy run-local relational sidecars for the current stage."""

    if not stage.relational_runtime_features:
        return {}
    if relational_audit_frame is None and not relational_sidecar_frames:
        return _copy_existing_relational_sidecars(
            source_run_id=source_run_id,
            target_run_id=run_id,
            stage=stage,
            ml_lab_root=ml_lab_root,
        )

    summaries: dict[str, object] = {}
    for transform_spec in stage.relational_runtime_features:
        write_run_local_sidecars = (
            transform_spec.sidecar is None
            or transform_spec.sidecar.writes_run_local_files
        )
        if transform_spec.method == "kmeans_centroid_features":
            if relational_audit_frame is None:
                continue
            assignments_frame = _cluster_assignments_frame(
                audit_frame=relational_audit_frame,
                transform_spec=transform_spec,
            )
            if write_run_local_sidecars:
                assignments_path = relational_transform_sidecar_path(
                    run_id,
                    stage.id,
                    transform_spec.transform_id,
                    ml_lab_root=ml_lab_root,
                    file_name="cluster_assignments.parquet",
                )
                write_parquet_dataframe(assignments_frame, assignments_path)

            cohort_report: dict[str, object] | None = None
            if (
                transform_spec.sidecar is not None
                and transform_spec.sidecar.kind == "cohort_report"
            ):
                cohort_report = _kmeans_cohort_report_payload(
                    assignments_frame=assignments_frame,
                    transform_spec=transform_spec,
                )
                if write_run_local_sidecars:
                    write_json_file(
                        relational_transform_sidecar_path(
                            run_id,
                            stage.id,
                            transform_spec.transform_id,
                            ml_lab_root=ml_lab_root,
                            file_name="cohort_report.json",
                        ),
                        cohort_report,
                    )

            summaries[transform_spec.transform_id] = _kmeans_sidecar_summary_payload(
                run_id=run_id,
                stage_id=stage.id,
                transform_spec=transform_spec,
                cohort_report=cohort_report,
                ml_lab_root=ml_lab_root,
                include_run_local_paths=write_run_local_sidecars,
            )
            continue

        if transform_spec.method != "faiss_neighbor_features":
            continue
        if transform_spec.sidecar is None:
            continue
        if transform_spec.sidecar.kind != "retrieval_rows":
            raise PredictionStageExecutionError(
                f"transform '{transform_spec.transform_id}' must declare sidecar.kind='retrieval_rows' for FAISS sidecars"
            )
        retrieval_frame = _matching_sidecar_frame(
            relational_sidecar_frames=relational_sidecar_frames,
            transform_spec=transform_spec,
        )
        if retrieval_frame is None:
            raise PredictionStageExecutionError(
                f"transform '{transform_spec.transform_id}' is missing FAISS retrieval audit rows"
            )
        retrieval_rows_path = relational_transform_sidecar_path(
            run_id,
            stage.id,
            transform_spec.transform_id,
            ml_lab_root=ml_lab_root,
            file_name="retrieval_rows.parquet",
        )
        if write_run_local_sidecars:
            write_parquet_dataframe(retrieval_frame, retrieval_rows_path)
        retrieval_summary = _faiss_retrieval_summary_payload(
            retrieval_frame=retrieval_frame,
            transform_spec=transform_spec,
        )
        if write_run_local_sidecars:
            write_json_file(
                relational_transform_sidecar_path(
                    run_id,
                    stage.id,
                    transform_spec.transform_id,
                    ml_lab_root=ml_lab_root,
                    file_name="retrieval_summary.json",
                ),
                retrieval_summary,
            )
        summaries[transform_spec.transform_id] = _faiss_sidecar_summary_payload(
            run_id=run_id,
            stage_id=stage.id,
            transform_spec=transform_spec,
            retrieval_summary=retrieval_summary,
            ml_lab_root=ml_lab_root,
            include_run_local_paths=write_run_local_sidecars,
        )
    return summaries


def _model_artifact_fingerprint(
    *,
    stage: PredictionStageSpec,
    model_spec: ModelSpec,
    tasks_by_head: Mapping[str, TaskSpec],
    feature_manifest: FeatureFrameManifest,
    preprocessing_contract: Mapping[str, object],
    label_fingerprints: Mapping[str, str],
    decision_fingerprints: Mapping[str, str],
    stage_row_count: int,
    preprocessing_state_fingerprint: str | None,
    relational_state_fingerprint: str | None,
    producer_code_fingerprint: str,
) -> str:
    """Return the semantic fingerprint for one reusable model artifact."""

    return semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(
                {
                    "model": model_spec.model_dump(mode="json", exclude_none=True),
                    "stage": _normalized_stage_payload_for_fingerprint(stage),
                    "tasks_by_head": {
                        head_id: task.model_dump(mode="json", exclude_none=True)
                        for head_id, task in sorted(tasks_by_head.items())
                    },
                    "preprocessing_contract": dict(preprocessing_contract),
                    "preprocessing_state_fingerprint": preprocessing_state_fingerprint,
                    "relational_state_fingerprint": relational_state_fingerprint,
                }
            ),
            upstream_artifact_fingerprints={
                "feature_frame": feature_manifest.artifact_fingerprint,
                **label_fingerprints,
                **decision_fingerprints,
            },
            execution_parameters={
                "feature_frame_id": feature_manifest.feature_frame_id,
                "row_count": stage_row_count,
                "training_mode": stage.training_policy.mode,
            },
            producer_code_fingerprint=producer_code_fingerprint,
        )
    )


def _prediction_artifact_fingerprint(
    *,
    stage: PredictionStageSpec,
    tasks_by_head: Mapping[str, TaskSpec],
    preprocessing_contract: Mapping[str, object],
    model_fingerprint: str,
    decision_fingerprints: Mapping[str, str],
    stage_row_count: int,
    preprocessing_state_fingerprint: str | None,
    relational_state_fingerprint: str | None,
    producer_code_fingerprint: str,
) -> str:
    """Return the semantic fingerprint for one reusable prediction artifact."""

    return semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(
                {
                    "stage": _normalized_stage_payload_for_fingerprint(stage),
                    "tasks_by_head": {
                        head_id: task.model_dump(mode="json", exclude_none=True)
                        for head_id, task in sorted(tasks_by_head.items())
                    },
                    "preprocessing_contract": dict(preprocessing_contract),
                    "preprocessing_state_fingerprint": preprocessing_state_fingerprint,
                    "relational_state_fingerprint": relational_state_fingerprint,
                }
            ),
            upstream_artifact_fingerprints={
                "model": model_fingerprint,
                **decision_fingerprints,
            },
            execution_parameters={
                "row_count": stage_row_count,
                "head_count": len(stage.output_heads),
            },
            producer_code_fingerprint=producer_code_fingerprint,
        )
    )


def run_prediction_stage(
    stage: PredictionStageSpec,
    *,
    pipeline: PipelineSpec,
    loaded_specs: LoadedSpecSet,
    feature_manifest: FeatureFrameManifest,
    feature_columns_with_missing: Mapping[str, int],
    label_manifests_by_id: Mapping[str, LabelViewManifest],
    label_frames_by_id: Mapping[str, pd.DataFrame],
    upstream_decision_manifests: Sequence[DecisionArtifactManifest],
    upstream_decision_frames: Sequence[pd.DataFrame],
    run_id: str,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> PredictionStageResult:
    """Execute one prediction stage with artifact-aware cache reuse."""

    model_spec = loaded_specs.models.get(stage.model_id)
    if model_spec is None:
        raise PredictionStageExecutionError(
            f"missing model spec '{stage.model_id}' for stage '{stage.id}'"
        )
    model_spec = model_spec
    tasks_by_head = resolve_stage_tasks(stage.output_heads, loaded_specs=loaded_specs)
    selected_pool_addresses = _selected_pool_addresses(upstream_decision_frames)
    feature_frame = load_feature_frame(
        dataset_id=pipeline.dataset_id,
        feature_frame_id=stage.feature_frame_id,
        ml_lab_root=ml_lab_root,
    )
    stage_frame = prepare_stage_frame(
        feature_frame,
        tasks_by_head=tasks_by_head,
        label_frames_by_id=label_frames_by_id,
        pipeline_default_label_view_id=pipeline.default_label_view_id,
        allowed_pool_addresses=selected_pool_addresses,
    )
    feature_column_names = feature_columns(feature_manifest)
    split_spec = loaded_specs.splits.get(pipeline.split_id)
    if split_spec is None:
        raise PredictionStageExecutionError(
            f"missing split spec '{pipeline.split_id}' for stage '{stage.id}'"
        )
    declared_split_order = [partition.name for partition in split_spec.partitions]
    decision_refs = [
        UpstreamArtifactRef(
            artifact_kind=manifest.artifact_kind,
            artifact_id=manifest.decision_artifact_id,
            artifact_fingerprint=manifest.artifact_fingerprint,
        )
        for manifest in upstream_decision_manifests
    ]
    decision_fingerprints = {
        f"decision:{manifest.stage_id}": manifest.artifact_fingerprint
        for manifest in upstream_decision_manifests
    }
    label_refs, label_fingerprints, primary_label_view_id = _label_lineage(
        tasks_by_head,
        pipeline=pipeline,
        label_manifests_by_id=label_manifests_by_id,
    )
    preprocessing_contract = dict(feature_manifest.preprocessing_contract)

    producer, producer_git_sha = build_prediction_stage_producer_manifest(
        repo_root=repo_root
    )
    prepared_full_fit_runtime = None
    prepared_full_fit_relational_runtime = None
    relational_contract = relational_contract_payload(stage.relational_runtime_features)
    try:
        preview_training_artifacts = execute_training_policy(
            model_spec=model_spec,
            tasks_by_head=tasks_by_head,
            stage_frame=stage_frame,
            feature_columns=feature_column_names,
            output_heads=stage.output_heads,
            training_policy=stage.training_policy,
            preprocessing_contract=preprocessing_contract,
            producer_code_fingerprint=producer.producer_code_fingerprint,
            relational_runtime_features=stage.relational_runtime_features,
            declared_split_order=declared_split_order,
            preprocessing_only=True,
        )
    except TrainingExecutionError as exc:
        raise PredictionStageExecutionError(str(exc)) from exc
    if stage.training_policy.mode == "full_fit":
        prepared_full_fit_runtime = (
            preview_training_artifacts.prepared_preprocessing_state
        )
        if prepared_full_fit_runtime is None:
            raise PredictionStageExecutionError(
                "full_fit preprocessing preview did not return a prepared state"
            )
        prepared_full_fit_relational_runtime = (
            preview_training_artifacts.prepared_relational_runtime_state
        )
    model_preprocessing_state_fingerprint = (
        preview_training_artifacts.preprocessing_state_fingerprint
    )
    model_relational_state_fingerprint = (
        preview_training_artifacts.relational_state_fingerprint
    )
    prediction_preprocessing_state_fingerprint = (
        preview_training_artifacts.prediction_preprocessing_state_fingerprint
        or model_preprocessing_state_fingerprint
    )
    prediction_relational_state_fingerprint = (
        preview_training_artifacts.prediction_relational_state_fingerprint
        or model_relational_state_fingerprint
    )
    model_preprocessing_provenance = dict(
        preview_training_artifacts.model_preprocessing_provenance
    )
    model_relational_provenance = dict(
        preview_training_artifacts.model_relational_provenance
    )
    prediction_preprocessing_provenance = dict(
        preview_training_artifacts.prediction_preprocessing_provenance
    )
    prediction_relational_provenance = dict(
        preview_training_artifacts.prediction_relational_provenance
    )
    preprocessing_provenance_kind = (
        preview_training_artifacts.prediction_preprocessing_provenance_kind
    )
    relational_provenance_kind = (
        preview_training_artifacts.prediction_relational_provenance_kind
    )
    preview_oof_fold_preprocessing_states = (
        preview_training_artifacts.oof_fold_preprocessing_states
    )
    preview_oof_fold_relational_states = (
        preview_training_artifacts.oof_fold_relational_states
    )
    preview_heldout_safe_preprocessing_state = (
        preview_training_artifacts.heldout_safe_preprocessing_state
    )
    preview_heldout_safe_relational_state = (
        preview_training_artifacts.heldout_safe_relational_state
    )

    model_fingerprint = _model_artifact_fingerprint(
        stage=stage,
        model_spec=model_spec,
        tasks_by_head=tasks_by_head,
        feature_manifest=feature_manifest,
        preprocessing_contract=preprocessing_contract,
        label_fingerprints=label_fingerprints,
        decision_fingerprints=decision_fingerprints,
        stage_row_count=int(len(stage_frame)),
        preprocessing_state_fingerprint=model_preprocessing_state_fingerprint,
        relational_state_fingerprint=model_relational_state_fingerprint,
        producer_code_fingerprint=producer.producer_code_fingerprint,
    )
    model_artifact_id = artifact_id_from_fingerprint(
        "model",
        stage_id=stage.id,
        fingerprint=model_fingerprint,
    )
    persist_model_artifact = _should_persist_model_artifact(stage)
    model_manifest: ModelArtifactManifest | None = None
    model_status: ArtifactReuseStatus | None = None
    training_artifacts: StageTrainingArtifacts | None = None
    if persist_model_artifact:
        model_manifest_path_value = model_artifact_manifest_path(
            model_artifact_id,
            ml_lab_root=ml_lab_root,
        )
        model_manifest = _read_model_manifest(model_manifest_path_value)
        if model_manifest is not None and not cached_model_manifest_is_reusable(
            model_manifest,
            feature_manifest=feature_manifest,
            relational_features_declared=bool(stage.relational_runtime_features),
        ):
            shutil.rmtree(
                model_artifact_path(model_artifact_id, ml_lab_root=ml_lab_root)
            )
            model_manifest = None
        if model_manifest is None:
            try:
                training_artifacts = execute_training_policy(
                    model_spec=model_spec,
                    tasks_by_head=tasks_by_head,
                    stage_frame=stage_frame,
                    feature_columns=feature_column_names,
                    output_heads=stage.output_heads,
                    training_policy=stage.training_policy,
                    preprocessing_contract=preprocessing_contract,
                    producer_code_fingerprint=producer.producer_code_fingerprint,
                    relational_runtime_features=stage.relational_runtime_features,
                    declared_split_order=declared_split_order,
                    prepared_full_fit_runtime=prepared_full_fit_runtime,
                    prepared_full_fit_relational_runtime=(
                        prepared_full_fit_relational_runtime
                    ),
                )
            except TrainingExecutionError as exc:
                raise PredictionStageExecutionError(str(exc)) from exc
            save_model_bundle(
                training_artifacts.model_bundle,
                model_artifact_data_path(model_artifact_id, ml_lab_root=ml_lab_root),
            )
            model_manifest = ModelArtifactManifest(
                dataset_id=pipeline.dataset_id,
                export_id=pipeline.export_id,
                model_artifact_id=model_artifact_id,
                source_run_id=run_id,
                stage_id=stage.id,
                model_id=model_spec.model_id,
                feature_frame_id=feature_manifest.feature_frame_id,
                split_id=pipeline.split_id,
                label_view_id=primary_label_view_id,
                training_policy=stage.training_policy.model_dump(
                    mode="json", exclude_none=True
                ),
                preprocessing_contract=preprocessing_contract,
                preprocessing_state_fingerprint=(
                    training_artifacts.preprocessing_state_fingerprint
                    or model_preprocessing_state_fingerprint
                ),
                preprocessing_provenance=(
                    training_artifacts.model_preprocessing_provenance
                    or model_preprocessing_provenance
                ),
                relational_contract=relational_contract,
                relational_state_fingerprint=(
                    training_artifacts.relational_state_fingerprint
                    or model_relational_state_fingerprint
                ),
                relational_provenance=(
                    training_artifacts.model_relational_provenance
                    or model_relational_provenance
                ),
                training_provenance=training_artifacts.training_provenance,
                upstream_artifacts=tuple(
                    [
                        UpstreamArtifactRef(
                            artifact_kind=feature_manifest.artifact_kind,
                            artifact_id=feature_manifest.feature_frame_id,
                            artifact_fingerprint=feature_manifest.artifact_fingerprint,
                        ),
                        *label_refs,
                        *decision_refs,
                    ]
                ),
                artifact_fingerprint=model_fingerprint,
                producer=producer,
                producer_git_sha=producer_git_sha,
                produced_at_utc=utc_now_iso(),
            )
            write_manifest(model_manifest, model_manifest_path_value)
            model_status = "built"
        else:
            model_status = "reused"
            loaded_model_bundle = load_model_bundle(
                model_artifact_data_path(model_artifact_id, ml_lab_root=ml_lab_root)
            )
            bundle_preprocessing_fingerprint = loaded_model_bundle.get(
                "preprocessing_state_fingerprint"
            )
            if (
                model_manifest.preprocessing_state_fingerprint is not None
                and bundle_preprocessing_fingerprint
                != model_manifest.preprocessing_state_fingerprint
            ):
                raise PredictionStageExecutionError(
                    "cached full_fit model bundle preprocessing fingerprint does "
                    "not match its manifest"
                )
            bundle_relational_fingerprint = loaded_model_bundle.get(
                "relational_state_fingerprint"
            )
            if (
                model_manifest.relational_state_fingerprint is not None
                and bundle_relational_fingerprint
                != model_manifest.relational_state_fingerprint
            ):
                raise PredictionStageExecutionError(
                    "cached full_fit model bundle relational fingerprint does not "
                    "match its manifest"
                )
            training_artifacts = StageTrainingArtifacts(
                model_bundle=loaded_model_bundle,
                prediction_frame=pd.DataFrame(),
                partition_row_counts={},
                partition_file_names={},
                split_prediction_roles={},
                training_provenance=model_manifest.training_provenance,
                preprocessing_state_fingerprint=(
                    model_manifest.preprocessing_state_fingerprint
                ),
                relational_state_fingerprint=(
                    model_manifest.relational_state_fingerprint
                ),
                prediction_preprocessing_state_fingerprint=(
                    model_manifest.preprocessing_state_fingerprint
                ),
                model_preprocessing_provenance=model_manifest.preprocessing_provenance,
                prediction_relational_state_fingerprint=(
                    model_manifest.relational_state_fingerprint
                ),
                model_relational_provenance=model_manifest.relational_provenance,
                calibration_provenance=None,
                conformal_provenance=None,
                relational_audit_frame=None,
            )

    prediction_fingerprint = _prediction_artifact_fingerprint(
        stage=stage,
        tasks_by_head=tasks_by_head,
        preprocessing_contract=preprocessing_contract,
        model_fingerprint=model_fingerprint,
        decision_fingerprints=decision_fingerprints,
        stage_row_count=int(len(stage_frame)),
        preprocessing_state_fingerprint=prediction_preprocessing_state_fingerprint,
        relational_state_fingerprint=prediction_relational_state_fingerprint,
        producer_code_fingerprint=producer.producer_code_fingerprint,
    )
    prediction_artifact_id = artifact_id_from_fingerprint(
        "prediction",
        stage_id=stage.id,
        fingerprint=prediction_fingerprint,
    )
    prediction_manifest_path_value = prediction_artifact_manifest_path(
        prediction_artifact_id,
        ml_lab_root=ml_lab_root,
    )
    prediction_manifest = _read_prediction_manifest(prediction_manifest_path_value)
    if prediction_manifest is not None and not cached_prediction_manifest_is_reusable(
        prediction_manifest,
        feature_manifest=feature_manifest,
        relational_features_declared=bool(stage.relational_runtime_features),
    ):
        shutil.rmtree(
            prediction_artifact_path(prediction_artifact_id, ml_lab_root=ml_lab_root)
        )
        prediction_manifest = None
    if prediction_manifest is None:
        output_head_manifests = _output_head_manifests(stage)
        if training_artifacts is None or training_artifacts.prediction_frame.empty:
            try:
                training_artifacts = execute_training_policy(
                    model_spec=model_spec,
                    tasks_by_head=tasks_by_head,
                    stage_frame=stage_frame,
                    feature_columns=feature_column_names,
                    output_heads=stage.output_heads,
                    training_policy=stage.training_policy,
                    preprocessing_contract=preprocessing_contract,
                    producer_code_fingerprint=producer.producer_code_fingerprint,
                    relational_runtime_features=stage.relational_runtime_features,
                    declared_split_order=declared_split_order,
                    prepared_full_fit_runtime=prepared_full_fit_runtime,
                    prepared_full_fit_relational_runtime=(
                        prepared_full_fit_relational_runtime
                    ),
                    reusable_model_bundle=(
                        training_artifacts.model_bundle
                        if (
                            training_artifacts is not None
                            and stage.training_policy.mode == "full_fit"
                            and training_artifacts.model_bundle
                        )
                        else None
                    ),
                )
            except TrainingExecutionError as exc:
                raise PredictionStageExecutionError(str(exc)) from exc
        assert training_artifacts is not None
        prediction_frame = training_artifacts.prediction_frame.copy()
        prediction_frame.insert(2, "stage_id", stage.id)
        prediction_frame["source_run_id"] = run_id
        prediction_frame["source_export_id"] = pipeline.export_id
        prediction_frame["artifact_fingerprint"] = prediction_fingerprint
        write_parquet_dataframe(
            prediction_frame,
            prediction_artifact_data_path(
                prediction_artifact_id,
                ml_lab_root=ml_lab_root,
            ),
        )
        for prediction_role, file_name in sorted(
            training_artifacts.partition_file_names.items()
        ):
            role_frame = prediction_frame.loc[
                prediction_frame["prediction_role"] == prediction_role
            ].copy()
            write_parquet_dataframe(
                role_frame,
                prediction_artifact_data_path(
                    prediction_artifact_id,
                    ml_lab_root=ml_lab_root,
                    file_name=file_name,
                ),
            )
        prediction_manifest = PredictionArtifactManifest(
            dataset_id=pipeline.dataset_id,
            export_id=pipeline.export_id,
            prediction_artifact_id=prediction_artifact_id,
            source_run_id=run_id,
            stage_id=stage.id,
            source_model_artifact_id=(
                model_artifact_id if model_manifest is not None else None
            ),
            source_feature_frame_id=feature_manifest.feature_frame_id,
            heads=output_head_manifests,
            partition_row_counts=training_artifacts.partition_row_counts,
            partition_file_names=training_artifacts.partition_file_names,
            split_prediction_roles=training_artifacts.split_prediction_roles,
            preprocessing_contract=preprocessing_contract,
            preprocessing_state_fingerprint=(
                training_artifacts.prediction_preprocessing_state_fingerprint
                or prediction_preprocessing_state_fingerprint
            ),
            preprocessing_provenance_kind=(
                training_artifacts.prediction_preprocessing_provenance_kind
                or preprocessing_provenance_kind
            ),
            preprocessing_provenance=(
                training_artifacts.prediction_preprocessing_provenance
                or prediction_preprocessing_provenance
            ),
            relational_contract=relational_contract,
            relational_state_fingerprint=(
                training_artifacts.prediction_relational_state_fingerprint
                or prediction_relational_state_fingerprint
            ),
            relational_provenance_kind=(
                training_artifacts.prediction_relational_provenance_kind
                or relational_provenance_kind
            ),
            relational_provenance=(
                training_artifacts.prediction_relational_provenance
                or prediction_relational_provenance
            ),
            partition_safety_by_split=partition_safety_by_split(
                training_artifacts.split_prediction_roles
            ),
            oof_fold_preprocessing_states=(
                training_artifacts.oof_fold_preprocessing_states
                or preview_oof_fold_preprocessing_states
            ),
            heldout_safe_preprocessing_state=(
                training_artifacts.heldout_safe_preprocessing_state
                or preview_heldout_safe_preprocessing_state
            ),
            oof_fold_relational_states=(
                training_artifacts.oof_fold_relational_states
                or preview_oof_fold_relational_states
            ),
            heldout_safe_relational_state=(
                training_artifacts.heldout_safe_relational_state
                or preview_heldout_safe_relational_state
            ),
            training_provenance=training_artifacts.training_provenance,
            calibration_provenance=training_artifacts.calibration_provenance,
            conformal_provenance=training_artifacts.conformal_provenance,
            upstream_artifacts=tuple(
                (
                    [
                        UpstreamArtifactRef(
                            artifact_kind=model_manifest.artifact_kind,
                            artifact_id=model_manifest.model_artifact_id,
                            artifact_fingerprint=model_manifest.artifact_fingerprint,
                        )
                    ]
                    if model_manifest is not None
                    else []
                )
                + [*decision_refs]
            ),
            row_count=int(len(prediction_frame)),
            produced_at_utc=utc_now_iso(),
            artifact_fingerprint=prediction_fingerprint,
            producer=producer,
            producer_git_sha=producer_git_sha,
        )
        write_manifest(prediction_manifest, prediction_manifest_path_value)
        prediction_status: ArtifactReuseStatus = "built"
    else:
        prediction_status = "reused"
        prediction_frame = read_parquet(
            prediction_artifact_data_path(
                prediction_artifact_id,
                ml_lab_root=ml_lab_root,
            )
        )
        if training_artifacts is None:
            training_artifacts = StageTrainingArtifacts(
                model_bundle={},
                prediction_frame=pd.DataFrame(),
                partition_row_counts=prediction_manifest.partition_row_counts,
                partition_file_names=prediction_manifest.partition_file_names,
                split_prediction_roles=prediction_manifest.split_prediction_roles,
                training_provenance=prediction_manifest.training_provenance,
                preprocessing_state_fingerprint=(
                    prediction_manifest.preprocessing_state_fingerprint
                ),
                relational_state_fingerprint=(
                    prediction_manifest.relational_state_fingerprint
                ),
                prediction_preprocessing_state_fingerprint=(
                    prediction_manifest.preprocessing_state_fingerprint
                ),
                prediction_relational_state_fingerprint=(
                    prediction_manifest.relational_state_fingerprint
                ),
                prediction_preprocessing_provenance=(
                    prediction_manifest.preprocessing_provenance
                ),
                prediction_preprocessing_provenance_kind=(
                    prediction_manifest.preprocessing_provenance_kind
                ),
                prediction_relational_provenance=(
                    prediction_manifest.relational_provenance
                ),
                prediction_relational_provenance_kind=(
                    prediction_manifest.relational_provenance_kind
                ),
                oof_fold_preprocessing_states=(
                    prediction_manifest.oof_fold_preprocessing_states
                ),
                heldout_safe_preprocessing_state=(
                    prediction_manifest.heldout_safe_preprocessing_state
                ),
                oof_fold_relational_states=(
                    prediction_manifest.oof_fold_relational_states
                ),
                heldout_safe_relational_state=(
                    prediction_manifest.heldout_safe_relational_state
                ),
                calibration_provenance=prediction_manifest.calibration_provenance,
                conformal_provenance=prediction_manifest.conformal_provenance,
                relational_audit_frame=None,
            )

    assert training_artifacts is not None
    relational_sidecar_summaries = _materialize_relational_sidecars(
        stage=stage,
        relational_audit_frame=training_artifacts.relational_audit_frame,
        relational_sidecar_frames=training_artifacts.relational_sidecar_frames,
        source_run_id=prediction_manifest.source_run_id,
        run_id=run_id,
        ml_lab_root=ml_lab_root,
    )
    return PredictionStageResult(
        model_manifest=model_manifest,
        model_materialization_status=model_status,
        prediction_manifest=prediction_manifest,
        prediction_materialization_status=prediction_status,
        prediction_frame=prediction_frame,
        tasks_by_head=tasks_by_head,
        training_artifacts=training_artifacts,
        relational_sidecar_summaries=relational_sidecar_summaries,
    )
