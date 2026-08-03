from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List

import pytest

from helios.backfill.historical_sol_usd_provider import HistoricalSOLUSDProvider


class DummyCore:
    """Dummy DbCore-like object for testing HistoricalSOLUSDProvider."""

    def __init__(self, rows: List[Dict[str, Any]]) -> None:
        self._rows = rows
        self.call_count = 0
        self.last_query = None
        self.last_params = None
        self.last_fetch_mode = None

    async def _execute_query_async(
        self,
        sql: str,
        params: tuple[Any, ...] | tuple,
        fetch: str = "one",
    ):
        self.call_count += 1
        self.last_query = sql
        self.last_params = params
        self.last_fetch_mode = fetch
        # When called with a time window, filter rows to those within [start, end].
        if params and len(params) >= 2:
            start, end = params[0], params[1]
            filtered: List[Dict[str, Any]] = []
            for row in self._rows:
                row_ts = row.get("ts")
                if row_ts is None:
                    continue
                if isinstance(row_ts, datetime) and row_ts.tzinfo is None:
                    row_ts = row_ts.replace(tzinfo=timezone.utc)
                try:
                    if start <= row_ts <= end:  # type: ignore[operator]
                        filtered.append(row)
                except TypeError:
                    # Ignore rows that cannot be compared due to malformed types.
                    continue
        else:
            filtered = list(self._rows)

        if fetch == "all":
            return filtered
        if fetch == "one":
            return filtered[0] if filtered else None
        return None


@pytest.mark.asyncio
async def test_get_returns_nearest_minute_within_staleness() -> None:
    base = datetime(2025, 1, 1, 12, 0, tzinfo=timezone.utc)
    rows = [
        {"ts": base, "price": Decimal("100.0")},
        {"ts": base + timedelta(minutes=1), "price": Decimal("101.0")},
    ]
    core = DummyCore(rows)
    provider = HistoricalSOLUSDProvider(core, max_staleness_minutes=5)  # type: ignore[arg-type]

    ts = base + timedelta(seconds=30)
    price = await provider.get(ts)
    assert price == Decimal("100.0")


@pytest.mark.asyncio
async def test_get_caches_by_minute_to_avoid_duplicate_db_queries() -> None:
    base = datetime(2025, 1, 1, 12, 0, tzinfo=timezone.utc)
    rows = [{"ts": base, "price": Decimal("100.0")}]
    core = DummyCore(rows)
    provider = HistoricalSOLUSDProvider(core, max_staleness_minutes=5)  # type: ignore[arg-type]

    ts = base + timedelta(seconds=30)
    assert await provider.get(ts) == Decimal("100.0")
    assert await provider.get(ts) == Decimal("100.0")
    assert core.call_count == 1


@pytest.mark.asyncio
async def test_prefetch_range_populates_cache_for_get() -> None:
    base = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
    rows = [
        {"ts": base, "price": Decimal("100.0")},
        {"ts": base + timedelta(minutes=1), "price": Decimal("101.0")},
        {"ts": base + timedelta(minutes=2), "price": Decimal("102.0")},
    ]
    core = DummyCore(rows)
    provider = HistoricalSOLUSDProvider(core, max_staleness_minutes=5)  # type: ignore[arg-type]

    loaded = await provider.prefetch_range(base, base + timedelta(minutes=3))
    assert loaded == 3
    assert core.call_count == 1  # prefetch query only

    assert await provider.get(base + timedelta(seconds=5)) == Decimal("100.0")
    assert await provider.get(base + timedelta(minutes=2, seconds=30)) == Decimal(
        "102.0"
    )
    assert core.call_count == 1  # no extra DB queries after prefetch


@pytest.mark.asyncio
async def test_get_max_staleness_zero_uses_exact_minute_window_and_handles_naive_inputs() -> (
    None
):
    """When staleness is 0, provider searches [minute, minute+1m] and normalizes naive timestamps."""
    base_naive = datetime(2025, 1, 1, 12, 0)
    rows = [
        {"ts": datetime(2025, 1, 1, 12, 1), "price": "101.0"},  # naive ts
    ]
    core = DummyCore(rows)
    provider = HistoricalSOLUSDProvider(core, max_staleness_minutes=0)  # type: ignore[arg-type]

    price = await provider.get(base_naive)

    assert price == Decimal("101.0")


@pytest.mark.asyncio
async def test_get_returns_none_when_outside_staleness_window() -> None:
    base = datetime(2025, 1, 1, 12, 0, tzinfo=timezone.utc)
    # Provider will search ±1 minute; our row is 10 minutes away.
    rows = [{"ts": base + timedelta(minutes=10), "price": Decimal("110.0")}]
    core = DummyCore(rows)
    provider = HistoricalSOLUSDProvider(core, max_staleness_minutes=1)  # type: ignore[arg-type]

    ts = base
    price = await provider.get(ts)
    # Row is outside the configured window; provider should ignore it.
    assert price is None


@pytest.mark.asyncio
async def test_get_range_returns_dict_of_prices() -> None:
    base = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
    rows = [
        {"ts": base, "price": Decimal("100.0")},
        {"ts": base + timedelta(minutes=1), "price": Decimal("101.0")},
        {"ts": base + timedelta(minutes=2), "price": Decimal("102.0")},
    ]
    core = DummyCore(rows)
    provider = HistoricalSOLUSDProvider(core, max_staleness_minutes=5)  # type: ignore[arg-type]

    result = await provider.get_range(base, base + timedelta(minutes=3))
    assert len(result) == 3
    assert result[base] == Decimal("100.0")
    assert result[base + timedelta(minutes=2)] == Decimal("102.0")


@pytest.mark.asyncio
async def test_get_range_returns_empty_when_end_not_after_start() -> None:
    base = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
    core = DummyCore([])
    provider = HistoricalSOLUSDProvider(core, max_staleness_minutes=5)  # type: ignore[arg-type]

    assert await provider.get_range(base, base) == {}


@pytest.mark.asyncio
async def test_get_range_returns_empty_when_db_returns_no_rows() -> None:
    base = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
    # Rows exist, but outside requested range due to hour mismatch.
    rows = [{"ts": base + timedelta(hours=1), "price": Decimal("999.0")}]
    core = DummyCore(rows)
    provider = HistoricalSOLUSDProvider(core, max_staleness_minutes=5)  # type: ignore[arg-type]

    assert await provider.get_range(base, base + timedelta(minutes=1)) == {}


@pytest.mark.asyncio
async def test_get_range_skips_rows_missing_price_and_normalizes_naive_ts() -> None:
    base = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
    rows = [
        {"ts": datetime(2025, 1, 1, 0, 0), "price": "100.0"},  # naive ts
        {"ts": datetime(2025, 1, 1, 0, 1), "price": None},  # skipped in provider loop
    ]
    core = DummyCore(rows)
    provider = HistoricalSOLUSDProvider(core, max_staleness_minutes=5)  # type: ignore[arg-type]

    result = await provider.get_range(base, base + timedelta(minutes=2))
    assert result == {datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc): Decimal("100.0")}


@pytest.mark.asyncio
async def test_get_skips_rows_missing_ts_or_price_and_returns_none_when_no_valid_rows() -> (
    None
):
    base = datetime(2025, 1, 1, 12, 0, tzinfo=timezone.utc)
    rows = [
        {"ts": None, "price": Decimal("100.0")},
        {"ts": base, "price": None},
    ]
    core = DummyCore(rows)
    provider = HistoricalSOLUSDProvider(core, max_staleness_minutes=5)  # type: ignore[arg-type]

    assert await provider.get(base) is None


@pytest.mark.asyncio
async def test_coverage_returns_min_and_max_ts() -> None:
    base = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
    rows = [
        {"min_ts": base, "max_ts": base + timedelta(days=1)},
    ]
    core = DummyCore(rows)
    provider = HistoricalSOLUSDProvider(core, max_staleness_minutes=5)  # type: ignore[arg-type]

    coverage = await provider.coverage()
    assert coverage is not None
    min_ts, max_ts = coverage
    assert min_ts == base
    assert max_ts == base + timedelta(days=1)


@pytest.mark.asyncio
async def test_coverage_returns_none_when_table_empty() -> None:
    core = DummyCore([])
    provider = HistoricalSOLUSDProvider(core, max_staleness_minutes=5)  # type: ignore[arg-type]
    assert await provider.coverage() is None


@pytest.mark.asyncio
async def test_coverage_normalizes_naive_min_and_max_ts() -> None:
    base = datetime(2025, 1, 1, 0, 0)
    core = DummyCore([{"min_ts": base, "max_ts": base + timedelta(days=1)}])
    provider = HistoricalSOLUSDProvider(core, max_staleness_minutes=5)  # type: ignore[arg-type]

    coverage = await provider.coverage()
    assert coverage == (
        datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc),
        datetime(2025, 1, 2, 0, 0, tzinfo=timezone.utc),
    )


@pytest.mark.asyncio
async def test_coverage_returns_none_when_row_missing_min_or_max_ts() -> None:
    base = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
    core = DummyCore([{"min_ts": base, "max_ts": None}])
    provider = HistoricalSOLUSDProvider(core, max_staleness_minutes=5)  # type: ignore[arg-type]

    assert await provider.coverage() is None
