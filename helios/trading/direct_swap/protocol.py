# helios/trading/direct_swap/protocol.py
"""Protocol definitions and types for direct AMM swap builders."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, List, Protocol, TYPE_CHECKING
from enum import Enum

if TYPE_CHECKING:
    from solders.instruction import Instruction
    from solders.pubkey import Pubkey


class SwapDirection(Enum):
    """Direction of swap relative to pool's base/quote orientation."""

    BASE_TO_QUOTE = "base_to_quote"  # Sell base, receive quote
    QUOTE_TO_BASE = "quote_to_base"  # Sell quote, receive base


@dataclass(frozen=True)
class PoolState:
    """Unified pool state for all supported AMMs.

    `base_*` / `quote_*` represent the caller-facing orientation already used by
    the broader direct-swap path. `execution_*` preserves the raw protocol
    account order that builders must use when constructing instructions.

    AMM-specific fields (e.g., Serum accounts for V4) are in `extra`.
    """

    pool_address: str  # Pool state account (base58)
    program_id: str  # AMM program ID
    base_vault: str  # SPL token account for base token
    quote_vault: str  # SPL token account for quote token
    base_mint: str  # Base token mint
    quote_mint: str  # Quote token mint
    base_reserve: int  # Current base vault balance (raw)
    quote_reserve: int  # Current quote vault balance (raw)
    base_decimals: int  # Decimals for base mint
    quote_decimals: int  # Decimals for quote mint
    fee_bps: int  # Fee in basis points (best-effort)

    # Token program IDs for vault accounts (SPL Token or Token-2022)
    base_token_program: str = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
    quote_token_program: str = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"

    # Raw protocol execution order. When unset, defaults to the caller-facing
    # base/quote fields above so existing semantic callers keep working.
    execution_base_vault: str = ""
    execution_quote_vault: str = ""
    execution_base_mint: str = ""
    execution_quote_mint: str = ""
    execution_base_token_program: str = ""
    execution_quote_token_program: str = ""

    # AMM-specific extended state (e.g., Serum accounts for V4)
    extra: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Default execution fields to the existing base/quote orientation."""
        if not self.execution_base_vault:
            object.__setattr__(self, "execution_base_vault", self.base_vault)
        if not self.execution_quote_vault:
            object.__setattr__(self, "execution_quote_vault", self.quote_vault)
        if not self.execution_base_mint:
            object.__setattr__(self, "execution_base_mint", self.base_mint)
        if not self.execution_quote_mint:
            object.__setattr__(self, "execution_quote_mint", self.quote_mint)
        if not self.execution_base_token_program:
            object.__setattr__(
                self, "execution_base_token_program", self.base_token_program
            )
        if not self.execution_quote_token_program:
            object.__setattr__(
                self, "execution_quote_token_program", self.quote_token_program
            )


@dataclass
class SwapResult:
    """Result from building swap instructions."""

    instructions: List["Instruction"]  # [ComputeBudget, Priority, Swap, ...]
    expected_out: int  # Calculated output amount (best-effort)
    min_out: int  # Slippage-adjusted minimum
    direction: SwapDirection  # Which direction the swap goes


@dataclass
class ExecutionOutcome:
    """Captures execution results for monitoring and anomaly detection.

    NOTE (v1 scope): `actual_out` and `discount_pct` are deferred to v2.
    Acquiring actual output requires parsing transaction logs. For v1, we track:
    - expected_out, min_out (what we calculated/submitted)
    - success/failure status
    - attempt count and slippage used
    """

    pool_address: str
    program_id: str
    direction: str  # "BUY" or "SELL"
    input_mint: str
    output_mint: str
    amount_in: int
    expected_out: int  # What we calculated
    min_out: int  # What we submitted as minimum
    slippage_bps: int
    success: bool
    attempt: int
    builder_used: str  # Builder class name
    tx_sig: Optional[str] = None
    revert_reason: Optional[str] = None
    # v2 fields (deferred)
    actual_out: Optional[int] = None
    discount_pct: Optional[float] = None


class SwapBuilder(Protocol):
    """Protocol for AMM-specific swap instruction builders.

    Each builder knows how to construct swap instructions for its AMM.
    Builders are stateless; all state comes from PoolState.
    """

    PROGRAM_ID: str
    DEFAULT_FEE_BPS: int

    def build_swap_instructions(
        self,
        pool_state: PoolState,
        input_mint: str,
        amount_in: int,
        min_amount_out: int,
        user_wallet: "Pubkey",
        user_input_ata: "Pubkey",
        user_output_ata: "Pubkey",
    ) -> List["Instruction"]:
        """Build swap instruction(s) for this AMM.

        Returns list because some AMMs may need multiple instructions
        (e.g., sync native SOL before swap).
        """
        ...

    def calculate_output(
        self,
        pool_state: PoolState,
        input_mint: str,
        amount_in: int,
    ) -> int:
        """Calculate expected output using constant-product formula.

        Applies best-effort fee deduction. Result is approximate;
        wide slippage tolerance compensates for inaccuracy.
        """
        ...

    def get_fee_bps(self, pool_state: PoolState) -> int:
        """Get fee in basis points for this pool.

        Returns best-effort estimate. For Raydium V4, reads from pool state.
        For others, returns DEFAULT_FEE_BPS.
        """
        ...

    def get_swap_direction(
        self,
        pool_state: PoolState,
        input_mint: str,
    ) -> SwapDirection:
        """Determine swap direction based on input mint."""
        ...
