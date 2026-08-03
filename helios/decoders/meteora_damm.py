# helios/decoders/meteora_damm.py
"""Meteora DAMM v2 pool state decoder.

Mirrors the Raydium decoders structure for plug-and-play usage in the pipeline.
Exposes base/quote vault token accounts, mints, and the official DAMM v2
sqrt-price fields used for executable spot-price derivation.

Notes:
- DAMM v2 spot price is tracked on-chain via ``sqrt_price``. Raw vault balances
  can drift materially from the live spot price because the pool supports
  concentrated ranges and fee mechanics.
- Additional moving u64 fields are exposed as a best-effort dict to support
  further labeling without hard-coding semantics here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple
import base64

from helios.decoders.common import b58encode


@dataclass(frozen=True)
class MeteoraDAMMLayout:
    """Byte offsets for Meteora DAMM v2 (pool state account).

    Offsets are aligned to Meteora's official DAMM v2 pool layout:
      - account discriminator @ [0..8)
      - token_a_mint          @ [168..200)
      - token_b_mint          @ [200..232)
      - token_a_vault         @ [232..264)
      - token_b_vault         @ [264..296)
      - sqrt_min_price        @ [424..440)
      - sqrt_max_price        @ [440..456)
      - sqrt_price            @ [456..472)

    Additional movers (u64) are made available via a best-effort dict; these
    offsets can be refined/labeled as research progresses.
    """

    base_mint_off: int = 168
    quote_mint_off: int = 200
    base_vault_off: int = 232
    quote_vault_off: int = 264
    sqrt_min_price_off: Tuple[int, int] = (424, 16)
    sqrt_max_price_off: Tuple[int, int] = (440, 16)
    sqrt_price_off: Tuple[int, int] = (456, 16)

    # Candidate moving u64 fields (activity observed on active pools)
    movers_u64: Tuple[int, ...] = (104, 120, 136, 400, 520, 584, 608)


@dataclass(frozen=True)
class MeteoraPoolState:
    """Minimal pool state used by downstream parsers/analytics.

    Fields:
        pool_id:     Pool account address (base58).
        base_vault:  SPL/Token-2022 token account pubkey holding base token.
        quote_vault: SPL/Token-2022 token account pubkey holding quote token.
        base_mint:   Base token mint pubkey.
        quote_mint:  Quote token mint pubkey.
        sqrt_min_price_x64_64: Raw u128 minimum sqrt price.
        sqrt_max_price_x64_64: Raw u128 maximum sqrt price.
        sqrt_price_x64_64:     Raw u128 current sqrt price.
        movers:      Best-effort mapping of u64 fields observed to move frequently.
    """

    pool_id: str
    base_vault: str
    quote_vault: str
    base_mint: Optional[str] = None
    quote_mint: Optional[str] = None
    sqrt_min_price_x64_64: Optional[int] = None
    sqrt_max_price_x64_64: Optional[int] = None
    sqrt_price_x64_64: Optional[int] = None
    movers: Optional[Dict[int, int]] = None  # offset -> u64 value

    @property
    def sqrt_bound_x64_64(self) -> Optional[int]:
        """Backward-compatible alias for older callers."""
        return self.sqrt_min_price_x64_64

    @property
    def sqrt_current_x64_64(self) -> Optional[int]:
        """Backward-compatible alias for older callers."""
        return self.sqrt_price_x64_64


def _read_u128(buf: memoryview, off: int) -> int:
    end = off + 16
    if end > len(buf):
        raise ValueError("buffer too short for u128 read")
    return int.from_bytes(buf[off:end], "little", signed=False)


def _read_u64(buf: memoryview, off: int) -> int:
    end = off + 8
    if end > len(buf):
        raise ValueError("buffer too short for u64 read")
    return int.from_bytes(buf[off:end], "little", signed=False)


def _read_pk(buf: memoryview, off: int) -> str:
    end = off + 32
    if end > len(buf):
        return ""
    return b58encode(bytes(buf[off:end]))


def parse_meteora_pool_state_b64(
    pool_id: str,
    b64_data: str,
    *,
    layout: MeteoraDAMMLayout | None = None,
) -> MeteoraPoolState:
    """Parse a Meteora DAMM v2 pool state from base64-encoded account data.

    Args:
        pool_id:   Pool state account address (base58).
        b64_data:  Base64-encoded account data from RPC (encoding='base64').
        layout:    Optional layout; defaults to Meteora's official pool offsets.

    Returns:
        MeteoraPoolState with core fields populated.
    """
    layout = layout or MeteoraDAMMLayout()
    raw = base64.b64decode(b64_data)
    buf = memoryview(raw)

    base_vault = _read_pk(buf, layout.base_vault_off)
    quote_vault = _read_pk(buf, layout.quote_vault_off)
    base_mint = _read_pk(buf, layout.base_mint_off)
    quote_mint = _read_pk(buf, layout.quote_mint_off)

    sqrt_min_price = (
        _read_u128(buf, layout.sqrt_min_price_off[0])
        if layout.sqrt_min_price_off
        else None
    )
    sqrt_max_price = (
        _read_u128(buf, layout.sqrt_max_price_off[0])
        if layout.sqrt_max_price_off
        else None
    )
    sqrt_price = (
        _read_u128(buf, layout.sqrt_price_off[0]) if layout.sqrt_price_off else None
    )

    movers: Dict[int, int] = {}
    for off in layout.movers_u64:
        try:
            movers[off] = _read_u64(buf, off)
        except Exception:
            # best-effort only
            continue

    return MeteoraPoolState(
        pool_id=pool_id,
        base_vault=base_vault,
        quote_vault=quote_vault,
        base_mint=base_mint,
        quote_mint=quote_mint,
        sqrt_min_price_x64_64=sqrt_min_price,
        sqrt_max_price_x64_64=sqrt_max_price,
        sqrt_price_x64_64=sqrt_price,
        movers=movers,
    )
