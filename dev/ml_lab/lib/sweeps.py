"""Thin sweep orchestration over the generic ML lab pipeline executor."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Mapping, Sequence

import yaml  # type: ignore[import-untyped]

from dev.ml_lab.lib.artifacts import canonical_manifest_path, write_manifest
from dev.ml_lab.lib.bootstrap_common import build_producer_manifest, utc_now_iso
from dev.ml_lab.lib.compare import RunComparisonError, compare_runs, resolve_run
from dev.ml_lab.lib.fingerprints import (
    SemanticFingerprintInput,
    normalize_semantic_payload,
    semantic_fingerprint,
)
from dev.ml_lab.lib.manifests import (
    RunArtifactRef,
    RunManifest,
    SweepSummaryManifest,
)
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    repo_relative_path,
    repo_root_for_ml_lab_root,
    run_manifest_path,
    run_metrics_path,
    run_path,
    run_summary_path,
    spec_family_path,
)
from dev.ml_lab.lib.pipeline_dag import LoadedPipeline, ordered_nodes_from_pipeline
from dev.ml_lab.lib.pipeline_executor import (
    PipelineExecutionResult,
    execute_loaded_pipeline,
    execute_pipeline_spec,
)
from dev.ml_lab.lib.registry import refresh_registry
from dev.ml_lab.lib.specs.loaders import (
    LoadedSpecSet,
    SpecLoaderError,
    iter_yaml_files,
    load_all_specs,
    load_yaml_file,
)
from dev.ml_lab.lib.specs.pipelines import PipelineSpec
from dev.ml_lab.lib.specs.sweeps import SweepSpec, SweepVariantSpec
from dev.ml_lab.lib.specs.validation import (
    SpecValidationError,
    validate_loaded_specs,
    validate_pipeline_spec,
)


class SweepExecutionError(ValueError):
    """Raised when a sweep cannot be executed cleanly."""


@dataclass(frozen=True)
class SweepBaseline:
    """Resolved comparison baseline for a sweep family."""

    benchmark_name: str
    pipeline_id: str
    run_id: str


@dataclass(frozen=True)
class SweepVariantResult:
    """One executed variant plus its baseline comparison payload."""

    variant_id: str
    pipeline_id: str
    pipeline_spec_path: Path
    run_result: PipelineExecutionResult
    comparison_to_baseline: dict[str, object] | None


@dataclass(frozen=True)
class SweepExecutionResult:
    """Top-level result for one sweep-family execution."""

    sweep_run_id: str
    run_manifest: RunManifest
    sweep_summary_manifest: SweepSummaryManifest
    run_root: Path
    metrics_path: Path
    summary_path: Path
    baseline: SweepBaseline | None
    variant_results: tuple[SweepVariantResult, ...]


def _new_sweep_run_id(sweep_id: str) -> str:
    """Return a readable unique sweep run identifier."""

    return f"{sweep_id}_{uuid.uuid4().hex[:12]}"


def _markdown_frontmatter(
    *,
    run_id: str,
    kind: str,
    title: str,
    created_at: str,
    sweep_id: str,
) -> str:
    """Return the generated frontmatter block for sweep markdown output."""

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
        f"sweep_id: {sweep_id}\n"
        "---\n\n"
    )


def _pipeline_spec_path_by_id(*, spec_root: Path, pipeline_id: str) -> Path:
    """Resolve the checked-in path for one pipeline identifier."""

    for path in iter_yaml_files(spec_family_path("pipelines", specs_root=spec_root)):
        payload = load_yaml_file(path)
        if payload.get("pipeline_id") == pipeline_id:
            return path
    raise SweepExecutionError(
        f"pipeline '{pipeline_id}' does not have a checked-in spec path under '{spec_root}'"
    )


def _sweep_spec_from_path(
    sweep_spec_path: Path,
    *,
    loaded_specs: LoadedSpecSet,
) -> SweepSpec:
    """Load one sweep spec from disk and require that it is in the validated set."""

    raw_sweep = SweepSpec.model_validate(load_yaml_file(sweep_spec_path))
    sweep = loaded_specs.sweeps.get(raw_sweep.sweep_id)
    if sweep is None:
        raise SweepExecutionError(
            f"sweep '{raw_sweep.sweep_id}' is not present in the validated spec tree"
        )
    return sweep


def _set_nested_value(
    target: dict[str, object], path_segments: Sequence[str], value: object
) -> None:
    """Set one nested mapping value, creating no new intermediate structure."""

    current = target
    for segment in path_segments[:-1]:
        next_value = current.get(segment)
        if not isinstance(next_value, dict):
            raise SweepExecutionError(
                f"override path '{'.'.join(path_segments)}' does not resolve through mapping segment '{segment}'"
            )
        current = next_value
    current[path_segments[-1]] = value


def _apply_threshold_override(node_payload: dict[str, object], value: object) -> None:
    """Apply the shorthand `<decision_stage>.threshold` override."""

    policy = node_payload.get("policy")
    if not isinstance(policy, dict) or policy.get("type") != "threshold":
        raise SweepExecutionError(
            "threshold shorthand requires a threshold decision stage"
        )
    bound_keys = [
        key for key in ("ge", "gt", "le", "lt") if policy.get(key) is not None
    ]
    if len(bound_keys) != 1:
        raise SweepExecutionError(
            "threshold shorthand requires exactly one declared threshold comparator"
        )
    policy[bound_keys[0]] = value


def _apply_override(
    payload: dict[str, object],
    *,
    override_key: str,
    value: object,
) -> None:
    """Apply one variant override onto the raw pipeline payload."""

    path_segments = override_key.split(".")
    if not path_segments:
        raise SweepExecutionError("override keys may not be empty")
    if path_segments[0] == "pipeline_id":
        raise SweepExecutionError(
            "pipeline_id may not be overridden directly in a sweep"
        )

    nodes = payload.get("nodes")
    if isinstance(nodes, list):
        for node_payload in nodes:
            if not isinstance(node_payload, dict):
                continue
            if node_payload.get("id") != path_segments[0]:
                continue
            remaining_path = path_segments[1:]
            if not remaining_path:
                raise SweepExecutionError(
                    f"override '{override_key}' must target a field under stage '{path_segments[0]}'"
                )
            if remaining_path == ["threshold"]:
                _apply_threshold_override(node_payload, value)
                return
            _set_nested_value(node_payload, remaining_path, value)
            return

    _set_nested_value(payload, path_segments, value)


def render_variant_pipeline(
    base_pipeline: PipelineSpec,
    variant: SweepVariantSpec,
) -> PipelineSpec:
    """Render one named variant from the checked-in base pipeline."""

    payload = base_pipeline.model_dump(mode="json", exclude_none=True)
    payload["pipeline_id"] = f"{base_pipeline.pipeline_id}__{variant.id}"
    for override_key, value in sorted(variant.overrides.items()):
        _apply_override(payload, override_key=override_key, value=value)
    try:
        return PipelineSpec.model_validate(payload)
    except (
        Exception
    ) as exc:  # pragma: no cover - pydantic error shape is already tested elsewhere.
        raise SweepExecutionError(
            f"variant '{variant.id}' does not produce a valid pipeline: {exc}"
        ) from exc


def _loaded_specs_with_variant(
    loaded_specs: LoadedSpecSet,
    *,
    pipeline: PipelineSpec,
) -> LoadedSpecSet:
    """Return a validated spec registry extended with one generated pipeline."""

    updated_specs = replace(
        loaded_specs,
        pipelines={**loaded_specs.pipelines, pipeline.pipeline_id: pipeline},
    )
    return validate_loaded_specs(updated_specs)


def _run_artifact_ref(
    run_manifest: RunManifest,
    *,
    status: str,
    ml_lab_root: Path,
) -> RunArtifactRef:
    """Convert one run manifest into a run-artifact reference."""

    repo_root = repo_root_for_ml_lab_root(ml_lab_root)
    return RunArtifactRef(
        artifact_kind="run",
        artifact_id=run_manifest.run_id,
        artifact_fingerprint=run_manifest.artifact_fingerprint,
        canonical_path=repo_relative_path(
            canonical_manifest_path(run_manifest, ml_lab_root=ml_lab_root).parent,
            repo_root=repo_root,
        ),
        materialization_status=status,
    )


def _sweep_summary_ref(
    manifest: SweepSummaryManifest,
    *,
    ml_lab_root: Path,
) -> RunArtifactRef:
    """Convert one sweep-summary manifest into a run-artifact reference."""

    repo_root = repo_root_for_ml_lab_root(ml_lab_root)
    return RunArtifactRef(
        artifact_kind="sweep_summary",
        artifact_id=manifest.sweep_summary_id,
        artifact_fingerprint=manifest.artifact_fingerprint,
        canonical_path=repo_relative_path(
            canonical_manifest_path(manifest, ml_lab_root=ml_lab_root).parent,
            repo_root=repo_root,
        ),
        materialization_status="built",
    )


def _write_yaml(path: Path, payload: Mapping[str, object]) -> None:
    """Write one YAML mapping deterministically."""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(dict(payload), sort_keys=False),
        encoding="utf-8",
    )


def _resolve_baseline(
    *,
    comparison_baseline: str | None,
    spec_root: Path,
    ml_lab_root: Path,
    repo_root: Path,
) -> SweepBaseline | None:
    """Resolve or execute the sweep comparison baseline."""

    if comparison_baseline is None:
        return None
    try:
        resolved = resolve_run(
            benchmark_name=comparison_baseline,
            ml_lab_root=ml_lab_root,
        )
        resolved_pipeline_id = resolved.run_manifest.pipeline_id
        if resolved_pipeline_id is None:
            raise SweepExecutionError(
                f"benchmark '{comparison_baseline}' does not resolve to a pipeline run"
            )
        if resolved_pipeline_id != comparison_baseline:
            raise SweepExecutionError(
                "benchmark "
                f"'{comparison_baseline}' resolves to pipeline "
                f"'{resolved_pipeline_id}', expected '{comparison_baseline}'"
            )
        return SweepBaseline(
            benchmark_name=comparison_baseline,
            pipeline_id=resolved_pipeline_id,
            run_id=resolved.run_manifest.run_id,
        )
    except RunComparisonError:
        baseline_pipeline_path = _pipeline_spec_path_by_id(
            spec_root=spec_root,
            pipeline_id=comparison_baseline,
        )
        result = execute_pipeline_spec(
            baseline_pipeline_path,
            spec_root=spec_root,
            benchmark_names=(comparison_baseline,),
            ml_lab_root=ml_lab_root,
            repo_root=repo_root,
        )
        return SweepBaseline(
            benchmark_name=comparison_baseline,
            pipeline_id=result.run_manifest.pipeline_id or comparison_baseline,
            run_id=result.run_id,
        )


def _write_sweep_outputs(
    *,
    sweep_run_id: str,
    sweep_id: str,
    run_root: Path,
    baseline: SweepBaseline | None,
    variant_results: Sequence[SweepVariantResult],
    ml_lab_root: Path,
) -> tuple[Path, Path, dict[str, object]]:
    """Write the machine-readable and markdown sweep summary surfaces."""

    created_at = utc_now_iso()
    metrics_payload: dict[str, object] = {
        "run_id": sweep_run_id,
        "sweep_id": sweep_id,
        "baseline": (
            {
                "benchmark_name": baseline.benchmark_name,
                "pipeline_id": baseline.pipeline_id,
                "run_id": baseline.run_id,
            }
            if baseline is not None
            else None
        ),
        "variant_runs": [
            {
                "variant_id": variant_result.variant_id,
                "pipeline_id": variant_result.pipeline_id,
                "run_id": variant_result.run_result.run_id,
                "pipeline_spec_path": variant_result.pipeline_spec_path.relative_to(
                    run_root
                ).as_posix(),
                "comparison_to_baseline": variant_result.comparison_to_baseline,
            }
            for variant_result in variant_results
        ],
    }
    metrics_path = run_metrics_path(sweep_run_id, ml_lab_root=ml_lab_root)
    metrics_path.parent.mkdir(parents=True, exist_ok=True)
    metrics_path.write_text(
        json.dumps(metrics_payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    summary_lines = [
        _markdown_frontmatter(
            run_id=sweep_run_id,
            kind="sweep-summary",
            title=f"Sweep Summary: {sweep_id}",
            created_at=created_at,
            sweep_id=sweep_id,
        ),
        "# Sweep Summary\n\n",
        f"- Sweep ID: `{sweep_id}`\n",
        f"- Variants executed: `{len(variant_results)}`\n",
    ]
    if baseline is not None:
        summary_lines.extend(
            [
                f"- Comparison baseline: `{baseline.benchmark_name}` (`{baseline.run_id}`)\n",
            ]
        )
    summary_lines.append("\n## Variant Runs\n\n")
    for variant_result in variant_results:
        summary_lines.extend(
            [
                f"### `{variant_result.variant_id}`\n\n",
                f"- Pipeline ID: `{variant_result.pipeline_id}`\n",
                f"- Run ID: `{variant_result.run_result.run_id}`\n",
                f"- Spec path: `{variant_result.pipeline_spec_path.relative_to(run_root).as_posix()}`\n",
            ]
        )
        if variant_result.comparison_to_baseline is not None:
            summary_lines.extend(
                [
                    "- Comparison to baseline:\n\n",
                    "```json\n",
                    json.dumps(
                        variant_result.comparison_to_baseline,
                        indent=2,
                        sort_keys=True,
                    ),
                    "\n```\n\n",
                ]
            )
        else:
            summary_lines.append("\n")

    summary_path = run_summary_path(sweep_run_id, ml_lab_root=ml_lab_root)
    summary_path.write_text("".join(summary_lines), encoding="utf-8")
    return metrics_path, summary_path, metrics_payload


def execute_sweep_spec(
    sweep_spec_path: Path,
    *,
    spec_root: Path,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> SweepExecutionResult:
    """Execute one checked-in sweep spec through the shared pipeline executor."""

    try:
        loaded_specs = validate_loaded_specs(load_all_specs(spec_root))
        sweep = _sweep_spec_from_path(sweep_spec_path, loaded_specs=loaded_specs)
        base_pipeline = loaded_specs.pipelines[sweep.base_pipeline]
        base_pipeline_spec_path = _pipeline_spec_path_by_id(
            spec_root=spec_root,
            pipeline_id=base_pipeline.pipeline_id,
        )
    except (SpecLoaderError, SpecValidationError) as exc:
        raise SweepExecutionError(str(exc)) from exc

    sweep_run_id = _new_sweep_run_id(sweep.sweep_id)
    run_root = run_path(sweep_run_id, ml_lab_root=ml_lab_root)
    run_root.mkdir(parents=True, exist_ok=False)

    baseline = _resolve_baseline(
        comparison_baseline=sweep.comparison_baseline,
        spec_root=spec_root,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )

    variant_results: list[SweepVariantResult] = []
    for variant in sweep.variants:
        variant_pipeline = render_variant_pipeline(base_pipeline, variant)
        variant_spec_path = run_root / "variant_specs" / f"{variant.id}.yaml"
        _write_yaml(
            variant_spec_path,
            variant_pipeline.model_dump(mode="json", exclude_none=True),
        )
        variant_specs = _loaded_specs_with_variant(
            loaded_specs,
            pipeline=variant_pipeline,
        )
        ordered_node_ids = validate_pipeline_spec(variant_pipeline, variant_specs)
        loaded_variant_pipeline = LoadedPipeline(
            pipeline_spec_path=variant_spec_path,
            pipeline=variant_pipeline,
            loaded_specs=variant_specs,
            ordered_node_ids=ordered_node_ids,
            ordered_nodes=ordered_nodes_from_pipeline(variant_pipeline),
        )
        run_result = execute_loaded_pipeline(
            loaded_variant_pipeline,
            ml_lab_root=ml_lab_root,
            repo_root=repo_root,
        )
        comparison_to_baseline = None
        if baseline is not None:
            comparison_to_baseline = compare_runs(
                benchmark_a=baseline.benchmark_name,
                run_b=run_result.run_id,
                ml_lab_root=ml_lab_root,
            )
        variant_results.append(
            SweepVariantResult(
                variant_id=variant.id,
                pipeline_id=variant_pipeline.pipeline_id,
                pipeline_spec_path=variant_spec_path,
                run_result=run_result,
                comparison_to_baseline=comparison_to_baseline,
            )
        )

    metrics_path, summary_path, metrics_payload = _write_sweep_outputs(
        sweep_run_id=sweep_run_id,
        sweep_id=sweep.sweep_id,
        run_root=run_root,
        baseline=baseline,
        variant_results=variant_results,
        ml_lab_root=ml_lab_root,
    )

    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=REPO_ROOT / "dev" / "ml_lab" / "scripts" / "run_sweep.py",
        producer_module_paths=(
            Path(__file__),
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "compare.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "pipeline_executor.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "registry.py",
        ),
        repo_root=REPO_ROOT,
    )
    source_run_manifests = tuple(
        [variant_result.run_result.run_manifest for variant_result in variant_results]
        + (
            [resolve_run(run_id=baseline.run_id, ml_lab_root=ml_lab_root).run_manifest]
            if baseline is not None
            else []
        )
    )
    sweep_summary_fingerprint = semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(
                sweep.model_dump(mode="json", exclude_none=True)
            ),
            upstream_artifact_fingerprints={
                f"run:{run_manifest.run_id}": run_manifest.artifact_fingerprint
                for run_manifest in source_run_manifests
            },
            execution_parameters={
                "baseline_run_id": baseline.run_id if baseline is not None else None,
                "variant_run_ids": [
                    result.run_result.run_id for result in variant_results
                ],
            },
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )
    sweep_summary_manifest = SweepSummaryManifest(
        sweep_summary_id=f"{sweep.sweep_id}_summary_{sweep_summary_fingerprint[:16]}",
        run_id=sweep_run_id,
        sweep_id=sweep.sweep_id,
        source_run_ids=tuple(result.run_result.run_id for result in variant_results),
        benchmark_name=baseline.benchmark_name if baseline is not None else None,
        compared_run_ids=tuple(
            [result.run_result.run_id for result in variant_results]
            + ([baseline.run_id] if baseline is not None else [])
        ),
        produced_at_utc=utc_now_iso(),
        artifact_fingerprint=sweep_summary_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    write_manifest(
        sweep_summary_manifest,
        canonical_manifest_path(sweep_summary_manifest, ml_lab_root=ml_lab_root),
    )

    sweep_run_fingerprint = semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(metrics_payload),
            upstream_artifact_fingerprints={
                f"run:{run_manifest.run_id}": run_manifest.artifact_fingerprint
                for run_manifest in source_run_manifests
            },
            execution_parameters={
                "sweep_run_id": sweep_run_id,
                "source_spec_paths": [
                    repo_relative_path(sweep_spec_path, repo_root=repo_root),
                    repo_relative_path(base_pipeline_spec_path, repo_root=repo_root),
                ],
            },
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )
    run_manifest = RunManifest(
        run_id=sweep_run_id,
        dataset_id=base_pipeline.dataset_id,
        export_id=base_pipeline.export_id,
        sweep_id=sweep.sweep_id,
        split_id=base_pipeline.split_id,
        default_label_view_id=base_pipeline.default_label_view_id,
        source_spec_paths=(
            repo_relative_path(sweep_spec_path, repo_root=repo_root),
            repo_relative_path(base_pipeline_spec_path, repo_root=repo_root),
        ),
        consumed_artifacts=tuple(
            _run_artifact_ref(run_manifest, status="reused", ml_lab_root=ml_lab_root)
            for run_manifest in source_run_manifests
        ),
        produced_artifacts=(
            _sweep_summary_ref(sweep_summary_manifest, ml_lab_root=ml_lab_root),
        ),
        started_at_utc=None,
        completed_at_utc=utc_now_iso(),
        artifact_fingerprint=sweep_run_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    write_manifest(
        run_manifest, run_manifest_path(sweep_run_id, ml_lab_root=ml_lab_root)
    )
    refresh_registry(ml_lab_root=ml_lab_root)
    return SweepExecutionResult(
        sweep_run_id=sweep_run_id,
        run_manifest=run_manifest,
        sweep_summary_manifest=sweep_summary_manifest,
        run_root=run_root,
        metrics_path=metrics_path,
        summary_path=summary_path,
        baseline=baseline,
        variant_results=tuple(variant_results),
    )
