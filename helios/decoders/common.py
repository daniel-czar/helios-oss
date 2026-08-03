# helios/decoders/common.py
"""Shared decoder utilities for Raydium and snapshot classification.

Avoids duplication of base58, SPL amount parsing, and vault owner checks.
"""
from __future__ import annotations

import base64
from typing import Iterable

from helios.constants import TOKEN_PROGRAM_ID, TOKEN_2022_PROGRAM_ID


_B58_ALPHABET = b"123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58encode(data: bytes) -> str:
    """Minimal base58 encoder (no checksum), suitable for pubkeys.

    Avoid depending on external libraries in decoder hot paths.
    """
    if not data:
        return ""
    n = int.from_bytes(data, "big")
    out = bytearray()
    while n > 0:
        n, r = divmod(n, 58)
        out.append(_B58_ALPHABET[r])
    # Preserve leading zeros
    pad = 0
    for ch in data:
        if ch == 0:
            pad += 1
        else:
            break
    out.extend(_B58_ALPHABET[0] for _ in range(pad))
    return bytes(reversed(out or b"1")).decode()


def parse_spl_amount(b64_data: str, *, off: int = 64, size: int = 8) -> int:
    """Parse SPL/Token-2022 account amount (u64 little-endian) from base64.

    The base layout for Token and Token-2022 share the first 165 bytes; offset 64
    contains the amount field as u64 LE.
    """
    buf = memoryview(base64.b64decode(b64_data))
    end = off + size
    if end > len(buf):
        raise ValueError("SPL Token account data too short for amount parsing")
    return int.from_bytes(buf[off:end], "little", signed=False)


def is_allowed_vault_owner(
    owner: str | None, allowed: Iterable[str] | None = None
) -> bool:
    """Check if a vault account owner is an allowed token program.

    Defaults to allowing both the legacy SPL Token program and Token-2022.
    """
    if owner is None:
        return False
    allowed_set = (
        set(allowed)
        if allowed is not None
        else {TOKEN_PROGRAM_ID, TOKEN_2022_PROGRAM_ID}
    )
    return owner in allowed_set
