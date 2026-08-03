# helios/backfill/decoders/raydium_clmm.py
"""Raydium CLMM swap decoder using vault balance deltas."""

from __future__ import annotations

from helios.backfill.decoders.vault_delta_base import VaultDeltaDecoder


class RaydiumCLMMSwapDecoder(VaultDeltaDecoder):
    """Raydium CLMM swap decoder using vault balance deltas.

    Program:
        CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK

    Pool account layout (1544 bytes, Anchor):
        73..105:  base_mint (token_0_mint)
        105..137: quote_mint (token_1_mint)
        137..169: base_vault (token_0_vault)
        169..201: quote_vault (token_1_vault)

    Vault pubkeys and mints are resolved from pool state via
    ``parse_clmm_pool_state_b64`` (and associated layout) before constructing
    this decoder.
    """

    PROGRAM_ID = "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK"

    def __init__(
        self,
        pool_id: str,
        base_mint: str,
        quote_mint: str,
        base_decimals: int,
        quote_decimals: int,
        base_vault: str,
        quote_vault: str,
    ) -> None:
        super().__init__(
            pool_id=pool_id,
            base_mint=base_mint,
            quote_mint=quote_mint,
            base_decimals=base_decimals,
            quote_decimals=quote_decimals,
            base_vault=base_vault,
            quote_vault=quote_vault,
        )
