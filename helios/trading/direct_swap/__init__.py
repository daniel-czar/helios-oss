# helios/trading/direct_swap/__init__.py
"""Direct AMM swap instruction builders.

This module provides native instruction construction for supported AMMs,
replacing Jupiter aggregator API in the trading execution path.

Supported AMMs:
- Raydium V4 (675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8)
- Raydium CPMM (CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C)
- Meteora DAMM v2 (cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG)
- Pumpswap (pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA)

Usage:
    from helios.trading.direct_swap import get_swap_builder, PoolState

    builder = get_swap_builder(program_id)
    instructions = builder.build_swap_instructions(...)
"""

from helios.trading.direct_swap.protocol import (
    PoolState,
    SwapResult,
    ExecutionOutcome,
    SwapDirection,
    SwapBuilder,
)
from helios.trading.direct_swap.math import (
    calculate_swap_output,
    calculate_min_output,
)
from helios.trading.direct_swap.registry import (
    get_swap_builder,
    is_supported_program,
    list_supported_programs,
    get_default_fee_bps,
    get_compute_units,
    get_amm_type_label,
    RAYDIUM_V4_PROGRAM,
    RAYDIUM_CPMM_PROGRAM,
    METEORA_DAMM_V2_PROGRAM,
    PUMPSWAP_PROGRAM,
)
from helios.trading.direct_swap.errors import (
    DirectSwapError,
    UnsupportedAMMError,
    PoolStateParseError,
    ZeroReservesError,
    InvalidSwapParamsError,
)
from helios.trading.direct_swap.monitoring import (
    record_attempt as record_swap_attempt,
    record_success as record_swap_success,
    record_failure as record_swap_failure,
    observe_latency as observe_swap_latency,
)
from helios.trading.direct_swap.state_fetcher import PoolStateFetcher

# Import builders to trigger registration
# This must be at the end to avoid circular imports
from helios.trading.direct_swap import builders  # noqa: F401

__all__ = [
    # Protocol types
    "PoolState",
    "SwapResult",
    "ExecutionOutcome",
    "SwapDirection",
    "SwapBuilder",
    # Math
    "calculate_swap_output",
    "calculate_min_output",
    # Registry
    "get_swap_builder",
    "is_supported_program",
    "list_supported_programs",
    "get_default_fee_bps",
    "get_compute_units",
    "get_amm_type_label",
    # Program IDs
    "RAYDIUM_V4_PROGRAM",
    "RAYDIUM_CPMM_PROGRAM",
    "METEORA_DAMM_V2_PROGRAM",
    "PUMPSWAP_PROGRAM",
    # Errors
    "DirectSwapError",
    "UnsupportedAMMError",
    "PoolStateParseError",
    "ZeroReservesError",
    "InvalidSwapParamsError",
    # Monitoring
    "record_swap_attempt",
    "record_swap_success",
    "record_swap_failure",
    "observe_swap_latency",
    # State fetcher
    "PoolStateFetcher",
]
