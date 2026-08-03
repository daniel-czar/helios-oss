"""Run comparison helpers for Phase 5 ML lab evaluation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

import pandas as pd

from dev.ml_lab.lib.artifacts import read_manifest
from dev.ml_lab.lib.benchmarks import read_named_benchmark_registry
from dev.ml_lab.lib.manifests import (
    DecisionArtifactManifest,
    PredictionArtifactManifest,
    RunArtifactRef,
    RunManifest,
)
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    decision_artifact_data_path,
    named_benchmarks_path,
    prediction_artifact_data_path,
    repo_root_for_ml_lab_root,
    run_manifest_path,
    run_metrics_path,
)
from dev.ml_lab.lib.tasks import top_k_cutoff


class RunComparisonError(ValueError):
    """Raised when two runs cannot be compared cleanly."""


@dataclass(frozen=True)
class ResolvedRun:
    """Resolved run inputs for comparison."""

    run_manifest: RunManifest
    metrics_payload: dict[str, object]


def _load_metrics_payload(run_id: str, *, ml_lab_root: Path) -> dict[str, object]:
    """Load one run's machine-readable metrics payload."""

    path = run_metrics_path(run_id, ml_lab_root=ml_lab_root)
    return json.loads(path.read_text(encoding="utf-8"))


def _load_run_manifest(run_id: str, *, ml_lab_root: Path) -> RunManifest:
    """Load one run manifest from disk."""

    manifest = read_manifest(run_manifest_path(run_id, ml_lab_root=ml_lab_root))
    if not isinstance(manifest, RunManifest):
        raise RunComparisonError(f"run '{run_id}' does not resolve to a run manifest")
    return manifest


def resolve_run(
    *,
    run_id: str | None = None,
    benchmark_name: str | None = None,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> ResolvedRun:
    """Resolve one run from either an explicit run ID or a named benchmark."""

    if (run_id is None) == (benchmark_name is None):
        raise RunComparisonError("provide exactly one of run_id or benchmark_name")
    resolved_run_id = run_id
    if benchmark_name is not None:
        registry_path = named_benchmarks_path(ml_lab_root=ml_lab_root)
        try:
            registry = read_named_benchmark_registry(registry_path)
        except FileNotFoundError as exc:
            raise RunComparisonError(
                f"named benchmark registry '{registry_path}' does not exist"
            ) from exc
        except ValueError as exc:
            raise RunComparisonError(
                f"named benchmark registry '{registry_path}' could not be read: {exc}"
            ) from exc
        pointer = registry.benchmarks.get(benchmark_name)
        if pointer is None:
            raise RunComparisonError(
                f"named benchmark '{benchmark_name}' was not found"
            )
        resolved_run_id = pointer.run_id
    assert resolved_run_id is not None
    return ResolvedRun(
        run_manifest=_load_run_manifest(resolved_run_id, ml_lab_root=ml_lab_root),
        metrics_payload=_load_metrics_payload(resolved_run_id, ml_lab_root=ml_lab_root),
    )


def _artifact_manifest(
    canonical_path: str,
    *,
    ml_lab_root: Path,
) -> DecisionArtifactManifest | PredictionArtifactManifest:
    """Load one artifact manifest from a run artifact reference."""

    repo_root = repo_root_for_ml_lab_root(ml_lab_root)
    manifest = read_manifest(repo_root / canonical_path / "manifest.json")
    if isinstance(manifest, (DecisionArtifactManifest, PredictionArtifactManifest)):
        return manifest
    raise RunComparisonError(
        f"{canonical_path} does not point to a comparable artifact"
    )


def _artifact_refs_of_kind(
    run_manifest: RunManifest,
    *,
    artifact_kind: str,
) -> list[RunArtifactRef]:
    """Return deterministic artifact refs of one kind, including reused inputs."""

    refs_by_id: dict[str, RunArtifactRef] = {}
    for artifact_ref in [
        *run_manifest.consumed_artifacts,
        *run_manifest.produced_artifacts,
    ]:
        if artifact_ref.artifact_kind != artifact_kind:
            continue
        refs_by_id[artifact_ref.artifact_id] = artifact_ref
    return [refs_by_id[artifact_id] for artifact_id in sorted(refs_by_id)]


def _decision_frames_by_stage(
    run_manifest: RunManifest, *, ml_lab_root: Path
) -> dict[str, pd.DataFrame]:
    """Load produced decision artifacts keyed by stage ID."""

    frames: dict[str, pd.DataFrame] = {}
    for artifact_ref in _artifact_refs_of_kind(run_manifest, artifact_kind="decision"):
        manifest = _artifact_manifest(
            artifact_ref.canonical_path, ml_lab_root=ml_lab_root
        )
        assert isinstance(manifest, DecisionArtifactManifest)
        frames[manifest.stage_id] = pd.read_parquet(
            decision_artifact_data_path(
                manifest.decision_artifact_id, ml_lab_root=ml_lab_root
            )
        )
    return frames


def _prediction_frames_by_stage(
    run_manifest: RunManifest,
    *,
    ml_lab_root: Path,
) -> dict[str, pd.DataFrame]:
    """Load produced prediction artifacts keyed by stage ID."""

    frames: dict[str, pd.DataFrame] = {}
    for artifact_ref in _artifact_refs_of_kind(
        run_manifest, artifact_kind="prediction"
    ):
        manifest = _artifact_manifest(
            artifact_ref.canonical_path, ml_lab_root=ml_lab_root
        )
        assert isinstance(manifest, PredictionArtifactManifest)
        frames[manifest.stage_id] = pd.read_parquet(
            prediction_artifact_data_path(
                manifest.prediction_artifact_id,
                ml_lab_root=ml_lab_root,
            )
        )
    return frames


def _changed_numeric_deltas(
    value_a: object,
    value_b: object,
) -> dict[str, object] | None:
    """Return nested numeric deltas for shared keys, omitting unchanged leaves."""

    if (
        isinstance(value_a, (int, float))
        and not isinstance(value_a, bool)
        and isinstance(value_b, (int, float))
        and not isinstance(value_b, bool)
    ):
        run_a_value = float(value_a)
        run_b_value = float(value_b)
        numeric_delta = run_b_value - run_a_value
        if numeric_delta == 0.0:
            return None
        return {
            "run_a": run_a_value,
            "run_b": run_b_value,
            "delta": numeric_delta,
        }
    if not isinstance(value_a, dict) or not isinstance(value_b, dict):
        return None
    nested: dict[str, object] = {}
    for key in sorted(set(value_a) & set(value_b)):
        nested_delta = _changed_numeric_deltas(value_a[key], value_b[key])
        if nested_delta is not None:
            nested[str(key)] = nested_delta
    return nested or None


def _metric_deltas(
    stage_reports_a: Mapping[str, object],
    stage_reports_b: Mapping[str, object],
) -> dict[str, object]:
    """Return per-stage numeric deltas for matching stage reports."""

    deltas: dict[str, object] = {}
    for stage_id in sorted(set(stage_reports_a) & set(stage_reports_b)):
        stage_delta = _changed_numeric_deltas(
            stage_reports_a[stage_id],
            stage_reports_b[stage_id],
        )
        if stage_delta is not None:
            deltas[stage_id] = stage_delta
    return deltas


def _selected_pool_sets(frame: pd.DataFrame) -> dict[str, set[str]]:
    """Return selected pool sets keyed by split."""

    selected = frame.loc[frame["selected"].astype(bool)].copy()
    return {
        str(split_name): set(split_frame["pool_address"].astype(str).tolist())
        for split_name, split_frame in selected.groupby("split", sort=True)
    }


def _overlap_summary(pools_a: set[str], pools_b: set[str]) -> dict[str, object]:
    """Return overlap and disagreement details for two selected populations."""

    overlap = pools_a & pools_b
    only_a = sorted(pools_a - pools_b)
    only_b = sorted(pools_b - pools_a)
    union_size = len(pools_a | pools_b)
    return {
        "selected_count_a": len(pools_a),
        "selected_count_b": len(pools_b),
        "overlap_count": len(overlap),
        "jaccard": float(len(overlap) / union_size) if union_size else 1.0,
        "only_a": only_a,
        "only_b": only_b,
    }


def _decision_overlap(
    run_a: ResolvedRun,
    run_b: ResolvedRun,
    *,
    ml_lab_root: Path,
) -> dict[str, object]:
    """Return decision-set overlap for matching decision stages."""

    frames_a = _decision_frames_by_stage(run_a.run_manifest, ml_lab_root=ml_lab_root)
    frames_b = _decision_frames_by_stage(run_b.run_manifest, ml_lab_root=ml_lab_root)
    overlap_report: dict[str, object] = {}
    for stage_id in sorted(set(frames_a) & set(frames_b)):
        split_sets_a = _selected_pool_sets(frames_a[stage_id])
        split_sets_b = _selected_pool_sets(frames_b[stage_id])
        stage_report: dict[str, object] = {}
        for split_name in sorted(set(split_sets_a) | set(split_sets_b)):
            stage_report[split_name] = _overlap_summary(
                split_sets_a.get(split_name, set()),
                split_sets_b.get(split_name, set()),
            )
        overlap_report[stage_id] = stage_report
    return overlap_report


def _top_ranked_pool_sets(frame: pd.DataFrame) -> dict[str, set[str]]:
    """Return top-ranked pool cohorts keyed by split for a final prediction stage."""

    cohorts: dict[str, set[str]] = {}
    for split_name, split_frame in frame.groupby("split", sort=True):
        ranked = split_frame.sort_values("primary_value", ascending=False)
        cohorts[str(split_name)] = set(
            ranked.head(top_k_cutoff(len(split_frame)))["pool_address"]
            .astype(str)
            .tolist()
        )
    return cohorts


def _final_prediction_stage_id(metrics_payload: Mapping[str, object]) -> str | None:
    """Return the final prediction stage identifier from one metrics payload."""

    pipeline_report = metrics_payload.get("pipeline_report")
    if not isinstance(pipeline_report, dict):
        return None
    final_stage_report = pipeline_report.get("final_stage_report")
    if isinstance(final_stage_report, dict):
        stage_id = final_stage_report.get("stage_id")
        if isinstance(stage_id, str):
            return stage_id
    final_dependency = pipeline_report.get("final_dependency_id")
    return final_dependency if isinstance(final_dependency, str) else None


def _final_overlap(
    run_a: ResolvedRun,
    run_b: ResolvedRun,
    *,
    ml_lab_root: Path,
) -> dict[str, object] | None:
    """Return a final-stage overlap summary when direct decision overlap is unavailable."""

    final_stage_a = _final_prediction_stage_id(run_a.metrics_payload)
    final_stage_b = _final_prediction_stage_id(run_b.metrics_payload)
    if final_stage_a is None or final_stage_b is None or final_stage_a != final_stage_b:
        return None
    frames_a = _prediction_frames_by_stage(run_a.run_manifest, ml_lab_root=ml_lab_root)
    frames_b = _prediction_frames_by_stage(run_b.run_manifest, ml_lab_root=ml_lab_root)
    if final_stage_a not in frames_a or final_stage_b not in frames_b:
        return None
    split_sets_a = _top_ranked_pool_sets(frames_a[final_stage_a])
    split_sets_b = _top_ranked_pool_sets(frames_b[final_stage_b])
    return {
        split_name: _overlap_summary(
            split_sets_a.get(split_name, set()),
            split_sets_b.get(split_name, set()),
        )
        for split_name in sorted(set(split_sets_a) | set(split_sets_b))
    }


def compare_runs(
    *,
    run_a: str | None = None,
    run_b: str | None = None,
    benchmark_a: str | None = None,
    benchmark_b: str | None = None,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> dict[str, object]:
    """Compare two runs over stable run artifacts, metrics, and decisions."""

    resolved_a = resolve_run(
        run_id=run_a, benchmark_name=benchmark_a, ml_lab_root=ml_lab_root
    )
    resolved_b = resolve_run(
        run_id=run_b, benchmark_name=benchmark_b, ml_lab_root=ml_lab_root
    )

    stage_reports_a = resolved_a.metrics_payload.get("stage_reports", {})
    stage_reports_b = resolved_b.metrics_payload.get("stage_reports", {})
    if not isinstance(stage_reports_a, dict) or not isinstance(stage_reports_b, dict):
        raise RunComparisonError(
            "run metrics payload is missing comparable stage_reports"
        )

    decision_overlap = _decision_overlap(
        resolved_a, resolved_b, ml_lab_root=ml_lab_root
    )
    final_overlap = _final_overlap(resolved_a, resolved_b, ml_lab_root=ml_lab_root)
    pipeline_report_a = resolved_a.metrics_payload.get("pipeline_report", {})
    pipeline_report_b = resolved_b.metrics_payload.get("pipeline_report", {})
    final_stage_report_a = (
        pipeline_report_a.get("final_stage_report", {})
        if isinstance(pipeline_report_a, dict)
        else {}
    )
    final_stage_report_b = (
        pipeline_report_b.get("final_stage_report", {})
        if isinstance(pipeline_report_b, dict)
        else {}
    )
    comparison: dict[str, object] = {
        "run_a": {
            "run_id": resolved_a.run_manifest.run_id,
            "pipeline_id": resolved_a.run_manifest.pipeline_id,
        },
        "run_b": {
            "run_id": resolved_b.run_manifest.run_id,
            "pipeline_id": resolved_b.run_manifest.pipeline_id,
        },
        "stage_metric_deltas": _metric_deltas(stage_reports_a, stage_reports_b),
        "decision_overlap": decision_overlap,
        "final_overlap": final_overlap,
        "final_metric_deltas": _metric_deltas(
            {
                "final": (
                    final_stage_report_a
                    if isinstance(final_stage_report_a, dict)
                    else {}
                )
            },
            {
                "final": (
                    final_stage_report_b
                    if isinstance(final_stage_report_b, dict)
                    else {}
                )
            },
        ),
    }
    return comparison


def render_comparison_markdown(comparison: Mapping[str, object]) -> str:
    """Render one comparison payload as concise markdown."""

    run_a = comparison.get("run_a")
    run_b = comparison.get("run_b")
    run_a_id = run_a["run_id"] if isinstance(run_a, dict) else "unknown"
    run_b_id = run_b["run_id"] if isinstance(run_b, dict) else "unknown"
    lines = [
        "# Run Comparison\n\n",
        f"- Run A: `{run_a_id}`\n",
        f"- Run B: `{run_b_id}`\n\n",
        "## Stage Metric Deltas\n\n",
        "```json\n",
        json.dumps(comparison.get("stage_metric_deltas", {}), indent=2, sort_keys=True),
        "\n```\n\n",
        "## Decision Overlap\n\n",
        "```json\n",
        json.dumps(comparison.get("decision_overlap", {}), indent=2, sort_keys=True),
        "\n```\n\n",
        "## Final Metric Deltas\n\n",
        "```json\n",
        json.dumps(comparison.get("final_metric_deltas", {}), indent=2, sort_keys=True),
        "\n```\n\n",
    ]
    final_overlap = comparison.get("final_overlap")
    if final_overlap is not None:
        lines.extend(
            [
                "## Final Overlap\n\n",
                "```json\n",
                json.dumps(final_overlap, indent=2, sort_keys=True),
                "\n```\n\n",
            ]
        )
    return "".join(lines)
