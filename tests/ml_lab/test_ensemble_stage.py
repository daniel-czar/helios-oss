"""Tests for Phase 4 compatible-head ensemble execution."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from dev.ml_lab.lib.artifacts import read_manifest
from dev.ml_lab.lib.pipeline_executor import execute_pipeline_spec
from dev.ml_lab.lib.manifests import (
    EnsembleArtifactManifest,
    PredictionArtifactManifest,
)
from dev.ml_lab.lib.paths import prediction_artifact_data_path
from tests.ml_lab.pipeline_test_helpers import (
    build_pipeline_fixture,
    materialize_pipeline_inputs,
)


def test_ensemble_stage_builds_same_target_prediction_artifact(tmp_path: Path) -> None:
    """Compatible-head ensembles should emit both an ensemble manifest and a prediction artifact."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)

    execute_pipeline_spec(
        fixture.ensemble_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    ensemble_manifests = [
        read_manifest(path)
        for path in (fixture.ml_lab_root / "artifacts" / "ensembles").glob(
            "*/manifest.json"
        )
    ]
    prediction_manifests = [
        read_manifest(path)
        for path in (fixture.ml_lab_root / "artifacts" / "predictions").glob(
            "*/manifest.json"
        )
    ]

    ensemble_manifest = next(
        manifest
        for manifest in ensemble_manifests
        if isinstance(manifest, EnsembleArtifactManifest)
        and manifest.stage_id == "buy_ensemble"
    )
    prediction_manifest = next(
        manifest
        for manifest in prediction_manifests
        if isinstance(manifest, PredictionArtifactManifest)
        and manifest.stage_id == "buy_ensemble"
    )
    input_prediction_manifest = next(
        manifest
        for manifest in prediction_manifests
        if isinstance(manifest, PredictionArtifactManifest)
        and manifest.stage_id == "buy_lgbm_stage"
    )

    prediction_frame = pd.read_parquet(
        prediction_artifact_data_path(
            prediction_manifest.prediction_artifact_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    input_prediction_frame = pd.read_parquet(
        prediction_artifact_data_path(
            input_prediction_manifest.prediction_artifact_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )

    assert ensemble_manifest.policy_type == "weighted_score"
    assert prediction_manifest.heads[0].head_id == "buy_binary_ensemble"
    assert set(prediction_frame["head_id"]) == {"buy_binary_ensemble"}
    assert set(prediction_frame["pool_address"].astype(str)) == set(
        input_prediction_frame["pool_address"].astype(str)
    )
    assert set(prediction_frame["split"].astype(str)) == set(
        input_prediction_frame["split"].astype(str)
    )
