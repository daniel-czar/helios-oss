"""
Unit tests for `helios.trading.schemas.prediction_signal`.

`TypedDict` types are primarily for static checking, but we validate runtime-visible
contracts (annotations, total/required keys) to prevent accidental drift in shapes
used by the trading pipeline.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable, get_args, get_origin, get_type_hints

from helios.trading.schemas.prediction_signal import PredictionSignal


def _is_optional_of(tp: Any, expected: type[object] | Callable[[Any], bool]) -> bool:
    args = get_args(tp)
    if type(None) not in args:
        return False
    inner_args = [arg for arg in args if arg is not type(None)]
    if len(inner_args) != 1:
        return False
    inner = inner_args[0]
    if isinstance(expected, type):
        return inner is expected
    return bool(expected(inner))


class TestPredictionSignalTypedDict:
    def test_typed_dict_is_total_false(self) -> None:
        """PredictionSignal is `total=False` (runtime: no required keys)."""
        assert PredictionSignal.__total__ is False  # type: ignore[attr-defined]
        assert PredictionSignal.__required_keys__ == frozenset()  # type: ignore[attr-defined]

    def test_annotations_include_core_fields(self) -> None:
        """Includes core fields used by trading decision/execution."""
        hints = get_type_hints(PredictionSignal, include_extras=False)

        assert hints["pool_address"] is str
        assert hints["main_token_address"] is str
        assert _is_optional_of(hints["buy_probability"], float)

        buy_set = hints["buy_prediction_set"]
        assert get_origin(buy_set) is list
        assert get_args(buy_set) == (int,)

    def test_annotations_include_enrichment_metadata_and_tracking(self) -> None:
        """Optional enrichment/metadata fields are present with expected types."""
        hints = get_type_hints(PredictionSignal, include_extras=False)

        assert _is_optional_of(hints["frontier_model_version"], str)
        assert _is_optional_of(hints["exit_bucket"], int)
        assert _is_optional_of(hints["exit_model_version"], str)
        assert _is_optional_of(hints["exit_policy_id"], str)
        assert _is_optional_of(hints["exit_policy_version"], str)
        assert _is_optional_of(hints["exit_target_multiple"], float)
        assert _is_optional_of(hints["exit_max_hold_seconds"], int)
        assert _is_optional_of(hints["feature_hash_t15"], str)
        assert _is_optional_of(hints["feature_hash_t30"], str)
        assert _is_optional_of(hints["entry_liquidity_usd"], float)

        assert _is_optional_of(hints["quote_mint"], str)
        assert _is_optional_of(hints["program_id"], str)

        assert _is_optional_of(hints["ts_utc"], datetime)
        assert _is_optional_of(hints["creation_time"], datetime)

        assert _is_optional_of(hints["reserved_amount_usd"], Decimal)
        assert _is_optional_of(hints["in_flight"], bool)
        assert _is_optional_of(hints["claimed_by"], str)

    def test_can_construct_signal_dict_with_expected_types(self) -> None:
        """TypedDict is compatible with normal dict construction at runtime."""
        signal: PredictionSignal = {
            "pool_address": "pool",
            "main_token_address": "token",
            "buy_probability": 0.9,
            "buy_prediction_set": [1, 2, 3],
            "entry_liquidity_usd": 12500.0,
            "reserved_amount_usd": Decimal("12.34"),
            "in_flight": True,
            "claimed_by": "worker-1",
            "ts_utc": datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
        }
        assert signal["pool_address"] == "pool"
        assert signal["buy_prediction_set"] == [1, 2, 3]
        assert signal["entry_liquidity_usd"] == 12500.0
        assert signal["reserved_amount_usd"] == Decimal("12.34")
