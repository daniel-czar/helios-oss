"""Generic Phase 4 pipeline executor for artifact-aware DAG execution."""

from __future__ import annotations

import os

# IMPORTANT: Import faiss before any module that transitively loads LightGBM or
# sklearn.  On macOS ARM64, LightGBM, sklearn, and faiss each bundle their own
# libomp.  Whichever initializes the OpenMP runtime first wins; if LightGBM's
# Homebrew libomp loads first, FAISS's native search segfaults due to ABI
# incompatibility.  The ordinary CLI now primes this guard only for pipelines
# that actually declare FAISS runtime transforms, because importing faiss first
# also makes XGBoost segfault on macOS ARM64 during real fit.
if os.environ.get("HELIOS_ML_LAB_IMPORT_FAISS_FIRST", "1") == "1":
    try:
        import faiss as _faiss_omp_guard  # noqa: F401
    except (ImportError, OSError):
        pass

import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence, TypeAlias

import pandas as pd

from dev.ml_lab.lib.artifacts import (
    canonical_manifest_path,
    read_manifest,
    write_manifest,
)
from dev.ml_lab.lib.bootstrap_common import build_producer_manifest, utc_now_iso
from dev.ml_lab.lib.fingerprints import (
    SemanticFingerprintInput,
    normalize_semantic_payload,
    semantic_fingerprint,
)
from dev.ml_lab.lib.manifests import Manifest, RunArtifactRef, RunManifest
from dev.ml_lab.lib.paths import (
    MANIFEST_FILE_NAME,
    ML_LAB_ROOT,
    REPO_ROOT,
    repo_relative_path,
    repo_root_for_ml_lab_root,
    run_manifest_path,
    run_metrics_path,
    run_path,
    run_pipeline_report_path,
    run_summary_path,
)
from dev.ml_lab.lib.pipeline_dag import LoadedPipeline, load_validated_pipeline
from dev.ml_lab.lib.reports import render_pipeline_report
from dev.ml_lab.lib.reports import render_run_summary
from dev.ml_lab.lib.registry import refresh_registry
from dev.ml_lab.lib.runtime_inputs import (
    PipelineRuntimeInputs,
    load_label_frame,
    resolve_runtime_inputs,
)
from dev.ml_lab.lib.specs.validation import (
    SpecValidationError,
    validate_pipeline_execution_preflight,
)
from dev.ml_lab.lib.specs.stages import (
    DecisionStageSpec,
    EnsembleStageSpec,
    PipelineEvaluatorSpec,
    PredictionStageSpec,
    StageEvaluatorSpec,
)
from dev.ml_lab.lib.stages.decision import DecisionStageResult, run_decision_stage
from dev.ml_lab.lib.stages.ensemble import EnsembleStageResult, run_ensemble_stage
from dev.ml_lab.lib.stages.evaluators import (
    decision_boundary_report,
    default_stage_local_report,
    run_pipeline_evaluator,
    run_stage_evaluator,
)
from dev.ml_lab.lib.stages.prediction import PredictionStageResult, run_prediction_stage
from dev.ml_lab.lib.types import ArtifactReuseStatus

PredictionLikeResult: TypeAlias = PredictionStageResult | EnsembleStageResult


class PipelineExecutionError(ValueError):
    """Raised when pipeline execution cannot complete cleanly."""


class PipelinePreflightError(PipelineExecutionError):
    """Raised when a pipeline violates bounded Run 4 execution contracts."""


@dataclass(frozen=True)
class PipelineExecutionResult:
    """Top-level execution result for one pipeline run."""

    run_id: str
    run_manifest: RunManifest
    run_root: Path
    metrics_path: Path
    summary_path: Path
    pipeline_report_path: Path


def _new_run_id(pipeline_id: str) -> str:
    """Return a readable unique run identifier."""

    return f"{pipeline_id}_{uuid.uuid4().hex[:12]}"


def _artifact_ref(
    manifest: Manifest,
    *,
    status: ArtifactReuseStatus,
    ml_lab_root: Path,
) -> RunArtifactRef:
    """Convert one manifest into a run-manifest artifact reference."""

    repo_root = repo_root_for_ml_lab_root(ml_lab_root)
    canonical_path = canonical_manifest_path(manifest, ml_lab_root=ml_lab_root).parent
    return RunArtifactRef(
        artifact_kind=manifest.artifact_kind,
        artifact_id=manifest.artifact_id,
        artifact_fingerprint=manifest.artifact_fingerprint,
        canonical_path=repo_relative_path(canonical_path, repo_root=repo_root),
        materialization_status=status,
    )


def _store_artifact_ref(
    target: dict[tuple[str, str], RunArtifactRef],
    manifest: Manifest,
    *,
    status: ArtifactReuseStatus,
    ml_lab_root: Path,
) -> None:
    """Store one artifact ref in a deterministic keyed mapping."""

    target[(manifest.artifact_kind, manifest.artifact_id)] = _artifact_ref(
        manifest,
        status=status,
        ml_lab_root=ml_lab_root,
    )


def _load_label_frames(
    runtime_inputs: PipelineRuntimeInputs,
    *,
    pipeline_dataset_id: str,
    ml_lab_root: Path,
) -> dict[str, pd.DataFrame]:
    """Load all resolved label-view payloads into memory."""

    return {
        label_view_id: load_label_frame(
            dataset_id=pipeline_dataset_id,
            label_view_id=label_view_id,
            ml_lab_root=ml_lab_root,
        )
        for label_view_id in runtime_inputs.label_manifests
    }


def _markdown_frontmatter(
    *,
    run_id: str,
    kind: str,
    title: str,
    created_at: str,
    pipeline_id: str,
) -> str:
    """Return a minimal generated frontmatter block for run markdown files."""

    return (
        "---\n"
        f"id: {run_id}\n"
        f"alias: generated-{kind}\n"
        f"kind: {kind}\n"
        f'title: "{title}"\n'
        f"created: {created_at[:10]}\n"
        f"updated: {created_at[:10]}\n"
        "status: generated\n"
        f"run_id: {run_id}\n"
        f"pipeline_id: {pipeline_id}\n"
        "---\n\n"
    )


def _write_run_outputs(
    *,
    run_id: str,
    pipeline_id: str,
    metrics_payload: dict[str, object],
    consumed_refs: Mapping[tuple[str, str], RunArtifactRef],
    produced_refs: Mapping[tuple[str, str], RunArtifactRef],
    preprocessing_summaries: Mapping[str, object],
    ml_lab_root: Path,
) -> tuple[Path, Path, Path]:
    """Write the thin run-folder reporting surfaces."""

    created_at = utc_now_iso()
    metrics_path = run_metrics_path(run_id, ml_lab_root=ml_lab_root)
    metrics_path.parent.mkdir(parents=True, exist_ok=True)
    metrics_path.write_text(
        json.dumps(metrics_payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    summary_lines = [
        _markdown_frontmatter(
            run_id=run_id,
            kind="run-summary",
            title=f"Pipeline Run Summary: {pipeline_id}",
            created_at=created_at,
            pipeline_id=pipeline_id,
        ),
        render_run_summary(
            run_id=run_id,
            pipeline_id=pipeline_id,
            consumed_count=len(consumed_refs),
            produced_count=len(produced_refs),
            preprocessing_summaries=preprocessing_summaries,
        ),
    ]
    summary_path = run_summary_path(run_id, ml_lab_root=ml_lab_root)
    summary_path.write_text("".join(summary_lines), encoding="utf-8")

    report_lines = [
        _markdown_frontmatter(
            run_id=run_id,
            kind="pipeline-report",
            title=f"Pipeline Report: {pipeline_id}",
            created_at=created_at,
            pipeline_id=pipeline_id,
        ),
    ]
    stage_reports = metrics_payload.get("stage_reports", {})
    decision_reports = metrics_payload.get("decision_reports", {})
    pipeline_report = metrics_payload.get("pipeline_report")
    if isinstance(stage_reports, dict) and isinstance(decision_reports, dict):
        report_lines.append(
            render_pipeline_report(
                pipeline_id=pipeline_id,
                stage_reports=stage_reports,
                decision_reports=decision_reports,
                pipeline_report=(
                    pipeline_report if isinstance(pipeline_report, dict) else None
                ),
                preprocessing_summaries=preprocessing_summaries,
            )
        )
    pipeline_report_path_value = run_pipeline_report_path(
        run_id, ml_lab_root=ml_lab_root
    )
    pipeline_report_path_value.write_text("".join(report_lines), encoding="utf-8")
    return metrics_path, summary_path, pipeline_report_path_value


def _handoff_named_benchmarks(
    *,
    benchmark_names: Sequence[str],
    run_id: str,
    ml_lab_root: Path,
) -> None:
    """Move named benchmark ownership from older runs to the current run."""

    claimed_benchmarks = set(benchmark_names)
    if not claimed_benchmarks:
        return

    for path in sorted((ml_lab_root / "runs").glob(f"*/{MANIFEST_FILE_NAME}")):
        manifest = read_manifest(path)
        if not isinstance(manifest, RunManifest):
            raise PipelineExecutionError(f"{path} is not a run manifest")
        if manifest.run_id == run_id:
            continue

        remaining_benchmarks = tuple(
            benchmark_name
            for benchmark_name in manifest.benchmark_names
            if benchmark_name not in claimed_benchmarks
        )
        if remaining_benchmarks == manifest.benchmark_names:
            continue

        write_manifest(
            manifest.model_copy(update={"benchmark_names": remaining_benchmarks}),
            path,
        )


def _run_dependency_artifact_ids(
    node_dependencies: list[str],
    *,
    prediction_results: Mapping[str, PredictionLikeResult],
    decision_results: Mapping[str, DecisionStageResult],
) -> list[str]:
    """Return artifact identifiers for the dependencies of one evaluator node."""

    artifact_ids: list[str] = []
    for dependency_id in node_dependencies:
        if dependency_id in decision_results:
            artifact_ids.append(
                decision_results[dependency_id].decision_manifest.decision_artifact_id
            )
        elif dependency_id in prediction_results:
            artifact_ids.append(
                prediction_results[
                    dependency_id
                ].prediction_manifest.prediction_artifact_id
            )
    return artifact_ids


def execute_loaded_pipeline(
    loaded_pipeline: LoadedPipeline,
    *,
    benchmark_names: Sequence[str] = (),
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> PipelineExecutionResult:
    """Execute one validated pipeline through the generic Phase 4 executor."""

    pipeline = loaded_pipeline.pipeline
    runtime_inputs = resolve_runtime_inputs(
        pipeline,
        loaded_specs=loaded_pipeline.loaded_specs,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
    try:
        validate_pipeline_execution_preflight(
            pipeline,
            loaded_pipeline.loaded_specs,
            runtime_inputs=runtime_inputs,
            ml_lab_root=ml_lab_root,
        )
    except SpecValidationError as exc:
        raise PipelinePreflightError(str(exc)) from exc
    label_frames_by_id = _load_label_frames(
        runtime_inputs,
        pipeline_dataset_id=pipeline.dataset_id,
        ml_lab_root=ml_lab_root,
    )

    run_id = _new_run_id(pipeline.pipeline_id)
    run_root = run_path(run_id, ml_lab_root=ml_lab_root)
    run_root.mkdir(parents=True, exist_ok=False)
    started_at = utc_now_iso()

    consumed_refs: dict[tuple[str, str], RunArtifactRef] = {}
    produced_refs: dict[tuple[str, str], RunArtifactRef] = {}
    _store_artifact_ref(
        consumed_refs,
        runtime_inputs.export_manifest,
        status="reused",
        ml_lab_root=ml_lab_root,
    )
    _store_artifact_ref(
        consumed_refs,
        runtime_inputs.split_manifest,
        status="reused",
        ml_lab_root=ml_lab_root,
    )
    for label_manifest in runtime_inputs.label_manifests.values():
        _store_artifact_ref(
            consumed_refs,
            label_manifest,
            status="reused",
            ml_lab_root=ml_lab_root,
        )
    for resolved_feature_frame in runtime_inputs.feature_frames.values():
        target = (
            produced_refs
            if resolved_feature_frame.materialization_status == "built"
            else consumed_refs
        )
        _store_artifact_ref(
            target,
            resolved_feature_frame.manifest,
            status=resolved_feature_frame.materialization_status,
            ml_lab_root=ml_lab_root,
        )

    prediction_results: dict[str, PredictionLikeResult] = {}
    decision_results: dict[str, DecisionStageResult] = {}
    stage_reports: dict[str, dict[str, object]] = {}
    decision_reports: dict[str, dict[str, object]] = {}
    evaluator_reports: dict[str, dict[str, object]] = {}
    pipeline_report_payload: dict[str, object] | None = None

    for node in loaded_pipeline.ordered_nodes:
        direct_decision_dependencies = [
            decision_results[dependency_id]
            for dependency_id in node.depends_on
            if dependency_id in decision_results
        ]
        if isinstance(node, PredictionStageSpec):
            feature_frame = runtime_inputs.feature_frames.get(node.feature_frame_id)
            if feature_frame is None:
                raise PipelineExecutionError(
                    f"missing resolved feature frame '{node.feature_frame_id}'"
                )
            result = run_prediction_stage(
                node,
                pipeline=pipeline,
                loaded_specs=loaded_pipeline.loaded_specs,
                feature_manifest=feature_frame.manifest,
                feature_columns_with_missing=feature_frame.columns_with_missing,
                label_manifests_by_id=runtime_inputs.label_manifests,
                label_frames_by_id=label_frames_by_id,
                upstream_decision_manifests=[
                    result.decision_manifest for result in direct_decision_dependencies
                ],
                upstream_decision_frames=[
                    result.decision_frame for result in direct_decision_dependencies
                ],
                run_id=run_id,
                ml_lab_root=ml_lab_root,
                repo_root=repo_root,
            )
            prediction_results[node.id] = result
            if (
                result.model_manifest is not None
                and result.model_materialization_status is not None
            ):
                target_model_refs = (
                    produced_refs
                    if result.model_materialization_status == "built"
                    else consumed_refs
                )
                _store_artifact_ref(
                    target_model_refs,
                    result.model_manifest,
                    status=result.model_materialization_status,
                    ml_lab_root=ml_lab_root,
                )
            target_prediction_refs = (
                produced_refs
                if result.prediction_materialization_status == "built"
                else consumed_refs
            )
            _store_artifact_ref(
                target_prediction_refs,
                result.prediction_manifest,
                status=result.prediction_materialization_status,
                ml_lab_root=ml_lab_root,
            )
            stage_reports[node.id] = default_stage_local_report(
                stage_id=node.id,
                prediction_frame=result.prediction_frame,
                tasks_by_head=result.tasks_by_head,
                label_frames_by_id=label_frames_by_id,
                pipeline_default_label_view_id=pipeline.default_label_view_id,
                prediction_manifest=result.prediction_manifest,
                training_provenance=result.training_artifacts.training_provenance,
                relational_sidecar_summaries=result.relational_sidecar_summaries,
            )
        elif isinstance(node, DecisionStageSpec):
            source_prediction = prediction_results.get(node.policy.input_head.stage_id)
            if source_prediction is None:
                raise PipelineExecutionError(
                    f"decision stage '{node.id}' is missing source stage '{node.policy.input_head.stage_id}'"
                )
            result = run_decision_stage(
                node,
                pipeline=pipeline,
                source_prediction_manifest=source_prediction.prediction_manifest,
                source_prediction_frame=source_prediction.prediction_frame,
                upstream_decision_manifests=[
                    dependency.decision_manifest
                    for dependency in direct_decision_dependencies
                ],
                upstream_decision_frames=[
                    dependency.decision_frame
                    for dependency in direct_decision_dependencies
                ],
                run_id=run_id,
                ml_lab_root=ml_lab_root,
                repo_root=repo_root,
            )
            decision_results[node.id] = result
            target_refs = (
                produced_refs
                if result.decision_materialization_status == "built"
                else consumed_refs
            )
            _store_artifact_ref(
                target_refs,
                result.decision_manifest,
                status=result.decision_materialization_status,
                ml_lab_root=ml_lab_root,
            )
            decision_reports[node.id] = decision_boundary_report(
                decision_stage_id=node.id,
                decision_frame=result.decision_frame,
            )
        elif isinstance(node, EnsembleStageSpec):
            result = run_ensemble_stage(
                node,
                pipeline=pipeline,
                loaded_specs=loaded_pipeline.loaded_specs,
                input_prediction_manifests={
                    head_ref.stage_id: prediction_results[
                        head_ref.stage_id
                    ].prediction_manifest
                    for head_ref in node.inputs
                },
                input_prediction_frames={
                    head_ref.stage_id: prediction_results[
                        head_ref.stage_id
                    ].prediction_frame
                    for head_ref in node.inputs
                },
                upstream_decision_manifests=[
                    dependency.decision_manifest
                    for dependency in direct_decision_dependencies
                ],
                upstream_decision_frames=[
                    dependency.decision_frame
                    for dependency in direct_decision_dependencies
                ],
                run_id=run_id,
                ml_lab_root=ml_lab_root,
                repo_root=repo_root,
            )
            prediction_results[node.id] = result
            target_ensemble_refs = (
                produced_refs
                if result.ensemble_materialization_status == "built"
                else consumed_refs
            )
            _store_artifact_ref(
                target_ensemble_refs,
                result.ensemble_manifest,
                status=result.ensemble_materialization_status,
                ml_lab_root=ml_lab_root,
            )
            target_prediction_refs = (
                produced_refs
                if result.prediction_materialization_status == "built"
                else consumed_refs
            )
            _store_artifact_ref(
                target_prediction_refs,
                result.prediction_manifest,
                status=result.prediction_materialization_status,
                ml_lab_root=ml_lab_root,
            )
            stage_reports[node.id] = default_stage_local_report(
                stage_id=node.id,
                prediction_frame=result.prediction_frame,
                tasks_by_head=result.tasks_by_head,
                label_frames_by_id=label_frames_by_id,
                pipeline_default_label_view_id=pipeline.default_label_view_id,
                prediction_manifest=result.prediction_manifest,
                training_provenance=None,
                relational_sidecar_summaries=None,
            )
        elif isinstance(node, StageEvaluatorSpec):
            prediction_stage_report = stage_reports.get(node.target_stage_id)
            if prediction_stage_report is None:
                raise PipelineExecutionError(
                    f"stage evaluator '{node.id}' targets missing stage report '{node.target_stage_id}'"
                )
            evaluator_reports[node.id] = run_stage_evaluator(
                node.id,
                prediction_stage_report=prediction_stage_report,
            )
        elif isinstance(node, PipelineEvaluatorSpec):
            evaluator_payload = run_pipeline_evaluator(
                node,
                pipeline=pipeline,
                stage_reports=stage_reports,
                decision_reports=decision_reports,
            )
            pipeline_report_payload = evaluator_payload
            evaluator_reports[node.id] = evaluator_payload
        else:  # pragma: no cover - discriminated union constrains the node kinds.
            raise PipelineExecutionError(f"unsupported node kind '{node.kind}'")

    completed_at = utc_now_iso()
    preprocessing_summaries = {
        stage_id: report["preprocessing_summary"]
        for stage_id, report in stage_reports.items()
        if isinstance(report, dict)
        and isinstance(report.get("preprocessing_summary"), dict)
    }
    metrics_payload = {
        "run_id": run_id,
        "pipeline_id": pipeline.pipeline_id,
        "stage_reports": stage_reports,
        "decision_reports": decision_reports,
        "pipeline_report": pipeline_report_payload,
        "preprocessing_summaries": preprocessing_summaries,
        "evaluator_reports": evaluator_reports,
        "consumed_artifacts": [
            ref.model_dump(mode="json", exclude_none=True)
            for _, ref in sorted(consumed_refs.items())
        ],
        "produced_artifacts": [
            ref.model_dump(mode="json", exclude_none=True)
            for _, ref in sorted(produced_refs.items())
        ],
    }
    metrics_path, summary_path, pipeline_report_path_value = _write_run_outputs(
        run_id=run_id,
        pipeline_id=pipeline.pipeline_id,
        metrics_payload=metrics_payload,
        consumed_refs=consumed_refs,
        produced_refs=produced_refs,
        preprocessing_summaries=preprocessing_summaries,
        ml_lab_root=ml_lab_root,
    )

    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=REPO_ROOT / "dev" / "ml_lab" / "scripts" / "run_pipeline.py",
        producer_module_paths=(
            Path(__file__),
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "runtime_inputs.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "pipeline_dag.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "evaluate.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "reports.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "stages" / "prediction.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "stages" / "decision.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "stages" / "ensemble.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "stages" / "evaluators.py",
        ),
        repo_root=REPO_ROOT,
    )
    run_fingerprint = semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(
                loaded_pipeline.pipeline.model_dump(mode="json", exclude_none=True)
            ),
            upstream_artifact_fingerprints={
                f"{ref.artifact_kind}:{ref.artifact_id}": ref.artifact_fingerprint
                for ref in [*consumed_refs.values(), *produced_refs.values()]
            },
            execution_parameters={
                "run_id": run_id,
                "source_spec_path": repo_relative_path(
                    loaded_pipeline.pipeline_spec_path,
                    repo_root=repo_root,
                ),
            },
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )
    run_manifest = RunManifest(
        run_id=run_id,
        dataset_id=pipeline.dataset_id,
        export_id=pipeline.export_id,
        pipeline_id=pipeline.pipeline_id,
        split_id=pipeline.split_id,
        default_label_view_id=pipeline.default_label_view_id,
        benchmark_names=tuple(sorted(set(benchmark_names))),
        source_spec_paths=(
            repo_relative_path(loaded_pipeline.pipeline_spec_path, repo_root=repo_root),
        ),
        consumed_artifacts=tuple(
            ref for _, ref in sorted(consumed_refs.items(), key=lambda item: item[0])
        ),
        produced_artifacts=tuple(
            ref for _, ref in sorted(produced_refs.items(), key=lambda item: item[0])
        ),
        started_at_utc=started_at,
        completed_at_utc=completed_at,
        artifact_fingerprint=run_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    write_manifest(run_manifest, run_manifest_path(run_id, ml_lab_root=ml_lab_root))
    _handoff_named_benchmarks(
        benchmark_names=benchmark_names,
        run_id=run_id,
        ml_lab_root=ml_lab_root,
    )
    refresh_registry(ml_lab_root=ml_lab_root)
    return PipelineExecutionResult(
        run_id=run_id,
        run_manifest=run_manifest,
        run_root=run_root,
        metrics_path=metrics_path,
        summary_path=summary_path,
        pipeline_report_path=pipeline_report_path_value,
    )


def execute_pipeline_spec(
    pipeline_spec_path: Path,
    *,
    spec_root: Path,
    benchmark_names: Sequence[str] = (),
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> PipelineExecutionResult:
    """Load and execute one pipeline spec from disk."""

    loaded_pipeline = load_validated_pipeline(
        pipeline_spec_path,
        spec_root=spec_root,
    )
    return execute_loaded_pipeline(
        loaded_pipeline,
        benchmark_names=benchmark_names,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
