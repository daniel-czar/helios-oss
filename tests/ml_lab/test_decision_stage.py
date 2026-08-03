"""Tests for Phase 4 decision-stage execution."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from dev.ml_lab.lib.artifacts import read_manifest
from dev.ml_lab.lib.pipeline_executor import execute_pipeline_spec
from dev.ml_lab.lib.manifests import (
    DecisionArtifactManifest,
    PredictionArtifactManifest,
)
from dev.ml_lab.lib.paths import (
    decision_artifact_data_path,
    prediction_artifact_data_path,
)
from tests.ml_lab.pipeline_test_helpers import (
    build_pipeline_fixture,
    materialize_pipeline_inputs,
)


def test_decision_stage_emits_reusable_gate_artifact_and_filters_downstream_stage(
    tmp_path: Path,
) -> None:
    """Decision stages should emit reusable outputs and constrain downstream prediction populations."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)

    execute_pipeline_spec(
        fixture.oof_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    decision_manifests = [
        read_manifest(path)
        for path in (fixture.ml_lab_root / "artifacts" / "decisions").glob(
            "*/manifest.json"
        )
    ]
    prediction_manifests = [
        read_manifest(path)
        for path in (fixture.ml_lab_root / "artifacts" / "predictions").glob(
            "*/manifest.json"
        )
    ]

    scam_gate_manifest = next(
        manifest
        for manifest in decision_manifests
        if isinstance(manifest, DecisionArtifactManifest)
        and manifest.stage_id == "scam_gate"
    )
    buy_prediction_manifest = next(
        manifest
        for manifest in prediction_manifests
        if isinstance(manifest, PredictionArtifactManifest)
        and manifest.stage_id == "buy_stage"
    )

    decision_frame = pd.read_parquet(
        decision_artifact_data_path(
            scam_gate_manifest.decision_artifact_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    buy_prediction_frame = pd.read_parquet(
        prediction_artifact_data_path(
            buy_prediction_manifest.prediction_artifact_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )

    selected_by_split = {
        str(split_name): set(
            split_frame.loc[split_frame["selected"], "pool_address"].astype(str)
        )
        for split_name, split_frame in decision_frame.groupby("split", sort=True)
    }
    predicted_by_split = {
        str(split_name): set(split_frame["pool_address"].astype(str))
        for split_name, split_frame in buy_prediction_frame.groupby("split", sort=True)
    }

    assert scam_gate_manifest.decision_policy_type == "threshold"
    assert "selected" in decision_frame.columns
    assert "train" not in predicted_by_split
    for split_name, predicted_pools in predicted_by_split.items():
        assert predicted_pools == selected_by_split.get(split_name, set())
