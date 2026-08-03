"""Shared helpers for loading the active frontier runtime contract."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any, Final, Literal, TypeAlias

from helios.constants import (
    LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS,
    PREDICTION_FRESHNESS_THRESHOLD_SECONDS,
    PREDICTION_FRONTIER_MAX_AGE_MINUTES,
    PREDICTION_FRONTIER_MIN_AGE_MINUTES,
)


LEGACY_PREDICTION_SET_RUNTIME_FAMILY: Final = "legacy_prediction_set"
FROZEN_T2_BINARY_RUNTIME_FAMILY: Final = "frozen_t2_binary"
DECISION_FUNNEL_V1_RUNTIME_FAMILY: Final = "decision_funnel_v1"

RuntimeFamily: TypeAlias = Literal[
    "legacy_prediction_set",
    "frozen_t2_binary",
    "decision_funnel_v1",
]
CandidateFreshnessPolicy: TypeAlias = Literal[
    "wall_clock_frontier_window",
    "inception_relative",
]
DefaultExitPolicySource: TypeAlias = Literal[
    "legacy_config",
    "frozen_runtime_metadata",
    "funnel_manifest_existing_runtime_default",
]
StartupArtifactStrategy: TypeAlias = Literal[
    "legacy_frontier_artifacts",
    "frozen_t2_metadata",
    "decision_funnel_manifest",
]


class FrontierRuntimeContractError(Exception):
    """Raised when the configured frontier runtime contract is invalid."""


@dataclass(frozen=True)
class FrontierProductionThresholds:
    """Named production thresholds loaded from the frozen metadata sidecar."""

    entry_liq_min_usd: float
    decision_threshold_p: float
    training_threshold_x: float
    production_sell_threshold_x: float


@dataclass(frozen=True)
class FrontierRuntimeContract:
    """Typed view over the frontier runtime metadata sidecar."""

    model_id: str
    cutoff_minutes: int
    feature_cols: tuple[str, ...]
    thresholds: FrontierProductionThresholds
    production_max_hold_minutes: int

    @property
    def production_max_hold_hours(self) -> int:
        """Return the storage-compatible hard-kill timeout in whole hours."""

        return max(1, int(math.ceil(self.production_max_hold_minutes / 60.0)))


@dataclass(frozen=True)
class FrontierRuntimeFamilyPolicy:
    """Exhaustive runtime-family behavior for frontier prediction startup and gates."""

    runtime_family: RuntimeFamily
    metrics_label: str
    candidate_min_age_minutes: int
    candidate_max_age_minutes: int
    candidate_freshness_policy: CandidateFreshnessPolicy
    require_pumpswap_program: bool
    require_pre_score_entry_liquidity: bool
    entry_liquidity_floor_usd: Decimal | None
    prediction_freshness_threshold_seconds: int
    entry_liquidity_freshness_threshold_seconds: int
    retry_grace_seconds: int
    retry_max_attempts_before_alert: int
    default_exit_policy_source: DefaultExitPolicySource
    startup_artifact_strategy: StartupArtifactStrategy
    preflight_legacy_feature_order_json: bool
    preflight_legacy_frontier_model: bool
    preflight_legacy_calibration: bool
    preflight_frozen_runtime_metadata_json: bool
    preflight_decision_funnel_manifest: bool
    supports_legacy_exit_model_predictions: bool
    supports_legacy_faiss_artifacts: bool


def _normalize_runtime_family(raw_value: object) -> RuntimeFamily:
    """Return the configured runtime family or fail closed for unknown values."""

    runtime_family = str(raw_value).strip().lower()
    if runtime_family == LEGACY_PREDICTION_SET_RUNTIME_FAMILY:
        return LEGACY_PREDICTION_SET_RUNTIME_FAMILY
    if runtime_family == FROZEN_T2_BINARY_RUNTIME_FAMILY:
        return FROZEN_T2_BINARY_RUNTIME_FAMILY
    if runtime_family == DECISION_FUNNEL_V1_RUNTIME_FAMILY:
        return DECISION_FUNNEL_V1_RUNTIME_FAMILY
    raise FrontierRuntimeContractError(
        "Unknown FRONTIER_RUNTIME_FAMILY "
        f"{raw_value!r}; expected one of "
        f"{LEGACY_PREDICTION_SET_RUNTIME_FAMILY!r}, "
        f"{FROZEN_T2_BINARY_RUNTIME_FAMILY!r}, or "
        f"{DECISION_FUNNEL_V1_RUNTIME_FAMILY!r}."
    )


def _finite_decimal_or_none(raw_value: object) -> Decimal | None:
    """Parse a finite decimal policy value, returning None when absent or invalid."""

    if raw_value is None:
        return None
    try:
        parsed = Decimal(str(raw_value))
    except (InvalidOperation, ValueError):
        return None
    if not parsed.is_finite():
        return None
    return parsed


def get_frontier_runtime_family_policy(
    config: object,
) -> FrontierRuntimeFamilyPolicy:
    """Return the exhaustive runtime-family policy for the supplied config."""

    raw_family = getattr(
        config,
        "FRONTIER_RUNTIME_FAMILY",
        LEGACY_PREDICTION_SET_RUNTIME_FAMILY,
    )
    runtime_family = _normalize_runtime_family(raw_family)

    if runtime_family == LEGACY_PREDICTION_SET_RUNTIME_FAMILY:
        return FrontierRuntimeFamilyPolicy(
            runtime_family=runtime_family,
            metrics_label=runtime_family,
            candidate_min_age_minutes=PREDICTION_FRONTIER_MIN_AGE_MINUTES,
            candidate_max_age_minutes=PREDICTION_FRONTIER_MAX_AGE_MINUTES,
            candidate_freshness_policy="wall_clock_frontier_window",
            require_pumpswap_program=False,
            require_pre_score_entry_liquidity=False,
            entry_liquidity_floor_usd=None,
            prediction_freshness_threshold_seconds=(
                PREDICTION_FRESHNESS_THRESHOLD_SECONDS
            ),
            entry_liquidity_freshness_threshold_seconds=(
                LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS
            ),
            retry_grace_seconds=0,
            retry_max_attempts_before_alert=0,
            default_exit_policy_source="legacy_config",
            startup_artifact_strategy="legacy_frontier_artifacts",
            preflight_legacy_feature_order_json=True,
            preflight_legacy_frontier_model=True,
            preflight_legacy_calibration=True,
            preflight_frozen_runtime_metadata_json=False,
            preflight_decision_funnel_manifest=False,
            supports_legacy_exit_model_predictions=True,
            supports_legacy_faiss_artifacts=True,
        )

    if runtime_family == FROZEN_T2_BINARY_RUNTIME_FAMILY:
        cutoff_minutes = int(getattr(config, "FRONTIER_WINDOW_MINUTES", 2))
        return FrontierRuntimeFamilyPolicy(
            runtime_family=runtime_family,
            metrics_label=runtime_family,
            candidate_min_age_minutes=cutoff_minutes,
            candidate_max_age_minutes=cutoff_minutes + 3,
            candidate_freshness_policy="inception_relative",
            require_pumpswap_program=True,
            require_pre_score_entry_liquidity=True,
            entry_liquidity_floor_usd=_finite_decimal_or_none(
                getattr(config, "ENTRY_ELIGIBILITY_MIN_LIQUIDITY_USD", None)
            ),
            prediction_freshness_threshold_seconds=180,
            entry_liquidity_freshness_threshold_seconds=180,
            retry_grace_seconds=0,
            retry_max_attempts_before_alert=0,
            default_exit_policy_source="frozen_runtime_metadata",
            startup_artifact_strategy="frozen_t2_metadata",
            preflight_legacy_feature_order_json=False,
            preflight_legacy_frontier_model=True,
            preflight_legacy_calibration=False,
            preflight_frozen_runtime_metadata_json=True,
            preflight_decision_funnel_manifest=False,
            supports_legacy_exit_model_predictions=False,
            supports_legacy_faiss_artifacts=False,
        )

    return FrontierRuntimeFamilyPolicy(
        runtime_family=runtime_family,
        metrics_label=runtime_family,
        candidate_min_age_minutes=2,
        candidate_max_age_minutes=5,
        candidate_freshness_policy="inception_relative",
        require_pumpswap_program=True,
        require_pre_score_entry_liquidity=True,
        entry_liquidity_floor_usd=_finite_decimal_or_none(
            getattr(
                config,
                "ENTRY_ELIGIBILITY_MIN_LIQUIDITY_USD",
                Decimal("5000.0"),
            )
        ),
        prediction_freshness_threshold_seconds=180,
        entry_liquidity_freshness_threshold_seconds=180,
        retry_grace_seconds=180,
        retry_max_attempts_before_alert=3,
        default_exit_policy_source="funnel_manifest_existing_runtime_default",
        startup_artifact_strategy="decision_funnel_manifest",
        preflight_legacy_feature_order_json=False,
        preflight_legacy_frontier_model=False,
        preflight_legacy_calibration=False,
        preflight_frozen_runtime_metadata_json=False,
        preflight_decision_funnel_manifest=True,
        supports_legacy_exit_model_predictions=False,
        supports_legacy_faiss_artifacts=False,
    )


def runtime_family_is_frozen_t2(config: object) -> bool:
    """Return whether the active runtime is frozen T+2, failing closed otherwise.

    This compatibility helper is intentionally not valid for decision-funnel
    callers because a boolean frozen-vs-legacy branch would fall through to the
    legacy path. New runtime-family decisions should use
    get_frontier_runtime_family_policy().
    """

    policy = get_frontier_runtime_family_policy(config)
    if policy.runtime_family == DECISION_FUNNEL_V1_RUNTIME_FAMILY:
        raise FrontierRuntimeContractError(
            "decision_funnel_v1 requires explicit runtime-family policy handling; "
            "the frozen-vs-legacy boolean helper would fall through to legacy."
        )
    return policy.runtime_family == FROZEN_T2_BINARY_RUNTIME_FAMILY


def runtime_family_is_decision_funnel_v1(config: object) -> bool:
    """Return whether the active frontier runtime family is decision_funnel_v1."""

    policy = get_frontier_runtime_family_policy(config)
    return policy.runtime_family == DECISION_FUNNEL_V1_RUNTIME_FAMILY


def runtime_family_is_legacy_prediction_set(config: object) -> bool:
    """Return whether the active frontier runtime family is the legacy path."""

    policy = get_frontier_runtime_family_policy(config)
    return policy.runtime_family == LEGACY_PREDICTION_SET_RUNTIME_FAMILY


def _require_mapping(payload: object, *, field_name: str) -> dict[str, Any]:
    """Return a typed mapping or raise a contract error."""

    if not isinstance(payload, dict):
        raise FrontierRuntimeContractError(
            f"Expected object for {field_name}, got {type(payload).__name__}."
        )
    return payload


def _require_float(payload: dict[str, Any], key: str, *, field_name: str) -> float:
    """Parse a required float field from one metadata mapping."""

    value = payload.get(key)
    if value is None:
        raise FrontierRuntimeContractError(
            f"Missing required {field_name} field: {key}."
        )
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise FrontierRuntimeContractError(
            f"Invalid float for {field_name}.{key}: {value!r}."
        ) from exc


def _require_int(payload: dict[str, Any], key: str, *, field_name: str) -> int:
    """Parse a required integer field from one metadata mapping."""

    value = payload.get(key)
    if value is None:
        raise FrontierRuntimeContractError(
            f"Missing required {field_name} field: {key}."
        )
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise FrontierRuntimeContractError(
            f"Invalid int for {field_name}.{key}: {value!r}."
        ) from exc


@lru_cache(maxsize=8)
def load_frontier_runtime_contract(metadata_path: str) -> FrontierRuntimeContract:
    """Load the typed frontier runtime contract from the configured metadata file."""

    path = Path(metadata_path)
    try:
        raw_payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FrontierRuntimeContractError(
            f"Frontier runtime metadata file not found: {path}"
        ) from exc
    except json.JSONDecodeError as exc:
        raise FrontierRuntimeContractError(
            f"Frontier runtime metadata is not valid JSON: {path}"
        ) from exc

    payload = _require_mapping(raw_payload, field_name="root")
    production_thresholds_payload = _require_mapping(
        payload.get("production_thresholds"),
        field_name="production_thresholds",
    )
    label_recipe_payload = _require_mapping(
        payload.get("training_pool_hash_recipe"),
        field_name="training_pool_hash_recipe",
    )
    label_parameters_payload = _require_mapping(
        label_recipe_payload.get("label_parameters_locked_at_training"),
        field_name="training_pool_hash_recipe.label_parameters_locked_at_training",
    )

    model_id = payload.get("model_id")
    if not isinstance(model_id, str) or not model_id:
        raise FrontierRuntimeContractError("Missing required string field: model_id.")

    feature_cols_raw = payload.get("feature_cols")
    if not isinstance(feature_cols_raw, list) or not feature_cols_raw:
        raise FrontierRuntimeContractError(
            "Missing or invalid required list field: feature_cols."
        )
    feature_cols = tuple(str(value) for value in feature_cols_raw)

    cutoff_minutes = _require_int(payload, "cutoff_minutes", field_name="root")
    if cutoff_minutes <= 0:
        raise FrontierRuntimeContractError(
            f"cutoff_minutes must be positive, got {cutoff_minutes}."
        )

    production_max_hold_minutes = _require_int(
        label_parameters_payload,
        "exit_at_inception_min",
        field_name="training_pool_hash_recipe.label_parameters_locked_at_training",
    )
    if production_max_hold_minutes <= 0:
        raise FrontierRuntimeContractError(
            "exit_at_inception_min must be positive in locked label parameters."
        )

    thresholds = FrontierProductionThresholds(
        entry_liq_min_usd=_require_float(
            production_thresholds_payload,
            "entry_liq_min_usd",
            field_name="production_thresholds",
        ),
        decision_threshold_p=_require_float(
            production_thresholds_payload,
            "decision_threshold_p",
            field_name="production_thresholds",
        ),
        training_threshold_x=_require_float(
            production_thresholds_payload,
            "training_threshold_x",
            field_name="production_thresholds",
        ),
        production_sell_threshold_x=_require_float(
            production_thresholds_payload,
            "production_sell_threshold_x",
            field_name="production_thresholds",
        ),
    )

    return FrontierRuntimeContract(
        model_id=model_id,
        cutoff_minutes=cutoff_minutes,
        feature_cols=feature_cols,
        thresholds=thresholds,
        production_max_hold_minutes=production_max_hold_minutes,
    )
