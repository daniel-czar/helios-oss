# helios/decoders/raydium_amm.py
"""Raydium AMM V4 pool state decoder.

Typed stubs for Raydium AMM/CPMM pool state decoding and vault amount parsing.
This file intentionally avoids external dependencies and uses verified layout slices.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional
from helios.decoders.raydium_layouts import (
    RAYDIUM_AMM_V4_LAYOUT,
    RAYDIUM_AMM_V4_FEE_REGION,
)

# --- Minimal Base58 encoder (so we don't depend on external libs here) ---
_B58_ALPHABET = b"123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _b58encode(b: bytes) -> str:
    n = int.from_bytes(b, "big")
    res = bytearray()
    while n > 0:
        n, r = divmod(n, 58)
        res.append(_B58_ALPHABET[r])
    pad = 0
    for ch in b:
        if ch == 0:
            pad += 1
        else:
            break
    res.extend(_B58_ALPHABET[0] for _ in range(pad))
    return bytes(reversed(res or b"1")).decode()


@dataclass(frozen=True)
class AMMPoolState:
    """Minimal Raydium AMM/CPMM pool state for downstream features.

    Fields:
        pool_id:     The pool state account address (base58).
        base_vault:  SPL Token account pubkey holding base token liquidity.
        quote_vault: SPL Token account pubkey holding quote token liquidity.
        lp_mint:     Liquidity token mint pubkey (optional).
        base_mint:   Base token mint pubkey (optional; diagnostics/validation).
        quote_mint:  Quote token mint pubkey (optional; diagnostics/validation).
        fee_bps:     Fee in basis points (optional).
        authority:   PDA/authority for the vaults (optional).

    Keep only what your pipeline needs for price/TVL math.
    """

    pool_id: str
    base_vault: str
    quote_vault: str
    lp_mint: Optional[str] = None
    base_mint: Optional[str] = None
    quote_mint: Optional[str] = None
    fee_bps: Optional[int] = None
    authority: Optional[str] = None


def parse_amm_pool_state_b64(pool_id: str, b64_data: str) -> AMMPoolState:
    """Parse a Raydium AMM v4 pool state account from base64-encoded data.

    Offsets (Raydium AMM v4, empirically verified):
      - poolCoinTokenAccount  (base vault)  @ [336..368)
      - poolPcTokenAccount    (quote vault) @ [368..400)
      - lpMintAddress                       @ [464..496)

    Args:
        pool_id:  The pool state account address (base58), for reference.
        b64_data: Base64-encoded account data (RPC 'base64' encoding).

    Returns:
        AMMPoolState with base/quote vaults and optional lp_mint populated.

    Raises:
        ValueError: If the account data is too short to contain required fields.
    """
    import base64

    raw = base64.b64decode(b64_data)
    layout = RAYDIUM_AMM_V4_LAYOUT
    required_end = (
        max(
            layout.base_vault_off,
            layout.quote_vault_off,
            layout.base_mint_off,
            layout.quote_mint_off,
        )
        + 32
    )
    if len(raw) < required_end:
        raise ValueError(
            f"Raydium AMM v4 account too short (pool={pool_id} len={len(raw)} need>={required_end})"
        )

    buf = memoryview(raw)

    def _safe_pubkey(off: int) -> str:
        end = off + 32
        if end > len(buf):
            return ""
        return _b58encode(bytes(buf[off:end]))

    # Use centralized layout offsets (avoids magic numbers)
    base_vault = _safe_pubkey(layout.base_vault_off)
    quote_vault = _safe_pubkey(layout.quote_vault_off)
    lp_off = layout.lp_mint_off
    lp_mint_b58 = _safe_pubkey(lp_off)
    lp_slice = raw[lp_off : lp_off + 32] if len(raw) >= (lp_off + 32) else b""
    lp_mint = lp_mint_b58 if any(lp_slice) else None
    # Optional diagnostic fields for validation/tracing
    base_mint = _safe_pubkey(layout.base_mint_off)
    quote_mint = _safe_pubkey(layout.quote_mint_off)

    return AMMPoolState(
        pool_id=pool_id,
        base_vault=base_vault,
        quote_vault=quote_vault,
        lp_mint=lp_mint,
        base_mint=base_mint,
        quote_mint=quote_mint,
        fee_bps=None,
        authority=None,
    )


def parse_vault_amount_b64(b64_data: str) -> int:
    """Parse SPL Token account amount (u64 little-endian) from base64.

    Reads the standard SPL Token account *base* layout (first 165 bytes):
        offset 64..71 = amount (u64 LE)
    Works for Token and Token-2022 because the first 165 bytes match.

    Returns:
        Integer amount in *base units* (not adjusted for decimals).
    """
    import base64

    buf = memoryview(base64.b64decode(b64_data))
    if len(buf) < 72:
        raise ValueError("SPL Token account data too short for amount parsing")
    return int.from_bytes(buf[64:72], "little", signed=False)


@dataclass(frozen=True)
class V4Fees:
    num0: int
    den0: int
    num1: int
    den1: int
    num2: int
    den2: int
    num3: int
    den3: int

    def as_bps(self) -> list[Optional[int]]:
        """Return fee components as basis points where possible (floor division).

        Uses 10000 base (1 bps = 0.01%). Returns None for zero/invalid denominators.
        """
        out: list[Optional[int]] = []
        pairs = [
            (self.num0, self.den0),
            (self.num1, self.den1),
            (self.num2, self.den2),
            (self.num3, self.den3),
        ]
        for num, den in pairs:
            if den and den > 0:
                out.append(int((num * 10000) // den))
            else:
                out.append(None)
        return out


def parse_v4_fees_from_b64(b64_data: str) -> V4Fees:
    """Parse Raydium V4 fee region (numerators/denominators) from base64 pool state.

    Offsets per RAYDIUM_AMM_V4_FEE_REGION; values are u64 little-endian.
    """
    import base64

    raw = base64.b64decode(b64_data)
    buf = memoryview(raw)

    def _u64(off: int) -> int:
        end = off + 8
        if end > len(buf):
            raise ValueError("buffer too short for fee read")
        return int.from_bytes(buf[off:end], "little", signed=False)

    fr = RAYDIUM_AMM_V4_FEE_REGION
    return V4Fees(
        num0=_u64(fr.num0_off),
        den0=_u64(fr.den0_off),
        num1=_u64(fr.num1_off),
        den1=_u64(fr.den1_off),
        num2=_u64(fr.num2_off),
        den2=_u64(fr.den2_off),
        num3=_u64(fr.num3_off),
        den3=_u64(fr.den3_off),
    )
