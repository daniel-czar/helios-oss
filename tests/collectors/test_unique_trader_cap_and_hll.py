from __future__ import annotations

import logging
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

import pytest

from helios.collectors.unique_trader_collector import UniqueTraderCollector
from helios.schemas.unique_traders import PoolTraderState, TraderWindow


def _make_cfg(**overrides):
    cfg = {
        "PERSIST_TRADER_WINDOWS": True,
        "USE_HLL_FOR_24H": False,
        "UNIQUE_TRADER_WINDOW_CAP": 0,
        "HLL_ERROR_RATE": 0.02,
        "MEMORY_THRESHOLD_MB": 1000,
    }
    cfg.update(overrides)
    return SimpleNamespace(**cfg)


@pytest.mark.asyncio
async def test_cap_enforced_logs_once_and_drops_addresses(caplog):
    caplog.set_level(logging.INFO)
    logger = logging.getLogger("test.unique.cap")
    cfg = _make_cfg(USE_HLL_FOR_24H=False, UNIQUE_TRADER_WINDOW_CAP=3)
    c = UniqueTraderCollector(
        ws_client=None, rpc_client=None, config=cfg, pipeline=None, logger=logger
    )

    pool_id = "PoolCapTest"
    state = PoolTraderState(pool_id=pool_id, use_hll_for_24h=False)
    c.pool_states[pool_id] = state

    now = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    # Add 5 distinct traders into the same 15s window with cap=3
    for i in range(5):
        c._update_15s(state, f"trader{i}", now)

    win = state.current_15s_window
    assert win is not None
    assert len(win.unique_addresses) == 3  # capped at 3
    assert win.capped is True
    assert win.cap_dropped_count == 2
    assert win.processed_transactions == 5
    # Logged exactly once
    msgs = [
        r.getMessage()
        for r in caplog.records
        if "TRADER_WINDOW_CAPPED" in r.getMessage()
    ]
    assert len(msgs) == 1


class _PipelineStub:
    def __init__(self):
        self.calls = 0
        self.fail_first = False

    def store_trader_windows(self, rows):
        self.calls += 1
        if self.fail_first and self.calls == 1:
            raise RuntimeError("batch fail")
        # succeed otherwise
        return True


@pytest.mark.asyncio
async def test_hll_clears_historical_sets_after_persist():
    pipeline = _PipelineStub()
    cfg = _make_cfg(PERSIST_TRADER_WINDOWS=True, USE_HLL_FOR_24H=True)
    c = UniqueTraderCollector(
        ws_client=None, rpc_client=None, config=cfg, pipeline=pipeline, logger=None
    )
    # Simulate HLL available
    c._hll_available = True

    pool_id = "PoolHLL"
    state = PoolTraderState(pool_id=pool_id, use_hll_for_24h=True)
    # Create a closed 15s window in rolling list
    start = datetime.now(timezone.utc) - timedelta(minutes=1)
    w = TraderWindow(
        pool_id=pool_id,
        window_start=start,
        window_end=start + timedelta(seconds=15),
        window_type="15s",
    )
    w.unique_addresses.update({"A", "B"})
    state.rolling_24h_windows.append(w)
    c.pool_states[pool_id] = state

    await c.flush_persistence()
    assert pipeline.calls == 1
    assert w.addresses_cleared is True
    assert len(w.unique_addresses) == 0

    # Idempotency: second flush should not call store again for same window
    await c.flush_persistence()
    assert pipeline.calls == 1


@pytest.mark.asyncio
async def test_flush_chunked_retry_on_batch_failure():
    pipeline = _PipelineStub()
    pipeline.fail_first = True
    cfg = _make_cfg(PERSIST_TRADER_WINDOWS=True, USE_HLL_FOR_24H=True)
    c = UniqueTraderCollector(
        ws_client=None, rpc_client=None, config=cfg, pipeline=pipeline, logger=None
    )
    # Simulate HLL available
    c._hll_available = True

    pool_id = "PoolRetry"
    state = PoolTraderState(pool_id=pool_id, use_hll_for_24h=True)
    start = datetime.now(timezone.utc) - timedelta(minutes=1)
    w = TraderWindow(
        pool_id=pool_id,
        window_start=start,
        window_end=start + timedelta(seconds=15),
        window_type="15s",
    )
    w.unique_addresses.update({"A"})
    state.rolling_24h_windows.append(w)
    c.pool_states[pool_id] = state

    await c.flush_persistence()
    # First batch failed, then chunked retry succeeded → total calls = 2
    assert pipeline.calls == 2
    # Window marked persisted and cleared due to HLL
    assert w.addresses_cleared is True


@pytest.mark.asyncio
async def test_flush_short_circuits_when_persist_disabled():
    pipeline = _PipelineStub()
    cfg = _make_cfg(PERSIST_TRADER_WINDOWS=False, USE_HLL_FOR_24H=True)
    c = UniqueTraderCollector(
        ws_client=None, rpc_client=None, config=cfg, pipeline=pipeline, logger=None
    )
    # Add a rolling window to ensure there is something to persist if enabled
    pool_id = "PoolNoPersist"
    state = PoolTraderState(pool_id=pool_id, use_hll_for_24h=True)
    start = datetime.now(timezone.utc) - timedelta(minutes=1)
    w = TraderWindow(
        pool_id=pool_id,
        window_start=start,
        window_end=start + timedelta(seconds=15),
        window_type="15s",
    )
    w.unique_addresses.update({"A"})
    state.rolling_24h_windows.append(w)
    c.pool_states[pool_id] = state
    # With PERSIST_TRADER_WINDOWS=False, flush_persistence should do nothing
    await c.flush_persistence()
    assert pipeline.calls == 0


@pytest.mark.asyncio
async def test_cap_not_enforced_when_hll_on(caplog):
    caplog.set_level(logging.INFO)
    logger = logging.getLogger("test.unique.hllcap")
    cfg = _make_cfg(USE_HLL_FOR_24H=True, UNIQUE_TRADER_WINDOW_CAP=3)
    c = UniqueTraderCollector(
        ws_client=None, rpc_client=None, config=cfg, pipeline=None, logger=logger
    )
    c._hll_available = True  # HLL path active
    pool_id = "PoolHLLNoCap"
    state = PoolTraderState(pool_id=pool_id, use_hll_for_24h=True)
    c.pool_states[pool_id] = state
    now = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    for i in range(5):
        c._update_15s(state, f"trader{i}", now)
    win = state.current_15s_window
    assert win is not None
    assert len(win.unique_addresses) == 5  # cap ignored under HLL
    msgs = [
        r.getMessage()
        for r in caplog.records
        if "TRADER_WINDOW_CAPPED" in r.getMessage()
    ]
    assert len(msgs) == 0


@pytest.mark.asyncio
async def test_hll_unavailable_fallback_exact_no_clear():
    pipeline = _PipelineStub()
    cfg = _make_cfg(PERSIST_TRADER_WINDOWS=True, USE_HLL_FOR_24H=True)
    c = UniqueTraderCollector(
        ws_client=None, rpc_client=None, config=cfg, pipeline=pipeline, logger=None
    )
    c._hll_available = False  # fallback exact
    pool_id = "PoolHLLFallback"
    state = PoolTraderState(pool_id=pool_id, use_hll_for_24h=True)
    start = datetime.now(timezone.utc) - timedelta(minutes=1)
    w = TraderWindow(
        pool_id=pool_id,
        window_start=start,
        window_end=start + timedelta(seconds=15),
        window_type="15s",
    )
    w.unique_addresses.update({"A", "B"})
    state.rolling_24h_windows.append(w)
    c.pool_states[pool_id] = state
    await c.flush_persistence()
    # No clear because HLL unavailable
    assert w.addresses_cleared is False
    assert len(w.unique_addresses) == 2


def test_exact_union_of_24h_counts():
    cfg = _make_cfg(USE_HLL_FOR_24H=False)
    c = UniqueTraderCollector(
        ws_client=None, rpc_client=None, config=cfg, pipeline=None, logger=None
    )
    pool_id = "PoolUnion"
    state = PoolTraderState(pool_id=pool_id, use_hll_for_24h=False)
    # two historical windows with overlap
    now = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    w1 = TraderWindow(
        pool_id=pool_id,
        window_start=now - timedelta(minutes=1),
        window_end=now - timedelta(minutes=1) + timedelta(seconds=15),
        window_type="15s",
    )
    w1.unique_addresses.update({"A", "B"})
    w2 = TraderWindow(
        pool_id=pool_id,
        window_start=now - timedelta(minutes=2),
        window_end=now - timedelta(minutes=2) + timedelta(seconds=15),
        window_type="15s",
    )
    w2.unique_addresses.update({"B", "C"})
    state.rolling_24h_windows.extend([w2, w1])
    # current window with another address
    state.current_15s_window = TraderWindow(
        pool_id=pool_id,
        window_start=now,
        window_end=now + timedelta(seconds=15),
        window_type="15s",
    )
    state.current_15s_window.unique_addresses.update({"C", "D"})
    c._update_24h(state, "IGNORED")
    # union = {A,B,C,D} => 4
    assert state.unique_traders_24h == 4


@pytest.mark.asyncio
async def test_cap_logs_once_per_window_rotation(caplog):
    caplog.set_level(logging.INFO)
    logger = logging.getLogger("test.unique.caprotate")
    cfg = _make_cfg(USE_HLL_FOR_24H=False, UNIQUE_TRADER_WINDOW_CAP=1)
    c = UniqueTraderCollector(
        ws_client=None, rpc_client=None, config=cfg, pipeline=None, logger=logger
    )
    pool_id = "PoolCapRotate"
    state = PoolTraderState(pool_id=pool_id, use_hll_for_24h=False)
    c.pool_states[pool_id] = state
    t0 = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    # First window: 2 traders with cap=1 -> log once
    c._update_15s(state, "A", t0)
    c._update_15s(state, "B", t0)
    # Rotate window (advance >15s)
    t1 = t0 + timedelta(seconds=30)
    c._update_15s(state, "C", t1)
    c._update_15s(state, "D", t1)
    msgs = [
        r.getMessage()
        for r in caplog.records
        if "TRADER_WINDOW_CAPPED" in r.getMessage()
    ]
    # Expect two logs: one per window
    assert len(msgs) == 2
