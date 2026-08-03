# helios/trading/executor/types.py
"""Core types and exceptions for the executor package."""

from decimal import Decimal
from typing import NotRequired, Optional, TypedDict


class TradeReceipt(TypedDict):
    """Receipt of an executed trade.

    Monetary fields (price_usd, qty_in, qty_out) use Decimal to avoid IEEE 754
    precision loss in P&L tracking. External API boundaries (Jupiter, RPC)
    convert to Decimal at the point of ingestion. See TYPE-05 in audit spec.
    """

    tx_sig: str
    price_usd: Decimal
    qty_in: Decimal
    qty_out: Decimal
    fee_lamports: int
    input_mint: str
    output_mint: str
    slippage_bps: int
    slot: Optional[int]
    block_time: Optional[int]
    fx_rate: NotRequired[Decimal]
    fx_estimated: NotRequired[bool]
    pool_address: NotRequired[str]
    fill_actualized: NotRequired[bool]


class RouteProbeResult(TypedDict):
    """Quote/build-only route probe result with raw input/output amounts."""

    in_amount_lamports: int
    out_amount_lamports: int


class CashbackClaimReceipt(TypedDict):
    """Receipt for a PumpSwap cashback claim transaction."""

    tx_sig: str
    cashback_lamports: int
    fee_lamports: int
    slot: Optional[int]
    block_time: Optional[int]
    output_mint: str
    unwrapped_to_sol: bool
    user_wsol_ata_existed: bool


class ExecutorError(Exception):
    """Base exception for all executor errors."""

    pass


class TransactionFailedError(ExecutorError):
    """Raised when a transaction fails on-chain."""

    pass


class TransactionConfirmationTimeoutError(TransactionFailedError):
    """Raised when a sent transaction does not confirm before the timeout."""

    pass


class SlippageError(ExecutorError):
    """Raised when quoted slippage exceeds allowed tolerance."""

    pass


class ApiError(ExecutorError):
    """Raised when there's an issue with external API calls."""

    pass


class ConfigurationError(ExecutorError):
    """Raised when there's a configuration issue."""

    pass


class DustTradeError(ExecutorError):
    """Raised when a trade would result in dust amounts."""

    pass


class ProgramError(ExecutorError):
    """Program-level errors surfaced for policy at the worker layer."""

    def __init__(
        self, message: str, code: Optional[int] = None, program: Optional[str] = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.program = program


class SlippageOnchainError(ProgramError):
    """Raised when on-chain slippage check fails."""

    pass


class PermanentProgramError(ProgramError):
    """Raised for permanent program errors that should not be retried."""

    pass


RETRYABLE_5XX = {500, 502, 503, 504}
