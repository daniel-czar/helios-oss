# helios/decoders/pumpswap_amm.py
"""Pump.fun AMM account decoders.

Decodes on-chain PumpSwap pool and global-config accounts to extract the
minimal state needed by the snapshotter and direct-swap execution path.
"""

from __future__ import annotations

from dataclasses import dataclass
import struct
from typing import Optional
import base64

from helios.decoders.common import b58encode

WSOL_MINT = "So11111111111111111111111111111111111111112"


@dataclass(frozen=True)
class PumpSwapPoolState:
    """Minimal Pump.fun AMM pool state.

    Notes:
        Current PumpSwap pools are Anchor accounts with these stable offsets:
        - discriminator:                0..8
        - pool_bump + index:            8..11
        - creator:                     11..43
        - raw_mint_a:                  43..75
        - raw_mint_b:                  75..107
        - lp_mint:                    107..139
        - raw_vault_a:                139..171
        - raw_vault_b:                171..203
        - lp_supply:                  203..211
        - coin_creator:               211..243
        - is_mayhem_mode:             243
        - is_cashback_coin:           244

        Legacy 244-byte captures and current 301-byte pools disagree about
        whether the token or wSOL mint appears first. We preserve the raw
        on-chain `mint_a` / `mint_b` and `vault_a` / `vault_b` order for
        execution, while also exposing normalized `base=token`, `quote=wSOL`
        semantics whenever exactly one side is WSOL.
    """

    pool_id: str
    raw_vault_a: str
    raw_vault_b: str
    raw_mint_a: str
    raw_mint_b: str
    base_vault: str
    quote_vault: str
    base_mint: Optional[str] = None
    quote_mint: Optional[str] = None
    coin_creator: Optional[str] = None
    is_mayhem_mode: bool = False
    is_cashback_coin: bool = False


@dataclass(frozen=True)
class PumpSwapGlobalConfig:
    """Minimal PumpSwap global-config state used by the direct-swap builder."""

    protocol_fee_recipients: tuple[str, ...]
    reserved_fee_recipient: Optional[str] = None
    reserved_fee_recipients: tuple[str, ...] = ()
    is_cashback_enabled: bool = False


def _read_pubkey(buf: memoryview, off: int) -> str:
    end = off + 32
    if end > len(buf):
        return ""
    return b58encode(bytes(buf[off:end]))


def parse_pumpswap_pool_state_b64(pool_id: str, b64_data: str) -> PumpSwapPoolState:
    """Parse Pump.fun AMM pool state from base64 account data.

    Returns PumpSwapPoolState with vaults, mints, and optional creator/flag
    fields populated. Offsets are bounds-checked.

    Raises:
        ValueError: If the account data is too short to contain required fields.
    """
    raw = base64.b64decode(b64_data)
    required_end = 203
    if len(raw) < required_end:
        raise ValueError(
            f"PumpSwap AMM account too short (pool={pool_id} len={len(raw)} need>={required_end})"
        )
    buf = memoryview(raw)

    mint_a = _read_pubkey(buf, 43)
    mint_b = _read_pubkey(buf, 75)
    vault_a = _read_pubkey(buf, 139)
    vault_b = _read_pubkey(buf, 171)
    coin_creator = _read_pubkey(buf, 211) if len(raw) >= 243 else None
    is_mayhem_mode = bool(raw[243]) if len(raw) >= 244 else False
    is_cashback_coin = bool(raw[244]) if len(raw) >= 245 else False

    if mint_a == WSOL_MINT and mint_b and mint_b != WSOL_MINT:
        base_mint = mint_b
        quote_mint = mint_a
        base_vault = vault_b
        quote_vault = vault_a
    else:
        base_mint = mint_a
        quote_mint = mint_b
        base_vault = vault_a
        quote_vault = vault_b

    return PumpSwapPoolState(
        pool_id=pool_id,
        raw_vault_a=vault_a,
        raw_vault_b=vault_b,
        raw_mint_a=mint_a,
        raw_mint_b=mint_b,
        base_vault=base_vault,
        quote_vault=quote_vault,
        base_mint=base_mint,
        quote_mint=quote_mint,
        coin_creator=coin_creator,
        is_mayhem_mode=is_mayhem_mode,
        is_cashback_coin=is_cashback_coin,
    )


def parse_pumpswap_global_config_b64(b64_data: str) -> PumpSwapGlobalConfig:
    """Parse PumpSwap GlobalConfig account data from base64 bytes."""
    raw = base64.b64decode(b64_data)
    required_end = 643
    if len(raw) < required_end:
        raise ValueError(
            "PumpSwap global config account too short "
            f"(len={len(raw)} need>={required_end})"
        )

    buf = memoryview(raw)
    offset = 8 + 32 + 8 + 8 + 1  # discriminator + admin + fee fields + flags
    protocol_fee_recipients = tuple(
        _read_pubkey(buf, offset + (idx * 32)) for idx in range(8)
    )
    offset += 32 * 8
    offset += 8 + 32 + 32  # coin_creator_fee_bps + admin auth + whitelist_pda
    reserved_fee_recipient = _read_pubkey(buf, offset)
    offset += 32
    offset += 1  # mayhem_mode_enabled
    reserved_fee_recipients = tuple(
        _read_pubkey(buf, offset + (idx * 32)) for idx in range(7)
    )
    offset += 32 * 7
    is_cashback_enabled = bool(struct.unpack_from("<?", raw, offset)[0])

    return PumpSwapGlobalConfig(
        protocol_fee_recipients=protocol_fee_recipients,
        reserved_fee_recipient=reserved_fee_recipient or None,
        reserved_fee_recipients=reserved_fee_recipients,
        is_cashback_enabled=is_cashback_enabled,
    )
