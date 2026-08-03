# helios/backfill/decoders/raydium_cpmm.py
"""Raydium CPMM swap decoder using vault balance deltas."""

from __future__ import annotations

from helios.backfill.decoders.vault_delta_base import VaultDeltaDecoder
from helios.constants import RAYDIUM_CPMM_PROGRAM_DEFAULT


class RaydiumCPMMSwapDecoder(VaultDeltaDecoder):
    """Raydium CPMM swap decoder using vault balance deltas.

    Program:
        CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C

    Pool account layout (637 bytes, Anchor):
        72..104:  token_0_vault
        104..136: token_1_vault
        168..200: token_0_mint
        200..232: token_1_mint

    Vault pubkeys and mints are resolved from pool state via
    ``parse_raydium_cpmm_pool_state_b64`` before constructing this decoder.
    """

    PROGRAM_ID = RAYDIUM_CPMM_PROGRAM_DEFAULT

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
