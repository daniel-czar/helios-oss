# helios/schemas/unique_traders.py
"""Data structures for tracking unique traders per pool with HyperLogLog sketches."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Set, Optional, List
from enum import Enum


class AddressType(Enum):
    USER = "user"
    PROGRAM = "program"
    SYSTEM = "system"
    EXCLUDED = "excluded"


@dataclass
class TraderWindow:
    pool_id: str
    window_start: datetime
    window_end: datetime
    window_type: str  # '15s' or '24h'
    unique_addresses: Set[str] = field(default_factory=set)
    unique_count: int = 0
    new_traders: int = 0
    hll_sketch: Optional[bytes] = None
    processed_transactions: int = 0
    last_update: Optional[datetime] = None
    # Observability / memory guardrail markers
    capped: bool = False
    cap_dropped_count: int = 0
    addresses_cleared: bool = False


@dataclass
class PoolTraderState:
    pool_id: str
    current_15s_window: Optional[TraderWindow] = None
    rolling_24h_windows: List[TraderWindow] = field(default_factory=list)
    hll_24h_sketch: Optional[object] = None
    all_time_traders: Optional[Set[str]] = None
    use_all_time_tracking: bool = False
    unique_traders_15s: int = 0
    unique_traders_24h: int = 0
    use_hll_for_24h: bool = False
    memory_limit_mb: int = 100


@dataclass
class TransactionWithTrader:
    signature: str
    slot: int
    timestamp: datetime
    pool_id: str
    fee_payer: str
    is_valid_trader: bool
    address_type: AddressType
    transaction_count_by_trader: Optional[int] = None
    is_bot_likely: Optional[bool] = None


SYSTEM_ADDRESSES = {
    "11111111111111111111111111111111",  # System Program
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",  # SPL Token Program
    "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL",  # Associated Token Program
    "SysvarRent111111111111111111111111111111111",  # Rent Sysvar
    "SysvarC1ock11111111111111111111111111111111",  # Clock Sysvar
    "ComputeBudget111111111111111111111111111111",  # Compute Budget Program
}
