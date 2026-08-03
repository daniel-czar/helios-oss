# helios/schemas/pool_discovery.py
"""Pool discovery data structures for Initialize2 instruction parsing and validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Optional, List, Dict, Any


class PoolValidationStatus(Enum):
    """Pool validation states."""

    PENDING = "pending"
    VALID = "valid"
    INVALID_FREEZE = "invalid_freeze"
    INVALID_LIQUIDITY = "invalid_liquidity"
    INVALID_FEE = "invalid_fee"
    INVALID_MARKET = "invalid_market"
    INVALID_TRANSACTION = "invalid_transaction"
    ERROR = "error"


@dataclass(frozen=True)
class Initialize2Instruction:
    """Parsed Initialize2 instruction data (26 bytes)."""

    discriminator: int  # byte 0 (must be 0x01)
    nonce: int  # byte 1 (PDA bump seed)
    open_time: int  # bytes 2-9 (UTC timestamp)
    init_pc_amount: int  # bytes 10-17 (quote token, base units)
    init_coin_amount: int  # bytes 18-25 (base token, base units)


@dataclass(frozen=True)
class PoolAccounts:
    """Extracted accounts from Initialize2 instruction (21 total)."""

    token_program: str  # index 0
    ata_token_program: str  # index 1
    system_program: str  # index 2
    rent_sysvar: str  # index 3
    pool_state: str  # index 4 (AMM pool PDA)
    amm_authority: str  # index 5
    amm_open_orders: str  # index 6
    lp_mint: str  # index 7
    base_mint: str  # index 8 (coin_mint)
    quote_mint: str  # index 9 (pc_mint)
    base_vault: str  # index 10 (coin_vault)
    quote_vault: str  # index 11 (pc_vault)
    amm_target_orders: str  # index 12
    amm_config: str  # index 13
    create_fee_destination: str  # index 14
    market_program: str  # index 15
    market: str  # index 16 (OpenBook market)
    user_wallet: str  # index 17 (pool creator)
    user_token_coin: str  # index 18
    user_token_pc: str  # index 19
    user_token_lp: str  # index 20


@dataclass
class DiscoveredPoolEnhanced:
    """Enhanced pool discovery with full parsing."""

    # Basic identification
    pool_id: str  # Pool state account address
    program_id: str  # Raydium program (V4 AMM)
    init_tx: str  # Transaction signature

    # Timing
    open_slot: int
    open_time: datetime
    discovered_at: datetime

    # Token configuration
    base_mint: str
    quote_mint: str
    base_vault: str
    quote_vault: str
    lp_mint: str

    # Initial liquidity
    init_base_amount: int  # Base units
    init_quote_amount: int  # Base units
    init_base_ui: Decimal  # UI units (with decimals)
    init_quote_ui: Decimal  # UI units (with decimals)

    # Associated data
    market_id: str  # OpenBook market
    creator_wallet: str
    creation_fee: Decimal  # SOL paid

    # Validation
    validation_status: PoolValidationStatus = PoolValidationStatus.PENDING
    validation_errors: List[str] = field(default_factory=list)

    # Token metadata (populated async)
    base_symbol: Optional[str] = None
    quote_symbol: Optional[str] = None
    base_decimals: Optional[int] = None
    quote_decimals: Optional[int] = None
    base_freeze_authority: Optional[str] = None
    quote_freeze_authority: Optional[str] = None


@dataclass
class TransactionParseResult:
    """Result of parsing a pool initialization transaction."""

    success: bool
    pool: Optional[DiscoveredPoolEnhanced] = None
    error: Optional[str] = None
    raw_data: Optional[Dict[str, Any]] = None
