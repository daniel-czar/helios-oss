"""Tests proving that logger/metrics failures in collectors don't escape to callers.

Each test injects a broken logger or broken metric and asserts that the primary
business logic path completes without raising.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest

from helios.collectors.pool_discovery import PoolDiscoveryCollector
from helios.collectors.pool_discovery_enhanced import EnhancedPoolDiscoveryCollector
from helios.collectors.token_age_verifier import (
    TokenAge,
    TokenAgeResult,
    TokenAgeVerifier,
    _metrics_best_effort,
)
from helios.collectors.tx_counter import TransactionCounter
from helios.collectors.unique_trader_collector import UniqueTraderCollector
from helios.collectors.volume_collector import VolumeCollector
from helios.schemas.unique_traders import PoolTraderState, TraderWindow


class _FakeDB:
    def __init__(self) -> None:
        self._cache: Dict[str, Any] = {}
        self._state: Dict[str, str] = {}
        self._updates: List[Any] = []

    def get_cached_token_age(self, mint: str) -> Any:
        return self._cache.get(mint)

    def update_token_first_mint(
        self, mint: str, epoch: int, sig: Optional[str]
    ) -> None:
        self._updates.append((mint, epoch, sig))

    def get_pipeline_state_value(self, key: str) -> Optional[str]:
        return self._state.get(key)

    def set_pipeline_state_value(self, key: str, val: str) -> None:
        self._state[key] = val


class _FakeRPC:
    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self.pages = list(pages)
        self.calls: list[Any] = []

    async def call(self, method: str, params: Any) -> Any:
        self.calls.append((method, params))
        if method == "getTransactionsForAddress":
            page = self.pages.pop(0) if self.pages else {}
            return {"result": page}
        if method == "getBlockTime":
            return int(time.time())
        if method == "getSlot":
            return 10
        return None


class _Cfg(SimpleNamespace):
    TOKEN_AGE_MAX_CONCURRENT_REQUESTS: int = 4
    MAX_TOKEN_AGE_FETCH_PAGES: int = 2
    TOKEN_AGE_THRESHOLD_DAYS: int = 7
    TOKEN_AGE_SUSPICIOUS_MINT_POSITION: int = 50
    TOKEN_AGE_TTL_FRESH_SECONDS: int = 60
    TOKEN_AGE_TTL_FRESH_UNVERIFIED_SECONDS: int = 30
    TOKEN_AGE_TTL_UNKNOWN_SECONDS: int = 15


def _mint_to_tx(mint: str) -> Dict[str, Any]:
    return {
        "transaction": {
            "signatures": ["sig1"],
            "message": {
                "instructions": [{"parsed": {"type": "mintTo", "info": {"mint": mint}}}]
            },
        },
        "blockTime": int(time.time()),
        "meta": {},
    }


class TestMetricsBestEffort:
    """_metrics_best_effort swallows any exception."""

    def test_swallows_runtime_error(self) -> None:
        _metrics_best_effort(lambda: (_ for _ in ()).throw(RuntimeError("boom")))

    def test_passes_through_on_success(self) -> None:
        called = []
        _metrics_best_effort(lambda: called.append(1))
        assert called == [1]


class TestTokenAgeVerifierObservabilityIsolation:
    """Metrics and logger failures must not prevent verify_age_for_pool from returning."""

    @pytest.mark.asyncio
    async def test_classification_metric_failure_still_returns_result(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A broken classification counter must not prevent result delivery."""
        mint = "MintBroken"
        pages = [{"data": [_mint_to_tx(mint)], "paginationToken": None}]
        rpc = _FakeRPC(pages)
        db = _FakeDB()
        cfg = _Cfg()
        v = TokenAgeVerifier(rpc, db, cfg)

        class _BrokenCounter:
            def labels(self, **kw: str) -> "_BrokenCounter":
                return self

            def inc(self) -> None:
                raise RuntimeError("metric broken")

        monkeypatch.setattr(
            "helios.collectors.token_age_verifier.token_age_classification",
            _BrokenCounter(),
        )

        pool = SimpleNamespace(base_mint=mint, open_time=datetime.now(timezone.utc))
        result = await v.verify_age_for_pool(pool)
        assert isinstance(result, TokenAgeResult)
        assert result.classification in (TokenAge.FRESH, TokenAge.OLD)

    @pytest.mark.asyncio
    async def test_duration_metric_failure_still_returns_result(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A broken duration histogram must not prevent verification."""
        mint = "MintDurBroken"
        pages = [{"data": [_mint_to_tx(mint)], "paginationToken": None}]
        rpc = _FakeRPC(pages)
        db = _FakeDB()
        cfg = _Cfg()
        v = TokenAgeVerifier(rpc, db, cfg)

        class _BrokenHistogram:
            def observe(self, value: float) -> None:
                raise RuntimeError("histogram broken")

        monkeypatch.setattr(
            "helios.collectors.token_age_verifier.token_age_verification_duration",
            _BrokenHistogram(),
        )

        pool = SimpleNamespace(base_mint=mint, open_time=datetime.now(timezone.utc))
        result = await v.verify_age_for_pool(pool)
        assert isinstance(result, TokenAgeResult)

    @pytest.mark.asyncio
    async def test_blocktime_source_metric_failure_still_returns_blocktime(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Broken blocktime source counter must not prevent block time extraction."""
        mint = "MintBT"
        pages = [{"data": [_mint_to_tx(mint)], "paginationToken": None}]
        rpc = _FakeRPC(pages)
        db = _FakeDB()
        cfg = _Cfg()
        v = TokenAgeVerifier(rpc, db, cfg)

        class _BrokenCounter:
            def labels(self, **kw: str) -> "_BrokenCounter":
                return self

            def inc(self) -> None:
                raise RuntimeError("metric broken")

        monkeypatch.setattr(
            "helios.collectors.token_age_verifier.token_age_blocktime_source",
            _BrokenCounter(),
        )

        pool = SimpleNamespace(base_mint=mint, open_time=datetime.now(timezone.utc))
        result = await v.verify_age_for_pool(pool)
        assert isinstance(result, TokenAgeResult)
        assert result.classification in (TokenAge.FRESH, TokenAge.OLD)

    @pytest.mark.asyncio
    async def test_logger_failure_in_except_does_not_mask_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Logger failure in the except block must not replace the original exception."""
        mint = "MintLogBroken"
        rpc = _FakeRPC([])  # empty pages → will fail
        db = _FakeDB()
        cfg = _Cfg()
        v = TokenAgeVerifier(rpc, db, cfg)

        broken_logger = MagicMock()
        broken_logger.error = MagicMock(side_effect=RuntimeError("logger broken"))
        monkeypatch.setattr(
            "helios.collectors.token_age_verifier.logger", broken_logger
        )

        # Force _do_verify to raise by making RPC return bad data
        async def _fail_verify(mint: str, pool: Any) -> TokenAgeResult:
            raise ValueError("deliberate RPC failure")

        monkeypatch.setattr(v, "_do_verify", _fail_verify)

        pool = SimpleNamespace(base_mint=mint, open_time=datetime.now(timezone.utc))
        with pytest.raises(ValueError, match="deliberate RPC failure"):
            await v.verify_age_for_pool(pool)


# ---------------------------------------------------------------------------
# pool_discovery
# ---------------------------------------------------------------------------


class TestPoolDiscoveryObservabilityIsolation:
    """Logger failure in WS callback must not escape."""

    def test_callback_logger_failure_does_not_raise(self) -> None:
        broken_logger = MagicMock()
        broken_logger.error = MagicMock(side_effect=RuntimeError("logger broken"))

        ws = MagicMock()
        rpc = MagicMock()
        slot_tracker = MagicMock()
        collector = PoolDiscoveryCollector(
            ws, rpc, slot_tracker, ["prog1"], logger=broken_logger
        )
        collector._started = True

        cb = collector._make_update_cb("prog1")
        # Trigger the except path: notification without "value"
        cb({"broken": True})  # Should not raise


# ---------------------------------------------------------------------------
# pool_discovery_enhanced
# ---------------------------------------------------------------------------


class TestEnhancedDiscoveryObservabilityIsolation:
    """Logger failures in _on_log and _process_one must not escape."""

    def test_on_log_logger_failure_does_not_raise(self) -> None:
        broken_logger = MagicMock()
        broken_logger.error = MagicMock(side_effect=RuntimeError("logger broken"))

        ws = MagicMock()
        rpc = MagicMock()
        slot_tracker = MagicMock()
        pipeline = MagicMock()
        cfg = SimpleNamespace(
            POOL_DISCOVERY_AUTO_INSERT=False,
            TOKEN_AGE_GATING_ENABLED=False,
            PRUNE_INTERVAL=3600,
        )
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slot_tracker, pipeline, cfg, logger=broken_logger
        )
        collector._started = True

        # Trigger _on_log with garbage that forces the except path
        collector._on_log({"value": None})  # Should not raise

    @pytest.mark.asyncio
    async def test_process_one_logger_failure_returns_none(self) -> None:
        broken_logger = MagicMock()
        broken_logger.error = MagicMock(side_effect=RuntimeError("logger broken"))
        broken_logger.warning = MagicMock(side_effect=RuntimeError("logger broken"))

        ws = MagicMock()
        rpc = MagicMock()
        slot_tracker = MagicMock()
        pipeline = MagicMock()
        cfg = SimpleNamespace(
            POOL_DISCOVERY_AUTO_INSERT=False,
            TOKEN_AGE_GATING_ENABLED=False,
            PRUNE_INTERVAL=3600,
        )
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slot_tracker, pipeline, cfg, logger=broken_logger
        )

        # _process_one with bad sig should hit except+logger
        result = await collector._process_one(
            "badsig", 100, datetime.now(timezone.utc), "nonexistent_program"
        )
        assert result is None


# ---------------------------------------------------------------------------
# tx_counter
# ---------------------------------------------------------------------------


class TestTxCounterObservabilityIsolation:
    """Logger failure in WS callback must not escape."""

    def test_callback_logger_failure_does_not_raise(self) -> None:
        broken_logger = MagicMock()
        broken_logger.error = MagicMock(side_effect=RuntimeError("logger broken"))

        ws = MagicMock()
        counter = TransactionCounter(ws, logger=broken_logger)

        cb = counter._make_log_cb("pool1")
        # Trigger the except path: notification that causes error in bucket lookup
        # First need to set _started and add a bucket
        counter._started = True
        # Send notification without proper structure to trigger the except path
        # Actually the callback is robust against missing keys, so force an error
        # by making active_buckets.get raise
        counter._state.active_buckets = None  # type: ignore[assignment]
        cb({"value": {"signature": "sig1"}})  # Should not raise


# ---------------------------------------------------------------------------
# volume_collector — same-family test
# ---------------------------------------------------------------------------


class TestVolumeCollectorObservabilityIsolation:
    """Logger failure after successful persist must not trigger chunked retry."""

    @pytest.mark.asyncio
    async def test_flush_logger_failure_after_persist_does_not_retry(self) -> None:
        """If persist succeeds but logger.info raises, it must not fall into
        the chunked-retry except handler (same-family isolation)."""
        broken_logger = MagicMock()
        broken_logger.info = MagicMock(side_effect=RuntimeError("logger broken"))
        broken_logger.error = MagicMock(side_effect=RuntimeError("logger broken"))

        ws = MagicMock()
        rpc = MagicMock()
        cfg = SimpleNamespace(
            PERSIST_VOLUME_WINDOWS=True,
            PERSIST_INDIVIDUAL_SWAPS=False,
            VOLUME_GETTX_CONCURRENCY=1,
            VOLUME_BATCH_SIZE=10,
            VOLUME_ALIGN_TO_BLOCKTIME=False,
            VOLUME_PRICE_FROM_RESERVES=False,
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=True,
            VOLUME_RATIO_PRICE_MIN_USD="1",
            VOLUME_RATIO_PRICE_MIN_SOL="0.01",
        )
        oracle = MagicMock()
        pipeline = MagicMock()
        pipeline.store_volume_windows = MagicMock()  # Persist succeeds

        collector = VolumeCollector(
            ws, rpc, cfg, oracle, logger=broken_logger, pipeline=pipeline
        )

        # Inject a fake closed window via calculator state
        now = datetime.now(timezone.utc)
        window_start = now - timedelta(seconds=30)
        window_end = window_start + timedelta(seconds=15)
        fake_window = SimpleNamespace(
            pool_id="pool1",
            window_start=window_start,
            window_end=window_end,
            swap_count=1,
            unique_traders=1,
            volume_base_raw=100,
            volume_quote_raw=200,
            volume_usd=None,
            buy_volume_usd=None,
            sell_volume_usd=None,
            closing_price=None,
        )
        fake_state = SimpleNamespace(rolling_24h_buckets=[fake_window])
        collector.calculator.pool_states["pool1"] = fake_state

        # flush_persistence should NOT raise despite broken logger
        await collector.flush_persistence(now)

        # Persist was called exactly once (batch), NOT in chunked retry
        assert pipeline.store_volume_windows.call_count == 1

    @pytest.mark.asyncio
    async def test_start_logger_failure_does_not_prevent_start(self) -> None:
        broken_logger = MagicMock()
        broken_logger.info = MagicMock(side_effect=RuntimeError("logger broken"))

        ws = MagicMock()
        rpc = MagicMock()
        cfg = SimpleNamespace(
            VOLUME_GETTX_CONCURRENCY=1,
            VOLUME_BATCH_SIZE=10,
            VOLUME_ALIGN_TO_BLOCKTIME=False,
            VOLUME_PRICE_FROM_RESERVES=False,
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=True,
            VOLUME_RATIO_PRICE_MIN_USD="1",
            VOLUME_RATIO_PRICE_MIN_SOL="0.01",
        )
        oracle = MagicMock()
        collector = VolumeCollector(ws, rpc, cfg, oracle, logger=broken_logger)

        await collector.start()
        assert collector._started is True
        await collector.stop()


# ---------------------------------------------------------------------------
# unique_trader_collector — same-family test
# ---------------------------------------------------------------------------


class TestUniqueTraderObservabilityIsolation:
    """Logger failure after successful persist must not trigger chunked retry."""

    @pytest.mark.asyncio
    async def test_flush_logger_failure_after_persist_does_not_retry(self) -> None:
        broken_logger = MagicMock()
        broken_logger.info = MagicMock(side_effect=RuntimeError("logger broken"))
        broken_logger.error = MagicMock(side_effect=RuntimeError("logger broken"))

        ws = MagicMock()
        rpc = MagicMock()
        cfg = SimpleNamespace(
            PERSIST_TRADER_WINDOWS=True,
            USE_HLL_FOR_24H=False,
            UNIQUE_TRADER_WINDOW_CAP=0,
            BATCH_SIZE=100,
            EXCLUDE_SYSTEM_ADDRESSES=True,
            MEMORY_THRESHOLD_MB=1000,
        )
        pipeline = MagicMock()
        pipeline.store_trader_windows = MagicMock()  # Persist succeeds

        collector = UniqueTraderCollector(
            ws, rpc, cfg, pipeline=pipeline, logger=broken_logger
        )

        now = datetime.now(timezone.utc)
        window = TraderWindow(
            pool_id="pool1",
            window_start=now - timedelta(seconds=30),
            window_end=now - timedelta(seconds=15),
            window_type="15s",
        )
        window.unique_addresses.add("trader1")
        state = PoolTraderState(pool_id="pool1")
        state.rolling_24h_windows.append(window)
        collector.pool_states["pool1"] = state

        await collector.flush_persistence(now)

        # Persist was called exactly once (batch), NOT in chunked retry
        assert pipeline.store_trader_windows.call_count == 1

    @pytest.mark.asyncio
    async def test_start_logger_failure_does_not_prevent_start(self) -> None:
        broken_logger = MagicMock()
        broken_logger.info = MagicMock(side_effect=RuntimeError("logger broken"))

        ws = MagicMock()
        rpc = MagicMock()
        cfg = SimpleNamespace(
            PERSIST_TRADER_WINDOWS=False,
            USE_HLL_FOR_24H=False,
            UNIQUE_TRADER_WINDOW_CAP=0,
            BATCH_SIZE=100,
            EXCLUDE_SYSTEM_ADDRESSES=True,
            MEMORY_THRESHOLD_MB=1000,
        )
        collector = UniqueTraderCollector(ws, rpc, cfg, logger=broken_logger)

        await collector.start()
        assert collector._started is True
        await collector.stop()
