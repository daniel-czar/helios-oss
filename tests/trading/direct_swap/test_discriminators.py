"""Tests for AMM discriminator constants and instruction layout.

These tests ensure that:
1. Discriminator constants match expected values
2. Instruction data layout is correct
3. SHA256 derivation for Anchor discriminators is valid
4. Evidence file consistency (drift detection)
"""

import hashlib
import json
import struct
from dataclasses import replace
from pathlib import Path
from typing import Optional

import pytest
from solders.pubkey import Pubkey

from helios.trading.direct_swap.protocol import PoolState
from helios.trading.direct_swap.builders.raydium_v4 import (
    RaydiumV4Builder,
    SWAP_BASE_IN,
)
from helios.trading.direct_swap.builders.raydium_cpmm import (
    RaydiumCPMMBuilder,
    SWAP_BASE_INPUT_DISCRIMINATOR,
)
from helios.trading.direct_swap.builders.meteora_damm_v2 import (
    MeteoraDAMMV2Builder,
    SWAP_DISCRIMINATOR as METEORA_SWAP_DISCRIMINATOR,
)
from helios.trading.direct_swap.builders.pumpswap import (
    BUY_DISCRIMINATOR as PUMPSWAP_BUY_DISCRIMINATOR,
    PumpswapBuilder,
    SELL_DISCRIMINATOR as PUMPSWAP_SELL_DISCRIMINATOR,
)
from helios.trading.direct_swap.registry import (
    RAYDIUM_V4_PROGRAM,
    RAYDIUM_CPMM_PROGRAM,
    METEORA_DAMM_V2_PROGRAM,
    PUMPSWAP_PROGRAM,
)


class TestDiscriminatorConstants:
    """Test that discriminator constants match expected values."""

    def test_raydium_v4_discriminator(self):
        """Test Raydium V4 swap_base_in discriminator."""
        assert SWAP_BASE_IN == 0x09
        # V4 uses single byte discriminator
        assert SWAP_BASE_IN.to_bytes(1, "big").hex() == "09"

    def test_raydium_cpmm_discriminator(self):
        """Test Raydium CPMM discriminator matches expected value."""
        assert SWAP_BASE_INPUT_DISCRIMINATOR.hex() == "8fbe5adac41e33de"
        assert len(SWAP_BASE_INPUT_DISCRIMINATOR) == 8

    def test_raydium_cpmm_sha256_derivation(self):
        """Test CPMM discriminator matches SHA256 derivation."""
        # Anchor discriminator = sha256("global:swap_base_input")[0:8]
        expected = hashlib.sha256(b"global:swap_base_input").digest()[:8]
        assert SWAP_BASE_INPUT_DISCRIMINATOR == expected
        assert expected.hex() == "8fbe5adac41e33de"

    def test_meteora_discriminator(self):
        """Test Meteora DAMM v2 discriminator."""
        assert METEORA_SWAP_DISCRIMINATOR.hex() == "f8c69e91e17587c8"
        assert len(METEORA_SWAP_DISCRIMINATOR) == 8

    def test_pumpswap_discriminators(self):
        """Test PumpSwap buy/sell discriminators."""
        assert PUMPSWAP_BUY_DISCRIMINATOR.hex() == "c62e1552b4d9e870"
        assert PUMPSWAP_SELL_DISCRIMINATOR.hex() == "33e685a4017f83ad"
        assert len(PUMPSWAP_BUY_DISCRIMINATOR) == 8
        assert len(PUMPSWAP_SELL_DISCRIMINATOR) == 8


class TestInstructionLayout:
    """Test that builders produce correct instruction data layout."""

    @staticmethod
    def create_dummy_pool_state(program_id: str) -> PoolState:
        """Create a minimal pool state for testing."""
        pool_state = PoolState(
            pool_address="11111111111111111111111111111112",
            program_id=program_id,
            base_vault="11111111111111111111111111111113",
            quote_vault="11111111111111111111111111111114",
            base_mint="11111111111111111111111111111115",
            quote_mint="So11111111111111111111111111111111111111112",
            base_reserve=1_000_000_000_000,
            quote_reserve=100_000_000_000,
            base_decimals=6,
            quote_decimals=9,
            fee_bps=25,
            extra={
                "coin_creator": str(Pubkey.new_unique()),
                "protocol_fee_recipient": str(Pubkey.new_unique()),
            },
        )

        # Add Serum accounts for V4
        if program_id == RAYDIUM_V4_PROGRAM:
            pool_state.extra.update(
                {
                    "serum_market": "11111111111111111111111111111119",
                    "serum_bids": "1111111111111111111111111111111A",
                    "serum_asks": "1111111111111111111111111111111B",
                    "serum_event_queue": "1111111111111111111111111111111C",
                    "serum_coin_vault": "1111111111111111111111111111111D",
                    "serum_pc_vault": "1111111111111111111111111111111E",
                    "serum_vault_signer": "1111111111111111111111111111111F",
                    "amm_open_orders": "1111111111111111111111111111111G",
                    "amm_target_orders": "1111111111111111111111111111111H",
                }
            )

        return pool_state

    def test_raydium_v4_instruction_layout(self):
        """Test Raydium V4 produces 17-byte instruction with correct discriminator."""
        builder = RaydiumV4Builder()
        pool_state = self.create_dummy_pool_state(RAYDIUM_V4_PROGRAM)

        instructions = builder.build_swap_instructions(
            pool_state=pool_state,
            input_mint=pool_state.base_mint,
            amount_in=1_000_000,
            min_amount_out=900_000_000,
            user_wallet=Pubkey.from_string("11111111111111111111111111111116"),
            user_input_ata=Pubkey.from_string("11111111111111111111111111111117"),
            user_output_ata=Pubkey.from_string("11111111111111111111111111111118"),
        )

        assert len(instructions) == 1
        ix = instructions[0]

        # Check data length
        assert len(ix.data) == 17

        # Check discriminator (first byte)
        assert ix.data[0] == 0x09

        # Check amounts are encoded correctly
        amount_in_decoded = struct.unpack("<Q", ix.data[1:9])[0]
        min_out_decoded = struct.unpack("<Q", ix.data[9:17])[0]
        assert amount_in_decoded == 1_000_000
        assert min_out_decoded == 900_000_000

    def test_raydium_cpmm_instruction_layout(self):
        """Test Raydium CPMM produces 24-byte instruction with correct discriminator."""
        builder = RaydiumCPMMBuilder()
        pool_state = self.create_dummy_pool_state(RAYDIUM_CPMM_PROGRAM)

        instructions = builder.build_swap_instructions(
            pool_state=pool_state,
            input_mint=pool_state.base_mint,
            amount_in=1_000_000,
            min_amount_out=900_000_000,
            user_wallet=Pubkey.from_string("11111111111111111111111111111116"),
            user_input_ata=Pubkey.from_string("11111111111111111111111111111117"),
            user_output_ata=Pubkey.from_string("11111111111111111111111111111118"),
        )

        assert len(instructions) == 1
        ix = instructions[0]

        # Check data length
        assert len(ix.data) == 24

        # Check discriminator (first 8 bytes)
        assert ix.data[:8] == SWAP_BASE_INPUT_DISCRIMINATOR
        assert ix.data[:8].hex() == "8fbe5adac41e33de"

        # Check amounts
        amount_in_decoded = struct.unpack("<Q", ix.data[8:16])[0]
        min_out_decoded = struct.unpack("<Q", ix.data[16:24])[0]
        assert amount_in_decoded == 1_000_000
        assert min_out_decoded == 900_000_000

    def test_meteora_instruction_layout(self):
        """Test Meteora DAMM v2 produces 24-byte instruction with correct discriminator."""
        builder = MeteoraDAMMV2Builder()
        pool_state = self.create_dummy_pool_state(METEORA_DAMM_V2_PROGRAM)

        instructions = builder.build_swap_instructions(
            pool_state=pool_state,
            input_mint=pool_state.base_mint,
            amount_in=1_000_000,
            min_amount_out=900_000_000,
            user_wallet=Pubkey.from_string("11111111111111111111111111111116"),
            user_input_ata=Pubkey.from_string("11111111111111111111111111111117"),
            user_output_ata=Pubkey.from_string("11111111111111111111111111111118"),
        )

        assert len(instructions) == 1
        ix = instructions[0]

        # Check data length
        assert len(ix.data) == 24

        # Check discriminator (first 8 bytes)
        assert ix.data[:8] == METEORA_SWAP_DISCRIMINATOR
        assert ix.data[:8].hex() == "f8c69e91e17587c8"

        # Check amounts
        amount_in_decoded = struct.unpack("<Q", ix.data[8:16])[0]
        min_out_decoded = struct.unpack("<Q", ix.data[16:24])[0]
        assert amount_in_decoded == 1_000_000
        assert min_out_decoded == 900_000_000

    def test_pumpswap_sell_instruction_layout(self):
        """Test PumpSwap sell produces 24-byte instruction with correct discriminator."""
        builder = PumpswapBuilder()
        pool_state = self.create_dummy_pool_state(PUMPSWAP_PROGRAM)

        instructions = builder.build_swap_instructions(
            pool_state=pool_state,
            input_mint=pool_state.base_mint,
            amount_in=1_000_000,
            min_amount_out=900_000_000,
            user_wallet=Pubkey.from_string("11111111111111111111111111111116"),
            user_input_ata=Pubkey.from_string("11111111111111111111111111111117"),
            user_output_ata=Pubkey.from_string("11111111111111111111111111111118"),
        )

        assert len(instructions) == 1
        ix = instructions[0]

        # Check data length
        assert len(ix.data) == 24

        # Check discriminator (first 8 bytes)
        assert ix.data[:8] == PUMPSWAP_SELL_DISCRIMINATOR
        assert ix.data[:8].hex() == "33e685a4017f83ad"

        # Check amounts
        amount_in_decoded = struct.unpack("<Q", ix.data[8:16])[0]
        min_out_decoded = struct.unpack("<Q", ix.data[16:24])[0]
        assert amount_in_decoded == 1_000_000
        assert min_out_decoded == 900_000_000

    def test_pumpswap_buy_instruction_layout(self):
        """Test PumpSwap buy produces 25-byte exact-quote-in/min-output data."""
        builder = PumpswapBuilder()
        pool_state = self.create_dummy_pool_state(PUMPSWAP_PROGRAM)

        instructions = builder.build_swap_instructions(
            pool_state=pool_state,
            input_mint=pool_state.quote_mint,
            amount_in=1_000_000,
            min_amount_out=900_000_000,
            user_wallet=Pubkey.from_string("11111111111111111111111111111116"),
            user_input_ata=Pubkey.from_string("11111111111111111111111111111117"),
            user_output_ata=Pubkey.from_string("11111111111111111111111111111118"),
        )

        ix = instructions[0]
        assert len(ix.data) == 25
        assert ix.data[:8] == PUMPSWAP_BUY_DISCRIMINATOR
        quote_in_decoded = struct.unpack("<Q", ix.data[8:16])[0]
        min_out_decoded = struct.unpack("<Q", ix.data[16:24])[0]
        track_volume_decoded = struct.unpack("<?", ix.data[24:25])[0]
        assert quote_in_decoded == 1_000_000
        assert min_out_decoded == 900_000_000
        assert track_volume_decoded is False

    def test_pumpswap_inverted_execution_uses_sell_discriminator_for_semantic_buy(self):
        """WSOL-first execution pools flip semantic buys onto the sell instruction."""
        builder = PumpswapBuilder()
        seed_state = self.create_dummy_pool_state(PUMPSWAP_PROGRAM)
        pool_state = replace(
            seed_state,
            execution_base_mint=seed_state.quote_mint,
            execution_quote_mint=seed_state.base_mint,
            execution_base_vault=seed_state.quote_vault,
            execution_quote_vault=seed_state.base_vault,
        )

        instructions = builder.build_swap_instructions(
            pool_state=pool_state,
            input_mint=pool_state.quote_mint,
            amount_in=1_000_000,
            min_amount_out=900_000_000,
            user_wallet=Pubkey.from_string("11111111111111111111111111111116"),
            user_input_ata=Pubkey.from_string("11111111111111111111111111111117"),
            user_output_ata=Pubkey.from_string("11111111111111111111111111111118"),
        )

        ix = instructions[0]
        assert ix.data[:8] == PUMPSWAP_SELL_DISCRIMINATOR
        amount_in_decoded = struct.unpack("<Q", ix.data[8:16])[0]
        min_out_decoded = struct.unpack("<Q", ix.data[16:24])[0]
        assert amount_in_decoded == 1_000_000
        assert min_out_decoded == 900_000_000


class TestEvidenceDriftDetection:
    """Test that builder constants match the verified evidence file."""

    @staticmethod
    def get_latest_evidence_file() -> Optional[Path]:
        """Find the latest discriminator verification JSON file."""
        repo_root = Path(__file__).resolve().parents[3]
        evidence_dir = repo_root / "dev" / "api_captures" / "rpc_evidence"
        if not evidence_dir.exists():
            return None

        # Find all discriminator_verification_*.json files
        evidence_files = list(evidence_dir.glob("discriminator_verification_*.json"))
        if not evidence_files:
            return None

        # Return the most recent one (by filename, which includes timestamp)
        return sorted(evidence_files)[-1]

    def test_discriminators_match_evidence(self):
        """Test that current discriminators match the evidence file."""
        evidence_file = self.get_latest_evidence_file()
        if not evidence_file:
            pytest.skip("No evidence file found")

        with open(evidence_file, "r", encoding="utf-8") as f:
            evidence = json.load(f)

        # Check Raydium V4
        if "raydium_v4" in evidence:
            expected = evidence["raydium_v4"]["discriminator_hex"]
            actual = f"{SWAP_BASE_IN:02x}"
            assert (
                actual == expected
            ), f"V4 discriminator mismatch: {actual} != {expected}"

        # Check Raydium CPMM
        if "raydium_cpmm" in evidence:
            expected = evidence["raydium_cpmm"]["discriminator_hex"]
            actual = SWAP_BASE_INPUT_DISCRIMINATOR.hex()
            assert (
                actual == expected
            ), f"CPMM discriminator mismatch: {actual} != {expected}"

        # Check Meteora DAMM v2
        if "meteora_damm_v2" in evidence:
            expected = evidence["meteora_damm_v2"]["discriminator_hex"]
            actual = METEORA_SWAP_DISCRIMINATOR.hex()
            assert (
                actual == expected
            ), f"Meteora discriminator mismatch: {actual} != {expected}"

        # Check Pumpswap
        if "pumpswap" in evidence:
            expected = evidence["pumpswap"]["discriminator_hex"]
            actual = PUMPSWAP_SELL_DISCRIMINATOR.hex()
            assert (
                actual == expected
            ), f"Pumpswap discriminator mismatch: {actual} != {expected}"


class TestAccountOrdering:
    """Test that account ordering matches expected patterns."""

    def test_v4_account_count(self):
        """Test V4 has exactly 18 accounts."""
        builder = RaydiumV4Builder()
        pool_state = TestInstructionLayout.create_dummy_pool_state(RAYDIUM_V4_PROGRAM)

        instructions = builder.build_swap_instructions(
            pool_state=pool_state,
            input_mint=pool_state.base_mint,
            amount_in=1_000_000,
            min_amount_out=900_000_000,
            user_wallet=Pubkey.from_string("11111111111111111111111111111116"),
            user_input_ata=Pubkey.from_string("11111111111111111111111111111117"),
            user_output_ata=Pubkey.from_string("11111111111111111111111111111118"),
        )

        assert len(instructions[0].accounts) == 18
        # Last account should be signer (user wallet)
        assert instructions[0].accounts[17].is_signer

    def test_cpmm_account_count(self):
        """Test CPMM has exactly 13 accounts."""
        builder = RaydiumCPMMBuilder()
        pool_state = TestInstructionLayout.create_dummy_pool_state(RAYDIUM_CPMM_PROGRAM)

        instructions = builder.build_swap_instructions(
            pool_state=pool_state,
            input_mint=pool_state.base_mint,
            amount_in=1_000_000,
            min_amount_out=900_000_000,
            user_wallet=Pubkey.from_string("11111111111111111111111111111116"),
            user_input_ata=Pubkey.from_string("11111111111111111111111111111117"),
            user_output_ata=Pubkey.from_string("11111111111111111111111111111118"),
        )

        assert len(instructions[0].accounts) == 13
        # First account should be signer (payer)
        assert instructions[0].accounts[0].is_signer

    def test_meteora_account_count(self):
        """Test Meteora has exactly 15 accounts."""
        builder = MeteoraDAMMV2Builder()
        pool_state = TestInstructionLayout.create_dummy_pool_state(
            METEORA_DAMM_V2_PROGRAM
        )

        instructions = builder.build_swap_instructions(
            pool_state=pool_state,
            input_mint=pool_state.base_mint,
            amount_in=1_000_000,
            min_amount_out=900_000_000,
            user_wallet=Pubkey.from_string("11111111111111111111111111111116"),
            user_input_ata=Pubkey.from_string("11111111111111111111111111111117"),
            user_output_ata=Pubkey.from_string("11111111111111111111111111111118"),
        )

        # Note: Meteora builder shows 14 accounts in comment but implementation has 15
        assert len(instructions[0].accounts) == 15
        # User account (index 12) should be signer
        assert instructions[0].accounts[12].is_signer

    def test_pumpswap_sell_account_count(self):
        """Test PumpSwap sell has the live 21-account fixed layout."""
        builder = PumpswapBuilder()
        pool_state = TestInstructionLayout.create_dummy_pool_state(PUMPSWAP_PROGRAM)

        instructions = builder.build_swap_instructions(
            pool_state=pool_state,
            input_mint=pool_state.base_mint,
            amount_in=1_000_000,
            min_amount_out=900_000_000,
            user_wallet=Pubkey.from_string("11111111111111111111111111111116"),
            user_input_ata=Pubkey.from_string("11111111111111111111111111111117"),
            user_output_ata=Pubkey.from_string("11111111111111111111111111111118"),
        )

        assert len(instructions[0].accounts) == 21
        # User account (index 1) should be signer
        assert instructions[0].accounts[1].is_signer

    def test_pumpswap_buy_account_count(self):
        """Test PumpSwap buy has the live 23-account fixed layout."""
        builder = PumpswapBuilder()
        pool_state = TestInstructionLayout.create_dummy_pool_state(PUMPSWAP_PROGRAM)

        instructions = builder.build_swap_instructions(
            pool_state=pool_state,
            input_mint=pool_state.quote_mint,
            amount_in=1_000_000,
            min_amount_out=900_000_000,
            user_wallet=Pubkey.from_string("11111111111111111111111111111116"),
            user_input_ata=Pubkey.from_string("11111111111111111111111111111117"),
            user_output_ata=Pubkey.from_string("11111111111111111111111111111118"),
        )

        assert len(instructions[0].accounts) == 23
