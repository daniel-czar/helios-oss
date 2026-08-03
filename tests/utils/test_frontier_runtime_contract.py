from decimal import Decimal
from types import SimpleNamespace

import pytest

from helios.constants import (
    LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS,
    PREDICTION_FRESHNESS_THRESHOLD_SECONDS,
    PREDICTION_FRONTIER_MAX_AGE_MINUTES,
    PREDICTION_FRONTIER_MIN_AGE_MINUTES,
)
from helios.utils.frontier_runtime_contract import (
    DECISION_FUNNEL_V1_RUNTIME_FAMILY,
    FROZEN_T2_BINARY_RUNTIME_FAMILY,
    LEGACY_PREDICTION_SET_RUNTIME_FAMILY,
    FrontierRuntimeContractError,
    get_frontier_runtime_family_policy,
    runtime_family_is_frozen_t2,
)


def _config(runtime_family: str, **overrides: object) -> SimpleNamespace:
    defaults: dict[str, object] = {
        "FRONTIER_RUNTIME_FAMILY": runtime_family,
        "FRONTIER_WINDOW_MINUTES": 2,
        "ENTRY_ELIGIBILITY_MIN_LIQUIDITY_USD": Decimal("5000.0"),
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_unknown_runtime_family_fails_closed() -> None:
    config = _config("mystery_runtime")

    with pytest.raises(FrontierRuntimeContractError, match="Unknown"):
        get_frontier_runtime_family_policy(config)


def test_legacy_policy_preserves_current_defaults() -> None:
    policy = get_frontier_runtime_family_policy(
        _config(LEGACY_PREDICTION_SET_RUNTIME_FAMILY)
    )

    assert policy.runtime_family == LEGACY_PREDICTION_SET_RUNTIME_FAMILY
    assert policy.candidate_min_age_minutes == PREDICTION_FRONTIER_MIN_AGE_MINUTES
    assert policy.candidate_max_age_minutes == PREDICTION_FRONTIER_MAX_AGE_MINUTES
    assert policy.candidate_freshness_policy == "wall_clock_frontier_window"
    assert policy.require_pumpswap_program is False
    assert policy.require_pre_score_entry_liquidity is False
    assert policy.entry_liquidity_floor_usd is None
    assert (
        policy.prediction_freshness_threshold_seconds
        == PREDICTION_FRESHNESS_THRESHOLD_SECONDS
    )
    assert (
        policy.entry_liquidity_freshness_threshold_seconds
        == LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS
    )
    assert policy.retry_grace_seconds == 0
    assert policy.retry_max_attempts_before_alert == 0
    assert policy.default_exit_policy_source == "legacy_config"
    assert policy.preflight_legacy_feature_order_json is True
    assert policy.preflight_legacy_frontier_model is True
    assert policy.preflight_legacy_calibration is True
    assert policy.preflight_decision_funnel_manifest is False
    assert policy.supports_legacy_exit_model_predictions is True
    assert policy.supports_legacy_faiss_artifacts is True
    assert (
        runtime_family_is_frozen_t2(_config(LEGACY_PREDICTION_SET_RUNTIME_FAMILY))
        is False
    )


def test_frozen_t2_policy_preserves_current_runtime_behavior() -> None:
    policy = get_frontier_runtime_family_policy(
        _config(
            FROZEN_T2_BINARY_RUNTIME_FAMILY,
            FRONTIER_WINDOW_MINUTES=3,
            ENTRY_ELIGIBILITY_MIN_LIQUIDITY_USD=Decimal("12000.0"),
        )
    )

    assert policy.runtime_family == FROZEN_T2_BINARY_RUNTIME_FAMILY
    assert policy.candidate_min_age_minutes == 3
    assert policy.candidate_max_age_minutes == 6
    assert policy.candidate_freshness_policy == "inception_relative"
    assert policy.require_pumpswap_program is True
    assert policy.require_pre_score_entry_liquidity is True
    assert policy.entry_liquidity_floor_usd == Decimal("12000.0")
    assert policy.prediction_freshness_threshold_seconds == 180
    assert policy.entry_liquidity_freshness_threshold_seconds == 180
    assert policy.retry_grace_seconds == 0
    assert policy.retry_max_attempts_before_alert == 0
    assert policy.default_exit_policy_source == "frozen_runtime_metadata"
    assert policy.preflight_frozen_runtime_metadata_json is True
    assert policy.preflight_legacy_frontier_model is True
    assert policy.preflight_legacy_calibration is False
    assert policy.preflight_decision_funnel_manifest is False
    assert policy.supports_legacy_exit_model_predictions is False
    assert policy.supports_legacy_faiss_artifacts is False
    assert runtime_family_is_frozen_t2(_config(FROZEN_T2_BINARY_RUNTIME_FAMILY)) is True


def test_decision_funnel_policy_is_explicit_and_manifest_first() -> None:
    policy = get_frontier_runtime_family_policy(
        _config(DECISION_FUNNEL_V1_RUNTIME_FAMILY)
    )

    assert policy.runtime_family == DECISION_FUNNEL_V1_RUNTIME_FAMILY
    assert policy.candidate_min_age_minutes == 2
    assert policy.candidate_max_age_minutes == 5
    assert policy.candidate_freshness_policy == "inception_relative"
    assert policy.require_pumpswap_program is True
    assert policy.require_pre_score_entry_liquidity is True
    assert policy.entry_liquidity_floor_usd == Decimal("5000.0")
    assert policy.prediction_freshness_threshold_seconds == 180
    assert policy.entry_liquidity_freshness_threshold_seconds == 180
    assert policy.retry_grace_seconds == 180
    assert policy.retry_max_attempts_before_alert == 3
    assert (
        policy.default_exit_policy_source == "funnel_manifest_existing_runtime_default"
    )
    assert policy.startup_artifact_strategy == "decision_funnel_manifest"
    assert policy.preflight_decision_funnel_manifest is True
    assert policy.preflight_legacy_feature_order_json is False
    assert policy.preflight_legacy_frontier_model is False
    assert policy.preflight_legacy_calibration is False
    assert policy.preflight_frozen_runtime_metadata_json is False
    assert policy.supports_legacy_exit_model_predictions is False
    assert policy.supports_legacy_faiss_artifacts is False


def test_decision_funnel_cannot_use_frozen_legacy_boolean_helper() -> None:
    with pytest.raises(FrontierRuntimeContractError, match="explicit"):
        runtime_family_is_frozen_t2(_config(DECISION_FUNNEL_V1_RUNTIME_FAMILY))
