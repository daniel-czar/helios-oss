# helios/decoders/raydium_layouts.py
"""Centralized layout definitions for Raydium protocols.

These small dataclasses capture on-chain byte offsets so decoders can avoid
hard-coded literals. Tests should import the same constants to lock contracts
against drift.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple


@dataclass(frozen=True)
class AMMLayout:
    """Byte offsets for Raydium V4 AMM pool state decoding (32-byte pubkeys)."""

    status_off: int
    nonce_off: int
    base_vault_off: int
    quote_vault_off: int
    base_mint_off: int
    quote_mint_off: int
    lp_mint_off: int
    open_orders_off: int
    market_off: int
    market_program_off: int
    target_orders_off: int
    amm_owner_off: int


@dataclass(frozen=True)
class CLMMLayout:
    """Offsets and sizes for Raydium CLMM pool state decoding."""

    sqrt_price_x64: Tuple[int, int]
    liquidity: Tuple[int, int]
    tick_current: Tuple[int, int]
    tick_spacing: Tuple[int, int]
    token_vault_0_off: int
    token_vault_1_off: int


@dataclass(frozen=True)
class FeeRegion:
    """Offsets for Raydium V4 AMM fee numerators/denominators (u64 LE).

    Region spans 128..192 with 8 contiguous u64 values:
      num0 @128, den0 @136, num1 @144, den1 @152, num2 @160, den2 @168, num3 @176, den3 @184
    """

    num0_off: int
    den0_off: int
    num1_off: int
    den1_off: int
    num2_off: int
    den2_off: int
    num3_off: int
    den3_off: int


# Raydium V4 (AMM) Offsets - empirically verified
RAYDIUM_AMM_V4_LAYOUT = AMMLayout(
    status_off=0,
    nonce_off=8,
    base_vault_off=336,
    quote_vault_off=368,
    base_mint_off=400,
    quote_mint_off=432,
    lp_mint_off=464,
    open_orders_off=496,
    market_off=528,
    market_program_off=560,
    target_orders_off=592,
    amm_owner_off=688,
)

# Raydium V4 fee region (empirically observed)
RAYDIUM_AMM_V4_FEE_REGION = FeeRegion(
    num0_off=128,
    den0_off=136,
    num1_off=144,
    den1_off=152,
    num2_off=160,
    den2_off=168,
    num3_off=176,
    den3_off=184,
)

# Raydium CLMM Offsets — empirical layout (anchors + sqrt)
# Notes:
# - sqrt_price_x64 @ (253, 16) (Q64.64) — validated on current live committee pools
# - token_vault_0_off = 137 (token0 vault; WSOL on sampled pairs)
# - token_vault_1_off = 169 (token1 vault; pair token on sampled pairs)
# - liquidity/tick fields left as (0, 0) placeholders (not used by registry wiring)
RAYDIUM_CLMM_LAYOUT = CLMMLayout(
    sqrt_price_x64=(253, 16),
    liquidity=(0, 0),
    tick_current=(0, 0),
    tick_spacing=(0, 0),
    token_vault_0_off=137,
    token_vault_1_off=169,
)
