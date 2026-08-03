# helios/decoders/raydium_cpmm.py
"""Raydium CPMM (Constant Product AMM) pool state decoder.

Decodes on-chain account state for Raydium CPMM pools to extract vault
addresses, mints, and other fields needed by the snapshotter.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional
import base64

from helios.decoders.common import b58encode


@dataclass(frozen=True)
class CPMMPoolState:
    """Minimal Raydium CPMM pool state required by snapshotter.

    Fields:
        pool_id:     Pool state account address (base58).
        base_vault:  token_0_vault (SPL token account pubkey).
        quote_vault: token_1_vault (SPL token account pubkey).
        base_mint:   token_0_mint (mint pubkey).
        quote_mint:  token_1_mint (mint pubkey).
        lp_mint:     LP token mint (optional).
        amm_config:  Shared config PDA (optional; not used in MVP).
        pool_creator:Pool creator/authority PDA (optional; not used in MVP).
    """

    pool_id: str
    base_vault: str
    quote_vault: str
    base_mint: str
    quote_mint: str
    lp_mint: Optional[str] = None
    amm_config: Optional[str] = None
    pool_creator: Optional[str] = None


def parse_raydium_cpmm_pool_state_b64(pool_id: str, b64_data: str) -> CPMMPoolState:
    """Parse a Raydium CPMM pool account from base64-encoded data.

    Layout (empirical):
      0..8    Anchor discriminator
      8..40   amm_config pubkey (shared config PDA)
      40..72  pool_creator/authority pubkey (per-pool; System-owned PDA)
      72..104 token_0_vault
      104..136 token_1_vault
      136..168 lp_mint
      168..200 token_0_mint
      200..232 token_1_mint
      (counters/status/reserved follow — not needed for MVP decoder)
    """
    raw = base64.b64decode(b64_data)
    # Minimum length to safely read all required pubkeys (up to 200..232)
    if len(raw) < 232:
        raise ValueError(f"CPMM account too short: {len(raw)} bytes")
    buf = memoryview(raw)

    def _pk(off: int) -> str:
        end = off + 32
        if end > len(buf):
            return ""
        return b58encode(bytes(buf[off:end]))

    def _maybe_pk(off: int) -> Optional[str]:
        end = off + 32
        if end > len(buf):
            return None
        segment = bytes(buf[off:end])
        if not any(segment):
            return None
        return b58encode(segment)

    amm_config = _maybe_pk(8)
    pool_creator = _maybe_pk(40)

    base_vault = _pk(72)
    quote_vault = _pk(104)
    lp_mint = _maybe_pk(136)
    base_mint = _pk(168)
    quote_mint = _pk(200)

    return CPMMPoolState(
        pool_id=pool_id,
        base_vault=base_vault,
        quote_vault=quote_vault,
        base_mint=base_mint,
        quote_mint=quote_mint,
        lp_mint=lp_mint,
        amm_config=amm_config,
        pool_creator=pool_creator,
    )
