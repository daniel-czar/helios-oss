"""
Centralized layout definitions for Orca protocols.

These dataclasses capture on-chain byte offsets for Orca Whirlpool
concentrated liquidity pools.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class OrcaWhirlpoolLayout:
    """Byte offsets for Orca Whirlpool concentrated liquidity pool state.

    Based on the official Rust struct definition:
    https://github.com/orca-so/whirlpools/blob/main/programs/whirlpool/src/state/whirlpool.rs

    Offsets verified through on-chain account analysis.
    """

    discriminator_offset: int = 0  # 8-byte account discriminator
    whirlpools_config_offset: int = 8  # Config pubkey
    tick_spacing_offset: int = 41  # u16
    fee_rate_offset: int = 45  # u16 (basis points)
    liquidity_offset: int = 49  # u128
    sqrt_price_x64_offset: int = 65  # u128 Q64.64 fixed-point sqrt price
    tick_current_offset: int = 81  # i32
    token_mint_a_offset: int = 101  # Token A mint pubkey
    token_vault_a_offset: int = 133  # Token A vault pubkey
    fee_growth_global_a_offset: int = 165  # u128
    token_mint_b_offset: int = 181  # Token B mint pubkey
    token_vault_b_offset: int = 213  # Token B vault pubkey
    fee_growth_global_b_offset: int = 245  # u128


# Orca Whirlpool layout singleton
ORCA_WHIRLPOOL_LAYOUT = OrcaWhirlpoolLayout()
