# helios/schemas/volume.py
"""Swap transaction and volume window data structures for aggregation and persistence."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import IntEnum
from typing import Optional, List, Set, Dict, Any, Literal


class SwapDirection(IntEnum):
    """Swap direction from ray_log."""

    BASE_TO_QUOTE = 1  # Selling base token for quote
    QUOTE_TO_BASE = 2  # Buying base token with quote


class InstructionType(IntEnum):
    """Raydium AMM V4 instruction types."""

    DEPOSIT = 3
    WITHDRAW = 4
    SWAP_BASE_IN = 9
    SWAP_BASE_OUT = 11


@dataclass(frozen=True)
class SwapInstruction:
    """Parsed swap instruction data."""

    discriminator: int
    instruction_type: InstructionType
    # For SwapBaseIn
    amount_in: Optional[int] = None  # Base units
    minimum_amount_out: Optional[int] = None  # Base units
    # For SwapBaseOut
    max_amount_in: Optional[int] = None  # Base units
    amount_out: Optional[int] = None  # Base units


@dataclass(frozen=True)
class SwapLogEntry:
    """Parsed ray_log swap entry (57 bytes)."""

    log_type: int  # 3=SwapBaseIn, 4=SwapBaseOut
    # Common fields
    direction: SwapDirection
    user_source: int
    pool_coin_after: int  # Base reserves as logged by ray_log (pre-swap for Raydium V4)
    pool_pc_after: int  # Quote reserves as logged by ray_log (pre-swap for Raydium V4)
    # SwapBaseIn specific
    amount_in: Optional[int] = None
    minimum_out: Optional[int] = None
    out_amount: Optional[int] = None  # Actual output
    # SwapBaseOut specific
    max_in: Optional[int] = None
    amount_out_requested: Optional[int] = None
    deduct_in: Optional[int] = None  # Actual input


@dataclass
class SwapTransaction:
    """Complete swap transaction data."""

    signature: str
    slot: int
    timestamp: datetime
    pool_id: str
    instruction_type: InstructionType

    # Token info
    base_mint: str
    quote_mint: str
    base_decimals: int
    quote_decimals: int

    # Swap amounts (base units)
    input_amount_raw: int
    output_amount_raw: int

    # UI amounts
    input_amount_ui: Decimal
    output_amount_ui: Decimal

    # Direction
    direction: SwapDirection
    input_token: str  # 'base' or 'quote'
    output_token: str  # 'base' or 'quote'

    # Event identity within a signature (supports multi-pool/multi-hop txs)
    instruction_index: int = 0
    inner_instruction_index: int = -1
    index_source: Optional[Literal["outer", "inner", "vault_delta_first_match"]] = None

    # Pricing
    price_per_token: Optional[Decimal] = None
    volume_usd: Optional[Decimal] = None

    # Optional pool reserves (raw). vault_source says where they came from:
    # postTokenBalances holds true post-swap balances; ray_log holds the
    # pre-swap reserves despite the field names.
    pool_coin_after: Optional[int] = None  # Base reserve
    pool_pc_after: Optional[int] = None  # Quote reserve
    # Provenance for reserve fields (e.g., "postTokenBalances", "ray_log", "none")
    vault_source: Optional[str] = None

    # Metadata
    trader_wallet: Optional[str] = None
    fee_amount: Optional[Decimal] = None
    slippage: Optional[Decimal] = None

    # Validation
    is_valid: bool = True
    validation_errors: List[str] = field(default_factory=list)


@dataclass
class VolumeWindow:
    """Volume aggregation window."""

    pool_id: str
    window_start: datetime
    window_end: datetime
    window_type: str  # '15s' or '24h'

    # Transaction counts
    swap_count: int = 0
    unique_traders: int = 0

    # Volume metrics (all in base units initially)
    volume_base_raw: int = 0
    volume_quote_raw: int = 0

    # USD volumes
    volume_usd: Decimal = Decimal(0)

    # Directional breakdown
    buy_volume_usd: Decimal = Decimal(0)  # Quote→Base
    sell_volume_usd: Decimal = Decimal(0)  # Base→Quote

    # Price at window close
    closing_price: Optional[Decimal] = None

    # Individual swaps (for 15s windows)
    swaps: List[SwapTransaction] = field(default_factory=list)

    # Internal set of trader wallets for unique trader counting
    unique_trader_ids: Set[str] = field(default_factory=set)

    # Last swap in this window for reserve-based liquidity calculation
    last_swap_in_window: Optional[Dict[str, Any]] = None


@dataclass
class PoolVolumeState:
    """Current volume state for a pool."""

    pool_id: str

    # Current 15-second window
    current_15s_window: Optional[VolumeWindow] = None

    # 24-hour rolling window (list of closed 15s buckets)
    rolling_24h_buckets: List[VolumeWindow] = field(default_factory=list)

    # Aggregated 24h metrics
    volume_24h_usd: Decimal = Decimal(0)
    swap_count_24h: int = 0

    # Last update
    last_update: Optional[datetime] = None

    # Last observed swap timestamp (tz-aware UTC when available)
    last_swap_ts: Optional[datetime] = None
