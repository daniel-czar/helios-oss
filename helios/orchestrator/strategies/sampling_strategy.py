# helios/orchestrator/strategies/sampling_strategy.py
"""Sampling strategy for per-status snapshot decisions.

Controls which pool snapshots run each cycle using the Split-List pattern.
"""

from __future__ import annotations

from typing import Any, Protocol


class ConfigProtocol(Protocol):
    """Minimal config surface required for sampling decisions."""

    ENABLE_PER_STATUS_SAMPLING: bool
    SAMPLE_EARLY_EVERY_N: int
    SAMPLE_LATE_EVERY_M: int


class SamplingStrategy:
    """Decides if a pool is selected for snapshot this cycle.

    ACTIVE and reference pools are always included. EARLY/LATE cooldown pools
    are sampled by modulo of the cycle index. Master flag can disable sampling.
    """

    @staticmethod
    def should_snapshot(
        status: str,
        cycle_index: int,
        *,
        is_reference: bool,
        config: Any,
    ) -> bool:
        """Return True if an RPC snapshot should be performed.

        Args:
            status: Pool lifecycle status (e.g., ACTIVE, EARLY_COOLDOWN).
            cycle_index: Monotonic cycle counter (>= 0).
            is_reference: Whether pool is a pricing reference pool.
            config: Application config object with sampling flags.

        Returns:
            True when the pool should be snapshotted this cycle.
        """
        # Master feature flag (default: enabled)
        try:
            if not getattr(config, "ENABLE_PER_STATUS_SAMPLING", True):
                return True
        except Exception:
            return True

        norm_status = (status or "").upper()

        # Optimization: Never snapshot inactive pools
        if norm_status == "INACTIVE":
            return False

        # Always snapshot ACTIVE and reference pools
        if norm_status == "ACTIVE" or bool(is_reference):
            return True

        # EARLY cooldown sampling (default 1 in 4 cycles)
        if norm_status == "EARLY_COOLDOWN":
            try:
                n = int(getattr(config, "SAMPLE_EARLY_EVERY_N", 4))
            except Exception:
                n = 4
            if n <= 0:
                n = 1
            return (cycle_index % n) == 0

        # LATE cooldown sampling (default 1 in 20 cycles)
        if norm_status == "LATE_COOLDOWN":
            try:
                m = int(getattr(config, "SAMPLE_LATE_EVERY_M", 20))
            except Exception:
                m = 20
            if m <= 0:
                m = 1
            return (cycle_index % m) == 0

        # Unknown statuses default to True (safe behavior)
        return True
