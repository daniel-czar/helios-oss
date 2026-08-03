# helios/backfill/decoders/pumpswap.py
"""Pump.fun AMM swap decoder using vault balance deltas."""

from __future__ import annotations

from helios.backfill.decoders.vault_delta_base import VaultDeltaDecoder


class PumpswapSwapDecoder(VaultDeltaDecoder):
    """Pump.fun AMM swap decoder using vault balance deltas.

    Program:
        pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA

    Pool account layout (301 bytes):
        43..75:   wSOL mint (or base mint)
        75..107:  token mint (or quote mint)
        139..171: wSOL vault token account
        171..203: token vault token account

    Note:
        Vault pubkeys and mint orientation are resolved from pool state via
        ``parse_pumpswap_pool_state_b64`` before constructing this decoder.
    """

    PROGRAM_ID = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"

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
