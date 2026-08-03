"""Focused tests for the Run 6 sweep executor."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dev.ml_lab.lib.benchmarks import read_named_benchmark_registry
from dev.ml_lab.lib.paths import named_benchmarks_path
from dev.ml_lab.lib.pipeline_executor import execute_pipeline_spec
from dev.ml_lab.lib.sweeps import SweepExecutionError, execute_sweep_spec
from dev.ml_lab.scripts.run_sweep import main as run_sweep_main
from tests.ml_lab.test_reference_pipelines import _install_reference_pipelines
from tests.ml_lab.pipeline_test_helpers import (
    build_pipeline_fixture,
    materialize_pipeline_inputs,
)


def _install_reference_sweep(fixture_root: Path) -> Path:
    """Copy the checked-in threshold-matrix sweep into the fixture spec tree."""

    source_path = (
        Path.cwd()
        / "dev"
        / "ml_lab"
        / "specs"
        / "sweeps"
        / "frontier_threshold_matrix_v1.yaml"
    )
    target_path = (
        fixture_root / "specs" / "sweeps" / "frontier_threshold_matrix_v1.yaml"
    )
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(source_path.read_text(encoding="utf-8"), encoding="utf-8")
    return target_path


def test_execute_sweep_spec_reuses_cached_upstream_artifacts(
    tmp_path: Path,
) -> None:
    """Threshold-only variants should reuse the baseline prediction artifacts."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)
    _install_reference_pipelines(fixture)
    sweep_path = _install_reference_sweep(fixture.ml_lab_root)

    result = execute_sweep_spec(
        sweep_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    assert result.baseline is not None
    assert result.baseline.benchmark_name == "frontier_buy_binary_single_stage_v1"
    assert {variant.variant_id for variant in result.variant_results} == {
        "threshold_040",
        "threshold_050",
    }

    registry = read_named_benchmark_registry(
        named_benchmarks_path(ml_lab_root=fixture.ml_lab_root)
    )
    assert (
        registry.benchmarks["frontier_buy_binary_single_stage_v1"].run_id
        == result.baseline.run_id
    )

    variant_by_id = {variant.variant_id: variant for variant in result.variant_results}
    threshold_040_run = variant_by_id["threshold_040"].run_result.run_manifest
    threshold_050_run = variant_by_id["threshold_050"].run_result.run_manifest

    assert any(
        artifact_ref.artifact_kind == "prediction"
        and artifact_ref.materialization_status == "reused"
        for artifact_ref in threshold_040_run.consumed_artifacts
    )
    assert any(
        artifact_ref.artifact_kind == "decision"
        and artifact_ref.materialization_status == "built"
        for artifact_ref in threshold_040_run.produced_artifacts
    )
    assert any(
        artifact_ref.artifact_kind == "decision"
        and artifact_ref.materialization_status == "reused"
        for artifact_ref in threshold_050_run.consumed_artifacts
    )
    assert (
        result.sweep_summary_manifest.benchmark_name
        == "frontier_buy_binary_single_stage_v1"
    )
    assert set(result.sweep_summary_manifest.source_run_ids) == {
        variant.run_result.run_id for variant in result.variant_results
    }

    metrics_payload = json.loads(result.metrics_path.read_text(encoding="utf-8"))
    assert {
        variant_payload["pipeline_spec_path"]
        for variant_payload in metrics_payload["variant_runs"]
    } == {
        "variant_specs/threshold_040.yaml",
        "variant_specs/threshold_050.yaml",
    }

    summary_text = result.summary_path.read_text(encoding="utf-8")
    assert "variant_specs/threshold_040.yaml" in summary_text
    assert str(fixture.ml_lab_root) not in summary_text


def test_execute_sweep_spec_rejects_mismatched_named_benchmark_baseline(
    tmp_path: Path,
) -> None:
    """Sweep comparison baseline should fail fast if the named pointer drifts."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)
    reference_paths = _install_reference_pipelines(fixture)
    sweep_path = _install_reference_sweep(fixture.ml_lab_root)

    execute_pipeline_spec(
        reference_paths["frontier_buy_exit_multi_output_v1.yaml"],
        spec_root=fixture.ml_lab_root / "specs",
        benchmark_names=("frontier_buy_binary_single_stage_v1",),
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    with pytest.raises(
        SweepExecutionError,
        match="resolves to pipeline 'frontier_buy_exit_multi_output_v1'",
    ):
        execute_sweep_spec(
            sweep_path,
            spec_root=fixture.ml_lab_root / "specs",
            ml_lab_root=fixture.ml_lab_root,
            repo_root=tmp_path,
        )


def test_run_sweep_cli_executes_and_prints_summary(capsys, tmp_path: Path) -> None:
    """The CLI wrapper should execute the sweep and print the summary location."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)
    _install_reference_pipelines(fixture)
    sweep_path = _install_reference_sweep(fixture.ml_lab_root)

    exit_code = run_sweep_main(
        [
            "--sweep-spec",
            str(sweep_path),
            "--ml-lab-root",
            str(fixture.ml_lab_root),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "Executed sweep frontier_threshold_matrix_v1 as run" in captured.out
