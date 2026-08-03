"""Bridge-specific prediction tests for the canonical no-FAISS runtime."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

from helios.database.prediction import PredictionDataAccess
from helios.prediction.feature_builder import (
    CANONICAL_DENSE_FRONTIER_FEATURE_ORDER,
    FeatureBuilder,
)
from helios.prediction.prediction_engine import PredictionEngine
from helios.prediction.runtime_conformal import (
    BinaryThresholdConformalClassifier,
    BinaryThresholdGateClassifier,
    RuntimeConformalError,
)


def _dense_feature_payload(
    *,
    entry_liquidity_usd: float = 6200.0,
) -> dict[str, float | str]:
    values = {
        "price_state_step_00": 0.10,
        "price_state_step_01": 0.20,
        "price_state_step_02": 0.30,
        "price_state_step_03": 0.40,
        "liquidity_usd_locf_step_00": 4100.0,
        "liquidity_usd_locf_step_01": 4800.0,
        "liquidity_usd_locf_step_02": 5600.0,
        "liquidity_usd_locf_step_03": entry_liquidity_usd,
        "swap_count_15s_step_00": 1.0,
        "swap_count_15s_step_01": 2.0,
        "swap_count_15s_step_02": 3.0,
        "swap_count_15s_step_03": 4.0,
        "volume_15s_usd_step_00": 25.0,
        "volume_15s_usd_step_01": 50.0,
        "volume_15s_usd_step_02": 75.0,
        "volume_15s_usd_step_03": 100.0,
        "unique_traders_15s_step_00": 2.0,
        "unique_traders_15s_step_01": 3.0,
        "unique_traders_15s_step_02": 4.0,
        "unique_traders_15s_step_03": 5.0,
    }
    return {
        **values,
        "feature_hash": "dense_hash",
        "entry_liquidity_usd": entry_liquidity_usd,
    }


def _exit_feature_payload() -> dict[str, float | str]:
    return {
        **{f"exit_feature_{index}": float(index) for index in range(22)},
        "feature_hash": "exit_hash",
    }


def test_build_dense_frontier_features_for_pool_contract() -> None:
    """Dense frontier serving should expose the canonical 4-step contract."""

    prediction_dal = MagicMock(spec=PredictionDataAccess)
    prediction_dal.get_dense_15s_base_frame_df.return_value = pd.DataFrame(
        {
            "grid_ts": pd.date_range(
                start=datetime(2026, 4, 12, 12, 0, tzinfo=timezone.utc),
                periods=4,
                freq="15s",
            ),
            "price_state": [0.10, 0.20, 0.30, 0.40],
            "liquidity_usd": [4100.0, 4800.0, 5600.0, 6200.0],
            "swap_count_15s": [1, 2, 3, 4],
            "volume_15s_usd": [25.0, 50.0, 75.0, 100.0],
            "unique_traders_15s": [2, 3, 4, 5],
        }
    )
    feature_builder = FeatureBuilder(prediction_dal=prediction_dal)

    features = feature_builder.build_dense_frontier_features_for_pool(
        pool_address="pool_1",
        creation_time=datetime(2026, 4, 12, 11, 45, tzinfo=timezone.utc),
        t_predict_delta=timedelta(minutes=15),
    )

    assert list(CANONICAL_DENSE_FRONTIER_FEATURE_ORDER) == [
        key for key in features if key in CANONICAL_DENSE_FRONTIER_FEATURE_ORDER
    ]
    assert features["liquidity_usd_locf_step_03"] == 6200.0
    assert features["entry_liquidity_usd"] == 6200.0
    assert isinstance(features["feature_hash"], str)


def test_runtime_conformal_classifier_preserves_ambiguous_middle_band() -> None:
    """The promoted runtime conformal helper should keep middle-band scores ambiguous."""

    estimator = MagicMock()
    estimator.predict_proba.return_value = np.array(
        [
            [0.85, 0.15],
            [0.45, 0.55],
            [0.10, 0.90],
        ]
    )
    classifier = BinaryThresholdConformalClassifier.from_payload(
        estimator=estimator,
        payload={
            "companion_kind": "binary_threshold_conformal_v1",
            "positive_class_threshold": 0.70,
            "negative_class_threshold": 0.30,
            "positive_label": 1,
            "negative_label": 0,
        },
        positive_class_index=1,
    )

    _, prediction_sets = classifier.predict_set(pd.DataFrame({"x": [1, 2, 3]}))

    decoded_sets = [
        [index for index, present in enumerate(prediction_sets[row, :, 0]) if present]
        for row in range(prediction_sets.shape[0])
    ]
    assert decoded_sets == [[0], [0, 1], [1]]


def test_runtime_threshold_gate_classifier_emits_singletons_only() -> None:
    """The raw-threshold gate should emit only singleton [0] or [1] sets."""

    estimator = MagicMock()
    estimator.predict_proba.return_value = np.array(
        [
            [0.85, 0.15],
            [0.59, 0.41],
            [0.10, 0.90],
        ]
    )
    classifier = BinaryThresholdGateClassifier.from_payload(
        estimator=estimator,
        payload={
            "companion_kind": "binary_threshold_gate_v1",
            "threshold": 0.40,
            "positive_label": 1,
            "negative_label": 0,
        },
        positive_class_index=1,
    )

    _, prediction_sets = classifier.predict_set(pd.DataFrame({"x": [1, 2, 3]}))

    decoded_sets = [
        [index for index, present in enumerate(prediction_sets[row, :, 0]) if present]
        for row in range(prediction_sets.shape[0])
    ]
    assert decoded_sets == [[0], [1], [1]]


# ============================================================================
# TESTS: BinaryThresholdConformalClassifier boundary-value hardening
# ============================================================================


class TestRuntimeConformalBoundaryValues:
    """Direct boundary-value tests for from_payload() and predict_set()."""

    def _make_classifier(
        self,
        *,
        positive_threshold: float = 0.70,
        negative_threshold: float = 0.30,
        positive_label: int = 1,
        negative_label: int = 0,
        positive_class_index: int = 1,
    ) -> BinaryThresholdConformalClassifier:
        estimator = MagicMock()
        return BinaryThresholdConformalClassifier.from_payload(
            estimator=estimator,
            payload={
                "companion_kind": "binary_threshold_conformal_v1",
                "positive_class_threshold": positive_threshold,
                "negative_class_threshold": negative_threshold,
                "positive_label": positive_label,
                "negative_label": negative_label,
            },
            positive_class_index=positive_class_index,
        )

    def _predict_one(
        self,
        classifier: BinaryThresholdConformalClassifier,
        score: float,
    ) -> list[int]:
        """Run predict_set for a single sample, return the decoded set."""
        classifier.estimator.predict_proba.return_value = np.array(
            [[1.0 - score, score]]
        )
        _, pred_sets = classifier.predict_set(pd.DataFrame({"x": [1]}))
        return [i for i, v in enumerate(pred_sets[0, :, 0]) if v]

    # --- predict_set boundary: score AT thresholds ---

    def test_score_exactly_at_positive_threshold(self):
        """score == positive_threshold → must include positive (>=, not >)."""
        clf = self._make_classifier(positive_threshold=0.70, negative_threshold=0.30)
        result = self._predict_one(clf, 0.70)
        assert 1 in result  # positive included
        assert 0 not in result  # not at or below negative threshold

    def test_score_exactly_at_negative_threshold(self):
        """score == negative_threshold → must include negative (<=, not <)."""
        clf = self._make_classifier(positive_threshold=0.70, negative_threshold=0.30)
        result = self._predict_one(clf, 0.30)
        assert 0 in result  # negative included
        assert 1 not in result  # not at or above positive threshold

    def test_score_at_both_thresholds_equal(self):
        """When positive_threshold == negative_threshold, a score at the
        boundary should include both classes."""
        clf = self._make_classifier(positive_threshold=0.50, negative_threshold=0.50)
        result = self._predict_one(clf, 0.50)
        assert 0 in result
        assert 1 in result

    def test_score_just_below_positive_threshold(self):
        """score just below positive_threshold → ambiguous band, not positive singleton."""
        clf = self._make_classifier(positive_threshold=0.70, negative_threshold=0.30)
        result = self._predict_one(clf, 0.6999)
        assert result == [0, 1]  # ambiguous

    def test_score_just_above_negative_threshold(self):
        """score just above negative_threshold → ambiguous band, not negative singleton."""
        clf = self._make_classifier(positive_threshold=0.70, negative_threshold=0.30)
        result = self._predict_one(clf, 0.3001)
        assert result == [0, 1]  # ambiguous

    # --- from_payload validation boundaries ---

    def test_threshold_exactly_zero(self):
        """Thresholds at 0.0 are valid — no rejection.
        score=0.0 satisfies both >= 0.0 and <= 0.0, so both classes included.
        """
        clf = self._make_classifier(positive_threshold=0.0, negative_threshold=0.0)
        result = self._predict_one(clf, 0.0)
        assert 0 in result
        assert 1 in result

    def test_threshold_exactly_one(self):
        """Thresholds at 1.0 are valid — only perfect confidence matches."""
        clf = self._make_classifier(positive_threshold=1.0, negative_threshold=1.0)
        # score=1.0 should include both
        result = self._predict_one(clf, 1.0)
        assert 0 in result
        assert 1 in result

    def test_threshold_just_above_one_rejected(self):
        """Threshold > 1.0 should be rejected by from_payload."""
        with pytest.raises(RuntimeConformalError, match="within \\[0\\.0, 1\\.0\\]"):
            self._make_classifier(positive_threshold=1.01, negative_threshold=0.30)

    def test_threshold_just_below_zero_rejected(self):
        """Threshold < 0.0 should be rejected by from_payload."""
        with pytest.raises(RuntimeConformalError, match="within \\[0\\.0, 1\\.0\\]"):
            self._make_classifier(positive_threshold=0.70, negative_threshold=-0.01)

    # --- from_payload: equal labels rejection ---

    def test_positive_label_equals_negative_label_rejected(self):
        """positive_label == negative_label must raise."""
        with pytest.raises(RuntimeConformalError, match="must differ"):
            self._make_classifier(positive_label=1, negative_label=1)

    # --- predict_set: invalid predict_proba shapes ---

    def test_predict_proba_1d_raises(self):
        """1D predict_proba output should be rejected."""
        clf = self._make_classifier()
        clf.estimator.predict_proba.return_value = np.array([0.3, 0.7])
        with pytest.raises(RuntimeConformalError, match="2D array"):
            clf.predict_set(pd.DataFrame({"x": [1]}))

    def test_predict_proba_3d_raises(self):
        """3D predict_proba output should be rejected."""
        clf = self._make_classifier()
        clf.estimator.predict_proba.return_value = np.array([[[0.3, 0.7]]])
        with pytest.raises(RuntimeConformalError, match="2D array"):
            clf.predict_set(pd.DataFrame({"x": [1]}))

    # --- predict_set: invalid positive_class_index ---

    def test_positive_class_index_out_of_range_raises(self):
        """positive_class_index >= width of predict_proba should raise."""
        clf = self._make_classifier(positive_class_index=5)
        clf.estimator.predict_proba.return_value = np.array([[0.3, 0.7]])
        with pytest.raises(RuntimeConformalError, match="exceeds predict_proba"):
            clf.predict_set(pd.DataFrame({"x": [1]}))

    # --- from_payload: wrong companion_kind ---

    def test_wrong_companion_kind_rejected(self):
        """Unsupported companion_kind should raise."""
        with pytest.raises(RuntimeConformalError, match="unsupported"):
            BinaryThresholdConformalClassifier.from_payload(
                estimator=MagicMock(),
                payload={
                    "companion_kind": "wrong_kind",
                    "positive_class_threshold": 0.7,
                    "negative_class_threshold": 0.3,
                },
                positive_class_index=1,
            )

    def test_missing_companion_kind_rejected(self):
        """Missing companion_kind should raise with '<missing>'."""
        with pytest.raises(RuntimeConformalError, match="<missing>"):
            BinaryThresholdConformalClassifier.from_payload(
                estimator=MagicMock(),
                payload={
                    "positive_class_threshold": 0.7,
                    "negative_class_threshold": 0.3,
                },
                positive_class_index=1,
            )


@pytest.mark.parametrize(
    ("positive_score", "expected_prediction_set"),
    [
        (0.82, [1]),
        (0.35, [0]),
    ],
)
def test_prediction_engine_uses_promoted_runtime_bundle_without_faiss(
    mock_app_config: MagicMock,
    tmp_path: Path,
    mocker: pytest.MockFixture,
    positive_score: float,
    expected_prediction_set: list[int],
) -> None:
    """PredictionEngine should use the promoted no-FAISS threshold-gate bundle end to end."""

    feature_order_path = tmp_path / "feature_order.json"
    feature_order_path.write_text(
        json.dumps(
            {
                "frontier_model": list(CANONICAL_DENSE_FRONTIER_FEATURE_ORDER),
                "exit_model": [f"exit_feature_{index}" for index in range(22)],
            }
        )
    )

    config = mock_app_config
    config.MODEL_DIR = str(tmp_path / "models")
    config.FEATURE_ORDER_PATH = str(feature_order_path)
    config.FRONTIER_MODEL_ARTIFACT_NAME = "frontier_model_xgb_buy_v1"
    config.FRONTIER_CALIBRATION_ARTIFACT_NAME = (
        "frontier_threshold_gate_xgb_raw_balanced_040_v1"
    )
    config.FRONTIER_MODEL_VERSION = "v1.0"
    config.EXIT_MODEL_VERSION = "v1.0"
    config.ENABLE_EXIT_MODEL_PREDICTIONS = True
    config.FRONTIER_USE_FAISS = False
    config.FRONTIER_WINDOW_MINUTES = 15
    config.CONFIDENCE_LEVEL = 0.95

    frontier_model = MagicMock()
    frontier_model.predict_proba.return_value = np.array(
        [[1.0 - positive_score, positive_score]]
    )
    frontier_model.classes_ = np.array([0, 1])

    exit_model = MagicMock()
    exit_model.predict.return_value = np.array([2])

    runtime_companion = {
        "companion_kind": "binary_threshold_gate_v1",
        "threshold": 0.40,
        "positive_label": 1,
        "negative_label": 0,
        "feature_order": list(CANONICAL_DENSE_FRONTIER_FEATURE_ORDER),
    }

    loader_class = mocker.patch("helios.prediction.prediction_engine.ModelLoader")
    loader = loader_class.return_value

    def get_artifact(name: str, version: str) -> object:
        if (name, version) == ("frontier_model_xgb_buy_v1", "v1.0"):
            return frontier_model
        if (name, version) == (
            "frontier_threshold_gate_xgb_raw_balanced_040_v1",
            "v1.0",
        ):
            return runtime_companion
        if (name, version) == ("exit_model_mcc", "v1.0"):
            return exit_model
        raise AssertionError(f"Unexpected artifact request: {(name, version)}")

    loader.get_artifact.side_effect = get_artifact

    feature_builder_instance = MagicMock()
    feature_builder_instance.build_dense_frontier_features_for_pool.return_value = (
        _dense_feature_payload()
    )
    feature_builder_instance.build_features_for_pool.return_value = (
        _exit_feature_payload()
    )
    feature_builder_class = mocker.patch(
        "helios.prediction.prediction_engine.FeatureBuilder",
        return_value=feature_builder_instance,
    )

    engine = PredictionEngine(
        prediction_dal=MagicMock(spec=PredictionDataAccess),
        config=config,
    )
    result = engine.generate_prediction(
        pool_address="pool_1",
        main_token_address="token_1",
        creation_time=datetime(2026, 4, 12, 11, 45, tzinfo=timezone.utc),
    )

    assert isinstance(engine.frontier_model, BinaryThresholdGateClassifier)
    assert engine.frontier_use_faiss is False
    feature_builder_class.assert_called_once()
    feature_builder_instance.build_dense_frontier_features_for_pool.assert_called_once()
    feature_builder_instance.build_features_for_pool.assert_called_once_with(
        "pool_1",
        "token_1",
        datetime(2026, 4, 12, 11, 45, tzinfo=timezone.utc),
        t_predict_delta=timedelta(minutes=30),
        include_faiss_feature=False,
    )
    assert not any(
        call.args[0] in {"faiss_index", "faiss_embedding_labels"}
        for call in loader.get_artifact.call_args_list
    )
    assert result["buy_prediction_set"] == expected_prediction_set
    assert result["buy_probability"] == pytest.approx(positive_score)
    assert result["entry_liquidity_usd"] == pytest.approx(6200.0)
    assert result["exit_bucket"] == 2
