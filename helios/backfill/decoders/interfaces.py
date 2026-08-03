# helios/backfill/decoders/interfaces.py
"""Protocol interface for pool-specific swap transaction decoders."""

from __future__ import annotations

from typing import Protocol, Optional, Dict, Any

from helios.schemas.volume import SwapTransaction


class SwapDecoder(Protocol):
    """Interface all backfill decoders must implement for a given pool.

    Instances are constructed per-pool with known context (mints/decimals).
    """

    def parse_swap(self, tx: Dict[str, Any]) -> Optional[SwapTransaction]:
        """Extract a SwapTransaction from a getTransaction payload.

        Returns None if transaction does not contain a valid swap for this pool.
        """
        ...

    def get_post_swap_reserves(self, tx: Dict[str, Any]) -> Optional[tuple[int, int]]:
        """Extract post-swap (base_reserve, quote_reserve) if available.

        Some AMMs expose reserves in logs (e.g., Raydium ray_log). Return None
        if not present.
        """
        ...
