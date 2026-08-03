# helios/trading/jito/tip_strategy.py
"""
Adaptive Tip Strategy - calculates capped tip amounts.

Determines the tip amount based on retry attempt, trade value,
and configured caps. Designed for T+15 post-chaos trading where
we're not competing with HFT bots.
"""

import logging
from collections.abc import Callable
from decimal import Decimal
from typing import List

from .tip_oracle import JitoTipOracle, TipPercentile

logger = logging.getLogger(__name__)

LAMPORTS_PER_SOL = 1_000_000_000


def _log_best_effort(
    log_method: Callable[..., object],
    message: str,
    *args: object,
) -> None:
    """Emit a log message without letting logger failures alter behavior."""
    try:
        log_method(message, *args)
    except Exception:
        pass


class AdaptiveTipStrategy:
    """
    Determines tip amount based on retry attempt and caps.

    Designed for T+15 post-chaos trading — we're not competing with HFT.
    Tip escalation is our safety net, not primary retry mechanism.

    Default escalation: p50 → p50 → p75 → p95

    Example:
        strategy = AdaptiveTipStrategy(
            tip_percentiles=["p50", "p50", "p75", "p95"],
            max_tip_pct=Decimal("0.05"),
            min_tip_lamports=10000,
        )
        tip = await strategy.calculate_tip(
            trade_value_usd=Decimal("50.00"),
            sol_price_usd=Decimal("250.00"),
            oracle=oracle,
            attempt=0,
        )
    """

    def __init__(
        self,
        tip_percentiles: List[str],
        max_tip_pct: Decimal,
        min_tip_lamports: int,
    ):
        """
        Initialize the tip strategy.

        Args:
            tip_percentiles: List of percentiles for each retry attempt
                             e.g., ["p50", "p50", "p75", "p95"]
            max_tip_pct: Maximum tip as percentage of trade value (e.g., 0.05 = 5%)
            min_tip_lamports: Minimum tip floor in lamports
        """
        self._tip_percentiles: List[TipPercentile] = [
            self._validate_percentile(p) for p in tip_percentiles
        ]
        self._max_tip_pct = max_tip_pct
        self._min_tip_lamports = min_tip_lamports

    @staticmethod
    def _validate_percentile(p: str) -> TipPercentile:
        """Validate and cast percentile string."""
        valid = ("p25", "p50", "p75", "p95", "p99")
        if p not in valid:
            raise ValueError(f"Invalid percentile '{p}'. Must be one of {valid}")
        return p  # type: ignore[return-value]

    def get_percentile_for_attempt(self, attempt: int) -> TipPercentile:
        """
        Get the tip percentile for a given attempt number.

        Args:
            attempt: Current retry attempt (0-indexed)

        Returns:
            The percentile to use for this attempt
        """
        if attempt >= len(self._tip_percentiles):
            # Use last percentile if beyond list
            return self._tip_percentiles[-1]
        return self._tip_percentiles[attempt]

    async def calculate_tip(
        self,
        trade_value_usd: Decimal,
        sol_price_usd: Decimal,
        oracle: JitoTipOracle,
        attempt: int = 0,
    ) -> int:
        """
        Calculate capped tip amount in lamports.

        Args:
            trade_value_usd: Trade size in USD
            sol_price_usd: Current SOL/USD price
            oracle: JitoTipOracle instance with cached percentiles
            attempt: Current retry attempt (0-indexed)

        Returns:
            Tip amount in lamports
        """
        # Get percentile for this attempt
        percentile = self.get_percentile_for_attempt(attempt)
        oracle_tip_lamports = await oracle.get_tip_lamports(percentile)

        # Calculate max tip as % of trade value (converted to SOL then lamports)
        if sol_price_usd > 0:
            trade_value_sol = trade_value_usd / sol_price_usd
            max_by_pct_lamports = int(
                float(trade_value_sol * self._max_tip_pct) * LAMPORTS_PER_SOL
            )
        else:
            # Fallback if SOL price unavailable - use a reasonable cap
            _log_best_effort(
                logger.warning, "SOL price unavailable, using fallback max tip"
            )
            max_by_pct_lamports = 10_000_000  # 0.01 SOL

        # Apply cap (take minimum of oracle suggestion and our cap)
        tip = min(oracle_tip_lamports, max_by_pct_lamports)

        # Enforce floor
        tip = max(tip, self._min_tip_lamports)

        _log_best_effort(
            logger.debug,
            "Tip calculated: attempt=%d percentile=%s oracle=%d max_pct=%d final=%d lamports (%.6f SOL)",
            attempt,
            percentile,
            oracle_tip_lamports,
            max_by_pct_lamports,
            tip,
            tip / LAMPORTS_PER_SOL,
        )

        return tip

    def get_max_attempts(self) -> int:
        """Get the number of configured tip escalation levels."""
        return len(self._tip_percentiles)
