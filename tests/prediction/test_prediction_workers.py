# tests/prediction/test_prediction_workers.py
"""Unit tests for `helios.prediction.workers` (frontier + exit workers)."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, call, create_autospec, patch

import pytest

from helios.config import AppConfig
from helios.constants import (
    EXIT_WORKER_BATCH_SIZE,
    EXIT_WORKER_SLEEP_INTERVAL,
    FRONTIER_WORKER_BATCH_SIZE,
    FRONTIER_WORKER_SLEEP_INTERVAL,
    QUOTE_TOKEN_ADDRESSES_DEFAULT,
    USDC_MINT_ADDRESS,
)
from helios.database.exceptions import DBConnectionError, QueryError
from helios.database.prediction import (
    AUDIT_ONLY_QUEUE_DISPOSITION,
    PredictionDataAccess,
)
from helios.prediction.metrics import PredictionMetricsManager
from helios.prediction.prediction_engine import PredictionEngine, PredictionError
from helios.prediction.workers import ExitPredictionWorker, FrontierPredictionWorker


def _frontier_candidate(
    *, pool_address: str = "pool_1", created_time: object | None = None
) -> dict[str, object]:
    return {
        "pool_address": pool_address,
        "token1_address": "token1",
        "token2_address": USDC_MINT_ADDRESS,
        "created_time": (
            created_time
            if created_time is not None
            else int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp())
        ),
    }


def _exit_candidate(
    *, pool_address: str = "pool_1", created_time: object | None = None
) -> dict[str, object]:
    return {
        "pool_address": pool_address,
        "main_token_address": "token1",
        "created_time": (
            created_time
            if created_time is not None
            else int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp())
        ),
    }


@pytest.fixture
def config_with_quote_tokens(mock_app_config: AppConfig) -> AppConfig:
    mock_app_config.QUOTE_TOKEN_ADDRESSES = frozenset(QUOTE_TOKEN_ADDRESSES_DEFAULT)
    mock_app_config.WORKER_ID = "test_worker"
    mock_app_config.ENABLE_EXIT_MODEL_PREDICTIONS = True
    mock_app_config.PREDICTION_WORKER_BACKOFF_ENABLED = False
    mock_app_config.PREDICTION_WORKER_BACKOFF_BASE_SECONDS = 60
    mock_app_config.PREDICTION_WORKER_BACKOFF_CAP_SECONDS = 600
    mock_app_config.PREDICTION_WORKER_CB_ENABLED = False
    mock_app_config.PREDICTION_WORKER_CB_FAIL_THRESHOLD = 10
    return mock_app_config


@pytest.fixture
def prediction_dal() -> PredictionDataAccess:
    dal = create_autospec(PredictionDataAccess, instance=True, spec_set=True)
    dal.get_frontier_candidates = AsyncMock(return_value=[])
    dal.insert_frontier_prediction = AsyncMock(return_value=True)
    dal.get_exit_candidates = AsyncMock(return_value=[])
    dal.update_exit_prediction = AsyncMock(return_value=True)
    dal.get_exit_bucket_status = AsyncMock(return_value=None)
    dal.insert_complete_prediction = AsyncMock(return_value=True)
    return dal


@pytest.fixture
def engine() -> PredictionEngine:
    eng = create_autospec(PredictionEngine, instance=True, spec_set=True)
    eng.generate_frontier_prediction.return_value = {
        "buy_probability": 0.75,
        "buy_prediction_set": [1],
        "entry_liquidity_usd": 12500.0,
        "feature_hash_t15": "hash15",
        "frontier_model_version": "v1.0",
    }
    eng.generate_exit_prediction.return_value = {
        "exit_bucket": 2,
        "feature_hash_t30": "hash30",
        "exit_model_version": "v1.0",
    }
    eng.generate_prediction.return_value = {
        "pool_address": "pool_1",
        "main_token_address": "token1",
        "buy_probability": 0.75,
        "buy_prediction_set": [1],
        "entry_liquidity_usd": 12500.0,
        "feature_hash_t15": "hash15",
        "frontier_model_version": "v1.0",
        "exit_bucket": 2,
        "feature_hash_t30": "hash30",
        "exit_model_version": "v1.0",
    }
    return eng


@pytest.fixture
def metrics() -> PredictionMetricsManager:
    mgr = create_autospec(PredictionMetricsManager, instance=True, spec_set=True)
    mgr.increment_frontier_predictions = AsyncMock()
    mgr.increment_exit_predictions = AsyncMock()
    mgr.increment_prediction_errors = AsyncMock()
    mgr.record_prediction_latency = AsyncMock()
    return mgr


@pytest.fixture
def frontier_worker(
    prediction_dal: PredictionDataAccess,
    engine: PredictionEngine,
    config_with_quote_tokens: AppConfig,
    metrics: PredictionMetricsManager,
) -> FrontierPredictionWorker:
    return FrontierPredictionWorker(
        prediction_dal, engine, config_with_quote_tokens, metrics
    )


@pytest.fixture
def exit_worker(
    prediction_dal: PredictionDataAccess,
    engine: PredictionEngine,
    config_with_quote_tokens: AppConfig,
    metrics: PredictionMetricsManager,
) -> ExitPredictionWorker:
    return ExitPredictionWorker(
        prediction_dal, engine, config_with_quote_tokens, metrics
    )


@pytest.fixture
def inline_to_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _inline(fn, /, *args, **kwargs):  # type: ignore[no-untyped-def]
        return fn(*args, **kwargs)

    monkeypatch.setattr("helios.prediction.workers.asyncio.to_thread", _inline)


class TestFrontierGetResult:
    def test_get_frontier_result_uses_split_method_when_available(
        self, frontier_worker: FrontierPredictionWorker, engine: PredictionEngine
    ) -> None:
        """Prefers `generate_frontier_prediction`."""
        creation_ts = datetime(2024, 1, 1, tzinfo=timezone.utc)
        result = frontier_worker._get_frontier_result("p1", "token1", creation_ts)

        assert result["buy_probability"] == 0.75
        engine.generate_frontier_prediction.assert_called_once_with(
            "p1", "token1", creation_ts
        )
        engine.generate_prediction.assert_not_called()

    def test_get_frontier_result_falls_back_to_monolithic_and_slices_fields(
        self,
    ) -> None:
        """Falls back to `generate_prediction` and slices frontier-only fields."""
        engine = MagicMock()
        del engine.generate_frontier_prediction
        engine.generate_prediction.return_value = {
            "buy_probability": 0.5,
            "buy_prediction_set": [0],
            "feature_hash_t15": "h15",
            "frontier_model_version": "v1.0",
            "exit_bucket": 3,
        }
        worker = FrontierPredictionWorker(
            MagicMock(), engine, MagicMock(spec=AppConfig), MagicMock()
        )
        creation_ts = datetime(2024, 1, 1, tzinfo=timezone.utc)

        result = worker._get_frontier_result("p1", "token1", creation_ts)

        assert result == {
            "buy_probability": 0.5,
            "buy_prediction_set": [0],
            "entry_liquidity_usd": None,
            "feature_hash_t15": "h15",
            "frontier_model_version": "v1.0",
        }
        engine.generate_prediction.assert_called_once_with("p1", "token1", creation_ts)


class TestFrontierProcessBatch:
    @pytest.mark.asyncio
    async def test_no_candidates_returns_early(
        self,
        frontier_worker: FrontierPredictionWorker,
        prediction_dal: PredictionDataAccess,
    ) -> None:
        """Does nothing when candidate list is empty."""
        prediction_dal.get_frontier_candidates.return_value = []

        await frontier_worker._process_batch()

        prediction_dal.get_frontier_candidates.assert_awaited_once_with(
            limit=FRONTIER_WORKER_BATCH_SIZE
        )
        prediction_dal.insert_frontier_prediction.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_happy_path_inserts_prediction_sets_identifiers_and_records_latency(
        self,
        frontier_worker: FrontierPredictionWorker,
        prediction_dal: PredictionDataAccess,
        engine: PredictionEngine,
        metrics: PredictionMetricsManager,
        config_with_quote_tokens: AppConfig,
        inline_to_thread: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Generates frontier prediction, stores it, and updates metrics."""
        prediction_dal.get_frontier_candidates.return_value = [
            _frontier_candidate(pool_address="p1", created_time=1704067200),
        ]

        perf = iter([1.0, 1.1])
        monkeypatch.setattr(time, "perf_counter", lambda: next(perf))

        with patch(
            "helios.prediction.workers.determine_main_token", return_value="token1"
        ) as determine:
            await frontier_worker._process_batch()

        determine.assert_called_once_with(
            "token1", USDC_MINT_ADDRESS, config_with_quote_tokens.QUOTE_TOKEN_ADDRESSES
        )
        arg_creation_ts = engine.generate_frontier_prediction.call_args.args[2]
        assert isinstance(arg_creation_ts, datetime)
        assert arg_creation_ts.tzinfo == timezone.utc

        inserted = prediction_dal.insert_frontier_prediction.await_args.args[0]
        assert inserted["pool_address"] == "p1"
        assert inserted["main_token_address"] == "token1"
        assert inserted["buy_probability"] == 0.75

        metrics.increment_frontier_predictions.assert_awaited_once()
        (latency_ms,) = metrics.record_prediction_latency.await_args.args
        assert 95.0 <= float(latency_ms) <= 105.0

    @pytest.mark.asyncio
    async def test_created_time_datetime_is_passed_through(
        self,
        frontier_worker: FrontierPredictionWorker,
        prediction_dal: PredictionDataAccess,
        engine: PredictionEngine,
        inline_to_thread: None,
    ) -> None:
        """Datetime created_time is passed through unchanged (conversion is int/float only)."""
        created = datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        prediction_dal.get_frontier_candidates.return_value = [
            _frontier_candidate(pool_address="p1", created_time=created),
        ]

        with patch(
            "helios.prediction.workers.determine_main_token", return_value="token1"
        ):
            await frontier_worker._process_batch()

        assert engine.generate_frontier_prediction.call_args.args[2] is created

    @pytest.mark.asyncio
    async def test_missing_creation_time_increments_error_and_skips(
        self,
        frontier_worker: FrontierPredictionWorker,
        prediction_dal: PredictionDataAccess,
        engine: PredictionEngine,
        metrics: PredictionMetricsManager,
        inline_to_thread: None,
    ) -> None:
        """Missing created_time/creation_time is treated as a per-record error and skipped."""
        candidate = _frontier_candidate(pool_address="p1")
        candidate.pop("created_time", None)
        prediction_dal.get_frontier_candidates.return_value = [candidate]

        with patch(
            "helios.prediction.workers.determine_main_token", return_value="token1"
        ):
            await frontier_worker._process_batch()

        metrics.increment_prediction_errors.assert_awaited_once_with(
            "frontier_missing_creation_time"
        )
        engine.generate_frontier_prediction.assert_not_called()
        prediction_dal.insert_frontier_prediction.assert_not_awaited()
        metrics.record_prediction_latency.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_engine_returning_none_increments_processing_error_and_skips(
        self,
        frontier_worker: FrontierPredictionWorker,
        prediction_dal: PredictionDataAccess,
        engine: PredictionEngine,
        metrics: PredictionMetricsManager,
        inline_to_thread: None,
    ) -> None:
        """A None return from the engine is treated as a processing failure."""
        prediction_dal.get_frontier_candidates.return_value = [
            _frontier_candidate(pool_address="p1")
        ]
        engine.generate_frontier_prediction.return_value = None

        with patch(
            "helios.prediction.workers.determine_main_token", return_value="token1"
        ):
            await frontier_worker._process_batch()

        metrics.increment_prediction_errors.assert_awaited_once_with(
            "frontier_processing"
        )
        prediction_dal.insert_frontier_prediction.assert_not_awaited()
        metrics.record_prediction_latency.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_decision_funnel_no_buy_defaults_to_audit_only_queue(
        self,
        frontier_worker: FrontierPredictionWorker,
        prediction_dal: PredictionDataAccess,
        engine: PredictionEngine,
        config_with_quote_tokens: AppConfig,
        inline_to_thread: None,
    ) -> None:
        """Decision-funnel terminal no-buy rows are audit-only unless runner overrides."""
        config_with_quote_tokens.FRONTIER_RUNTIME_FAMILY = "decision_funnel_v1"
        prediction_dal.get_frontier_candidates.return_value = [
            _frontier_candidate(pool_address="p1")
        ]
        engine.generate_frontier_prediction.return_value = {
            "buy_probability": None,
            "buy_prediction_set": [0],
            "entry_liquidity_usd": 12500.0,
            "feature_hash_t15": "hash15",
            "frontier_model_version": "pumpswap_decision_funnel_v1.0.0",
        }

        with patch(
            "helios.prediction.workers.determine_main_token", return_value="token1"
        ):
            await frontier_worker._process_batch()

        inserted = prediction_dal.insert_frontier_prediction.await_args.args[0]
        assert inserted["queue_disposition"] == AUDIT_ONLY_QUEUE_DISPOSITION

    @pytest.mark.asyncio
    async def test_decision_funnel_prediction_error_records_retry_attempt(
        self,
        frontier_worker: FrontierPredictionWorker,
        prediction_dal: PredictionDataAccess,
        engine: PredictionEngine,
        config_with_quote_tokens: AppConfig,
        metrics: PredictionMetricsManager,
        inline_to_thread: None,
    ) -> None:
        """Retryable decision-funnel failures update retry state without outbox rows."""
        config_with_quote_tokens.FRONTIER_RUNTIME_FAMILY = "decision_funnel_v1"
        config_with_quote_tokens.PREDICTION_FUNNEL_RUNTIME_VERSION = (
            "pumpswap_decision_funnel_v1.0.0"
        )
        prediction_dal.get_frontier_candidates.return_value = [
            _frontier_candidate(pool_address="p1")
        ]
        engine.generate_frontier_prediction.side_effect = PredictionError(
            "sidecar unavailable"
        )

        with patch(
            "helios.prediction.workers.determine_main_token", return_value="token1"
        ):
            await frontier_worker._process_batch()

        prediction_dal.insert_frontier_prediction.assert_not_awaited()
        prediction_dal.record_prediction_funnel_attempt.assert_awaited_once_with(
            pool_address="p1",
            runtime_family="decision_funnel_v1",
            funnel_version="pumpswap_decision_funnel_v1.0.0",
            failure_code="PredictionError",
            failure_class="retryable_no_decision",
            retry_delay_seconds=180,
            max_attempts_before_alert=3,
        )
        metrics.increment_prediction_errors.assert_awaited_once_with(
            "frontier_processing"
        )

    @pytest.mark.asyncio
    async def test_decision_funnel_attempt_persistence_failure_fails_loudly(
        self,
        frontier_worker: FrontierPredictionWorker,
        prediction_dal: PredictionDataAccess,
        engine: PredictionEngine,
        config_with_quote_tokens: AppConfig,
        metrics: PredictionMetricsManager,
        inline_to_thread: None,
    ) -> None:
        """Retry-state persistence is primary safety state for decision_funnel_v1."""

        config_with_quote_tokens.FRONTIER_RUNTIME_FAMILY = "decision_funnel_v1"
        prediction_dal.get_frontier_candidates.return_value = [
            _frontier_candidate(pool_address="p1")
        ]
        engine.generate_frontier_prediction.side_effect = PredictionError(
            "sidecar unavailable"
        )
        prediction_dal.record_prediction_funnel_attempt.side_effect = RuntimeError(
            "attempt table down"
        )

        with patch(
            "helios.prediction.workers.determine_main_token", return_value="token1"
        ):
            with pytest.raises(RuntimeError, match="attempt table down"):
                await frontier_worker._process_batch()

        prediction_dal.insert_frontier_prediction.assert_not_awaited()
        prediction_dal.record_prediction_funnel_attempt.assert_awaited_once()
        metrics.increment_prediction_errors.assert_any_await("frontier_processing")
        metrics.increment_prediction_errors.assert_any_await("frontier_batch")

    @pytest.mark.asyncio
    async def test_per_pool_exception_increments_processing_error_and_continues(
        self,
        frontier_worker: FrontierPredictionWorker,
        prediction_dal: PredictionDataAccess,
        engine: PredictionEngine,
        metrics: PredictionMetricsManager,
        inline_to_thread: None,
    ) -> None:
        """Exceptions in one pool do not stop subsequent pools from being processed."""
        prediction_dal.get_frontier_candidates.return_value = [
            _frontier_candidate(pool_address="bad"),
            _frontier_candidate(pool_address="good"),
        ]

        with patch(
            "helios.prediction.workers.determine_main_token",
            side_effect=[RuntimeError("boom"), "token1"],
        ):
            await frontier_worker._process_batch()

        assert metrics.increment_prediction_errors.await_count == 1
        metrics.increment_prediction_errors.assert_any_await("frontier_processing")
        assert prediction_dal.insert_frontier_prediction.await_count == 1
        assert (
            prediction_dal.insert_frontier_prediction.await_args.args[0]["pool_address"]
            == "good"
        )
        metrics.increment_frontier_predictions.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_per_pool_logger_failure_does_not_stop_following_pool(
        self,
        frontier_worker: FrontierPredictionWorker,
        prediction_dal: PredictionDataAccess,
        metrics: PredictionMetricsManager,
        inline_to_thread: None,
    ) -> None:
        """Broken per-pool error logging does not abort later candidates."""
        prediction_dal.get_frontier_candidates.return_value = [
            _frontier_candidate(pool_address="bad"),
            _frontier_candidate(pool_address="good"),
        ]
        frontier_worker.logger = MagicMock()
        frontier_worker.logger.error.side_effect = RuntimeError("logger down")

        with patch(
            "helios.prediction.workers.determine_main_token",
            side_effect=[RuntimeError("boom"), "token1"],
        ):
            await frontier_worker._process_batch()

        metrics.increment_prediction_errors.assert_awaited_once_with(
            "frontier_processing"
        )
        prediction_dal.insert_frontier_prediction.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_batch_exception_increments_frontier_batch(
        self,
        frontier_worker: FrontierPredictionWorker,
        prediction_dal: PredictionDataAccess,
        metrics: PredictionMetricsManager,
    ) -> None:
        """Top-level failures are counted as `frontier_batch` errors and re-raised."""
        prediction_dal.get_frontier_candidates.side_effect = RuntimeError("db down")

        with pytest.raises(RuntimeError):
            await frontier_worker._process_batch()

        metrics.increment_prediction_errors.assert_awaited_once_with("frontier_batch")

    @pytest.mark.asyncio
    async def test_batch_exception_logger_failure_is_best_effort(
        self,
        frontier_worker: FrontierPredictionWorker,
        prediction_dal: PredictionDataAccess,
        metrics: PredictionMetricsManager,
    ) -> None:
        """Broken batch-error logging does not prevent frontier_batch accounting."""
        prediction_dal.get_frontier_candidates.side_effect = RuntimeError("db down")
        frontier_worker.logger = MagicMock()
        frontier_worker.logger.error.side_effect = RuntimeError("logger down")

        with pytest.raises(RuntimeError, match="db down"):
            await frontier_worker._process_batch()

        metrics.increment_prediction_errors.assert_awaited_once_with("frontier_batch")

    @pytest.mark.asyncio
    async def test_batch_exception_metric_failure_is_best_effort(
        self,
        frontier_worker: FrontierPredictionWorker,
        prediction_dal: PredictionDataAccess,
        metrics: PredictionMetricsManager,
    ) -> None:
        """Metric failures on batch errors are best-effort; original exception re-raised."""
        prediction_dal.get_frontier_candidates.side_effect = RuntimeError("db down")
        metrics.increment_prediction_errors = AsyncMock(
            side_effect=RuntimeError("metric down")
        )

        with pytest.raises(RuntimeError, match="db down"):
            await frontier_worker._process_batch()

        metrics.increment_prediction_errors.assert_awaited_once_with("frontier_batch")

    @pytest.mark.asyncio
    async def test_metric_failure_on_bad_pool_does_not_stop_following_pool(
        self,
        frontier_worker: FrontierPredictionWorker,
        prediction_dal: PredictionDataAccess,
        engine: PredictionEngine,
        metrics: PredictionMetricsManager,
        inline_to_thread: None,
    ) -> None:
        """Per-pool metric failures do not abort later candidates in the batch."""
        prediction_dal.get_frontier_candidates.return_value = [
            _frontier_candidate(pool_address="bad"),
            _frontier_candidate(pool_address="good"),
        ]
        metrics.increment_prediction_errors = AsyncMock(
            side_effect=RuntimeError("metric down")
        )

        with patch(
            "helios.prediction.workers.determine_main_token",
            side_effect=[RuntimeError("boom"), "token1"],
        ):
            await frontier_worker._process_batch()

        assert prediction_dal.insert_frontier_prediction.await_count == 1
        assert (
            prediction_dal.insert_frontier_prediction.await_args.args[0]["pool_address"]
            == "good"
        )
        engine.generate_frontier_prediction.assert_called_once()


class TestFrontierRunLoop:
    @pytest.mark.asyncio
    async def test_success_resets_fail_streak_and_sleeps_interval(
        self, frontier_worker: FrontierPredictionWorker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A successful iteration resets fail streak and then sleeps."""
        frontier_worker._fail_streak = 3
        frontier_worker._process_batch = AsyncMock(return_value=None)  # type: ignore[method-assign]

        sleep = AsyncMock(side_effect=asyncio.CancelledError)
        monkeypatch.setattr("helios.prediction.workers.asyncio.sleep", sleep)

        with pytest.raises(asyncio.CancelledError):
            await frontier_worker.run()

        assert frontier_worker._fail_streak == 0
        frontier_worker._process_batch.assert_awaited_once()
        sleep.assert_awaited_once_with(FRONTIER_WORKER_SLEEP_INTERVAL)

    @pytest.mark.asyncio
    async def test_backoff_enabled_exponential_then_cancelled(
        self,
        frontier_worker: FrontierPredictionWorker,
        config_with_quote_tokens: AppConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """When enabled, backoff grows exponentially per failure streak (capped)."""
        config_with_quote_tokens.PREDICTION_WORKER_BACKOFF_ENABLED = True
        config_with_quote_tokens.PREDICTION_WORKER_BACKOFF_BASE_SECONDS = 5
        config_with_quote_tokens.PREDICTION_WORKER_BACKOFF_CAP_SECONDS = 20

        frontier_worker._process_batch = AsyncMock(  # type: ignore[method-assign]
            side_effect=[RuntimeError("a"), RuntimeError("b"), asyncio.CancelledError]
        )

        sleep = AsyncMock(return_value=None)
        monkeypatch.setattr("helios.prediction.workers.asyncio.sleep", sleep)

        with pytest.raises(asyncio.CancelledError):
            await frontier_worker.run()

        assert sleep.await_args_list[:4] == [
            call(5),
            call(FRONTIER_WORKER_SLEEP_INTERVAL),
            call(10),
            call(FRONTIER_WORKER_SLEEP_INTERVAL),
        ]

    @pytest.mark.asyncio
    async def test_logger_failures_do_not_break_frontier_backoff_flow(
        self, frontier_worker: FrontierPredictionWorker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Broken logger calls do not override frontier backoff and cadence sleeps."""
        frontier_worker._process_batch = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
        frontier_worker.logger = MagicMock()
        frontier_worker.logger.critical.side_effect = RuntimeError("logger down")
        frontier_worker.logger.warning.side_effect = RuntimeError("logger down")

        sleep = AsyncMock(side_effect=[None, asyncio.CancelledError()])
        monkeypatch.setattr("helios.prediction.workers.asyncio.sleep", sleep)

        with pytest.raises(asyncio.CancelledError):
            await frontier_worker.run()

        assert frontier_worker._fail_streak == 1
        assert sleep.await_args_list == [
            call(60),
            call(FRONTIER_WORKER_SLEEP_INTERVAL),
        ]

    @pytest.mark.asyncio
    async def test_circuit_breaker_exits_without_sleep(
        self,
        frontier_worker: FrontierPredictionWorker,
        config_with_quote_tokens: AppConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """When circuit breaker threshold is met, exits for supervisor restart."""
        config_with_quote_tokens.PREDICTION_WORKER_CB_ENABLED = True
        config_with_quote_tokens.PREDICTION_WORKER_CB_FAIL_THRESHOLD = 1
        frontier_worker._process_batch = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]

        sleep = AsyncMock(return_value=None)
        monkeypatch.setattr("helios.prediction.workers.asyncio.sleep", sleep)

        with pytest.raises(SystemExit) as exc:
            await frontier_worker.run()

        assert exc.value.code == 1
        sleep.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_circuit_breaker_exit_survives_frontier_logger_failures(
        self,
        frontier_worker: FrontierPredictionWorker,
        config_with_quote_tokens: AppConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Broken critical logging does not prevent the supervisor-restart exit."""
        config_with_quote_tokens.PREDICTION_WORKER_CB_ENABLED = True
        config_with_quote_tokens.PREDICTION_WORKER_CB_FAIL_THRESHOLD = 1
        frontier_worker._process_batch = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
        frontier_worker.logger = MagicMock()
        frontier_worker.logger.critical.side_effect = RuntimeError("logger down")

        sleep = AsyncMock(return_value=None)
        monkeypatch.setattr("helios.prediction.workers.asyncio.sleep", sleep)

        with pytest.raises(SystemExit) as exc:
            await frontier_worker.run()

        assert exc.value.code == 1
        sleep.assert_not_awaited()


class TestExitGetResult:
    def test_get_exit_result_uses_split_method_when_available(
        self, exit_worker: ExitPredictionWorker, engine: PredictionEngine
    ) -> None:
        """Prefers `generate_exit_prediction`."""
        creation_ts = datetime(2024, 1, 1, tzinfo=timezone.utc)
        result = exit_worker._get_exit_result("p1", "token1", creation_ts)

        assert result["exit_bucket"] == 2
        engine.generate_exit_prediction.assert_called_once_with(
            "p1", "token1", creation_ts
        )
        engine.generate_prediction.assert_not_called()

    def test_get_exit_result_falls_back_to_monolithic_and_casts_bucket_to_int(
        self,
    ) -> None:
        """Falls back to `generate_prediction` and slices exit-only fields."""
        engine = MagicMock()
        del engine.generate_exit_prediction
        engine.generate_prediction.return_value = {
            "exit_bucket": "3",
            "feature_hash_t30": "h30",
            "exit_model_version": "v1.0",
        }
        worker = ExitPredictionWorker(
            MagicMock(), engine, MagicMock(spec=AppConfig), MagicMock()
        )
        creation_ts = datetime(2024, 1, 1, tzinfo=timezone.utc)

        result = worker._get_exit_result("p1", "token1", creation_ts)

        assert result == {
            "exit_bucket": 3,
            "feature_hash_t30": "h30",
            "exit_model_version": "v1.0",
        }
        engine.generate_prediction.assert_called_once_with("p1", "token1", creation_ts)


class TestExitProcessBatch:
    @pytest.mark.asyncio
    async def test_no_candidates_returns_early(
        self, exit_worker: ExitPredictionWorker, prediction_dal: PredictionDataAccess
    ) -> None:
        """Does nothing when candidate list is empty."""
        prediction_dal.get_exit_candidates.return_value = []

        await exit_worker._process_batch()

        prediction_dal.get_exit_candidates.assert_awaited_once_with(
            limit=EXIT_WORKER_BATCH_SIZE
        )
        prediction_dal.update_exit_prediction.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_happy_path_updates_and_records_latency(
        self,
        exit_worker: ExitPredictionWorker,
        prediction_dal: PredictionDataAccess,
        engine: PredictionEngine,
        metrics: PredictionMetricsManager,
        inline_to_thread: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Generates exit prediction, updates DB, and records latency."""
        prediction_dal.get_exit_candidates.return_value = [
            _exit_candidate(pool_address="p1", created_time=1704067200)
        ]
        prediction_dal.update_exit_prediction.return_value = True

        perf = iter([10.0, 10.2])
        monkeypatch.setattr(time, "perf_counter", lambda: next(perf))

        await exit_worker._process_batch()

        arg_creation_ts = engine.generate_exit_prediction.call_args.args[2]
        assert isinstance(arg_creation_ts, datetime)
        assert arg_creation_ts.tzinfo == timezone.utc

        prediction_dal.update_exit_prediction.assert_awaited_once_with(
            "p1", 2, "v1.0", "hash30"
        )
        metrics.increment_exit_predictions.assert_awaited_once()
        (latency_ms,) = metrics.record_prediction_latency.await_args.args
        assert 190.0 <= float(latency_ms) <= 210.0

    @pytest.mark.asyncio
    async def test_created_time_datetime_is_passed_through(
        self,
        exit_worker: ExitPredictionWorker,
        prediction_dal: PredictionDataAccess,
        engine: PredictionEngine,
        inline_to_thread: None,
    ) -> None:
        """Datetime created_time is passed through unchanged (conversion is int/float only)."""
        created = datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        prediction_dal.get_exit_candidates.return_value = [
            _exit_candidate(pool_address="p1", created_time=created)
        ]

        await exit_worker._process_batch()

        assert engine.generate_exit_prediction.call_args.args[2] is created

    @pytest.mark.asyncio
    async def test_missing_creation_time_increments_error_and_skips(
        self,
        exit_worker: ExitPredictionWorker,
        prediction_dal: PredictionDataAccess,
        engine: PredictionEngine,
        metrics: PredictionMetricsManager,
        inline_to_thread: None,
    ) -> None:
        """Missing created_time/creation_time is treated as a per-record error and skipped."""
        candidate = _exit_candidate(pool_address="p1")
        candidate.pop("created_time", None)
        prediction_dal.get_exit_candidates.return_value = [candidate]

        await exit_worker._process_batch()

        metrics.increment_prediction_errors.assert_awaited_once_with(
            "exit_missing_creation_time"
        )
        engine.generate_exit_prediction.assert_not_called()
        prediction_dal.update_exit_prediction.assert_not_awaited()
        metrics.record_prediction_latency.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_update_false_heals_by_inserting_complete_prediction(
        self,
        exit_worker: ExitPredictionWorker,
        prediction_dal: PredictionDataAccess,
        engine: PredictionEngine,
        metrics: PredictionMetricsManager,
        inline_to_thread: None,
    ) -> None:
        """When update returns false, heals by inserting a complete prediction."""
        prediction_dal.get_exit_candidates.return_value = [
            _exit_candidate(pool_address="p1", created_time=1704067200)
        ]
        prediction_dal.update_exit_prediction.return_value = False

        await exit_worker._process_batch()

        engine.generate_prediction.assert_called_once()
        prediction_dal.insert_complete_prediction.assert_awaited_once_with(
            engine.generate_prediction.return_value
        )
        metrics.increment_exit_predictions.assert_awaited_once()
        metrics.record_prediction_latency.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_update_false_skips_heal_when_exit_bucket_already_set(
        self,
        exit_worker: ExitPredictionWorker,
        prediction_dal: PredictionDataAccess,
        engine: PredictionEngine,
        metrics: PredictionMetricsManager,
        inline_to_thread: None,
    ) -> None:
        """If an exit bucket is already present, counts as success and avoids healing."""
        prediction_dal.get_exit_candidates.return_value = [
            _exit_candidate(pool_address="p1", created_time=1704067200)
        ]
        prediction_dal.update_exit_prediction.return_value = False
        prediction_dal.get_exit_bucket_status.return_value = {"exit_bucket": 1}

        await exit_worker._process_batch()

        prediction_dal.get_exit_bucket_status.assert_awaited_once_with("p1")
        metrics.increment_exit_predictions.assert_awaited_once()
        engine.generate_prediction.assert_not_called()
        prediction_dal.insert_complete_prediction.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_per_record_prediction_error_increments_prediction_failure(
        self,
        exit_worker: ExitPredictionWorker,
        prediction_dal: PredictionDataAccess,
        engine: PredictionEngine,
        metrics: PredictionMetricsManager,
        inline_to_thread: None,
    ) -> None:
        """PredictionEngine/QueryError failures are counted as prediction_failure."""
        prediction_dal.get_exit_candidates.return_value = [
            _exit_candidate(pool_address="p1")
        ]
        engine.generate_exit_prediction.side_effect = PredictionError("boom")

        await exit_worker._process_batch()

        metrics.increment_prediction_errors.assert_awaited_once_with(
            error_type="prediction_failure"
        )
        prediction_dal.update_exit_prediction.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_per_record_unexpected_exception_increments_unexpected(
        self,
        exit_worker: ExitPredictionWorker,
        prediction_dal: PredictionDataAccess,
        metrics: PredictionMetricsManager,
        inline_to_thread: None,
    ) -> None:
        """Unexpected per-record errors are counted as `unexpected`."""
        prediction_dal.get_exit_candidates.return_value = [
            _exit_candidate(pool_address="p1")
        ]
        prediction_dal.update_exit_prediction.side_effect = RuntimeError("boom")

        await exit_worker._process_batch()

        metrics.increment_prediction_errors.assert_awaited_once_with(
            error_type="unexpected"
        )

    @pytest.mark.asyncio
    async def test_fetch_db_connection_error_increments_db_fetch(
        self,
        exit_worker: ExitPredictionWorker,
        prediction_dal: PredictionDataAccess,
        metrics: PredictionMetricsManager,
    ) -> None:
        """DB errors fetching candidates are categorized as db_fetch and re-raised."""
        prediction_dal.get_exit_candidates.side_effect = DBConnectionError("down")

        with pytest.raises(DBConnectionError):
            await exit_worker._process_batch()

        metrics.increment_prediction_errors.assert_awaited_once_with(
            error_type="db_fetch"
        )

    @pytest.mark.asyncio
    async def test_fetch_query_error_increments_db_fetch(
        self,
        exit_worker: ExitPredictionWorker,
        prediction_dal: PredictionDataAccess,
        metrics: PredictionMetricsManager,
    ) -> None:
        """Query errors fetching candidates are categorized as db_fetch and re-raised."""
        prediction_dal.get_exit_candidates.side_effect = QueryError("boom")

        with pytest.raises(QueryError):
            await exit_worker._process_batch()

        metrics.increment_prediction_errors.assert_awaited_once_with(
            error_type="db_fetch"
        )

    @pytest.mark.asyncio
    async def test_fetch_unexpected_exception_increments_db_fetch(
        self,
        exit_worker: ExitPredictionWorker,
        prediction_dal: PredictionDataAccess,
        metrics: PredictionMetricsManager,
    ) -> None:
        """Unexpected fetch errors are categorized as db_fetch and re-raised."""
        prediction_dal.get_exit_candidates.side_effect = ValueError("boom")

        with pytest.raises(ValueError):
            await exit_worker._process_batch()

        metrics.increment_prediction_errors.assert_awaited_once_with(
            error_type="db_fetch"
        )

    @pytest.mark.asyncio
    async def test_fetch_metric_failure_is_best_effort(
        self,
        exit_worker: ExitPredictionWorker,
        prediction_dal: PredictionDataAccess,
        metrics: PredictionMetricsManager,
    ) -> None:
        """Metric failures on fetch errors are best-effort; original exception re-raised."""
        prediction_dal.get_exit_candidates.side_effect = ValueError("boom")
        metrics.increment_prediction_errors = AsyncMock(
            side_effect=RuntimeError("metric down")
        )

        with pytest.raises(ValueError, match="boom"):
            await exit_worker._process_batch()

        metrics.increment_prediction_errors.assert_awaited_once_with(
            error_type="db_fetch"
        )

    @pytest.mark.asyncio
    async def test_missing_creation_time_logger_failure_still_skips_and_continues(
        self,
        exit_worker: ExitPredictionWorker,
        prediction_dal: PredictionDataAccess,
        metrics: PredictionMetricsManager,
        inline_to_thread: None,
    ) -> None:
        """Broken logger calls do not block the missing-creation-time skip path."""
        bad = _exit_candidate(pool_address="bad")
        bad.pop("created_time", None)
        good = _exit_candidate(pool_address="good", created_time=1704067200)
        prediction_dal.get_exit_candidates.return_value = [bad, good]
        exit_worker.logger = MagicMock()
        exit_worker.logger.error.side_effect = RuntimeError("logger down")

        await exit_worker._process_batch()

        assert metrics.increment_prediction_errors.await_args_list[0] == call(
            "exit_missing_creation_time"
        )
        prediction_dal.update_exit_prediction.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_heal_warning_logger_failure_still_inserts_complete_prediction(
        self,
        exit_worker: ExitPredictionWorker,
        prediction_dal: PredictionDataAccess,
        engine: PredictionEngine,
        metrics: PredictionMetricsManager,
        inline_to_thread: None,
    ) -> None:
        """Broken warning logging does not prevent the self-healing insert path."""
        prediction_dal.get_exit_candidates.return_value = [
            _exit_candidate(pool_address="p1", created_time=1704067200)
        ]
        prediction_dal.update_exit_prediction.return_value = False
        prediction_dal.get_exit_bucket_status.return_value = None
        exit_worker.logger = MagicMock()
        exit_worker.logger.warning.side_effect = RuntimeError("logger down")

        await exit_worker._process_batch()

        engine.generate_prediction.assert_called_once()
        prediction_dal.insert_complete_prediction.assert_awaited_once()
        metrics.increment_exit_predictions.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_success_metric_failure_is_best_effort(
        self,
        exit_worker: ExitPredictionWorker,
        prediction_dal: PredictionDataAccess,
        metrics: PredictionMetricsManager,
        inline_to_thread: None,
    ) -> None:
        """Successful exit processing still completes when success metrics are down."""
        prediction_dal.get_exit_candidates.return_value = [
            _exit_candidate(pool_address="p1", created_time=1704067200)
        ]
        prediction_dal.update_exit_prediction.return_value = True
        metrics.increment_exit_predictions = AsyncMock(
            side_effect=RuntimeError("metric down")
        )

        await exit_worker._process_batch()

        prediction_dal.update_exit_prediction.assert_awaited_once()
        metrics.increment_exit_predictions.assert_awaited_once()
        metrics.record_prediction_latency.assert_awaited_once()


class TestExitRunLoop:
    @pytest.mark.asyncio
    async def test_run_raises_when_exit_predictions_disabled(
        self, exit_worker: ExitPredictionWorker, config_with_quote_tokens: AppConfig
    ) -> None:
        """Exit worker refuses to run when legacy exit predictions are disabled."""
        config_with_quote_tokens.ENABLE_EXIT_MODEL_PREDICTIONS = False

        with pytest.raises(
            RuntimeError,
            match="ExitPredictionWorker should not run when exit-model predictions are disabled",
        ):
            await exit_worker.run()

    @pytest.mark.asyncio
    async def test_success_resets_fail_streak_and_sleeps_interval(
        self, exit_worker: ExitPredictionWorker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A successful iteration resets fail streak and then sleeps."""
        exit_worker._fail_streak = 2
        exit_worker._process_batch = AsyncMock(return_value=None)  # type: ignore[method-assign]

        sleep = AsyncMock(side_effect=asyncio.CancelledError)
        monkeypatch.setattr("helios.prediction.workers.asyncio.sleep", sleep)

        with pytest.raises(asyncio.CancelledError):
            await exit_worker.run()

        assert exit_worker._fail_streak == 0
        exit_worker._process_batch.assert_awaited_once()
        sleep.assert_awaited_once_with(EXIT_WORKER_SLEEP_INTERVAL)

    @pytest.mark.asyncio
    async def test_logger_failures_do_not_break_exit_backoff_flow(
        self, exit_worker: ExitPredictionWorker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Broken logger calls do not override exit-worker backoff and cadence sleeps."""
        exit_worker._process_batch = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
        exit_worker.logger = MagicMock()
        exit_worker.logger.critical.side_effect = RuntimeError("logger down")
        exit_worker.logger.warning.side_effect = RuntimeError("logger down")

        sleep = AsyncMock(side_effect=[None, asyncio.CancelledError()])
        monkeypatch.setattr("helios.prediction.workers.asyncio.sleep", sleep)

        with pytest.raises(asyncio.CancelledError):
            await exit_worker.run()

        assert exit_worker._fail_streak == 1
        assert sleep.await_args_list == [
            call(60),
            call(EXIT_WORKER_SLEEP_INTERVAL),
        ]

    @pytest.mark.asyncio
    async def test_circuit_breaker_exits_without_sleep(
        self,
        exit_worker: ExitPredictionWorker,
        config_with_quote_tokens: AppConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """When circuit breaker threshold is met, exits for supervisor restart."""
        config_with_quote_tokens.PREDICTION_WORKER_CB_ENABLED = True
        config_with_quote_tokens.PREDICTION_WORKER_CB_FAIL_THRESHOLD = 1
        exit_worker._process_batch = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]

        sleep = AsyncMock(return_value=None)
        monkeypatch.setattr("helios.prediction.workers.asyncio.sleep", sleep)

        with pytest.raises(SystemExit) as exc:
            await exit_worker.run()

        assert exc.value.code == 1
        sleep.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_circuit_breaker_exit_survives_exit_logger_failures(
        self,
        exit_worker: ExitPredictionWorker,
        config_with_quote_tokens: AppConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Broken critical logging does not prevent the exit worker from fast-failing."""
        config_with_quote_tokens.PREDICTION_WORKER_CB_ENABLED = True
        config_with_quote_tokens.PREDICTION_WORKER_CB_FAIL_THRESHOLD = 1
        exit_worker._process_batch = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
        exit_worker.logger = MagicMock()
        exit_worker.logger.critical.side_effect = RuntimeError("logger down")

        sleep = AsyncMock(return_value=None)
        monkeypatch.setattr("helios.prediction.workers.asyncio.sleep", sleep)

        with pytest.raises(SystemExit) as exc:
            await exit_worker.run()

        assert exc.value.code == 1
        sleep.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_backoff_enabled_exponential_then_cancelled(
        self,
        exit_worker: ExitPredictionWorker,
        config_with_quote_tokens: AppConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """When enabled, backoff grows exponentially per failure streak (capped)."""
        config_with_quote_tokens.PREDICTION_WORKER_BACKOFF_ENABLED = True
        config_with_quote_tokens.PREDICTION_WORKER_BACKOFF_BASE_SECONDS = 5
        config_with_quote_tokens.PREDICTION_WORKER_BACKOFF_CAP_SECONDS = 20

        exit_worker._process_batch = AsyncMock(  # type: ignore[method-assign]
            side_effect=[RuntimeError("a"), RuntimeError("b"), asyncio.CancelledError]
        )

        sleep = AsyncMock(return_value=None)
        monkeypatch.setattr("helios.prediction.workers.asyncio.sleep", sleep)

        with pytest.raises(asyncio.CancelledError):
            await exit_worker.run()

        assert sleep.await_args_list[:4] == [
            call(5),
            call(EXIT_WORKER_SLEEP_INTERVAL),
            call(10),
            call(EXIT_WORKER_SLEEP_INTERVAL),
        ]
