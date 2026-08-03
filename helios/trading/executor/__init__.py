# helios/trading/executor/__init__.py
"""Executor package for trading operations.

Public API:
    TradeExecutor: Main executor class (composes all components)
    JupiterExecutor: Alias for TradeExecutor (backward compatibility)
    TradeReceipt: TypedDict for trade results
    TokenDecimalsCache: Cache for token decimals
    Exception classes: ExecutorError hierarchy
"""

from .types import (
    TradeReceipt,
    ExecutorError,
    TransactionFailedError,
    TransactionConfirmationTimeoutError,
    SlippageError,
    ApiError,
    ConfigurationError,
    DustTradeError,
    ProgramError,
    SlippageOnchainError,
    PermanentProgramError,
    RETRYABLE_5XX,
)
from .decimals_cache import TokenDecimalsCache
from .trade_executor import TradeExecutor, JupiterExecutor

__all__ = [
    "TradeExecutor",
    "JupiterExecutor",
    "TradeReceipt",
    "TokenDecimalsCache",
    "ExecutorError",
    "TransactionFailedError",
    "TransactionConfirmationTimeoutError",
    "SlippageError",
    "ApiError",
    "ConfigurationError",
    "DustTradeError",
    "ProgramError",
    "SlippageOnchainError",
    "PermanentProgramError",
    "RETRYABLE_5XX",
]
