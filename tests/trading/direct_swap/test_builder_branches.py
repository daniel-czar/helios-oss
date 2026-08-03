"""Additional unit tests for direct swap builders.

Focus on meaningful uncovered branches:
- BaseSwapBuilder edge cases (invalid mint, default fee, Token-2022 program selection)
- Quote->base instruction paths for builders with directional account switching
- Builder fallbacks when optional accounts are missing from PoolState.extra
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from solders.instruction import Instruction
from solders.pubkey import Pubkey
from spl.token.instructions import get_associated_token_address

from helios.trading.direct_swap.builders.base import (
    BaseSwapBuilder,
    TOKEN_2022_PROGRAM_ID,
    TOKEN_PROGRAM_ID,
)
from helios.trading.direct_swap.builders.meteora_damm_v2 import MeteoraDAMMV2Builder
from helios.trading.direct_swap.builders.pumpswap import (
    CLAIM_CASHBACK_DISCRIMINATOR,
    INIT_USER_VOLUME_ACCUMULATOR_DISCRIMINATOR,
    PUMP_FEE_PROGRAM_ID,
    PumpswapBuilder,
)
from helios.trading.direct_swap.builders.raydium_cpmm import RaydiumCPMMBuilder
from helios.trading.direct_swap.builders.raydium_v4 import RaydiumV4Builder
from helios.trading.direct_swap.protocol import PoolState
from helios.trading.direct_swap.registry import (
    METEORA_DAMM_V2_PROGRAM,
    PUMPSWAP_PROGRAM,
    RAYDIUM_CPMM_PROGRAM,
    RAYDIUM_V4_PROGRAM,
)


WSOL_MINT = "So11111111111111111111111111111111111111112"


def _pool_state(
    program_id: str,
    *,
    fee_bps: int = 25,
    base_token_program: str = str(TOKEN_PROGRAM_ID),
    quote_token_program: str = str(TOKEN_PROGRAM_ID),
    base_mint: str | None = None,
    quote_mint: str | None = None,
    execution_inverted: bool = False,
) -> PoolState:
    resolved_base_mint = base_mint or str(Pubkey.new_unique())
    resolved_quote_mint = quote_mint or str(Pubkey.new_unique())
    base_vault = str(Pubkey.new_unique())
    quote_vault = str(Pubkey.new_unique())
    if execution_inverted:
        execution_base_vault = quote_vault
        execution_quote_vault = base_vault
        execution_base_mint = resolved_quote_mint
        execution_quote_mint = resolved_base_mint
        execution_base_token_program = quote_token_program
        execution_quote_token_program = base_token_program
    else:
        execution_base_vault = base_vault
        execution_quote_vault = quote_vault
        execution_base_mint = resolved_base_mint
        execution_quote_mint = resolved_quote_mint
        execution_base_token_program = base_token_program
        execution_quote_token_program = quote_token_program
    return PoolState(
        pool_address=str(Pubkey.new_unique()),
        program_id=program_id,
        base_vault=base_vault,
        quote_vault=quote_vault,
        base_mint=resolved_base_mint,
        quote_mint=resolved_quote_mint,
        base_reserve=1_000_000,
        quote_reserve=2_000_000,
        base_decimals=6,
        quote_decimals=6,
        fee_bps=fee_bps,
        base_token_program=base_token_program,
        quote_token_program=quote_token_program,
        execution_base_vault=execution_base_vault,
        execution_quote_vault=execution_quote_vault,
        execution_base_mint=execution_base_mint,
        execution_quote_mint=execution_quote_mint,
        execution_base_token_program=execution_base_token_program,
        execution_quote_token_program=execution_quote_token_program,
        extra={
            "coin_creator": str(Pubkey.new_unique()),
            "protocol_fee_recipient": str(Pubkey.new_unique()),
        },
    )


def _derive_expected_user_volume_accumulator(user_wallet: Pubkey) -> Pubkey:
    pda, _ = Pubkey.find_program_address(
        [b"user_volume_accumulator", bytes(user_wallet)],
        Pubkey.from_string(PUMPSWAP_PROGRAM),
    )
    return pda


def _derive_expected_cashback_wsol_ata(user_wallet: Pubkey) -> tuple[Pubkey, Pubkey]:
    user_volume_accumulator = _derive_expected_user_volume_accumulator(user_wallet)
    cashback_wsol_ata = get_associated_token_address(
        user_volume_accumulator,
        Pubkey.from_string(WSOL_MINT),
        token_program_id=TOKEN_PROGRAM_ID,
    )
    return user_volume_accumulator, cashback_wsol_ata


class _TestBuilder(BaseSwapBuilder):
    PROGRAM_ID = str(Pubkey.new_unique())
    DEFAULT_FEE_BPS = 33

    def _build_swap_instruction(
        self,
        pool_state: PoolState,
        input_mint: str,
        amount_in: int,
        min_amount_out: int,
        user_wallet: Pubkey,
        user_input_ata: Pubkey,
        user_output_ata: Pubkey,
    ) -> Instruction:
        return Instruction(
            program_id=Pubkey.from_string(self.PROGRAM_ID), accounts=[], data=b""
        )


class TestBaseSwapBuilder:
    def test_get_swap_direction_invalid_mint_raises(self) -> None:
        """Rejects swaps where input mint is not pool base/quote."""
        builder = _TestBuilder()
        pool = _pool_state(str(Pubkey.new_unique()))
        with pytest.raises(ValueError, match="Input mint .* not in pool"):
            builder.get_swap_direction(pool, str(Pubkey.new_unique()))

    def test_calculate_output_quote_to_base_uses_quote_as_input_reserve(self) -> None:
        """Quote->base swaps flip reserve_in/reserve_out inputs to math helper."""
        builder = _TestBuilder()
        pool = _pool_state(str(Pubkey.new_unique()))
        with patch(
            "helios.trading.direct_swap.builders.base.calculate_swap_output"
        ) as mock_calc:
            mock_calc.return_value = 123
            out = builder.calculate_output(pool, pool.quote_mint, 10_000)
            assert out == 123
            mock_calc.assert_called_once_with(
                pool.quote_reserve, pool.base_reserve, 10_000, pool.fee_bps
            )

    def test_get_fee_bps_falls_back_to_default_when_pool_fee_is_zero(self) -> None:
        """PoolState fee_bps<=0 uses builder default."""
        builder = _TestBuilder()
        pool = _pool_state(str(Pubkey.new_unique()), fee_bps=0)
        assert builder.get_fee_bps(pool) == builder.DEFAULT_FEE_BPS

    def test_get_token_program_selects_token_2022(self) -> None:
        """Token-2022 program string maps to TOKEN_2022_PROGRAM_ID."""
        builder = _TestBuilder()
        assert (
            builder._get_token_program(str(TOKEN_2022_PROGRAM_ID))
            == TOKEN_2022_PROGRAM_ID
        )  # type: ignore[attr-defined]
        assert builder._get_token_program(str(TOKEN_PROGRAM_ID)) == TOKEN_PROGRAM_ID  # type: ignore[attr-defined]

    def test_get_execution_swap_direction_uses_raw_execution_slots(self) -> None:
        """Execution direction follows protocol slots, not semantic base/quote labels."""
        builder = _TestBuilder()
        token_mint = str(Pubkey.new_unique())
        wsol_mint = "So11111111111111111111111111111111111111112"
        pool = _pool_state(
            str(Pubkey.new_unique()),
            base_mint=token_mint,
            quote_mint=wsol_mint,
            execution_inverted=True,
        )

        assert builder._get_execution_swap_direction(
            pool, pool.quote_mint
        ) == builder._get_execution_swap_direction(  # type: ignore[attr-defined]
            pool, pool.execution_base_mint
        )  # type: ignore[attr-defined]
        assert (
            builder._get_execution_swap_direction(pool, pool.quote_mint).value
            == "base_to_quote"
        )
        assert (
            builder._get_execution_swap_direction(pool, pool.base_mint).value
            == "quote_to_base"
        )


class TestBuilderDirectionBranches:
    def test_cpmm_quote_to_base_switches_vaults_and_programs_and_uses_amm_config(
        self,
    ) -> None:
        """CPMM quote->base swaps swap the input/output vault order and use amm_config from extra."""
        builder = RaydiumCPMMBuilder()
        pool = _pool_state(
            RAYDIUM_CPMM_PROGRAM, quote_token_program=str(TOKEN_2022_PROGRAM_ID)
        )
        pool.extra["amm_config"] = str(Pubkey.new_unique())

        user_wallet = Pubkey.new_unique()
        user_in = Pubkey.new_unique()
        user_out = Pubkey.new_unique()

        instructions = builder.build_swap_instructions(
            pool_state=pool,
            input_mint=pool.quote_mint,
            amount_in=123,
            min_amount_out=45,
            user_wallet=user_wallet,
            user_input_ata=user_in,
            user_output_ata=user_out,
        )

        (ix,) = instructions
        assert str(ix.program_id) == RAYDIUM_CPMM_PROGRAM

        # input_vault/output_vault flip for quote->base
        assert str(ix.accounts[6].pubkey) == pool.quote_vault
        assert str(ix.accounts[7].pubkey) == pool.base_vault

        # input token program uses quote_token_program (Token-2022), output uses base (SPL)
        assert ix.accounts[8].pubkey == TOKEN_2022_PROGRAM_ID
        assert ix.accounts[9].pubkey == TOKEN_PROGRAM_ID

        # amm_config (account 2) comes from extra
        assert str(ix.accounts[2].pubkey) == pool.extra["amm_config"]

        # Full signer/writable matrix for CPMM (quote->base direction)
        expected_flags = [
            (True, True),  # 0.  payer
            (False, False),  # 1.  authority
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

    def test_cpmm_uses_execution_order_when_semantic_orientation_is_inverted(
        self,
    ) -> None:
        """CPMM execution uses raw slot order even when semantic base/quote is inverted."""
        token_mint = str(Pubkey.new_unique())
        wsol_mint = "So11111111111111111111111111111111111111112"
        builder = RaydiumCPMMBuilder()
        pool = _pool_state(
            RAYDIUM_CPMM_PROGRAM,
            base_mint=token_mint,
            quote_mint=wsol_mint,
            base_token_program=str(TOKEN_2022_PROGRAM_ID),
            execution_inverted=True,
        )

        user_wallet = Pubkey.new_unique()
        user_in = Pubkey.new_unique()
        user_out = Pubkey.new_unique()

        (ix,) = builder.build_swap_instructions(
            pool_state=pool,
            input_mint=pool.quote_mint,
            amount_in=123,
            min_amount_out=45,
            user_wallet=user_wallet,
            user_input_ata=user_in,
            user_output_ata=user_out,
        )

        assert str(ix.accounts[6].pubkey) == pool.execution_base_vault
        assert str(ix.accounts[7].pubkey) == pool.execution_quote_vault
        assert str(ix.accounts[10].pubkey) == pool.execution_base_mint
        assert str(ix.accounts[11].pubkey) == pool.execution_quote_mint
        assert ix.accounts[8].pubkey == TOKEN_PROGRAM_ID
        assert ix.accounts[9].pubkey == TOKEN_2022_PROGRAM_ID

    def test_pumpswap_quote_to_base_switches_vaults_and_programs(self) -> None:
        """Pumpswap buy path uses base/quote ordering and live trailing accounts."""
        builder = PumpswapBuilder()
        pool = _pool_state(
            PUMPSWAP_PROGRAM, quote_token_program=str(TOKEN_2022_PROGRAM_ID)
        )

        user_wallet = Pubkey.new_unique()
        user_in = Pubkey.new_unique()
        user_out = Pubkey.new_unique()

        (ix,) = builder.build_swap_instructions(
            pool_state=pool,
            input_mint=pool.quote_mint,
            amount_in=1,
            min_amount_out=0,
            user_wallet=user_wallet,
            user_input_ata=user_in,
            user_output_ata=user_out,
        )

        # User token accounts are reordered to PumpSwap's fixed base/quote layout.
        assert ix.accounts[5].pubkey == user_out
        assert ix.accounts[6].pubkey == user_in
        assert str(ix.accounts[7].pubkey) == pool.base_vault
        assert str(ix.accounts[8].pubkey) == pool.quote_vault
        assert ix.accounts[11].pubkey == TOKEN_PROGRAM_ID
        assert ix.accounts[12].pubkey == TOKEN_2022_PROGRAM_ID
        assert str(ix.accounts[16].pubkey) == PUMPSWAP_PROGRAM

        # Full signer/writable matrix for current PumpSwap buy_exact_quote_in.
        expected_flags = [
            (False, True),  # 0.  pool
            (True, True),  # 1.  user (signer)
            (False, False),  # 2.  global_config
            (False, False),  # 3.  base_mint
            (False, False),  # 4.  quote_mint
            (False, True),  # 5.  user_base_token_account
            (False, True),  # 6.  user_quote_token_account
            (False, True),  # 7.  pool_base_token_account
            (False, True),  # 8.  pool_quote_token_account
            (False, False),  # 9.  protocol_fee_recipient
            (False, True),  # 10. protocol_fee_recipient_token_account
            (False, False),  # 11. base_token_program
            (False, False),  # 12. quote_token_program
            (False, False),  # 13. system_program
            (False, False),  # 14. associated_token_program
            (False, False),  # 15. event_authority
            (False, False),  # 16. program
            (False, True),  # 17. coin_creator_vault_ata
            (False, False),  # 18. coin_creator_vault_authority
            (False, False),  # 19. global_volume_accumulator
            (False, True),  # 20. user_volume_accumulator
            (False, False),  # 21. fee_config
            (False, False),  # 22. fee_program
        ]
        assert len(ix.accounts) == 23
        for i, (signer, writable) in enumerate(expected_flags):
            assert ix.accounts[i].is_signer == signer, f"account[{i}].is_signer"
            assert ix.accounts[i].is_writable == writable, f"account[{i}].is_writable"

    def test_pumpswap_buy_uses_execution_order_when_semantic_orientation_is_inverted(
        self,
    ) -> None:
        """PumpSwap semantic buys must switch to execution-order sell semantics."""
        token_mint = str(Pubkey.new_unique())
        wsol_mint = "So11111111111111111111111111111111111111112"
        builder = PumpswapBuilder()
        pool = _pool_state(
            PUMPSWAP_PROGRAM,
            base_mint=token_mint,
            quote_mint=wsol_mint,
            base_token_program=str(TOKEN_2022_PROGRAM_ID),
            execution_inverted=True,
        )

        user_wallet = Pubkey.new_unique()
        user_in = Pubkey.new_unique()
        user_out = Pubkey.new_unique()

        (ix,) = builder.build_swap_instructions(
            pool_state=pool,
            input_mint=pool.quote_mint,
            amount_in=1,
            min_amount_out=0,
            user_wallet=user_wallet,
            user_input_ata=user_in,
            user_output_ata=user_out,
        )

        assert str(ix.accounts[3].pubkey) == pool.execution_base_mint
        assert str(ix.accounts[4].pubkey) == pool.execution_quote_mint
        assert ix.accounts[5].pubkey == user_in
        assert ix.accounts[6].pubkey == user_out
        assert str(ix.accounts[7].pubkey) == pool.execution_base_vault
        assert str(ix.accounts[8].pubkey) == pool.execution_quote_vault
        assert ix.accounts[11].pubkey == TOKEN_PROGRAM_ID
        assert ix.accounts[12].pubkey == TOKEN_2022_PROGRAM_ID
        assert len(ix.accounts) == 21
        assert ix.data[:8].hex() == "33e685a4017f83ad"
        assert ix.accounts[19].pubkey == builder._derive_fee_config()  # type: ignore[attr-defined]
        assert ix.accounts[20].pubkey == PUMP_FEE_PROGRAM_ID

    def test_pumpswap_sell_uses_execution_order_buy_when_semantic_orientation_is_inverted(
        self,
    ) -> None:
        """PumpSwap semantic sells use exact-quote-in when execution slots are flipped."""
        token_mint = str(Pubkey.new_unique())
        wsol_mint = "So11111111111111111111111111111111111111112"
        builder = PumpswapBuilder()
        pool = _pool_state(
            PUMPSWAP_PROGRAM,
            base_mint=token_mint,
            quote_mint=wsol_mint,
            base_token_program=str(TOKEN_2022_PROGRAM_ID),
            execution_inverted=True,
        )

        user_wallet = Pubkey.new_unique()
        user_in = Pubkey.new_unique()
        user_out = Pubkey.new_unique()

        (ix,) = builder.build_swap_instructions(
            pool_state=pool,
            input_mint=pool.base_mint,
            amount_in=25,
            min_amount_out=10,
            user_wallet=user_wallet,
            user_input_ata=user_in,
            user_output_ata=user_out,
        )

        assert str(ix.accounts[3].pubkey) == pool.execution_base_mint
        assert str(ix.accounts[4].pubkey) == pool.execution_quote_mint
        assert ix.accounts[5].pubkey == user_out
        assert ix.accounts[6].pubkey == user_in
        assert len(ix.accounts) == 23
        assert ix.data[:8].hex() == "c62e1552b4d9e870"

    def test_pumpswap_cashback_buy_appends_accumulator_wsol_ata(self) -> None:
        """Cashback PumpSwap buys append the accumulator WSOL ATA and track volume."""
        builder = PumpswapBuilder()
        pool = _pool_state(PUMPSWAP_PROGRAM)
        pool.extra["is_cashback_coin"] = True
        pool.extra["is_cashback_enabled"] = True

        user_wallet = Pubkey.new_unique()
        user_in = Pubkey.new_unique()
        user_out = Pubkey.new_unique()

        (ix,) = builder.build_swap_instructions(
            pool_state=pool,
            input_mint=pool.quote_mint,
            amount_in=25,
            min_amount_out=10,
            user_wallet=user_wallet,
            user_input_ata=user_in,
            user_output_ata=user_out,
        )

        expected_accumulator, expected_cashback_wsol_ata = (
            _derive_expected_cashback_wsol_ata(user_wallet)
        )

        assert len(ix.accounts) == 24
        assert ix.accounts[20].pubkey == expected_accumulator
        assert ix.accounts[-1].pubkey == expected_cashback_wsol_ata
        assert ix.accounts[-1].is_writable is True
        assert ix.data[:8].hex() == "c62e1552b4d9e870"
        assert int.from_bytes(ix.data[8:16], "little") == 25
        assert int.from_bytes(ix.data[16:24], "little") == 10
        assert ix.data[-1] == 1

    def test_pumpswap_cashback_buy_skips_tracking_when_global_cashback_disabled(
        self,
    ) -> None:
        """Cashback-coin buys stay backward-compatible when global cashback is off."""
        builder = PumpswapBuilder()
        pool = _pool_state(PUMPSWAP_PROGRAM)
        pool.extra["is_cashback_coin"] = True
        pool.extra["is_cashback_enabled"] = False

        (ix,) = builder.build_swap_instructions(
            pool_state=pool,
            input_mint=pool.quote_mint,
            amount_in=25,
            min_amount_out=10,
            user_wallet=Pubkey.new_unique(),
            user_input_ata=Pubkey.new_unique(),
            user_output_ata=Pubkey.new_unique(),
        )

        assert len(ix.accounts) == 23
        assert ix.data[:8].hex() == "c62e1552b4d9e870"
        assert ix.data[-1] == 0

    def test_pumpswap_base_to_quote_uses_sell_layout(self) -> None:
        """Pumpswap sell path omits buy-only volume accounts and keeps base user ATA first."""
        builder = PumpswapBuilder()
        pool = _pool_state(PUMPSWAP_PROGRAM)

        user_wallet = Pubkey.new_unique()
        user_in = Pubkey.new_unique()
        user_out = Pubkey.new_unique()

        (ix,) = builder.build_swap_instructions(
            pool_state=pool,
            input_mint=pool.base_mint,
            amount_in=25,
            min_amount_out=10,
            user_wallet=user_wallet,
            user_input_ata=user_in,
            user_output_ata=user_out,
        )

        assert ix.accounts[5].pubkey == user_in
        assert ix.accounts[6].pubkey == user_out
        assert len(ix.accounts) == 21
        assert str(ix.accounts[16].pubkey) == PUMPSWAP_PROGRAM
        assert ix.accounts[-1].is_writable is False

    def test_pumpswap_cashback_sell_appends_accumulator_accounts(self) -> None:
        """Cashback PumpSwap sells append accumulator WSOL ATA then accumulator PDA."""
        builder = PumpswapBuilder()
        pool = _pool_state(PUMPSWAP_PROGRAM)
        pool.extra["is_cashback_coin"] = True
        pool.extra["is_cashback_enabled"] = True

        user_wallet = Pubkey.new_unique()
        user_in = Pubkey.new_unique()
        user_out = Pubkey.new_unique()

        (ix,) = builder.build_swap_instructions(
            pool_state=pool,
            input_mint=pool.base_mint,
            amount_in=25,
            min_amount_out=10,
            user_wallet=user_wallet,
            user_input_ata=user_in,
            user_output_ata=user_out,
        )

        expected_accumulator, expected_cashback_wsol_ata = (
            _derive_expected_cashback_wsol_ata(user_wallet)
        )

        assert len(ix.accounts) == 23
        assert ix.data[:8].hex() == "33e685a4017f83ad"
        assert ix.accounts[-2].pubkey == expected_cashback_wsol_ata
        assert ix.accounts[-2].is_writable is True
        assert ix.accounts[-1].pubkey == expected_accumulator
        assert ix.accounts[-1].is_writable is True

    def test_pumpswap_cashback_sell_skips_remaining_accounts_when_global_disabled(
        self,
    ) -> None:
        """Cashback-coin sells omit remaining accounts when global cashback is disabled."""
        builder = PumpswapBuilder()
        pool = _pool_state(PUMPSWAP_PROGRAM)
        pool.extra["is_cashback_coin"] = True
        pool.extra["is_cashback_enabled"] = False

        (ix,) = builder.build_swap_instructions(
            pool_state=pool,
            input_mint=pool.base_mint,
            amount_in=25,
            min_amount_out=10,
            user_wallet=Pubkey.new_unique(),
            user_input_ata=Pubkey.new_unique(),
            user_output_ata=Pubkey.new_unique(),
        )

        assert len(ix.accounts) == 21
        assert ix.data[:8].hex() == "33e685a4017f83ad"

    def test_pumpswap_cashback_buy_with_inverted_execution_uses_sell_cashback_accounts(
        self,
    ) -> None:
        """Execution-inverted semantic buys still append WSOL cashback sell accounts."""
        builder = PumpswapBuilder()
        pool = _pool_state(
            PUMPSWAP_PROGRAM,
            base_mint=str(Pubkey.new_unique()),
            quote_mint=WSOL_MINT,
            execution_inverted=True,
        )
        pool.extra["is_cashback_coin"] = True
        pool.extra["is_cashback_enabled"] = True

        user_wallet = Pubkey.new_unique()
        user_in = Pubkey.new_unique()
        user_out = Pubkey.new_unique()

        (ix,) = builder.build_swap_instructions(
            pool_state=pool,
            input_mint=pool.quote_mint,
            amount_in=25,
            min_amount_out=10,
            user_wallet=user_wallet,
            user_input_ata=user_in,
            user_output_ata=user_out,
        )

        expected_accumulator, expected_cashback_wsol_ata = (
            _derive_expected_cashback_wsol_ata(user_wallet)
        )

        assert ix.data[:8].hex() == "33e685a4017f83ad"
        assert len(ix.accounts) == 23
        assert ix.accounts[-2].pubkey == expected_cashback_wsol_ata
        assert ix.accounts[-1].pubkey == expected_accumulator

    def test_pumpswap_cashback_buy_with_inverted_execution_skips_remaining_accounts_when_global_disabled(
        self,
    ) -> None:
        """Execution-inverted semantic buys omit cashback remaining accounts when globally disabled."""
        builder = PumpswapBuilder()
        pool = _pool_state(
            PUMPSWAP_PROGRAM,
            base_mint=str(Pubkey.new_unique()),
            quote_mint=WSOL_MINT,
            execution_inverted=True,
        )
        pool.extra["is_cashback_coin"] = True
        pool.extra["is_cashback_enabled"] = False

        (ix,) = builder.build_swap_instructions(
            pool_state=pool,
            input_mint=pool.quote_mint,
            amount_in=25,
            min_amount_out=10,
            user_wallet=Pubkey.new_unique(),
            user_input_ata=Pubkey.new_unique(),
            user_output_ata=Pubkey.new_unique(),
        )

        assert ix.data[:8].hex() == "33e685a4017f83ad"
        assert len(ix.accounts) == 21

    def test_pumpswap_cashback_sell_with_inverted_execution_uses_buy_cashback_wsol_ata(
        self,
    ) -> None:
        """Execution-inverted semantic sells still append the fixed WSOL cashback ATA."""
        builder = PumpswapBuilder()
        pool = _pool_state(
            PUMPSWAP_PROGRAM,
            base_mint=str(Pubkey.new_unique()),
            quote_mint=WSOL_MINT,
            execution_inverted=True,
        )
        pool.extra["is_cashback_coin"] = True
        pool.extra["is_cashback_enabled"] = True

        user_wallet = Pubkey.new_unique()
        user_in = Pubkey.new_unique()
        user_out = Pubkey.new_unique()

        (ix,) = builder.build_swap_instructions(
            pool_state=pool,
            input_mint=pool.base_mint,
            amount_in=25,
            min_amount_out=10,
            user_wallet=user_wallet,
            user_input_ata=user_in,
            user_output_ata=user_out,
        )

        expected_accumulator, expected_cashback_wsol_ata = (
            _derive_expected_cashback_wsol_ata(user_wallet)
        )

        assert ix.data[:8].hex() == "c62e1552b4d9e870"
        assert len(ix.accounts) == 24
        assert ix.accounts[20].pubkey == expected_accumulator
        assert ix.accounts[-1].pubkey == expected_cashback_wsol_ata

    def test_pumpswap_cashback_sell_with_inverted_execution_skips_remaining_accounts_when_global_disabled(
        self,
    ) -> None:
        """Execution-inverted semantic sells omit cashback remaining accounts when globally disabled."""
        builder = PumpswapBuilder()
        pool = _pool_state(
            PUMPSWAP_PROGRAM,
            base_mint=str(Pubkey.new_unique()),
            quote_mint=WSOL_MINT,
            execution_inverted=True,
        )
        pool.extra["is_cashback_coin"] = True
        pool.extra["is_cashback_enabled"] = False

        (ix,) = builder.build_swap_instructions(
            pool_state=pool,
            input_mint=pool.base_mint,
            amount_in=25,
            min_amount_out=10,
            user_wallet=Pubkey.new_unique(),
            user_input_ata=Pubkey.new_unique(),
            user_output_ata=Pubkey.new_unique(),
        )

        assert ix.data[:8].hex() == "c62e1552b4d9e870"
        assert len(ix.accounts) == 23

    def test_pumpswap_builds_init_user_volume_accumulator_instruction(self) -> None:
        """First-time cashback users can initialize the Pump AMM accumulator."""
        builder = PumpswapBuilder()
        user_wallet = Pubkey.new_unique()
        expected_accumulator = _derive_expected_user_volume_accumulator(user_wallet)

        ix = builder.build_init_user_volume_accumulator_instruction(
            payer=user_wallet,
            user=user_wallet,
        )

        assert ix.data == INIT_USER_VOLUME_ACCUMULATOR_DISCRIMINATOR
        assert ix.accounts[0].pubkey == user_wallet
        assert ix.accounts[0].is_signer is True
        assert ix.accounts[0].is_writable is True
        assert ix.accounts[1].pubkey == user_wallet
        assert ix.accounts[2].pubkey == expected_accumulator
        assert ix.accounts[2].is_writable is True
        assert str(ix.accounts[-1].pubkey) == PUMPSWAP_PROGRAM

    def test_pumpswap_builds_claim_cashback_instruction(self) -> None:
        """PumpSwap cashback claims move accumulator WSOL into the user's WSOL ATA."""
        builder = PumpswapBuilder()
        user_wallet = Pubkey.new_unique()
        user_wsol_ata = Pubkey.new_unique()
        expected_accumulator, expected_cashback_wsol_ata = (
            _derive_expected_cashback_wsol_ata(user_wallet)
        )

        ix = builder.build_claim_cashback_instruction(
            user=user_wallet,
            user_wsol_token_account=user_wsol_ata,
        )

        assert ix.data == CLAIM_CASHBACK_DISCRIMINATOR
        assert ix.accounts[0].pubkey == user_wallet
        assert ix.accounts[0].is_writable is True
        assert ix.accounts[1].pubkey == expected_accumulator
        assert ix.accounts[1].is_writable is True
        assert str(ix.accounts[2].pubkey) == WSOL_MINT
        assert ix.accounts[4].pubkey == expected_cashback_wsol_ata
        assert ix.accounts[4].is_writable is True
        assert ix.accounts[5].pubkey == user_wsol_ata
        assert ix.accounts[5].is_writable is True
        assert str(ix.accounts[-1].pubkey) == PUMPSWAP_PROGRAM

    def test_pumpswap_missing_protocol_fee_recipient_raises(self) -> None:
        """Builder fails closed when state fetcher omits the PumpSwap fee recipient."""
        builder = PumpswapBuilder()
        pool = _pool_state(PUMPSWAP_PROGRAM)
        pool.extra.pop("protocol_fee_recipient")

        with pytest.raises(ValueError, match="missing protocol_fee_recipient metadata"):
            builder.build_swap_instructions(
                pool_state=pool,
                input_mint=pool.quote_mint,
                amount_in=25,
                min_amount_out=10,
                user_wallet=Pubkey.new_unique(),
                user_input_ata=Pubkey.new_unique(),
                user_output_ata=Pubkey.new_unique(),
            )

    def test_pumpswap_missing_coin_creator_raises(self) -> None:
        """Builder fails closed when state fetcher omits creator-vault metadata."""
        builder = PumpswapBuilder()
        pool = _pool_state(PUMPSWAP_PROGRAM)
        pool.extra.pop("coin_creator")

        with pytest.raises(ValueError, match="missing coin_creator metadata"):
            builder.build_swap_instructions(
                pool_state=pool,
                input_mint=pool.quote_mint,
                amount_in=25,
                min_amount_out=10,
                user_wallet=Pubkey.new_unique(),
                user_input_ata=Pubkey.new_unique(),
                user_output_ata=Pubkey.new_unique(),
            )

    def test_meteora_uses_extra_accounts_when_present_and_quote_to_base_direction(
        self,
    ) -> None:
        """Meteora builder prefers PoolState.extra account addresses over derived fallbacks."""
        builder = MeteoraDAMMV2Builder()
        pool = _pool_state(METEORA_DAMM_V2_PROGRAM)
        pool.extra.update(
            {
                "a_vault_lp_mint": str(Pubkey.new_unique()),
                "b_vault_lp_mint": str(Pubkey.new_unique()),
                "a_token_vault": str(Pubkey.new_unique()),
                "b_token_vault": str(Pubkey.new_unique()),
                "a_vault_lp": str(Pubkey.new_unique()),
                "b_vault_lp": str(Pubkey.new_unique()),
            }
        )

        user_wallet = Pubkey.new_unique()
        user_in = Pubkey.new_unique()
        user_out = Pubkey.new_unique()

        (ix,) = builder.build_swap_instructions(
            pool_state=pool,
            input_mint=pool.quote_mint,  # exercise QUOTE_TO_BASE branch
            amount_in=10,
            min_amount_out=5,
            user_wallet=user_wallet,
            user_input_ata=user_in,
            user_output_ata=user_out,
        )

        # Account positions for extra-derived values
        assert str(ix.accounts[5].pubkey) == pool.extra["a_token_vault"]
        assert str(ix.accounts[6].pubkey) == pool.extra["b_token_vault"]
        assert str(ix.accounts[7].pubkey) == pool.extra["a_vault_lp_mint"]
        assert str(ix.accounts[8].pubkey) == pool.extra["b_vault_lp_mint"]
        assert str(ix.accounts[9].pubkey) == pool.extra["a_vault_lp"]
        assert str(ix.accounts[10].pubkey) == pool.extra["b_vault_lp"]

        # Full signer/writable matrix for Meteora DAMM v2 (15 accounts)
        expected_flags = [
            (False, True),  # 0.  pool
            (False, True),  # 1.  user_source_token
            (False, True),  # 2.  user_destination_token
            (False, True),  # 3.  a_vault
            (False, True),  # 4.  b_vault
            (False, True),  # 5.  a_token_vault
            (False, True),  # 6.  b_token_vault
            (False, True),  # 7.  a_vault_lp_mint
            (False, True),  # 8.  b_vault_lp_mint
            (False, True),  # 9.  a_vault_lp
            (False, True),  # 10. b_vault_lp
            (False, True),  # 11. protocol_token_fee
            (True, False),  # 12. user (signer)
            (False, False),  # 13. vault_program
            (False, False),  # 14. token_program
        ]
        assert len(ix.accounts) == 15
        for i, (signer, writable) in enumerate(expected_flags):
            assert ix.accounts[i].is_signer == signer, f"account[{i}].is_signer"
            assert ix.accounts[i].is_writable == writable, f"account[{i}].is_writable"


class TestRaydiumV4Fallbacks:
    def test_raydium_v4_quote_to_base_and_missing_open_orders_uses_dummy_accounts(
        self,
    ) -> None:
        """Without amm_open_orders/amm_target_orders, V4 builder uses placeholder Pubkey."""
        builder = RaydiumV4Builder()
        pool = _pool_state(RAYDIUM_V4_PROGRAM)

        # Provide required Serum accounts but omit AMM open/target orders.
        pool.extra.update(
            {
                "serum_market": str(Pubkey.new_unique()),
                "serum_bids": str(Pubkey.new_unique()),
                "serum_asks": str(Pubkey.new_unique()),
                "serum_event_queue": str(Pubkey.new_unique()),
                "serum_coin_vault": str(Pubkey.new_unique()),
                "serum_pc_vault": str(Pubkey.new_unique()),
                "serum_vault_signer": str(Pubkey.new_unique()),
            }
        )

        user_wallet = Pubkey.new_unique()
        user_in = Pubkey.new_unique()
        user_out = Pubkey.new_unique()

        (ix,) = builder.build_swap_instructions(
            pool_state=pool,
            input_mint=pool.quote_mint,  # exercise QUOTE_TO_BASE branch
            amount_in=100,
            min_amount_out=90,
            user_wallet=user_wallet,
            user_input_ata=user_in,
            user_output_ata=user_out,
        )

        assert str(ix.program_id) == RAYDIUM_V4_PROGRAM
        assert (
            str(ix.accounts[3].pubkey) == "11111111111111111111111111111111"
        )  # open orders dummy
        assert (
            str(ix.accounts[4].pubkey) == "11111111111111111111111111111111"
        )  # target orders dummy

    def test_raydium_v4_uses_execution_vault_order_when_semantic_orientation_is_inverted(
        self,
    ) -> None:
        """V4 keeps fixed pool vault slots in raw execution order."""
        token_mint = str(Pubkey.new_unique())
        wsol_mint = "So11111111111111111111111111111111111111112"
        builder = RaydiumV4Builder()
        pool = _pool_state(
            RAYDIUM_V4_PROGRAM,
            base_mint=token_mint,
            quote_mint=wsol_mint,
            execution_inverted=True,
        )
        pool.extra.update(
            {
                "serum_market": str(Pubkey.new_unique()),
                "serum_bids": str(Pubkey.new_unique()),
                "serum_asks": str(Pubkey.new_unique()),
                "serum_event_queue": str(Pubkey.new_unique()),
                "serum_coin_vault": str(Pubkey.new_unique()),
                "serum_pc_vault": str(Pubkey.new_unique()),
                "serum_vault_signer": str(Pubkey.new_unique()),
                "amm_open_orders": str(Pubkey.new_unique()),
                "amm_target_orders": str(Pubkey.new_unique()),
            }
        )

        user_wallet = Pubkey.new_unique()
        user_in = Pubkey.new_unique()
        user_out = Pubkey.new_unique()

        (ix,) = builder.build_swap_instructions(
            pool_state=pool,
            input_mint=pool.quote_mint,
            amount_in=100,
            min_amount_out=90,
            user_wallet=user_wallet,
            user_input_ata=user_in,
            user_output_ata=user_out,
        )

        assert str(ix.accounts[5].pubkey) == pool.execution_base_vault
        assert str(ix.accounts[6].pubkey) == pool.execution_quote_vault

    def test_raydium_v4_get_fee_bps_falls_back_to_default(self) -> None:
        """fee_bps<=0 falls back to builder default."""
        builder = RaydiumV4Builder()
        pool = _pool_state(RAYDIUM_V4_PROGRAM, fee_bps=0)
        assert builder.get_fee_bps(pool) == builder.DEFAULT_FEE_BPS

    def test_raydium_v4_get_fee_bps_uses_pool_fee_when_available(self) -> None:
        """fee_bps>0 is taken directly from PoolState for V4."""
        builder = RaydiumV4Builder()
        pool = _pool_state(RAYDIUM_V4_PROGRAM, fee_bps=12)
        assert builder.get_fee_bps(pool) == 12

    def test_raydium_v4_derive_amm_authority_normal_path_differs_from_fallback(
        self,
    ) -> None:
        """When the fetcher provides a nonce, V4 authority uses Raydium's seed."""
        builder = RaydiumV4Builder()
        pool = _pool_state(RAYDIUM_V4_PROGRAM)
        pool.extra["amm_nonce"] = 254

        pda = builder._derive_amm_authority(pool)  # type: ignore[attr-defined]
        expected = Pubkey.create_program_address(
            [b"amm authority", bytes([254])],
            Pubkey.from_string(RAYDIUM_V4_PROGRAM),
        )
        assert pda == expected

    def test_raydium_v4_derive_amm_authority_falls_back_when_nonce_search_fails(
        self,
    ) -> None:
        """If nonce search fails, _derive_amm_authority falls back to seed-only PDA."""
        builder = RaydiumV4Builder()
        pool = _pool_state(RAYDIUM_V4_PROGRAM)

        original = Pubkey.find_program_address

        def _side_effect(seeds: list[bytes], program_id: Pubkey):  # type: ignore[override]
            if len(seeds) == 2:
                raise RuntimeError("simulate failure")
            return original(seeds, program_id)

        with patch(
            "helios.trading.direct_swap.builders.raydium_v4.Pubkey.find_program_address",
            side_effect=_side_effect,
        ):
            pda = builder._derive_amm_authority(pool)  # type: ignore[attr-defined]
            # Fallback uses single seed [pool_pubkey]
            expected, _ = original(
                [bytes(Pubkey.from_string(pool.pool_address))],
                Pubkey.from_string(RAYDIUM_V4_PROGRAM),
            )
            assert pda == expected
