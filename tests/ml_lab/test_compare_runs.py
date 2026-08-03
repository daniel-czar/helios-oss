"""Focused tests for Phase 5 run comparison."""

from __future__ import annotations

from pathlib import Path

from dev.ml_lab.lib.artifacts import read_manifest
from dev.ml_lab.lib.benchmarks import read_named_benchmark_registry
from dev.ml_lab.lib.compare import compare_runs, render_comparison_markdown
from dev.ml_lab.lib.manifests import RunManifest
from dev.ml_lab.lib.pipeline_executor import execute_pipeline_spec
from dev.ml_lab.lib.paths import named_benchmarks_path, run_manifest_path
from tests.ml_lab.pipeline_test_helpers import (
    build_pipeline_fixture,
    materialize_pipeline_inputs,
)


def test_compare_runs_surfaces_metric_deltas_and_decision_overlap(
    tmp_path: Path,
) -> None:
    """Run comparison should work over real run artifacts and named benchmarks."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)

    pipeline_path = fixture.oof_pipeline_path
    pipeline_path.write_text(
        pipeline_path.read_text(encoding="utf-8").replace(
            "      lt: 1.1",
            "      lt: 0.9",
        ),
        encoding="utf-8",
    )
    run_a = execute_pipeline_spec(
        fixture.oof_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        benchmark_names=("safe_oof_baseline",),
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    pipeline_path.write_text(
        pipeline_path.read_text(encoding="utf-8").replace(
            "    policy:\n"
            "      type: threshold\n"
            "      input_head:\n"
            "        stage_id: scam_stage\n"
            "        head_id: scam_screen\n"
            "      field: primary_value\n"
            "      lt: 0.9",
            "    policy:\n"
            "      type: top_k\n"
            "      input_head:\n"
            "        stage_id: scam_stage\n"
            "        head_id: scam_screen\n"
            "      field: primary_value\n"
            "      k: 1",
        ),
        encoding="utf-8",
    )
    run_b = execute_pipeline_spec(
        fixture.oof_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    benchmark_registry_path = named_benchmarks_path(ml_lab_root=fixture.ml_lab_root)
    benchmark_registry = read_named_benchmark_registry(benchmark_registry_path)
    assert benchmark_registry.benchmarks["safe_oof_baseline"].run_id == run_a.run_id

    comparison = compare_runs(
        benchmark_a="safe_oof_baseline",
        run_b=run_b.run_id,
        ml_lab_root=fixture.ml_lab_root,
    )

    assert comparison["run_a"]["run_id"] == run_a.run_id
    assert comparison["run_b"]["run_id"] == run_b.run_id
    assert "scam_gate" in comparison["decision_overlap"]
    assert comparison["final_overlap"] is not None
    assert comparison["final_metric_deltas"]
    assert "Final Metric Deltas" in render_comparison_markdown(comparison)


def test_compare_runs_uses_reused_artifacts_for_overlap(
    tmp_path: Path,
) -> None:
    """Cached reruns should still surface decision and final overlap summaries."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)

    run_a = execute_pipeline_spec(
        fixture.oof_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    run_b = execute_pipeline_spec(
        fixture.oof_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    comparison = compare_runs(
        run_a=run_a.run_id,
        run_b=run_b.run_id,
        ml_lab_root=fixture.ml_lab_root,
    )

    assert not [
        ref
        for ref in run_b.run_manifest.produced_artifacts
        if ref.artifact_kind in {"prediction", "decision"}
    ]
    assert [
        ref
        for ref in run_b.run_manifest.consumed_artifacts
        if ref.artifact_kind in {"prediction", "decision"}
    ]
    assert "scam_gate" in comparison["decision_overlap"]
    assert comparison["decision_overlap"]["scam_gate"]["train"]["jaccard"] == 1.0
    assert comparison["final_overlap"] is not None


def test_execute_pipeline_spec_repins_named_benchmark_to_latest_run(
    tmp_path: Path,
) -> None:
    """Rerunning the same benchmark should hand ownership to the newest run."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)

    first_run = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        benchmark_names=("frontier_buy_binary_single_stage_v1",),
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )
    second_run = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        benchmark_names=("frontier_buy_binary_single_stage_v1",),
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    benchmark_registry = read_named_benchmark_registry(
        named_benchmarks_path(ml_lab_root=fixture.ml_lab_root)
    )
    assert (
        benchmark_registry.benchmarks["frontier_buy_binary_single_stage_v1"].run_id
        == second_run.run_id
    )

    first_manifest = read_manifest(
        run_manifest_path(first_run.run_id, ml_lab_root=fixture.ml_lab_root)
    )
    assert isinstance(first_manifest, RunManifest)
    assert first_manifest.benchmark_names == ()

    second_manifest = read_manifest(
        run_manifest_path(second_run.run_id, ml_lab_root=fixture.ml_lab_root)
    )
    assert isinstance(second_manifest, RunManifest)
    assert second_manifest.benchmark_names == ("frontier_buy_binary_single_stage_v1",)
