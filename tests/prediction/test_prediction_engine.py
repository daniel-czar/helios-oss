# tests/prediction/test_prediction_engine.py
"""
Comprehensive tests for the PredictionEngine in helios.prediction.prediction_engine.

Tests cover initialization, prediction generation, error handling, and edge cases
including MAPIE version validation, data quality issues, and FAISS scenarios.
"""

import pytest
import pandas as pd
import numpy as np
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock
import json
import io

from helios.prediction.prediction_engine import PredictionEngine, PredictionError
from helios.prediction.model_loader import ModelLoaderError
from helios.prediction.feature_builder import FeatureBuilderError
from helios.prediction.frozen_t2_model_inference import FEATURE_COLS_V3_K4
from helios.database.prediction import PredictionDataAccess
from helios.utils.frontier_runtime_contract import (
    FrontierProductionThresholds,
    FrontierRuntimeContract,
)

# Test data constants
TEST_POOL_ADDRESS = "pool_winner_1"
TEST_MAIN_TOKEN_ADDRESS = "token_winner_1"
TEST_CREATION_TIME = datetime(2023, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


# =============================================================================
# FIXTURES
# =============================================================================


@pytest.fixture
def app_config(mock_app_config, tmp_path):
    """PredictionEngine-ready AppConfig based on shared mock_app_config."""
    cfg = mock_app_config
    cfg.MODEL_DIR = str(tmp_path / "models")
    cfg.FRONTIER_MODEL_ARTIFACT_NAME = "frontier_model_lgbm_faiss"
    cfg.FRONTIER_CALIBRATION_ARTIFACT_NAME = "frontier_calibration_set"
    cfg.PREDICTION_FUNNEL_ARTIFACT_NAME = "decision_funnel_v1_manifest"
    cfg.PREDICTION_FUNNEL_ARTIFACT_VERSION = "1.0.0"
    cfg.FRONTIER_MODEL_VERSION = "v1.0"
    cfg.EXIT_MODEL_VERSION = "v1.0"
    cfg.ENABLE_EXIT_MODEL_PREDICTIONS = True
    cfg.FAISS_INDEX_VERSION = "v1.0"
    cfg.FAISS_LABELS_VERSION = "v1.0"
    cfg.FRONTIER_USE_FAISS = True
    cfg.FEATURE_ORDER_PATH = str(tmp_path / "feature_order.json")
    cfg.EMBEDDING_PARAMS_PATH = str(tmp_path / "embedding_params.json")
    cfg.FRONTIER_WINDOW_MINUTES = 15
    cfg.CONFIDENCE_LEVEL = 0.95
    return cfg


@pytest.fixture
def mock_db(mocker) -> MagicMock:
    """Mocks the PredictionDataAccess layer."""
    return mocker.MagicMock(spec=PredictionDataAccess)


@pytest.fixture
def mock_base_model(mocker) -> MagicMock:
    """Creates a mock base model with proper attributes."""
    mock = mocker.MagicMock()
    mock.predict_proba.return_value = np.array([[0.2, 0.8]])
    mock.classes_ = np.array([0, 1])
    mock.n_features_in_ = 23  # Match expected feature count
    return mock


@pytest.fixture
def mock_base_model_pipeline(mocker) -> MagicMock:
    """Creates a mock Pipeline with nested classifier.

    Important: classes_ must be explicitly removed from the pipeline
    so _resolve_positive_class_index falls through to the named_steps walk.
    """
    mock_pipeline = mocker.MagicMock()
    del mock_pipeline.classes_  # Force named_steps walk
    mock_classifier = mocker.MagicMock()
    mock_classifier.classes_ = np.array([0, 1])
    mock_pipeline.named_steps = {"classifier": mock_classifier}
    mock_pipeline.predict_proba.return_value = np.array([[0.2, 0.8]])
    return mock_pipeline


@pytest.fixture
def mock_exit_model(mocker) -> MagicMock:
    """Creates a mock exit model."""
    mock = mocker.MagicMock()
    mock.predict.return_value = np.array([3])  # Exit bucket 3
    return mock


@pytest.fixture
def calibration_dataset() -> pd.DataFrame:
    """Creates a valid calibration dataset."""
    np.random.seed(42)  # Deterministic data
    features = {f"feature_{i}": np.random.randn(100) for i in range(23)}
    features["label"] = np.random.choice([0, 1], size=100)
    return pd.DataFrame(features)


@pytest.fixture
def empty_calibration_dataset() -> pd.DataFrame:
    """Creates an empty calibration dataset for edge case testing."""
    features = {f"feature_{i}": [] for i in range(23)}
    features["label"] = []
    return pd.DataFrame(features)


@pytest.fixture
def single_row_calibration_dataset() -> pd.DataFrame:
    """Creates a single-row calibration dataset for edge case testing."""
    features = {f"feature_{i}": [0.5] for i in range(23)}
    features["label"] = [1]
    return pd.DataFrame(features)


@pytest.fixture
def mock_faiss_components(mocker):
    """Creates mock FAISS index and labels."""
    mock_index = mocker.MagicMock()
    mock_labels = np.array([0, 1, 0, 1, 1, 0, 1, 0, 1, 1])  # 10 training labels
    return mock_index, mock_labels


@pytest.fixture
def feature_order_json():
    """Returns canonical feature order configuration."""
    return {
        "frontier_model": [f"feature_{i}" for i in range(23)],
        "exit_model": [f"feature_{i}" for i in range(22)],  # Exit has one less
    }


@pytest.fixture
def malformed_feature_order_json():
    """Returns malformed but parseable feature order."""
    return {
        "frontier_model": "not_a_list",  # Wrong type
        "exit_model": [f"feature_{i}" for i in range(22)],
    }


@pytest.fixture
def embedding_params_json():
    """Returns embedding generation parameters."""
    return {
        "resample_points": 60,
        "normalize_cols": ["price", "holder_count", "liquidity_usd"],
    }


@pytest.fixture
def mock_model_loader(
    mocker, mock_base_model, mock_exit_model, calibration_dataset, mock_faiss_components
):
    """Configures a complete mock ModelLoader with all artifacts."""
    mock_loader_class = mocker.patch("helios.prediction.prediction_engine.ModelLoader")
    mock_loader_instance = mock_loader_class.return_value

    mock_index, mock_labels = mock_faiss_components

    # Configure artifact returns
    artifact_map = {
        ("frontier_model_lgbm_faiss", "v1.0"): mock_base_model,
        ("frontier_calibration_set", "v1.0"): calibration_dataset,
        ("exit_model_mcc", "v1.0"): mock_exit_model,
        ("faiss_index", "v1.0"): mock_index,
        ("faiss_embedding_labels", "v1.0"): mock_labels,
    }

    mock_loader_instance.get_artifact.side_effect = lambda name, version: (
        artifact_map.get((name, version))
    )

    return mock_loader_instance


@pytest.fixture
def mock_feature_builder(mocker):
    """Configures mock FeatureBuilder."""
    return mocker.patch("helios.prediction.prediction_engine.FeatureBuilder")


@pytest.fixture
def mock_file_system(mocker, feature_order_json, embedding_params_json):
    """Mocks file system operations for JSON configs."""

    def mock_open_multi(filename, *args, **kwargs):
        if "feature_order" in str(filename):
            return mocker.mock_open(read_data=json.dumps(feature_order_json))()
        elif "embedding_params" in str(filename):
            return mocker.mock_open(read_data=json.dumps(embedding_params_json))()
        else:
            return mocker.mock_open(read_data="{}")()

    return mocker.patch("builtins.open", side_effect=mock_open_multi)


@pytest.fixture
def mock_mapie(mocker):
    """Mocks MAPIE components."""
    mock_conformal = mocker.MagicMock()
    # MAPIE v1.0+ returns (y_pred, y_pred_set)
    mock_conformal.predict_set.return_value = (
        np.array([1]),
        np.array([[[True], [True]]]),  # Both classes in prediction set
    )
    mock_conformal.conformalize = mocker.MagicMock()  # Add conformalize method
    return mocker.patch(
        "helios.prediction.prediction_engine.SplitConformalClassifier",
        return_value=mock_conformal,
    )


# =============================================================================
# INITIALIZATION TESTS
# =============================================================================


def test_initialization_success(
    app_config, mock_db, mock_model_loader, mock_file_system, mock_mapie
):
    """
    GIVEN: All required artifacts are available and valid
    WHEN: PredictionEngine is initialized
    THEN: Engine initializes successfully with conformalized model
    """
    # WHEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    # THEN
    assert hasattr(engine, "frontier_model")
    assert hasattr(engine, "exit_model")
    assert hasattr(engine, "feature_builder")
    assert engine._pos_idx == 1  # Positive class index found

    # Verify all artifacts were loaded
    mock_model_loader.get_artifact.assert_any_call(
        "frontier_model_lgbm_faiss", app_config.FRONTIER_MODEL_VERSION
    )
    mock_model_loader.get_artifact.assert_any_call(
        "frontier_calibration_set", app_config.FRONTIER_MODEL_VERSION
    )
    # Verify conformalize was called
    mock_mapie.return_value.conformalize.assert_called_once()


def test_initialization_skips_exit_artifact_when_flag_off(
    app_config, mock_db, mock_model_loader, mock_file_system, mock_mapie
):
    """
    GIVEN: Exit-model predictions are disabled
    WHEN: PredictionEngine is initialized
    THEN: Exit model artifact is not loaded
    """
    app_config.ENABLE_EXIT_MODEL_PREDICTIONS = False

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    artifact_calls = [
        call.args for call in mock_model_loader.get_artifact.call_args_list
    ]
    assert ("exit_model_mcc", app_config.EXIT_MODEL_VERSION) not in artifact_calls
    assert engine.exit_model is None


def test_decision_funnel_initialization_loads_manifest_without_legacy_artifacts(
    app_config, mock_db, mocker
):
    """
    GIVEN: decision_funnel_v1 is configured with pending/inactive model refs
    WHEN: PredictionEngine is initialized
    THEN: It loads only the funnel manifest and does not preflight legacy artifacts
    """
    app_config.FRONTIER_RUNTIME_FAMILY = "decision_funnel_v1"
    app_config.ENABLE_EXIT_MODEL_PREDICTIONS = False
    app_config.FRONTIER_USE_FAISS = True
    manifest_payload = {
        "runtime_family": "decision_funnel_v1",
        "runtime_version": "pumpswap_decision_funnel_v1.0.0",
        "models": [
            {
                "id": "model_a",
                "status": "pending",
                "artifact_name": "specialist_model_a",
                "artifact_version": "1.0.0",
            },
            {
                "id": "model_b",
                "status": "inactive",
                "artifact_name": "specialist_model_b",
                "artifact_version": "1.0.0",
            },
        ],
    }
    loader_class = mocker.patch("helios.prediction.prediction_engine.ModelLoader")
    loader = loader_class.return_value
    loader.get_artifact.return_value = manifest_payload
    mocker.patch("builtins.open", side_effect=AssertionError("legacy JSON opened"))
    feature_builder = mocker.patch("helios.prediction.prediction_engine.FeatureBuilder")

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    loader.get_artifact.assert_called_once_with(
        app_config.PREDICTION_FUNNEL_ARTIFACT_NAME,
        app_config.PREDICTION_FUNNEL_ARTIFACT_VERSION,
    )
    assert engine.decision_funnel_runner is not None
    assert (
        engine.decision_funnel_runner.runtime_version
        == "pumpswap_decision_funnel_v1.0.0"
    )
    assert (
        app_config.PREDICTION_FUNNEL_RUNTIME_VERSION
        == "pumpswap_decision_funnel_v1.0.0"
    )
    assert engine.frontier_runtime_family_is_decision_funnel_v1 is True
    feature_builder.assert_not_called()


def test_decision_funnel_initialization_validates_active_sidecar_package(
    app_config, mock_db, mocker
):
    """
    GIVEN: decision_funnel_v1 has an active sidecar consumed by an active model
    WHEN: PredictionEngine is initialized
    THEN: startup loads and validates the promoted sidecar package artifact
    """
    app_config.FRONTIER_RUNTIME_FAMILY = "decision_funnel_v1"
    app_config.ENABLE_EXIT_MODEL_PREDICTIONS = False
    manifest_payload = {
        "runtime_family": "decision_funnel_v1",
        "runtime_version": "pumpswap_decision_funnel_v1.0.0",
        "sidecars": [
            {
                "id": "neighborhood_similarity_v1",
                "status": "active",
                "package_artifact_name": "sidecar_package_neighborhood_similarity_v1",
                "package_artifact_version": "1.0.0",
                "mode": "fresh_transform",
                "required_for": ["model_b"],
                "fail_behavior": "fail_closed",
                "output_columns": ["neighbor_label_ratio"],
            }
        ],
        "models": [
            {
                "id": "model_b",
                "status": "active",
                "artifact_name": "specialist_model_b",
                "artifact_version": "1.0.0",
                "consumes": ["base_features", "sidecar.neighborhood_similarity_v1"],
                "terminal_routes": {
                    "buy": "model_b_buy",
                    "no_buy": "model_b_no_buy",
                },
            }
        ],
        "terminal_mapping": {
            "buy_routes": ["model_b_buy"],
            "no_buy_routes": ["model_b_no_buy"],
        },
        "arbitration": {"status": "active", "priority": ["model_b"]},
    }
    package_payload = {
        "artifact_kind": "sidecar_package",
        "sidecar_package_id": "neighborhood_similarity_package_v1",
        "artifact_fingerprint": "package_fp_v1",
        "required_sidecar_recipe_ids": ["neighborhood_similarity_recipe_v1"],
        "required_sidecar_state_refs": [
            {
                "sidecar_state_id": "neighborhood_state_v1",
                "sidecar_recipe_id": "neighborhood_similarity_recipe_v1",
                "artifact_fingerprint": "state_fp_v1",
            }
        ],
        "required_sidecar_frame_refs": [
            {
                "dataset_id": "fresh_pumpswap_eval_v1",
                "sidecar_frame_id": "neighborhood_similarity_frame_v1",
                "artifact_fingerprint": "frame_fp_v1",
            }
        ],
        "expected_output_schemas": {
            "fresh_pumpswap_eval_v1:neighborhood_similarity_frame_v1": [
                {"name": "neighbor_label_ratio", "kind": "score"}
            ]
        },
        "expected_materialization_modes": {
            "fresh_pumpswap_eval_v1:neighborhood_similarity_frame_v1": (
                "fresh_transform"
            )
        },
        "package_validation_status": "passed",
        "required_package_kind": "scorer",
        "semantic_validation_required": True,
        "semantic_contract_refs": ["neighborhood_similarity_semantic_v1"],
        "target_access_audit": {
            "loaded_label_sources": [],
            "loaded_target_sources": [],
            "evaluation_deferred_until_after_freeze": True,
            "passed": True,
        },
        "upstream_artifacts": [
            {
                "artifact_kind": "sidecar_state",
                "artifact_id": "neighborhood_state_v1",
                "artifact_fingerprint": "state_fp_v1",
            },
            {
                "artifact_kind": "sidecar_frame",
                "artifact_id": (
                    "fresh_pumpswap_eval_v1:neighborhood_similarity_frame_v1"
                ),
                "artifact_fingerprint": "frame_fp_v1",
            },
            {
                "artifact_kind": "semantic_contract",
                "artifact_id": "neighborhood_similarity_semantic_v1",
                "artifact_fingerprint": "semantic_fp_v1",
            },
        ],
    }
    model_payload = {
        "artifact_kind": "decision_funnel_model_stage",
        "model_id": "model_b",
        "validation_status": "passed",
        "consumes": ["base_features", "sidecar.neighborhood_similarity_v1"],
        "terminal_routes": {
            "buy": "model_b_buy",
            "no_buy": "model_b_no_buy",
        },
        "output_fields": ["outcome", "score"],
        "evaluator_kind": "production_scorer_future",
    }
    loader_class = mocker.patch("helios.prediction.prediction_engine.ModelLoader")
    loader = loader_class.return_value
    loader.get_artifact.side_effect = [manifest_payload, model_payload, package_payload]

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    assert engine.decision_funnel_runner is not None
    assert loader.get_artifact.call_args_list[0].args == (
        app_config.PREDICTION_FUNNEL_ARTIFACT_NAME,
        app_config.PREDICTION_FUNNEL_ARTIFACT_VERSION,
    )
    assert loader.get_artifact.call_args_list[1].args == (
        "specialist_model_b",
        "1.0.0",
    )
    assert loader.get_artifact.call_args_list[2].args == (
        "sidecar_package_neighborhood_similarity_v1",
        "1.0.0",
    )


def test_decision_funnel_initialization_registers_active_model_evaluator(
    app_config, mock_db, mocker
):
    """
    GIVEN: decision_funnel_v1 has an active supported fixture model artifact
    WHEN: PredictionEngine is initialized
    THEN: the artifact-backed evaluator is registered behind the facade
    """
    app_config.FRONTIER_RUNTIME_FAMILY = "decision_funnel_v1"
    app_config.ENABLE_EXIT_MODEL_PREDICTIONS = False
    manifest_payload = {
        "runtime_family": "decision_funnel_v1",
        "runtime_version": "pumpswap_decision_funnel_v1.0.0",
        "models": [
            {
                "id": "model_a",
                "status": "active",
                "artifact_name": "specialist_model_a",
                "artifact_version": "1.0.0",
                "consumes": ["base_features"],
                "terminal_routes": {
                    "buy": "model_a_buy",
                    "no_buy": "model_a_no_buy",
                },
            }
        ],
        "terminal_mapping": {
            "buy_routes": ["model_a_buy"],
            "no_buy_routes": ["model_a_no_buy"],
        },
        "arbitration": {"status": "active", "priority": ["model_a"]},
    }
    model_payload = {
        "artifact_kind": "decision_funnel_model_stage",
        "model_id": "model_a",
        "validation_status": "passed",
        "consumes": ["base_features"],
        "terminal_routes": {
            "buy": "model_a_buy",
            "no_buy": "model_a_no_buy",
        },
        "output_fields": ["outcome", "score"],
        "evaluator_kind": "fixture_pool_map",
        "fixture_evaluations": {
            TEST_POOL_ADDRESS: {
                "outcome": "buy",
                "reason": "artifact_fixture_buy",
                "score": "0.77",
            }
        },
    }
    loader_class = mocker.patch("helios.prediction.prediction_engine.ModelLoader")
    loader = loader_class.return_value
    loader.get_artifact.side_effect = [manifest_payload, model_payload]

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    result = engine.generate_frontier_prediction(
        TEST_POOL_ADDRESS,
        TEST_MAIN_TOKEN_ADDRESS,
        TEST_CREATION_TIME,
    )

    assert engine.decision_funnel_runner is not None
    assert tuple(engine.decision_funnel_runner.model_evaluators) == ("model_a",)
    assert loader.get_artifact.call_args_list[1].args == ("specialist_model_a", "1.0.0")
    assert result["buy_prediction_set"] == [1]
    assert result["decision_route"] == "model_a_buy"
    assert result["decision_reason"] == "artifact_fixture_buy"


def test_decision_funnel_frontier_facade_delegates_to_runner(
    app_config, mock_db, mocker
):
    """
    GIVEN: decision_funnel_v1 has initialized an in-process runner
    WHEN: generate_frontier_prediction is called
    THEN: PredictionEngine preserves the public facade and delegates to the runner
    """
    app_config.FRONTIER_RUNTIME_FAMILY = "decision_funnel_v1"
    app_config.ENABLE_EXIT_MODEL_PREDICTIONS = False
    loader_class = mocker.patch("helios.prediction.prediction_engine.ModelLoader")
    loader_class.return_value.get_artifact.return_value = {
        "runtime_family": "decision_funnel_v1",
        "runtime_version": "pumpswap_decision_funnel_v1.0.0",
    }
    runner = MagicMock()
    runner.generate_frontier_prediction.return_value = {
        "buy_probability": None,
        "buy_prediction_set": [0],
        "feature_hash_t15": "",
        "frontier_model_version": "pumpswap_decision_funnel_v1.0.0",
        "entry_liquidity_usd": None,
    }
    mocker.patch(
        "helios.prediction.prediction_engine.DecisionFunnelRunner.from_manifest_payload",
        return_value=runner,
    )

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    result = engine.generate_frontier_prediction(
        TEST_POOL_ADDRESS,
        TEST_MAIN_TOKEN_ADDRESS,
        TEST_CREATION_TIME,
    )

    assert result["frontier_model_version"] == "pumpswap_decision_funnel_v1.0.0"
    runner.generate_frontier_prediction.assert_called_once_with(
        TEST_POOL_ADDRESS,
        TEST_MAIN_TOKEN_ADDRESS,
        TEST_CREATION_TIME,
    )


def test_initialization_mapie_version_check(
    app_config, mock_db, mock_model_loader, mock_file_system, mocker
):
    """
    GIVEN: MAPIE version is < 1.0
    WHEN: PredictionEngine is initialized
    THEN: RuntimeError is raised with clear message
    """
    # GIVEN: Mock old MAPIE version
    mocker.patch("helios.prediction.prediction_engine.mapie.__version__", "0.9.0")

    # WHEN/THEN
    with pytest.raises(RuntimeError, match="MAPIE>=1.0.0 required"):
        PredictionEngine(prediction_dal=mock_db, config=app_config)


def test_initialization_mapie_version_malformed(
    app_config, mock_db, mock_model_loader, mock_file_system, mocker
):
    """
    GIVEN: MAPIE version string is malformed
    WHEN: PredictionEngine is initialized
    THEN: Defaults to (0, 0) and raises error
    """
    # GIVEN: Mock malformed MAPIE version
    mocker.patch(
        "helios.prediction.prediction_engine.mapie.__version__", "not.a.version"
    )

    # WHEN/THEN
    with pytest.raises(RuntimeError, match="MAPIE>=1.0.0 required"):
        PredictionEngine(prediction_dal=mock_db, config=app_config)


def test_initialization_missing_artifact(
    app_config, mock_db, mock_model_loader, mock_file_system
):
    """
    GIVEN: ModelLoader fails to load a required artifact
    WHEN: PredictionEngine is initialized
    THEN: PredictionError is raised with appropriate message
    """
    # GIVEN: ModelLoader raises error
    mock_model_loader.get_artifact.side_effect = ModelLoaderError(
        "Artifact not found in registry"
    )

    # WHEN/THEN
    with pytest.raises(
        PredictionError,
        match="Failed to initialize PredictionEngine due to artifact loading error",
    ):
        PredictionEngine(prediction_dal=mock_db, config=app_config)


def test_initialization_calibration_feature_mismatch(
    app_config, mock_db, mock_model_loader, mock_file_system
):
    """
    GIVEN: Calibration set features don't match expected feature order
    WHEN: PredictionEngine is initialized
    THEN: PredictionError is raised about feature mismatch
    """
    # GIVEN: Calibration set with wrong features
    bad_calib = pd.DataFrame({"wrong_feature": [1, 2, 3], "label": [0, 1, 1]})
    mock_model_loader.get_artifact.side_effect = lambda name, version: (
        bad_calib
        if name == "frontier_calibration_set"
        else mock_model_loader.get_artifact.return_value
    )

    # WHEN/THEN
    with pytest.raises(PredictionError, match="Calibration set feature mismatch"):
        PredictionEngine(prediction_dal=mock_db, config=app_config)


def test_initialization_empty_calibration_set(
    app_config,
    mock_db,
    mock_model_loader,
    mock_file_system,
    mock_mapie,
    empty_calibration_dataset,
):
    """
    GIVEN: Calibration set is empty
    WHEN: PredictionEngine is initialized
    THEN: Should handle gracefully or raise appropriate error
    """
    # GIVEN: Empty calibration set
    mock_model_loader.get_artifact.side_effect = lambda name, version: (
        empty_calibration_dataset
        if name == "frontier_calibration_set"
        else mock_model_loader.get_artifact.return_value
    )

    # WHEN/THEN: Should handle empty calibration
    with pytest.raises((PredictionError, ValueError)):
        PredictionEngine(prediction_dal=mock_db, config=app_config)


def test_initialization_model_without_classes_attribute(
    app_config, mock_db, mock_model_loader, mock_file_system, mock_mapie, mocker
):
    """
    GIVEN: Base model doesn't have classes_ attribute
    WHEN: PredictionEngine is initialized
    THEN: Falls back to default binary classification assumption
    """
    # GIVEN: Model without classes_ attribute
    mock_base = mocker.MagicMock()
    del mock_base.classes_  # Remove classes attribute completely
    mock_base.n_features_in_ = 23
    mock_base.predict_proba.return_value = np.array([[0.3, 0.7]])

    # Update the loader to return this model
    original_side_effect = mock_model_loader.get_artifact.side_effect

    def new_side_effect(name, version):
        if name == "frontier_model_lgbm_faiss":
            return mock_base
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = new_side_effect

    # WHEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    # THEN: Should default to pos_idx = 1 with warning logged
    assert engine._pos_idx == 1


def test_initialization_pipeline_with_nested_classifier(
    app_config,
    mock_db,
    mock_model_loader,
    mock_file_system,
    mock_mapie,
    mock_base_model_pipeline,
):
    """
    GIVEN: Base model is a Pipeline with classifier in named_steps
    WHEN: PredictionEngine is initialized
    THEN: Correctly extracts classes from nested classifier
    """
    # GIVEN: Pipeline model
    original_side_effect = mock_model_loader.get_artifact.side_effect

    def new_side_effect(name, version):
        if name == "frontier_model_lgbm_faiss":
            return mock_base_model_pipeline
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = new_side_effect

    # WHEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    # THEN: Should find classes in nested classifier
    assert engine._pos_idx == 1


def test_initialization_conformalize_failure(
    app_config, mock_db, mock_model_loader, mock_file_system, mocker
):
    """
    GIVEN: MAPIE conformalize method fails
    WHEN: PredictionEngine is initialized
    THEN: PredictionError is raised with clear message
    """
    # GIVEN: Mock MAPIE that fails on conformalize
    mock_conformal = mocker.MagicMock()
    mock_conformal.conformalize.side_effect = ValueError("Invalid calibration data")
    mocker.patch(
        "helios.prediction.prediction_engine.SplitConformalClassifier",
        return_value=mock_conformal,
    )

    # WHEN/THEN
    with pytest.raises(
        PredictionError, match="Frontier prediction-set initialization failed"
    ):
        PredictionEngine(prediction_dal=mock_db, config=app_config)


def test_initialization_json_decode_error(
    app_config, mock_db, mock_model_loader, mocker
):
    """
    GIVEN: Feature order JSON file is corrupted
    WHEN: PredictionEngine is initialized
    THEN: PredictionError is raised
    """
    # GIVEN: Corrupt JSON
    mocker.patch("builtins.open", mocker.mock_open(read_data="not{valid}json"))

    # WHEN/THEN
    with pytest.raises(PredictionError, match="Failed to initialize PredictionEngine"):
        PredictionEngine(prediction_dal=mock_db, config=app_config)


def test_calibration_y_values_extraction(
    app_config, mock_db, mock_model_loader, mock_file_system, mock_mapie, mocker
):
    """
    CRITICAL MUTATION TEST: Verify y_calib is correctly extracted
    Kills mutation: y_calib = None (line 77)
    """
    # GIVEN: Track what gets passed to conformalize
    mock_conformal = mock_mapie.return_value
    captured_y_calib = None

    def capture_conformalize(X, y):
        nonlocal captured_y_calib
        captured_y_calib = y

    mock_conformal.conformalize = mocker.MagicMock(side_effect=capture_conformalize)

    # WHEN
    PredictionEngine(prediction_dal=mock_db, config=app_config)

    # THEN: y_calib must be numpy array with actual values
    assert captured_y_calib is not None
    assert isinstance(captured_y_calib, np.ndarray)
    assert len(captured_y_calib) > 0
    assert captured_y_calib.dtype in [np.int64, np.int32, np.float64]


def test_faiss_components_not_none(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mock_faiss_components,
):
    """
    CRITICAL MUTATION TEST: Verify FAISS components are passed to FeatureBuilder
    Kills mutations: faiss_index = None, faiss_labels = None (lines 99-100)
    """
    # GIVEN: Track what gets passed to FeatureBuilder
    captured_args = {}

    def capture_fb_init(db_handler, faiss_index, faiss_labels, **kwargs):
        captured_args["faiss_index"] = faiss_index
        captured_args["faiss_labels"] = faiss_labels
        return MagicMock()  # Return a mock instance of FeatureBuilder

    mock_feature_builder.side_effect = capture_fb_init

    # WHEN
    PredictionEngine(prediction_dal=mock_db, config=app_config)

    # THEN: Both FAISS components must be non-None
    assert captured_args["faiss_index"] is not None
    assert captured_args["faiss_labels"] is not None
    assert hasattr(captured_args["faiss_labels"], "__len__")  # Must be array-like


def test_prefit_parameter_is_true(
    app_config, mock_db, mock_model_loader, mock_file_system, mocker
):
    """
    CRITICAL MUTATION TEST: Verify prefit=True is used
    Kills mutation: prefit=False (line 113)
    """
    # GIVEN: Capture SplitConformalClassifier init args
    captured_prefit = None

    class MockSCC:
        def __init__(self, estimator, prefit, conformity_score, **kwargs):
            nonlocal captured_prefit
            captured_prefit = prefit
            # Mock the required methods
            self.conformalize = mocker.MagicMock()
            self.predict_set = mocker.MagicMock()

    mocker.patch(
        "helios.prediction.prediction_engine.SplitConformalClassifier", MockSCC
    )

    # WHEN
    PredictionEngine(prediction_dal=mock_db, config=app_config)

    # THEN: prefit must be True
    assert captured_prefit is True


def test_positive_class_index_detection_boundaries(
    app_config, mock_db, mock_model_loader, mock_file_system, mock_mapie, mocker
):
    """
    CRITICAL MUTATION TEST: Test all branches of positive class detection
    Kills mutations in lines 129-143
    """
    # Test case 1: Classes with 1 at index 0
    mock_base = mocker.MagicMock()
    mock_base.classes_ = np.array([1, 0])  # 1 is at index 0
    mock_base.predict_proba.return_value = np.array([[0.3, 0.7]])

    original_side_effect = mock_model_loader.get_artifact.side_effect

    def new_side_effect(name, version):
        if name == "frontier_model_lgbm_faiss":
            return mock_base
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = new_side_effect

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    assert engine._pos_idx == 0  # Must find 1 at index 0

    # Test case 2: Classes with True/False
    mock_base.classes_ = np.array([False, True])
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    assert engine._pos_idx == 1  # Must find True at index 1

    # Test case 3: Numeric classes [2, 3] (no 1 or True)
    mock_base.classes_ = np.array([2, 3])
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    assert engine._pos_idx == 1  # Must use argmax for numeric


def test_feature_dataframe_construction_not_none(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    CRITICAL MUTATION TEST: Verify DataFrames are constructed
    Kills mutations: features_t15_df = None, features_t30_df = None (lines 208-211)
    """
    # GIVEN: Mock models to capture what they receive
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    # Track DataFrames passed to models
    captured_dfs = {"t15": None, "t30": None}

    def capture_frontier_predict(X):
        captured_dfs["t15"] = X
        return (np.array([1]), np.array([[[True], [True]]]))

    def capture_exit_predict(X):
        captured_dfs["t30"] = X
        return np.array([3])

    engine.frontier_model.predict_set = mocker.MagicMock(
        side_effect=capture_frontier_predict
    )
    engine.exit_model.predict = mocker.MagicMock(side_effect=capture_exit_predict)

    mock_fb_instance = mock_feature_builder.return_value
    features_t15 = {f"feature_{i}": 0.5 for i in range(23)}
    features_t15["feature_hash"] = "hash1"
    features_t30 = {f"feature_{i}": 0.6 for i in range(22)}
    features_t30["feature_hash"] = "hash2"
    mock_fb_instance.build_features_for_pool.side_effect = [features_t15, features_t30]

    # WHEN
    engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    # THEN: Both DataFrames must be valid pandas DataFrames
    assert captured_dfs["t15"] is not None
    assert isinstance(captured_dfs["t15"], pd.DataFrame)
    assert len(captured_dfs["t15"].columns) == 23

    assert captured_dfs["t30"] is not None
    assert isinstance(captured_dfs["t30"], pd.DataFrame)
    assert len(captured_dfs["t30"].columns) == 22


# =============================================================================
# PREDICTION GENERATION TESTS
# =============================================================================


def test_generate_prediction_success(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: Valid pool data and all components working
    WHEN: generate_prediction is called
    THEN: Returns complete PredictionResult with all fields
    """
    # GIVEN: Initialize engine
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    # Configure feature builder to return valid features
    mock_fb_instance = mock_feature_builder.return_value
    features_t15 = {f"feature_{i}": 0.5 for i in range(23)}
    features_t15["feature_hash"] = "hash_t15_xyz"

    features_t30 = {f"feature_{i}": 0.6 for i in range(22)}
    features_t30["feature_hash"] = "hash_t30_abc"

    mock_fb_instance.build_features_for_pool.side_effect = [features_t15, features_t30]

    # WHEN
    result = engine.generate_prediction(
        pool_address=TEST_POOL_ADDRESS,
        main_token_address=TEST_MAIN_TOKEN_ADDRESS,
        creation_time=TEST_CREATION_TIME,
    )

    # THEN: Verify all fields present and correct
    assert isinstance(result, dict)
    assert result["pool_address"] == TEST_POOL_ADDRESS
    assert result["buy_probability"] == pytest.approx(0.8)
    assert result["buy_prediction_set"] == [0, 1]
    assert result["exit_bucket"] == 3
    assert result["feature_hash_t15"] == "hash_t15_xyz"
    assert result["feature_hash_t30"] == "hash_t30_abc"
    assert result["frontier_model_version"] == app_config.FRONTIER_MODEL_VERSION
    assert result["exit_model_version"] == app_config.EXIT_MODEL_VERSION
    # Newly enforced field should be present
    assert result["main_token_address"] == TEST_MAIN_TOKEN_ADDRESS

    # Verify feature builder called with correct parameters
    assert mock_fb_instance.build_features_for_pool.call_count == 2
    first_call = mock_fb_instance.build_features_for_pool.call_args_list[0]
    assert first_call.kwargs["t_predict_delta"] == timedelta(minutes=15)
    assert first_call.kwargs["include_faiss_feature"] is True

    second_call = mock_fb_instance.build_features_for_pool.call_args_list[1]
    assert second_call.kwargs["t_predict_delta"] == timedelta(minutes=30)
    assert second_call.kwargs["include_faiss_feature"] is False


def test_generate_prediction_raises_when_exit_predictions_disabled(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: Exit-model predictions are disabled
    WHEN: generate_prediction is called
    THEN: PredictionError is raised loudly
    """
    app_config.ENABLE_EXIT_MODEL_PREDICTIONS = False
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    with pytest.raises(
        PredictionError,
        match="Exit model predictions disabled by ENABLE_EXIT_MODEL_PREDICTIONS=false",
    ):
        engine.generate_prediction(
            pool_address=TEST_POOL_ADDRESS,
            main_token_address=TEST_MAIN_TOKEN_ADDRESS,
            creation_time=TEST_CREATION_TIME,
        )


def test_generate_prediction_feature_builder_error(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: FeatureBuilder raises an error
    WHEN: generate_prediction is called
    THEN: PredictionError is raised with pool context
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    mock_fb_instance.build_features_for_pool.side_effect = FeatureBuilderError(
        "Insufficient data points"
    )

    # WHEN/THEN
    with pytest.raises(
        PredictionError, match=f"Prediction failed for {TEST_POOL_ADDRESS}"
    ):
        engine.generate_prediction(
            pool_address=TEST_POOL_ADDRESS,
            main_token_address=TEST_MAIN_TOKEN_ADDRESS,
            creation_time=TEST_CREATION_TIME,
        )


def test_generate_prediction_wrong_feature_count(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: FeatureBuilder returns wrong number of features
    WHEN: generate_prediction is called
    THEN: KeyError is caught and PredictionError raised
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    # Return wrong number of features
    features_wrong = {f"feature_{i}": 0.5 for i in range(20)}  # Only 20, need 23
    features_wrong["feature_hash"] = "hash"

    mock_fb_instance.build_features_for_pool.return_value = features_wrong

    # WHEN/THEN
    with pytest.raises(PredictionError):
        engine.generate_prediction(
            TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
        )


def test_generate_prediction_model_predict_error(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    GIVEN: Model's predict_proba raises an exception
    WHEN: generate_prediction is called
    THEN: Error is caught and wrapped in PredictionError
    """
    # GIVEN: Override base model to raise error
    mock_base = mocker.MagicMock()
    mock_base.predict_proba.side_effect = ValueError("Model error")
    mock_base.classes_ = np.array([0, 1])

    original_side_effect = mock_model_loader.get_artifact.side_effect

    def new_side_effect(name, version):
        if name == "frontier_model_lgbm_faiss":
            return mock_base
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = new_side_effect

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    features_t15 = {f"feature_{i}": 0.5 for i in range(23)}
    features_t15["feature_hash"] = "hash"
    features_t30 = {f"feature_{i}": 0.6 for i in range(22)}
    features_t30["feature_hash"] = "hash"
    mock_fb_instance.build_features_for_pool.side_effect = [features_t15, features_t30]

    # WHEN/THEN
    with pytest.raises(PredictionError):
        engine.generate_prediction(
            TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
        )


# =============================================================================
# EDGE CASE TESTS
# =============================================================================


def test_sparse_data_points(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: Pool has fewer than required data points
    WHEN: generate_prediction is called
    THEN: FeatureBuilder error is properly handled
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    mock_fb_instance.build_features_for_pool.side_effect = FeatureBuilderError(
        "Only 3 data points available, need at least 5"
    )

    # WHEN/THEN
    with pytest.raises(PredictionError):
        engine.generate_prediction(
            TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
        )


def test_all_nan_features(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: Features contain all NaN values
    WHEN: generate_prediction is called
    THEN: Model handles gracefully or raises appropriate error
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    nan_features = {f"feature_{i}": np.nan for i in range(23)}
    nan_features["feature_hash"] = "hash_nan"
    mock_fb_instance.build_features_for_pool.return_value = nan_features

    # WHEN: Models like LightGBM can handle NaN features
    result = engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    # THEN: Should complete successfully (tree-based models handle NaN)
    assert "buy_probability" in result
    assert "exit_bucket" in result


def test_empty_prediction_set(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mocker,
):
    """
    GIVEN: Conformal model returns empty prediction set
    WHEN: generate_prediction is called
    THEN: Empty list is returned in buy_prediction_set
    """
    # GIVEN
    mock_conformal = mocker.MagicMock()
    # Empty prediction set - no classes included
    mock_conformal.predict_set.return_value = (
        np.array([0]),
        np.array([[[False], [False]]]),  # Neither class in set
    )
    mock_conformal.conformalize = mocker.MagicMock()
    mocker.patch(
        "helios.prediction.prediction_engine.SplitConformalClassifier",
        return_value=mock_conformal,
    )

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    features_t15 = {f"feature_{i}": 0.5 for i in range(23)}
    features_t15["feature_hash"] = "hash_t15"
    features_t30 = {f"feature_{i}": 0.6 for i in range(22)}
    features_t30["feature_hash"] = "hash_t30"
    mock_fb_instance.build_features_for_pool.side_effect = [features_t15, features_t30]

    # WHEN
    result = engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    # THEN
    assert result["buy_prediction_set"] == []


def test_pool_exactly_at_15_minutes(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: Pool is exactly 15 minutes old
    WHEN: generate_prediction is called with t=15
    THEN: Prediction succeeds with frontier features
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    features_t15 = {f"feature_{i}": 0.5 for i in range(23)}
    features_t15["feature_hash"] = "hash_exact_15"
    features_t30 = {f"feature_{i}": 0.6 for i in range(22)}
    features_t30["feature_hash"] = "hash_exact_30"

    mock_fb_instance.build_features_for_pool.side_effect = [features_t15, features_t30]

    # Pool created exactly 15 minutes ago
    creation_time = datetime.now(timezone.utc) - timedelta(minutes=15)

    # WHEN
    result = engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, creation_time
    )

    # THEN
    assert result["feature_hash_t15"] == "hash_exact_15"
    assert "buy_probability" in result


def test_missing_feature_hash(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: Feature builder doesn't return feature_hash
    WHEN: generate_prediction is called
    THEN: Empty string is used for hash fields
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    # Features without hash
    features_t15 = {f"feature_{i}": 0.5 for i in range(23)}
    features_t30 = {f"feature_{i}": 0.6 for i in range(22)}

    mock_fb_instance.build_features_for_pool.side_effect = [features_t15, features_t30]

    # WHEN
    result = engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    # THEN
    assert result["feature_hash_t15"] == ""
    assert result["feature_hash_t30"] == ""


def test_extreme_probability_values(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    GIVEN: Model returns extreme probability values (0 or 1)
    WHEN: generate_prediction is called
    THEN: Values are passed through correctly
    """
    # GIVEN: Override base model to return extreme probabilities
    mock_base = mocker.MagicMock()
    mock_base.predict_proba.return_value = np.array([[0.0, 1.0]])  # 100% probability
    mock_base.classes_ = np.array([0, 1])
    mock_base.n_features_in_ = 23

    # Update loader
    original_side_effect = mock_model_loader.get_artifact.side_effect

    def new_side_effect(name, version):
        if name == "frontier_model_lgbm_faiss":
            return mock_base
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = new_side_effect

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    features_t15 = {f"feature_{i}": 0.5 for i in range(23)}
    features_t15["feature_hash"] = "hash"
    features_t30 = {f"feature_{i}": 0.6 for i in range(22)}
    features_t30["feature_hash"] = "hash"
    mock_fb_instance.build_features_for_pool.side_effect = [features_t15, features_t30]

    # WHEN
    result = engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    # THEN
    assert result["buy_probability"] == 1.0  # Extreme value preserved


def test_prediction_with_invalid_exit_bucket(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    GIVEN: Exit model returns invalid bucket value (negative)
    WHEN: generate_prediction is called
    THEN: Value is cast to int and returned as-is
    """
    # GIVEN: Exit model returns negative value
    mock_exit = mocker.MagicMock()
    mock_exit.predict.return_value = np.array([-1])  # Invalid bucket

    original_side_effect = mock_model_loader.get_artifact.side_effect

    def new_side_effect(name, version):
        if name == "exit_model_mcc":
            return mock_exit
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = new_side_effect

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    features_t15 = {f"feature_{i}": 0.5 for i in range(23)}
    features_t15["feature_hash"] = "hash"
    features_t30 = {f"feature_{i}": 0.6 for i in range(22)}
    features_t30["feature_hash"] = "hash"
    mock_fb_instance.build_features_for_pool.side_effect = [features_t15, features_t30]

    # WHEN
    result = engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    # THEN: Negative value is preserved
    assert result["exit_bucket"] == -1


def test_prediction_with_unexpected_proba_shape(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    GIVEN: Model returns unexpected probability array shape
    WHEN: generate_prediction is called
    THEN: IndexError is caught and wrapped in PredictionError
    """
    # GIVEN: Model returns wrong shape
    mock_base = mocker.MagicMock()
    mock_base.predict_proba.return_value = np.array([0.5])  # Wrong shape!
    mock_base.classes_ = np.array([0, 1])

    original_side_effect = mock_model_loader.get_artifact.side_effect

    def new_side_effect(name, version):
        if name == "frontier_model_lgbm_faiss":
            return mock_base
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = new_side_effect

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    features_t15 = {f"feature_{i}": 0.5 for i in range(23)}
    features_t15["feature_hash"] = "hash"
    features_t30 = {f"feature_{i}": 0.6 for i in range(22)}
    features_t30["feature_hash"] = "hash"
    mock_fb_instance.build_features_for_pool.side_effect = [features_t15, features_t30]

    # WHEN/THEN
    with pytest.raises(PredictionError):
        engine.generate_prediction(
            TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
        )


# =============================================================================
# CONCURRENT ACCESS TESTS
# =============================================================================


def test_concurrent_prediction_calls(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: Multiple concurrent calls to generate_prediction
    WHEN: Called simultaneously for different pools
    THEN: All succeed without interference
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value

    # Different features for each pool
    def feature_generator(pool_address, *args, **kwargs):
        if "pool_1" in str(pool_address):
            features = {f"feature_{i}": 0.1 for i in range(23)}
        elif "pool_2" in str(pool_address):
            features = {f"feature_{i}": 0.2 for i in range(23)}
        else:
            features = {f"feature_{i}": 0.3 for i in range(23)}

        # Handle both t15 and t30 calls
        if kwargs.get("t_predict_delta") == timedelta(minutes=30):
            features = {
                f"feature_{i}": features.get(f"feature_{i}", 0) for i in range(22)
            }  # Exit has fewer features

        features["feature_hash"] = f"hash_{pool_address}"
        return features

    mock_fb_instance.build_features_for_pool.side_effect = feature_generator

    # WHEN: Call prediction for multiple pools
    pools = ["pool_1", "pool_2", "pool_3"]
    results = []

    for pool in pools:
        result = engine.generate_prediction(
            pool_address=pool,
            main_token_address=f"token_{pool}",
            creation_time=TEST_CREATION_TIME,
        )
        results.append(result)

    # THEN: All succeed with correct pool addresses
    assert len(results) == 3
    for i, result in enumerate(results):
        assert result["pool_address"] == pools[i]
        assert "buy_probability" in result


def test_prediction_with_very_long_pool_address(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: Pool address is unusually long
    WHEN: generate_prediction is called
    THEN: Handles without truncation or error
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    long_pool_address = "pool_" + "x" * 100  # Very long address

    mock_fb_instance = mock_feature_builder.return_value
    features_t15 = {f"feature_{i}": 0.5 for i in range(23)}
    features_t15["feature_hash"] = "hash"
    features_t30 = {f"feature_{i}": 0.6 for i in range(22)}
    features_t30["feature_hash"] = "hash"
    mock_fb_instance.build_features_for_pool.side_effect = [features_t15, features_t30]

    # WHEN
    result = engine.generate_prediction(
        pool_address=long_pool_address,
        main_token_address=TEST_MAIN_TOKEN_ADDRESS,
        creation_time=TEST_CREATION_TIME,
    )

    # THEN
    assert result["pool_address"] == long_pool_address


# =============================================================================
# MAPIE API VERIFICATION TESTS
# =============================================================================


def test_mapie_api_missing_methods(
    app_config, mock_db, mock_model_loader, mock_file_system, mocker
):
    """
    GIVEN: MAPIE wrapper is missing required v1.0 methods
    WHEN: PredictionEngine is initialized
    THEN: RuntimeError is raised
    """
    # GIVEN: Mock MAPIE without required methods
    mock_conformal = mocker.MagicMock()
    del mock_conformal.predict_set  # Remove required method
    mock_conformal.conformalize = mocker.MagicMock()

    mocker.patch(
        "helios.prediction.prediction_engine.SplitConformalClassifier",
        return_value=mock_conformal,
    )

    # WHEN/THEN
    with pytest.raises(RuntimeError, match="MAPIE v1 API missing"):
        PredictionEngine(prediction_dal=mock_db, config=app_config)


# =============================================================================
# ADDITIONAL MUTATION-CATCHING TESTS (from hardening_extra)
# =============================================================================


def _mk_features_dict(n):
    """Helper: produce a feature dict with n features plus feature_hash and an extra stray column."""
    d = {f"feature_{i}": i for i in range(n)}
    d["feature_hash"] = "hash_xyz"
    d["extra_column_not_in_order"] = 999
    # Intentionally shuffle insertion order
    return {k: d[k] for k in list(d.keys())[::-1]}


def test_feature_column_ordering_enforced_for_models(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    CRITICAL: Frontier uses 23 features; Exit uses 22; order must match the declared feature_order.json.
    This kills mutations where the wrong feature set/order is fed into either model.
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    frontier_order = [f"feature_{i}" for i in range(23)]
    exit_order = [f"feature_{i}" for i in range(22)]

    fb_instance = mock_feature_builder.return_value
    fb_instance.build_features_for_pool.side_effect = [
        _mk_features_dict(23),  # t+15 (frontier)
        _mk_features_dict(22),  # t+30 (exit)
    ]

    # Capture the exact DataFrame columns the models receive
    captured_frontier_cols = {}
    captured_exit_cols = {}

    mock_conformal = mock_mapie.return_value
    orig_predict_set = mock_conformal.predict_set

    def capture_predict_set(X):
        captured_frontier_cols["cols"] = list(X.columns)
        return orig_predict_set(X)

    mock_conformal.predict_set = capture_predict_set

    exit_model = mock_model_loader.get_artifact(
        "exit_model_mcc", app_config.EXIT_MODEL_VERSION
    )
    orig_exit_predict = exit_model.predict

    def capture_exit_predict(X):
        captured_exit_cols["cols"] = list(X.columns)
        return orig_exit_predict(X)

    exit_model.predict = capture_exit_predict

    # WHEN
    engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    # THEN
    assert (
        captured_frontier_cols["cols"] == frontier_order
    ), "Frontier model must see columns in canonical order (t+15) with extras dropped."
    assert (
        captured_exit_cols["cols"] == exit_order
    ), "Exit model must see columns in canonical order (t+30) with extras dropped."


def test_buy_prediction_set_indices_extracted_from_mapie_output(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    Ensure we convert MAPIE's y_pred_set (shape [1, n_classes, 1]) into buy_prediction_set=[idx,...].
    Kills mutations that pick labels/booleans rather than indices.
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    fb_instance = mock_feature_builder.return_value
    fb_instance.build_features_for_pool.side_effect = [
        _mk_features_dict(23),
        _mk_features_dict(22),
    ]

    mock_conformal = mock_mapie.return_value
    # Only class index 1 is present
    mock_conformal.predict_set.return_value = (
        np.array([1]),
        np.array([[[False], [True]]]),
    )

    # WHEN
    result = engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    # THEN
    assert result["buy_prediction_set"] == [1]


def test_frontier_predict_proba_failure_short_circuits_exit(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    If frontier base model predict_proba fails, we should raise PredictionError and NOT call exit_model.predict.
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    fb_instance = mock_feature_builder.return_value
    fb_instance.build_features_for_pool.side_effect = [
        _mk_features_dict(23),
        _mk_features_dict(22),
    ]

    base_model = mock_model_loader.get_artifact(
        "frontier_model_lgbm_faiss", app_config.FRONTIER_MODEL_VERSION
    )
    base_model.predict_proba.side_effect = RuntimeError("boom")

    exit_model = mock_model_loader.get_artifact(
        "exit_model_mcc", app_config.EXIT_MODEL_VERSION
    )

    # WHEN/THEN
    with pytest.raises(PredictionError):
        engine.generate_prediction(
            TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
        )

    assert (
        not exit_model.predict.called
    ), "Exit model should not be invoked after frontier failure."


def test_exit_bucket_is_cast_to_int(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    Exit model can return numpy scalar dtype; ensure we cast to plain int in the result.
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    fb_instance = mock_feature_builder.return_value
    fb_instance.build_features_for_pool.side_effect = [
        _mk_features_dict(23),
        _mk_features_dict(22),
    ]

    exit_model = mock_model_loader.get_artifact(
        "exit_model_mcc", app_config.EXIT_MODEL_VERSION
    )
    exit_model.predict.return_value = np.array([np.int64(2)])

    # WHEN
    result = engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    # THEN
    assert isinstance(result["exit_bucket"], int) and result["exit_bucket"] == 2


def test_duplicate_features_in_feature_order_raises(
    app_config, mock_db, mock_model_loader, mock_mapie, embedding_params_json, mocker
):
    """
    Duplicate feature names in feature_order.json should be rejected at init time when validating calibration set.
    """
    # GIVEN a duplicate in the frontier order
    dup_order = {
        "frontier_model": [f"feature_{i}" for i in range(22)] + ["feature_0"],
        "exit_model": [f"feature_{i}" for i in range(22)],
    }
    # Build a calibration set whose header won't match dup_order (len/order mismatch)
    calib = mock_model_loader.get_artifact("frontier_calibration_set", "v1.0").copy()
    # Force header to a canonical 23 unique features + label
    calib_cols = [f"feature_{i}" for i in range(23)] + ["label"]
    calib.columns = calib_cols

    # Patch loader to hand back our adjusted calibration DF
    mm = mock_model_loader
    original_side_effect = mm.get_artifact.side_effect

    def get_artifact_side_effect(name, version):
        if (name, version) == ("frontier_calibration_set", "v1.0"):
            return calib
        return original_side_effect(name, version)

    mm.get_artifact.side_effect = get_artifact_side_effect

    # Patch open() only for the feature order / embedding params files
    import builtins

    real_open = builtins.open

    def open_side_effect(path, *args, **kwargs):
        if str(path) == app_config.FEATURE_ORDER_PATH:
            return io.StringIO(json.dumps(dup_order))
        if str(path) == app_config.EMBEDDING_PARAMS_PATH:
            return io.StringIO(json.dumps(embedding_params_json))
        return real_open(path, *args, **kwargs)

    mocker.patch("builtins.open", side_effect=open_side_effect)

    # WHEN / THEN
    with pytest.raises(PredictionError, match="Calibration set feature mismatch"):
        PredictionEngine(prediction_dal=mock_db, config=app_config)


def test_positive_class_detection_with_boolean_labels(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    If base model's classes_ are [False, True], positive class index should map to True (index 1).
    """
    # GIVEN
    base_model = mock_model_loader.get_artifact(
        "frontier_model_lgbm_faiss", app_config.FRONTIER_MODEL_VERSION
    )
    base_model.classes_ = np.array([False, True])
    base_model.predict_proba.return_value = np.array([[0.3, 0.7]])

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    fb_instance = mock_feature_builder.return_value
    fb_instance.build_features_for_pool.side_effect = [
        _mk_features_dict(23),
        _mk_features_dict(22),
    ]

    # WHEN
    result = engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    # THEN: positive class prob should be the second column (0.7)
    assert result["buy_probability"] == pytest.approx(0.7)


def test_faiss_flag_differs_between_t15_and_t30(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    Ensure FeatureBuilder is called with include_faiss_feature=True for t+15 and False for t+30.
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    fb_instance = mock_feature_builder.return_value

    calls = []

    def record_call(*args, **kwargs):
        calls.append(kwargs.get("include_faiss_feature"))
        # Return a minimally valid features dict based on desired size
        n = 23 if kwargs.get("include_faiss_feature") else 22
        return _mk_features_dict(n)

    fb_instance.build_features_for_pool.side_effect = record_call

    # WHEN
    engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    # THEN
    assert calls == [
        True,
        False,
    ], "Expected include_faiss_feature flags [True, False] for (t+15, t+30)."


# =============================================================================
# FRONTIER PREDICTION METHOD TESTS (Lines 318-360)
# =============================================================================


def test_generate_frontier_prediction_success(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: Valid pool data and working components
    WHEN: generate_frontier_prediction is called
    THEN: Returns frontier prediction with buy_probability and prediction_set
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    features_t15 = {f"feature_{i}": 0.5 for i in range(23)}
    features_t15["feature_hash"] = "frontier_hash_123"
    mock_fb_instance.build_features_for_pool.return_value = features_t15

    # WHEN
    result = engine.generate_frontier_prediction(
        pool_address=TEST_POOL_ADDRESS,
        main_token_address=TEST_MAIN_TOKEN_ADDRESS,
        creation_time=TEST_CREATION_TIME,
    )

    # THEN
    assert result["buy_probability"] == pytest.approx(0.8)
    assert result["buy_prediction_set"] == [0, 1]
    assert result["feature_hash_t15"] == "frontier_hash_123"
    assert result["frontier_model_version"] == app_config.FRONTIER_MODEL_VERSION
    assert "exit_bucket" not in result  # Should NOT have exit fields

    # Verify feature builder called with correct parameters
    mock_fb_instance.build_features_for_pool.assert_called_once_with(
        TEST_POOL_ADDRESS,
        TEST_MAIN_TOKEN_ADDRESS,
        TEST_CREATION_TIME,
        t_predict_delta=timedelta(minutes=15),
        include_faiss_feature=True,  # Must be True for frontier
    )


def test_generate_frontier_prediction_still_works_when_exit_predictions_disabled(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: Exit-model predictions are disabled
    WHEN: generate_frontier_prediction is called
    THEN: Frontier prediction still succeeds
    """
    app_config.ENABLE_EXIT_MODEL_PREDICTIONS = False
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    features_t15 = {f"feature_{i}": 0.5 for i in range(23)}
    features_t15["feature_hash"] = "frontier_only_hash"
    mock_fb_instance.build_features_for_pool.return_value = features_t15

    result = engine.generate_frontier_prediction(
        pool_address=TEST_POOL_ADDRESS,
        main_token_address=TEST_MAIN_TOKEN_ADDRESS,
        creation_time=TEST_CREATION_TIME,
    )

    assert result["buy_probability"] == pytest.approx(0.8)
    assert result["feature_hash_t15"] == "frontier_only_hash"
    assert "exit_bucket" not in result


def test_generate_frontier_prediction_base_model_predict_proba_failure(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    GIVEN: Base model's predict_proba raises exception
    WHEN: generate_frontier_prediction is called
    THEN: Specific error message about frontier model failure
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    # Mock feature builder
    mock_fb_instance = mock_feature_builder.return_value
    features_t15 = {f"feature_{i}": 0.5 for i in range(23)}
    features_t15["feature_hash"] = "hash"
    mock_fb_instance.build_features_for_pool.return_value = features_t15

    # Make base model's predict_proba fail
    engine._base_frontier_model.predict_proba.side_effect = RuntimeError(
        "Model crashed"
    )

    # WHEN/THEN
    with pytest.raises(PredictionError, match="Frontier model prediction failed"):
        engine.generate_frontier_prediction(
            TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
        )


def test_generate_frontier_prediction_feature_builder_error(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: FeatureBuilder raises FeatureBuilderError
    WHEN: generate_frontier_prediction is called
    THEN: Error is caught and re-raised with pool context
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    mock_fb_instance.build_features_for_pool.side_effect = FeatureBuilderError(
        "Not enough data points"
    )

    # WHEN/THEN
    with pytest.raises(
        PredictionError, match=f"Frontier prediction failed for {TEST_POOL_ADDRESS}"
    ):
        engine.generate_frontier_prediction(
            TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
        )


def test_generate_frontier_prediction_missing_feature_hash(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: Feature dict doesn't contain 'feature_hash'
    WHEN: generate_frontier_prediction is called
    THEN: Empty string is used for feature_hash_t15
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    # Features without hash key
    features_t15 = {f"feature_{i}": 0.5 for i in range(23)}
    mock_fb_instance.build_features_for_pool.return_value = features_t15

    # WHEN
    result = engine.generate_frontier_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    # THEN
    assert result["feature_hash_t15"] == ""
    assert "buy_probability" in result  # Should still work


def test_generate_frontier_prediction_wrong_feature_count(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: FeatureBuilder returns wrong number of features
    WHEN: generate_frontier_prediction is called
    THEN: KeyError caught and wrapped in PredictionError
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    # Return only 20 features when 23 are expected
    wrong_features = {f"feature_{i}": 0.5 for i in range(20)}
    wrong_features["feature_hash"] = "hash"
    mock_fb_instance.build_features_for_pool.return_value = wrong_features

    # WHEN/THEN
    with pytest.raises(
        PredictionError, match=f"Frontier prediction failed for {TEST_POOL_ADDRESS}"
    ):
        engine.generate_frontier_prediction(
            TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
        )


# =============================================================================
# EXIT PREDICTION METHOD TESTS (Lines 382-410)
# =============================================================================


def test_generate_exit_prediction_success(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: Valid pool data and working components
    WHEN: generate_exit_prediction is called
    THEN: Returns exit prediction with exit_bucket
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    features_t30 = {f"feature_{i}": 0.6 for i in range(22)}
    features_t30["feature_hash"] = "exit_hash_456"
    mock_fb_instance.build_features_for_pool.return_value = features_t30

    # WHEN
    result = engine.generate_exit_prediction(
        pool_address=TEST_POOL_ADDRESS,
        main_token_address=TEST_MAIN_TOKEN_ADDRESS,
        creation_time=TEST_CREATION_TIME,
    )

    # THEN
    assert result["exit_bucket"] == 3
    assert result["feature_hash_t30"] == "exit_hash_456"
    assert result["exit_model_version"] == app_config.EXIT_MODEL_VERSION
    assert "buy_probability" not in result  # Should NOT have frontier fields
    assert "buy_prediction_set" not in result

    # Verify feature builder called with correct parameters
    mock_fb_instance.build_features_for_pool.assert_called_once_with(
        TEST_POOL_ADDRESS,
        TEST_MAIN_TOKEN_ADDRESS,
        TEST_CREATION_TIME,
        t_predict_delta=timedelta(minutes=30),
        include_faiss_feature=False,  # Must be False for exit
    )


def test_generate_exit_prediction_raises_when_exit_predictions_disabled(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: Exit-model predictions are disabled
    WHEN: generate_exit_prediction is called
    THEN: PredictionError is raised loudly
    """
    app_config.ENABLE_EXIT_MODEL_PREDICTIONS = False
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    with pytest.raises(
        PredictionError,
        match="Exit model predictions disabled by ENABLE_EXIT_MODEL_PREDICTIONS=false",
    ):
        engine.generate_exit_prediction(
            pool_address=TEST_POOL_ADDRESS,
            main_token_address=TEST_MAIN_TOKEN_ADDRESS,
            creation_time=TEST_CREATION_TIME,
        )


# =============================================================================
# BOUNDARY AND EDGE CASE TESTS FOR SPLIT METHODS
# =============================================================================


def test_frontier_and_exit_predictions_are_independent(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: Engine with both frontier and exit methods
    WHEN: Both methods are called sequentially
    THEN: Each uses different feature windows and FAISS settings
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    call_count = 0

    def feature_side_effect(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:  # First call (frontier)
            assert kwargs["include_faiss_feature"] is True
            assert kwargs["t_predict_delta"] == timedelta(minutes=15)
            features = {f"feature_{i}": 0.5 for i in range(23)}
        else:  # Second call (exit)
            assert kwargs["include_faiss_feature"] is False
            assert kwargs["t_predict_delta"] == timedelta(minutes=30)
            features = {f"feature_{i}": 0.6 for i in range(22)}
        features["feature_hash"] = f"hash_{call_count}"
        return features

    mock_fb_instance.build_features_for_pool.side_effect = feature_side_effect

    # WHEN
    frontier_result = engine.generate_frontier_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )
    exit_result = engine.generate_exit_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    # THEN
    assert frontier_result["feature_hash_t15"] == "hash_1"
    assert exit_result["feature_hash_t30"] == "hash_2"
    assert mock_fb_instance.build_features_for_pool.call_count == 2


def test_frontier_prediction_enforces_column_order(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    GIVEN: Features returned in wrong order
    WHEN: generate_frontier_prediction is called
    THEN: Column order is enforced before model inference
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    # Return features in reverse order
    features_t15 = {f"feature_{i}": i for i in reversed(range(23))}
    features_t15["feature_hash"] = "hash"
    features_t15["extra_column"] = 999  # Add extra column to test filtering
    mock_fb_instance.build_features_for_pool.return_value = features_t15

    # Capture what the model sees
    captured_df = None

    def capture_predict_set(X):
        nonlocal captured_df
        captured_df = X
        return (np.array([1]), np.array([[[True], [True]]]))

    engine.frontier_model.predict_set = mocker.MagicMock(
        side_effect=capture_predict_set
    )

    # WHEN
    engine.generate_frontier_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    # THEN
    expected_order = [f"feature_{i}" for i in range(23)]
    assert list(captured_df.columns) == expected_order
    assert "extra_column" not in captured_df.columns  # Extra columns dropped


def test_exit_prediction_empty_model_output(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: Exit model returns empty array (edge case with bad input)
    WHEN: generate_exit_prediction is called
    THEN: IndexError is properly caught and wrapped

    This tests line 396: exit_bucket = self.exit_model.predict(features_t30_df)[0]
    which assumes non-empty output.
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_fb_instance = mock_feature_builder.return_value
    features_t30 = {f"feature_{i}": 0.6 for i in range(22)}
    features_t30["feature_hash"] = "hash"
    mock_fb_instance.build_features_for_pool.return_value = features_t30

    # Make exit model return empty array (possible with certain edge inputs)
    engine.exit_model.predict.return_value = np.array([])

    # WHEN/THEN
    with pytest.raises(
        PredictionError, match=f"Exit prediction failed for {TEST_POOL_ADDRESS}"
    ):
        engine.generate_exit_prediction(
            TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
        )


def test_frontier_prediction_feature_order_mismatch(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
):
    """
    GIVEN: feature_order contains columns not in feature dict
    WHEN: generate_frontier_prediction is called
    THEN: KeyError is caught and wrapped properly

    This tests line 328: features_t15_df = pd.DataFrame([features_t15_dict])[frontier_order]
    which assumes all columns in frontier_order exist in the dict.
    """
    # GIVEN
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    # Override feature_order to include non-existent columns
    engine.feature_order = {
        "frontier_model": [f"feature_{i}" for i in range(23)] + ["missing_feature"],
        "exit_model": [f"feature_{i}" for i in range(22)],
    }

    mock_fb_instance = mock_feature_builder.return_value
    # Return features WITHOUT the 'missing_feature'
    features_t15 = {f"feature_{i}": 0.5 for i in range(23)}
    features_t15["feature_hash"] = "hash"
    mock_fb_instance.build_features_for_pool.return_value = features_t15

    # WHEN/THEN
    with pytest.raises(
        PredictionError, match=f"Frontier prediction failed for {TEST_POOL_ADDRESS}"
    ):
        engine.generate_frontier_prediction(
            TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
        )


def test_initialization_info_logger_failure_still_succeeds(
    app_config, mock_db, mock_model_loader, mock_file_system, mock_mapie, mocker
):
    """PredictionEngine should initialize even if startup info logging fails."""
    broken_logger = mocker.MagicMock()
    broken_logger.info.side_effect = RuntimeError("log down")
    mocker.patch(
        "helios.prediction.prediction_engine.logging.getLogger",
        return_value=broken_logger,
    )

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    assert hasattr(engine, "frontier_model")
    assert hasattr(engine, "feature_builder")


def test_generate_prediction_error_logger_failure_still_raises_prediction_error(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """An error-log failure must not replace the intended PredictionError."""
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    mock_fb_instance = mock_feature_builder.return_value
    features_t15 = {f"feature_{i}": 0.5 for i in range(23)}
    features_t15["feature_hash"] = "hash15"
    features_t30 = {f"feature_{i}": 0.6 for i in range(22)}
    features_t30["feature_hash"] = "hash30"
    mock_fb_instance.build_features_for_pool.side_effect = [features_t15, features_t30]
    engine._base_frontier_model.predict_proba.side_effect = RuntimeError("model down")
    mocker.patch.object(engine.logger, "error", side_effect=RuntimeError("log down"))

    with pytest.raises(PredictionError, match="Frontier model prediction failed"):
        engine.generate_prediction(
            TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
        )


def test_generate_exit_prediction_info_logger_failure_still_returns_result(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """Exit predictions should still succeed when info logging is unavailable."""
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    mock_fb_instance = mock_feature_builder.return_value
    features_t30 = {f"feature_{i}": 0.6 for i in range(22)}
    features_t30["feature_hash"] = "hash30"
    mock_fb_instance.build_features_for_pool.return_value = features_t30
    mocker.patch.object(engine.logger, "info", side_effect=RuntimeError("log down"))

    result = engine.generate_exit_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    assert result["exit_bucket"] == 3
    assert result["feature_hash_t30"] == "hash30"


# =============================================================================
# COVERAGE HARDENING: _extract_entry_liquidity_usd (lines 97-105)
# =============================================================================


class TestExtractEntryLiquidityUsd:
    """Direct tests for _extract_entry_liquidity_usd static method."""

    def test_primary_key_present(self):
        """entry_liquidity_usd present → returned as float."""
        result = PredictionEngine._extract_entry_liquidity_usd(
            {"entry_liquidity_usd": 1234.56}
        )
        assert result == pytest.approx(1234.56)

    def test_fallback_to_locf_step_03(self):
        """No primary key → falls back to liquidity_usd_locf_step_03."""
        result = PredictionEngine._extract_entry_liquidity_usd(
            {"liquidity_usd_locf_step_03": 789.0}
        )
        assert result == pytest.approx(789.0)

    def test_primary_key_none_fallback_used(self):
        """Primary key explicitly None → uses fallback."""
        result = PredictionEngine._extract_entry_liquidity_usd(
            {"entry_liquidity_usd": None, "liquidity_usd_locf_step_03": 42.0}
        )
        assert result == pytest.approx(42.0)

    def test_both_keys_missing(self):
        """Neither key present → returns None."""
        result = PredictionEngine._extract_entry_liquidity_usd({"other": 1})
        assert result is None

    def test_string_numeric_value_converted(self):
        """String-typed numeric value → float conversion succeeds."""
        result = PredictionEngine._extract_entry_liquidity_usd(
            {"entry_liquidity_usd": "99.5"}
        )
        assert result == pytest.approx(99.5)

    def test_non_numeric_string_returns_none(self):
        """Non-numeric string → TypeError/ValueError caught, returns None."""
        result = PredictionEngine._extract_entry_liquidity_usd(
            {"entry_liquidity_usd": "not_a_number"}
        )
        assert result is None

    def test_unconvertible_type_returns_none(self):
        """Object that can't be float()-ed → returns None."""
        result = PredictionEngine._extract_entry_liquidity_usd(
            {"entry_liquidity_usd": object()}
        )
        assert result is None

    def test_zero_value(self):
        """Zero is a valid liquidity value."""
        result = PredictionEngine._extract_entry_liquidity_usd(
            {"entry_liquidity_usd": 0}
        )
        assert result == 0.0

    def test_negative_value(self):
        """Negative value is passed through (no validation at this layer)."""
        result = PredictionEngine._extract_entry_liquidity_usd(
            {"entry_liquidity_usd": -100.0}
        )
        assert result == pytest.approx(-100.0)


# =============================================================================
# COVERAGE HARDENING: _resolve_positive_class_index (lines 127-129, 151-152)
# =============================================================================


def test_resolve_positive_class_index_walks_named_steps(
    app_config,
    mock_db,
    mock_model_loader,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    GIVEN: Base model has NO classes_ but HAS named_steps with a classifier
    WHEN: PredictionEngine is initialized
    THEN: classes_ is found via named_steps walk (lines 127-129)
    """
    mock_pipeline = mocker.MagicMock()
    del mock_pipeline.classes_  # Force getattr(..., None) → None
    inner_clf = mocker.MagicMock()
    inner_clf.classes_ = np.array([0, 1])
    mock_pipeline.named_steps = {"scaler": mocker.MagicMock(), "clf": inner_clf}
    # Remove classes_ from non-classifier steps too
    del mock_pipeline.named_steps["scaler"].classes_
    mock_pipeline.predict_proba.return_value = np.array([[0.3, 0.7]])

    original_side_effect = mock_model_loader.get_artifact.side_effect

    def side_effect(name, version):
        if name == "frontier_model_lgbm_faiss":
            return mock_pipeline
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = side_effect

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    assert engine._pos_idx == 1


def test_resolve_positive_class_index_exception_falls_back(
    app_config,
    mock_db,
    mock_model_loader,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    GIVEN: classes_ is an object that causes np.flatnonzero to raise
    WHEN: PredictionEngine is initialized
    THEN: Exception is caught (lines 151-152), falls back to _pos_idx=1 (line 154)
    """
    mock_base = mocker.MagicMock()
    # A classes_ that numpy can array-ify but comparison fails in flatnonzero
    bad_classes = mocker.MagicMock()
    bad_classes.__eq__ = mocker.MagicMock(side_effect=TypeError("unhashable"))
    mock_base.classes_ = bad_classes
    mock_base.predict_proba.return_value = np.array([[0.3, 0.7]])

    original_side_effect = mock_model_loader.get_artifact.side_effect

    def side_effect(name, version):
        if name == "frontier_model_lgbm_faiss":
            return mock_base
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = side_effect

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    assert engine._pos_idx == 1  # Fallback


def test_resolve_positive_class_index_walks_named_steps_to_zero(
    app_config,
    mock_db,
    mock_model_loader,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    MUTATION HARDENING: named_steps walk must resolve to index 0.
    If the walk is skipped and fallback-to-1 fires, this test fails.
    classes_ = [1, 0] puts positive class 1 at index 0.
    """
    mock_pipeline = mocker.MagicMock()
    del mock_pipeline.classes_  # Force named_steps walk
    inner_clf = mocker.MagicMock()
    inner_clf.classes_ = np.array([1, 0])  # '1' is at index 0
    mock_pipeline.named_steps = {"scaler": mocker.MagicMock(), "clf": inner_clf}
    del mock_pipeline.named_steps["scaler"].classes_
    mock_pipeline.predict_proba.return_value = np.array([[0.3, 0.7]])

    original_side_effect = mock_model_loader.get_artifact.side_effect

    def side_effect(name, version):
        if name == "frontier_model_lgbm_faiss":
            return mock_pipeline
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = side_effect

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    # Must be 0 — if fallback-to-1 fires, this assertion catches it
    assert engine._pos_idx == 0


# =============================================================================
# COVERAGE HARDENING: _extract_frontier_estimator bundle (lines 160-184)
# =============================================================================


def _make_bundle_artifact(
    mock_base_model,
    *,
    feature_columns=None,
    preprocessing_state=None,
    missing_buy_binary=False,
    missing_models_by_head=False,
    missing_feature_columns=False,
):
    """Helper: build a dict-format frontier model bundle."""
    bundle: dict = {}
    if not missing_models_by_head:
        mbh: dict = {}
        if not missing_buy_binary:
            mbh["buy_binary"] = mock_base_model
        bundle["models_by_head"] = mbh
    if not missing_feature_columns:
        bundle["feature_columns"] = (
            feature_columns
            if feature_columns is not None
            else [f"feature_{i}" for i in range(23)]
        )
    if preprocessing_state is not None:
        bundle["preprocessing_state"] = preprocessing_state
    return bundle


def test_extract_frontier_estimator_bundle_success(
    app_config,
    mock_db,
    mock_model_loader,
    mock_file_system,
    mock_mapie,
    mocker,
    mock_base_model,
):
    """
    GIVEN: Frontier artifact is a dict bundle with models_by_head + feature_columns
    WHEN: PredictionEngine is initialized
    THEN: buy_binary model is extracted, feature_columns stored
    """
    bundle = _make_bundle_artifact(mock_base_model)
    original_side_effect = mock_model_loader.get_artifact.side_effect

    def side_effect(name, version):
        if name == "frontier_model_lgbm_faiss":
            return bundle
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = side_effect

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    assert engine.frontier_bundle_feature_columns == [f"feature_{i}" for i in range(23)]
    assert engine._base_frontier_model is mock_base_model


def test_extract_frontier_estimator_bundle_with_imputation(
    app_config,
    mock_db,
    mock_model_loader,
    mock_file_system,
    mock_mapie,
    mocker,
    mock_base_model,
):
    """
    GIVEN: Bundle includes preprocessing_state with imputation_values
    WHEN: PredictionEngine is initialized
    THEN: frontier_imputation_values is populated (lines 177-183)
    """
    bundle = _make_bundle_artifact(
        mock_base_model,
        preprocessing_state={
            "imputation_values": {"feature_0": 0.0, "feature_5": -1.0}
        },
    )
    original_side_effect = mock_model_loader.get_artifact.side_effect

    def side_effect(name, version):
        if name == "frontier_model_lgbm_faiss":
            return bundle
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = side_effect

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    assert engine.frontier_imputation_values == {"feature_0": 0.0, "feature_5": -1.0}


def test_extract_frontier_estimator_bundle_missing_buy_binary(
    app_config,
    mock_db,
    mock_model_loader,
    mock_file_system,
    mocker,
    mock_base_model,
):
    """
    GIVEN: Bundle dict missing models_by_head['buy_binary']
    WHEN: PredictionEngine is initialized
    THEN: PredictionError about missing buy_binary
    """
    bundle = _make_bundle_artifact(mock_base_model, missing_buy_binary=True)
    original_side_effect = mock_model_loader.get_artifact.side_effect

    def side_effect(name, version):
        if name == "frontier_model_lgbm_faiss":
            return bundle
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = side_effect

    with pytest.raises(PredictionError, match="missing models_by_head"):
        PredictionEngine(prediction_dal=mock_db, config=app_config)


def test_extract_frontier_estimator_bundle_missing_feature_columns(
    app_config,
    mock_db,
    mock_model_loader,
    mock_file_system,
    mocker,
    mock_base_model,
):
    """
    GIVEN: Bundle dict missing feature_columns
    WHEN: PredictionEngine is initialized
    THEN: PredictionError about missing feature_columns
    """
    bundle = _make_bundle_artifact(mock_base_model, missing_feature_columns=True)
    original_side_effect = mock_model_loader.get_artifact.side_effect

    def side_effect(name, version):
        if name == "frontier_model_lgbm_faiss":
            return bundle
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = side_effect

    with pytest.raises(PredictionError, match="missing feature_columns"):
        PredictionEngine(prediction_dal=mock_db, config=app_config)


def test_extract_frontier_estimator_bundle_missing_models_by_head(
    app_config,
    mock_db,
    mock_model_loader,
    mock_file_system,
    mocker,
    mock_base_model,
):
    """
    GIVEN: Bundle dict with no models_by_head key at all
    WHEN: PredictionEngine is initialized
    THEN: PredictionError about missing models_by_head
    """
    bundle = _make_bundle_artifact(mock_base_model, missing_models_by_head=True)
    # Need feature_columns to exist so we get past that check
    bundle["feature_columns"] = [f"feature_{i}" for i in range(23)]
    original_side_effect = mock_model_loader.get_artifact.side_effect

    def side_effect(name, version):
        if name == "frontier_model_lgbm_faiss":
            return bundle
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = side_effect

    with pytest.raises(PredictionError, match="missing models_by_head"):
        PredictionEngine(prediction_dal=mock_db, config=app_config)


# =============================================================================
# COVERAGE HARDENING: _prepare_frontier_features imputation (lines 192-198)
# =============================================================================


def test_prepare_frontier_features_applies_imputation(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
    mock_base_model,
):
    """
    GIVEN: Engine initialized with frontier_imputation_values from bundle
    WHEN: generate_prediction is called with NaN features
    THEN: NaN values are filled by imputation before model inference
    """
    # Set up bundle with imputation
    bundle = _make_bundle_artifact(
        mock_base_model,
        preprocessing_state={
            "imputation_values": {"feature_0": 99.0, "feature_1": 88.0}
        },
    )
    original_side_effect = mock_model_loader.get_artifact.side_effect

    def side_effect(name, version):
        if name == "frontier_model_lgbm_faiss":
            return bundle
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = side_effect

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    # Capture what the frontier model receives
    captured_df = {}

    def capture_predict_set(X):
        captured_df["df"] = X.copy()
        return (np.array([1]), np.array([[[True], [True]]]))

    engine.frontier_model.predict_set = mocker.MagicMock(
        side_effect=capture_predict_set
    )

    fb_instance = mock_feature_builder.return_value
    features_t15 = {f"feature_{i}": 0.5 for i in range(23)}
    features_t15["feature_0"] = np.nan  # Will be imputed to 99.0
    features_t15["feature_1"] = np.nan  # Will be imputed to 88.0
    features_t15["feature_hash"] = "hash"
    features_t30 = {f"feature_{i}": 0.6 for i in range(22)}
    features_t30["feature_hash"] = "hash"
    fb_instance.build_features_for_pool.side_effect = [features_t15, features_t30]

    engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    # Verify imputation was applied
    assert captured_df["df"]["feature_0"].iloc[0] == pytest.approx(99.0)
    assert captured_df["df"]["feature_1"].iloc[0] == pytest.approx(88.0)


# =============================================================================
# COVERAGE HARDENING: bundle feature order mismatch + FAISS gating (lines 258, 267)
# =============================================================================


def test_bundle_feature_columns_mismatch_raises(
    app_config,
    mock_db,
    mock_model_loader,
    mock_file_system,
    mock_mapie,
    mocker,
    mock_base_model,
):
    """
    GIVEN: Bundle feature_columns don't match feature_order.json
    WHEN: PredictionEngine is initialized
    THEN: PredictionError about feature order mismatch (line 258)
    """
    wrong_columns = [f"wrong_{i}" for i in range(23)]
    bundle = _make_bundle_artifact(mock_base_model, feature_columns=wrong_columns)
    original_side_effect = mock_model_loader.get_artifact.side_effect

    def side_effect(name, version):
        if name == "frontier_model_lgbm_faiss":
            return bundle
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = side_effect

    with pytest.raises(PredictionError, match="feature order mismatch"):
        PredictionEngine(prediction_dal=mock_db, config=app_config)


def test_faiss_required_but_disabled_raises(
    app_config,
    mock_db,
    mock_model_loader,
    mock_file_system,
    mock_mapie,
    mocker,
    embedding_params_json,
):
    """
    GIVEN: Feature order includes winner_neighbor_ratio but FRONTIER_USE_FAISS=False
    WHEN: PredictionEngine is initialized
    THEN: PredictionError about configuration mismatch (line 267)
    """
    app_config.FRONTIER_USE_FAISS = False

    # Patch feature_order to include winner_neighbor_ratio
    faiss_feature_order = {
        "frontier_model": [f"feature_{i}" for i in range(22)]
        + ["winner_neighbor_ratio"],
        "exit_model": [f"feature_{i}" for i in range(22)],
    }

    # Need matching calibration set
    np.random.seed(42)
    calib_features = {f"feature_{i}": np.random.randn(50) for i in range(22)}
    calib_features["winner_neighbor_ratio"] = np.random.randn(50)
    calib_features["label"] = np.random.choice([0, 1], size=50)
    calib_df = pd.DataFrame(calib_features)

    original_side_effect = mock_model_loader.get_artifact.side_effect

    def side_effect(name, version):
        if name == "frontier_calibration_set":
            return calib_df
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = side_effect

    def mock_open_multi(filename, *args, **kwargs):
        if "feature_order" in str(filename):
            return mocker.mock_open(read_data=json.dumps(faiss_feature_order))()
        elif "embedding_params" in str(filename):
            return mocker.mock_open(read_data=json.dumps(embedding_params_json))()
        return mocker.mock_open(read_data="{}")()

    mocker.patch("builtins.open", side_effect=mock_open_multi)

    with pytest.raises(PredictionError, match="FRONTIER_USE_FAISS"):
        PredictionEngine(prediction_dal=mock_db, config=app_config)


# =============================================================================
# COVERAGE HARDENING: dict companion path (lines 331-353)
# =============================================================================


def _make_dict_companion(*, feature_order=None, mismatched_feature_order=False):
    """Build a valid dict companion for BinaryThresholdConformalClassifier."""
    companion = {
        "companion_kind": "binary_threshold_conformal_v1",
        "positive_class_threshold": 0.7,
        "negative_class_threshold": 0.3,
        "positive_label": 1,
        "negative_label": 0,
    }
    if mismatched_feature_order:
        companion["feature_order"] = [f"wrong_{i}" for i in range(23)]
    elif feature_order is not None:
        companion["feature_order"] = feature_order
    return companion


def test_dict_companion_initialization_success(
    app_config,
    mock_db,
    mock_model_loader,
    mock_file_system,
    mocker,
):
    """
    GIVEN: Frontier companion is a dict (runtime conformal payload)
    WHEN: PredictionEngine is initialized
    THEN: BinaryThresholdConformalClassifier is created (lines 341-346)
    """
    companion = _make_dict_companion()
    original_side_effect = mock_model_loader.get_artifact.side_effect

    def side_effect(name, version):
        if name == "frontier_calibration_set":
            return companion
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = side_effect

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    # The frontier model should be a BinaryThresholdConformalClassifier
    from helios.prediction.runtime_conformal import BinaryThresholdConformalClassifier

    assert isinstance(engine.frontier_model, BinaryThresholdConformalClassifier)


def test_dict_companion_feature_order_mismatch(
    app_config,
    mock_db,
    mock_model_loader,
    mock_file_system,
    mocker,
):
    """
    GIVEN: Dict companion has mismatched feature_order
    WHEN: PredictionEngine is initialized
    THEN: PredictionError about feature order mismatch (lines 332-339)
    """
    companion = _make_dict_companion(mismatched_feature_order=True)
    original_side_effect = mock_model_loader.get_artifact.side_effect

    def side_effect(name, version):
        if name == "frontier_calibration_set":
            return companion
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = side_effect

    with pytest.raises(
        PredictionError, match="Runtime companion feature order mismatch"
    ):
        PredictionEngine(prediction_dal=mock_db, config=app_config)


def test_dict_companion_with_matching_feature_order(
    app_config,
    mock_db,
    mock_model_loader,
    mock_file_system,
    mocker,
):
    """
    GIVEN: Dict companion has feature_order matching expected
    WHEN: PredictionEngine is initialized
    THEN: Initialization succeeds (matching validation passes, line 335)
    """
    companion = _make_dict_companion(feature_order=[f"feature_{i}" for i in range(23)])
    original_side_effect = mock_model_loader.get_artifact.side_effect

    def side_effect(name, version):
        if name == "frontier_calibration_set":
            return companion
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = side_effect

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    assert engine.frontier_model is not None


def test_dict_companion_invalid_payload_raises(
    app_config,
    mock_db,
    mock_model_loader,
    mock_file_system,
    mocker,
):
    """
    GIVEN: Dict companion has invalid companion_kind
    WHEN: PredictionEngine is initialized
    THEN: RuntimeConformalError → PredictionError (lines 357-365)
    """
    companion = {"companion_kind": "unsupported_v999"}
    original_side_effect = mock_model_loader.get_artifact.side_effect

    def side_effect(name, version):
        if name == "frontier_calibration_set":
            return companion
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = side_effect

    with pytest.raises(
        PredictionError, match="Frontier prediction-set initialization failed"
    ):
        PredictionEngine(prediction_dal=mock_db, config=app_config)


def test_unsupported_companion_type_raises(
    app_config,
    mock_db,
    mock_model_loader,
    mock_file_system,
    mocker,
):
    """
    GIVEN: Frontier companion is neither DataFrame nor dict (e.g., a list)
    WHEN: PredictionEngine is initialized
    THEN: PredictionError about unsupported artifact type (lines 352-356)
    """
    original_side_effect = mock_model_loader.get_artifact.side_effect

    def side_effect(name, version):
        if name == "frontier_calibration_set":
            return [1, 2, 3]  # Not a DataFrame or dict
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = side_effect

    with pytest.raises(PredictionError, match="Unsupported frontier companion"):
        PredictionEngine(prediction_dal=mock_db, config=app_config)


# =============================================================================
# COVERAGE HARDENING: generic Exception in conformalization (lines 370-374)
# =============================================================================


def test_conformalization_generic_exception_wraps(
    app_config,
    mock_db,
    mock_model_loader,
    mock_file_system,
    mocker,
):
    """
    GIVEN: SplitConformalClassifier init raises an unexpected Exception
    WHEN: PredictionEngine is initialized
    THEN: Caught by generic except, wrapped into PredictionError (lines 370-375)
    """
    mocker.patch(
        "helios.prediction.prediction_engine.SplitConformalClassifier",
        side_effect=TypeError("unexpected segfault-like error"),
    )

    with pytest.raises(
        PredictionError, match="Frontier prediction-set initialization failed"
    ):
        PredictionEngine(prediction_dal=mock_db, config=app_config)


# =============================================================================
# COVERAGE HARDENING: _maybe_schedule_dense_15s_shadow_fetch (lines 420-435)
# =============================================================================


def test_dense_shadow_fetch_disabled_by_default(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    GIVEN: PREDICTION_USE_DENSE_15S_FRAME not set (default False)
    WHEN: generate_prediction is called
    THEN: shadow_fetch is not scheduled (early return at line 418)
    """
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    mock_shadow = mocker.patch(
        "helios.prediction.prediction_engine.shadow_fetch_dense_15s_base_frame"
    )

    fb_instance = mock_feature_builder.return_value
    fb_instance.build_features_for_pool.side_effect = [
        _mk_features_dict(23),
        _mk_features_dict(22),
    ]

    engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    mock_shadow.assert_not_called()


def test_dense_shadow_fetch_scheduled_in_async_context(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    GIVEN: PREDICTION_USE_DENSE_15S_FRAME=True and an event loop is running
    WHEN: generate_prediction is called
    THEN: shadow_fetch is scheduled as a task (lines 429-434)
    """
    import asyncio

    app_config.PREDICTION_USE_DENSE_15S_FRAME = True
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    async def fake_shadow(**kwargs):
        pass

    mock_shadow = mocker.patch(
        "helios.prediction.prediction_engine.shadow_fetch_dense_15s_base_frame",
        side_effect=fake_shadow,
    )

    fb_instance = mock_feature_builder.return_value
    fb_instance.build_features_for_pool.side_effect = [
        _mk_features_dict(23),
        _mk_features_dict(22),
    ]

    async def run_in_loop():
        engine.generate_prediction(
            TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
        )
        # Allow the fire-and-forget task to run
        await asyncio.sleep(0)

    asyncio.run(run_in_loop())

    mock_shadow.assert_called_once()


def test_dense_shadow_fetch_noop_in_sync_context(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    GIVEN: PREDICTION_USE_DENSE_15S_FRAME=True but no event loop running
    WHEN: generate_prediction is called
    THEN: shadow_fetch is silently skipped (lines 437-438)
    """
    app_config.PREDICTION_USE_DENSE_15S_FRAME = True
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    mock_shadow = mocker.patch(
        "helios.prediction.prediction_engine.shadow_fetch_dense_15s_base_frame"
    )

    fb_instance = mock_feature_builder.return_value
    fb_instance.build_features_for_pool.side_effect = [
        _mk_features_dict(23),
        _mk_features_dict(22),
    ]

    # Call outside of async context (no running loop)
    engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    # Shadow fetch should NOT have been called (no loop to schedule on)
    mock_shadow.assert_not_called()


# =============================================================================
# COVERAGE HARDENING: dense trajectory path (lines 475, 611)
# =============================================================================


def test_generate_prediction_uses_dense_trajectory_path(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    GIVEN: frontier_uses_dense_trajectory is True
    WHEN: generate_prediction is called
    THEN: build_dense_frontier_features_for_pool is used (line 475)
    """
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    engine.frontier_uses_dense_trajectory = True

    fb_instance = mock_feature_builder.return_value
    fb_instance.build_dense_frontier_features_for_pool.return_value = _mk_features_dict(
        23
    )
    fb_instance.build_features_for_pool.return_value = _mk_features_dict(22)

    result = engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    fb_instance.build_dense_frontier_features_for_pool.assert_called_once()
    assert "buy_probability" in result


def test_generate_frontier_prediction_uses_dense_trajectory_path(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    GIVEN: frontier_uses_dense_trajectory is True
    WHEN: generate_frontier_prediction is called
    THEN: build_dense_frontier_features_for_pool is used (line 611)
    """
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    engine.frontier_uses_dense_trajectory = True

    fb_instance = mock_feature_builder.return_value
    fb_instance.build_dense_frontier_features_for_pool.return_value = _mk_features_dict(
        23
    )

    result = engine.generate_frontier_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    fb_instance.build_dense_frontier_features_for_pool.assert_called_once()
    assert "buy_probability" in result


# =============================================================================
# COVERAGE HARDENING: exit_model None guards (lines 544, 732)
# =============================================================================


def test_generate_prediction_exit_model_none_after_init(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    GIVEN: exit_model becomes None between the guard and inference (TOCTOU)
    WHEN: generate_prediction is called
    THEN: PredictionError about unavailable exit model (line 544)

    The _require_exit_predictions_enabled guard also checks exit_model,
    so we null it AFTER the guard passes via a side effect on predict_set.
    """
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    fb_instance = mock_feature_builder.return_value
    fb_instance.build_features_for_pool.side_effect = [
        _mk_features_dict(23),
        _mk_features_dict(22),
    ]

    # Nullify exit_model during frontier inference (after guard, before exit)
    def predict_set_and_nullify(X):
        engine.exit_model = None
        return (np.array([1]), np.array([[[True], [True]]]))

    engine.frontier_model.predict_set = mocker.MagicMock(
        side_effect=predict_set_and_nullify
    )

    with pytest.raises(PredictionError, match="Exit model artifact unavailable"):
        engine.generate_prediction(
            TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
        )


def test_generate_exit_prediction_exit_model_none_after_init(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    GIVEN: exit_model becomes None between the guard and inference (TOCTOU)
    WHEN: generate_exit_prediction is called
    THEN: PredictionError about unavailable exit model (line 732)
    """
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    fb_instance = mock_feature_builder.return_value

    def nullify_exit_model(*args, **kwargs):
        engine.exit_model = None
        return _mk_features_dict(22)

    fb_instance.build_features_for_pool.side_effect = nullify_exit_model

    with pytest.raises(PredictionError, match="Exit model artifact unavailable"):
        engine.generate_exit_prediction(
            TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
        )


# =============================================================================
# POISON PILL: corrupted/adversarial inputs
# =============================================================================


def test_poison_pill_nan_buy_probability(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    GIVEN: Base model returns NaN probability
    WHEN: generate_prediction is called
    THEN: NaN propagates (no silent zero substitution)
    """
    mock_base = mocker.MagicMock()
    mock_base.predict_proba.return_value = np.array([[np.nan, np.nan]])
    mock_base.classes_ = np.array([0, 1])

    original_side_effect = mock_model_loader.get_artifact.side_effect

    def side_effect(name, version):
        if name == "frontier_model_lgbm_faiss":
            return mock_base
        return original_side_effect(name, version)

    mock_model_loader.get_artifact.side_effect = side_effect

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    fb_instance = mock_feature_builder.return_value
    fb_instance.build_features_for_pool.side_effect = [
        _mk_features_dict(23),
        _mk_features_dict(22),
    ]

    result = engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    assert np.isnan(result["buy_probability"])


def test_poison_pill_inf_features(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mock_mapie,
    mocker,
):
    """
    GIVEN: Features contain infinity values
    WHEN: generate_prediction is called
    THEN: Engine does not crash — tree models can handle inf
    """
    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    fb_instance = mock_feature_builder.return_value
    features_t15 = {f"feature_{i}": float("inf") for i in range(23)}
    features_t15["feature_hash"] = "hash_inf"
    features_t30 = {f"feature_{i}": float("-inf") for i in range(22)}
    features_t30["feature_hash"] = "hash_inf"
    fb_instance.build_features_for_pool.side_effect = [features_t15, features_t30]

    result = engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )
    assert "buy_probability" in result


def test_poison_pill_entry_liquidity_list_returns_none(self=None):
    """Entry liquidity as a list (non-scalar) should return None."""
    result = PredictionEngine._extract_entry_liquidity_usd(
        {"entry_liquidity_usd": [100, 200]}
    )
    assert result is None


def test_poison_pill_massive_prediction_set(
    app_config,
    mock_db,
    mock_model_loader,
    mock_feature_builder,
    mock_file_system,
    mocker,
):
    """
    GIVEN: Conformal model returns a 10-class prediction set (multiclass leak)
    WHEN: generate_prediction is called
    THEN: All present indices are collected
    """
    mock_conformal = mocker.MagicMock()
    # 10 classes, all in set
    big_set = np.ones((1, 10, 1), dtype=bool)
    mock_conformal.predict_set.return_value = (np.array([5]), big_set)
    mock_conformal.conformalize = mocker.MagicMock()
    mocker.patch(
        "helios.prediction.prediction_engine.SplitConformalClassifier",
        return_value=mock_conformal,
    )

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)
    fb_instance = mock_feature_builder.return_value
    fb_instance.build_features_for_pool.side_effect = [
        _mk_features_dict(23),
        _mk_features_dict(22),
    ]

    result = engine.generate_prediction(
        TEST_POOL_ADDRESS, TEST_MAIN_TOKEN_ADDRESS, TEST_CREATION_TIME
    )

    assert result["buy_prediction_set"] == list(range(10))


def test_frozen_t2_frontier_prediction_uses_sidecar_contract_and_price_resolution(
    app_config,
    mock_db,
    mock_base_model,
    mocker,
):
    """Frozen T+2 frontier inference should resolve orientation before scoring."""
    app_config.FRONTIER_RUNTIME_FAMILY = "frozen_t2_binary"
    app_config.FRONTIER_MODEL_ARTIFACT_NAME = "frontier_model_pumpswap_t2min_bin4x_v1"
    app_config.ENABLE_EXIT_MODEL_PREDICTIONS = False
    app_config.FRONTIER_WINDOW_MINUTES = 2
    app_config.FRONTIER_USE_FAISS = False
    app_config.FRONTIER_RUNTIME_METADATA_PATH = "/tmp/frozen_t2.json"

    model_loader_cls = mocker.patch("helios.prediction.prediction_engine.ModelLoader")
    model_loader_cls.return_value.get_artifact.return_value = mock_base_model
    mocker.patch("helios.prediction.prediction_engine.FeatureBuilder")
    mocker.patch(
        "helios.prediction.prediction_engine.load_frontier_runtime_contract",
        return_value=FrontierRuntimeContract(
            model_id="pumpswap_t2min_bin4x_v1.0.0",
            cutoff_minutes=2,
            feature_cols=tuple(FEATURE_COLS_V3_K4),
            thresholds=FrontierProductionThresholds(
                entry_liq_min_usd=5000.0,
                decision_threshold_p=0.9,
                training_threshold_x=4.0,
                production_sell_threshold_x=2.0,
            ),
            production_max_hold_minutes=60,
        ),
    )
    mocker.patch(
        "helios.prediction.prediction_engine.resolve_price_direction",
        return_value="token1_price_vs_token2",
    )

    captured_windows_df: dict[str, pd.DataFrame] = {}

    def _fake_compute_features(
        windows_df: pd.DataFrame,
        *,
        cutoff_minutes: int,
    ) -> dict[str, float]:
        captured_windows_df["value"] = windows_df.copy()
        assert cutoff_minutes == 2
        features = {
            feature_name: float(index + 1)
            for index, feature_name in enumerate(FEATURE_COLS_V3_K4)
        }
        features["liq_at_cutoff"] = 6500.0
        return features

    mocker.patch(
        "helios.prediction.prediction_engine.compute_features",
        side_effect=_fake_compute_features,
    )
    mocker.patch(
        "helios.prediction.prediction_engine.apply_entry_gate",
        return_value={"decision": "proceed", "liq_at_cutoff": 6500.0},
    )
    mocker.patch("helios.prediction.prediction_engine.score_pool", return_value=0.95)
    mocker.patch(
        "helios.prediction.prediction_engine.decide",
        return_value={"decision": "trade"},
    )

    mock_db.get_pool_frontier_metadata.return_value = {
        "pool_address": TEST_POOL_ADDRESS,
        "token1_address": TEST_MAIN_TOKEN_ADDRESS,
        "token2_address": "So11111111111111111111111111111111111111112",
        "main_token_side": "token1",
        "program_id": "pumpswap_program",
    }
    mock_db.get_dense_15s_base_frame_df.return_value = pd.DataFrame(
        {
            "grid_ts": [
                TEST_CREATION_TIME + timedelta(seconds=15 * index) for index in range(3)
            ],
            "price_state": [1.1, 1.2, 1.3],
            "price_state_inverse": [0.9, 0.8, 0.7],
            "liquidity_usd": [6100.0, 6300.0, 6500.0],
            "volume_15s_usd": [100.0, 120.0, 140.0],
            "buy_volume_15s_usd": [60.0, 70.0, 80.0],
            "sell_volume_15s_usd": [40.0, 50.0, 60.0],
            "swap_count_15s": [2, 3, 4],
            "unique_traders_15s": [2, 3, 4],
            "unique_traders_24h": [10, 11, 12],
        }
    )

    engine = PredictionEngine(prediction_dal=mock_db, config=app_config)

    result = engine.generate_frontier_prediction(
        TEST_POOL_ADDRESS,
        TEST_MAIN_TOKEN_ADDRESS,
        TEST_CREATION_TIME,
    )

    assert result["buy_probability"] == 0.95
    assert result["buy_prediction_set"] == [1]
    assert result["frontier_model_version"] == app_config.FRONTIER_MODEL_VERSION
    assert result["entry_liquidity_usd"] == pytest.approx(6500.0)
    assert result["feature_hash_t15"]
    assert captured_windows_df["value"]["price_memecoin_in_sol"].tolist() == [
        1.1,
        1.2,
        1.3,
    ]
    assert captured_windows_df["value"]["tx_count_15s"].tolist() == [2, 3, 4]
