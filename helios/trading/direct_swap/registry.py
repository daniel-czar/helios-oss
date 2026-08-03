# helios/trading/direct_swap/registry.py
"""Builder registry for direct AMM swaps.

Maps program IDs to their corresponding swap builders.
"""

from __future__ import annotations

from typing import Dict, Type, TYPE_CHECKING

from helios.trading.direct_swap.errors import UnsupportedAMMError
from helios.constants import (
    RAYDIUM_V4_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    METEORA_DAMM_V2_PROGRAM_DEFAULT,
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
)

if TYPE_CHECKING:
    from helios.trading.direct_swap.protocol import SwapBuilder

# Use program IDs from constants for consistency
RAYDIUM_V4_PROGRAM = RAYDIUM_V4_PROGRAM_DEFAULT
RAYDIUM_CPMM_PROGRAM = RAYDIUM_CPMM_PROGRAM_DEFAULT
METEORA_DAMM_V2_PROGRAM = METEORA_DAMM_V2_PROGRAM_DEFAULT
PUMPSWAP_PROGRAM = PUMPSWAP_AMM_PROGRAM_DEFAULT

# Best-effort fee defaults (used when not readable from pool state)
# See Spec Section 2.4 for rationale on why precision doesn't matter
DEFAULT_FEES_BPS: Dict[str, int] = {
    RAYDIUM_V4_PROGRAM: 25,  # V4: read from state when available, fallback 25
    RAYDIUM_CPMM_PROGRAM: 25,  # CPMM: standard default (config PDA not worth fetching)
    METEORA_DAMM_V2_PROGRAM: 100,  # Meteora: pessimistic (actual may be 25-100)
    PUMPSWAP_PROGRAM: 100,  # Pumpswap: standard 1%
}

# Compute units per AMM (V4 needs more due to Serum CPI)
COMPUTE_UNITS: Dict[str, int] = {
    RAYDIUM_V4_PROGRAM: 400_000,  # Higher for Serum CPI
    RAYDIUM_CPMM_PROGRAM: 200_000,
    METEORA_DAMM_V2_PROGRAM: 200_000,
    PUMPSWAP_PROGRAM: 200_000,
}

# Registry populated by builders on import
# Key: program_id, Value: builder class
_BUILDER_REGISTRY: Dict[str, Type["SwapBuilder"]] = {}


def register_builder(program_id: str, builder_class: Type["SwapBuilder"]) -> None:
    """Register a swap builder for a program ID.

    Called by builder modules on import.
    """
    _BUILDER_REGISTRY[program_id] = builder_class


def get_swap_builder(program_id: str) -> "SwapBuilder":
    """Get appropriate swap builder for AMM program.

    Args:
        program_id: The AMM program ID (base58)

    Returns:
        Instantiated SwapBuilder for the program

    Raises:
        UnsupportedAMMError: If no builder exists for the program
    """
    builder_class = _BUILDER_REGISTRY.get(program_id)
    if builder_class is None:
        raise UnsupportedAMMError(program_id)
    return builder_class()


def get_default_fee_bps(program_id: str) -> int:
    """Get default fee in basis points for a program.

    Returns 25 bps as fallback for unknown programs.
    """
    return DEFAULT_FEES_BPS.get(program_id, 25)


def get_compute_units(program_id: str) -> int:
    """Get compute unit budget for a program.

    Returns 200,000 as default for unknown programs.
    """
    return COMPUTE_UNITS.get(program_id, 200_000)


def is_supported_program(program_id: str) -> bool:
    """Check if a program ID has a registered builder."""
    return program_id in _BUILDER_REGISTRY


def list_supported_programs() -> list[str]:
    """List all program IDs with registered builders."""
    return list(_BUILDER_REGISTRY.keys())


def get_amm_type_label(program_id: str) -> str:
    """Return a human-readable label for metrics.

    Args:
        program_id: The AMM program ID (base58)

    Returns:
        String label suitable for metrics (lowercase, underscore-separated)
    """
    if program_id == RAYDIUM_V4_PROGRAM:
        return "raydium_v4"
    elif program_id == RAYDIUM_CPMM_PROGRAM:
        return "raydium_cpmm"
    elif program_id == METEORA_DAMM_V2_PROGRAM:
        return "meteora_damm_v2"
    elif program_id == PUMPSWAP_PROGRAM:
        return "pumpswap"
    else:
        return "unknown"
