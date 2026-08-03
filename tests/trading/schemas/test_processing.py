"""
Unit tests for `helios.trading.schemas.processing`.

These validate runtime-visible TypedDict contracts for the processing pipeline
between decision/execution and reconciliation stages.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Callable, get_args, get_origin, get_type_hints

from helios.trading.schemas.prediction_signal import PredictionSignal
from helios.trading.schemas.processing import ProcessingResult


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


def _is_dict_str_any(tp: Any) -> bool:
    return get_origin(tp) is dict and get_args(tp) == (str, Any)


class TestProcessingResultTypedDict:
    def test_typed_dict_is_total_false(self) -> None:
        """ProcessingResult is `total=False` (runtime: no required keys)."""
        assert ProcessingResult.__total__ is False  # type: ignore[attr-defined]
        assert ProcessingResult.__required_keys__ == frozenset()  # type: ignore[attr-defined]

    def test_annotations_include_core_identifiers(self) -> None:
        """Includes prediction payload and identifiers used by workers and DAL."""
        hints = get_type_hints(ProcessingResult, include_extras=False)

        assert hints["prediction"] is PredictionSignal
        assert hints["pool_address"] is str
        assert hints["worker_id"] is str

    def test_annotations_include_decision_phase_outputs(self) -> None:
        """Decision-phase fields model allow/skip/block/security/trade sizing results."""
        hints = get_type_hints(ProcessingResult, include_extras=False)

        assert hints["should_process"] is bool
        assert _is_optional_of(hints["skip_reason"], str)
        assert _is_optional_of(hints["block_reason"], str)
        assert _is_optional_of(hints["security_result"], _is_dict_str_any)
        assert _is_optional_of(hints["trade_size"], Decimal)

    def test_annotations_include_execution_phase_state(self) -> None:
        """Execution-phase state includes reservation/execution outcome and receipts."""
        hints = get_type_hints(ProcessingResult, include_extras=False)

        assert hints["reservation_succeeded"] is bool
        assert _is_optional_of(hints["reservation_id"], int)
        assert _is_optional_of(hints["reservation_rolled_back"], bool)
        assert _is_optional_of(hints["reserved_amount"], Decimal)
        assert _is_optional_of(hints["intent_id"], str)

        assert hints["execution_success"] is bool
        assert _is_optional_of(hints["execution_receipt"], _is_dict_str_any)
        assert _is_optional_of(hints["execution_error"], str)
        assert _is_optional_of(hints["tx_signature"], str)
        assert _is_optional_of(hints["entry_fx_rate"], Decimal)
        assert _is_optional_of(hints["entry_fx_estimated"], bool)

    def test_annotations_include_failure_classification(self) -> None:
        """Failure classification distinguishes permanent/critical failures with reasons."""
        hints = get_type_hints(ProcessingResult, include_extras=False)

        assert hints["permanent_failure"] is bool
        assert _is_optional_of(hints["permanent_reason"], str)
        assert hints["critical_failure"] is bool

    def test_can_construct_processing_result_happy_path(self) -> None:
        """TypedDict is compatible with normal dict construction at runtime."""
        result: ProcessingResult = {
            "prediction": {"id": 1, "score": "0.9"},
            "pool_address": "pool",
            "worker_id": "worker-1",
            "should_process": True,
            "reservation_succeeded": True,
            "reserved_amount": Decimal("25"),
            "intent_id": "intent-1",
            "execution_success": True,
            "execution_receipt": {"tx_sig": "sig"},
            "tx_signature": "sig",
            "permanent_failure": False,
            "critical_failure": False,
        }
        assert result["should_process"] is True
        assert result["reserved_amount"] == Decimal("25")
