"""
Additional unit tests for `helios.trading.jito.tip_oracle` error and fallback paths.

Existing tests in `test_jito_unit.py` cover the happy-path caching behavior.
This file covers:
- Unexpected response formats
- HTTP errors with and without an existing cache
- Explicit cache invalidation
"""

from __future__ import annotations

import httpx
from unittest.mock import MagicMock

import pytest

from helios.trading.jito.tip_oracle import JitoTipOracle, LAMPORTS_PER_SOL


class _DummyResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self):
        return self._payload


class _DummyClient:
    def __init__(self, resp: _DummyResponse | Exception):
        self._resp = resp
        self.get_calls = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    async def get(self, *args, **kwargs):
        self.get_calls += 1
        if isinstance(self._resp, Exception):
            raise self._resp
        return self._resp


@pytest.mark.asyncio
async def test_oracle_unexpected_response_format_uses_fallback_and_caches(monkeypatch):
    """Caches fallback values when API returns unexpected format (non-list)."""
    client = _DummyClient(_DummyResponse({"not": "a list"}))
    monkeypatch.setattr(
        "helios.trading.jito.tip_oracle.httpx.AsyncClient", lambda *a, **k: client
    )

    oracle = JitoTipOracle(cache_ttl_seconds=30)
    tip = await oracle.get_tip_lamports("p50")

    assert tip == int(0.00005 * LAMPORTS_PER_SOL)
    assert oracle._cache is not None  # type: ignore[attr-defined]
    assert client.get_calls == 1


@pytest.mark.asyncio
async def test_oracle_unexpected_response_logger_failures_still_use_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Logger failures must not override unexpected-format fallback behavior."""
    client = _DummyClient(_DummyResponse({"not": "a list"}))
    monkeypatch.setattr(
        "helios.trading.jito.tip_oracle.httpx.AsyncClient", lambda *a, **k: client
    )
    broken_logger = MagicMock()
    broken_logger.warning.side_effect = RuntimeError("logger warning broken")
    broken_logger.info.side_effect = RuntimeError("logger info broken")
    monkeypatch.setattr("helios.trading.jito.tip_oracle.logger", broken_logger)

    oracle = JitoTipOracle(cache_ttl_seconds=30)
    tip = await oracle.get_tip_lamports("p50")

    assert tip == int(0.00005 * LAMPORTS_PER_SOL)
    assert oracle._cache is not None  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_oracle_http_error_without_cache_returns_fallback(monkeypatch):
    """On HTTPError with no cache, returns fallback values."""
    client = _DummyClient(httpx.HTTPError("down"))
    monkeypatch.setattr(
        "helios.trading.jito.tip_oracle.httpx.AsyncClient", lambda *a, **k: client
    )

    oracle = JitoTipOracle(cache_ttl_seconds=30)
    tip = await oracle.get_tip_lamports("p75")

    assert tip == int(0.0002 * LAMPORTS_PER_SOL)
    assert client.get_calls == 1


@pytest.mark.asyncio
async def test_oracle_http_error_with_cache_returns_stale_cached(monkeypatch):
    """On HTTPError with cache present, returns cached values even if stale."""
    good_payload = [
        {
            "landed_tips_25th_percentile": 0.00001,
            "landed_tips_50th_percentile": 0.00005,
            "landed_tips_75th_percentile": 0.0002,
            "landed_tips_95th_percentile": 0.001,
            "landed_tips_99th_percentile": 0.01,
        }
    ]
    good_client = _DummyClient(_DummyResponse(good_payload))
    monkeypatch.setattr(
        "helios.trading.jito.tip_oracle.httpx.AsyncClient", lambda *a, **k: good_client
    )

    oracle = JitoTipOracle(cache_ttl_seconds=0)  # force refetch every call
    first = await oracle.get_tip_lamports("p50")
    assert first == int(0.00005 * LAMPORTS_PER_SOL)

    error_client = _DummyClient(httpx.HTTPError("down"))
    monkeypatch.setattr(
        "helios.trading.jito.tip_oracle.httpx.AsyncClient", lambda *a, **k: error_client
    )

    second = await oracle.get_tip_lamports("p50")
    assert second == first
    assert error_client.get_calls == 1


@pytest.mark.asyncio
async def test_oracle_http_error_with_cache_logger_failures_still_return_stale_cached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Logger failures must not override stale-cache reuse on HTTP errors."""
    payload = [
        {
            "landed_tips_25th_percentile": 0.00001,
            "landed_tips_50th_percentile": 0.00005,
            "landed_tips_75th_percentile": 0.0002,
            "landed_tips_95th_percentile": 0.001,
            "landed_tips_99th_percentile": 0.01,
        }
    ]
    good_client = _DummyClient(_DummyResponse(payload))
    monkeypatch.setattr(
        "helios.trading.jito.tip_oracle.httpx.AsyncClient", lambda *a, **k: good_client
    )

    oracle = JitoTipOracle(cache_ttl_seconds=0)
    first = await oracle.get_tip_lamports("p50")
    assert first == int(0.00005 * LAMPORTS_PER_SOL)

    error_client = _DummyClient(httpx.HTTPError("down"))
    monkeypatch.setattr(
        "helios.trading.jito.tip_oracle.httpx.AsyncClient", lambda *a, **k: error_client
    )
    broken_logger = MagicMock()
    broken_logger.warning.side_effect = RuntimeError("logger warning broken")
    broken_logger.info.side_effect = RuntimeError("logger info broken")
    monkeypatch.setattr("helios.trading.jito.tip_oracle.logger", broken_logger)

    second = await oracle.get_tip_lamports("p50")

    assert second == first
    assert error_client.get_calls == 1


@pytest.mark.asyncio
async def test_oracle_invalidate_cache_forces_refetch(monkeypatch):
    """invalidate_cache() forces the next call to fetch again."""
    payload = [
        {
            "landed_tips_25th_percentile": 0.00001,
            "landed_tips_50th_percentile": 0.00005,
            "landed_tips_75th_percentile": 0.0002,
            "landed_tips_95th_percentile": 0.001,
            "landed_tips_99th_percentile": 0.01,
        }
    ]
    client = _DummyClient(_DummyResponse(payload))
    monkeypatch.setattr(
        "helios.trading.jito.tip_oracle.httpx.AsyncClient", lambda *a, **k: client
    )

    oracle = JitoTipOracle(cache_ttl_seconds=30)
    await oracle.get_tip_lamports("p50")
    assert client.get_calls == 1

    oracle.invalidate_cache()
    await oracle.get_tip_lamports("p75")
    assert client.get_calls == 2


def test_oracle_invalidate_cache_logger_failure_still_resets_cache_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Logger failures must not override explicit cache invalidation."""
    oracle = JitoTipOracle(cache_ttl_seconds=30)
    oracle._cache_time = 123.0  # type: ignore[attr-defined]
    broken_logger = MagicMock()
    broken_logger.debug.side_effect = RuntimeError("logger debug broken")
    monkeypatch.setattr("helios.trading.jito.tip_oracle.logger", broken_logger)

    oracle.invalidate_cache()

    assert oracle._cache_time == 0.0  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_oracle_unexpected_exception_without_cache_returns_fallback(monkeypatch):
    """Non-HTTP exceptions fall back when no cache exists."""
    client = _DummyClient(RuntimeError("boom"))
    monkeypatch.setattr(
        "helios.trading.jito.tip_oracle.httpx.AsyncClient", lambda *a, **k: client
    )

    oracle = JitoTipOracle(cache_ttl_seconds=30)
    tip = await oracle.get_tip_lamports("p50")

    assert tip == int(0.00005 * LAMPORTS_PER_SOL)


@pytest.mark.asyncio
async def test_oracle_unexpected_exception_with_cache_returns_cached(monkeypatch):
    """Non-HTTP exceptions return cached values when available."""
    payload = [
        {
            "landed_tips_25th_percentile": 0.00001,
            "landed_tips_50th_percentile": 0.00005,
            "landed_tips_75th_percentile": 0.0002,
            "landed_tips_95th_percentile": 0.001,
            "landed_tips_99th_percentile": 0.01,
        }
    ]
    good_client = _DummyClient(_DummyResponse(payload))
    monkeypatch.setattr(
        "helios.trading.jito.tip_oracle.httpx.AsyncClient", lambda *a, **k: good_client
    )

    oracle = JitoTipOracle(cache_ttl_seconds=30)
    first = await oracle.get_tip_lamports("p75")
    assert first == int(0.0002 * LAMPORTS_PER_SOL)

    error_client = _DummyClient(RuntimeError("boom"))
    monkeypatch.setattr(
        "helios.trading.jito.tip_oracle.httpx.AsyncClient", lambda *a, **k: error_client
    )

    oracle.invalidate_cache()
    second = await oracle.get_tip_lamports("p75")
    assert second == first
