# helios/trading/jito/tip_oracle.py
"""
Jito Tip Oracle - fetches and caches tip floor percentiles.

Queries the Jito API to get current tip floor values and caches them
to avoid excessive API calls during retry loops.
"""

import logging
import time
from collections.abc import Callable
from typing import Literal, TypedDict

import httpx

from .constants import JITO_TIP_FLOOR_URL

logger = logging.getLogger(__name__)


def _log_best_effort(
    log_method: Callable[..., object],
    message: str,
    *args: object,
    **kwargs: object,
) -> None:
    """Emit a log message without letting logger failures alter behavior."""
    try:
        log_method(message, *args, **kwargs)
    except Exception:
        pass


# Type definitions
TipPercentile = Literal["p25", "p50", "p75", "p95", "p99"]
TipFloorKey = Literal[
    "landed_tips_25th_percentile",
    "landed_tips_50th_percentile",
    "landed_tips_75th_percentile",
    "landed_tips_95th_percentile",
    "landed_tips_99th_percentile",
]


class TipFloorResponse(TypedDict):
    """Structure of Jito tip floor API response."""

    landed_tips_25th_percentile: float
    landed_tips_50th_percentile: float
    landed_tips_75th_percentile: float
    landed_tips_95th_percentile: float
    landed_tips_99th_percentile: float


# Mapping from our percentile names to API response keys
PERCENTILE_KEYS: dict[TipPercentile, TipFloorKey] = {
    "p25": "landed_tips_25th_percentile",
    "p50": "landed_tips_50th_percentile",
    "p75": "landed_tips_75th_percentile",
    "p95": "landed_tips_95th_percentile",
    "p99": "landed_tips_99th_percentile",
}

# Fallback values (in SOL) if API is unavailable
FALLBACK_TIPS: dict[TipPercentile, float] = {
    "p25": 0.00001,
    "p50": 0.00005,
    "p75": 0.0002,
    "p95": 0.001,
    "p99": 0.01,
}

LAMPORTS_PER_SOL = 1_000_000_000


class JitoTipOracle:
    """
    Fetches and caches Jito tip floor percentiles.

    The oracle queries the Jito API periodically to get current tip
    floor values. Results are cached to avoid excessive API calls
    during retry loops.

    Example:
        oracle = JitoTipOracle(cache_ttl_seconds=30)
        tip_lamports = await oracle.get_tip_lamports("p75")
    """

    def __init__(self, cache_ttl_seconds: int = 30):
        """
        Initialize the tip oracle.

        Args:
            cache_ttl_seconds: How long to cache tip values (default 30s)
        """
        self._cache: TipFloorResponse | None = None
        self._cache_time: float = 0.0
        self._ttl = cache_ttl_seconds
        self._consecutive_failures = 0

    async def get_tip_lamports(self, percentile: TipPercentile = "p75") -> int:
        """
        Get tip amount in lamports for the given percentile.

        Args:
            percentile: Which percentile to use (p25, p50, p75, p95, p99)

        Returns:
            Tip amount in lamports
        """
        data = await self._get_cached_or_fetch()

        key = PERCENTILE_KEYS.get(percentile, PERCENTILE_KEYS["p75"])
        sol_amount = data[key]

        return int(sol_amount * LAMPORTS_PER_SOL)

    async def get_all_percentiles(self) -> dict[TipPercentile, int]:
        """
        Get all tip percentiles in lamports.

        Returns:
            Dict mapping percentile to tip amount in lamports
        """
        data = await self._get_cached_or_fetch()

        result: dict[TipPercentile, int] = {}
        for percentile, key in PERCENTILE_KEYS.items():
            sol_amount = data[key]
            result[percentile] = int(sol_amount * LAMPORTS_PER_SOL)

        return result

    async def _get_cached_or_fetch(self) -> TipFloorResponse:
        """Get cached data or fetch fresh from API."""
        now = time.time()

        # Return cache if still valid
        if self._cache is not None and (now - self._cache_time) < self._ttl:
            return self._cache

        # Fetch fresh data
        try:
            async with httpx.AsyncClient() as client:
                resp = await client.get(
                    JITO_TIP_FLOOR_URL,
                    timeout=5.0,
                )
                resp.raise_for_status()
                data = resp.json()

                # API returns a list with one element
                if isinstance(data, list) and len(data) > 0:
                    parsed = self._parse_tip_floor_response(data[0])
                    if parsed is not None:
                        self._cache = parsed
                    else:
                        _log_best_effort(
                            logger.warning,
                            "Unexpected Jito API response payload: %s",
                            data[0],
                        )
                        self._cache = self._get_fallback_response()
                else:
                    _log_best_effort(
                        logger.warning, "Unexpected Jito API response format: %s", data
                    )
                    self._cache = self._get_fallback_response()

                self._cache_time = now
                self._consecutive_failures = 0

                _log_best_effort(
                    logger.debug,
                    "Fetched Jito tip floor: p50=%.6f p75=%.6f p95=%.6f SOL",
                    self._cache["landed_tips_50th_percentile"],
                    self._cache["landed_tips_75th_percentile"],
                    self._cache["landed_tips_95th_percentile"],
                )

                return self._cache

        except httpx.HTTPError as e:
            self._consecutive_failures += 1
            _log_best_effort(
                logger.warning,
                "Failed to fetch Jito tip floor (attempt %d): %s",
                self._consecutive_failures,
                e,
            )

            # Return cached value if available, otherwise fallback
            if self._cache is not None:
                _log_best_effort(logger.info, "Using stale cached tip floor values")
                return self._cache

            return self._get_fallback_response()

        except Exception as e:
            self._consecutive_failures += 1
            _log_best_effort(
                logger.error,
                "Unexpected error fetching Jito tip floor: %s",
                e,
                exc_info=True,
            )

            if self._cache is not None:
                return self._cache

            return self._get_fallback_response()

    def _get_fallback_response(self) -> TipFloorResponse:
        """Get fallback tip values when API is unavailable."""
        _log_best_effort(logger.info, "Using fallback tip floor values")
        return TipFloorResponse(
            landed_tips_25th_percentile=FALLBACK_TIPS["p25"],
            landed_tips_50th_percentile=FALLBACK_TIPS["p50"],
            landed_tips_75th_percentile=FALLBACK_TIPS["p75"],
            landed_tips_95th_percentile=FALLBACK_TIPS["p95"],
            landed_tips_99th_percentile=FALLBACK_TIPS["p99"],
        )

    def _parse_tip_floor_response(self, raw: object) -> TipFloorResponse | None:
        """Coerce the untyped HTTP payload into the expected response shape."""
        if not isinstance(raw, dict):
            return None

        parsed_values: dict[TipFloorKey, float] = {}
        for key in PERCENTILE_KEYS.values():
            value = raw.get(key)
            if not isinstance(value, (int, float)):
                return None
            parsed_values[key] = float(value)

        return TipFloorResponse(
            landed_tips_25th_percentile=parsed_values["landed_tips_25th_percentile"],
            landed_tips_50th_percentile=parsed_values["landed_tips_50th_percentile"],
            landed_tips_75th_percentile=parsed_values["landed_tips_75th_percentile"],
            landed_tips_95th_percentile=parsed_values["landed_tips_95th_percentile"],
            landed_tips_99th_percentile=parsed_values["landed_tips_99th_percentile"],
        )

    def invalidate_cache(self) -> None:
        """Force cache invalidation (e.g., after a failed transaction)."""
        self._cache_time = 0.0
        _log_best_effort(logger.debug, "Jito tip oracle cache invalidated")
