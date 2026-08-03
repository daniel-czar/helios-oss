# helios/trading/schemas/processing.py
"""Type definitions for the Phase 2 -> Phase 3 trading pipeline contract."""

from decimal import Decimal
from typing import Any, TypedDict

from helios.trading.schemas.prediction_signal import PredictionSignal


class ProcessingResult(TypedDict, total=False):
    """Represents the outcome and state of processing a single prediction (Type-Safe).

    This TypedDict provides a structured contract for data flow between
    Phase 2 (Decide & Execute) and Phase 3 (Reconcile) of the trading worker.
    """

    # Core identifiers
    prediction: PredictionSignal
    pool_address: str
    worker_id: str

    # Decision Phase outcomes
    should_process: bool
    skip_reason: str | None
    block_reason: str | None
    security_result: dict[str, Any] | None
    trade_size: Decimal | None

    # Execution Phase state
    reservation_succeeded: bool
    reservation_id: int | None
    reservation_rolled_back: bool | None
    reserved_amount: Decimal | None
    intent_id: str | None
    settlement_mint: str | None
    execution_success: bool
    execution_receipt: dict[str, Any] | None
    execution_error: str | None
    tx_signature: str | None
    entry_fx_rate: Decimal | None
    entry_fx_estimated: bool | None

    # Failure classification
    permanent_failure: bool
    permanent_reason: str | None
    critical_failure: bool
