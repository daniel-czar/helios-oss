# helios/backfill/registry.py
"""Decoder registry factory for creating pool-specific swap parsers by DEX type."""

from __future__ import annotations

from typing import Callable, Dict, Optional

from helios.backfill.decoders.interfaces import SwapDecoder
from helios.backfill.decoders.raydium_v4 import RaydiumV4SwapDecoder
from helios.backfill.decoders.meteora_damm_v2 import MeteoraDammV2SwapDecoder
from helios.backfill.decoders.pumpswap import PumpswapSwapDecoder
from helios.backfill.decoders.raydium_cpmm import RaydiumCPMMSwapDecoder
from helios.backfill.decoders.raydium_clmm import RaydiumCLMMSwapDecoder


DecoderFactory = Callable[[str, str, str, int, int, str, str], SwapDecoder]


_DECODE_MAP: Dict[str, DecoderFactory] = {
    "raydium_v4": RaydiumV4SwapDecoder,
    "meteora": MeteoraDammV2SwapDecoder,
    "pumpswap": PumpswapSwapDecoder,
    "raydium_cpmm": RaydiumCPMMSwapDecoder,
    "raydium_clmm": RaydiumCLMMSwapDecoder,
}


def make_decoder(
    dex_type: str,
    *,
    pool_id: str,
    base_mint: str,
    quote_mint: str,
    base_decimals: int,
    quote_decimals: int,
    base_vault: str = "",
    quote_vault: str = "",
) -> Optional[SwapDecoder]:
    cls = _DECODE_MAP.get(dex_type)
    if not cls:
        return None
    return cls(
        pool_id,
        base_mint,
        quote_mint,
        base_decimals,
        quote_decimals,
        base_vault,
        quote_vault,
    )
