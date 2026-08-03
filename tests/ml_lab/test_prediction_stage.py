"""Tests for Phase 5 prediction-stage execution."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from dev.ml_lab.lib.artifacts import read_manifest
from dev.ml_lab.lib.models import load_model_bundle
from dev.ml_lab.lib.pipeline_executor import (
    PipelinePreflightError,
    execute_pipeline_spec,
)
from dev.ml_lab.lib.manifests import ModelArtifactManifest, PredictionArtifactManifest
from dev.ml_lab.lib.paths import (
    feature_frame_data_path,
    feature_frame_manifest_path,
    model_artifact_data_path,
    prediction_artifact_data_path,
)
from dev.ml_lab.lib.preprocessing import (
    PreprocessingContractError,
    resolved_preprocessing_contract,
)
from dev.ml_lab.lib.specs.features import PreprocessingPolicySpec
from dev.ml_lab.lib.training import prepare_full_fit_runtime
from tests.ml_lab.pipeline_test_helpers import (
    build_pipeline_fixture,
    materialize_pipeline_inputs,
)


def _artifact_manifest_count(ml_lab_root: Path, artifact_dir: str) -> int:
    """Return the manifest count for one artifact family."""

    return len(list((ml_lab_root / "artifacts" / artifact_dir).glob("*/manifest.json")))


def _set_feature_value_missing(
    fixture,
    *,
    pool_address: str,
    column_name: str,
) -> None:
    """Force one emitted feature value to become missing in the canonical feature frame."""

    feature_path = feature_frame_data_path(
        fixture.dataset_id,
        fixture.feature_frame_id,
        ml_lab_root=fixture.ml_lab_root,
    )
    feature_frame = pd.read_parquet(feature_path)
    feature_frame.loc[feature_frame["pool_address"] == pool_address, column_name] = None
    locf_column_name = f"{column_name}_locf"
    if locf_column_name in feature_frame.columns:
        feature_frame.loc[
            feature_frame["pool_address"] == pool_address,
            locf_column_name,
        ] = None
    feature_frame.to_parquet(feature_path, index=False)


def _remove_manifest_columns_with_missing(fixture) -> None:
    """Strip Run A missingness truth from the feature manifest to test fallback logic."""

    manifest_path = feature_frame_manifest_path(
        fixture.dataset_id,
        fixture.feature_frame_id,
        ml_lab_root=fixture.ml_lab_root,
    )
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload.pop("columns_with_missing", None)
    manifest_path.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _replace_model_family(fixture, *, family: str) -> None:
    """Rewrite the synthetic single-stage model family for compatibility tests."""

    model_path = fixture.ml_lab_root / "specs" / "models" / "lgbm_buy_v1.yaml"
    model_path.write_text(
        model_path.read_text(encoding="utf-8").replace(
            "family: lightgbm",
            f"family: {family}",
            1,
        ),
        encoding="utf-8",
    )


def _resolved_contract(
    *,
    normalize: bool = False,
    imputation: str = "none",
) -> dict[str, object]:
    """Return a resolved preprocessing contract for focused runtime tests."""

    return resolved_preprocessing_contract(
        PreprocessingPolicySpec(
            normalize=normalize,
            imputation=imputation,
            fit_on_train_only=True,
        )
    ).contract


def test_prepare_full_fit_runtime_fits_train_only_median_and_applies_to_heldout() -> (
    None
):
    """Median imputation should fit on train rows only and reuse that state for held-out rows."""

    stage_frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "split": "train",
                "feature_a": 10.0,
                "feature_b": 1.0,
            },
            {
                "pool_address": "pool_b",
                "split": "train",
                "feature_a": 30.0,
                "feature_b": 3.0,
            },
            {
                "pool_address": "pool_c",
                "split": "validation",
                "feature_a": None,
                "feature_b": 100.0,
            },
            {
                "pool_address": "pool_d",
                "split": "test",
                "feature_a": None,
                "feature_b": 200.0,
            },
        ]
    )

    prepared_runtime = prepare_full_fit_runtime(
        stage_frame=stage_frame,
        feature_columns=["feature_a", "feature_b"],
        preprocessing_contract=_resolved_contract(imputation="median"),
        producer_code_fingerprint="producer_fp_v1",
    )

    validation_feature_a = float(
        prepared_runtime.transformed_stage_frame.loc[
            prepared_runtime.transformed_stage_frame["split"] == "validation",
            "feature_a",
        ].iloc[0]
    )
    test_feature_a = float(
        prepared_runtime.transformed_stage_frame.loc[
            prepared_runtime.transformed_stage_frame["split"] == "test",
            "feature_a",
        ].iloc[0]
    )

    assert validation_feature_a == pytest.approx(20.0)
    assert test_feature_a == pytest.approx(20.0)
    assert prepared_runtime.fitted_state["fit_population_label"] == "train"
    assert prepared_runtime.fitted_state["fit_row_count"] == 2
    assert prepared_runtime.fitted_state["imputation_values"] == {
        "feature_a": 20.0,
        "feature_b": 2.0,
    }
    assert prepared_runtime.fitted_state["columns_missing_before"] == {}


def test_prepare_full_fit_runtime_normalizes_from_train_only_and_marks_zero_variance() -> (
    None
):
    """Normalization should use train-only statistics and map zero-variance columns to zero."""

    stage_frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "split": "train",
                "feature_scale": 10.0,
                "feature_constant": 2.0,
            },
            {
                "pool_address": "pool_b",
                "split": "train",
                "feature_scale": 30.0,
                "feature_constant": 2.0,
            },
            {
                "pool_address": "pool_c",
                "split": "validation",
                "feature_scale": 50.0,
                "feature_constant": 999.0,
            },
        ]
    )

    prepared_runtime = prepare_full_fit_runtime(
        stage_frame=stage_frame,
        feature_columns=["feature_scale", "feature_constant"],
        preprocessing_contract=_resolved_contract(normalize=True),
        producer_code_fingerprint="producer_fp_v1",
    )

    transformed = prepared_runtime.transformed_stage_frame.set_index("pool_address")
    assert float(transformed.loc["pool_a", "feature_scale"]) == pytest.approx(-1.0)
    assert float(transformed.loc["pool_b", "feature_scale"]) == pytest.approx(1.0)
    assert float(transformed.loc["pool_c", "feature_scale"]) == pytest.approx(3.0)
    assert float(transformed.loc["pool_c", "feature_constant"]) == pytest.approx(0.0)
    assert prepared_runtime.fitted_state["normalization_means"] == {
        "feature_constant": 2.0,
        "feature_scale": 20.0,
    }
    assert prepared_runtime.fitted_state["normalization_stds"] == {
        "feature_constant": 0.0,
        "feature_scale": 10.0,
    }
    assert prepared_runtime.fitted_state["zero_variance_columns"] == [
        "feature_constant"
    ]


def test_prepare_full_fit_runtime_rejects_all_null_train_column_for_median_imputation() -> (
    None
):
    """Median imputation must fail closed when the fit population has an all-null column."""

    stage_frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "split": "train",
                "feature_all_null": None,
            },
            {
                "pool_address": "pool_b",
                "split": "train",
                "feature_all_null": None,
            },
            {
                "pool_address": "pool_c",
                "split": "validation",
                "feature_all_null": 5.0,
            },
        ]
    )

    with pytest.raises(PreprocessingContractError, match="all-null train column"):
        prepare_full_fit_runtime(
            stage_frame=stage_frame,
            feature_columns=["feature_all_null"],
            preprocessing_contract=_resolved_contract(imputation="median"),
            producer_code_fingerprint="producer_fp_v1",
        )


def test_single_stage_pipeline_builds_reusable_prediction_artifacts(
    tmp_path: Path,
) -> None:
    """A single-stage pipeline should emit thin run outputs plus shared artifacts."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)

    result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=Path.cwd(),
    )

    produced_by_kind = {
        ref.artifact_kind: ref for ref in result.run_manifest.produced_artifacts
    }
    assert "model" in produced_by_kind
    assert "prediction" in produced_by_kind

    model_manifest = read_manifest(
        tmp_path / produced_by_kind["model"].canonical_path / "manifest.json"
    )
    prediction_manifest = read_manifest(
        tmp_path / produced_by_kind["prediction"].canonical_path / "manifest.json"
    )
    assert isinstance(model_manifest, ModelArtifactManifest)
    assert isinstance(prediction_manifest, PredictionArtifactManifest)
    assert prediction_manifest.stage_id == "buy_stage"
    assert (
        prediction_manifest.source_model_artifact_id == model_manifest.model_artifact_id
    )
    assert model_manifest.preprocessing_contract["imputation"] == "none"
    assert model_manifest.preprocessing_state_fingerprint is not None
    assert prediction_manifest.preprocessing_state_fingerprint == (
        model_manifest.preprocessing_state_fingerprint
    )
    assert prediction_manifest.preprocessing_provenance_kind == "single_state_v1"
    assert "train" not in prediction_manifest.partition_safety_by_split
    assert set(prediction_manifest.partition_safety_by_split.values()) == {
        "heldout_safe"
    }
    assert model_manifest.preprocessing_provenance["fit_population_label"] == "train"
    assert (
        prediction_manifest.preprocessing_provenance["produced_partition_kind"]
        == "heldout_safe"
    )

    prediction_frame = pd.read_parquet(
        prediction_artifact_data_path(
            prediction_manifest.prediction_artifact_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    model_bundle = load_model_bundle(
        model_artifact_data_path(
            model_manifest.model_artifact_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert set(prediction_frame["head_id"]) == {"buy_binary"}
    assert set(prediction_frame["split"]).issubset({"validation", "test"})
    assert "train" not in set(prediction_frame["split"])
    assert len(prediction_frame) >= 1
    assert all(
        role.endswith("_heldout") for role in set(prediction_frame["prediction_role"])
    )
    assert model_bundle["preprocessing_state_fingerprint"] == (
        model_manifest.preprocessing_state_fingerprint
    )
    assert model_bundle["preprocessing_state"]["fit_population_label"] == "train"

    metrics_payload = json.loads(result.metrics_path.read_text(encoding="utf-8"))
    assert "buy_stage" in metrics_payload["stage_reports"]
    assert "pipeline_report" in metrics_payload
    assert not (result.run_root / "data").exists()


def test_pipeline_execution_rejects_leakage_unsafe_full_fit_gating(
    tmp_path: Path,
) -> None:
    """A gated upstream stage must not stay on full_fit once Phase 5 is real."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)

    with pytest.raises(PipelinePreflightError, match="must use oof_kfold"):
        execute_pipeline_spec(
            fixture.decision_pipeline_path,
            spec_root=fixture.ml_lab_root / "specs",
            ml_lab_root=fixture.ml_lab_root,
            repo_root=tmp_path,
        )

    assert _artifact_manifest_count(fixture.ml_lab_root, "models") == 0
    assert _artifact_manifest_count(fixture.ml_lab_root, "predictions") == 0
    assert _artifact_manifest_count(fixture.ml_lab_root, "decisions") == 0


def test_pipeline_execution_allows_native_missing_passthrough_with_old_manifest_fallback(
    tmp_path: Path,
) -> None:
    """Old feature manifests without missingness truth should still allow native-missing-safe families."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)
    _set_feature_value_missing(
        fixture,
        pool_address=fixture.bootstrap.pool_beta,
        column_name="liquidity_usd",
    )
    _remove_manifest_columns_with_missing(fixture)

    result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    produced_kinds = {
        ref.artifact_kind for ref in result.run_manifest.produced_artifacts
    }
    assert "prediction" in produced_kinds


def test_pipeline_execution_rejects_dense_only_missing_passthrough_with_old_manifest_fallback(
    tmp_path: Path,
) -> None:
    """Dense-only families should fail closed when old manifests hide real missing values."""

    fixture = build_pipeline_fixture(tmp_path)
    _replace_model_family(fixture, family="random_forest")
    materialize_pipeline_inputs(fixture)
    _set_feature_value_missing(
        fixture,
        pool_address=fixture.bootstrap.pool_beta,
        column_name="liquidity_usd",
    )
    _remove_manifest_columns_with_missing(fixture)

    with pytest.raises(PipelinePreflightError, match="imputation 'none'"):
        execute_pipeline_spec(
            fixture.single_stage_pipeline_path,
            spec_root=fixture.ml_lab_root / "specs",
            ml_lab_root=fixture.ml_lab_root,
            repo_root=Path.cwd(),
        )


def test_pipeline_execution_requires_normalize_true_for_logistic_regression(
    tmp_path: Path,
) -> None:
    """Logistic regression should fail closed unless normalize=true is declared."""

    fixture = build_pipeline_fixture(tmp_path)
    _replace_model_family(fixture, family="logistic_regression")
    materialize_pipeline_inputs(fixture)

    with pytest.raises(PipelinePreflightError, match="normalize=true"):
        execute_pipeline_spec(
            fixture.single_stage_pipeline_path,
            spec_root=fixture.ml_lab_root / "specs",
            ml_lab_root=fixture.ml_lab_root,
            repo_root=Path.cwd(),
        )


def test_pipeline_execution_rejects_normalize_true_when_missing_values_remain(
    tmp_path: Path,
) -> None:
    """Normalization should fail closed when the emitted feature artifact still has missing values."""

    fixture = build_pipeline_fixture(tmp_path)
    fixture.bootstrap.feature_spec_path.write_text(
        fixture.bootstrap.feature_spec_path.read_text(encoding="utf-8").replace(
            "  normalize: false",
            "  normalize: true",
            1,
        ),
        encoding="utf-8",
    )
    materialize_pipeline_inputs(fixture)
    _set_feature_value_missing(
        fixture,
        pool_address=fixture.bootstrap.pool_beta,
        column_name="liquidity_usd",
    )
    _remove_manifest_columns_with_missing(fixture)

    with pytest.raises(PipelinePreflightError, match="normalize=true"):
        execute_pipeline_spec(
            fixture.single_stage_pipeline_path,
            spec_root=fixture.ml_lab_root / "specs",
            ml_lab_root=fixture.ml_lab_root,
            repo_root=Path.cwd(),
        )
    assert not list((fixture.ml_lab_root / "runs").glob("*/manifest.json"))


def test_pipeline_execution_builds_deferred_full_fit_preprocessing_artifacts(
    tmp_path: Path,
) -> None:
    """Deferred full_fit preprocessing should now persist real single-state provenance."""

    fixture = build_pipeline_fixture(tmp_path)
    fixture.bootstrap.feature_spec_path.write_text(
        fixture.bootstrap.feature_spec_path.read_text(encoding="utf-8").replace(
            "  imputation: none",
            "  imputation: median",
            1,
        ),
        encoding="utf-8",
    )
    materialize_pipeline_inputs(fixture)

    result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=Path.cwd(),
    )

    produced_by_kind = {
        ref.artifact_kind: ref for ref in result.run_manifest.produced_artifacts
    }
    model_manifest = read_manifest(
        tmp_path / produced_by_kind["model"].canonical_path / "manifest.json"
    )
    prediction_manifest = read_manifest(
        tmp_path / produced_by_kind["prediction"].canonical_path / "manifest.json"
    )
    assert isinstance(model_manifest, ModelArtifactManifest)
    assert isinstance(prediction_manifest, PredictionArtifactManifest)
    assert model_manifest.preprocessing_provenance["policy_summary"]["imputation"] == (
        "median"
    )
    assert model_manifest.preprocessing_state_fingerprint is not None
    assert prediction_manifest.preprocessing_state_fingerprint == (
        model_manifest.preprocessing_state_fingerprint
    )
    assert prediction_manifest.preprocessing_provenance_kind == "single_state_v1"
    assert set(prediction_manifest.partition_safety_by_split).issubset(
        {"validation", "test"}
    )
    assert "train" not in prediction_manifest.partition_safety_by_split
    assert set(prediction_manifest.partition_safety_by_split.values()) == {
        "heldout_safe"
    }


def test_full_fit_stage_without_final_refit_skips_model_artifact_persistence(
    tmp_path: Path,
) -> None:
    """Full-fit stages may reuse prediction artifacts without persisting a reusable model."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)

    single_stage_pipeline = fixture.single_stage_pipeline_path
    single_stage_pipeline.write_text(
        single_stage_pipeline.read_text(encoding="utf-8").replace(
            "    training_policy:\n      mode: full_fit",
            "    training_policy:\n      mode: full_fit\n      final_refit: false",
        ),
        encoding="utf-8",
    )

    first_result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )
    second_result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    first_produced_kinds = {
        ref.artifact_kind for ref in first_result.run_manifest.produced_artifacts
    }
    assert "prediction" in first_produced_kinds
    assert "model" not in first_produced_kinds

    second_consumed_kinds = {
        ref.artifact_kind for ref in second_result.run_manifest.consumed_artifacts
    }
    assert "prediction" in second_consumed_kinds
    assert "model" not in second_consumed_kinds

    prediction_ref = next(
        ref
        for ref in first_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "prediction"
    )
    prediction_manifest = read_manifest(
        tmp_path / prediction_ref.canonical_path / "manifest.json"
    )
    assert isinstance(prediction_manifest, PredictionArtifactManifest)
    assert prediction_manifest.source_model_artifact_id is None
    assert prediction_manifest.training_provenance["final_refit_enabled"] is False
    assert prediction_manifest.preprocessing_provenance_kind == "single_state_v1"


def test_oof_stage_without_final_refit_skips_model_artifact_persistence(
    tmp_path: Path,
) -> None:
    """OOF stages may keep held-out correctness without persisting a reusable model."""

    fixture = build_pipeline_fixture(tmp_path)
    fixture.bootstrap.feature_spec_path.write_text(
        fixture.bootstrap.feature_spec_path.read_text(encoding="utf-8").replace(
            "  imputation: none",
            "  imputation: median",
            1,
        ),
        encoding="utf-8",
    )
    materialize_pipeline_inputs(fixture)

    single_stage_pipeline = fixture.single_stage_pipeline_path
    single_stage_pipeline.write_text(
        single_stage_pipeline.read_text(encoding="utf-8").replace(
            "    training_policy:\n      mode: full_fit",
            "    training_policy:\n      mode: oof_kfold\n      n_splits: 2\n      group_key: pool_address\n      final_refit: false",
        ),
        encoding="utf-8",
    )

    first_result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )
    second_result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    first_produced_kinds = {
        ref.artifact_kind for ref in first_result.run_manifest.produced_artifacts
    }
    assert "prediction" in first_produced_kinds
    assert "model" not in first_produced_kinds

    second_consumed_kinds = {
        ref.artifact_kind for ref in second_result.run_manifest.consumed_artifacts
    }
    assert "prediction" in second_consumed_kinds
    assert "model" not in second_consumed_kinds

    prediction_ref = next(
        ref
        for ref in first_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "prediction"
    )
    prediction_manifest = read_manifest(
        tmp_path / prediction_ref.canonical_path / "manifest.json"
    )
    assert isinstance(prediction_manifest, PredictionArtifactManifest)
    assert prediction_manifest.source_model_artifact_id is None
    assert prediction_manifest.training_provenance["final_refit_enabled"] is False
    assert prediction_manifest.preprocessing_provenance_kind == "oof_unified_v1"
    assert prediction_manifest.partition_safety_by_split["train"] == "oof_safe"
    assert prediction_manifest.oof_fold_preprocessing_states
    assert prediction_manifest.heldout_safe_preprocessing_state is not None


@pytest.mark.parametrize(
    ("wrapper_block", "wrapper_name"),
    [
        ("calibration:\n  method: isotonic\n", "calibration"),
        ("conformal:\n  method: cv_plus\n", "conformal"),
    ],
)
def test_pipeline_execution_rejects_unsupported_run_five_model_wrappers(
    tmp_path: Path,
    wrapper_block: str,
    wrapper_name: str,
) -> None:
    """Only genuinely wired wrapper variants should pass preflight in Run 5."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)

    model_path = fixture.ml_lab_root / "specs" / "models" / "lgbm_buy_v1.yaml"
    model_path.write_text(
        model_path.read_text(encoding="utf-8") + wrapper_block,
        encoding="utf-8",
    )

    single_stage_pipeline = fixture.single_stage_pipeline_path
    single_stage_pipeline.write_text(
        single_stage_pipeline.read_text(encoding="utf-8").replace(
            "    training_policy:\n      mode: full_fit",
            "    training_policy:\n      mode: oof_kfold\n      n_splits: 2\n      group_key: pool_address\n      final_refit: true",
        ),
        encoding="utf-8",
    )

    with pytest.raises(PipelinePreflightError, match=f"{wrapper_name}"):
        execute_pipeline_spec(
            fixture.single_stage_pipeline_path,
            spec_root=fixture.ml_lab_root / "specs",
            ml_lab_root=fixture.ml_lab_root,
            repo_root=tmp_path,
        )

    assert _artifact_manifest_count(fixture.ml_lab_root, "models") == 0
    assert _artifact_manifest_count(fixture.ml_lab_root, "predictions") == 0
    assert _artifact_manifest_count(fixture.ml_lab_root, "decisions") == 0
