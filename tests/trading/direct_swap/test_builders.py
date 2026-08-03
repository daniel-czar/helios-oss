"""Unit tests for AMM swap builders."""

import struct

import pytest

from solders.pubkey import Pubkey

from helios.trading.direct_swap.protocol import PoolState, SwapDirection
from helios.trading.direct_swap.builders.raydium_cpmm import (
    RaydiumCPMMBuilder,
    SWAP_BASE_INPUT_DISCRIMINATOR,
)
from helios.trading.direct_swap.builders.raydium_v4 import (
    RaydiumV4Builder,
    SWAP_BASE_IN,
)
from helios.trading.direct_swap.registry import (
    RAYDIUM_V4_PROGRAM,
    RAYDIUM_CPMM_PROGRAM,
)


def create_test_pool_state(program_id: str) -> PoolState:
    """Create a test pool state."""
    return PoolState(
        pool_address="11111111111111111111111111111112",  # Valid base58 - 44 chars
        program_id=program_id,
        base_vault="11111111111111111111111111111113",
        quote_vault="11111111111111111111111111111114",
        base_mint="11111111111111111111111111111115",
        quote_mint="So11111111111111111111111111111111111111112",  # WSOL
        base_reserve=1_000_000_000,  # 1000 tokens @ 6 decimals
        quote_reserve=100_000_000_000,  # 100 SOL @ 9 decimals
        base_decimals=6,
        quote_decimals=9,
        fee_bps=25,
        extra={},
    )


class TestRaydiumCPMMBuilder:
    """Test Raydium CPMM builder."""

    def test_build_swap_instruction(self):
        """Test building a CPMM swap instruction."""
        builder = RaydiumCPMMBuilder()
        pool_state = create_test_pool_state(RAYDIUM_CPMM_PROGRAM)

        user_wallet = Pubkey.from_string("11111111111111111111111111111116")
        user_input_ata = Pubkey.from_string("11111111111111111111111111111117")
        user_output_ata = Pubkey.from_string("11111111111111111111111111111118")

        instructions = builder.build_swap_instructions(
            pool_state=pool_state,
            input_mint=pool_state.base_mint,
            amount_in=100_000_000,  # 100 tokens
            min_amount_out=9_000_000_000,  # 9 SOL minimum
            user_wallet=user_wallet,
            user_input_ata=user_input_ata,
            user_output_ata=user_output_ata,
        )

        assert len(instructions) == 1
        ix = instructions[0]

        # Check program ID
        assert str(ix.program_id) == RAYDIUM_CPMM_PROGRAM

        # Check instruction data
        assert len(ix.data) == 24
        assert ix.data[:8] == SWAP_BASE_INPUT_DISCRIMINATOR
        amount_in_parsed = struct.unpack("<Q", ix.data[8:16])[0]
        min_out_parsed = struct.unpack("<Q", ix.data[16:24])[0]
        assert amount_in_parsed == 100_000_000
        assert min_out_parsed == 9_000_000_000

        # Check account count
        assert len(ix.accounts) == 13

        # Check signer
        assert ix.accounts[0].is_signer  # payer
        assert ix.accounts[0].pubkey == user_wallet

    def test_build_swap_instruction_full_account_meta_matrix(self):
        """Assert exact is_signer and is_writable for all 13 CPMM accounts."""
        builder = RaydiumCPMMBuilder()
        pool_state = create_test_pool_state(RAYDIUM_CPMM_PROGRAM)

        user_wallet = Pubkey.from_string("11111111111111111111111111111116")
        user_input_ata = Pubkey.from_string("11111111111111111111111111111117")
        user_output_ata = Pubkey.from_string("11111111111111111111111111111118")

        (ix,) = builder.build_swap_instructions(
            pool_state=pool_state,
            input_mint=pool_state.base_mint,
            amount_in=100_000_000,
            min_amount_out=9_000_000_000,
            user_wallet=user_wallet,
            user_input_ata=user_input_ata,
            user_output_ata=user_output_ata,
        )

        # Expected signer/writable per CPMM IDL account order
        expected_flags = [
            # (is_signer, is_writable)
            (True, True),  # 0.  payer
            (False, False),  # 1.  authority (PDA)
            (False, False),  # 2.  amm_config
            (False, True),  # 3.  pool_state
            (False, True),  # 4.  input_token_account
            (False, True),  # 5.  output_token_account
            (False, True),  # 6.  input_vault
            (False, True),  # 7.  output_vault
            (False, False),  # 8.  input_token_program
            (False, False),  # 9.  output_token_program
            (False, False),  # 10. input_token_mint
            (False, False),  # 11. output_token_mint
            (False, True),  # 12. observation_state
        ]
        for i, (signer, writable) in enumerate(expected_flags):
            assert ix.accounts[i].is_signer == signer, f"account[{i}].is_signer"
            assert ix.accounts[i].is_writable == writable, f"account[{i}].is_writable"

        # Key account identity checks (base->quote direction)
        assert ix.accounts[0].pubkey == user_wallet
        assert str(ix.accounts[3].pubkey) == pool_state.pool_address
        assert str(ix.accounts[6].pubkey) == pool_state.base_vault  # input vault
        assert str(ix.accounts[7].pubkey) == pool_state.quote_vault  # output vault
        assert ix.accounts[4].pubkey == user_input_ata
        assert ix.accounts[5].pubkey == user_output_ata

    def test_calculate_output(self):
        """Test output calculation."""
        builder = RaydiumCPMMBuilder()
        pool_state = create_test_pool_state(RAYDIUM_CPMM_PROGRAM)

        # Swap 100 base tokens for quote
        output = builder.calculate_output(
            pool_state=pool_state,
            input_mint=pool_state.base_mint,
            amount_in=100_000_000,  # 100 tokens
        )

        # With 1:100 ratio and 25 bps fee
        # Expected output should be around 9.9 SOL (minus fee)
        assert output > 9_000_000_000  # More than 9 SOL
        assert output < 10_000_000_000  # Less than 10 SOL

    def test_swap_direction(self):
        """Test swap direction detection."""
        builder = RaydiumCPMMBuilder()
        pool_state = create_test_pool_state(RAYDIUM_CPMM_PROGRAM)

        # Base to quote
        direction = builder.get_swap_direction(pool_state, pool_state.base_mint)
        assert direction == SwapDirection.BASE_TO_QUOTE

        # Quote to base
        direction = builder.get_swap_direction(pool_state, pool_state.quote_mint)
        assert direction == SwapDirection.QUOTE_TO_BASE


class TestRaydiumV4Builder:
    """Test Raydium V4 builder."""

    def test_build_swap_instruction_with_serum(self):
        """Test building a V4 swap instruction with Serum accounts."""
        builder = RaydiumV4Builder()
        pool_state = create_test_pool_state(RAYDIUM_V4_PROGRAM)

        # Add Serum accounts to extra data
        pool_state.extra.update(
            {
                "amm_authority": "1111111111111111111111111111111Z",
                "serum_market": "11111111111111111111111111111119",
                "serum_program_id": "1111111111111111111111111111111Y",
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

        user_wallet = Pubkey.from_string("11111111111111111111111111111116")
        user_input_ata = Pubkey.from_string("11111111111111111111111111111117")
        user_output_ata = Pubkey.from_string("11111111111111111111111111111118")

        instructions = builder.build_swap_instructions(
            pool_state=pool_state,
            input_mint=pool_state.base_mint,
            amount_in=100_000_000,
            min_amount_out=9_000_000_000,
            user_wallet=user_wallet,
            user_input_ata=user_input_ata,
            user_output_ata=user_output_ata,
        )

        assert len(instructions) == 1
        ix = instructions[0]

        # Check program ID
        assert str(ix.program_id) == RAYDIUM_V4_PROGRAM

        # Check instruction data (17 bytes)
        assert len(ix.data) == 17
        assert ix.data[0] == SWAP_BASE_IN  # 0x09
        amount_in_parsed = struct.unpack("<Q", ix.data[1:9])[0]
        min_out_parsed = struct.unpack("<Q", ix.data[9:17])[0]
        assert amount_in_parsed == 100_000_000
        assert min_out_parsed == 9_000_000_000

        # Check account count (18 accounts for V4)
        assert len(ix.accounts) == 18

        # Check authority + market-program slots use fetched values when present
        assert str(ix.accounts[2].pubkey) == pool_state.extra["amm_authority"]
        assert str(ix.accounts[7].pubkey) == pool_state.extra["serum_program_id"]

        # Check signer (last account)
        assert ix.accounts[17].is_signer  # user_source_owner
        assert ix.accounts[17].pubkey == user_wallet

    def test_build_swap_instruction_full_account_meta_matrix(self):
        """Assert exact is_signer and is_writable for all 18 V4 accounts."""
        builder = RaydiumV4Builder()
        pool_state = create_test_pool_state(RAYDIUM_V4_PROGRAM)
        pool_state.extra.update(
            {
                "amm_authority": "1111111111111111111111111111111Z",
                "serum_market": "11111111111111111111111111111119",
                "serum_program_id": "1111111111111111111111111111111Y",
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

        user_wallet = Pubkey.from_string("11111111111111111111111111111116")
        user_input_ata = Pubkey.from_string("11111111111111111111111111111117")
        user_output_ata = Pubkey.from_string("11111111111111111111111111111118")

        (ix,) = builder.build_swap_instructions(
            pool_state=pool_state,
            input_mint=pool_state.base_mint,
            amount_in=100_000_000,
            min_amount_out=9_000_000_000,
            user_wallet=user_wallet,
            user_input_ata=user_input_ata,
            user_output_ata=user_output_ata,
        )

        # Expected signer/writable per V4 account order
        expected_flags = [
            # (is_signer, is_writable)
            (False, False),  # 0.  TOKEN_PROGRAM_ID
            (False, True),  # 1.  amm_id (pool state)
            (False, False),  # 2.  amm_authority (PDA)
            (False, True),  # 3.  amm_open_orders
            (False, True),  # 4.  amm_target_orders
            (False, True),  # 5.  pool_coin_token_account (base vault)
            (False, True),  # 6.  pool_pc_token_account (quote vault)
            (False, False),  # 7.  serum_program_id
            (False, True),  # 8.  serum_market
            (False, True),  # 9.  serum_bids
            (False, True),  # 10. serum_asks
            (False, True),  # 11. serum_event_queue
            (False, True),  # 12. serum_coin_vault_account
            (False, True),  # 13. serum_pc_vault_account
            (False, False),  # 14. serum_vault_signer
            (False, True),  # 15. user_source_token_account
            (False, True),  # 16. user_destination_token_account
            (True, False),  # 17. user_source_owner (signer)
        ]
        for i, (signer, writable) in enumerate(expected_flags):
            assert ix.accounts[i].is_signer == signer, f"account[{i}].is_signer"
            assert ix.accounts[i].is_writable == writable, f"account[{i}].is_writable"

        # Key account identity checks
        assert ix.accounts[17].pubkey == user_wallet
        assert str(ix.accounts[1].pubkey) == pool_state.pool_address
        assert str(ix.accounts[5].pubkey) == pool_state.base_vault
        assert str(ix.accounts[6].pubkey) == pool_state.quote_vault
        assert str(ix.accounts[2].pubkey) == pool_state.extra["amm_authority"]
        assert str(ix.accounts[7].pubkey) == pool_state.extra["serum_program_id"]
        assert str(ix.accounts[8].pubkey) == pool_state.extra["serum_market"]
        assert str(ix.accounts[3].pubkey) == pool_state.extra["amm_open_orders"]
        assert str(ix.accounts[4].pubkey) == pool_state.extra["amm_target_orders"]
        assert ix.accounts[15].pubkey == user_input_ata
        assert ix.accounts[16].pubkey == user_output_ata

    def test_missing_serum_accounts_raises(self):
        """Test that missing Serum accounts raises error."""
        builder = RaydiumV4Builder()
        pool_state = create_test_pool_state(RAYDIUM_V4_PROGRAM)
        # Don't add Serum accounts

        user_wallet = Pubkey.from_string("11111111111111111111111111111116")
        user_input_ata = Pubkey.from_string("11111111111111111111111111111117")
        user_output_ata = Pubkey.from_string("11111111111111111111111111111118")

        with pytest.raises(ValueError, match="Missing Serum account"):
            builder.build_swap_instructions(
                pool_state=pool_state,
                input_mint=pool_state.base_mint,
                amount_in=100_000_000,
                min_amount_out=9_000_000_000,
                user_wallet=user_wallet,
                user_input_ata=user_input_ata,
                user_output_ata=user_output_ata,
            )
