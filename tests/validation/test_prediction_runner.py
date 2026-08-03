"""
Unit tests for `helios.validation.prediction_runner`.

Focus: per-pool branching, dependency wiring, and DbCore boundary interactions.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch, create_autospec

import pytest

from helios.constants import USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS
from helios.database.core import DbCore
from helios.validation.prediction_runner import PredictionRunner


@pytest.fixture
def runner_factory(mock_app_config: MagicMock):
    """Create a PredictionRunner with PredictionEngine and DAL replaced by mocks."""

    def _make(
        *,
        db_core: DbCore | None = None,
        enable_exit_predictions: bool = False,
    ) -> tuple[PredictionRunner, Any, AsyncMock, MagicMock]:
        mock_app_config.QUOTE_TOKEN_ADDRESSES = [USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS]
        mock_app_config.ENABLE_EXIT_MODEL_PREDICTIONS = enable_exit_predictions

        core = db_core or create_autospec(DbCore, instance=True, spec_set=True)
        core._execute_query_async = AsyncMock()

        dal = AsyncMock()
        dal.insert_complete_prediction = AsyncMock(return_value=None)
        dal.insert_frontier_prediction = AsyncMock(return_value=None)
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
                "helios.validation.prediction_runner.PredictionEngine", autospec=True
            ) as engine_cls,
        ):
            dal_cls.return_value = dal
            engine_cls.return_value = engine
            runner = PredictionRunner(core, mock_app_config)

        return runner, core, dal, engine

    return _make


class TestRunForPools:
    @pytest.mark.asyncio
    async def test_run_for_pools_pool_missing_increments_skipped(self, runner_factory):
        """Skips pools that do not exist in the database."""
        runner, core, dal, engine = runner_factory()
        core._execute_query_async = AsyncMock(return_value=None)

        result = await runner.run_for_pools(["PoolA"])

        assert result == {"generated": 0, "skipped": 1, "errors": 0}
        engine.generate_prediction.assert_not_called()
        engine.generate_frontier_prediction.assert_not_called()
        dal.insert_complete_prediction.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_for_pools_existing_prediction_increments_skipped(
        self, runner_factory
    ):
        """Frontier-only mode skips pools with existing prediction rows."""
        runner, core, dal, engine = runner_factory()
        created_time = datetime(2025, 1, 1, tzinfo=timezone.utc)
        pool_row = {
            "pool_address": "PoolA",
            "token1_address": "Token1",
            "token2_address": "Token2",
            "created_time": created_time,
        }
        core._execute_query_async = AsyncMock(
            side_effect=[pool_row, {"pool_address": "PoolA", "exit_bucket": None}]
        )

        result = await runner.run_for_pools(["PoolA"])

        assert result == {"generated": 0, "skipped": 1, "errors": 0}
        engine.generate_prediction.assert_not_called()
        engine.generate_frontier_prediction.assert_not_called()
        dal.insert_frontier_prediction.assert_not_awaited()
        dal.insert_complete_prediction.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_for_pools_generates_and_persists_frontier_prediction_when_flag_off(
        self, runner_factory
    ):
        """Frontier-only mode inserts frontier prediction rows with required identifiers."""
        runner, core, dal, engine = runner_factory()
        created_time = datetime(2025, 1, 1, tzinfo=timezone.utc)
        pool_row = {
            "pool_address": "PoolA",
            "token1_address": "Token1",
            "token2_address": "Token2",
            "created_time": created_time,
        }
        core._execute_query_async = AsyncMock(side_effect=[pool_row, None])
        engine.generate_frontier_prediction.return_value = {
            "buy_probability": 0.25,
            "buy_prediction_set": [1],
            "entry_liquidity_usd": 6400.0,
            "feature_hash_t15": "h15",
            "frontier_model_version": "v1.0",
        }

        with patch(
            "helios.validation.prediction_runner.determine_main_token",
            return_value="MainToken",
        ):
            result = await runner.run_for_pools(["PoolA"])

        assert result == {"generated": 1, "skipped": 0, "errors": 0}
        engine.generate_frontier_prediction.assert_called_once_with(
            "PoolA", "MainToken", created_time
        )
        dal.insert_frontier_prediction.assert_awaited_once_with(
            {
                "buy_probability": 0.25,
                "buy_prediction_set": [1],
                "entry_liquidity_usd": 6400.0,
                "feature_hash_t15": "h15",
                "frontier_model_version": "v1.0",
                "pool_address": "PoolA",
                "main_token_address": "MainToken",
            }
        )
        dal.insert_complete_prediction.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_frontier_log_preserves_nullable_buy_probability(
        self,
        runner_factory,
        caplog: pytest.LogCaptureFixture,
    ):
        """Nullable pre-model no-buy rows should not be logged as a fake zero score."""
        runner, core, dal, engine = runner_factory()
        created_time = datetime(2025, 1, 1, tzinfo=timezone.utc)
        pool_row = {
            "pool_address": "PoolA",
            "token1_address": "Token1",
            "token2_address": "Token2",
            "created_time": created_time,
        }
        core._execute_query_async = AsyncMock(side_effect=[pool_row, None])
        engine.generate_frontier_prediction.return_value = {
            "buy_probability": None,
            "buy_prediction_set": [0],
            "entry_liquidity_usd": 6400.0,
            "feature_hash_t15": None,
            "frontier_model_version": "pumpswap_decision_funnel_v1.0.0",
            "queue_disposition": "audit_only",
        }

        with (
            patch(
                "helios.validation.prediction_runner.determine_main_token",
                return_value="MainToken",
            ),
            caplog.at_level("INFO", logger="PredictionRunner"),
        ):
            result = await runner.run_for_pools(["PoolA"])

        assert result == {"generated": 1, "skipped": 0, "errors": 0}
        assert "buy_prob=n/a" in caplog.text
        assert "buy_prob=0.000" not in caplog.text
        dal.insert_frontier_prediction.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_for_pools_frontier_prediction_returning_none_increments_skipped(
        self, runner_factory
    ):
        """Counts a pool as skipped when frontier-only generation returns None."""
        runner, core, dal, engine = runner_factory()
        created_time = datetime(2025, 1, 1, tzinfo=timezone.utc)
        pool_row = {
            "pool_address": "PoolA",
            "token1_address": "Token1",
            "token2_address": "Token2",
            "created_time": created_time,
        }
        core._execute_query_async = AsyncMock(side_effect=[pool_row, None])
        engine.generate_frontier_prediction.return_value = None

        with patch(
            "helios.validation.prediction_runner.determine_main_token",
            return_value="MainToken",
        ):
            result = await runner.run_for_pools(["PoolA"])

        assert result == {"generated": 0, "skipped": 1, "errors": 0}
        dal.insert_frontier_prediction.assert_not_awaited()
        dal.insert_complete_prediction.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_for_pools_exception_increments_errors_and_continues(
        self, runner_factory
    ):
        """Catches per-pool failures and increments error count rather than raising."""
        runner, core, dal, engine = runner_factory()
        created_time = datetime(2025, 1, 1, tzinfo=timezone.utc)
        pool_row = {
            "pool_address": "PoolA",
            "token1_address": "Token1",
            "token2_address": "Token2",
            "created_time": created_time,
        }
        core._execute_query_async = AsyncMock(side_effect=[pool_row, None])
        engine.generate_frontier_prediction.side_effect = RuntimeError("boom")

        with patch(
            "helios.validation.prediction_runner.determine_main_token",
            return_value="MainToken",
        ):
            result = await runner.run_for_pools(["PoolA"])

        assert result == {"generated": 0, "skipped": 0, "errors": 1}
        dal.insert_frontier_prediction.assert_not_awaited()
        dal.insert_complete_prediction.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_for_pools_generates_and_persists_legacy_prediction_when_flag_on(
        self, runner_factory
    ):
        """Legacy mode generates full predictions when no row exists yet."""
        runner, core, dal, engine = runner_factory(enable_exit_predictions=True)
        created_time = datetime(2025, 1, 1, tzinfo=timezone.utc)
        pool_row = {
            "pool_address": "PoolA",
            "token1_address": "Token1",
            "token2_address": "Token2",
            "created_time": created_time,
        }
        core._execute_query_async = AsyncMock(side_effect=[pool_row, None])
        engine.generate_prediction.return_value = {
            "buy_probability": 0.25,
            "buy_prediction_set": [1],
            "entry_liquidity_usd": 5000.0,
            "feature_hash_t15": "h15",
            "frontier_model_version": "v1.0",
            "exit_bucket": 3,
            "exit_model_version": "v1.0",
            "feature_hash_t30": "h30",
            "pool_address": "PoolA",
            "main_token_address": "MainToken",
        }

        with patch(
            "helios.validation.prediction_runner.determine_main_token",
            return_value="MainToken",
        ):
            result = await runner.run_for_pools(["PoolA"])

        assert result == {"generated": 1, "skipped": 0, "errors": 0}
        engine.generate_prediction.assert_called_once_with(
            "PoolA", "MainToken", created_time
        )
        dal.insert_complete_prediction.assert_awaited_once_with(
            engine.generate_prediction.return_value
        )
        dal.insert_frontier_prediction.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_for_pools_legacy_mode_none_prediction_increments_skipped(
        self, runner_factory
    ):
        """Legacy mode skips a fresh pool when full prediction generation returns None."""
        runner, core, dal, engine = runner_factory(enable_exit_predictions=True)
        created_time = datetime(2025, 1, 1, tzinfo=timezone.utc)
        pool_row = {
            "pool_address": "PoolA",
            "token1_address": "Token1",
            "token2_address": "Token2",
            "created_time": created_time,
        }
        core._execute_query_async = AsyncMock(side_effect=[pool_row, None])
        engine.generate_prediction.return_value = None

        with patch(
            "helios.validation.prediction_runner.determine_main_token",
            return_value="MainToken",
        ):
            result = await runner.run_for_pools(["PoolA"])

        assert result == {"generated": 0, "skipped": 1, "errors": 0}
        engine.generate_prediction.assert_called_once_with(
            "PoolA", "MainToken", created_time
        )
        dal.insert_complete_prediction.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_for_pools_legacy_mode_upgrades_existing_frontier_only_row(
        self, runner_factory
    ):
        """Legacy mode enriches rows that already exist without an exit bucket."""
        runner, core, dal, engine = runner_factory(enable_exit_predictions=True)
        created_time = datetime(2025, 1, 1, tzinfo=timezone.utc)
        pool_row = {
            "pool_address": "PoolA",
            "token1_address": "Token1",
            "token2_address": "Token2",
            "created_time": created_time,
        }
        core._execute_query_async = AsyncMock(
            side_effect=[pool_row, {"pool_address": "PoolA", "exit_bucket": None}]
        )
        engine.generate_exit_prediction.return_value = {
            "exit_bucket": 3,
            "exit_model_version": "v1.0",
            "feature_hash_t30": "h30",
        }

        with patch(
            "helios.validation.prediction_runner.determine_main_token",
            return_value="MainToken",
        ):
            result = await runner.run_for_pools(["PoolA"])

        assert result == {"generated": 1, "skipped": 0, "errors": 0}
        engine.generate_exit_prediction.assert_called_once_with(
            "PoolA", "MainToken", created_time
        )
        dal.update_exit_prediction.assert_awaited_once_with("PoolA", 3, "v1.0", "h30")
        engine.generate_prediction.assert_not_called()
        dal.insert_complete_prediction.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_for_pools_legacy_mode_skips_fully_enriched_row(
        self, runner_factory
    ):
        """Legacy mode skips rows that already have exit enrichment."""
        runner, core, dal, engine = runner_factory(enable_exit_predictions=True)
        created_time = datetime(2025, 1, 1, tzinfo=timezone.utc)
        pool_row = {
            "pool_address": "PoolA",
            "token1_address": "Token1",
            "token2_address": "Token2",
            "created_time": created_time,
        }
        core._execute_query_async = AsyncMock(
            side_effect=[pool_row, {"pool_address": "PoolA", "exit_bucket": 2}]
        )

        with patch(
            "helios.validation.prediction_runner.determine_main_token",
            return_value="MainToken",
        ):
            result = await runner.run_for_pools(["PoolA"])

        assert result == {"generated": 0, "skipped": 1, "errors": 0}
        engine.generate_prediction.assert_not_called()
        engine.generate_exit_prediction.assert_not_called()
        dal.update_exit_prediction.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_for_pools_legacy_mode_falls_back_to_full_prediction_when_update_loses_race(
        self, runner_factory
    ):
        """Legacy mode self-heals by upserting a full prediction when exit-only update fails."""
        runner, core, dal, engine = runner_factory(enable_exit_predictions=True)
        created_time = datetime(2025, 1, 1, tzinfo=timezone.utc)
        pool_row = {
            "pool_address": "PoolA",
            "token1_address": "Token1",
            "token2_address": "Token2",
            "created_time": created_time,
        }
        core._execute_query_async = AsyncMock(
            side_effect=[pool_row, {"pool_address": "PoolA", "exit_bucket": None}]
        )
        dal.update_exit_prediction.return_value = False
        engine.generate_exit_prediction.return_value = {
            "exit_bucket": 3,
            "exit_model_version": "v1.0",
            "feature_hash_t30": "h30",
        }
        engine.generate_prediction.return_value = {
            "pool_address": "PoolA",
            "main_token_address": "MainToken",
            "buy_probability": 0.25,
            "buy_prediction_set": [1],
            "entry_liquidity_usd": 5000.0,
            "feature_hash_t15": "h15",
            "frontier_model_version": "v1.0",
            "exit_bucket": 3,
            "exit_model_version": "v1.0",
            "feature_hash_t30": "h30",
        }

        with patch(
            "helios.validation.prediction_runner.determine_main_token",
            return_value="MainToken",
        ):
            result = await runner.run_for_pools(["PoolA"])

        assert result == {"generated": 1, "skipped": 0, "errors": 0}
        dal.update_exit_prediction.assert_awaited_once_with("PoolA", 3, "v1.0", "h30")
        engine.generate_prediction.assert_called_once_with(
            "PoolA", "MainToken", created_time
        )
        dal.insert_complete_prediction.assert_awaited_once_with(
            engine.generate_prediction.return_value
        )

    @pytest.mark.asyncio
    async def test_run_for_pools_legacy_mode_self_heal_skips_when_regenerated_prediction_is_none(
        self, runner_factory
    ):
        """Legacy mode skips when both exit-only enrichment and full self-heal generation fail."""
        runner, core, dal, engine = runner_factory(enable_exit_predictions=True)
        created_time = datetime(2025, 1, 1, tzinfo=timezone.utc)
        pool_row = {
            "pool_address": "PoolA",
            "token1_address": "Token1",
            "token2_address": "Token2",
            "created_time": created_time,
        }
        core._execute_query_async = AsyncMock(
            side_effect=[pool_row, {"pool_address": "PoolA", "exit_bucket": None}]
        )
        dal.update_exit_prediction.return_value = False
        engine.generate_exit_prediction.return_value = {
            "exit_bucket": 3,
            "exit_model_version": "v1.0",
            "feature_hash_t30": "h30",
        }
        engine.generate_prediction.return_value = None

        with patch(
            "helios.validation.prediction_runner.determine_main_token",
            return_value="MainToken",
        ):
            result = await runner.run_for_pools(["PoolA"])

        assert result == {"generated": 0, "skipped": 1, "errors": 0}
        dal.update_exit_prediction.assert_awaited_once_with("PoolA", 3, "v1.0", "h30")
        engine.generate_prediction.assert_called_once_with(
            "PoolA", "MainToken", created_time
        )
        dal.insert_complete_prediction.assert_not_awaited()


class TestDbCoreQueries:
    @pytest.mark.asyncio
    async def test_get_pool_executes_expected_select_and_returns_row(
        self, runner_factory
    ):
        """Executes a stable SELECT for pools and returns the DB row unchanged."""
        runner, core, _dal, _engine = runner_factory()
        row = {
            "pool_address": "PoolA",
            "token1_address": "Token1",
            "token2_address": "Token2",
            "created_time": datetime(2025, 1, 1, tzinfo=timezone.utc),
        }
        core._execute_query_async = AsyncMock(return_value=row)

        result = await runner._get_pool("PoolA")

        assert result == row
        called_query = core._execute_query_async.call_args.args[0]
        assert "FROM pools" in called_query
        assert "WHERE pool_address = %s" in called_query
        assert core._execute_query_async.call_args.args[1] == ("PoolA",)
        assert core._execute_query_async.call_args.kwargs["fetch"] == "one"

    @pytest.mark.asyncio
    async def test_get_existing_prediction_status_returns_row_when_present(
        self, runner_factory
    ):
        """Returns the prediction status row when present."""
        runner, core, _dal, _engine = runner_factory()
        core._execute_query_async = AsyncMock(
            return_value={"pool_address": "PoolA", "exit_bucket": None}
        )

        status = await runner._get_existing_prediction_status("PoolA")

        assert status == {"pool_address": "PoolA", "exit_bucket": None}
        called_query = core._execute_query_async.call_args.args[0]
        assert "FROM predictions_outbox" in called_query
        assert "exit_bucket" in called_query
        assert core._execute_query_async.call_args.args[1] == ("PoolA",)
        assert core._execute_query_async.call_args.kwargs["fetch"] == "one"

    @pytest.mark.asyncio
    async def test_check_existing_prediction_returns_false_when_none(
        self, runner_factory
    ):
        """Returns False when the outbox query returns None."""
        runner, core, _dal, _engine = runner_factory()
        core._execute_query_async = AsyncMock(return_value=None)

        exists = await runner._check_existing_prediction("PoolA")

        assert exists is False
