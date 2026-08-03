"""Unit tests for helios.decoders.raydium_cpmm pool state decoder.

Uses known pool fixtures from dev/api_captures/rpc_evidence/raydium_cpmm/
to validate field extraction at documented offsets.
"""

from __future__ import annotations

import base64

import base58
import pytest

from helios.decoders.raydium_cpmm import (
    CPMMPoolState,
    parse_raydium_cpmm_pool_state_b64,
)


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------


def _pk_bytes(pubkey: str) -> bytes:
    """Decode a base58 pubkey to raw 32 bytes."""
    raw = base58.b58decode(pubkey)
    assert len(raw) == 32
    return raw


def _build_cpmm_b64(
    *,
    amm_config: str | None = None,
    pool_creator: str | None = None,
    base_vault: str,
    quote_vault: str,
    lp_mint: str,
    base_mint: str,
    quote_mint: str,
    extra_tail: int = 0,
) -> str:
    """Build a minimal CPMM account buffer (>= 232 bytes) and return base64."""
    buf = bytearray(232 + extra_tail)
    # Offsets from empirical layout in raydium_cpmm.py
    if amm_config:
        buf[8:40] = _pk_bytes(amm_config)
    if pool_creator:
        buf[40:72] = _pk_bytes(pool_creator)
    buf[72:104] = _pk_bytes(base_vault)
    buf[104:136] = _pk_bytes(quote_vault)
    buf[136:168] = _pk_bytes(lp_mint)
    buf[168:200] = _pk_bytes(base_mint)
    buf[200:232] = _pk_bytes(quote_mint)
    return base64.b64encode(bytes(buf)).decode()


# ---------------------------------------------------------------------------
# Fixture data from dev/api_captures/rpc_evidence/raydium_cpmm/
# ---------------------------------------------------------------------------

# Pool CVoWPTH (from raydium_cpmm_discovery_stdlib.py)
POOL_CVoWPTH = {
    "pool_id": "CVoWPTHjhq9Y4xPFuEGk6qJX4xG6kNvqr7YgPXhGsQCX",
    "base_vault": "7U5myJn6J4EGnhhVZipWgYWaPPB1R1bqB9Y3BJqPxKi6",
    "quote_vault": "DFjjmxdnBt8sWasKj6EP261fr8ABT9mi4krVLKfwfuTJ",
    "lp_mint": "DS1r49PLSHbkdB8ZB7bp4SRanMMvJbztMn581fp7qmD9",
    "base_mint": "So11111111111111111111111111111111111111112",
    "quote_mint": "EcSuqnqTQXcsEfZhNTAz2zW6wLGU75SUErev9AGkDaNz",
}

# Pool EMvqNus (from raydium_cpmm_discovery_stdlib.py)
POOL_EMvqNus = {
    "pool_id": "EMvqNusLx1rqkoq86KM4UybZAeGyWTyhFfwjWwAqJgqV",
    "base_vault": "5PEJGzGe15ibAXZQtUwUeL6wvWmfVeQBbkKvDjYkVApr",
    "quote_vault": "4zqrW6hQAkAdWTjGvDFgB1cC91xyqrWfqL2Mynwhx58k",
    "lp_mint": "8FGrE3YkPfgRvWuzZvZGWbYANCCt4egoHyczhdRXB9i9",
    "base_mint": "So11111111111111111111111111111111111111112",
    "quote_mint": "CrAr4RRJMBVwRsZtT62pEhfA9H5utymC2mVx8e7FreP2",
}

# Pool AEZjoUA (from validate_AEZjoUACNSpmYHHRNbfknjL8oiBDw6GhtrMm7tZgBfca.json)
POOL_AEZjoUA = {
    "pool_id": "AEZjoUACNSpmYHHRNbfknjL8oiBDw6GhtrMm7tZgBfca",
    "base_vault": "8sEyfkybWUScHPNzrtvr3G2oA7DnbyHacxdnbfZtNER5",
    "quote_vault": "H1JUsVuCCcTM33N6Zpki4Fi89WpoY6sAJ7DvgM2onRNd",
    "lp_mint": "6E9Vd2sQ9Vo2aSRwn38nJeRKSyCa51h8mzGFD7AXjVXd",
    "base_mint": "So11111111111111111111111111111111111111112",
    "quote_mint": "BjcRmwm8e25RgjkyaFE56fc7bxRgGPw96JUkXRJFEroT",
}


# ---------------------------------------------------------------------------
# Happy-path tests
# ---------------------------------------------------------------------------


class TestCPMMParserHappyPath:
    """Parse valid CPMM buffers built from real fixture data."""

    @pytest.mark.parametrize(
        "fixture",
        [POOL_CVoWPTH, POOL_EMvqNus, POOL_AEZjoUA],
        ids=["CVoWPTH", "EMvqNus", "AEZjoUA"],
    )
    def test_round_trip_core_fields(self, fixture: dict[str, str]) -> None:
        b64 = _build_cpmm_b64(
            base_vault=fixture["base_vault"],
            quote_vault=fixture["quote_vault"],
            lp_mint=fixture["lp_mint"],
            base_mint=fixture["base_mint"],
            quote_mint=fixture["quote_mint"],
        )
        state = parse_raydium_cpmm_pool_state_b64(fixture["pool_id"], b64)

        assert isinstance(state, CPMMPoolState)
        assert state.pool_id == fixture["pool_id"]
        assert state.base_vault == fixture["base_vault"]
        assert state.quote_vault == fixture["quote_vault"]
        assert state.base_mint == fixture["base_mint"]
        assert state.quote_mint == fixture["quote_mint"]
        assert state.lp_mint == fixture["lp_mint"]

    def test_amm_config_and_pool_creator_extracted(self) -> None:
        """Non-zero amm_config and pool_creator slots should be decoded."""
        # Use a real-ish pubkey for the optional fields
        fake_config = "11111111111111111111111111111112"
        fake_creator = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
        b64 = _build_cpmm_b64(
            amm_config=fake_config,
            pool_creator=fake_creator,
            base_vault=POOL_CVoWPTH["base_vault"],
            quote_vault=POOL_CVoWPTH["quote_vault"],
            lp_mint=POOL_CVoWPTH["lp_mint"],
            base_mint=POOL_CVoWPTH["base_mint"],
            quote_mint=POOL_CVoWPTH["quote_mint"],
        )
        state = parse_raydium_cpmm_pool_state_b64("test_pool", b64)
        assert state.amm_config == fake_config
        assert state.pool_creator == fake_creator

    def test_all_zero_optional_fields_are_none(self) -> None:
        """When amm_config / pool_creator slots are all-zero, they should be None."""
        b64 = _build_cpmm_b64(
            base_vault=POOL_CVoWPTH["base_vault"],
            quote_vault=POOL_CVoWPTH["quote_vault"],
            lp_mint=POOL_CVoWPTH["lp_mint"],
            base_mint=POOL_CVoWPTH["base_mint"],
            quote_mint=POOL_CVoWPTH["quote_mint"],
        )
        state = parse_raydium_cpmm_pool_state_b64("test_pool", b64)
        assert state.amm_config is None
        assert state.pool_creator is None

    def test_extra_trailing_bytes_ignored(self) -> None:
        """Real accounts are 637 bytes; decoder should handle >232 gracefully."""
        b64 = _build_cpmm_b64(
            base_vault=POOL_AEZjoUA["base_vault"],
            quote_vault=POOL_AEZjoUA["quote_vault"],
            lp_mint=POOL_AEZjoUA["lp_mint"],
            base_mint=POOL_AEZjoUA["base_mint"],
            quote_mint=POOL_AEZjoUA["quote_mint"],
            extra_tail=637 - 232,
        )
        state = parse_raydium_cpmm_pool_state_b64(POOL_AEZjoUA["pool_id"], b64)
        assert state.base_vault == POOL_AEZjoUA["base_vault"]
        assert state.quote_mint == POOL_AEZjoUA["quote_mint"]


# ---------------------------------------------------------------------------
# Error / edge-case tests
# ---------------------------------------------------------------------------


class TestCPMMParserEdgeCases:
    """Boundary and malformed-input tests."""

    def test_too_short_raises_value_error(self) -> None:
        short_buf = base64.b64encode(b"\x00" * 200).decode()
        with pytest.raises(ValueError, match="CPMM account too short"):
            parse_raydium_cpmm_pool_state_b64("short_pool", short_buf)

    def test_exactly_232_bytes_succeeds(self) -> None:
        """Minimum valid buffer should parse without error."""
        b64 = _build_cpmm_b64(
            base_vault=POOL_CVoWPTH["base_vault"],
            quote_vault=POOL_CVoWPTH["quote_vault"],
            lp_mint=POOL_CVoWPTH["lp_mint"],
            base_mint=POOL_CVoWPTH["base_mint"],
            quote_mint=POOL_CVoWPTH["quote_mint"],
        )
        state = parse_raydium_cpmm_pool_state_b64("ok", b64)
        assert state.base_mint == POOL_CVoWPTH["base_mint"]

    def test_dataclass_is_frozen(self) -> None:
        b64 = _build_cpmm_b64(
            base_vault=POOL_CVoWPTH["base_vault"],
            quote_vault=POOL_CVoWPTH["quote_vault"],
            lp_mint=POOL_CVoWPTH["lp_mint"],
            base_mint=POOL_CVoWPTH["base_mint"],
            quote_mint=POOL_CVoWPTH["quote_mint"],
        )
        state = parse_raydium_cpmm_pool_state_b64("frozen", b64)
        with pytest.raises(AttributeError):
            state.pool_id = "mutated"  # type: ignore[misc]
