"""Focused tests for anomaly-sidecar evaluation surfaces."""

from __future__ import annotations

import json
from pathlib import Path

from dev.ml_lab.lib.pipeline_executor import execute_pipeline_spec
from tests.ml_lab.pipeline_test_helpers import (
    build_pipeline_fixture,
    materialize_pipeline_inputs,
)


def test_anomaly_sidecar_reports_stay_labeled_as_anomaly_scores(
    tmp_path: Path,
) -> None:
    """Anomaly sidecars should report review metrics without pretending calibration."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)

    result = execute_pipeline_spec(
        fixture.anomaly_sidecar_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    metrics_payload = json.loads(result.metrics_path.read_text(encoding="utf-8"))
    scam_stage = metrics_payload["stage_reports"]["scam_sidecar"]
    scam_head = scam_stage["heads"]["scam_screen"]
    assert scam_head["output_kind"] == "anomaly_score"
    assert "anomaly_scores_are_not_calibrated_probabilities" in scam_head["warnings"]
    train_metrics = next(iter(scam_head["per_split"].values()))["metrics"]
    assert "review_yield" in train_metrics

    pipeline_report = metrics_payload["pipeline_report"]
    assert "scam_sidecar" in pipeline_report["anomaly_sidecars"]

    # Preprocessing provenance must be recorded for anomaly sidecars
    # just as it is for supervised stages.
    preprocessing = scam_stage.get("preprocessing_summary", {})
    assert preprocessing.get("preprocessing_provenance_kind") in (
        "single_state_v1",
        "oof_unified_v1",
    )
    assert preprocessing.get("preprocessing_state_fingerprint") is not None
    assert isinstance(preprocessing.get("partition_safety_by_split"), dict)
    assert all(
        v in ("oof_safe", "heldout_safe")
        for v in preprocessing["partition_safety_by_split"].values()
    )
