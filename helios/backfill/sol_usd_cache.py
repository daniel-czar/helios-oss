# helios/backfill/sol_usd_cache.py
"""
SOL/USD historical price cache using CoinGecko API.

Fetches hourly SOL/USD prices for a date range and provides nearest-hour lookups.
Used by the backfill orchestrator to convert SOL-denominated values to USD.

Usage:
    cache = SOLUSDCache()
    await cache.load(start_dt, end_dt)
    price = cache.get(some_timestamp)  # Returns nearest hourly price
"""

import logging
from datetime import datetime, timezone
from decimal import Decimal
from typing import Dict, List, Optional, Tuple

import httpx

from helios.config import config

logger = logging.getLogger(__name__)

# CoinGecko API defaults (actual base URL comes from config)
SOLANA_COIN_ID = "solana"
REQUEST_TIMEOUT_SECONDS = 30


def _log_best_effort(
    logger_obj: logging.Logger, method_name: str, message: str
) -> None:
    """Emit a log message without letting logger failures alter cache loading."""

    try:
        method = getattr(logger_obj, method_name)
        method(message)
    except Exception:
        pass


class SOLUSDCache:
    """
    In-memory cache of hourly SOL/USD prices from CoinGecko.

    Designed for offline backfill use - load once, query many times.
    """

    def __init__(self) -> None:
        self._prices: Dict[datetime, Decimal] = {}
        self._min_ts: Optional[datetime] = None
        self._max_ts: Optional[datetime] = None

    @property
    def is_loaded(self) -> bool:
        return len(self._prices) > 0

    @property
    def coverage(self) -> Optional[Tuple[datetime, datetime]]:
        """Returns (min, max) timestamps if loaded, else None."""
        if self._min_ts and self._max_ts:
            return (self._min_ts, self._max_ts)
        return None

    def __len__(self) -> int:
        return len(self._prices)

    async def load(self, start: datetime, end: datetime) -> int:
        """
        Fetch hourly SOL/USD prices from CoinGecko for the given range.

        Args:
            start: Start of range (UTC)
            end: End of range (UTC)

        Returns:
            Number of hourly data points loaded

        Raises:
            httpx.HTTPError: On API failure
            ValueError: On invalid response
        """
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("start and end must be timezone-aware (UTC)")

        api_key = config.COINGECKO_API_KEY
        if not api_key:
            raise ValueError("COINGECKO_API_KEY not configured")

        # Base URL normalization is handled by AppConfig.
        base_url = config.COINGECKO_API_BASE_URL
        url = f"{base_url}/coins/{SOLANA_COIN_ID}/market_chart/range"
        params = {
            "vs_currency": "usd",
            "from": int(start.timestamp()),
            "to": int(end.timestamp()),
        }
        # Choose header name based on base URL (pro vs public)
        headers = {"Accept": "application/json"}
        if "pro-api.coingecko.com" in base_url:
            headers["x-cg-pro-api-key"] = api_key
        else:
            # Public/demo header for non-pro base
            headers["x-cg-demo-api-key"] = api_key

        _log_best_effort(
            logger,
            "info",
            f"Fetching SOL/USD from CoinGecko: {start.date()} to {end.date()}",
        )

        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
            resp = await client.get(url, params=params, headers=headers)
            try:
                resp.raise_for_status()
            except httpx.HTTPStatusError as e:
                # Include response text for easier diagnostics while keeping exception type
                body = None
                try:
                    body = resp.text
                except Exception:
                    body = None
                raise httpx.HTTPStatusError(
                    f"{e} – body={body}", request=e.request, response=e.response
                ) from None
            data = resp.json()

        prices_raw: List[List] = data.get("prices", [])
        if not prices_raw:
            raise ValueError("CoinGecko returned empty prices array")

        self._prices.clear()
        for item in prices_raw:
            if len(item) >= 2:
                ts_ms, price = item[0], item[1]
                dt = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)
                # Normalize to hour boundary
                dt_hourly = dt.replace(minute=0, second=0, microsecond=0)
                self._prices[dt_hourly] = Decimal(str(price))

        if self._prices:
            self._min_ts = min(self._prices.keys())
            self._max_ts = max(self._prices.keys())

        _log_best_effort(
            logger, "info", f"Loaded {len(self._prices)} hourly SOL/USD prices"
        )
        return len(self._prices)

    def get(self, ts: datetime) -> Optional[Decimal]:
        """
        Get SOL/USD price for the given timestamp.

        Returns the price for the hour containing the timestamp.
        Returns None if timestamp is outside loaded range.

        Args:
            ts: Timestamp to look up (UTC)

        Returns:
            SOL/USD price as Decimal, or None if not available
        """
        if not self._prices:
            return None

        # Normalize to hour boundary
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        hourly = ts.replace(minute=0, second=0, microsecond=0)

        return self._prices.get(hourly)

    def get_nearest(self, ts: datetime) -> Optional[Tuple[datetime, Decimal]]:
        """
        Get the nearest available price to the given timestamp.

        Useful when exact hour might be missing.

        Returns:
            Tuple of (timestamp, price) or None if cache is empty
        """
        if not self._prices:
            return None

        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)

        # Try exact hour first
        hourly = ts.replace(minute=0, second=0, microsecond=0)
        if hourly in self._prices:
            return (hourly, self._prices[hourly])

        # Find nearest
        sorted_times = sorted(self._prices.keys())
        nearest = min(sorted_times, key=lambda t: abs((t - ts).total_seconds()))
        return (nearest, self._prices[nearest])

    def to_list(self) -> List[Tuple[datetime, Decimal]]:
        """Export all prices as sorted list of (timestamp, price) tuples."""
        return sorted(self._prices.items(), key=lambda x: x[0])


# Module-level singleton for convenience
_default_cache: Optional[SOLUSDCache] = None


def get_cache() -> SOLUSDCache:
    """Get or create the default SOLUSDCache singleton."""
    global _default_cache
    if _default_cache is None:
        _default_cache = SOLUSDCache()
    return _default_cache
