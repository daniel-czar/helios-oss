"""Orca Whirlpool pool state decoder.

Orca Whirlpool is a concentrated liquidity AMM similar to Uniswap V3.
This decoder extracts token mints and vault addresses for reserve calculation.

Notes:
    This module intentionally avoids external base58 dependencies (e.g. `base58`)
    and uses a small built-in encoder, mirroring `helios.decoders.raydium_amm`.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Mapping, Optional

from helios.decoders.orca_layouts import ORCA_WHIRLPOOL_LAYOUT

_B58_ALPHABET = b"123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _b58encode(b: bytes) -> str:
    """Base58-encode raw bytes (no checksum).

    Args:
        b: Raw 32-byte pubkey bytes (or any byte string).

    Returns:
        Base58-encoded string.
    """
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
class WhirlpoolPoolState:
    """Orca Whirlpool pool state (concentrated liquidity)."""

    pool_id: str
    token_mint_a: str
    token_vault_a: str
    token_mint_b: str
    token_vault_b: str
    sqrt_price_x64: Optional[int] = None  # Q64.64 fixed-point sqrt price

    @property
    def base_vault(self) -> str:
        """Get base token vault (token A)."""
        return self.token_vault_a

    @property
    def quote_vault(self) -> str:
        """Get quote token vault (token B)."""
        return self.token_vault_b


def parse_whirlpool_pool_state_b64(
    pool_id: str,
    data_b64: str,
    *,
    offsets: Mapping[str, int] | None = None,
) -> Optional[WhirlpoolPoolState]:
    """Parse Orca Whirlpool pool state from base64-encoded account data.

    Args:
        pool_id: Pool account public key (base58), used for reference only.
        data_b64: Base64-encoded account data (RPC 'base64' encoding).
        offsets: Optional vault-offset aliases used by the snapshot-stage
            registry so Orca can share the CLMM decoder call shape.

    Returns:
        Parsed `WhirlpoolPoolState` on success, otherwise `None`.
    """
    try:
        raw_bytes = base64.b64decode(data_b64)

        # Check minimum size
        if len(raw_bytes) < 245:  # Minimum to contain all required fields
            return None

        vault_a_offset = ORCA_WHIRLPOOL_LAYOUT.token_vault_a_offset
        vault_b_offset = ORCA_WHIRLPOOL_LAYOUT.token_vault_b_offset
        if offsets:
            vault_a_offset = int(offsets.get("token_vault_0_off", vault_a_offset))
            vault_b_offset = int(offsets.get("token_vault_1_off", vault_b_offset))

        # Extract pubkeys using discovered offsets
        token_mint_a = _b58encode(
            raw_bytes[
                ORCA_WHIRLPOOL_LAYOUT.token_mint_a_offset : ORCA_WHIRLPOOL_LAYOUT.token_mint_a_offset
                + 32
            ]
        )

        token_vault_a = _b58encode(raw_bytes[vault_a_offset : vault_a_offset + 32])

        token_mint_b = _b58encode(
            raw_bytes[
                ORCA_WHIRLPOOL_LAYOUT.token_mint_b_offset : ORCA_WHIRLPOOL_LAYOUT.token_mint_b_offset
                + 32
            ]
        )

        token_vault_b = _b58encode(raw_bytes[vault_b_offset : vault_b_offset + 32])

        # Extract sqrt price at offset 65
        sqrt_price_x64 = None
        offset = ORCA_WHIRLPOOL_LAYOUT.sqrt_price_x64_offset
        if offset + 16 <= len(raw_bytes):
            sqrt_price_x64 = int.from_bytes(
                raw_bytes[offset : offset + 16], byteorder="little"
            )

        return WhirlpoolPoolState(
            pool_id=pool_id,
            token_mint_a=token_mint_a,
            token_vault_a=token_vault_a,
            token_mint_b=token_mint_b,
            token_vault_b=token_vault_b,
            sqrt_price_x64=sqrt_price_x64,
        )

    except Exception:
        return None
