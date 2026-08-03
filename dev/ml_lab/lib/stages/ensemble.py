"""Compatible-head ensemble execution for the Phase 4 pipeline executor."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

import pandas as pd

from dev.ml_lab.lib.artifacts import read_manifest, write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    build_producer_manifest,
    read_parquet,
    utc_now_iso,
    write_parquet_dataframe,
)
from dev.ml_lab.lib.cache import artifact_id_from_fingerprint
from dev.ml_lab.lib.fingerprints import (
    SemanticFingerprintInput,
    normalize_semantic_payload,
    semantic_fingerprint,
)
from dev.ml_lab.lib.manifests import (
    DecisionArtifactManifest,
    EnsembleArtifactManifest,
    PredictionArtifactManifest,
    PredictionHeadManifest,
    PredictionInputRef,
    UpstreamArtifactRef,
)
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    ensemble_artifact_manifest_path,
    prediction_artifact_data_path,
    prediction_artifact_manifest_path,
)
from dev.ml_lab.lib.specs.loaders import LoadedSpecSet
from dev.ml_lab.lib.specs.pipelines import PipelineSpec
from dev.ml_lab.lib.specs.stages import EnsembleStageSpec
from dev.ml_lab.lib.specs.tasks import TaskSpec
from dev.ml_lab.lib.types import ArtifactReuseStatus


class EnsembleStageExecutionError(ValueError):
    """Raised when an ensemble stage cannot execute cleanly."""


@dataclass(frozen=True)
class EnsembleStageResult:
    """Execution result for one ensemble stage."""

    ensemble_manifest: EnsembleArtifactManifest
    ensemble_materialization_status: ArtifactReuseStatus
    prediction_manifest: PredictionArtifactManifest
    prediction_materialization_status: ArtifactReuseStatus
    prediction_frame: pd.DataFrame
    tasks_by_head: dict[str, TaskSpec]


def _read_ensemble_manifest(path: Path) -> EnsembleArtifactManifest | None:
    """Read an existing ensemble manifest when it already exists."""

    if not path.exists():
        return None
    manifest = read_manifest(path)
    if not isinstance(manifest, EnsembleArtifactManifest):
        raise EnsembleStageExecutionError(f"{path}: expected an ensemble manifest")
    return manifest


def _read_prediction_manifest(path: Path) -> PredictionArtifactManifest | None:
    """Read an existing ensemble-output prediction manifest when it exists."""

    if not path.exists():
        return None
    manifest = read_manifest(path)
    if not isinstance(manifest, PredictionArtifactManifest):
        raise EnsembleStageExecutionError(f"{path}: expected a prediction manifest")
    return manifest


def _selected_pool_addresses(
    decision_frames: Sequence[pd.DataFrame],
) -> set[str] | None:
    """Return the surviving pool population from upstream decisions."""

    selected_sets: list[set[str]] = []
    for frame in decision_frames:
        if "selected" not in frame.columns:
            raise EnsembleStageExecutionError(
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


def _head_frame(
    prediction_frame: pd.DataFrame,
    *,
    input_stage_id: str,
    head_id: str,
    surviving_pool_addresses: set[str] | None,
) -> pd.DataFrame:
    """Return one normalized input head frame."""

    head_frame = prediction_frame.loc[
        prediction_frame["head_id"] == head_id,
        ["pool_address", "split", "primary_value", "predicted_label"],
    ].copy()
    if surviving_pool_addresses is not None:
        head_frame = head_frame.loc[
            head_frame["pool_address"].astype(str).isin(surviving_pool_addresses)
        ].copy()
    head_frame.rename(
        columns={
            "primary_value": f"primary_value__{input_stage_id}",
            "predicted_label": f"predicted_label__{input_stage_id}",
        },
        inplace=True,
    )
    return head_frame


def _normalized_rank(series: pd.Series) -> pd.Series:
    """Return a 0-1 descending rank score where larger values rank higher."""

    if series.empty:
        return series
    if len(series) == 1:
        return pd.Series([1.0], index=series.index)
    ranks = series.rank(method="average", ascending=False)
    return 1.0 - ((ranks - 1.0) / (len(series) - 1.0))


def _ensemble_primary_values(
    merged_frame: pd.DataFrame,
    *,
    stage: EnsembleStageSpec,
) -> tuple[pd.Series, list[int | None], list[str | None]]:
    """Return the Phase 4 ensemble output payload columns."""

    input_stage_ids = [head_ref.stage_id for head_ref in stage.inputs]
    score_columns = [f"primary_value__{stage_id}" for stage_id in input_stage_ids]

    if stage.policy.type == "weighted_score":
        total_weight = sum(stage.policy.weights.values())
        weighted_sum = sum(
            merged_frame[f"primary_value__{stage_id}"] * stage.policy.weights[stage_id]
            for stage_id in input_stage_ids
        )
        primary_values = weighted_sum / total_weight
        predicted_labels: list[int | None] = [
            int(value >= 0.5) for value in primary_values
        ]
        aux_payloads: list[str | None] = [
            json.dumps(
                {
                    "inputs": {
                        stage_id: float(row[f"primary_value__{stage_id}"])
                        for stage_id in input_stage_ids
                    }
                },
                sort_keys=True,
            )
            for _, row in merged_frame.iterrows()
        ]
        return primary_values, predicted_labels, aux_payloads

    if stage.policy.type == "rank_average":
        ranked_columns = [
            _normalized_rank(merged_frame[column_name]) for column_name in score_columns
        ]
        primary_values = sum(ranked_columns) / len(ranked_columns)
        predicted_labels = [None for _ in range(len(primary_values))]
        rank_aux_payloads: list[str | None] = [None for _ in range(len(primary_values))]
        return primary_values, predicted_labels, rank_aux_payloads

    if stage.policy.type == "vote":
        vote_columns: list[pd.Series] = []
        for stage_id in input_stage_ids:
            label_column = f"predicted_label__{stage_id}"
            if (
                label_column in merged_frame.columns
                and not merged_frame[label_column].isna().all()
            ):
                vote_columns.append(
                    pd.to_numeric(merged_frame[label_column], errors="coerce")
                    .fillna(0)
                    .astype(int)
                )
            else:
                vote_columns.append(
                    (merged_frame[f"primary_value__{stage_id}"] >= 0.5).astype(int)
                )
        vote_count = sum(vote_columns)
        minimum_votes = stage.policy.minimum_votes or len(vote_columns)
        primary_values = vote_count / len(vote_columns)
        predicted_labels = [int(value >= minimum_votes) for value in vote_count]
        vote_aux_payloads: list[str | None] = [None for _ in range(len(primary_values))]
        return primary_values, predicted_labels, vote_aux_payloads

    raise EnsembleStageExecutionError(
        f"unsupported ensemble policy type '{stage.policy.type}'"
    )


def run_ensemble_stage(
    stage: EnsembleStageSpec,
    *,
    pipeline: PipelineSpec,
    loaded_specs: LoadedSpecSet,
    input_prediction_manifests: Mapping[str, PredictionArtifactManifest],
    input_prediction_frames: Mapping[str, pd.DataFrame],
    upstream_decision_manifests: Sequence[DecisionArtifactManifest],
    upstream_decision_frames: Sequence[pd.DataFrame],
    run_id: str,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> EnsembleStageResult:
    """Execute one narrow compatible-head ensemble stage."""

    surviving_pool_addresses = _selected_pool_addresses(upstream_decision_frames)
    merged_frame: pd.DataFrame | None = None
    input_refs: list[PredictionInputRef] = []
    upstream_refs: list[UpstreamArtifactRef] = []
    upstream_fingerprints: dict[str, str] = {}

    for head_ref in stage.inputs:
        prediction_manifest = input_prediction_manifests.get(head_ref.stage_id)
        prediction_frame = input_prediction_frames.get(head_ref.stage_id)
        if prediction_manifest is None or prediction_frame is None:
            raise EnsembleStageExecutionError(
                f"missing prediction input for stage '{head_ref.stage_id}'"
            )
        head_frame = _head_frame(
            prediction_frame,
            input_stage_id=head_ref.stage_id,
            head_id=head_ref.head_id,
            surviving_pool_addresses=surviving_pool_addresses,
        )
        if merged_frame is None:
            merged_frame = head_frame
        else:
            merged_frame = merged_frame.merge(
                head_frame,
                on=["pool_address", "split"],
                how="inner",
            )
        input_refs.append(
            PredictionInputRef(
                prediction_artifact_id=prediction_manifest.prediction_artifact_id,
                stage_id=head_ref.stage_id,
                head_id=head_ref.head_id,
                artifact_fingerprint=prediction_manifest.artifact_fingerprint,
            )
        )
        upstream_refs.append(
            UpstreamArtifactRef(
                artifact_kind=prediction_manifest.artifact_kind,
                artifact_id=prediction_manifest.prediction_artifact_id,
                artifact_fingerprint=prediction_manifest.artifact_fingerprint,
            )
        )
        upstream_fingerprints[f"prediction:{head_ref.stage_id}"] = (
            prediction_manifest.artifact_fingerprint
        )

    if merged_frame is None or merged_frame.empty:
        raise EnsembleStageExecutionError(
            f"ensemble stage '{stage.id}' resolved to zero compatible input rows"
        )

    task = loaded_specs.tasks.get(stage.output_head.task_id)
    if task is None:
        raise EnsembleStageExecutionError(
            f"missing ensemble output task '{stage.output_head.task_id}'"
        )

    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=REPO_ROOT / "dev" / "ml_lab" / "scripts" / "run_pipeline.py",
        producer_module_paths=(
            Path(__file__),
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "cache.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "manifests.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "paths.py",
        ),
        repo_root=REPO_ROOT,
    )

    prediction_fingerprint = semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(
                stage.model_dump(mode="json", exclude_none=True)
            ),
            upstream_artifact_fingerprints={
                **upstream_fingerprints,
                **{
                    f"decision:{manifest.stage_id}": manifest.artifact_fingerprint
                    for manifest in upstream_decision_manifests
                },
            },
            execution_parameters={
                "row_count": int(len(merged_frame)),
                "policy_type": stage.policy.type,
            },
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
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
    if prediction_manifest is None:
        primary_values, predicted_labels, aux_payloads = _ensemble_primary_values(
            merged_frame,
            stage=stage,
        )
        prediction_frame = pd.DataFrame(
            {
                "pool_address": merged_frame["pool_address"].astype(str),
                "split": merged_frame["split"].astype(str),
                "stage_id": stage.id,
                "head_id": stage.output_head.head_id,
                "task_id": stage.output_head.task_id,
                "output_kind": stage.output_head.output_kind,
                "primary_value": primary_values.astype(float),
                "predicted_label": predicted_labels,
                "aux_payload_json": aux_payloads,
                "prediction_set": [None] * len(merged_frame),
                "source_run_id": run_id,
                "source_export_id": pipeline.export_id,
                "artifact_fingerprint": prediction_fingerprint,
            }
        )
        write_parquet_dataframe(
            prediction_frame,
            prediction_artifact_data_path(
                prediction_artifact_id,
                ml_lab_root=ml_lab_root,
            ),
        )
        prediction_manifest = PredictionArtifactManifest(
            dataset_id=pipeline.dataset_id,
            export_id=pipeline.export_id,
            prediction_artifact_id=prediction_artifact_id,
            source_run_id=run_id,
            stage_id=stage.id,
            source_model_artifact_id=None,
            source_feature_frame_id=None,
            heads=(
                PredictionHeadManifest(
                    head_id=stage.output_head.head_id,
                    task_id=stage.output_head.task_id,
                    output_kind=stage.output_head.output_kind,
                ),
            ),
            upstream_artifacts=tuple(
                [
                    *upstream_refs,
                    *[
                        UpstreamArtifactRef(
                            artifact_kind=manifest.artifact_kind,
                            artifact_id=manifest.decision_artifact_id,
                            artifact_fingerprint=manifest.artifact_fingerprint,
                        )
                        for manifest in upstream_decision_manifests
                    ],
                ]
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

    ensemble_fingerprint = semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(
                stage.model_dump(mode="json", exclude_none=True)
            ),
            upstream_artifact_fingerprints={
                **upstream_fingerprints,
                "output_prediction": prediction_manifest.artifact_fingerprint,
            },
            execution_parameters={
                "row_count": int(len(prediction_frame)),
                "policy_type": stage.policy.type,
            },
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )
    ensemble_artifact_id = artifact_id_from_fingerprint(
        "ensemble",
        stage_id=stage.id,
        fingerprint=ensemble_fingerprint,
    )
    ensemble_manifest_path_value = ensemble_artifact_manifest_path(
        ensemble_artifact_id,
        ml_lab_root=ml_lab_root,
    )
    ensemble_manifest = _read_ensemble_manifest(ensemble_manifest_path_value)
    if ensemble_manifest is None:
        ensemble_manifest = EnsembleArtifactManifest(
            dataset_id=pipeline.dataset_id,
            export_id=pipeline.export_id,
            ensemble_artifact_id=ensemble_artifact_id,
            source_run_id=run_id,
            stage_id=stage.id,
            inputs=tuple(input_refs),
            policy_type=stage.policy.type,
            output_prediction_artifact_id=prediction_manifest.prediction_artifact_id,
            output_head=PredictionHeadManifest(
                head_id=stage.output_head.head_id,
                task_id=stage.output_head.task_id,
                output_kind=stage.output_head.output_kind,
            ),
            upstream_artifacts=tuple(upstream_refs),
            produced_at_utc=utc_now_iso(),
            artifact_fingerprint=ensemble_fingerprint,
            producer=producer,
            producer_git_sha=producer_git_sha,
        )
        write_manifest(ensemble_manifest, ensemble_manifest_path_value)
        ensemble_status: ArtifactReuseStatus = "built"
    else:
        ensemble_status = "reused"

    return EnsembleStageResult(
        ensemble_manifest=ensemble_manifest,
        ensemble_materialization_status=ensemble_status,
        prediction_manifest=prediction_manifest,
        prediction_materialization_status=prediction_status,
        prediction_frame=prediction_frame,
        tasks_by_head={stage.output_head.head_id: task},
    )
