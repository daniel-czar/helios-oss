"""Historical SOL/USD price provider backed by sol_usd_historical table."""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Dict, Optional, Tuple

from helios.database.core import DbCore


class HistoricalSOLUSDProvider:
    """Historical SOL/USD price provider backed by sol_usd_historical table."""

    def __init__(
        self,
        db_core: DbCore,
        max_staleness_minutes: int = 5,
        *,
        max_cache_entries: int = 50_000,
    ) -> None:
        """Initialize provider with database connection.

        Args:
            db_core: Database core instance.
            max_staleness_minutes: Maximum allowed distance (in minutes) between
                requested timestamp and nearest stored price. Beyond this, get()
                returns None.
            max_cache_entries: Maximum number of minute buckets to keep in the
                in-memory LRU cache. Set to 0 to disable caching.
        """
        self._db_core = db_core
        self._max_staleness_minutes = max(0, int(max_staleness_minutes))
        self._max_cache_entries = max(0, int(max_cache_entries))
        self._cache: "OrderedDict[datetime, Decimal]" = OrderedDict()

        self._cache_hits = 0
        self._cache_misses = 0
        self._db_queries = 0

    @property
    def max_staleness_minutes(self) -> int:
        """Maximum allowed distance (minutes) from requested timestamp."""
        return self._max_staleness_minutes

    def cache_stats(self) -> dict[str, int]:
        """Return best-effort cache statistics for observability."""
        return {
            "cache_entries": len(self._cache),
            "cache_hits": self._cache_hits,
            "cache_misses": self._cache_misses,
            "db_queries": self._db_queries,
        }

    def _cache_get(self, ts_minute: datetime) -> Optional[Decimal]:
        if self._max_cache_entries <= 0:
            return None
        val = self._cache.get(ts_minute)
        if val is None:
            try:
                self._cache_misses += 1
            except Exception:
                pass
            return None
        # LRU refresh
        try:
            self._cache.move_to_end(ts_minute)
        except Exception:
            pass
        try:
            self._cache_hits += 1
        except Exception:
            pass
        return val

    def _cache_set(self, ts_minute: datetime, price: Decimal) -> None:
        if self._max_cache_entries <= 0:
            return
        try:
            self._cache[ts_minute] = price
            self._cache.move_to_end(ts_minute)
            while len(self._cache) > self._max_cache_entries:
                self._cache.popitem(last=False)
        except Exception:
            # Best-effort; caching must never fail requests.
            return

    @staticmethod
    def _normalize_ts(ts: datetime) -> datetime:
        """Normalize timestamp to UTC minute boundary."""
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        else:
            ts = ts.astimezone(timezone.utc)
        return ts.replace(second=0, microsecond=0)

    async def get(self, ts: datetime) -> Optional[Decimal]:
        """Get SOL/USD price for the given timestamp.

        Args:
            ts: Timestamp to look up (UTC, will be rounded to minute).

        Returns:
            Price as Decimal, or None if no data within max_staleness_minutes.
        """
        target = self._normalize_ts(ts)

        # Fast path: exact-minute cache
        cached = self._cache_get(target)
        if cached is not None:
            return cached

        # Cache-only nearest search within staleness window.
        if (
            self._max_staleness_minutes > 0
            and self._max_cache_entries > 0
            and self._cache
        ):
            for offset in range(1, self._max_staleness_minutes + 1):
                before = target - timedelta(minutes=offset)
                cached_before = self._cache_get(before)
                if cached_before is not None:
                    return cached_before
                after = target + timedelta(minutes=offset)
                cached_after = self._cache_get(after)
                if cached_after is not None:
                    return cached_after

        if self._max_staleness_minutes <= 0:
            window_start = target
            window_end = target + timedelta(minutes=1)
        else:
            delta = timedelta(minutes=self._max_staleness_minutes)
            window_start = target - delta
            window_end = target + delta

        sql = """
        SELECT ts, price
        FROM sol_usd_historical
        WHERE ts >= %s AND ts <= %s
        ORDER BY ts ASC
        """
        try:
            self._db_queries += 1
        except Exception:
            pass
        rows = await self._db_core._execute_query_async(
            sql,
            (window_start, window_end),
            fetch="all",
        )
        if not rows:
            return None

        # Choose the nearest timestamp within the window.
        best_ts: Optional[datetime] = None
        best_price: Optional[Decimal] = None
        best_delta: Optional[float] = None
        for row in rows:
            row_ts = row.get("ts")
            price = row.get("price")
            if row_ts is None or price is None:
                continue
            if row_ts.tzinfo is None:
                row_ts = row_ts.replace(tzinfo=timezone.utc)
            else:
                row_ts = row_ts.astimezone(timezone.utc)
            delta_seconds = abs((row_ts - target).total_seconds())
            if best_delta is None or delta_seconds < best_delta:
                best_delta = delta_seconds
                best_ts = row_ts
                best_price = Decimal(str(price))

        if best_price is not None and best_ts is not None:
            # Cache both the exact minute (target) and the discovered row minute (best_ts),
            # so future lookups can avoid round trips even when the DB has gaps.
            self._cache_set(target, best_price)
            self._cache_set(self._normalize_ts(best_ts), best_price)

        return best_price

    async def prefetch_range(self, start: datetime, end: datetime) -> int:
        """Prefetch a time range into the in-memory cache.

        Args:
            start: Inclusive start timestamp (UTC, rounded to minute).
            end: Exclusive end timestamp (UTC, rounded to minute).

        Returns:
            Number of minute prices loaded into the cache.
        """
        if self._max_cache_entries <= 0:
            return 0
        prices = await self.get_range(start, end)
        for ts_minute, price in prices.items():
            self._cache_set(ts_minute, price)
        return len(prices)

    async def get_range(
        self, start: datetime, end: datetime
    ) -> Dict[datetime, Decimal]:
        """Bulk fetch prices for a time range.

        Args:
            start: Inclusive start timestamp (UTC).
            end: Exclusive end timestamp (UTC).

        Returns:
            Dict mapping minute timestamps to prices.
        """
        start_norm = self._normalize_ts(start)
        end_norm = self._normalize_ts(end)
        if end_norm <= start_norm:
            return {}
        sql = """
        SELECT ts, price
        FROM sol_usd_historical
        WHERE ts >= %s AND ts < %s
        ORDER BY ts ASC
        """
        try:
            self._db_queries += 1
        except Exception:
            pass
        rows = await self._db_core._execute_query_async(
            sql, (start_norm, end_norm), fetch="all"
        )
        result: Dict[datetime, Decimal] = {}
        if not rows:
            return result
        for row in rows:
            ts = row.get("ts")
            price = row.get("price")
            if ts is None or price is None:
                continue
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            else:
                ts = ts.astimezone(timezone.utc)
            ts_norm = self._normalize_ts(ts)
            val = Decimal(str(price))
            result[ts_norm] = val
            self._cache_set(ts_norm, val)
        return result

    async def coverage(self) -> Optional[Tuple[datetime, datetime]]:
        """Return (min_ts, max_ts) of available data, or None if empty."""
        sql = """
        SELECT MIN(ts) AS min_ts, MAX(ts) AS max_ts
        FROM sol_usd_historical
        """
        try:
            self._db_queries += 1
        except Exception:
            pass
        row = await self._db_core._execute_query_async(sql, (), fetch="one")
        if not row:
            return None
        min_ts = row.get("min_ts")
        max_ts = row.get("max_ts")
        if not min_ts or not max_ts:
            return None
        if min_ts.tzinfo is None:
            min_ts = min_ts.replace(tzinfo=timezone.utc)
        else:
            min_ts = min_ts.astimezone(timezone.utc)
        if max_ts.tzinfo is None:
            max_ts = max_ts.replace(tzinfo=timezone.utc)
        else:
            max_ts = max_ts.astimezone(timezone.utc)
        return min_ts, max_ts
