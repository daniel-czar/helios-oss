# helios/backfill/decoders/meteora_damm_v2.py
"""Meteora DAMM v2 swap decoder using vault balance deltas."""

from __future__ import annotations
from helios.backfill.decoders.vault_delta_base import VaultDeltaDecoder
from helios.constants import METEORA_DAMM_V2_PROGRAM_DEFAULT


class MeteoraDammV2SwapDecoder(VaultDeltaDecoder):
    """Meteora DAMM v2 swap decoder using vault balance deltas.

    Program:
        cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG

    Pool account layout (1112 bytes, empirical):
        168..200: base_mint
        200..232: quote_mint
        232..264: base_vault_token_account
        264..296: quote_vault_token_account

    Vault pubkeys and mints are resolved from pool state via
    ``parse_meteora_pool_state_b64`` before constructing this decoder.
    """

    PROGRAM_ID = METEORA_DAMM_V2_PROGRAM_DEFAULT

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
