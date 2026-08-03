"""
Tests for observability isolation in the validation harness layer.

Proves that logger failures cannot escape and disrupt primary evaluation
paths in prediction_runner, trading_evaluator, and harness.

Key assertions:
- Same-family: logger.info failure after successful persist/counter does NOT
  fall through to except handler and inflate error/rejection counts.
- Except-handler: logger.error in except block cannot re-raise and kill the loop.
- Orchestrator: logger failure during phase banners cannot crash harness.run().
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch, create_autospec

import pytest

from helios.constants import USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS
from helios.database.core import DbCore
from helios.validation.prediction_runner import PredictionRunner
from helios.validation.trading_evaluator import TradingEvaluator
from helios.validation.harness import PoolInput, ValidationHarness
from helios.validation.report import EnhancedValidationResult, PhaseValidation


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _BrokenLogger:
    """Logger substitute that raises on every call."""

    def _raise(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("logger on fire")

    debug = info = warning = error = critical = _raise


@dataclass(frozen=True)
class _FakeBuyDecision:
    should_buy: bool
    reason: str
    trade_size_usd: Decimal


# ---------------------------------------------------------------------------
# PredictionRunner isolation
# ---------------------------------------------------------------------------


class TestPredictionRunnerObservabilityIsolation:
    """Logger failures inside run_for_pools must never alter counters or escape."""

    @pytest.fixture
    def runner_factory(self, mock_app_config: MagicMock):
        def _make(
            *, enable_exit_predictions: bool = False
        ) -> tuple[PredictionRunner, AsyncMock, AsyncMock, MagicMock]:
            mock_app_config.QUOTE_TOKEN_ADDRESSES = [
                USDC_MINT_ADDRESS,
                WSOL_MINT_ADDRESS,
            ]
            mock_app_config.ENABLE_EXIT_MODEL_PREDICTIONS = enable_exit_predictions

            core = create_autospec(DbCore, instance=True, spec_set=True)
            core._execute_query_async = AsyncMock()

            dal = AsyncMock()
            dal.insert_frontier_prediction = AsyncMock(return_value=None)
            dal.insert_complete_prediction = AsyncMock(return_value=None)
            dal.update_exit_prediction = AsyncMock(return_value=True)

            engine = MagicMock()
            engine.generate_prediction = MagicMock(return_value=None)
            engine.generate_frontier_prediction = MagicMock(return_value=None)
            engine.generate_exit_prediction = MagicMock(return_value=None)

            with (
                patch(
                    "helios.validation.prediction_runner.PredictionDataAccess",
                    autospec=True,
                ) as dal_cls,
                patch(
                    "helios.validation.prediction_runner.PredictionEngine",
                    autospec=True,
                ) as engine_cls,
            ):
                dal_cls.return_value = dal
                engine_cls.return_value = engine
                runner = PredictionRunner(core, mock_app_config)

            return runner, core, dal, engine

        return _make

    @pytest.mark.asyncio
    async def test_frontier_persist_logger_failure_does_not_increment_errors(
        self, runner_factory
    ):
        """Same-family: logger.info after frontier persist + generated += 1
        must not fall through to except handler and increment errors."""
        runner, core, dal, engine = runner_factory()
        created = datetime(2025, 1, 1, tzinfo=timezone.utc)
        pool_row = {
            "pool_address": "PoolA",
            "token1_address": "T1",
            "token2_address": "T2",
            "created_time": created,
        }
        core._execute_query_async = AsyncMock(side_effect=[pool_row, None])
        engine.generate_frontier_prediction.return_value = {
            "buy_probability": 0.8,
            "buy_prediction_set": [1],
            "entry_liquidity_usd": 5000.0,
            "feature_hash_t15": "h15",
            "frontier_model_version": "v1",
        }

        runner.logger = _BrokenLogger()

        with patch(
            "helios.validation.prediction_runner.determine_main_token",
            return_value="MainToken",
        ):
            result = await runner.run_for_pools(["PoolA"])

        assert result["generated"] == 1
        assert result["errors"] == 0
        dal.insert_frontier_prediction.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_legacy_persist_logger_failure_does_not_increment_errors(
        self, runner_factory
    ):
        """Same-family: logger.info after legacy persist + generated += 1
        must not fall through to except handler."""
        runner, core, dal, engine = runner_factory(enable_exit_predictions=True)
        created = datetime(2025, 1, 1, tzinfo=timezone.utc)
        pool_row = {
            "pool_address": "PoolA",
            "token1_address": "T1",
            "token2_address": "T2",
            "created_time": created,
        }
        core._execute_query_async = AsyncMock(side_effect=[pool_row, None])
        engine.generate_prediction.return_value = {
            "buy_probability": 0.7,
            "exit_bucket": 3,
            "pool_address": "PoolA",
            "main_token_address": "MainToken",
        }

        runner.logger = _BrokenLogger()

        with patch(
            "helios.validation.prediction_runner.determine_main_token",
            return_value="MainToken",
        ):
            result = await runner.run_for_pools(["PoolA"])

        assert result["generated"] == 1
        assert result["errors"] == 0
        dal.insert_complete_prediction.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_exit_enrichment_logger_failure_does_not_increment_errors(
        self, runner_factory
    ):
        """Same-family: logger.info after exit enrichment + generated += 1
        must not fall through."""
        runner, core, dal, engine = runner_factory(enable_exit_predictions=True)
        created = datetime(2025, 1, 1, tzinfo=timezone.utc)
        pool_row = {
            "pool_address": "PoolA",
            "token1_address": "T1",
            "token2_address": "T2",
            "created_time": created,
        }
        core._execute_query_async = AsyncMock(
            side_effect=[pool_row, {"pool_address": "PoolA", "exit_bucket": None}]
        )
        engine.generate_exit_prediction.return_value = {
            "exit_bucket": 3,
            "exit_model_version": "v1",
            "feature_hash_t30": "h30",
        }
        dal.update_exit_prediction.return_value = True

        runner.logger = _BrokenLogger()

        with patch(
            "helios.validation.prediction_runner.determine_main_token",
            return_value="MainToken",
        ):
            result = await runner.run_for_pools(["PoolA"])

        assert result["generated"] == 1
        assert result["errors"] == 0
        dal.update_exit_prediction.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_except_handler_logger_failure_does_not_escape_loop(
        self, runner_factory
    ):
        """Logger.error in except handler must not re-raise and kill the loop."""
        runner, core, dal, engine = runner_factory()
        created = datetime(2025, 1, 1, tzinfo=timezone.utc)
        pool_row = {
            "pool_address": "PoolA",
            "token1_address": "T1",
            "token2_address": "T2",
            "created_time": created,
        }
        # First pool: business logic raises
        core._execute_query_async = AsyncMock(side_effect=[pool_row, None])
        engine.generate_frontier_prediction.side_effect = ValueError("engine boom")

        runner.logger = _BrokenLogger()

        with patch(
            "helios.validation.prediction_runner.determine_main_token",
            return_value="MainToken",
        ):
            result = await runner.run_for_pools(["PoolA"])

        # Error was counted, loop did not crash
        assert result["errors"] == 1
        assert result["generated"] == 0

    @pytest.mark.asyncio
    async def test_pool_not_found_logger_failure_still_increments_skipped(
        self, runner_factory
    ):
        """Logger.warning for missing pool must not divert count to errors."""
        runner, core, dal, engine = runner_factory()
        core._execute_query_async = AsyncMock(return_value=None)

        runner.logger = _BrokenLogger()

        result = await runner.run_for_pools(["PoolA"])

        assert result["skipped"] == 1
        assert result["errors"] == 0


# ---------------------------------------------------------------------------
# TradingEvaluator isolation
# ---------------------------------------------------------------------------


class TestTradingEvaluatorObservabilityIsolation:
    """Logger failures inside evaluate_predictions must never alter counters."""

    @pytest.fixture
    def evaluator_factory(self, mock_app_config: MagicMock):
        def _make() -> tuple[TradingEvaluator, AsyncMock]:
            core = AsyncMock()
            engine = AsyncMock()

            with (
                patch(
                    "helios.validation.trading_evaluator.TradingDataAccess",
                    autospec=True,
                ),
                patch(
                    "helios.validation.trading_evaluator.BankrollManager",
                    autospec=True,
                ),
                patch(
                    "helios.validation.trading_evaluator.DecisionAndRiskEngine",
                    return_value=engine,
                    autospec=True,
                ),
            ):
                evaluator = TradingEvaluator(core, mock_app_config)

            return evaluator, engine

        return _make

    @pytest.mark.asyncio
    async def test_buy_signal_logger_failure_does_not_add_rejection(
        self, evaluator_factory
    ):
        """Same-family: logger.info after buy_signals += 1 must not fall
        through to except and inflate rejections."""
        evaluator, engine = evaluator_factory()
        evaluator._fetch_predictions = AsyncMock(  # type: ignore[method-assign]
            return_value=[{"pool_address": "PoolA"}]
        )
        engine.should_buy = AsyncMock(
            return_value=_FakeBuyDecision(True, "", Decimal("25.00"))
        )

        evaluator.logger = _BrokenLogger()

        result = await evaluator.evaluate_predictions()

        assert result["buy_signals"] == 1
        assert result["rejections"] == 0
        assert result["rejection_reasons"] == {}

    @pytest.mark.asyncio
    async def test_reject_logger_failure_does_not_double_count_rejection(
        self, evaluator_factory
    ):
        """Same-family: logger.info after rejections += 1 must not fall
        through to except and add evaluation_error on top."""
        evaluator, engine = evaluator_factory()
        evaluator._fetch_predictions = AsyncMock(  # type: ignore[method-assign]
            return_value=[{"pool_address": "PoolA"}]
        )
        engine.should_buy = AsyncMock(
            return_value=_FakeBuyDecision(False, "low_liquidity", Decimal("0"))
        )

        evaluator.logger = _BrokenLogger()

        result = await evaluator.evaluate_predictions()

        assert result["rejections"] == 1
        assert result["rejection_reasons"] == {"low_liquidity": 1}
        assert "evaluation_error" not in result["rejection_reasons"]

    @pytest.mark.asyncio
    async def test_except_handler_logger_failure_does_not_escape_loop(
        self, evaluator_factory
    ):
        """Logger.error in except handler must not re-raise."""
        evaluator, engine = evaluator_factory()
        evaluator._fetch_predictions = AsyncMock(  # type: ignore[method-assign]
            return_value=[{"pool_address": "PoolA"}]
        )
        engine.should_buy = AsyncMock(side_effect=RuntimeError("engine boom"))

        evaluator.logger = _BrokenLogger()

        result = await evaluator.evaluate_predictions()

        assert result["rejections"] == 1
        assert result["rejection_reasons"] == {"evaluation_error": 1}

    @pytest.mark.asyncio
    async def test_no_predictions_logger_failure_still_returns_zeros(
        self, evaluator_factory
    ):
        """Logger.warning for empty outbox must not crash."""
        evaluator, engine = evaluator_factory()
        evaluator._fetch_predictions = AsyncMock(  # type: ignore[method-assign]
            return_value=[]
        )

        evaluator.logger = _BrokenLogger()

        result = await evaluator.evaluate_predictions()

        assert result == {"buy_signals": 0, "rejections": 0, "rejection_reasons": {}}


# ---------------------------------------------------------------------------
# ValidationHarness isolation
# ---------------------------------------------------------------------------


class TestHarnessObservabilityIsolation:
    """Logger failures during orchestration must not crash harness.run()."""

    @pytest.fixture
    def validation_config(self, mock_app_config: MagicMock) -> MagicMock:
        mock_app_config.VALIDATION_HARNESS_MODE = True
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = True
        mock_app_config.SKIP_LIQUIDITY_FRESHNESS_CHECK = True
        mock_app_config.SKIP_PRICE_FRESHNESS_CHECK = True
        return mock_app_config

    @pytest.fixture
    def harness_factory(self, validation_config: MagicMock):
        def _make(
            *,
            csv_path: Path,
            skip_backfill: bool = True,
            skip_trading: bool = True,
        ) -> ValidationHarness:
            with patch(
                "helios.validation.harness.AppConfig",
                return_value=validation_config,
            ):
                return ValidationHarness(
                    csv_path=csv_path,
                    db_url="postgresql://test:test@localhost:5432/test",
                    skip_backfill=skip_backfill,
                    skip_trading=skip_trading,
                )

        return _make

    @pytest.mark.asyncio
    async def test_phase_banner_logger_failure_does_not_crash_run(
        self, tmp_path: Path, harness_factory
    ):
        """Logger failures during phase banners must not prevent run() completion."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")

        harness = harness_factory(
            csv_path=csv_path, skip_backfill=True, skip_trading=True
        )
        pools = [PoolInput("PoolA", "2024-01-01T00:00:00Z", "raydium_v4")]

        db_core = AsyncMock()
        db_core.close_pool = MagicMock()

        prediction_runner = MagicMock()
        prediction_runner.run_for_pools = AsyncMock(return_value={"generated": 1})

        harness.logger = _BrokenLogger()

        with (
            patch.object(harness, "_load_pools", return_value=pools),
            patch("helios.validation.harness.DbCore", return_value=db_core),
            patch(
                "helios.validation.harness.PipelineDataAccess",
                return_value=AsyncMock(),
            ),
            patch(
                "helios.validation.harness.PredictionRunner",
                return_value=prediction_runner,
            ),
            patch.object(
                harness,
                "_validate_predictions",
                AsyncMock(return_value=PhaseValidation("Predictions", True, 1, 1)),
            ),
            patch.object(harness, "_collect_pool_results", AsyncMock()),
        ):
            result = await harness.run()

        assert isinstance(result, EnhancedValidationResult)
        assert result.predictions_generated == 1
        db_core.close_pool.assert_called_once()

    @pytest.mark.asyncio
    async def test_load_pools_logger_failure_does_not_prevent_loading(
        self, tmp_path: Path, harness_factory
    ):
        """Logger.info in _load_pools must not prevent pool list from being returned."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")

        harness = harness_factory(csv_path=csv_path)
        harness.logger = _BrokenLogger()

        pools = harness._load_pools()

        assert len(pools) == 1
        assert pools[0].pool_address == "PoolA"

    @pytest.mark.asyncio
    async def test_backfill_error_handler_logger_failure_still_returns_failure_dict(
        self, tmp_path: Path, harness_factory
    ):
        """Logger.error in _run_backfill except handler must not re-raise."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")

        harness = harness_factory(csv_path=csv_path)
        pools = [PoolInput("PoolA", "2024-01-01T00:00:00Z", "raydium_v4")]

        harness.logger = _BrokenLogger()

        helius_client = MagicMock()
        helius_client.rpc = MagicMock()

        orchestrator = MagicMock()
        orchestrator.run_csv = AsyncMock(side_effect=RuntimeError("backfill boom"))

        with (
            patch("helios.validation.harness.HeliusClient", return_value=helius_client),
            patch(
                "helios.validation.harness.BackfillOrchestrator",
                return_value=orchestrator,
            ),
        ):
            result = await harness._run_backfill(pools, pipeline=AsyncMock())

        assert result == {"success": 0, "failed": 1}

    @pytest.mark.asyncio
    async def test_date_parse_logger_failure_does_not_abort_csv_generation(
        self, tmp_path: Path, harness_factory
    ):
        """Logger.warning during date parse error must not abort CSV generation."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,not-a-date\n")

        harness = harness_factory(csv_path=csv_path)
        pools = [PoolInput("PoolA", "not-a-date", "raydium_v4")]

        harness.logger = _BrokenLogger()

        captured: dict[str, Any] = {}

        async def _capture_csv(path: str, dry_run: bool) -> None:
            captured["content"] = Path(path).read_text()

        orchestrator = MagicMock()
        orchestrator.run_csv = AsyncMock(side_effect=_capture_csv)

        helius_client = MagicMock()
        helius_client.rpc = MagicMock()

        with (
            patch("helios.validation.harness.HeliusClient", return_value=helius_client),
            patch(
                "helios.validation.harness.BackfillOrchestrator",
                return_value=orchestrator,
            ),
        ):
            result = await harness._run_backfill(pools, pipeline=AsyncMock())

        assert result == {"success": 1, "failed": 0}
        assert "PoolA" in captured["content"]
