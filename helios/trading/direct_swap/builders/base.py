# helios/trading/direct_swap/builders/base.py
"""Base class for AMM swap builders with shared logic."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import List, TYPE_CHECKING

from solders.instruction import Instruction
from solders.pubkey import Pubkey

from helios.trading.direct_swap.protocol import PoolState, SwapDirection
from helios.trading.direct_swap.math import calculate_swap_output

if TYPE_CHECKING:
    pass


# SPL Token program IDs
TOKEN_PROGRAM_ID = Pubkey.from_string("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA")
TOKEN_2022_PROGRAM_ID = Pubkey.from_string(
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
)
ASSOCIATED_TOKEN_PROGRAM_ID = Pubkey.from_string(
    "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"
)


class BaseSwapBuilder(ABC):
    """Base class with common functionality for all swap builders.

    Subclasses must implement:
    - PROGRAM_ID: str
    - DEFAULT_FEE_BPS: int
    - _build_swap_instruction(): The AMM-specific instruction
    - _get_account_metas(): The AMM-specific account ordering
    """

    PROGRAM_ID: str
    DEFAULT_FEE_BPS: int

    def get_swap_direction(
        self,
        pool_state: PoolState,
        input_mint: str,
    ) -> SwapDirection:
        """Determine swap direction based on input mint.

        Args:
            pool_state: Pool configuration
            input_mint: The mint being sold

        Returns:
            SwapDirection indicating which way the swap goes
        """
        if input_mint == pool_state.base_mint:
            return SwapDirection.BASE_TO_QUOTE
        elif input_mint == pool_state.quote_mint:
            return SwapDirection.QUOTE_TO_BASE
        else:
            raise ValueError(
                f"Input mint {input_mint} not in pool "
                f"(base={pool_state.base_mint}, quote={pool_state.quote_mint})"
            )

    def calculate_output(
        self,
        pool_state: PoolState,
        input_mint: str,
        amount_in: int,
    ) -> int:
        """Calculate expected output using constant-product formula.

        Uses best-effort fee estimation. Wide slippage tolerance
        compensates for any inaccuracy.
        """
        direction = self.get_swap_direction(pool_state, input_mint)
        fee_bps = self.get_fee_bps(pool_state)

        if direction == SwapDirection.BASE_TO_QUOTE:
            reserve_in = pool_state.base_reserve
            reserve_out = pool_state.quote_reserve
        else:
            reserve_in = pool_state.quote_reserve
            reserve_out = pool_state.base_reserve

        return calculate_swap_output(reserve_in, reserve_out, amount_in, fee_bps)

    def get_fee_bps(self, pool_state: PoolState) -> int:
        """Get fee in basis points.

        Default implementation returns pool state fee or class default.
        Override in subclasses that can read fees from pool state.
        """
        if pool_state.fee_bps is not None and pool_state.fee_bps > 0:
            return pool_state.fee_bps
        return self.DEFAULT_FEE_BPS

    def _input_is_execution_base(
        self,
        pool_state: PoolState,
        input_mint: str,
    ) -> bool:
        """Return whether the sold mint occupies the protocol's base slot."""
        return (
            self._get_execution_swap_direction(pool_state, input_mint)
            == SwapDirection.BASE_TO_QUOTE
        )

    def _get_execution_swap_direction(
        self,
        pool_state: PoolState,
        input_mint: str,
    ) -> SwapDirection:
        """Determine swap direction relative to the protocol execution slots."""
        if input_mint == pool_state.execution_base_mint:
            return SwapDirection.BASE_TO_QUOTE
        if input_mint == pool_state.execution_quote_mint:
            return SwapDirection.QUOTE_TO_BASE
        raise ValueError(
            f"Input mint {input_mint} not in execution order "
            f"(execution_base={pool_state.execution_base_mint}, "
            f"execution_quote={pool_state.execution_quote_mint})"
        )

    def _get_user_token_accounts_in_execution_order(
        self,
        pool_state: PoolState,
        input_mint: str,
        user_input_ata: Pubkey,
        user_output_ata: Pubkey,
    ) -> tuple[Pubkey, Pubkey]:
        """Return user token accounts ordered by the protocol's base/quote slots."""
        if self._input_is_execution_base(pool_state, input_mint):
            return user_input_ata, user_output_ata
        return user_output_ata, user_input_ata

    def build_swap_instructions(
        self,
        pool_state: PoolState,
        input_mint: str,
        amount_in: int,
        min_amount_out: int,
        user_wallet: Pubkey,
        user_input_ata: Pubkey,
        user_output_ata: Pubkey,
    ) -> List[Instruction]:
        """Build swap instruction(s) for this AMM.

        Returns a list containing the swap instruction.
        Subclasses may prepend additional instructions if needed.
        """
        instruction = self._build_swap_instruction(
            pool_state=pool_state,
            input_mint=input_mint,
            amount_in=amount_in,
            min_amount_out=min_amount_out,
            user_wallet=user_wallet,
            user_input_ata=user_input_ata,
            user_output_ata=user_output_ata,
        )
        return [instruction]

    @abstractmethod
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
        """Build the AMM-specific swap instruction.

        Implemented by each builder subclass.
        """
        ...

    def _get_token_program(self, token_program_str: str) -> Pubkey:
        """Convert token program string to Pubkey."""
        if token_program_str == str(TOKEN_2022_PROGRAM_ID):
            return TOKEN_2022_PROGRAM_ID
        return TOKEN_PROGRAM_ID
