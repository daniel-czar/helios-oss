"""
Integration tests for joined price-monitor exit execution.

These tests mock external I/O but exercise the real orchestration across:
- `PriceMonitorTask._process_positions_with_lock()` mark phase
- live exit decisioning via `_should_exit()`
- real `_execute_sell()` execution/reconcile flow
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest

import helios.trading.tasks.monitor as monitor_module
from helios.constants import USDC_MINT_ADDRESS, USD1_MINT_ADDRESS
from helios.database.trading import TradingDataAccess
from helios.pricing.price_resolver import PriceResolver
from helios.trading.logger import ExecutedTradesLogger
from helios.trading.metrics import TradingMetricsManager
from helios.trading.registry import OpenPositionRegistry
from helios.trading.result_types import SettlementBooked
from helios.trading.tasks.monitor import PriceMonitorTask

pytestmark = pytest.mark.integration


class _Cfg:
    SKIP_PRICE_FRESHNESS_CHECK = False
    ENABLE_SOL_INPUT = False
    SWAP_PROVIDER = "direct"
    SOL_USD_FALLBACK_PRICE = Decimal("200.0")
    STOP_LOSS_PCT = Decimal("0.30")


class _Resolver:
    def __init__(self, price_usd: Decimal) -> None:
        self.price_usd = price_usd
        self.calls: list[tuple[str, str]] = []

    async def get_token_price_usd(
        self,
        pool_address: str,
        token_mint: str,
        freshness_ttl_seconds: int | None = None,
    ) -> dict[str, Any]:
        self.calls.append((pool_address, token_mint))
        return {
            "price_usd": self.price_usd,
            "timestamp": datetime.now(timezone.utc) - timedelta(seconds=5),
        }


def _async_cm(session_obj: object | None = None) -> MagicMock:
    session = session_obj if session_obj is not None else MagicMock(name="session")
    cm = MagicMock(name="async_cm")
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=None)
    return cm


def _make_task(
    *,
    mock_db_core: Any,
    price_resolver: _Resolver,
) -> tuple[PriceMonitorTask, TradingDataAccess, Any, Any, Any]:
    registry = create_autospec(OpenPositionRegistry, instance=True, spec_set=True)
    trade_logger = create_autospec(ExecutedTradesLogger, instance=True, spec_set=True)
    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_sells_executed = AsyncMock(return_value=None)
    metrics.increment_executor_errors = AsyncMock(return_value=None)
    metrics.increment_critical_errors = AsyncMock(return_value=None)
    metrics.increment_stale_data_exit_skips = AsyncMock(return_value=None)

    executor = MagicMock()
    executor.rpc_client = MagicMock()
    executor._decimals_cache = MagicMock()
    executor._decimals_cache.get_or_fetch = AsyncMock(return_value=6)

    task = PriceMonitorTask(
        _Cfg(),
        mock_db_core,
        registry,
        executor,
        trade_logger,
        metrics,
        price_resolver=price_resolver,
    )

    task_db = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    task_db.get_and_lock_monitor_candidates = AsyncMock(return_value=[])
    task_db.update_position_status = AsyncMock(return_value=None)
    task_db.extend_pipeline_boost_flag = AsyncMock(return_value=None)
    task_db.clear_pipeline_boost_flag = AsyncMock(return_value=None)
    task.db = task_db

    task.execution_handler = MagicMock()
    task.execution_handler.execute_sell = AsyncMock(
        return_value={
            "tx_sig": "SELL_TX_OK",
            "qty_in": "1.5",
            "qty_out": "3.15",
            "fee_lamports": 12_000,
            "price_usd": "2.10",
        }
    )

    return task, task_db, registry, trade_logger, metrics


@pytest.mark.asyncio
async def test_process_positions_take_profit_marks_pending_executes_and_closes(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The joined monitor flow should mark PENDING_EXIT, sell, log, and close."""
    mark_session = MagicMock(name="mark_session")
    close_session = MagicMock(name="close_session")
    mock_db_core.transaction_session.side_effect = [
        _async_cm(mark_session),
        _async_cm(close_session),
    ]

    resolver = _Resolver(Decimal("2.10"))
    task, task_db, registry, trade_logger, metrics = _make_task(
        mock_db_core=mock_db_core,
        price_resolver=resolver,
    )

    monkeypatch.setattr(monitor_module, "POSITION_CLOSE_GRACE_PERIOD_MINUTES", 0)

    candidate_position = {
        "id": 17,
        "pool_address": "pool_exit_flow",
        "token_mint_address": "mint_exit_flow",
        "entry_qty": Decimal("1.5"),
        "entry_price_usd": Decimal("1.0"),
        "settlement_mint": USDC_MINT_ADDRESS,
        "target_multiple": Decimal("2.0"),
        "opened_ts": datetime.now(timezone.utc) - timedelta(minutes=30),
        "max_hold_hours": 6,
        "expires_at": None,
    }
    pending_position = {**candidate_position, "status": "PENDING_EXIT"}

    task_db.get_and_lock_monitor_candidates.return_value = [candidate_position]

    async def _query_side_effect(
        query: str,
        params: tuple[Any, ...] | None = None,
        *,
        fetch: str | None = None,
    ) -> Any:
        if "status = 'PENDING_EXIT'" in query:
            return [pending_position]
        if "FROM pools" in query:
            return {"program_id": "prog_direct", "quote_mint": "USDC_MINT"}
        raise AssertionError(f"Unexpected query in monitor exit flow test: {query}")

    mock_db_core._execute_query_async = AsyncMock(side_effect=_query_side_effect)

    await task._process_positions_with_lock()

    task_db.get_and_lock_monitor_candidates.assert_awaited_once_with(
        mark_session, monitor_module.PRICE_MONITOR_BATCH_SIZE
    )
    task_db.update_position_status.assert_awaited_once_with(
        17, "PENDING_EXIT", session=mark_session
    )
    task.execution_handler.execute_sell.assert_awaited_once_with(
        input_mint="mint_exit_flow",
        output_mint=USDC_MINT_ADDRESS,
        qty_lamports=1_500_000,
        context_id="Pos_17",
        pool_address="pool_exit_flow",
        program_id="prog_direct",
    )
    trade_logger.log_sell.assert_awaited_once_with(
        {
            "tx_sig": "SELL_TX_OK",
            "qty_in": "1.5",
            "qty_out": "3.15",
            "fee_lamports": 12_000,
            "price_usd": "2.10",
        },
        pending_position,
        session=close_session,
    )
    registry.mark_closed.assert_awaited_once_with(17, "SOLD", session=close_session)
    metrics.increment_sells_executed.assert_not_awaited()
    metrics.increment_executor_errors.assert_not_awaited()
    metrics.increment_critical_errors.assert_not_awaited()
    assert resolver.calls == [("pool_exit_flow", "mint_exit_flow")]

    if monitor_module.OPEN_POSITION_STATE_FLOOR_ENABLED:
        task_db.clear_pipeline_boost_flag.assert_awaited_once_with(
            "pool_exit_flow", session=close_session
        )
    else:
        task_db.clear_pipeline_boost_flag.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_positions_usd1_quote_uses_real_resolver_direct_usd(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """USD1-quoted exits should use the canonical resolver without SOL oracle help."""
    mark_session = MagicMock(name="mark_session")
    close_session = MagicMock(name="close_session")
    mock_db_core.transaction_session.side_effect = [
        _async_cm(mark_session),
        _async_cm(close_session),
    ]

    trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading.get_latest_pool_snapshot_with_tokens = AsyncMock(
        return_value={
            "token1_address": "mint_exit_usd1",
            "token2_address": USD1_MINT_ADDRESS,
            "token1_price_vs_token2": Decimal("2.10"),
            "token2_price_vs_token1": Decimal("0.476190476190476190"),
            "timestamp": datetime.now(timezone.utc) - timedelta(seconds=5),
        }
    )
    oracle = MagicMock()
    oracle.get_best_effort_sol_usd = AsyncMock()
    resolver = PriceResolver(
        trading=trading,
        oracle=oracle,
        config=SimpleNamespace(
            SOL_QUOTE_FRESHNESS_THRESHOLD=60,
            LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS=60,
        ),
    )
    task, task_db, registry, trade_logger, metrics = _make_task(
        mock_db_core=mock_db_core,
        price_resolver=resolver,
    )

    monkeypatch.setattr(monitor_module, "POSITION_CLOSE_GRACE_PERIOD_MINUTES", 0)

    candidate_position = {
        "id": 117,
        "pool_address": "pool_exit_usd1",
        "token_mint_address": "mint_exit_usd1",
        "entry_qty": Decimal("1.5"),
        "entry_price_usd": Decimal("1.0"),
        "settlement_mint": USD1_MINT_ADDRESS,
        "target_multiple": Decimal("2.0"),
        "opened_ts": datetime.now(timezone.utc) - timedelta(minutes=30),
        "max_hold_hours": 6,
        "expires_at": None,
    }
    pending_position = {**candidate_position, "status": "PENDING_EXIT"}

    task_db.get_and_lock_monitor_candidates.return_value = [candidate_position]

    async def _query_side_effect(
        query: str,
        params: tuple[Any, ...] | None = None,
        *,
        fetch: str | None = None,
    ) -> Any:
        if "status = 'PENDING_EXIT'" in query:
            return [pending_position]
        if "FROM pools" in query:
            return {"program_id": "prog_usd1", "quote_mint": USD1_MINT_ADDRESS}
        raise AssertionError(f"Unexpected query in USD1 monitor test: {query}")

    mock_db_core._execute_query_async = AsyncMock(side_effect=_query_side_effect)

    await task._process_positions_with_lock()

    trading.get_latest_pool_snapshot_with_tokens.assert_awaited_once_with(
        "pool_exit_usd1"
    )
    oracle.get_best_effort_sol_usd.assert_not_awaited()
    task.execution_handler.execute_sell.assert_awaited_once_with(
        input_mint="mint_exit_usd1",
        output_mint=USD1_MINT_ADDRESS,
        qty_lamports=1_500_000,
        context_id="Pos_117",
        pool_address="pool_exit_usd1",
        program_id="prog_usd1",
    )
    trade_logger.log_sell.assert_awaited_once_with(
        {
            "tx_sig": "SELL_TX_OK",
            "qty_in": "1.5",
            "qty_out": "3.15",
            "fee_lamports": 12_000,
            "price_usd": "2.10",
        },
        pending_position,
        session=close_session,
    )
    registry.mark_closed.assert_awaited_once_with(117, "SOLD", session=close_session)
    metrics.increment_sells_executed.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_positions_mocked_logger_success_does_not_emit_sell_metric(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The mocked logger path should not emit sell metrics from the monitor."""
    mark_session = MagicMock(name="mark_session")
    close_session = MagicMock(name="close_session")
    mock_db_core.transaction_session.side_effect = [
        _async_cm(mark_session),
        _async_cm(close_session),
    ]

    resolver = _Resolver(Decimal("2.10"))
    task, task_db, registry, trade_logger, metrics = _make_task(
        mock_db_core=mock_db_core,
        price_resolver=resolver,
    )

    monkeypatch.setattr(monitor_module, "POSITION_CLOSE_GRACE_PERIOD_MINUTES", 0)

    candidate_position = {
        "id": 18,
        "pool_address": "pool_exit_metrics",
        "token_mint_address": "mint_exit_metrics",
        "entry_qty": Decimal("1.5"),
        "entry_price_usd": Decimal("1.0"),
        "settlement_mint": USDC_MINT_ADDRESS,
        "target_multiple": Decimal("2.0"),
        "opened_ts": datetime.now(timezone.utc) - timedelta(minutes=30),
        "max_hold_hours": 6,
        "expires_at": None,
    }
    pending_position = {**candidate_position, "status": "PENDING_EXIT"}

    task_db.get_and_lock_monitor_candidates.return_value = [candidate_position]

    async def _query_side_effect(
        query: str,
        params: tuple[Any, ...] | None = None,
        *,
        fetch: str | None = None,
    ) -> Any:
        if "status = 'PENDING_EXIT'" in query:
            return [pending_position]
        if "FROM pools" in query:
            return {"program_id": "prog_direct", "quote_mint": "USDC_MINT"}
        raise AssertionError(
            f"Unexpected query in monitor metrics-failure test: {query}"
        )

    mock_db_core._execute_query_async = AsyncMock(side_effect=_query_side_effect)

    await task._process_positions_with_lock()

    task_db.update_position_status.assert_awaited_once_with(
        18, "PENDING_EXIT", session=mark_session
    )
    task.execution_handler.execute_sell.assert_awaited_once()
    trade_logger.log_sell.assert_awaited_once_with(
        {
            "tx_sig": "SELL_TX_OK",
            "qty_in": "1.5",
            "qty_out": "3.15",
            "fee_lamports": 12_000,
            "price_usd": "2.10",
        },
        pending_position,
        session=close_session,
    )
    registry.mark_closed.assert_awaited_once_with(18, "SOLD", session=close_session)
    metrics.increment_sells_executed.assert_not_awaited()
    metrics.increment_executor_errors.assert_not_awaited()
    metrics.increment_critical_errors.assert_not_awaited()

    status_updates = [
        call.args
        for call in mock_db_core._execute_query_async.await_args_list
        if "UPDATE open_positions" in call.args[0]
    ]
    assert status_updates == []


@pytest.mark.asyncio
async def test_process_positions_boost_clear_failure_marks_exit_ambiguous(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A boost-clear failure after a real sell should stay on the ambiguous path."""
    mark_session = MagicMock(name="mark_session")
    close_session = MagicMock(name="close_session")
    mock_db_core.transaction_session.side_effect = [
        _async_cm(mark_session),
        _async_cm(close_session),
    ]

    resolver = _Resolver(Decimal("2.10"))
    task, task_db, registry, trade_logger, metrics = _make_task(
        mock_db_core=mock_db_core,
        price_resolver=resolver,
    )

    monkeypatch.setattr(monitor_module, "OPEN_POSITION_STATE_FLOOR_ENABLED", True)
    monkeypatch.setattr(monitor_module, "POSITION_CLOSE_GRACE_PERIOD_MINUTES", 0)

    task_db.clear_pipeline_boost_flag.side_effect = RuntimeError("boost clear down")

    candidate_position = {
        "id": 19,
        "pool_address": "pool_exit_boost_failure",
        "token_mint_address": "mint_exit_boost_failure",
        "entry_qty": Decimal("1.5"),
        "entry_price_usd": Decimal("1.0"),
        "settlement_mint": USDC_MINT_ADDRESS,
        "target_multiple": Decimal("2.0"),
        "opened_ts": datetime.now(timezone.utc) - timedelta(minutes=30),
        "max_hold_hours": 6,
        "expires_at": None,
    }
    pending_position = {**candidate_position, "status": "PENDING_EXIT"}

    task_db.get_and_lock_monitor_candidates.return_value = [candidate_position]

    async def _query_side_effect(
        query: str,
        params: tuple[Any, ...] | None = None,
        *,
        fetch: str | None = None,
    ) -> Any:
        if "status = 'PENDING_EXIT'" in query:
            return [pending_position]
        if "FROM pools" in query:
            return {"program_id": "prog_direct", "quote_mint": "USDC_MINT"}
        if "UPDATE open_positions" in query:
            return None
        raise AssertionError(f"Unexpected query in monitor boost-failure test: {query}")

    mock_db_core._execute_query_async = AsyncMock(side_effect=_query_side_effect)

    await task._process_positions_with_lock()

    task.execution_handler.execute_sell.assert_awaited_once()
    trade_logger.log_sell.assert_awaited_once()
    registry.mark_closed.assert_awaited_once_with(19, "SOLD", session=close_session)
    task_db.clear_pipeline_boost_flag.assert_awaited_once_with(
        "pool_exit_boost_failure", session=close_session
    )
    metrics.increment_sells_executed.assert_not_awaited()
    metrics.increment_executor_errors.assert_not_awaited()
    metrics.increment_critical_errors.assert_awaited_once_with(
        "sell_post_send_reconciliation_failure"
    )
    assert resolver.calls == [("pool_exit_boost_failure", "mint_exit_boost_failure")]

    status_updates = [
        call.args
        for call in mock_db_core._execute_query_async.await_args_list
        if "UPDATE open_positions" in call.args[0]
    ]
    assert len(status_updates) == 1
    assert status_updates[0][1] == (
        monitor_module.POSITION_STATUS_EXIT_AMBIGUOUS,
        19,
    )
    # The post-send-ambiguity UPDATE must also bump retry_count so the
    # downstream retry sweeper has a bounded path. Without this, an
    # EXIT_AMBIGUOUS row whose retry hits the same post-send failure path
    # again will loop unbounded — the sweeper checks retry_count <
    # MAX_EXIT_RETRIES, which would never advance.
    assert (
        "retry_count" in status_updates[0][0]
    ), "EXIT_AMBIGUOUS persistence must bump retry_count to bound retry loop"


@pytest.mark.asyncio
async def test_process_positions_close_commit_failure_marks_exit_ambiguous(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transaction commit failure after a real sell should stay fail-closed."""
    mark_session = MagicMock(name="mark_session")
    close_session = MagicMock(name="close_session")
    close_cm = _async_cm(close_session)
    close_cm.__aexit__ = AsyncMock(side_effect=RuntimeError("commit down"))
    mock_db_core.transaction_session.side_effect = [
        _async_cm(mark_session),
        close_cm,
    ]

    resolver = _Resolver(Decimal("2.10"))
    task, task_db, registry, trade_logger, metrics = _make_task(
        mock_db_core=mock_db_core,
        price_resolver=resolver,
    )

    monkeypatch.setattr(monitor_module, "OPEN_POSITION_STATE_FLOOR_ENABLED", True)
    monkeypatch.setattr(monitor_module, "POSITION_CLOSE_GRACE_PERIOD_MINUTES", 0)

    candidate_position = {
        "id": 20,
        "pool_address": "pool_exit_commit_failure",
        "token_mint_address": "mint_exit_commit_failure",
        "entry_qty": Decimal("1.5"),
        "entry_price_usd": Decimal("1.0"),
        "settlement_mint": USDC_MINT_ADDRESS,
        "target_multiple": Decimal("2.0"),
        "opened_ts": datetime.now(timezone.utc) - timedelta(minutes=30),
        "max_hold_hours": 6,
        "expires_at": None,
    }
    pending_position = {**candidate_position, "status": "PENDING_EXIT"}

    task_db.get_and_lock_monitor_candidates.return_value = [candidate_position]

    async def _query_side_effect(
        query: str,
        params: tuple[Any, ...] | None = None,
        *,
        fetch: str | None = None,
    ) -> Any:
        if "status = 'PENDING_EXIT'" in query:
            return [pending_position]
        if "FROM pools" in query:
            return {"program_id": "prog_direct", "quote_mint": "USDC_MINT"}
        if "UPDATE open_positions" in query:
            return None
        raise AssertionError(
            f"Unexpected query in monitor commit-failure test: {query}"
        )

    mock_db_core._execute_query_async = AsyncMock(side_effect=_query_side_effect)

    await task._process_positions_with_lock()

    task.execution_handler.execute_sell.assert_awaited_once()
    trade_logger.log_sell.assert_awaited_once()
    registry.mark_closed.assert_awaited_once_with(20, "SOLD", session=close_session)
    task_db.clear_pipeline_boost_flag.assert_awaited_once_with(
        "pool_exit_commit_failure", session=close_session
    )
    metrics.increment_sells_executed.assert_not_awaited()
    metrics.increment_executor_errors.assert_not_awaited()
    metrics.increment_critical_errors.assert_awaited_once_with(
        "sell_post_send_reconciliation_failure"
    )
    assert resolver.calls == [("pool_exit_commit_failure", "mint_exit_commit_failure")]

    status_updates = [
        call.args
        for call in mock_db_core._execute_query_async.await_args_list
        if "UPDATE open_positions" in call.args[0]
    ]
    assert len(status_updates) == 1
    assert status_updates[0][1] == (
        monitor_module.POSITION_STATUS_EXIT_AMBIGUOUS,
        20,
    )
    # Symmetric to the boost-clear-failure test: post-send-ambiguity
    # persistence must bump retry_count so the EXIT_AMBIGUOUS retry sweeper
    # has a bounded path.
    assert (
        "retry_count" in status_updates[0][0]
    ), "EXIT_AMBIGUOUS persistence must bump retry_count to bound retry loop"


@pytest.mark.asyncio
async def test_process_positions_real_logger_path_counts_sell_metric_once(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real logger + monitor wiring should emit one sell-success metric."""
    mark_session = MagicMock(name="mark_session")
    close_session = MagicMock(name="close_session")
    mock_db_core.transaction_session.side_effect = [
        _async_cm(mark_session),
        _async_cm(close_session),
    ]

    resolver = _Resolver(Decimal("2.10"))
    task, task_db, registry, _trade_logger, metrics = _make_task(
        mock_db_core=mock_db_core,
        price_resolver=resolver,
    )

    monkeypatch.setattr(monitor_module, "POSITION_CLOSE_GRACE_PERIOD_MINUTES", 0)

    task_db.insert_executed_trade = AsyncMock(return_value=901)

    price_oracle = MagicMock()
    price_oracle.lamports_to_usd = AsyncMock(return_value=Decimal("0.001"))
    bankroll = MagicMock()
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementBooked(new_balance=Decimal("1003.149"))
    )
    task.trade_logger = ExecutedTradesLogger(
        _Cfg(),
        task_db,
        bankroll,
        price_oracle,
        metrics,
    )

    candidate_position = {
        "id": 21,
        "pool_address": "pool_exit_real_logger_metric",
        "token_mint_address": "mint_exit_real_logger_metric",
        "entry_qty": Decimal("1.5"),
        "entry_price_usd": Decimal("1.0"),
        "settlement_mint": USDC_MINT_ADDRESS,
        "target_multiple": Decimal("2.0"),
        "opened_ts": datetime.now(timezone.utc) - timedelta(minutes=30),
        "max_hold_hours": 6,
        "expires_at": None,
    }
    pending_position = {**candidate_position, "status": "PENDING_EXIT"}

    task_db.get_and_lock_monitor_candidates.return_value = [candidate_position]

    async def _query_side_effect(
        query: str,
        params: tuple[Any, ...] | None = None,
        *,
        fetch: str | None = None,
    ) -> Any:
        if "status = 'PENDING_EXIT'" in query:
            return [pending_position]
        if "FROM pools" in query:
            return {"program_id": "prog_direct", "quote_mint": "USDC_MINT"}
        raise AssertionError(
            f"Unexpected query in monitor real-logger metrics test: {query}"
        )

    mock_db_core._execute_query_async = AsyncMock(side_effect=_query_side_effect)

    with patch(
        "helios.trading.logger.send_telegram_notification",
        new_callable=AsyncMock,
        return_value=True,
    ):
        await task._process_positions_with_lock()

    task.execution_handler.execute_sell.assert_awaited_once()
    task_db.insert_executed_trade.assert_awaited_once()
    bankroll.commit_trade_settlement.assert_awaited_once_with(
        Decimal("3.149"), session=close_session
    )
    registry.mark_closed.assert_awaited_once_with(21, "SOLD", session=close_session)
    metrics.increment_critical_errors.assert_not_awaited()
    metrics.increment_sells_executed.assert_awaited_once()


@pytest.mark.asyncio
async def test_process_positions_pre_send_metric_failure_still_marks_error(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A sell_failed metric outage must not crash the joined pre-send failure flow."""
    mark_session = MagicMock(name="mark_session")
    mock_db_core.transaction_session.side_effect = [_async_cm(mark_session)]

    resolver = _Resolver(Decimal("2.10"))
    task, task_db, registry, trade_logger, metrics = _make_task(
        mock_db_core=mock_db_core,
        price_resolver=resolver,
    )

    candidate_position = {
        "id": 24,
        "pool_address": "pool_exit_pre_send_metric",
        "token_mint_address": "mint_exit_pre_send_metric",
        "entry_qty": Decimal("1.5"),
        "entry_price_usd": Decimal("1.0"),
        "settlement_mint": USDC_MINT_ADDRESS,
        "target_multiple": Decimal("2.0"),
        "opened_ts": datetime.now(timezone.utc) - timedelta(minutes=30),
        "max_hold_hours": 6,
        "expires_at": None,
    }
    pending_position = {**candidate_position, "status": "PENDING_EXIT"}

    task_db.get_and_lock_monitor_candidates.return_value = [candidate_position]
    task.execution_handler.execute_sell = AsyncMock(side_effect=RuntimeError("boom"))
    metrics.increment_executor_errors = AsyncMock(
        side_effect=RuntimeError("metric down")
    )

    async def _query_side_effect(
        query: str,
        params: tuple[Any, ...] | None = None,
        *,
        fetch: str | None = None,
    ) -> Any:
        if "status = 'PENDING_EXIT'" in query:
            return [pending_position]
        if "UPDATE open_positions" in query:
            return None
        if "FROM pools" in query:
            return {"program_id": "prog_direct", "quote_mint": "USDC_MINT"}
        raise AssertionError(
            f"Unexpected query in monitor pre-send metric-failure test: {query}"
        )

    mock_db_core._execute_query_async = AsyncMock(side_effect=_query_side_effect)

    await task._process_positions_with_lock()

    task_db.update_position_status.assert_awaited_once_with(
        24, "PENDING_EXIT", session=mark_session
    )
    task.execution_handler.execute_sell.assert_awaited_once()
    trade_logger.log_sell.assert_not_awaited()
    registry.mark_closed.assert_not_awaited()
    metrics.increment_executor_errors.assert_awaited_once_with("sell_failed")
    metrics.increment_critical_errors.assert_not_awaited()

    status_updates = [
        call.args
        for call in mock_db_core._execute_query_async.await_args_list
        if "UPDATE open_positions" in call.args[0]
    ]
    assert len(status_updates) == 1
    assert "SET status = 'ERROR'" in status_updates[0][0]
    assert status_updates[0][1] == (24,)


@pytest.mark.asyncio
async def test_process_positions_malformed_candidate_does_not_block_later_exit(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One malformed monitor candidate should not poison later exitable positions."""
    mark_session = MagicMock(name="mark_session")
    close_session = MagicMock(name="close_session")
    mock_db_core.transaction_session.side_effect = [
        _async_cm(mark_session),
        _async_cm(close_session),
    ]

    resolver = _Resolver(Decimal("2.10"))
    task, task_db, registry, trade_logger, metrics = _make_task(
        mock_db_core=mock_db_core,
        price_resolver=resolver,
    )

    monkeypatch.setattr(monitor_module, "POSITION_CLOSE_GRACE_PERIOD_MINUTES", 0)

    bad_candidate = {
        "id": 30,
        "pool_address": "pool_bad_candidate",
        "token_mint_address": "mint_bad_candidate",
        "entry_qty": Decimal("1.5"),
        "target_multiple": Decimal("2.0"),
        "opened_ts": datetime.now(timezone.utc) - timedelta(minutes=30),
        "max_hold_hours": 6,
        "expires_at": None,
    }
    good_candidate = {
        "id": 31,
        "pool_address": "pool_good_candidate",
        "token_mint_address": "mint_good_candidate",
        "entry_qty": Decimal("1.5"),
        "entry_price_usd": Decimal("1.0"),
        "settlement_mint": USDC_MINT_ADDRESS,
        "target_multiple": Decimal("2.0"),
        "opened_ts": datetime.now(timezone.utc) - timedelta(minutes=30),
        "max_hold_hours": 6,
        "expires_at": None,
    }
    pending_position = {**good_candidate, "status": "PENDING_EXIT"}

    task_db.get_and_lock_monitor_candidates.return_value = [
        bad_candidate,
        good_candidate,
    ]

    async def _query_side_effect(
        query: str,
        params: tuple[Any, ...] | None = None,
        *,
        fetch: str | None = None,
    ) -> Any:
        if "status = 'PENDING_EXIT'" in query:
            return [pending_position]
        if "FROM pools" in query:
            return {"program_id": "prog_direct", "quote_mint": "USDC_MINT"}
        raise AssertionError(f"Unexpected query in malformed-candidate test: {query}")

    mock_db_core._execute_query_async = AsyncMock(side_effect=_query_side_effect)

    await task._process_positions_with_lock()

    task_db.update_position_status.assert_awaited_once_with(
        31, "PENDING_EXIT", session=mark_session
    )
    task.execution_handler.execute_sell.assert_awaited_once_with(
        input_mint="mint_good_candidate",
        output_mint=USDC_MINT_ADDRESS,
        qty_lamports=1_500_000,
        context_id="Pos_31",
        pool_address="pool_good_candidate",
        program_id="prog_direct",
    )
    trade_logger.log_sell.assert_awaited_once_with(
        {
            "tx_sig": "SELL_TX_OK",
            "qty_in": "1.5",
            "qty_out": "3.15",
            "fee_lamports": 12_000,
            "price_usd": "2.10",
        },
        pending_position,
        session=close_session,
    )
    registry.mark_closed.assert_awaited_once_with(31, "SOLD", session=close_session)


@pytest.mark.asyncio
async def test_process_error_retries_unexpected_failure_does_not_block_later_retry(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One unexpected sweeper failure should not block later stuck exits in the same pass."""
    close_session = MagicMock(name="close_session")
    mock_db_core.transaction_session.return_value = _async_cm(close_session)

    resolver = _Resolver(Decimal("2.10"))
    task, task_db, registry, trade_logger, metrics = _make_task(
        mock_db_core=mock_db_core,
        price_resolver=resolver,
    )

    monkeypatch.setattr(monitor_module, "POSITION_CLOSE_GRACE_PERIOD_MINUTES", 0)

    failed_position = {
        "id": 40,
        "status": "ERROR",
        "retry_count": 0,
        "pool_address": "pool_retry_bad",
        "token_mint_address": "mint_retry_bad",
        "entry_qty": Decimal("1.5"),
        "entry_price_usd": Decimal("1.0"),
        "settlement_mint": USDC_MINT_ADDRESS,
    }
    pending_position = {
        "id": 41,
        "status": "PENDING_EXIT",
        "retry_count": 999,
        "pool_address": "pool_retry_good",
        "token_mint_address": "mint_retry_good",
        "entry_qty": Decimal("1.5"),
        "entry_price_usd": Decimal("1.0"),
        "settlement_mint": USDC_MINT_ADDRESS,
    }

    async def _query_side_effect(
        query: str,
        params: tuple[Any, ...] | None = None,
        *,
        fetch: str | None = None,
    ) -> Any:
        if (
            "WHERE status IN ('ERROR', 'PENDING_EXIT'" in query
            and "EXIT_AMBIGUOUS" in query
        ):
            return [failed_position, pending_position]
        if "FROM pools" in query:
            if params == ("pool_retry_good",):
                return {"program_id": "prog_direct", "quote_mint": "USDC_MINT"}
            raise AssertionError(f"Unexpected pool lookup params: {params}")
        raise AssertionError(f"Unexpected query in error-retry isolation test: {query}")

    mock_db_core._execute_query_async = AsyncMock(side_effect=_query_side_effect)

    real_execute_sell = task._execute_sell

    async def _wrapped_execute_sell(pos: dict[str, Any], reason: str) -> bool:
        if pos["id"] == 40:
            raise RuntimeError("sell boom")
        return await real_execute_sell(pos, reason)

    task._execute_sell = AsyncMock(side_effect=_wrapped_execute_sell)

    await task._process_error_retries()

    assert task._execute_sell.await_count == 2
    task._execute_sell.assert_any_await(failed_position, "error_retry")
    task._execute_sell.assert_any_await(pending_position, "pending_retry")
    task.execution_handler.execute_sell.assert_awaited_once_with(
        input_mint="mint_retry_good",
        output_mint=USDC_MINT_ADDRESS,
        qty_lamports=1_500_000,
        context_id="Pos_41",
        pool_address="pool_retry_good",
        program_id="prog_direct",
    )
    trade_logger.log_sell.assert_awaited_once_with(
        {
            "tx_sig": "SELL_TX_OK",
            "qty_in": "1.5",
            "qty_out": "3.15",
            "fee_lamports": 12_000,
            "price_usd": "2.10",
        },
        pending_position,
        session=close_session,
    )
    registry.mark_closed.assert_awaited_once_with(41, "SOLD", session=close_session)
    metrics.increment_critical_errors.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_positions_real_logger_duplicate_sell_stays_metric_idempotent(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A duplicate SELL log should still close safely without emitting new success signals."""
    mark_session = MagicMock(name="mark_session")
    close_session = MagicMock(name="close_session")
    mock_db_core.transaction_session.side_effect = [
        _async_cm(mark_session),
        _async_cm(close_session),
    ]

    resolver = _Resolver(Decimal("2.10"))
    task, task_db, registry, _trade_logger, metrics = _make_task(
        mock_db_core=mock_db_core,
        price_resolver=resolver,
    )

    monkeypatch.setattr(monitor_module, "POSITION_CLOSE_GRACE_PERIOD_MINUTES", 0)

    task_db.insert_executed_trade = AsyncMock(return_value=None)

    price_oracle = MagicMock()
    price_oracle.lamports_to_usd = AsyncMock(return_value=Decimal("0.001"))
    bankroll = MagicMock()
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementBooked(new_balance=Decimal("1003.149"))
    )
    metrics.increment_sells_executed = AsyncMock(return_value=None)
    metrics.add_pnl = AsyncMock(return_value=None)
    metrics.increment_trades_in_profit = AsyncMock(return_value=None)
    metrics.increment_trades_in_loss = AsyncMock(return_value=None)
    metrics.increment_critical_errors = AsyncMock(return_value=None)
    task.trade_logger = ExecutedTradesLogger(
        _Cfg(),
        task_db,
        bankroll,
        price_oracle,
        metrics,
    )

    candidate_position = {
        "id": 22,
        "pool_address": "pool_exit_duplicate_sell",
        "token_mint_address": "mint_exit_duplicate_sell",
        "entry_qty": Decimal("1.5"),
        "entry_price_usd": Decimal("1.0"),
        "settlement_mint": USDC_MINT_ADDRESS,
        "target_multiple": Decimal("2.0"),
        "opened_ts": datetime.now(timezone.utc) - timedelta(minutes=30),
        "max_hold_hours": 6,
        "expires_at": None,
    }
    pending_position = {**candidate_position, "status": "PENDING_EXIT"}

    task_db.get_and_lock_monitor_candidates.return_value = [candidate_position]

    async def _query_side_effect(
        query: str,
        params: tuple[Any, ...] | None = None,
        *,
        fetch: str | None = None,
    ) -> Any:
        if "status = 'PENDING_EXIT'" in query:
            return [pending_position]
        if "FROM pools" in query:
            return {"program_id": "prog_direct", "quote_mint": "USDC_MINT"}
        raise AssertionError(
            f"Unexpected query in monitor duplicate-sell test: {query}"
        )

    mock_db_core._execute_query_async = AsyncMock(side_effect=_query_side_effect)

    with patch(
        "helios.trading.logger.send_telegram_notification",
        new_callable=AsyncMock,
        return_value=True,
    ) as telegram:
        await task._process_positions_with_lock()

    task.execution_handler.execute_sell.assert_awaited_once()
    task_db.insert_executed_trade.assert_awaited_once()
    bankroll.commit_trade_settlement.assert_not_awaited()
    registry.mark_closed.assert_awaited_once_with(22, "SOLD", session=close_session)
    metrics.increment_sells_executed.assert_not_awaited()
    metrics.add_pnl.assert_not_awaited()
    metrics.increment_trades_in_profit.assert_not_awaited()
    metrics.increment_trades_in_loss.assert_not_awaited()
    metrics.increment_critical_errors.assert_not_awaited()
    telegram.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_positions_real_logger_metric_failure_still_closes_cleanly(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A SELL logger success-metric failure should not trigger EXIT_AMBIGUOUS."""
    mark_session = MagicMock(name="mark_session")
    close_session = MagicMock(name="close_session")
    mock_db_core.transaction_session.side_effect = [
        _async_cm(mark_session),
        _async_cm(close_session),
    ]

    resolver = _Resolver(Decimal("2.10"))
    task, task_db, registry, _trade_logger, metrics = _make_task(
        mock_db_core=mock_db_core,
        price_resolver=resolver,
    )

    monkeypatch.setattr(monitor_module, "POSITION_CLOSE_GRACE_PERIOD_MINUTES", 0)

    task_db.insert_executed_trade = AsyncMock(return_value=1)

    price_oracle = MagicMock()
    price_oracle.lamports_to_usd = AsyncMock(return_value=Decimal("0.001"))
    bankroll = MagicMock()
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementBooked(new_balance=Decimal("1003.149"))
    )
    metrics.increment_sells_executed = AsyncMock(
        side_effect=RuntimeError("metric down")
    )
    metrics.add_pnl = AsyncMock(return_value=None)
    metrics.increment_trades_in_profit = AsyncMock(return_value=None)
    metrics.increment_trades_in_loss = AsyncMock(return_value=None)
    metrics.increment_critical_errors = AsyncMock(return_value=None)
    task.trade_logger = ExecutedTradesLogger(
        _Cfg(),
        task_db,
        bankroll,
        price_oracle,
        metrics,
    )

    candidate_position = {
        "id": 23,
        "pool_address": "pool_exit_metric_sell",
        "token_mint_address": "mint_exit_metric_sell",
        "entry_qty": Decimal("1.5"),
        "entry_price_usd": Decimal("1.0"),
        "settlement_mint": USDC_MINT_ADDRESS,
        "target_multiple": Decimal("2.0"),
        "opened_ts": datetime.now(timezone.utc) - timedelta(minutes=30),
        "max_hold_hours": 6,
        "expires_at": None,
    }
    pending_position = {**candidate_position, "status": "PENDING_EXIT"}

    task_db.get_and_lock_monitor_candidates.return_value = [candidate_position]

    async def _query_side_effect(
        query: str,
        params: tuple[Any, ...] | None = None,
        *,
        fetch: str | None = None,
    ) -> Any:
        if "status = 'PENDING_EXIT'" in query:
            return [pending_position]
        if "FROM pools" in query:
            return {"program_id": "prog_direct", "quote_mint": "USDC_MINT"}
        raise AssertionError(
            f"Unexpected query in monitor metric-failure test: {query}"
        )

    mock_db_core._execute_query_async = AsyncMock(side_effect=_query_side_effect)

    with patch(
        "helios.trading.logger.send_telegram_notification",
        new_callable=AsyncMock,
        return_value=True,
    ):
        await task._process_positions_with_lock()

    task.execution_handler.execute_sell.assert_awaited_once()
    task_db.insert_executed_trade.assert_awaited_once()
    bankroll.commit_trade_settlement.assert_awaited_once_with(
        Decimal("3.149"), session=close_session
    )
    registry.mark_closed.assert_awaited_once_with(23, "SOLD", session=close_session)
    metrics.increment_critical_errors.assert_not_awaited()
