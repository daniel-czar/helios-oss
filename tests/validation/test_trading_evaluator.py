"""
Unit tests for `helios.validation.trading_evaluator`.

Focus: decision aggregation behavior and DB boundary interaction for fetching predictions.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from helios.validation.trading_evaluator import TradingEvaluator


@dataclass(frozen=True)
class _FakeBuyDecision:
    """Minimal decision object compatible with TradingEvaluator logging/branching."""

    should_buy: bool
    reason: str
    trade_size_usd: Decimal


@pytest.fixture
def evaluator_factory(mock_app_config: MagicMock):
    """Create a TradingEvaluator with its heavy components replaced by mocks."""

    def _make(
        *, db_core: AsyncMock | None = None
    ) -> tuple[TradingEvaluator, AsyncMock, AsyncMock]:
        core = db_core or AsyncMock()
        config = mock_app_config
        engine = AsyncMock()

        with (
            patch(
                "helios.validation.trading_evaluator.TradingDataAccess", autospec=True
            ),
            patch("helios.validation.trading_evaluator.BankrollManager", autospec=True),
            patch(
                "helios.validation.trading_evaluator.DecisionAndRiskEngine",
                return_value=engine,
                autospec=True,
            ),
        ):
            evaluator = TradingEvaluator(core, config)

        return evaluator, core, engine

    return _make


class TestEvaluatePredictions:
    @pytest.mark.asyncio
    async def test_evaluate_predictions_no_predictions_returns_zeros(
        self, evaluator_factory
    ):
        """Returns empty summary and does not call should_buy when no predictions exist."""
        evaluator, _core, engine = evaluator_factory()
        evaluator._fetch_predictions = AsyncMock(return_value=[])  # type: ignore[method-assign]

        result = await evaluator.evaluate_predictions()

        assert result == {"buy_signals": 0, "rejections": 0, "rejection_reasons": {}}
        engine.should_buy.assert_not_called()

    @pytest.mark.asyncio
    async def test_evaluate_predictions_aggregates_buys_and_rejection_reasons(
        self, evaluator_factory
    ):
        """Counts buy signals, rejections, and aggregates rejection reasons across predictions."""
        evaluator, _core, engine = evaluator_factory()
        predictions = [
            {"pool_address": "PoolA"},
            {"pool_address": "PoolB"},
            {"pool_address": "PoolC"},
        ]
        evaluator._fetch_predictions = AsyncMock(return_value=predictions)  # type: ignore[method-assign]

        engine.should_buy = AsyncMock(
            side_effect=[
                _FakeBuyDecision(True, reason="", trade_size_usd=Decimal("25.00")),
                _FakeBuyDecision(
                    False, reason="insufficient_liquidity", trade_size_usd=Decimal("0")
                ),
                _FakeBuyDecision(
                    False, reason="insufficient_liquidity", trade_size_usd=Decimal("0")
                ),
            ]
        )

        result = await evaluator.evaluate_predictions()

        assert result["buy_signals"] == 1
        assert result["rejections"] == 2
        assert result["rejection_reasons"] == {"insufficient_liquidity": 2}
        assert engine.should_buy.await_count == 3

    @pytest.mark.asyncio
    async def test_evaluate_predictions_counts_evaluation_errors(
        self, evaluator_factory
    ):
        """Treats exceptions from should_buy as rejections with reason `evaluation_error`."""
        evaluator, _core, engine = evaluator_factory()
        predictions = [{"pool_address": "PoolA"}, {"pool_address": "PoolB"}]
        evaluator._fetch_predictions = AsyncMock(return_value=predictions)  # type: ignore[method-assign]

        engine.should_buy = AsyncMock(
            side_effect=[
                RuntimeError("boom"),
                _FakeBuyDecision(
                    False, reason="on_cooldown", trade_size_usd=Decimal("0")
                ),
            ]
        )

        result = await evaluator.evaluate_predictions()

        assert result["buy_signals"] == 0
        assert result["rejections"] == 2
        assert result["rejection_reasons"] == {"evaluation_error": 1, "on_cooldown": 1}


class TestFetchPredictions:
    @pytest.mark.asyncio
    async def test_fetch_predictions_executes_query_and_returns_list(
        self, evaluator_factory
    ):
        """Executes the expected SELECT and returns DB rows as-is."""
        rows = [{"pool_address": "PoolA", "buy_probability": 0.5}]
        db_core = AsyncMock()
        db_core._execute_query_async = AsyncMock(return_value=rows)

        evaluator, core, _engine = evaluator_factory(db_core=db_core)

        result = await evaluator._fetch_predictions()

        assert result == rows
        assert core._execute_query_async.await_count == 1
        called_query = core._execute_query_async.call_args.args[0]
        assert "FROM predictions_outbox" in called_query
        assert "WHERE buy_probability IS NOT NULL" in called_query
        assert core._execute_query_async.call_args.kwargs["fetch"] == "all"

    @pytest.mark.asyncio
    async def test_fetch_predictions_returns_empty_list_when_db_returns_none(
        self, evaluator_factory
    ):
        """Normalizes None/falsey DB result to an empty list for callers."""
        db_core = AsyncMock()
        db_core._execute_query_async = AsyncMock(return_value=None)

        evaluator, _core, _engine = evaluator_factory(db_core=db_core)

        result = await evaluator._fetch_predictions()

        assert result == []
