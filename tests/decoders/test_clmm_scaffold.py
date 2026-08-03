from __future__ import annotations

import base64

from helios.decoders.raydium_clmm import parse_clmm_pool_state_b64
from helios.decoders.common import b58encode
from helios.decoders.raydium_layouts import RAYDIUM_CLMM_LAYOUT


def _make_clmm_state_with_vaults(off0: int, off1: int) -> str:
    size = max(off0 + 32, off1 + 32, 256)
    buf = bytearray(size)
    # Deterministic pubkey bytes
    v0 = bytes(range(10, 42))
    v1 = bytes(range(11, 43))
    buf[off0 : off0 + 32] = v0
    buf[off1 : off1 + 32] = v1
    return base64.b64encode(bytes(buf)).decode(), v0, v1


def test_clmm_decoder_exposes_vaults_when_offsets_provided():
    b64, v0, v1 = _make_clmm_state_with_vaults(128, 200)
    offsets = {
        "sqrt_price_x64": (0, 16),
        "liquidity": (16, 16),
        "tick_current": (32, 4),
        "tick_spacing": (36, 2),
        "token_vault_0_off": 128,
        "token_vault_1_off": 200,
    }
    state = parse_clmm_pool_state_b64(
        "PoolCLMM111111111111111111111111111111111", b64, offsets=offsets
    )
    assert state.base_vault == b58encode(v0)
    assert state.quote_vault == b58encode(v1)


def test_clmm_decoder_default_layout_reads_current_live_sqrt_offset():
    sqrt_value = 123456789012345678901234567890
    b64, v0, v1 = _make_clmm_state_with_vaults(137, 169)
    raw = bytearray(base64.b64decode(b64))
    raw[253:269] = sqrt_value.to_bytes(16, "little", signed=False)
    state = parse_clmm_pool_state_b64(
        "PoolCLMM111111111111111111111111111111111",
        base64.b64encode(bytes(raw)).decode(),
    )
    assert RAYDIUM_CLMM_LAYOUT.sqrt_price_x64 == (253, 16)
    assert state.sqrt_price_x64 == sqrt_value
    assert state.base_vault == b58encode(v0)
    assert state.quote_vault == b58encode(v1)
