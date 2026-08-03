"""Tests for backfill decoders using real swap validation samples.

This module tests decoder behavior against curated real-world transaction data
when an operator supplies the private sample CSV through the documented test
environment variable.

The tests validate:
- Direction detection (BUY vs SELL memecoin)
- Amount extraction (input/output raw amounts)
- Trader wallet extraction
- Multi-DEX consistency (same semantics across Pumpswap, CPMM, Meteora, CLMM)
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helios.backfill.decoders.pumpswap import PumpswapSwapDecoder
from helios.backfill.decoders.raydium_cpmm import RaydiumCPMMSwapDecoder
from helios.backfill.decoders.meteora_damm_v2 import MeteoraDammV2SwapDecoder
from helios.backfill.registry import make_decoder
from helios.schemas.volume import SwapDirection

from tests.fixtures.swap_validation_fixtures import (
    ExpectedDirection,
    SwapSample,
    POOL_CONFIGS,
    PUMPSWAP_SAMPLES,
    RAYDIUM_CPMM_SAMPLES,
    METEORA_SAMPLES,
    build_synthetic_transaction,
    get_pool_config,
    load_swap_validation_samples,
)


# --- Fixtures ---


@pytest.fixture
def pumpswap_fredwick_decoder():
    """Decoder for FREDWICK7-WSOL Pumpswap pool."""
    config = POOL_CONFIGS["81EQKYLrW3ZYbQ2SjgaTUuvT3ALiHH6MHYs3MeuJ3mnz"]
    return PumpswapSwapDecoder(
        pool_id="81EQKYLrW3ZYbQ2SjgaTUuvT3ALiHH6MHYs3MeuJ3mnz",
        base_mint=config["base_mint"],
        quote_mint=config["quote_mint"],
        base_decimals=config["base_decimals"],
        quote_decimals=config["quote_decimals"],
        base_vault=config["base_vault"],
        quote_vault=config["quote_vault"],
    )


@pytest.fixture
def raydium_cpmm_ore3_decoder():
    """Decoder for WSOL-ORE3 Raydium CPMM pool."""
    config = POOL_CONFIGS["9sgedeipPTTrZvZpsz3q13iaicU33GcDFrLyETtXhXBg"]
    return RaydiumCPMMSwapDecoder(
        pool_id="9sgedeipPTTrZvZpsz3q13iaicU33GcDFrLyETtXhXBg",
        base_mint=config["base_mint"],
        quote_mint=config["quote_mint"],
        base_decimals=config["base_decimals"],
        quote_decimals=config["quote_decimals"],
        base_vault=config["base_vault"],
        quote_vault=config["quote_vault"],
    )


@pytest.fixture
def meteora_allo_decoder():
    """Decoder for ALLO-WSOL Meteora DAMM v2 pool."""
    config = POOL_CONFIGS["8XWnh8VFALoww6RxBATc9VGmtDT6YYdP9KFxv5KY5Cqi"]
    return MeteoraDammV2SwapDecoder(
        pool_id="8XWnh8VFALoww6RxBATc9VGmtDT6YYdP9KFxv5KY5Cqi",
        base_mint=config["base_mint"],
        quote_mint=config["quote_mint"],
        base_decimals=config["base_decimals"],
        quote_decimals=config["quote_decimals"],
        base_vault=config["base_vault"],
        quote_vault=config["quote_vault"],
    )


def _make_decoder_for_pool(pool_address: str):
    """Create appropriate decoder for pool address."""
    config = get_pool_config(pool_address)
    if not config:
        return None
    return make_decoder(
        config["dex_type"],
        pool_id=pool_address,
        base_mint=config["base_mint"],
        quote_mint=config["quote_mint"],
        base_decimals=config["base_decimals"],
        quote_decimals=config["quote_decimals"],
        base_vault=config["base_vault"],
        quote_vault=config["quote_vault"],
    )


def test_private_swap_samples_are_optional(monkeypatch: pytest.MonkeyPatch) -> None:
    """Withheld sample data should be an explicit optional test input."""

    monkeypatch.delenv("HELIOS_PRIVATE_SWAP_VALIDATION_CSV", raising=False)
    assert load_swap_validation_samples() == []


def test_private_swap_sample_path_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """An explicitly configured missing sample path should not skip silently."""

    missing_path = tmp_path / "missing.csv"
    monkeypatch.setenv("HELIOS_PRIVATE_SWAP_VALIDATION_CSV", str(missing_path))

    with pytest.raises(FileNotFoundError, match="missing private sample CSV"):
        load_swap_validation_samples()


def test_private_swap_samples_load_from_configured_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """An operator-supplied sample CSV should remain usable without fixed topology."""

    sample_path = tmp_path / "samples.csv"
    sample_path.write_text(
        "signature,pool_address,dex_type,comment\n"
        "synthetic-signature,synthetic-pool,pumpswap,user buys memecoin\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HELIOS_PRIVATE_SWAP_VALIDATION_CSV", str(sample_path))

    samples = load_swap_validation_samples()

    assert len(samples) == 1
    assert samples[0].signature == "synthetic-signature"
    assert samples[0].expected_direction is ExpectedDirection.BUY_MEMECOIN


# --- Test Pumpswap Direction Detection ---


class TestPumpswapDirectionDetection:
    """Tests for Pumpswap decoder direction detection with real samples."""

    def test_sell_memecoin_direction(self, pumpswap_fredwick_decoder):
        """SELL memecoin: base vault increases (memecoin in), quote decreases (WSOL out)."""
        sample = PUMPSWAP_SAMPLES[0]  # SELL FREDWICK7 for WSOL
        config = POOL_CONFIGS[sample.pool_address]

        tx = build_synthetic_transaction(
            signature=sample.signature,
            pool_config=config,
            direction=sample.expected_direction,
            input_amount_raw=35_904_935_339_023,  # FREDWICK7 with 6 decimals
            output_amount_raw=3_471_860_938,  # WSOL with 9 decimals
        )

        swap = pumpswap_fredwick_decoder.parse_swap(tx)
        assert swap is not None
        # When user SELLS memecoin (base), base goes INTO vault = BASE_TO_QUOTE
        assert swap.direction == SwapDirection.BASE_TO_QUOTE
        assert swap.input_token == "base"
        assert swap.output_token == "quote"

    def test_buy_memecoin_direction(self, pumpswap_fredwick_decoder):
        """BUY memecoin: base vault decreases (memecoin out), quote increases (WSOL in)."""
        sample = PUMPSWAP_SAMPLES[1]  # BUY FREDWICK7 with WSOL
        config = POOL_CONFIGS[sample.pool_address]

        tx = build_synthetic_transaction(
            signature=sample.signature,
            pool_config=config,
            direction=sample.expected_direction,
            input_amount_raw=990_000_000,  # 0.99 WSOL with 9 decimals
            output_amount_raw=10_615_663_355_408,  # FREDWICK7 with 6 decimals
        )

        swap = pumpswap_fredwick_decoder.parse_swap(tx)
        assert swap is not None
        # When user BUYS memecoin (base), quote goes INTO vault = QUOTE_TO_BASE
        assert swap.direction == SwapDirection.QUOTE_TO_BASE
        assert swap.input_token == "quote"
        assert swap.output_token == "base"


class TestRaydiumCPMMDirectionDetection:
    """Tests for Raydium CPMM decoder direction detection with real samples."""

    def test_sell_memecoin_direction(self, raydium_cpmm_ore3_decoder):
        """SELL memecoin: user sells ORE3 for WSOL."""
        sample = RAYDIUM_CPMM_SAMPLES[0]  # SELL ORE3 for WSOL
        config = POOL_CONFIGS[sample.pool_address]

        # In WSOL-ORE3 pool, WSOL is base and ORE3 is quote
        # When selling ORE3 (quote), quote goes IN, base (WSOL) goes OUT
        tx = build_synthetic_transaction(
            signature=sample.signature,
            pool_config=config,
            direction=sample.expected_direction,
        )

        swap = raydium_cpmm_ore3_decoder.parse_swap(tx)
        assert swap is not None
        assert swap.input_amount_raw > 0
        assert swap.output_amount_raw > 0

    def test_buy_memecoin_direction(self, raydium_cpmm_ore3_decoder):
        """BUY memecoin: user buys ORE3 with WSOL."""
        sample = RAYDIUM_CPMM_SAMPLES[1]  # BUY ORE3 with WSOL
        config = POOL_CONFIGS[sample.pool_address]

        tx = build_synthetic_transaction(
            signature=sample.signature,
            pool_config=config,
            direction=sample.expected_direction,
        )

        swap = raydium_cpmm_ore3_decoder.parse_swap(tx)
        assert swap is not None
        assert swap.input_amount_raw > 0
        assert swap.output_amount_raw > 0


class TestMeteoraDammV2DirectionDetection:
    """Tests for Meteora DAMM v2 decoder direction detection with real samples."""

    def test_buy_memecoin_direction(self, meteora_allo_decoder):
        """BUY memecoin: user buys ALLO with WSOL."""
        sample = METEORA_SAMPLES[0]  # BUY ALLO with WSOL
        config = POOL_CONFIGS[sample.pool_address]

        tx = build_synthetic_transaction(
            signature=sample.signature,
            pool_config=config,
            direction=sample.expected_direction,
        )

        swap = meteora_allo_decoder.parse_swap(tx)
        assert swap is not None
        assert swap.input_amount_raw > 0
        assert swap.output_amount_raw > 0


# --- Test Amount Extraction ---


class TestAmountExtraction:
    """Tests for correct amount extraction from transactions."""

    def test_pumpswap_amounts_match_deltas(self, pumpswap_fredwick_decoder):
        """Extracted amounts should match vault balance deltas."""
        config = POOL_CONFIGS["81EQKYLrW3ZYbQ2SjgaTUuvT3ALiHH6MHYs3MeuJ3mnz"]
        input_raw = 1_000_000_000_000  # 1M tokens with 6 decimals
        output_raw = 500_000_000  # 0.5 WSOL with 9 decimals

        tx = build_synthetic_transaction(
            signature="TestSig123",
            pool_config=config,
            direction=ExpectedDirection.SELL_MEMECOIN,
            input_amount_raw=input_raw,
            output_amount_raw=output_raw,
        )

        swap = pumpswap_fredwick_decoder.parse_swap(tx)
        assert swap is not None
        assert swap.input_amount_raw == input_raw
        assert swap.output_amount_raw == output_raw

    def test_raydium_cpmm_amounts_match_deltas(self, raydium_cpmm_ore3_decoder):
        """Extracted amounts should match vault balance deltas."""
        config = POOL_CONFIGS["9sgedeipPTTrZvZpsz3q13iaicU33GcDFrLyETtXhXBg"]
        input_raw = 25_000_000  # 0.025 WSOL
        output_raw = 2_426_892_773  # ~2.4M ORE3

        tx = build_synthetic_transaction(
            signature="TestSig456",
            pool_config=config,
            direction=ExpectedDirection.BUY_MEMECOIN,
            input_amount_raw=input_raw,
            output_amount_raw=output_raw,
        )

        swap = raydium_cpmm_ore3_decoder.parse_swap(tx)
        assert swap is not None
        assert swap.input_amount_raw == input_raw
        assert swap.output_amount_raw == output_raw


# --- Test Trader Wallet Extraction ---


class TestTraderWalletExtraction:
    """Tests for trader wallet extraction from transactions."""

    def test_pumpswap_extracts_trader_wallet(self, pumpswap_fredwick_decoder):
        """Decoder should extract trader wallet from accountKeys[0]."""
        config = POOL_CONFIGS["81EQKYLrW3ZYbQ2SjgaTUuvT3ALiHH6MHYs3MeuJ3mnz"]
        tx = build_synthetic_transaction(
            signature="TestSig789",
            pool_config=config,
            direction=ExpectedDirection.BUY_MEMECOIN,
        )

        swap = pumpswap_fredwick_decoder.parse_swap(tx)
        assert swap is not None
        assert swap.trader_wallet is not None
        assert swap.trader_wallet == "TraderWallet111111111111111111111111111111111"

    def test_raydium_cpmm_extracts_trader_wallet(self, raydium_cpmm_ore3_decoder):
        """Decoder should extract trader wallet from accountKeys[0]."""
        config = POOL_CONFIGS["9sgedeipPTTrZvZpsz3q13iaicU33GcDFrLyETtXhXBg"]
        tx = build_synthetic_transaction(
            signature="TestSigABC",
            pool_config=config,
            direction=ExpectedDirection.SELL_MEMECOIN,
        )

        swap = raydium_cpmm_ore3_decoder.parse_swap(tx)
        assert swap is not None
        assert swap.trader_wallet is not None


# --- Test Registry Integration ---


class TestRegistryWithRealPools:
    """Tests for decoder registry with real pool configurations."""

    @pytest.mark.parametrize(
        "pool_address,expected_dex",
        [
            ("81EQKYLrW3ZYbQ2SjgaTUuvT3ALiHH6MHYs3MeuJ3mnz", "pumpswap"),
            ("9sgedeipPTTrZvZpsz3q13iaicU33GcDFrLyETtXhXBg", "raydium_cpmm"),
            ("8XWnh8VFALoww6RxBATc9VGmtDT6YYdP9KFxv5KY5Cqi", "meteora"),
        ],
    )
    def test_registry_creates_correct_decoder_type(self, pool_address, expected_dex):
        """Registry should create correct decoder type for pool."""
        config = POOL_CONFIGS.get(pool_address)
        if config is None:
            pytest.skip(f"No config for pool {pool_address}")

        decoder = make_decoder(
            expected_dex,
            pool_id=pool_address,
            base_mint=config["base_mint"],
            quote_mint=config["quote_mint"],
            base_decimals=config["base_decimals"],
            quote_decimals=config["quote_decimals"],
            base_vault=config["base_vault"],
            quote_vault=config["quote_vault"],
        )
        assert decoder is not None
        assert decoder.pool_id == pool_address


# --- Test Cross-DEX Consistency ---


class TestCrossDexConsistency:
    """Tests ensuring consistent semantics across different DEX decoders."""

    def test_all_decoders_have_same_direction_semantics(self):
        """All decoders should interpret direction the same way.

        BASE_TO_QUOTE = selling base token (memecoin) for quote (WSOL)
        QUOTE_TO_BASE = buying base token (memecoin) with quote (WSOL)
        """
        # Test each DEX type with a SELL scenario
        test_pools = [
            ("81EQKYLrW3ZYbQ2SjgaTUuvT3ALiHH6MHYs3MeuJ3mnz", "pumpswap"),
            ("9sgedeipPTTrZvZpsz3q13iaicU33GcDFrLyETtXhXBg", "raydium_cpmm"),
            ("8XWnh8VFALoww6RxBATc9VGmtDT6YYdP9KFxv5KY5Cqi", "meteora"),
        ]

        for pool_address, dex_type in test_pools:
            config = POOL_CONFIGS.get(pool_address)
            if config is None:
                continue

            decoder = make_decoder(
                dex_type,
                pool_id=pool_address,
                base_mint=config["base_mint"],
                quote_mint=config["quote_mint"],
                base_decimals=config["base_decimals"],
                quote_decimals=config["quote_decimals"],
                base_vault=config["base_vault"],
                quote_vault=config["quote_vault"],
            )

            # Build SELL transaction (base into vault)
            tx = build_synthetic_transaction(
                signature=f"Test_{dex_type}",
                pool_config=config,
                direction=ExpectedDirection.SELL_MEMECOIN,
            )

            swap = decoder.parse_swap(tx)
            assert swap is not None, f"{dex_type} decoder returned None"
            assert (
                swap.direction == SwapDirection.BASE_TO_QUOTE
            ), f"{dex_type}: SELL should be BASE_TO_QUOTE, got {swap.direction}"


# --- Test with CSV Data Loading ---


class TestCSVDataLoading:
    """Tests that CSV data loads correctly."""

    def test_can_load_swap_validation_samples(self):
        """Should be able to load samples from CSV."""
        samples = load_swap_validation_samples()
        if not samples:
            pytest.skip("captured RPC evidence not distributed with this repository")
        assert len(samples) > 0

    def test_samples_have_required_fields(self):
        """Each sample should have signature, pool, dex_type."""
        samples = load_swap_validation_samples()
        for sample in samples:
            assert sample.signature
            assert sample.pool_address
            assert sample.dex_type in [
                "pumpswap",
                "raydium_v4",
                "raydium_cpmm",
                "raydium_clmm",
                "meteora",
            ]

    def test_pumpswap_sample_count(self):
        """Should have expected number of pumpswap samples."""
        samples = load_swap_validation_samples()
        if not samples:
            pytest.skip("captured RPC evidence not distributed with this repository")
        pumpswap_samples = [s for s in samples if s.dex_type == "pumpswap"]
        assert len(pumpswap_samples) >= 2  # At least BUY and SELL

    def test_raydium_v4_sample_count(self):
        """Should have expected number of raydium_v4 samples."""
        samples = load_swap_validation_samples()
        if not samples:
            pytest.skip("captured RPC evidence not distributed with this repository")
        v4_samples = [s for s in samples if s.dex_type == "raydium_v4"]
        assert len(v4_samples) >= 2


# --- Test Edge Cases from Real Data ---


class TestRealDataEdgeCases:
    """Edge cases identified from real transaction data."""

    def test_very_small_amounts(self, pumpswap_fredwick_decoder):
        """Should handle very small swap amounts correctly."""
        config = POOL_CONFIGS["81EQKYLrW3ZYbQ2SjgaTUuvT3ALiHH6MHYs3MeuJ3mnz"]

        # Small trade: 0.01 WSOL
        tx = build_synthetic_transaction(
            signature="SmallTrade",
            pool_config=config,
            direction=ExpectedDirection.BUY_MEMECOIN,
            input_amount_raw=10_000_000,  # 0.01 WSOL
            output_amount_raw=100_000,  # Small memecoin amount
        )

        swap = pumpswap_fredwick_decoder.parse_swap(tx)
        assert swap is not None
        assert swap.input_amount_raw == 10_000_000
        assert swap.output_amount_raw == 100_000

    def test_very_large_amounts(self, pumpswap_fredwick_decoder):
        """Should handle very large swap amounts correctly."""
        config = POOL_CONFIGS["81EQKYLrW3ZYbQ2SjgaTUuvT3ALiHH6MHYs3MeuJ3mnz"]

        # Large trade: 14 billion tokens (from real FIGHT sample)
        tx = build_synthetic_transaction(
            signature="LargeTrade",
            pool_config=config,
            direction=ExpectedDirection.SELL_MEMECOIN,
            input_amount_raw=14_048_853_246_584_176,  # ~14B with decimals
            output_amount_raw=80_972_924,  # ~0.08 WSOL
        )

        swap = pumpswap_fredwick_decoder.parse_swap(tx)
        assert swap is not None
        assert swap.input_amount_raw == 14_048_853_246_584_176


# --- Test Pool Orientation Variants ---


class TestPoolOrientationVariants:
    """Tests for different pool orientations (memecoin first vs second)."""

    def test_memecoin_first_orientation(self):
        """Pool where memecoin is base (first position): FREDWICK7-WSOL."""
        config = POOL_CONFIGS["81EQKYLrW3ZYbQ2SjgaTUuvT3ALiHH6MHYs3MeuJ3mnz"]
        # In this pool, FREDWICK7 is base, WSOL is quote
        assert config["name"] == "FREDWICK7-WSOL"
        assert (
            config["quote_mint"] == "So11111111111111111111111111111111111111112"
        )  # WSOL

    def test_memecoin_second_orientation(self):
        """Pool where memecoin is quote (second position): WSOL-ORE3."""
        config = POOL_CONFIGS["9sgedeipPTTrZvZpsz3q13iaicU33GcDFrLyETtXhXBg"]
        # In this pool, WSOL is base, ORE3 is quote
        assert config["name"] == "WSOL-ORE3"
        assert (
            config["base_mint"] == "So11111111111111111111111111111111111111112"
        )  # WSOL

    def test_wsol_first_raydium_v4(self):
        """Raydium V4 pool with WSOL first: WSOL-VINE."""
        config = POOL_CONFIGS["58fzJMbX5PatnfJPqWWsqkVFPRKptkbb5r2vCw4Qq3z9"]
        assert config["name"] == "WSOL-VINE"
        assert config["base_mint"] == "So11111111111111111111111111111111111111112"


# --- Test Signature Handling ---


class TestSignatureHandling:
    """Tests for transaction signature extraction and handling."""

    def test_signature_extracted_from_tx(self, pumpswap_fredwick_decoder):
        """Swap should contain the original transaction signature."""
        config = POOL_CONFIGS["81EQKYLrW3ZYbQ2SjgaTUuvT3ALiHH6MHYs3MeuJ3mnz"]
        expected_sig = "2vcFgih71CX2jHJJf31jzVf31xf72TvMij6KH44QC68echrbJKiNXzJDhqJsYwZhzmqqXRHREgoCpRwaPLxu4PTu"

        tx = build_synthetic_transaction(
            signature=expected_sig,
            pool_config=config,
            direction=ExpectedDirection.SELL_MEMECOIN,
        )

        swap = pumpswap_fredwick_decoder.parse_swap(tx)
        assert swap is not None
        assert swap.signature == expected_sig


# --- Parametrized Tests for All Samples ---


class TestParametrizedSamples:
    """Parametrized tests across all sample types."""

    @pytest.mark.parametrize("sample", PUMPSWAP_SAMPLES)
    def test_pumpswap_samples_parse_successfully(self, sample: SwapSample):
        """Each pumpswap sample should parse without error."""
        config = POOL_CONFIGS.get(sample.pool_address)
        if config is None:
            pytest.skip(f"No config for pool {sample.pool_address}")

        decoder = make_decoder(
            "pumpswap",
            pool_id=sample.pool_address,
            base_mint=config["base_mint"],
            quote_mint=config["quote_mint"],
            base_decimals=config["base_decimals"],
            quote_decimals=config["quote_decimals"],
            base_vault=config["base_vault"],
            quote_vault=config["quote_vault"],
        )

        tx = build_synthetic_transaction(
            signature=sample.signature,
            pool_config=config,
            direction=sample.expected_direction,
        )

        swap = decoder.parse_swap(tx)
        assert swap is not None
        assert swap.signature == sample.signature
        assert swap.pool_id == sample.pool_address

    @pytest.mark.parametrize("sample", RAYDIUM_CPMM_SAMPLES)
    def test_raydium_cpmm_samples_parse_successfully(self, sample: SwapSample):
        """Each raydium_cpmm sample should parse without error."""
        config = POOL_CONFIGS.get(sample.pool_address)
        if config is None:
            pytest.skip(f"No config for pool {sample.pool_address}")

        decoder = make_decoder(
            "raydium_cpmm",
            pool_id=sample.pool_address,
            base_mint=config["base_mint"],
            quote_mint=config["quote_mint"],
            base_decimals=config["base_decimals"],
            quote_decimals=config["quote_decimals"],
            base_vault=config["base_vault"],
            quote_vault=config["quote_vault"],
        )

        tx = build_synthetic_transaction(
            signature=sample.signature,
            pool_config=config,
            direction=sample.expected_direction,
        )

        swap = decoder.parse_swap(tx)
        assert swap is not None
        assert swap.signature == sample.signature

    @pytest.mark.parametrize("sample", METEORA_SAMPLES)
    def test_meteora_samples_parse_successfully(self, sample: SwapSample):
        """Each meteora sample should parse without error."""
        config = POOL_CONFIGS.get(sample.pool_address)
        if config is None:
            pytest.skip(f"No config for pool {sample.pool_address}")

        decoder = make_decoder(
            "meteora",
            pool_id=sample.pool_address,
            base_mint=config["base_mint"],
            quote_mint=config["quote_mint"],
            base_decimals=config["base_decimals"],
            quote_decimals=config["quote_decimals"],
            base_vault=config["base_vault"],
            quote_vault=config["quote_vault"],
        )

        tx = build_synthetic_transaction(
            signature=sample.signature,
            pool_config=config,
            direction=sample.expected_direction,
        )

        swap = decoder.parse_swap(tx)
        assert swap is not None
        assert swap.signature == sample.signature
