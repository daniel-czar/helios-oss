# helios/trading/schemas/prediction_signal.py
"""Type definitions for prediction signals from predictions_outbox."""

from typing import TypedDict, Optional, List
from decimal import Decimal
from datetime import datetime


class PredictionSignal(TypedDict, total=False):
    """Prediction signal from predictions_outbox."""

    # Required fields
    pool_address: str
    main_token_address: str
    buy_probability: Optional[float]  # Converted to Decimal at decision time
    buy_prediction_set: List[int]

    # Enrichment fields
    frontier_model_version: Optional[str]
    exit_bucket: Optional[int]
    exit_model_version: Optional[str]
    exit_policy_id: Optional[str]
    exit_policy_version: Optional[str]
    exit_target_multiple: Optional[float]
    exit_max_hold_seconds: Optional[int]
    feature_hash_t15: Optional[str]
    feature_hash_t30: Optional[str]
    entry_liquidity_usd: Optional[float]

    # Pool metadata (from JOIN)
    quote_mint: Optional[str]
    program_id: Optional[str]

    # Timestamps
    ts_utc: Optional[datetime]
    creation_time: Optional[datetime]

    # Reservation tracking
    reserved_amount_usd: Optional[Decimal]
    in_flight: Optional[bool]
    claimed_by: Optional[str]
