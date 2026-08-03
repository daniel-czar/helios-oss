"""Unit tests for helios.decoders.meteora_damm pool state decoder.

Uses known pool fixtures from dev/api_captures/rpc_evidence/meteora/
to validate field extraction at documented offsets.
"""

from __future__ import annotations

import base64

import base58
import pytest

from helios.decoders.meteora_damm import (
    MeteoraDAMMLayout,
    MeteoraPoolState,
    parse_meteora_pool_state_b64,
)


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------


def _pk_bytes(pubkey: str) -> bytes:
    """Decode a base58 pubkey to raw 32 bytes."""
    raw = base58.b58decode(pubkey)
    assert len(raw) == 32
    return raw


def _u128_le(value: int) -> bytes:
    return value.to_bytes(16, "little", signed=False)


def _u64_le(value: int) -> bytes:
    return value.to_bytes(8, "little", signed=False)


def _build_meteora_b64(
    *,
    base_mint: str,
    quote_mint: str,
    base_vault: str,
    quote_vault: str,
    sqrt_min_price: int = 0,
    sqrt_max_price: int = 0,
    sqrt_price: int = 0,
    movers: dict[int, int] | None = None,
    buf_size: int = 1112,
) -> str:
    """Build a Meteora DAMM v2 account buffer and return base64."""
    layout = MeteoraDAMMLayout()
    buf = bytearray(buf_size)
    # sqrt fields
    buf[layout.sqrt_min_price_off[0] : layout.sqrt_min_price_off[0] + 16] = _u128_le(
        sqrt_min_price
    )
    buf[layout.sqrt_max_price_off[0] : layout.sqrt_max_price_off[0] + 16] = _u128_le(
        sqrt_max_price
    )
    buf[layout.sqrt_price_off[0] : layout.sqrt_price_off[0] + 16] = _u128_le(sqrt_price)
    # pubkeys
    buf[layout.base_mint_off : layout.base_mint_off + 32] = _pk_bytes(base_mint)
    buf[layout.quote_mint_off : layout.quote_mint_off + 32] = _pk_bytes(quote_mint)
    buf[layout.base_vault_off : layout.base_vault_off + 32] = _pk_bytes(base_vault)
    buf[layout.quote_vault_off : layout.quote_vault_off + 32] = _pk_bytes(quote_vault)
    # movers
    if movers:
        for off, val in movers.items():
            buf[off : off + 8] = _u64_le(val)
    return base64.b64encode(bytes(buf)).decode()


# ---------------------------------------------------------------------------
# Fixture data from dev/api_captures/rpc_evidence/meteora/validate_*.json
# ---------------------------------------------------------------------------

# GODL/SOL pool (pubkeys from validate_7LFW.json; sqrt values are synthetic
# round-trip fixtures aligned to the official DAMM v2 layout).
POOL_7LFW = {
    "pool_id": "7LFWN87jocBQ252sk6QDQ7T1QyLuq12bnUR5qDUFR4kY",
    "base_mint": "GodL6KZ9uuUoQwELggtVzQkKmU1LfqmDokPibPeDKkhF",
    "quote_mint": "So11111111111111111111111111111111111111112",
    "base_vault": "FwWfrFmqpdjh8K91k22eFH4hMeRGVAD8iNWCutSTTqKq",
    "quote_vault": "CKXd5ABAKNykGRTm7nzhSm57s4pMNi67jAhEk1Uro1PQ",
    "sqrt_min_price": 25961493800065729131015884263342777440,
    "sqrt_max_price": 25961493800065729131015884263342777539,
    "sqrt_price": 32541566727028106829436157953,
    "u64_104": 487774008535930576,
    "u64_120": 4761524,
}

# RIZZMASCTO/USDC pool (validate_NxY9.json)
POOL_NxY9 = {
    "pool_id": "NxY9PRh6wZyCRyK3KbV46uxaXuHDJdCPawwZMWZyTEj",
    "base_mint": "9w3pJSRhxPFAvsxNJDkQV7kvAj3DtSQJXFPnVCKWYeba",
    "quote_mint": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
    "base_vault": "5GMbn7Hua1nx163ayrYZmQVnRLjUuXiapq8znstq41Qj",
    "quote_vault": "8YtndmDc96kCoHghQCARfVuNAziPb74wRweMgrNMNvSj",
    "sqrt_min_price": 25961493800065729131015899669390468192,
    "sqrt_max_price": 25961493800065729131015899669390468291,
    "sqrt_price": 32541564716333002795095031809,
}

# DRAFTED/SOL pool (validate_3KGQ.json) — note: zero sqrt fields
POOL_3KGQ = {
    "pool_id": "3KGQLcwAb9DzhNXpGy8jRwBATMtym8JRSoZfM1wXYo4D",
    "base_mint": "DRAFTEDZdz1vEt49jizHT94V3gRx83LAUPW5Ev66Bu8D",
    "quote_mint": "So11111111111111111111111111111111111111112",
    "base_vault": "CNTP3crwmCCfEvvUXsQEhJXqgEo531RxWRVSqdRv3p6z",
    "quote_vault": "5WtMRHbc6KspcavaVhjHKcsfQpmk6h3pWkJDrwio1oC2",
    "sqrt_min_price": 0,
    "sqrt_max_price": 0,
    "sqrt_price": 0,
}


# ---------------------------------------------------------------------------
# Happy-path tests
# ---------------------------------------------------------------------------


class TestMeteoraParserHappyPath:
    """Parse valid Meteora DAMM v2 buffers built from real validate data."""

    @pytest.mark.parametrize(
        "fixture",
        [POOL_7LFW, POOL_NxY9, POOL_3KGQ],
        ids=["7LFW_GODL_SOL", "NxY9_RIZZMASCTO_USDC", "3KGQ_DRAFTED_SOL"],
    )
    def test_round_trip_core_fields(self, fixture: dict) -> None:
        b64 = _build_meteora_b64(
            base_mint=fixture["base_mint"],
            quote_mint=fixture["quote_mint"],
            base_vault=fixture["base_vault"],
            quote_vault=fixture["quote_vault"],
            sqrt_min_price=fixture["sqrt_min_price"],
            sqrt_max_price=fixture["sqrt_max_price"],
            sqrt_price=fixture["sqrt_price"],
        )
        state = parse_meteora_pool_state_b64(fixture["pool_id"], b64)

        assert isinstance(state, MeteoraPoolState)
        assert state.pool_id == fixture["pool_id"]
        assert state.base_vault == fixture["base_vault"]
        assert state.quote_vault == fixture["quote_vault"]
        assert state.base_mint == fixture["base_mint"]
        assert state.quote_mint == fixture["quote_mint"]

    def test_sqrt_fields_decoded(self) -> None:
        """Non-zero official DAMM v2 sqrt fields should round-trip."""
        b64 = _build_meteora_b64(
            base_mint=POOL_7LFW["base_mint"],
            quote_mint=POOL_7LFW["quote_mint"],
            base_vault=POOL_7LFW["base_vault"],
            quote_vault=POOL_7LFW["quote_vault"],
            sqrt_min_price=POOL_7LFW["sqrt_min_price"],
            sqrt_max_price=POOL_7LFW["sqrt_max_price"],
            sqrt_price=POOL_7LFW["sqrt_price"],
        )
        state = parse_meteora_pool_state_b64(POOL_7LFW["pool_id"], b64)
        assert state.sqrt_min_price_x64_64 == POOL_7LFW["sqrt_min_price"]
        assert state.sqrt_max_price_x64_64 == POOL_7LFW["sqrt_max_price"]
        assert state.sqrt_price_x64_64 == POOL_7LFW["sqrt_price"]
        assert state.sqrt_bound_x64_64 == POOL_7LFW["sqrt_min_price"]
        assert state.sqrt_current_x64_64 == POOL_7LFW["sqrt_price"]

    def test_zero_sqrt_fields(self) -> None:
        """DRAFTED/SOL pool has zero sqrt fields (from validate_3KGQ.json)."""
        b64 = _build_meteora_b64(
            base_mint=POOL_3KGQ["base_mint"],
            quote_mint=POOL_3KGQ["quote_mint"],
            base_vault=POOL_3KGQ["base_vault"],
            quote_vault=POOL_3KGQ["quote_vault"],
            sqrt_min_price=0,
            sqrt_max_price=0,
            sqrt_price=0,
        )
        state = parse_meteora_pool_state_b64(POOL_3KGQ["pool_id"], b64)
        assert state.sqrt_min_price_x64_64 == 0
        assert state.sqrt_max_price_x64_64 == 0
        assert state.sqrt_price_x64_64 == 0
        assert state.sqrt_bound_x64_64 == 0
        assert state.sqrt_current_x64_64 == 0

    def test_movers_populated(self) -> None:
        """u64 mover fields from validate_7LFW should appear in movers dict."""
        movers = {
            104: POOL_7LFW["u64_104"],
            120: POOL_7LFW["u64_120"],
        }
        b64 = _build_meteora_b64(
            base_mint=POOL_7LFW["base_mint"],
            quote_mint=POOL_7LFW["quote_mint"],
            base_vault=POOL_7LFW["base_vault"],
            quote_vault=POOL_7LFW["quote_vault"],
            sqrt_min_price=POOL_7LFW["sqrt_min_price"],
            sqrt_max_price=POOL_7LFW["sqrt_max_price"],
            sqrt_price=POOL_7LFW["sqrt_price"],
            movers=movers,
        )
        state = parse_meteora_pool_state_b64(POOL_7LFW["pool_id"], b64)
        assert state.movers is not None
        assert state.movers[104] == POOL_7LFW["u64_104"]
        assert state.movers[120] == POOL_7LFW["u64_120"]

    def test_custom_layout_overrides_defaults(self) -> None:
        """Passing a custom layout should use the custom offsets."""
        custom = MeteoraDAMMLayout(
            base_mint_off=168,
            quote_mint_off=200,
            base_vault_off=232,
            quote_vault_off=264,
            sqrt_min_price_off=(424, 16),
            sqrt_max_price_off=(440, 16),
            sqrt_price_off=(456, 16),
            movers_u64=(),  # no movers
        )
        b64 = _build_meteora_b64(
            base_mint=POOL_7LFW["base_mint"],
            quote_mint=POOL_7LFW["quote_mint"],
            base_vault=POOL_7LFW["base_vault"],
            quote_vault=POOL_7LFW["quote_vault"],
        )
        state = parse_meteora_pool_state_b64(POOL_7LFW["pool_id"], b64, layout=custom)
        assert state.base_mint == POOL_7LFW["base_mint"]
        assert state.movers == {}


# ---------------------------------------------------------------------------
# Error / edge-case tests
# ---------------------------------------------------------------------------


class TestMeteoraParserEdgeCases:
    """Boundary and malformed-input tests."""

    def test_short_buffer_read_u128_raises(self) -> None:
        """Buffer too short for sqrt u128 reads should raise ValueError."""
        # 430 bytes: enough for pubkeys, but not enough for sqrt_min_price@424+16=440.
        short_buf = base64.b64encode(b"\x00" * 430).decode()
        with pytest.raises(ValueError, match="buffer too short"):
            parse_meteora_pool_state_b64("short", short_buf)

    def test_movers_silently_skip_on_short_buffer(self) -> None:
        """Mover offsets past buffer end should be skipped (best-effort)."""
        # Build a buffer large enough for required DAMM v2 fields, but too short
        # for the final movers at offsets 584 and 608.
        b64 = _build_meteora_b64(
            base_mint=POOL_7LFW["base_mint"],
            quote_mint=POOL_7LFW["quote_mint"],
            base_vault=POOL_7LFW["base_vault"],
            quote_vault=POOL_7LFW["quote_vault"],
            buf_size=560,
        )
        state = parse_meteora_pool_state_b64(POOL_7LFW["pool_id"], b64)
        assert state.movers is not None
        assert 104 in state.movers
        assert 520 in state.movers
        assert 584 not in state.movers

    def test_read_pk_short_buffer_returns_empty(self) -> None:
        """_read_pk on a buffer shorter than offset+32 returns empty string."""
        custom = MeteoraDAMMLayout(
            base_mint_off=168,
            quote_mint_off=200,
            base_vault_off=232,
            quote_vault_off=264,
            sqrt_min_price_off=(0, 16),
            sqrt_max_price_off=(16, 16),
            sqrt_price_off=(32, 16),
        )
        # Build buffer ending right before quote_vault + 32.
        tiny_buf = base64.b64encode(b"\x00" * 265).decode()
        state = parse_meteora_pool_state_b64("tiny", tiny_buf, layout=custom)
        assert state.quote_vault == ""

    def test_dataclass_is_frozen(self) -> None:
        b64 = _build_meteora_b64(
            base_mint=POOL_7LFW["base_mint"],
            quote_mint=POOL_7LFW["quote_mint"],
            base_vault=POOL_7LFW["base_vault"],
            quote_vault=POOL_7LFW["quote_vault"],
        )
        state = parse_meteora_pool_state_b64("frozen", b64)
        with pytest.raises(AttributeError):
            state.pool_id = "mutated"  # type: ignore[misc]
