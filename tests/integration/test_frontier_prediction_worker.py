"""
Integration tests for FrontierPredictionWorker batch processing flow.

These tests exercise real FrontierPredictionWorker + real PredictionDataAccess
with mocked DbCore (controlled query responses) and a stub engine. This
gray-box pattern matches the established approach in test_prediction_to_trade.py:
external I/O is mocked, but internal orchestration runs unmocked.

What this covers that unit tests don't:
- Worker ↔ DAL dict shape contract (candidate dicts in, insert dicts out)
- Batch isolation with mixed outcomes (valid, missing fields, engine failures)
- Backoff & circuit breaker multi-iteration state machine progression
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from helios.constants import (
    FRONTIER_WORKER_SLEEP_INTERVAL,
    QUOTE_TOKEN_ADDRESSES_DEFAULT,
    USDC_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
)
from helios.database.exceptions import QueryError
from helios.database.prediction import PredictionDataAccess
from helios.prediction.prediction_engine import PredictionError
from helios.prediction.workers import FrontierPredictionWorker

pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------
# Stubs & helpers
# ---------------------------------------------------------------------------

_CREATION_TS = int(datetime(2024, 6, 1, 12, 0, 0, tzinfo=timezone.utc).timestamp())

_DEFAULT_PREDICTION = {
    "buy_probability": 0.85,
    "buy_prediction_set": [1],
    "feature_hash_t15": "abc123",
    "frontier_model_version": "v1.0",
    "entry_liquidity_usd": 5000.0,
}


class _StubEngine:
    """Configurable stub replacing PredictionEngine for integration tests.

    Supports three modes:
    - Default: returns _DEFAULT_PREDICTION for any pool
    - Per-pool: returns specific results keyed by pool_address
    - Failure: returns None or raises PredictionError per pool
    """

    def __init__(
        self,
        *,
        per_pool: dict[str, dict | None | Exception] | None = None,
        default: dict | None = _DEFAULT_PREDICTION,
    ):
        self._per_pool = per_pool or {}
        self._default = default
        self.calls: list[tuple[str, str, datetime]] = []

    def generate_frontier_prediction(
        self, pool_address: str, main_token: str, creation_time: datetime
    ) -> dict | None:
        self.calls.append((pool_address, main_token, creation_time))
        result = self._per_pool.get(pool_address, self._default)
        if isinstance(result, Exception):
            raise result
        return result


class _MonolithicOnlyEngine:
    """Stub engine that only has generate_prediction() (no split API)."""

    def generate_prediction(
        self, pool_address: str, main_token: str, creation_time: datetime
    ) -> dict:
        return {
            "buy_probability": 0.72,
            "buy_prediction_set": [0, 1],
            "feature_hash_t15": "mono_hash",
            "frontier_model_version": "v0.9",
            "entry_liquidity_usd": 3200.0,
            # Extra exit fields that should be sliced out
            "exit_bucket": 2,
            "feature_hash_t30": "exit_hash",
            "exit_model_version": "v0.9",
        }


class _StubConfig:
    """Minimal config with prediction-related fields."""

    QUOTE_TOKEN_ADDRESSES = frozenset(QUOTE_TOKEN_ADDRESSES_DEFAULT)
    WORKER_ID = "test_integration"
    PREDICTION_WORKER_BACKOFF_ENABLED = False
    PREDICTION_WORKER_BACKOFF_BASE_SECONDS = 60
    PREDICTION_WORKER_BACKOFF_CAP_SECONDS = 600
    PREDICTION_WORKER_CB_ENABLED = False
    PREDICTION_WORKER_CB_FAIL_THRESHOLD = 10


def _candidate(
    pool_address: str = "pool_A",
    token1: str = "TokenMain111",
    token2: str = USDC_MINT_ADDRESS,
    created_time: int | None = _CREATION_TS,
) -> dict:
    """Build a frontier candidate dict matching the shape returned by get_frontier_candidates()."""
    d: dict = {
        "pool_address": pool_address,
        "token1_address": token1,
        "token2_address": token2,
    }
    if created_time is not None:
        d["created_time"] = created_time
    return d


def _make_worker(
    *,
    engine: _StubEngine | _MonolithicOnlyEngine | None = None,
    config: _StubConfig | None = None,
    candidates: list[dict] | Exception | None = None,
    insert_returns: bool | list[bool] = True,
) -> tuple[FrontierPredictionWorker, PredictionDataAccess, AsyncMock]:
    """Wire real Worker + real DAL + mocked DbCore + stub engine.

    Returns (worker, dal, metrics_mock).
    """
    # Mock DbCore
    mock_core = MagicMock()
    mock_core._execute_query_async = AsyncMock()

    # Real DAL with mocked core
    dal = PredictionDataAccess(core=mock_core)

    # Stub engine
    stub_engine = engine or _StubEngine()

    # Config
    cfg = config or _StubConfig()

    # Metrics
    mock_metrics = MagicMock()
    mock_metrics.increment_frontier_predictions = AsyncMock()
    mock_metrics.increment_prediction_errors = AsyncMock()
    mock_metrics.record_prediction_latency = AsyncMock()

    worker = FrontierPredictionWorker(
        prediction_dal=dal,
        prediction_engine=stub_engine,  # type: ignore[arg-type]
        config=cfg,  # type: ignore[arg-type]
        metrics=mock_metrics,
    )

    # Configure DAL responses via the mocked core
    if candidates is not None:
        if isinstance(candidates, Exception):
            mock_core._execute_query_async.side_effect = candidates
        else:
            # First call is get_frontier_candidates, subsequent calls are inserts
            if isinstance(insert_returns, bool):
                insert_results = [
                    {"pool_address": c["pool_address"]} if insert_returns else None
                    for c in candidates
                ]
            else:
                insert_results = [
                    {"pool_address": candidates[i]["pool_address"]} if ret else None
                    for i, ret in enumerate(insert_returns)
                ]

            side_effects = [candidates] + insert_results
            mock_core._execute_query_async.side_effect = side_effects

    return worker, dal, mock_metrics


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


class TestHappyPath:
    """Verify the golden path: candidates fetched, predictions generated, inserted."""

    @pytest.mark.asyncio
    async def test_single_candidate_success(self):
        """Single candidate → engine returns prediction → insert succeeds → latency recorded."""
        engine = _StubEngine()
        worker, dal, metrics = _make_worker(
            engine=engine,
            candidates=[_candidate(pool_address="pool_A")],
        )

        await worker._process_batch()

        # Engine was called with correct args
        assert len(engine.calls) == 1
        pool_addr, main_token, creation_time = engine.calls[0]
        assert pool_addr == "pool_A"
        assert main_token == "TokenMain111"  # non-quote token
        assert creation_time.tzinfo is not None  # normalized to timezone-aware

        # Insert was called (second call to _execute_query_async)
        insert_call = dal.core._execute_query_async.call_args_list[1]
        insert_params = insert_call[0][1]  # positional arg [1] = params tuple
        assert insert_params[0] == "pool_A"  # pool_address
        assert insert_params[1] == "TokenMain111"  # main_token_address

        # Metrics recorded
        metrics.increment_frontier_predictions.assert_awaited_once()
        metrics.record_prediction_latency.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_multi_candidate_batch_all_inserted(self):
        """3-pool batch → all processed independently with correct identifiers."""
        candidates = [
            _candidate(pool_address="pool_A", token1="MainA", token2=USDC_MINT_ADDRESS),
            _candidate(pool_address="pool_B", token1="MainB", token2=USDC_MINT_ADDRESS),
            _candidate(pool_address="pool_C", token1="MainC", token2=USDC_MINT_ADDRESS),
        ]
        engine = _StubEngine()
        worker, dal, metrics = _make_worker(engine=engine, candidates=candidates)

        await worker._process_batch()

        # All 3 pools processed
        assert len(engine.calls) == 3
        assert [c[0] for c in engine.calls] == ["pool_A", "pool_B", "pool_C"]

        # Each insert used the correct main_token
        insert_calls = dal.core._execute_query_async.call_args_list[
            1:
        ]  # skip candidates fetch
        for i, (cand, insert_call) in enumerate(zip(candidates, insert_calls)):
            params = insert_call[0][1]
            assert params[0] == cand["pool_address"]
            assert params[1] == cand["token1_address"]  # non-quote token

        # Metrics: 3 predictions counted
        assert metrics.increment_frontier_predictions.await_count == 3

    @pytest.mark.asyncio
    async def test_on_conflict_duplicate_continues(self):
        """Insert returns False (ON CONFLICT DO NOTHING) → no error, worker continues."""
        worker, dal, metrics = _make_worker(
            candidates=[_candidate(pool_address="pool_dup")],
            insert_returns=False,
        )

        await worker._process_batch()

        # Insert was attempted
        assert dal.core._execute_query_async.await_count == 2  # fetch + insert

        # No frontier_predictions metric (insert returned None = conflict)
        metrics.increment_frontier_predictions.assert_not_awaited()

        # No error metrics either — conflict is a normal outcome
        metrics.increment_prediction_errors.assert_not_awaited()

        # Latency still recorded
        metrics.record_prediction_latency.assert_awaited_once()


# ---------------------------------------------------------------------------
# Batch isolation / mixed outcomes
# ---------------------------------------------------------------------------


class TestBatchIsolation:
    """Verify one bad candidate doesn't corrupt the rest of the batch."""

    @pytest.mark.asyncio
    async def test_missing_created_time_skips_pool(self):
        """Middle pool has no created_time → skipped, others inserted."""
        candidates = [
            _candidate(pool_address="pool_ok_1"),
            {
                "pool_address": "pool_bad",
                "token1_address": "TokenBad",
                "token2_address": USDC_MINT_ADDRESS,
                # No created_time key at all
            },
            _candidate(pool_address="pool_ok_2"),
        ]
        engine = _StubEngine()

        mock_core = MagicMock()
        # fetch returns all 3, but only pool_ok_1 and pool_ok_2 reach insert
        mock_core._execute_query_async = AsyncMock(
            side_effect=[
                candidates,  # get_frontier_candidates
                {"pool_address": "pool_ok_1"},  # insert pool_ok_1
                {"pool_address": "pool_ok_2"},  # insert pool_ok_2
            ]
        )
        dal = PredictionDataAccess(core=mock_core)
        mock_metrics = MagicMock()
        mock_metrics.increment_frontier_predictions = AsyncMock()
        mock_metrics.increment_prediction_errors = AsyncMock()
        mock_metrics.record_prediction_latency = AsyncMock()

        worker = FrontierPredictionWorker(
            prediction_dal=dal,
            prediction_engine=engine,  # type: ignore[arg-type]
            config=_StubConfig(),  # type: ignore[arg-type]
            metrics=mock_metrics,
        )

        await worker._process_batch()

        # Engine only called for the 2 good pools
        assert len(engine.calls) == 2
        assert [c[0] for c in engine.calls] == ["pool_ok_1", "pool_ok_2"]

        # Missing creation time metric recorded
        mock_metrics.increment_prediction_errors.assert_any_await(
            "frontier_missing_creation_time"
        )

    @pytest.mark.asyncio
    async def test_engine_returns_none_skips_pool(self):
        """Engine returns None for middle pool → skipped with metric, others inserted."""
        candidates = [
            _candidate(pool_address="pool_ok_1"),
            _candidate(pool_address="pool_none"),
            _candidate(pool_address="pool_ok_2"),
        ]
        engine = _StubEngine(
            per_pool={"pool_none": None},
            default=_DEFAULT_PREDICTION,
        )

        mock_core = MagicMock()
        mock_core._execute_query_async = AsyncMock(
            side_effect=[
                candidates,
                {"pool_address": "pool_ok_1"},
                {"pool_address": "pool_ok_2"},
            ]
        )
        dal = PredictionDataAccess(core=mock_core)
        mock_metrics = MagicMock()
        mock_metrics.increment_frontier_predictions = AsyncMock()
        mock_metrics.increment_prediction_errors = AsyncMock()
        mock_metrics.record_prediction_latency = AsyncMock()

        worker = FrontierPredictionWorker(
            prediction_dal=dal,
            prediction_engine=engine,  # type: ignore[arg-type]
            config=_StubConfig(),  # type: ignore[arg-type]
            metrics=mock_metrics,
        )

        await worker._process_batch()

        # Engine called for all 3, but pool_none returned None
        assert len(engine.calls) == 3
        # Only 2 inserts (fetch + 2 inserts = 3 DB calls)
        assert mock_core._execute_query_async.await_count == 3

        mock_metrics.increment_prediction_errors.assert_any_await("frontier_processing")
        assert mock_metrics.increment_frontier_predictions.await_count == 2

    @pytest.mark.asyncio
    async def test_engine_raises_prediction_error_continues(self):
        """Engine raises PredictionError for middle pool → error logged, others continue."""
        candidates = [
            _candidate(pool_address="pool_ok_1"),
            _candidate(pool_address="pool_crash"),
            _candidate(pool_address="pool_ok_2"),
        ]
        engine = _StubEngine(
            per_pool={"pool_crash": PredictionError("model exploded")},
            default=_DEFAULT_PREDICTION,
        )

        mock_core = MagicMock()
        mock_core._execute_query_async = AsyncMock(
            side_effect=[
                candidates,
                {"pool_address": "pool_ok_1"},
                {"pool_address": "pool_ok_2"},
            ]
        )
        dal = PredictionDataAccess(core=mock_core)
        mock_metrics = MagicMock()
        mock_metrics.increment_frontier_predictions = AsyncMock()
        mock_metrics.increment_prediction_errors = AsyncMock()
        mock_metrics.record_prediction_latency = AsyncMock()

        worker = FrontierPredictionWorker(
            prediction_dal=dal,
            prediction_engine=engine,  # type: ignore[arg-type]
            config=_StubConfig(),  # type: ignore[arg-type]
            metrics=mock_metrics,
        )

        await worker._process_batch()

        # Engine was called for all 3
        assert len(engine.calls) == 3
        # Only 2 inserts succeeded
        assert mock_metrics.increment_frontier_predictions.await_count == 2
        # Error metric for the crashed pool
        mock_metrics.increment_prediction_errors.assert_any_await("frontier_processing")

    @pytest.mark.asyncio
    async def test_main_token_determination_non_quote_pair(self):
        """Both tokens are non-quote → defaults to token1 per determine_main_token()."""
        candidates = [
            _candidate(
                pool_address="pool_exotic",
                token1="TokenAlpha",
                token2="TokenBeta",  # Neither is in QUOTE_TOKEN_ADDRESSES
            ),
        ]
        engine = _StubEngine()

        mock_core = MagicMock()
        mock_core._execute_query_async = AsyncMock(
            side_effect=[
                candidates,
                {"pool_address": "pool_exotic"},
            ]
        )
        dal = PredictionDataAccess(core=mock_core)
        mock_metrics = MagicMock()
        mock_metrics.increment_frontier_predictions = AsyncMock()
        mock_metrics.increment_prediction_errors = AsyncMock()
        mock_metrics.record_prediction_latency = AsyncMock()

        worker = FrontierPredictionWorker(
            prediction_dal=dal,
            prediction_engine=engine,  # type: ignore[arg-type]
            config=_StubConfig(),  # type: ignore[arg-type]
            metrics=mock_metrics,
        )

        await worker._process_batch()

        # determine_main_token defaults to token1 when neither is quote
        assert engine.calls[0][1] == "TokenAlpha"

        # Insert used token1 as main_token_address
        insert_params = dal.core._execute_query_async.call_args_list[1][0][1]
        assert insert_params[1] == "TokenAlpha"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("token1", "token2", "expected_main_token"),
        [
            ("TokenUsd1Main", USD1_MINT_ADDRESS, "TokenUsd1Main"),
            (USD1_MINT_ADDRESS, "TokenUsd1Main", "TokenUsd1Main"),
        ],
    )
    async def test_usd1_quoted_candidate_uses_non_quote_main_token(
        self,
        token1: str,
        token2: str,
        expected_main_token: str,
    ) -> None:
        """USD1-quoted candidates should follow the normal quote-token path."""
        candidates = [
            _candidate(
                pool_address="pool_usd1_frontier",
                token1=token1,
                token2=token2,
            ),
        ]
        engine = _StubEngine()

        mock_core = MagicMock()
        mock_core._execute_query_async = AsyncMock(
            side_effect=[
                candidates,
                {"pool_address": "pool_usd1_frontier"},
            ]
        )
        dal = PredictionDataAccess(core=mock_core)
        mock_metrics = MagicMock()
        mock_metrics.increment_frontier_predictions = AsyncMock()
        mock_metrics.increment_prediction_errors = AsyncMock()
        mock_metrics.record_prediction_latency = AsyncMock()

        worker = FrontierPredictionWorker(
            prediction_dal=dal,
            prediction_engine=engine,  # type: ignore[arg-type]
            config=_StubConfig(),  # type: ignore[arg-type]
            metrics=mock_metrics,
        )

        await worker._process_batch()

        assert engine.calls[0][1] == expected_main_token
        insert_params = dal.core._execute_query_async.call_args_list[1][0][1]
        assert insert_params[1] == expected_main_token


# ---------------------------------------------------------------------------
# DAL contract
# ---------------------------------------------------------------------------


class TestDALContract:
    """Verify the dict shape contract between worker and DAL."""

    @pytest.mark.asyncio
    async def test_insert_dict_has_expected_keys(self):
        """The dict passed to insert_frontier_prediction() has exactly the expected keys."""
        engine = _StubEngine()
        worker, dal, metrics = _make_worker(
            engine=engine,
            candidates=[_candidate(pool_address="pool_shape")],
        )

        await worker._process_batch()

        # The insert call's SQL params map 1:1 to the prediction dict keys.
        # Verify the params tuple has the right values in the right order
        # matching insert_frontier_prediction's SQL, including funnel-compatible
        # nullable metadata columns that remain unset for legacy predictions.
        insert_call = dal.core._execute_query_async.call_args_list[1]
        params = insert_call[0][1]
        assert len(params) == 18

        assert params[0] == "pool_shape"  # pool_address
        assert params[1] == "TokenMain111"  # main_token_address
        assert params[2] == 0.85  # buy_probability
        assert params[3] == [1]  # buy_prediction_set
        assert params[4] == 5000.0  # entry_liquidity_usd
        assert params[5] == "v1.0"  # frontier_model_version
        assert params[6] == "abc123"  # feature_hash_t15
        assert params[7] == "trading_claimable"  # queue_disposition default
        assert params[8:] == (None,) * 10  # decision funnel/exit metadata

    @pytest.mark.asyncio
    async def test_empty_candidates_no_engine_calls(self):
        """DAL returns empty list → batch exits early, no engine or insert calls."""
        engine = _StubEngine()
        worker, dal, metrics = _make_worker(engine=engine, candidates=[])

        await worker._process_batch()

        assert len(engine.calls) == 0
        # Only the fetch call, no inserts
        assert dal.core._execute_query_async.await_count == 1
        metrics.increment_frontier_predictions.assert_not_awaited()
        metrics.increment_prediction_errors.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_dal_fetch_raises_query_error(self):
        """DAL raises QueryError on fetch → frontier_batch metric, exception propagates to run loop."""
        worker, dal, metrics = _make_worker(
            candidates=QueryError("connection lost"),
        )

        # _process_batch records the metric then re-raises for backoff/CB
        with pytest.raises(QueryError):
            await worker._process_batch()

        metrics.increment_prediction_errors.assert_any_await("frontier_batch")
        metrics.increment_frontier_predictions.assert_not_awaited()


# ---------------------------------------------------------------------------
# Backoff & circuit breaker state machine
# ---------------------------------------------------------------------------


class TestBackoffAndCircuitBreaker:
    """Verify multi-iteration state progression of backoff and circuit breaker.

    Note: _process_batch() catches all exceptions internally and never re-raises.
    The run() loop's backoff/CB logic only fires when _process_batch itself raises,
    so we mock _process_batch to raise on specific iterations. The integration value
    is exercising the real run() code with real config attribute resolution and
    real _fail_streak state management.
    """

    @pytest.mark.asyncio
    async def test_success_resets_fail_streak(self):
        """Fail → succeed → fail: backoff after second failure is base, not escalated."""
        cfg = _StubConfig()
        cfg.PREDICTION_WORKER_BACKOFF_ENABLED = True

        worker, dal, mock_metrics = _make_worker(config=cfg, candidates=[])

        call_count = 0

        async def _batch_side_effect():
            nonlocal call_count
            call_count += 1
            if call_count in (1, 3):
                raise RuntimeError("transient failure")
            # Iteration 2: success (no exception)

        worker._process_batch = AsyncMock(side_effect=_batch_side_effect)

        sleeps: list[float] = []
        iteration_count = 0

        async def _capture_sleep(seconds):
            nonlocal iteration_count
            sleeps.append(seconds)
            iteration_count += 1
            # Each iteration: backoff sleep + interval sleep = 2 sleeps per fail
            # Success iteration: just interval sleep = 1 sleep
            # 3 iterations = fail(2) + success(1) + fail(2) = 5 sleeps
            if iteration_count >= 5:
                raise KeyboardInterrupt("stop")

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(asyncio, "sleep", _capture_sleep)
            with pytest.raises(KeyboardInterrupt):
                await worker.run()

        # Iteration 1: fail → streak=1 → backoff=60
        # Iteration 2: success → streak=0
        # Iteration 3: fail → streak=1 → backoff=60 (reset, NOT 120)
        assert worker._fail_streak == 1
        backoff_sleeps = [s for s in sleeps if s == 60]
        assert (
            len(backoff_sleeps) == 2
        )  # Both failures got base backoff (no escalation)

    @pytest.mark.asyncio
    async def test_consecutive_failures_escalate_backoff(self):
        """3 consecutive failures → backoff doubles: 60, 120, 240."""
        cfg = _StubConfig()
        cfg.PREDICTION_WORKER_BACKOFF_ENABLED = True

        worker, dal, mock_metrics = _make_worker(config=cfg, candidates=[])
        worker._process_batch = AsyncMock(
            side_effect=RuntimeError("persistent failure")
        )

        sleeps: list[float] = []
        iteration_count = 0

        async def _capture_sleep(seconds):
            nonlocal iteration_count
            sleeps.append(seconds)
            iteration_count += 1
            # 3 failures × 2 sleeps each (backoff + interval) = 6 sleeps
            if iteration_count >= 6:
                raise KeyboardInterrupt("stop")

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(asyncio, "sleep", _capture_sleep)
            with pytest.raises(KeyboardInterrupt):
                await worker.run()

        # Extract backoff sleeps (not the FRONTIER_WORKER_SLEEP_INTERVAL ones)
        backoff_sleeps = [s for s in sleeps if s != FRONTIER_WORKER_SLEEP_INTERVAL]
        assert backoff_sleeps == [60, 120, 240]
        assert worker._fail_streak == 3

    @pytest.mark.asyncio
    async def test_circuit_breaker_trips_at_threshold(self):
        """10 consecutive failures → SystemExit(1) raised."""
        cfg = _StubConfig()
        cfg.PREDICTION_WORKER_BACKOFF_ENABLED = False
        cfg.PREDICTION_WORKER_CB_ENABLED = True
        cfg.PREDICTION_WORKER_CB_FAIL_THRESHOLD = 10

        worker, dal, mock_metrics = _make_worker(config=cfg, candidates=[])
        worker._process_batch = AsyncMock(
            side_effect=RuntimeError("persistent failure")
        )

        sleeps_captured: list[float] = []

        async def _capture_sleep(seconds):
            sleeps_captured.append(seconds)

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(asyncio, "sleep", _capture_sleep)

            with pytest.raises(SystemExit) as exc_info:
                await worker.run()

        assert exc_info.value.code == 1
        assert worker._fail_streak >= 10

    @pytest.mark.asyncio
    async def test_backoff_and_cb_disabled_default_sleep(self):
        """Both disabled → consecutive failures sleep default 60s, never trip CB."""
        cfg = _StubConfig()
        cfg.PREDICTION_WORKER_BACKOFF_ENABLED = False
        cfg.PREDICTION_WORKER_CB_ENABLED = False

        worker, dal, mock_metrics = _make_worker(config=cfg, candidates=[])
        worker._process_batch = AsyncMock(
            side_effect=RuntimeError("persistent failure")
        )

        sleeps_captured: list[float] = []
        iteration_count = 0

        async def _capture_sleep(seconds):
            nonlocal iteration_count
            sleeps_captured.append(seconds)
            iteration_count += 1
            # 12 iterations × 2 sleeps each (default backoff + interval)
            if iteration_count >= 24:
                raise KeyboardInterrupt("stop")

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(asyncio, "sleep", _capture_sleep)

            with pytest.raises(KeyboardInterrupt):
                await worker.run()

        # All backoff sleeps should be 60 (default), no escalation
        backoff_sleeps = [s for s in sleeps_captured if s == 60]
        assert len(backoff_sleeps) >= 10

        # No SystemExit was raised — CB didn't trip
        assert worker._fail_streak >= 10


# ---------------------------------------------------------------------------
# Monolithic fallback
# ---------------------------------------------------------------------------


class TestMonolithicFallback:
    """Verify the generate_prediction() fallback when split API is absent."""

    @pytest.mark.asyncio
    async def test_monolithic_fallback_slices_frontier_fields(self):
        """Engine only has generate_prediction() → worker falls back, slices correctly."""
        mono_engine = _MonolithicOnlyEngine()

        mock_core = MagicMock()
        mock_core._execute_query_async = AsyncMock(
            side_effect=[
                [_candidate(pool_address="pool_mono")],
                {"pool_address": "pool_mono"},  # insert succeeds
            ]
        )
        dal = PredictionDataAccess(core=mock_core)
        mock_metrics = MagicMock()
        mock_metrics.increment_frontier_predictions = AsyncMock()
        mock_metrics.increment_prediction_errors = AsyncMock()
        mock_metrics.record_prediction_latency = AsyncMock()

        worker = FrontierPredictionWorker(
            prediction_dal=dal,
            prediction_engine=mono_engine,  # type: ignore[arg-type]
            config=_StubConfig(),  # type: ignore[arg-type]
            metrics=mock_metrics,
        )

        await worker._process_batch()

        # Insert should have been called
        assert mock_core._execute_query_async.await_count == 2

        # Verify the inserted params contain only frontier fields (no exit fields)
        insert_params = mock_core._execute_query_async.call_args_list[1][0][1]
        assert insert_params[0] == "pool_mono"  # pool_address
        assert insert_params[1] == "TokenMain111"  # main_token_address
        assert insert_params[2] == 0.72  # buy_probability (from monolithic)
        assert insert_params[3] == [0, 1]  # buy_prediction_set
        assert insert_params[4] == 3200.0  # entry_liquidity_usd
        assert insert_params[5] == "v0.9"  # frontier_model_version
        assert insert_params[6] == "mono_hash"  # feature_hash_t15

        mock_metrics.increment_frontier_predictions.assert_awaited_once()
