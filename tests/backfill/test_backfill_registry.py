"""Tests for helios.backfill.registry module.

This module tests the `make_decoder` factory function that creates appropriate
swap decoder instances based on DEX type.
"""

from __future__ import annotations

import pytest

from helios.backfill.registry import make_decoder, _DECODE_MAP
from helios.backfill.decoders.raydium_v4 import RaydiumV4SwapDecoder
from helios.backfill.decoders.meteora_damm_v2 import MeteoraDammV2SwapDecoder
from helios.backfill.decoders.pumpswap import PumpswapSwapDecoder
from helios.backfill.decoders.raydium_cpmm import RaydiumCPMMSwapDecoder
from helios.backfill.decoders.raydium_clmm import RaydiumCLMMSwapDecoder


# --- Fixtures ---


@pytest.fixture
def sample_pool_params():
    """Standard pool parameters for testing."""
    return {
        "pool_id": "POOL_ABC123",
        "base_mint": "BASE_MINT_XYZ",
        "quote_mint": "QUOTE_MINT_UVW",
        "base_decimals": 9,
        "quote_decimals": 6,
        "base_vault": "BASE_VAULT_DEF",
        "quote_vault": "QUOTE_VAULT_GHI",
    }


@pytest.fixture
def minimal_pool_params():
    """Minimal pool parameters with empty vaults."""
    return {
        "pool_id": "POOL_MINIMAL",
        "base_mint": "MINT_A",
        "quote_mint": "MINT_B",
        "base_decimals": 6,
        "quote_decimals": 6,
    }


# --- Test _DECODE_MAP ---


class TestDecodeMap:
    """Tests for the _DECODE_MAP registry."""

    def test_decode_map_contains_raydium_v4(self):
        """Should have raydium_v4 in decode map."""
        assert "raydium_v4" in _DECODE_MAP
        assert _DECODE_MAP["raydium_v4"] is RaydiumV4SwapDecoder

    def test_decode_map_contains_meteora(self):
        """Should have meteora in decode map."""
        assert "meteora" in _DECODE_MAP
        assert _DECODE_MAP["meteora"] is MeteoraDammV2SwapDecoder

    def test_decode_map_contains_pumpswap(self):
        """Should have pumpswap in decode map."""
        assert "pumpswap" in _DECODE_MAP
        assert _DECODE_MAP["pumpswap"] is PumpswapSwapDecoder

    def test_decode_map_contains_raydium_cpmm(self):
        """Should have raydium_cpmm in decode map."""
        assert "raydium_cpmm" in _DECODE_MAP
        assert _DECODE_MAP["raydium_cpmm"] is RaydiumCPMMSwapDecoder

    def test_decode_map_contains_raydium_clmm(self):
        """Should have raydium_clmm in decode map."""
        assert "raydium_clmm" in _DECODE_MAP
        assert _DECODE_MAP["raydium_clmm"] is RaydiumCLMMSwapDecoder

    def test_decode_map_has_five_entries(self):
        """Should have exactly five decoder types registered."""
        assert len(_DECODE_MAP) == 5

    def test_decode_map_keys_are_strings(self):
        """All keys should be strings."""
        for key in _DECODE_MAP:
            assert isinstance(key, str)

    def test_decode_map_values_are_classes(self):
        """All values should be class types."""
        for cls in _DECODE_MAP.values():
            assert isinstance(cls, type)


# --- Test make_decoder function ---


class TestMakeDecoderReturnsCorrectType:
    """Tests that make_decoder returns the correct decoder type."""

    def test_raydium_v4_decoder_type(self, sample_pool_params):
        """Should return RaydiumV4SwapDecoder for raydium_v4."""
        decoder = make_decoder("raydium_v4", **sample_pool_params)
        assert isinstance(decoder, RaydiumV4SwapDecoder)

    def test_meteora_decoder_type(self, sample_pool_params):
        """Should return MeteoraDammV2SwapDecoder for meteora."""
        decoder = make_decoder("meteora", **sample_pool_params)
        assert isinstance(decoder, MeteoraDammV2SwapDecoder)

    def test_pumpswap_decoder_type(self, sample_pool_params):
        """Should return PumpswapSwapDecoder for pumpswap."""
        decoder = make_decoder("pumpswap", **sample_pool_params)
        assert isinstance(decoder, PumpswapSwapDecoder)

    def test_raydium_cpmm_decoder_type(self, sample_pool_params):
        """Should return RaydiumCPMMSwapDecoder for raydium_cpmm."""
        decoder = make_decoder("raydium_cpmm", **sample_pool_params)
        assert isinstance(decoder, RaydiumCPMMSwapDecoder)

    def test_raydium_clmm_decoder_type(self, sample_pool_params):
        """Should return RaydiumCLMMSwapDecoder for raydium_clmm."""
        decoder = make_decoder("raydium_clmm", **sample_pool_params)
        assert isinstance(decoder, RaydiumCLMMSwapDecoder)


class TestMakeDecoderUnknownType:
    """Tests for unknown dex_type handling."""

    def test_unknown_dex_type_returns_none(self, sample_pool_params):
        """Should return None for unknown dex_type."""
        decoder = make_decoder("unknown_dex", **sample_pool_params)
        assert decoder is None

    def test_empty_string_dex_type_returns_none(self, sample_pool_params):
        """Should return None for empty dex_type string."""
        decoder = make_decoder("", **sample_pool_params)
        assert decoder is None

    def test_case_sensitive_dex_type(self, sample_pool_params):
        """Should be case sensitive - uppercase should return None."""
        decoder = make_decoder("RAYDIUM_V4", **sample_pool_params)
        assert decoder is None

    def test_similar_but_wrong_dex_type(self, sample_pool_params):
        """Should return None for similar but incorrect names."""
        decoder = make_decoder("raydium", **sample_pool_params)
        assert decoder is None

    def test_whitespace_dex_type(self, sample_pool_params):
        """Should return None for whitespace-padded dex_type."""
        decoder = make_decoder(" raydium_v4 ", **sample_pool_params)
        assert decoder is None


class TestMakeDecoderParameterPassing:
    """Tests that parameters are correctly passed to decoders."""

    def test_pool_id_passed_correctly(self, sample_pool_params):
        """Should pass pool_id to decoder."""
        decoder = make_decoder("raydium_v4", **sample_pool_params)
        assert decoder.pool_id == "POOL_ABC123"

    def test_base_mint_passed_correctly(self, sample_pool_params):
        """Should pass base_mint to decoder."""
        decoder = make_decoder("raydium_v4", **sample_pool_params)
        assert decoder.base_mint == "BASE_MINT_XYZ"

    def test_quote_mint_passed_correctly(self, sample_pool_params):
        """Should pass quote_mint to decoder."""
        decoder = make_decoder("raydium_v4", **sample_pool_params)
        assert decoder.quote_mint == "QUOTE_MINT_UVW"

    def test_base_decimals_passed_correctly(self, sample_pool_params):
        """Should pass base_decimals to decoder."""
        decoder = make_decoder("raydium_v4", **sample_pool_params)
        assert decoder.base_decimals == 9

    def test_quote_decimals_passed_correctly(self, sample_pool_params):
        """Should pass quote_decimals to decoder."""
        decoder = make_decoder("raydium_v4", **sample_pool_params)
        assert decoder.quote_decimals == 6

    def test_base_vault_passed_correctly(self, sample_pool_params):
        """Should pass base_vault to decoder."""
        decoder = make_decoder("raydium_v4", **sample_pool_params)
        assert decoder.base_vault == "BASE_VAULT_DEF"

    def test_quote_vault_passed_correctly(self, sample_pool_params):
        """Should pass quote_vault to decoder."""
        decoder = make_decoder("raydium_v4", **sample_pool_params)
        assert decoder.quote_vault == "QUOTE_VAULT_GHI"


class TestMakeDecoderDefaultVaults:
    """Tests for default vault parameters."""

    def test_default_base_vault_is_empty_string(self, minimal_pool_params):
        """Should use empty string as default base_vault."""
        decoder = make_decoder("raydium_v4", **minimal_pool_params)
        assert decoder.base_vault == ""

    def test_default_quote_vault_is_empty_string(self, minimal_pool_params):
        """Should use empty string as default quote_vault."""
        decoder = make_decoder("raydium_v4", **minimal_pool_params)
        assert decoder.quote_vault == ""

    def test_minimal_params_creates_valid_decoder(self, minimal_pool_params):
        """Should create valid decoder with minimal parameters."""
        decoder = make_decoder("raydium_v4", **minimal_pool_params)
        assert decoder is not None
        assert isinstance(decoder, RaydiumV4SwapDecoder)


class TestMakeDecoderAllDexTypes:
    """Tests for all DEX types with parameter verification."""

    @pytest.mark.parametrize(
        "dex_type",
        [
            "raydium_v4",
            "meteora",
            "pumpswap",
            "raydium_cpmm",
            "raydium_clmm",
        ],
    )
    def test_all_dex_types_create_decoder(self, dex_type, sample_pool_params):
        """Should create a decoder for all registered DEX types."""
        decoder = make_decoder(dex_type, **sample_pool_params)
        assert decoder is not None

    @pytest.mark.parametrize(
        "dex_type",
        [
            "raydium_v4",
            "meteora",
            "pumpswap",
            "raydium_cpmm",
            "raydium_clmm",
        ],
    )
    def test_all_decoders_have_pool_id(self, dex_type, sample_pool_params):
        """All decoders should store pool_id attribute."""
        decoder = make_decoder(dex_type, **sample_pool_params)
        assert hasattr(decoder, "pool_id")
        assert decoder.pool_id == sample_pool_params["pool_id"]

    @pytest.mark.parametrize(
        "dex_type",
        [
            "raydium_v4",
            "meteora",
            "pumpswap",
            "raydium_cpmm",
            "raydium_clmm",
        ],
    )
    def test_all_decoders_have_mints(self, dex_type, sample_pool_params):
        """All decoders should store mint attributes."""
        decoder = make_decoder(dex_type, **sample_pool_params)
        assert hasattr(decoder, "base_mint")
        assert hasattr(decoder, "quote_mint")
        assert decoder.base_mint == sample_pool_params["base_mint"]
        assert decoder.quote_mint == sample_pool_params["quote_mint"]

    @pytest.mark.parametrize(
        "dex_type",
        [
            "raydium_v4",
            "meteora",
            "pumpswap",
            "raydium_cpmm",
            "raydium_clmm",
        ],
    )
    def test_all_decoders_have_decimals(self, dex_type, sample_pool_params):
        """All decoders should store decimal attributes."""
        decoder = make_decoder(dex_type, **sample_pool_params)
        assert hasattr(decoder, "base_decimals")
        assert hasattr(decoder, "quote_decimals")
        assert decoder.base_decimals == sample_pool_params["base_decimals"]
        assert decoder.quote_decimals == sample_pool_params["quote_decimals"]

    @pytest.mark.parametrize(
        "dex_type",
        [
            "raydium_v4",
            "meteora",
            "pumpswap",
            "raydium_cpmm",
            "raydium_clmm",
        ],
    )
    def test_all_decoders_have_vaults(self, dex_type, sample_pool_params):
        """All decoders should store vault attributes."""
        decoder = make_decoder(dex_type, **sample_pool_params)
        assert hasattr(decoder, "base_vault")
        assert hasattr(decoder, "quote_vault")


class TestMakeDecoderProtocolCompliance:
    """Tests that created decoders implement SwapDecoder protocol."""

    @pytest.mark.parametrize(
        "dex_type",
        [
            "raydium_v4",
            "meteora",
            "pumpswap",
            "raydium_cpmm",
            "raydium_clmm",
        ],
    )
    def test_decoder_has_parse_swap_method(self, dex_type, sample_pool_params):
        """All decoders should have parse_swap method."""
        decoder = make_decoder(dex_type, **sample_pool_params)
        assert hasattr(decoder, "parse_swap")
        assert callable(decoder.parse_swap)

    @pytest.mark.parametrize(
        "dex_type",
        [
            "raydium_v4",
            "meteora",
            "pumpswap",
            "raydium_cpmm",
            "raydium_clmm",
        ],
    )
    def test_decoder_has_get_post_swap_reserves_method(
        self, dex_type, sample_pool_params
    ):
        """All decoders should have get_post_swap_reserves method."""
        decoder = make_decoder(dex_type, **sample_pool_params)
        assert hasattr(decoder, "get_post_swap_reserves")
        assert callable(decoder.get_post_swap_reserves)


class TestMakeDecoderEdgeCases:
    """Edge case tests for make_decoder."""

    def test_zero_decimals(self):
        """Should handle zero decimals."""
        decoder = make_decoder(
            "raydium_v4",
            pool_id="POOL",
            base_mint="MINT_A",
            quote_mint="MINT_B",
            base_decimals=0,
            quote_decimals=0,
        )
        assert decoder is not None
        assert decoder.base_decimals == 0
        assert decoder.quote_decimals == 0

    def test_large_decimals(self):
        """Should handle large decimal values."""
        decoder = make_decoder(
            "raydium_v4",
            pool_id="POOL",
            base_mint="MINT_A",
            quote_mint="MINT_B",
            base_decimals=18,
            quote_decimals=18,
        )
        assert decoder is not None
        assert decoder.base_decimals == 18
        assert decoder.quote_decimals == 18

    def test_same_base_and_quote_mint(self):
        """Should handle same base and quote mint (edge case)."""
        decoder = make_decoder(
            "raydium_v4",
            pool_id="POOL",
            base_mint="SAME_MINT",
            quote_mint="SAME_MINT",
            base_decimals=9,
            quote_decimals=9,
        )
        assert decoder is not None
        assert decoder.base_mint == decoder.quote_mint

    def test_very_long_addresses(self):
        """Should handle very long address strings."""
        long_address = "A" * 100
        decoder = make_decoder(
            "meteora",
            pool_id=long_address,
            base_mint=long_address,
            quote_mint=long_address,
            base_decimals=9,
            quote_decimals=6,
            base_vault=long_address,
            quote_vault=long_address,
        )
        assert decoder is not None
        assert decoder.pool_id == long_address

    def test_unicode_in_addresses(self):
        """Should handle unicode characters in addresses (unusual but valid)."""
        decoder = make_decoder(
            "pumpswap",
            pool_id="POOL_αβγ",
            base_mint="MINT_δεζ",
            quote_mint="MINT_ηθι",
            base_decimals=9,
            quote_decimals=6,
        )
        assert decoder is not None
        assert "αβγ" in decoder.pool_id


class TestMakeDecoderTypeSafety:
    """Tests for type handling in make_decoder."""

    def test_decimals_converted_to_int(self, sample_pool_params):
        """Decimals should be stored as integers."""
        decoder = make_decoder("raydium_v4", **sample_pool_params)
        assert isinstance(decoder.base_decimals, int)
        assert isinstance(decoder.quote_decimals, int)

    def test_float_decimals_converted(self):
        """Float decimals should be converted to int by decoder."""
        decoder = make_decoder(
            "raydium_v4",
            pool_id="POOL",
            base_mint="MINT_A",
            quote_mint="MINT_B",
            base_decimals=9.0,
            quote_decimals=6.0,
        )
        assert decoder is not None
        # RaydiumV4SwapDecoder explicitly converts with int()
        assert decoder.base_decimals == 9
        assert decoder.quote_decimals == 6


class TestMakeDecoderNonRaydiumV4:
    """Tests specifically for non-Raydium V4 decoders."""

    def test_meteora_decoder_params(self, sample_pool_params):
        """Meteora decoder should receive all params correctly."""
        decoder = make_decoder("meteora", **sample_pool_params)
        assert decoder.pool_id == sample_pool_params["pool_id"]
        assert decoder.base_mint == sample_pool_params["base_mint"]
        assert decoder.quote_mint == sample_pool_params["quote_mint"]

    def test_pumpswap_decoder_params(self, sample_pool_params):
        """Pumpswap decoder should receive all params correctly."""
        decoder = make_decoder("pumpswap", **sample_pool_params)
        assert decoder.pool_id == sample_pool_params["pool_id"]
        assert decoder.base_mint == sample_pool_params["base_mint"]

    def test_cpmm_decoder_params(self, sample_pool_params):
        """CPMM decoder should receive all params correctly."""
        decoder = make_decoder("raydium_cpmm", **sample_pool_params)
        assert decoder.pool_id == sample_pool_params["pool_id"]
        assert decoder.base_vault == sample_pool_params["base_vault"]
        assert decoder.quote_vault == sample_pool_params["quote_vault"]

    def test_clmm_decoder_params(self, sample_pool_params):
        """CLMM decoder should receive all params correctly."""
        decoder = make_decoder("raydium_clmm", **sample_pool_params)
        assert decoder.pool_id == sample_pool_params["pool_id"]
        assert decoder.base_vault == sample_pool_params["base_vault"]
        assert decoder.quote_vault == sample_pool_params["quote_vault"]


class TestMakeDecoderReturnValue:
    """Tests for make_decoder return value characteristics."""

    def test_returns_new_instance_each_call(self, sample_pool_params):
        """Should return a new instance on each call."""
        decoder1 = make_decoder("raydium_v4", **sample_pool_params)
        decoder2 = make_decoder("raydium_v4", **sample_pool_params)
        assert decoder1 is not decoder2

    def test_returns_optional_type(self, sample_pool_params):
        """Return type should be Optional[SwapDecoder]."""
        valid_decoder = make_decoder("raydium_v4", **sample_pool_params)
        invalid_decoder = make_decoder("unknown", **sample_pool_params)
        # Valid returns a decoder
        assert valid_decoder is not None
        # Invalid returns None
        assert invalid_decoder is None

    def test_none_return_is_exact_none(self, sample_pool_params):
        """Unknown dex_type should return exactly None, not falsy value."""
        result = make_decoder("unknown", **sample_pool_params)
        assert result is None
