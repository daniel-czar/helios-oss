"""Resolver-backed tests for PriceMonitorTask live-price fetching."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import helios.trading.tasks.monitor as monitor_module
from helios.trading.tasks.monitor import PriceMonitorTask


class _DummyMetrics:
    def __init__(self) -> None:
        self.count = 0

    async def increment_stale_data_exit_skips(self, count: int = 1) -> None:
        self.count += count


def _make_config(**overrides: object) -> SimpleNamespace:
    defaults: dict[str, object] = {
        "STOP_LOSS_PCT": Decimal("0.30"),
        "SLIPPAGE_RETRY_ENABLED": False,
        "SLIPPAGE_RETRY_MAX_ATTEMPTS": 0,
        "SLIPPAGE_RETRY_STEP_BPS": 50,
        "SLIPPAGE_RETRY_CEILING_BPS": 300,
        "SKIP_PRICE_FRESHNESS_CHECK": False,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _make_task(
    *,
    config: SimpleNamespace | None = None,
    price_resolver: object | None = None,
) -> tuple[PriceMonitorTask, _DummyMetrics]:
    metrics = _DummyMetrics()
    task = PriceMonitorTask(
        config or _make_config(),
        MagicMock(),
        None,
        None,
        None,
        metrics,
        price_resolver=price_resolver,
    )
    return task, metrics


@pytest.mark.asyncio
async def test_resolver_miss_returns_none_without_metric_increment() -> None:
    """Resolver misses fail closed and do not mutate the cache."""

    class _Resolver:
        async def get_token_price_usd(self, pool_address: str, token_mint: str):
            return None

    task, metrics = _make_task(price_resolver=_Resolver())

    price = await task._get_cached_price(
        {"pool_address": "pool_XYZ", "token_mint_address": "token_XYZ"}
    )
    assert price is None
    assert metrics.count == 0
    assert "pool_XYZ" not in task._price_cache


@pytest.mark.asyncio
async def test_fresh_resolver_price_is_returned_and_cached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fresh resolver data is cached and reused until the cache expires."""
    monkeypatch.setattr(monitor_module, "TRADING_PRICE_CACHE_TTL_SECONDS", 30)
    monkeypatch.setattr(monitor_module, "LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS", 30)

    call_count = 0

    class _Resolver:
        async def get_token_price_usd(self, pool_address: str, token_mint: str):
            nonlocal call_count
            call_count += 1
            return {
                "price_usd": Decimal("456.78"),
                "timestamp": datetime.now(timezone.utc) - timedelta(seconds=10),
            }

    task, metrics = _make_task(price_resolver=_Resolver())

    price = await task._get_cached_price(
        {"pool_address": "pool_ABC", "token_mint_address": "token_ABC"}
    )
    assert price == 456.78
    assert call_count == 1
    assert metrics.count == 0

    price2 = await task._get_cached_price(
        {"pool_address": "pool_ABC", "token_mint_address": "token_ABC"}
    )
    assert price2 == 456.78
    assert call_count == 1
    assert metrics.count == 0


@pytest.mark.asyncio
async def test_skip_price_freshness_check_bypasses_resolver_ttl_on_uncached_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validation-mode skip flag is forwarded to the resolver on cache misses."""
    monkeypatch.setattr(monitor_module, "TRADING_PRICE_CACHE_TTL_SECONDS", 30)
    monkeypatch.setattr(monitor_module, "LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS", 30)

    stale_ts = datetime.now(timezone.utc) - timedelta(seconds=120)

    class _Resolver:
        def __init__(self) -> None:
            self.calls: list[int | None] = []

        async def get_token_price_usd(
            self,
            pool_address: str,
            token_mint: str,
            freshness_ttl_seconds: int | None = None,
        ):
            self.calls.append(freshness_ttl_seconds)
            if freshness_ttl_seconds != -1:
                return None
            return {
                "price_usd": Decimal("321.00"),
                "timestamp": stale_ts,
            }

    resolver = _Resolver()
    task, metrics = _make_task(
        config=_make_config(SKIP_PRICE_FRESHNESS_CHECK=True),
        price_resolver=resolver,
    )

    price = await task._get_cached_price(
        {"pool_address": "pool_SKIP", "token_mint_address": "token_SKIP"}
    )
    assert price == 321.0
    assert metrics.count == 0
    assert resolver.calls == [-1]


@pytest.mark.asyncio
async def test_backward_compat_with_old_cache_format(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Older two-tuple cache entries are still accepted during the transition."""
    monkeypatch.setattr(monitor_module, "LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS", 30)
    monkeypatch.setattr(monitor_module, "TRADING_PRICE_CACHE_TTL_SECONDS", 30)

    task, metrics = _make_task(price_resolver=None)

    old_timestamp = datetime.now(timezone.utc) - timedelta(seconds=5)
    task._price_cache["pool_OLD"] = (100.0, old_timestamp)

    price = await task._get_cached_price(
        {"pool_address": "pool_OLD", "token_mint_address": "token_OLD"}
    )
    assert price == 100.0
    assert metrics.count == 0


@pytest.mark.asyncio
async def test_invalid_resolver_payload_returns_none() -> None:
    """Payloads missing price or timestamp fail closed without caching."""

    class _Resolver:
        async def get_token_price_usd(self, pool_address: str, token_mint: str):
            return {"some_other_field": "value"}

    task, metrics = _make_task(price_resolver=_Resolver())

    price = await task._get_cached_price(
        {"pool_address": "pool_INVALID", "token_mint_address": "token_INVALID"}
    )
    assert price is None
    assert metrics.count == 0
    assert "pool_INVALID" not in task._price_cache


@pytest.mark.asyncio
async def test_cache_expiry_fetches_fresh_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expired cache entries trigger a resolver refresh."""
    monkeypatch.setattr(monitor_module, "LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS", 30)
    monkeypatch.setattr(monitor_module, "TRADING_PRICE_CACHE_TTL_SECONDS", 0.01)

    call_count = 0

    class _Resolver:
        async def get_token_price_usd(self, pool_address: str, token_mint: str):
            nonlocal call_count
            call_count += 1
            return {
                "price_usd": Decimal("200.00"),
                "timestamp": datetime.now(timezone.utc) - timedelta(seconds=5),
            }

    task, _metrics = _make_task(price_resolver=_Resolver())

    price1 = await task._get_cached_price(
        {"pool_address": "pool_TTL", "token_mint_address": "token_TTL"}
    )
    assert price1 == 200.0
    assert call_count == 1

    cached_price, source_ts, cached_at = task._price_cache["pool_TTL"]
    task._price_cache["pool_TTL"] = (
        cached_price,
        source_ts,
        cached_at - timedelta(seconds=1),
    )

    price2 = await task._get_cached_price(
        {"pool_address": "pool_TTL", "token_mint_address": "token_TTL"}
    )
    assert price2 == 200.0
    assert call_count == 2


@pytest.mark.asyncio
async def test_timezone_handling_for_resolver_timestamps() -> None:
    """Naive timestamps are normalized to UTC before caching."""

    class _Resolver:
        async def get_token_price_usd(self, pool_address: str, token_mint: str):
            naive_time = datetime.now().replace(tzinfo=None) - timedelta(seconds=10)
            return {
                "price_usd": Decimal("300.00"),
                "timestamp": naive_time,
            }

    task, metrics = _make_task(price_resolver=_Resolver())

    price = await task._get_cached_price(
        {"pool_address": "pool_NOTZ", "token_mint_address": "token_NOTZ"}
    )
    assert price == 300.0
    assert metrics.count == 0
    assert task._price_cache["pool_NOTZ"][1].tzinfo is not None


@pytest.mark.asyncio
async def test_exception_handling_in_price_fetch() -> None:
    """Resolver exceptions are logged and converted into a fail-closed miss."""

    class _Resolver:
        async def get_token_price_usd(self, pool_address: str, token_mint: str):
            raise Exception("resolver error")

    task, metrics = _make_task(price_resolver=_Resolver())

    price = await task._get_cached_price(
        {"pool_address": "pool_ERROR", "token_mint_address": "token_ERROR"}
    )
    assert price is None
    assert metrics.count == 0


@pytest.mark.asyncio
async def test_missing_price_resolver_returns_none() -> None:
    """A missing resolver is treated as an unavailable live price source."""
    task, metrics = _make_task(price_resolver=None)

    price = await task._get_cached_price(
        {"pool_address": "pool_NO_RESOLVER", "token_mint_address": "token_NO_RESOLVER"}
    )
    assert price is None
    assert metrics.count == 0
    assert "pool_NO_RESOLVER" not in task._price_cache
