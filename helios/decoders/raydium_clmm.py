# helios/decoders/raydium_clmm.py
"""Raydium CLMM (Concentrated Liquidity Market Maker) pool state decoder.

Typed stubs for Raydium CLMM pool state decoding with verified layout positions.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Dict, Any
from helios.decoders.common import b58encode
from helios.decoders.raydium_layouts import RAYDIUM_CLMM_LAYOUT


@dataclass(frozen=True)
class CLMMPoolState:
    """Minimal CLMM state used by pricing/TVL approximations.

    Fields:
        pool_id:         Pool state account address (base58).
        sqrt_price_x64:  Current sqrt price (Q64.64).
        liquidity:       In-range liquidity (u128/Q64.64 depending on layout).
        tick_current:    Current initialized tick index.
        tick_spacing:    Tick spacing parameter.
        fee_rate:        Swap fee in ppm/1e6 (optional).
    """

    pool_id: str
    sqrt_price_x64: int
    liquidity: int
    tick_current: int
    tick_spacing: int
    fee_rate: Optional[int] = None
    base_vault: Optional[str] = None
    quote_vault: Optional[str] = None


def parse_clmm_pool_state_b64(
    pool_id: str, b64_data: str, *, offsets: dict | None = None
) -> CLMMPoolState:
    """Parse a CLMM pool state account from base64-encoded data.

    Args:
        pool_id:   The account's base58 address (for convenience).
        b64_data:  Base64-encoded account data (RPC 'base64' encoding).
    Returns:
        CLMMPoolState with core fields populated.

    Implementation notes:
        - Replace the placeholder offsets below with your verified layout.
        - sqrt_price_x64 and liquidity are typically stored as u128/Q64.64.
    """
    import base64

    buf = memoryview(base64.b64decode(b64_data))

    # TODO: Replace with actual offsets/sizes. If 'offsets' provided, honor them.
    sqrt_price_x64 = 0
    liquidity = 0
    tick_current = 0
    tick_spacing = 0
    base_vault: Optional[str] = None
    quote_vault: Optional[str] = None
    # Provide defaults from the empirical layout when offsets are not supplied
    eff: Dict[str, Any] = {}
    if offsets and isinstance(offsets, dict):
        eff.update(offsets)
    else:
        try:
            if RAYDIUM_CLMM_LAYOUT is not None:
                eff.update(
                    {
                        "sqrt_price_x64": getattr(
                            RAYDIUM_CLMM_LAYOUT, "sqrt_price_x64", None
                        ),
                        "liquidity": getattr(RAYDIUM_CLMM_LAYOUT, "liquidity", None),
                        "tick_current": getattr(
                            RAYDIUM_CLMM_LAYOUT, "tick_current", None
                        ),
                        "tick_spacing": getattr(
                            RAYDIUM_CLMM_LAYOUT, "tick_spacing", None
                        ),
                        "token_vault_0_off": getattr(
                            RAYDIUM_CLMM_LAYOUT, "token_vault_0_off", None
                        ),
                        "token_vault_1_off": getattr(
                            RAYDIUM_CLMM_LAYOUT, "token_vault_1_off", None
                        ),
                    }
                )
        except Exception:
            pass

    if eff:
        try:
            sp = eff.get("sqrt_price_x64")
            if sp is not None:
                off, size = int(sp[0]), int(sp[1])
                if size > 0:
                    sqrt_price_x64 = int.from_bytes(
                        buf[off : off + size], "little", signed=False
                    )
            li = eff.get("liquidity")
            if li is not None:
                off, size = int(li[0]), int(li[1])
                if size > 0:
                    liquidity = int.from_bytes(
                        buf[off : off + size], "little", signed=False
                    )
            tc = eff.get("tick_current")
            if tc is not None:
                off, size = int(tc[0]), int(tc[1])
                if size > 0:
                    tick_current = int.from_bytes(
                        buf[off : off + size], "little", signed=True
                    )
            ts = eff.get("tick_spacing")
            if ts is not None:
                off, size = int(ts[0]), int(ts[1])
                if size > 0:
                    tick_spacing = int.from_bytes(
                        buf[off : off + size], "little", signed=False
                    )
            # Vaults (32-byte pubkeys)
            bv = eff.get("token_vault_0_off")
            if bv is not None:
                off = int(bv)
                if off + 32 <= len(buf):
                    base_vault = b58encode(bytes(buf[off : off + 32]))
            qv = eff.get("token_vault_1_off")
            if qv is not None:
                off = int(qv)
                if off + 32 <= len(buf):
                    quote_vault = b58encode(bytes(buf[off : off + 32]))
        except Exception:
            # Fall back to zeros if malformed offsets
            sqrt_price_x64 = sqrt_price_x64 or 0
    fee_rate = None

    return CLMMPoolState(
        pool_id=pool_id,
        sqrt_price_x64=sqrt_price_x64,
        liquidity=liquidity,
        tick_current=tick_current,
        tick_spacing=tick_spacing,
        fee_rate=fee_rate,
        base_vault=base_vault,
        quote_vault=quote_vault,
    )
