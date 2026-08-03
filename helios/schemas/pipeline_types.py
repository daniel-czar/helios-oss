# helios/schemas/pipeline_types.py
"""Type definitions for the RPC pipeline data structures."""

from typing import TypedDict, Optional
from decimal import Decimal
from datetime import datetime


class TimeseriesSnapshotRow(TypedDict, total=False):
    """Snapshot row for pool_timeseries persistence."""

    # Required fields
    pool_address: str
    timestamp: datetime
    slot: int

    # Price/TVL fields
    token1_price_vs_token2: Optional[Decimal]
    liquidity_usd: Optional[Decimal]

    # Enrichment fields (added by PersistenceStage)
    volume_15s_usd: Optional[Decimal]
    buy_volume_15s_usd: Optional[Decimal]
    sell_volume_15s_usd: Optional[Decimal]
    volume_24h: Optional[Decimal]
    tx_count_15s: Optional[int]
    transaction_count_24h: Optional[int]
    unique_traders_15s: Optional[int]
    unique_traders_24h: Optional[int]

    # Metadata
    collection_method: Optional[str]
    lifecycle_code: Optional[int]
