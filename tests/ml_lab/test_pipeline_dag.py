"""Tests for Phase 4 pipeline loading and DAG execution ordering."""

from __future__ import annotations

from pathlib import Path

import pytest

from dev.ml_lab.lib.pipeline_dag import PipelineDagError, load_validated_pipeline
from tests.ml_lab.pipeline_test_helpers import build_pipeline_fixture


def test_load_validated_pipeline_returns_topological_order(tmp_path: Path) -> None:
    """Pipelines should load through the shared validator and preserve DAG order."""

    fixture = build_pipeline_fixture(tmp_path)

    loaded_pipeline = load_validated_pipeline(
        fixture.decision_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
    )

    assert (
        loaded_pipeline.pipeline.pipeline_id == "two_stage_scam_screen_buy_full_fit_v1"
    )
    assert loaded_pipeline.ordered_node_ids == (
        "scam_stage",
        "scam_gate",
        "buy_stage",
        "pipeline_eval",
    )


def test_load_validated_pipeline_rejects_non_upstream_head_refs(tmp_path: Path) -> None:
    """Decision and ensemble head refs should resolve only to upstream stages."""

    fixture = build_pipeline_fixture(tmp_path)
    original_text = fixture.decision_pipeline_path.read_text(encoding="utf-8")
    fixture.decision_pipeline_path.write_text(
        original_text.replace(
            "        stage_id: scam_stage\n        head_id: scam_screen",
            "        stage_id: buy_stage\n        head_id: buy_binary",
            1,
        ),
        encoding="utf-8",
    )

    with pytest.raises(PipelineDagError, match="non-upstream stage"):
        load_validated_pipeline(
            fixture.decision_pipeline_path,
            spec_root=fixture.ml_lab_root / "specs",
        )


def test_load_validated_pipeline_rejects_miswired_stage_evaluator(
    tmp_path: Path,
) -> None:
    """Stage evaluators must depend on their target stage through the DAG."""

    fixture = build_pipeline_fixture(tmp_path)
    pipeline_path = fixture.anomaly_sidecar_pipeline_path
    pipeline_path.write_text(
        pipeline_path.read_text(encoding="utf-8").replace(
            "    depends_on:\n      - scam_sidecar\n",
            "",
            1,
        ),
        encoding="utf-8",
    )

    with pytest.raises(PipelineDagError, match="must depend on target stage"):
        load_validated_pipeline(
            pipeline_path,
            spec_root=fixture.ml_lab_root / "specs",
        )


def test_load_validated_pipeline_rejects_pipeline_evaluator_without_upstream_outputs(
    tmp_path: Path,
) -> None:
    """Pipeline evaluators must depend on at least one upstream predictive or decision node."""

    fixture = build_pipeline_fixture(tmp_path)
    pipeline_path = fixture.single_stage_pipeline_path
    pipeline_path.write_text(
        pipeline_path.read_text(encoding="utf-8").replace(
            "    depends_on:\n      - buy_stage\n",
            "",
            1,
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        PipelineDagError,
        match="must depend on at least one upstream predictive or decision node",
    ):
        load_validated_pipeline(
            pipeline_path,
            spec_root=fixture.ml_lab_root / "specs",
        )
