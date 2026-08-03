"""Unit tests for PriceMonitorTask exit and retry behavior."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest

import helios.trading.tasks.monitor as monitor_module
from helios.constants import (
    LAMPORTS_PER_SOL,
    USDC_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.pricing.price_resolver import PriceResolver
from helios.trading.logger import ExecutedTradesLogger
from helios.trading.result_types import SettlementBooked
from helios.trading.tasks.monitor import PriceMonitorTask
from helios.trading.wallet import WalletBalanceSnapshot


class _BrokenLogger:
    """Logger stub that raises for every log emission."""

    def debug(self, *args: object, **kwargs: object) -> None:
        raise RuntimeError("logger on fire")

    def info(self, *args: object, **kwargs: object) -> None:
        raise RuntimeError("logger on fire")

    def warning(self, *args: object, **kwargs: object) -> None:
        raise RuntimeError("logger on fire")

    def error(self, *args: object, **kwargs: object) -> None:
        raise RuntimeError("logger on fire")

    def critical(self, *args: object, **kwargs: object) -> None:
        raise RuntimeError("logger on fire")

    def exception(self, *args: object, **kwargs: object) -> None:
        raise RuntimeError("logger on fire")


def _async_cm(session_obj: object | None = None) -> MagicMock:
    session = session_obj if session_obj is not None else MagicMock(name="session")
    cm = MagicMock(name="async_cm")
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=None)
    return cm


def _make_config(**overrides: object) -> SimpleNamespace:
    defaults: dict[str, object] = {
        "SKIP_PRICE_FRESHNESS_CHECK": True,
        "ENABLE_SOL_INPUT": True,
        "SOL_QUOTED_TRADING_USE_DIRECT_EXITS": True,
        "SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING": True,
        "SWAP_PROVIDER": "direct",
        "SOL_USD_FALLBACK": Decimal("200.0"),
    }
    if overrides.get("ENABLE_SOL_INPUT") is False:
        defaults["SOL_QUOTED_TRADING_USE_DIRECT_EXITS"] = False
        defaults["SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING"] = False
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _make_task(
    *,
    config: SimpleNamespace | None = None,
    shutdown_event: asyncio.Event | None = None,
    wallet_cache: AsyncMock | None = None,
) -> tuple[PriceMonitorTask, MagicMock, AsyncMock, MagicMock, MagicMock, AsyncMock]:
    cfg = config or _make_config()
    event = shutdown_event or asyncio.Event()

    db_core = MagicMock()
    db_core.transaction_session.return_value = _async_cm()
    db_core._execute_query_async = AsyncMock(return_value=[])

    registry = AsyncMock()
    executor = MagicMock()
    executor.rpc_client = MagicMock()
    executor.rpc_pool = MagicMock()
    executor._decimals_cache = MagicMock()
    executor._decimals_cache.get_or_fetch = AsyncMock(return_value=6)

    trade_logger = AsyncMock()
    metrics = AsyncMock()

    task = PriceMonitorTask(
        cfg,
        db_core,
        registry,
        executor,
        trade_logger,
        metrics,
        price_resolver=None,
        shutdown_event=event,
        wallet_cache=wallet_cache,
    )
    return task, db_core, registry, executor, trade_logger, metrics


@pytest.mark.asyncio
async def test_run_executes_one_cycle_then_exits_on_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shutdown = asyncio.Event()
    task, *_ = _make_task(shutdown_event=shutdown)
    task._process_positions_with_lock = AsyncMock()
    task._maybe_refresh_portfolio_metrics = AsyncMock()

    async def _set_shutdown() -> None:
        shutdown.set()

    task._process_error_retries = AsyncMock(side_effect=_set_shutdown)

    await task.run()

    task._process_positions_with_lock.assert_awaited_once()
    task._process_error_retries.assert_awaited_once()
    task._maybe_refresh_portfolio_metrics.assert_awaited_once()


@pytest.mark.asyncio
async def test_run_timeout_path_continues_until_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercises the interruptible sleep TimeoutError path (no shutdown yet)."""
    shutdown = asyncio.Event()
    task, *_ = _make_task(shutdown_event=shutdown)
    task._process_positions_with_lock = AsyncMock()
    task._maybe_refresh_portfolio_metrics = AsyncMock()

    task._process_error_retries = AsyncMock()

    original_wait_for = asyncio.wait_for
    wait_calls = 0

    async def _fake_wait_for(awaitable: object, timeout: float) -> object:
        nonlocal wait_calls
        wait_calls += 1
        if wait_calls == 1:
            close = getattr(awaitable, "close", None)
            if callable(close):
                close()
            raise asyncio.TimeoutError()
        shutdown.set()
        return await original_wait_for(awaitable, timeout=0.0)

    monkeypatch.setattr(monitor_module.asyncio, "wait_for", _fake_wait_for)

    await task.run()

    assert task._process_positions_with_lock.await_count == 2
    assert task._process_error_retries.await_count == 2
    assert task._maybe_refresh_portfolio_metrics.await_count == 2


@pytest.mark.asyncio
async def test_run_exception_increments_critical_metric_and_sleeps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When a cycle errors, monitor records a critical error and backs off."""
    task, *_ = _make_task()

    async def _boom() -> None:
        task.running = False
        raise RuntimeError("boom")

    task._process_positions_with_lock = AsyncMock(side_effect=_boom)
    task._process_error_retries = AsyncMock()

    sleep_mock = AsyncMock(return_value=None)
    monkeypatch.setattr(monitor_module.asyncio, "sleep", sleep_mock)

    await task.run()

    task.metrics.increment_critical_errors.assert_awaited_once_with("monitor_error")
    sleep_mock.assert_awaited_once_with(5)


@pytest.mark.asyncio
async def test_run_exception_metric_failure_is_best_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A monitor-loop metric outage should not crash the run loop."""
    task, *_ = _make_task()

    async def _boom() -> None:
        raise RuntimeError("boom")

    task._process_positions_with_lock = AsyncMock(side_effect=_boom)
    task._process_error_retries = AsyncMock()
    task.metrics.increment_critical_errors = AsyncMock(
        side_effect=RuntimeError("metric down")
    )

    async def _sleep_and_stop(delay: float) -> None:
        task.running = False

    sleep_mock = AsyncMock(side_effect=_sleep_and_stop)
    monkeypatch.setattr(monitor_module.asyncio, "sleep", sleep_mock)

    await task.run()

    task.metrics.increment_critical_errors.assert_awaited_once_with("monitor_error")
    sleep_mock.assert_awaited_once_with(5)


@pytest.mark.asyncio
async def test_run_exception_logger_failure_still_records_metric_and_sleeps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Broken loop logging must not stop metric emission or backoff."""
    task, *_ = _make_task()
    task.logger = _BrokenLogger()

    async def _boom() -> None:
        raise RuntimeError("boom")

    task._process_positions_with_lock = AsyncMock(side_effect=_boom)
    task._process_error_retries = AsyncMock()

    async def _sleep_and_stop(delay: float) -> None:
        task.running = False

    sleep_mock = AsyncMock(side_effect=_sleep_and_stop)
    monkeypatch.setattr(monitor_module.asyncio, "sleep", sleep_mock)

    await task.run()

    task.metrics.increment_critical_errors.assert_awaited_once_with("monitor_error")
    sleep_mock.assert_awaited_once_with(5)


@pytest.mark.asyncio
async def test_refresh_portfolio_metrics_records_wallet_and_open_position_value() -> (
    None
):
    wallet_cache = AsyncMock()
    wallet_cache.get_balances = AsyncMock(
        return_value=WalletBalanceSnapshot(
            sol_lamports=2 * LAMPORTS_PER_SOL,
            stable_balances_lamports={
                USDC_MINT_ADDRESS: 50_000_000,
                USD1_MINT_ADDRESS: 25_000_000,
            },
        )
    )
    task, db_core, _registry, _executor, _trade_logger, metrics = _make_task(
        wallet_cache=wallet_cache
    )
    task.price_resolver = MagicMock()
    task.price_resolver.oracle = MagicMock()
    task.price_resolver.oracle.get_best_effort_sol_usd = AsyncMock(
        return_value=Decimal("100")
    )
    task._get_cached_price = AsyncMock(return_value=Decimal("12.5"))
    db_core._execute_query_async = AsyncMock(
        return_value=[
            {
                "id": 1,
                "pool_address": "pool-a",
                "token_mint_address": "mint-a",
                "entry_qty": "3",
            }
        ]
    )

    updated_at = datetime(2026, 4, 21, 12, 0, tzinfo=timezone.utc)
    await task._refresh_portfolio_metrics(updated_at=updated_at)

    metrics.record_portfolio_valuation.assert_awaited_once_with(
        total_value_usd=Decimal("312.5"),
        wallet_cash_value_usd=Decimal("275"),
        open_positions_value_usd=Decimal("37.5"),
        open_positions_total=1,
        open_positions_priced=1,
        open_positions_unpriced=0,
        is_degraded=False,
        updated_at=updated_at,
    )


@pytest.mark.asyncio
async def test_refresh_portfolio_metrics_keeps_partial_cash_when_sol_price_unavailable() -> (
    None
):
    wallet_cache = AsyncMock()
    wallet_cache.get_balances = AsyncMock(
        return_value=WalletBalanceSnapshot(
            sol_lamports=LAMPORTS_PER_SOL,
            stable_balances_lamports={USDC_MINT_ADDRESS: 50_000_000},
        )
    )
    task, db_core, _registry, _executor, _trade_logger, metrics = _make_task(
        wallet_cache=wallet_cache
    )
    task.price_resolver = MagicMock()
    task.price_resolver.oracle = MagicMock()
    task.price_resolver.oracle.get_best_effort_sol_usd = AsyncMock(return_value=None)
    task._get_cached_price = AsyncMock(side_effect=[Decimal("20"), None])
    db_core._execute_query_async = AsyncMock(
        return_value=[
            {
                "id": 1,
                "pool_address": "pool-a",
                "token_mint_address": "mint-a",
                "entry_qty": "1",
            },
            {
                "id": 2,
                "pool_address": "pool-b",
                "token_mint_address": "mint-b",
                "entry_qty": "2",
            },
        ]
    )

    updated_at = datetime(2026, 4, 21, 12, 5, tzinfo=timezone.utc)
    await task._refresh_portfolio_metrics(updated_at=updated_at)

    metrics.record_portfolio_valuation.assert_awaited_once_with(
        total_value_usd=Decimal("70"),
        wallet_cash_value_usd=Decimal("50"),
        open_positions_value_usd=Decimal("20"),
        open_positions_total=2,
        open_positions_priced=1,
        open_positions_unpriced=1,
        is_degraded=True,
        updated_at=updated_at,
    )


@pytest.mark.asyncio
async def test_refresh_portfolio_metrics_without_wallet_falls_back_to_positions_only() -> (
    None
):
    task, db_core, _registry, _executor, _trade_logger, metrics = _make_task()
    task._get_cached_price = AsyncMock(return_value=Decimal("8.5"))
    db_core._execute_query_async = AsyncMock(
        return_value=[
            {
                "id": 1,
                "pool_address": "pool-a",
                "token_mint_address": "mint-a",
                "entry_qty": "2",
            }
        ]
    )

    updated_at = datetime(2026, 4, 21, 12, 10, tzinfo=timezone.utc)
    await task._refresh_portfolio_metrics(updated_at=updated_at)

    metrics.record_portfolio_valuation.assert_awaited_once_with(
        total_value_usd=Decimal("17"),
        wallet_cash_value_usd=None,
        open_positions_value_usd=Decimal("17"),
        open_positions_total=1,
        open_positions_priced=1,
        open_positions_unpriced=0,
        is_degraded=True,
        updated_at=updated_at,
    )


@pytest.mark.asyncio
async def test_maybe_refresh_portfolio_metrics_throttles_and_records_failure_fallback() -> (
    None
):
    task, _db_core, _registry, _executor, _trade_logger, metrics = _make_task(
        config=_make_config(PROMETHEUS_PORTFOLIO_METRICS_INTERVAL_SECONDS=60)
    )
    task._refresh_portfolio_metrics = AsyncMock(side_effect=RuntimeError("boom"))

    await task._maybe_refresh_portfolio_metrics()
    first_call_args = metrics.record_portfolio_valuation.await_args

    await task._maybe_refresh_portfolio_metrics()

    assert task._refresh_portfolio_metrics.await_count == 1
    metrics.record_portfolio_valuation.assert_awaited_once()
    assert first_call_args.kwargs["total_value_usd"] is None
    assert first_call_args.kwargs["wallet_cash_value_usd"] is None
    assert first_call_args.kwargs["open_positions_value_usd"] is None
    assert first_call_args.kwargs["open_positions_total"] is None
    assert first_call_args.kwargs["open_positions_priced"] is None
    assert first_call_args.kwargs["open_positions_unpriced"] is None
    assert first_call_args.kwargs["is_degraded"] is True


@pytest.mark.asyncio
async def test_process_positions_marks_pending_then_executes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task, db_core, registry, executor, trade_logger, metrics = _make_task()

    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    db = AsyncMock()
    db.get_and_lock_monitor_candidates = AsyncMock(
        return_value=[
            {"id": 1, "pool_address": "pool1"},
            {"id": 2, "pool_address": "pool2"},
        ]
    )
    db.update_position_status = AsyncMock()
    task.db = db

    task._should_exit = AsyncMock(side_effect=["take_profit_2.00x", None])
    task._execute_sell = AsyncMock()

    db_core._execute_query_async = AsyncMock(return_value=[{"id": 1}, {"id": 3}])

    await task._process_positions_with_lock()

    db.update_position_status.assert_awaited_once_with(
        1, "PENDING_EXIT", session=session
    )
    assert task._execute_sell.await_count == 2


@pytest.mark.asyncio
async def test_process_positions_continues_after_single_execute_sell_failure() -> None:
    """One unexpected sell failure should not stop later pending exits in the batch."""
    task, db_core, registry, executor, trade_logger, metrics = _make_task()

    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    db = AsyncMock()
    db.get_and_lock_monitor_candidates = AsyncMock(
        return_value=[
            {"id": 1, "pool_address": "pool1"},
            {"id": 2, "pool_address": "pool2"},
        ]
    )
    db.update_position_status = AsyncMock()
    task.db = db

    task._should_exit = AsyncMock(
        side_effect=["take_profit_2.00x", "take_profit_2.00x"]
    )
    task._execute_sell = AsyncMock(side_effect=[RuntimeError("sell boom"), None])

    db_core._execute_query_async = AsyncMock(return_value=[{"id": 1}, {"id": 2}])

    await task._process_positions_with_lock()

    assert db.update_position_status.await_count == 2
    assert task._execute_sell.await_count == 2
    assert task._execute_sell.await_args_list[1].args == (
        {"id": 2},
        "exit_condition_met",
    )


@pytest.mark.asyncio
async def test_process_positions_continues_after_single_should_exit_failure() -> None:
    """One malformed candidate row should not stop later mark-phase exits in the batch."""
    task, db_core, registry, executor, trade_logger, metrics = _make_task()

    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    db = AsyncMock()
    db.get_and_lock_monitor_candidates = AsyncMock(
        return_value=[
            {"id": 1, "pool_address": "pool_bad"},
            {"id": 2, "pool_address": "pool_good"},
        ]
    )
    db.update_position_status = AsyncMock()
    task.db = db

    task._should_exit = AsyncMock(
        side_effect=[RuntimeError("shape boom"), "take_profit"]
    )
    task._execute_sell = AsyncMock()

    db_core._execute_query_async = AsyncMock(return_value=[{"id": 2}])

    await task._process_positions_with_lock()

    db.update_position_status.assert_awaited_once_with(
        2, "PENDING_EXIT", session=session
    )
    task._execute_sell.assert_awaited_once_with({"id": 2}, "exit_condition_met")


@pytest.mark.asyncio
async def test_should_exit_time_based_expiry() -> None:
    task, *_ = _make_task()

    position = {
        "id": 1,
        "expires_at": datetime.now(timezone.utc) - timedelta(seconds=1),
        "opened_ts": None,
        "max_hold_hours": None,
        "target_multiple": Decimal("2"),
        "entry_price_usd": Decimal("1"),
        "pool_address": "pool",
        "token_mint_address": "mint",
    }
    assert await task._should_exit(position) == "max_hold_time_reached"


@pytest.mark.asyncio
async def test_should_exit_uses_persisted_route_specific_hold_hours() -> None:
    """Monitor interprets route-specific persisted hold hours like defaults."""

    task, *_ = _make_task()

    position = {
        "id": 1,
        "expires_at": None,
        "opened_ts": datetime.now(timezone.utc) - timedelta(hours=2, seconds=1),
        "max_hold_hours": 2,
        "target_multiple": Decimal("3.5"),
        "entry_price_usd": Decimal("1"),
        "pool_address": "pool",
        "token_mint_address": "mint",
    }

    assert await task._should_exit(position) == "max_hold_time_reached"


@pytest.mark.asyncio
async def test_should_exit_invalid_max_hold_hours_does_not_crash() -> None:
    """Bad `max_hold_hours` values should not crash expiry calculation."""
    task, *_ = _make_task()

    position = {
        "id": 1,
        "expires_at": None,
        "opened_ts": datetime.now(timezone.utc),
        "max_hold_hours": "not_an_int",
        "target_multiple": None,
        "entry_price_usd": Decimal("1"),
        "pool_address": "pool",
        "token_mint_address": "mint",
    }

    assert await task._should_exit(position) is None


@pytest.mark.asyncio
async def test_should_exit_waits_for_enrichment_when_target_missing() -> None:
    task, *_ = _make_task()
    task._get_cached_price = AsyncMock(return_value=100.0)
    position = {
        "id": 1,
        "expires_at": None,
        "opened_ts": datetime.now(timezone.utc),
        "max_hold_hours": 100,
        "target_multiple": None,
        "entry_price_usd": Decimal("1.0"),
        "pool_address": "pool",
        "token_mint_address": "mint",
    }
    assert await task._should_exit(position) is None


@pytest.mark.asyncio
async def test_should_exit_take_profit() -> None:
    task, *_ = _make_task()
    task._get_cached_price = AsyncMock(return_value=Decimal("2.0"))
    position = {
        "id": 1,
        "expires_at": None,
        "opened_ts": None,
        "max_hold_hours": None,
        "target_multiple": Decimal("2"),
        "entry_price_usd": Decimal("1"),
        "pool_address": "pool",
        "token_mint_address": "mint",
    }
    assert await task._should_exit(position) == "take_profit_2.00x"


@pytest.mark.asyncio
async def test_should_exit_returns_none_when_price_unavailable() -> None:
    """If price is unavailable, the monitor does not exit the position."""
    task, *_ = _make_task()
    task._get_cached_price = AsyncMock(return_value=None)
    position = {
        "id": 1,
        "expires_at": None,
        "opened_ts": None,
        "max_hold_hours": None,
        "target_multiple": Decimal("2"),
        "entry_price_usd": Decimal("1"),
        "pool_address": "pool",
        "token_mint_address": "mint",
    }
    assert await task._should_exit(position) is None


@pytest.mark.asyncio
async def test_should_exit_stop_loss(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(monitor_module, "STOP_LOSS_PCT", 0.40)  # 40% stop loss
    task, *_ = _make_task(config=_make_config(ENABLE_STOP_LOSS_EXITS=True))
    task._get_cached_price = AsyncMock(return_value=Decimal("0.5"))
    position = {
        "id": 1,
        "expires_at": None,
        "opened_ts": None,
        "max_hold_hours": None,
        "target_multiple": Decimal("10"),
        "entry_price_usd": Decimal("1"),
        "pool_address": "pool",
        "token_mint_address": "mint",
    }
    reason = await task._should_exit(position)
    assert reason is not None
    assert reason.startswith("stop_loss_")


@pytest.mark.asyncio
async def test_should_exit_stop_loss_when_stop_loss_pct_is_decimal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stop-loss logic triggers when types are compatible (exercise branch)."""
    monkeypatch.setattr(monitor_module, "STOP_LOSS_PCT", Decimal("0.50"))
    task, *_ = _make_task(config=_make_config(ENABLE_STOP_LOSS_EXITS=True))
    task._get_cached_price = AsyncMock(return_value=Decimal("0.40"))
    position = {
        "id": 1,
        "expires_at": None,
        "opened_ts": None,
        "max_hold_hours": None,
        "target_multiple": Decimal("10"),
        "entry_price_usd": Decimal("1"),
        "pool_address": "pool",
        "token_mint_address": "mint",
    }
    reason = await task._should_exit(position)
    assert reason is not None
    assert reason.startswith("stop_loss_")


@pytest.mark.asyncio
async def test_execute_sell_skips_when_lamports_non_positive() -> None:
    task, *_ = _make_task()
    task.execution_handler = MagicMock()
    task.execution_handler.execute_sell = AsyncMock()

    ok = await task._execute_sell(
        {
            "id": 1,
            "pool_address": "pool",
            "token_mint_address": "mint",
            "entry_qty": "0",
        },
        "reason",
    )
    assert ok is False
    task.execution_handler.execute_sell.assert_not_called()


@pytest.mark.asyncio
async def test_execute_sell_sol_exit_enriches_receipt_and_closes_position() -> None:
    task, db_core, registry, executor, trade_logger, metrics = _make_task(
        config=_make_config(
            ENABLE_SOL_INPUT=True,
            SWAP_PROVIDER="direct",
            SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=True,
            SOL_QUOTED_TRADING_USE_DIRECT_EXITS=True,
        )
    )
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    task.db = AsyncMock()
    task.db.extend_pipeline_boost_flag = AsyncMock()
    task.db.clear_pipeline_boost_flag = AsyncMock()

    db_core._execute_query_async = AsyncMock(
        side_effect=[
            {"program_id": "prog", "quote_mint": WSOL_MINT_ADDRESS},  # pool metadata
        ]
    )

    task.execution_handler = MagicMock()
    task.execution_handler.execute_sol_sell = AsyncMock(
        return_value={
            "tx_sig": "sig123",
            "price_usd": Decimal("0"),
            "qty_in": Decimal("1.5"),
            "qty_out": Decimal("2.0"),
            "fee_lamports": 5_000,
            "input_mint": "mint",
            "output_mint": WSOL_MINT_ADDRESS,
            "slippage_bps": 100,
        }
    )
    task.price_resolver = MagicMock()
    task.price_resolver.oracle = MagicMock()
    task.price_resolver.oracle.get_best_effort_sol_usd = AsyncMock(
        return_value=Decimal("275.0")
    )
    task.price_resolver.oracle.get_sol_usd_display = AsyncMock(
        return_value=Decimal("175.5")
    )

    position = {
        "id": 10,
        "pool_address": "pool",
        "token_mint_address": "mint",
        "entry_qty": "1.5",
        "entry_fx_rate": Decimal("250.0"),
    }

    ok = await task._execute_sell(position, "reason")
    assert ok is True

    task.execution_handler.execute_sol_sell.assert_awaited_once_with(
        input_mint="mint",
        qty_lamports=1_500_000,
        context_id="Pos_10",
        pool_address="pool",
        program_id="prog",
        sol_price_usd=Decimal("275.0"),
        fx_estimated=False,
    )
    executor._decimals_cache.get_or_fetch.assert_awaited_once_with(
        "mint", executor.rpc_pool
    )
    trade_logger.log_sell.assert_awaited_once()
    registry.mark_closed.assert_awaited_once_with(10, "SOLD", session=session)
    metrics.increment_sells_executed.assert_not_awaited()

    receipt = trade_logger.log_sell.call_args.args[0]
    assert receipt["tx_sig"] == "sig123"
    # USD price = (qty_out * SOL/USD) / qty_in = (2.0 * 275) / 1.5. Compute the
    # expectation with the same division so the assertion holds regardless of
    # the active decimal context precision (helios.utils.price_liquidity sets
    # getcontext().prec = 60 at import time when it is in the import graph).
    assert receipt["price_usd"] == (Decimal("2.0") * Decimal("275.0")) / Decimal("1.5")
    assert receipt["fx_rate"] == Decimal("275.0")
    assert receipt["fx_estimated"] is False

    if monitor_module.OPEN_POSITION_STATE_FLOOR_ENABLED:
        if monitor_module.POSITION_CLOSE_GRACE_PERIOD_MINUTES > 0:
            task.db.extend_pipeline_boost_flag.assert_awaited_once()
        else:
            task.db.clear_pipeline_boost_flag.assert_awaited_once()


@pytest.mark.asyncio
async def test_execute_sell_sol_exit_uses_display_fallback_when_live_price_missing() -> (
    None
):
    task, db_core, registry, executor, trade_logger, metrics = _make_task(
        config=_make_config(
            ENABLE_SOL_INPUT=True,
            SWAP_PROVIDER="direct",
            SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=True,
            SOL_QUOTED_TRADING_USE_DIRECT_EXITS=True,
            SOL_USD_FALLBACK=Decimal("175.5"),
            SOL_USD_FALLBACK_DISPLAY=Decimal("175.5"),
        )
    )
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    task.db = AsyncMock()
    task.db.extend_pipeline_boost_flag = AsyncMock()
    task.db.clear_pipeline_boost_flag = AsyncMock()

    db_core._execute_query_async = AsyncMock(
        side_effect=[
            {"program_id": "prog", "quote_mint": WSOL_MINT_ADDRESS},
        ]
    )

    task.execution_handler = MagicMock()
    task.execution_handler.execute_sol_sell = AsyncMock(
        return_value={"tx_sig": "sig123"}
    )
    task.price_resolver = MagicMock()
    task.price_resolver.oracle = MagicMock()
    task.price_resolver.oracle.get_best_effort_sol_usd = AsyncMock(return_value=None)
    task.price_resolver.oracle.get_sol_usd_display = AsyncMock(
        return_value=Decimal("175.5")
    )

    position = {
        "id": 11,
        "pool_address": "pool",
        "token_mint_address": "mint",
        "entry_qty": "1.5",
    }

    ok = await task._execute_sell(position, "reason")
    assert ok is True

    task.execution_handler.execute_sol_sell.assert_awaited_once_with(
        input_mint="mint",
        qty_lamports=1_500_000,
        context_id="Pos_11",
        pool_address="pool",
        program_id="prog",
        sol_price_usd=Decimal("175.5"),
        fx_estimated=True,
    )
    trade_logger.log_sell.assert_awaited_once()
    registry.mark_closed.assert_awaited_once_with(11, "SOLD", session=session)
    metrics.increment_sells_executed.assert_not_awaited()

    receipt = trade_logger.log_sell.call_args.args[0]
    assert receipt["tx_sig"] == "sig123"
    assert receipt["fx_rate"] == Decimal("175.5")
    assert receipt["fx_estimated"] is True


@pytest.mark.asyncio
async def test_execute_sell_conversion_error_marks_error_and_increments_metrics() -> (
    None
):
    """Conversion errors (e.g., decimals lookup) mark the position ERROR."""
    task, db_core, *_ = _make_task()
    task.execution_handler = MagicMock()
    task.execution_handler.execute_sell = AsyncMock()

    task.executor._decimals_cache.get_or_fetch = AsyncMock(
        side_effect=RuntimeError("no decimals")
    )
    db_core._execute_query_async = AsyncMock(return_value=None)

    ok = await task._execute_sell(
        {
            "id": 1,
            "pool_address": "pool",
            "token_mint_address": "mint",
            "entry_qty": "1.0",
        },
        "reason",
    )

    assert ok is False
    assert "UPDATE open_positions" in db_core._execute_query_async.call_args.args[0]
    task.metrics.increment_executor_errors.assert_awaited_once_with("sell_failed")


@pytest.mark.asyncio
async def test_execute_sell_fx_metadata_attachment_failure_does_not_abort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FX enrichment failures should not prevent closing/logging the position."""
    task, db_core, registry, executor, trade_logger, metrics = _make_task(
        config=_make_config(ENABLE_SOL_INPUT=True, SWAP_PROVIDER="direct")
    )
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    monkeypatch.setattr(monitor_module, "POSITION_CLOSE_GRACE_PERIOD_MINUTES", 0)

    task.db = AsyncMock()
    task.db.extend_pipeline_boost_flag = AsyncMock()
    task.db.clear_pipeline_boost_flag = AsyncMock()

    db_core._execute_query_async = AsyncMock(
        return_value={"program_id": "prog", "quote_mint": WSOL_MINT_ADDRESS}
    )

    receipt_obj = object()
    task.execution_handler = MagicMock()
    task.execution_handler.execute_sol_sell = AsyncMock(return_value=receipt_obj)

    ok = await task._execute_sell(
        {
            "id": 10,
            "pool_address": "pool",
            "token_mint_address": "mint",
            "entry_qty": "1.5",
        },
        "reason",
    )

    assert ok is True
    trade_logger.log_sell.assert_awaited_once_with(receipt_obj, ANY, session=session)
    registry.mark_closed.assert_awaited_once_with(10, "SOLD", session=session)
    metrics.increment_sells_executed.assert_not_awaited()
    if monitor_module.OPEN_POSITION_STATE_FLOOR_ENABLED:
        task.db.clear_pipeline_boost_flag.assert_awaited_once()


@pytest.mark.asyncio
async def test_execute_sell_mocked_logger_success_does_not_emit_sell_metric() -> None:
    """The monitor should leave sell-success metric ownership to the logger."""
    task, db_core, registry, executor, trade_logger, metrics = _make_task(
        config=_make_config(ENABLE_SOL_INPUT=False, SWAP_PROVIDER="direct")
    )
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    task.db = AsyncMock()
    task.db.extend_pipeline_boost_flag = AsyncMock()
    task.db.clear_pipeline_boost_flag = AsyncMock()

    db_core._execute_query_async = AsyncMock(
        return_value={"program_id": "prog", "quote_mint": "USDC_MINT"}
    )

    task.execution_handler = MagicMock()
    task.execution_handler.execute_sell = AsyncMock(
        return_value={
            "tx_sig": "sell_tx_metrics",
            "qty_in": "1.0",
            "qty_out": "2.0",
            "fee_lamports": 10_000,
            "price_usd": "2.0",
        }
    )

    pos = {
        "id": 111,
        "pool_address": "pool",
        "token_mint_address": "mint",
        "entry_qty": "1.0",
        "settlement_mint": USDC_MINT_ADDRESS,
    }

    ok = await task._execute_sell(pos, "reason")

    assert ok is True
    task.execution_handler.execute_sell.assert_awaited_once_with(
        input_mint="mint",
        output_mint=USDC_MINT_ADDRESS,
        qty_lamports=1_000_000,
        context_id="Pos_111",
        pool_address="pool",
        program_id="prog",
    )
    trade_logger.log_sell.assert_awaited_once()
    registry.mark_closed.assert_awaited_once_with(111, "SOLD", session=session)
    metrics.increment_sells_executed.assert_not_awaited()
    metrics.increment_critical_errors.assert_not_awaited()

    status_updates = [
        call.args
        for call in db_core._execute_query_async.await_args_list
        if "UPDATE open_positions" in call.args[0]
    ]
    assert status_updates == []


@pytest.mark.asyncio
async def test_execute_sell_uses_stored_settlement_mint_for_usd1_exit() -> None:
    """Stable exits should prefer the persisted settlement rail over live pool defaults."""
    task, db_core, registry, executor, trade_logger, metrics = _make_task(
        config=_make_config(ENABLE_SOL_INPUT=False, SWAP_PROVIDER="direct")
    )
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    task.db = AsyncMock()
    task.db.extend_pipeline_boost_flag = AsyncMock()
    task.db.clear_pipeline_boost_flag = AsyncMock()

    db_core._execute_query_async = AsyncMock(
        return_value={"program_id": "prog", "quote_mint": USDC_MINT_ADDRESS}
    )

    task.execution_handler = MagicMock()
    task.execution_handler.execute_sell = AsyncMock(
        return_value={
            "tx_sig": "sell_tx_usd1",
            "qty_in": "1.0",
            "qty_out": "2.0",
            "fee_lamports": 10_000,
            "price_usd": "2.0",
        }
    )

    pos = {
        "id": 211,
        "pool_address": "pool",
        "token_mint_address": "mint",
        "entry_qty": "1.0",
        "settlement_mint": USD1_MINT_ADDRESS,
    }

    ok = await task._execute_sell(pos, "reason")

    assert ok is True
    task.execution_handler.execute_sell.assert_awaited_once_with(
        input_mint="mint",
        output_mint=USD1_MINT_ADDRESS,
        qty_lamports=1_000_000,
        context_id="Pos_211",
        pool_address="pool",
        program_id="prog",
    )
    trade_logger.log_sell.assert_awaited_once()


@pytest.mark.asyncio
async def test_execute_sell_keeps_legacy_stored_usdc_rail_even_if_pool_quote_is_usd1() -> (
    None
):
    """Legacy positions should continue exiting on their stored settlement rail."""
    task, db_core, registry, executor, trade_logger, metrics = _make_task(
        config=_make_config(ENABLE_SOL_INPUT=False, SWAP_PROVIDER="direct")
    )
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    task.db = AsyncMock()
    task.db.extend_pipeline_boost_flag = AsyncMock()
    task.db.clear_pipeline_boost_flag = AsyncMock()

    db_core._execute_query_async = AsyncMock(
        return_value={"program_id": "prog", "quote_mint": USD1_MINT_ADDRESS}
    )

    task.execution_handler = MagicMock()
    task.execution_handler.execute_sell = AsyncMock(
        return_value={
            "tx_sig": "sell_tx_legacy_usdc",
            "qty_in": "1.0",
            "qty_out": "2.0",
            "fee_lamports": 10_000,
            "price_usd": "2.0",
        }
    )

    pos = {
        "id": 212,
        "pool_address": "pool",
        "token_mint_address": "mint",
        "entry_qty": "1.0",
        "settlement_mint": USDC_MINT_ADDRESS,
    }

    ok = await task._execute_sell(pos, "reason")

    assert ok is True
    task.execution_handler.execute_sell.assert_awaited_once_with(
        input_mint="mint",
        output_mint=USDC_MINT_ADDRESS,
        qty_lamports=1_000_000,
        context_id="Pos_212",
        pool_address="pool",
        program_id="prog",
    )
    trade_logger.log_sell.assert_awaited_once()


@pytest.mark.asyncio
async def test_execute_sell_missing_stable_settlement_mint_fails_closed() -> None:
    """Stable exits must not silently normalize to a default rail when settlement data is missing."""
    task, db_core, registry, executor, trade_logger, metrics = _make_task(
        config=_make_config(ENABLE_SOL_INPUT=False, SWAP_PROVIDER="direct")
    )
    task.db = AsyncMock()
    db_core._execute_query_async = AsyncMock(
        return_value={"program_id": "prog", "quote_mint": USDC_MINT_ADDRESS}
    )

    task.execution_handler = MagicMock()
    task.execution_handler.execute_sell = AsyncMock()

    pos = {
        "id": 213,
        "pool_address": "pool",
        "token_mint_address": "mint",
        "entry_qty": "1.0",
        "settlement_mint": None,
    }

    ok = await task._execute_sell(pos, "reason")

    assert ok is False
    task.execution_handler.execute_sell.assert_not_awaited()
    registry.mark_closed.assert_not_awaited()
    trade_logger.log_sell.assert_not_awaited()
    metrics.increment_critical_errors.assert_awaited_once_with(
        "exit_missing_settlement_mint"
    )
    update_calls = [
        call
        for call in db_core._execute_query_async.await_args_list
        if "UPDATE open_positions" in call.args[0]
    ]
    assert len(update_calls) == 1
    assert update_calls[0].args[1] == (213,)


@pytest.mark.asyncio
async def test_execute_sell_empty_quote_mint_fails_closed_without_default() -> None:
    """Defensive fallback must not silently normalize a falsy quote_mint to USDC.

    The stable_exit_mint fallback previously defaulted to USDC when quote_mint
    was falsy. The upstream settlement-mint guard stops most of these cases, but
    an empty-string settlement_mint combined with missing pool metadata used to
    slip through into the `quote_mint or USDC_MINT_ADDRESS` fallback. After
    hardening, the monitor must move the position to ERROR and record a
    dedicated critical metric.
    """
    task, db_core, registry, executor, trade_logger, metrics = _make_task(
        config=_make_config(ENABLE_SOL_INPUT=False, SWAP_PROVIDER="direct")
    )
    task.db = AsyncMock()
    db_core._execute_query_async = AsyncMock(return_value=None)

    task.execution_handler = MagicMock()
    task.execution_handler.execute_sell = AsyncMock()

    pos = {
        "id": 215,
        "pool_address": "pool",
        "token_mint_address": "mint",
        "entry_qty": "1.0",
        # Empty string bypasses the `is None` settlement_mint guard but is
        # falsy, which previously drove the stable_exit_mint fallback to USDC.
        "settlement_mint": "",
    }

    ok = await task._execute_sell(pos, "reason")

    assert ok is False
    task.execution_handler.execute_sell.assert_not_awaited()
    registry.mark_closed.assert_not_awaited()
    trade_logger.log_sell.assert_not_awaited()
    metrics.increment_critical_errors.assert_awaited_once_with(
        "exit_missing_quote_mint"
    )
    update_calls = [
        call
        for call in db_core._execute_query_async.await_args_list
        if "UPDATE open_positions" in call.args[0]
    ]
    assert len(update_calls) == 1
    assert update_calls[0].args[1] == (215,)


@pytest.mark.asyncio
async def test_execute_sell_missing_settlement_mint_allows_sol_quoted_exit() -> None:
    """SOL-quoted exits should bypass the stable fail-closed guard."""
    task, db_core, registry, executor, trade_logger, metrics = _make_task(
        config=_make_config(ENABLE_SOL_INPUT=True, SWAP_PROVIDER="direct")
    )
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    task.db = AsyncMock()
    task.db.extend_pipeline_boost_flag = AsyncMock()
    task.db.clear_pipeline_boost_flag = AsyncMock()

    db_core._execute_query_async = AsyncMock(
        return_value={"program_id": "prog", "quote_mint": WSOL_MINT_ADDRESS}
    )

    receipt_obj = object()
    task.execution_handler = MagicMock()
    task.execution_handler.execute_sol_sell = AsyncMock(return_value=receipt_obj)

    pos = {
        "id": 214,
        "pool_address": "pool",
        "token_mint_address": "mint",
        "entry_qty": "1.0",
        "settlement_mint": None,
    }

    ok = await task._execute_sell(pos, "reason")

    assert ok is True
    task.execution_handler.execute_sol_sell.assert_awaited_once_with(
        input_mint="mint",
        qty_lamports=1_000_000,
        context_id="Pos_214",
        pool_address="pool",
        program_id="prog",
        sol_price_usd=Decimal("200.0"),
        fx_estimated=True,
    )
    trade_logger.log_sell.assert_awaited_once_with(receipt_obj, ANY, session=session)
    registry.mark_closed.assert_awaited_once_with(214, "SOLD", session=session)
    metrics.increment_critical_errors.assert_not_awaited()
    update_calls = [
        call.args
        for call in db_core._execute_query_async.await_args_list
        if "UPDATE open_positions" in call.args[0]
    ]
    assert update_calls == []


@pytest.mark.asyncio
async def test_execute_sell_failure_marks_error_and_increments_metrics() -> None:
    task, db_core, registry, executor, trade_logger, metrics = _make_task(
        config=_make_config(ENABLE_SOL_INPUT=False, SWAP_PROVIDER="direct")
    )
    task.db = AsyncMock()
    db_core._execute_query_async = AsyncMock(return_value=None)

    task.execution_handler = MagicMock()
    task.execution_handler.execute_sell = AsyncMock(side_effect=RuntimeError("boom"))

    pos = {
        "id": 99,
        "pool_address": "pool",
        "token_mint_address": "mint",
        "entry_qty": "1.0",
        "settlement_mint": USDC_MINT_ADDRESS,
    }
    ok = await task._execute_sell(pos, "reason")
    assert ok is False

    assert "UPDATE open_positions" in db_core._execute_query_async.call_args.args[0]
    metrics.increment_executor_errors.assert_awaited_once_with("sell_failed")


@pytest.mark.asyncio
async def test_execute_sell_failure_metric_failure_is_best_effort() -> None:
    """A sell-failed metric outage must not escape the pre-send failure path."""
    task, db_core, registry, executor, trade_logger, metrics = _make_task(
        config=_make_config(ENABLE_SOL_INPUT=False, SWAP_PROVIDER="direct")
    )
    task.db = AsyncMock()
    db_core._execute_query_async = AsyncMock(return_value=None)

    task.execution_handler = MagicMock()
    task.execution_handler.execute_sell = AsyncMock(side_effect=RuntimeError("boom"))
    metrics.increment_executor_errors = AsyncMock(
        side_effect=RuntimeError("metric down")
    )

    pos = {
        "id": 199,
        "pool_address": "pool_metric_failure",
        "token_mint_address": "mint_metric_failure",
        "entry_qty": "1.0",
        "settlement_mint": USDC_MINT_ADDRESS,
    }
    ok = await task._execute_sell(pos, "reason")
    assert ok is False

    assert "UPDATE open_positions" in db_core._execute_query_async.call_args.args[0]
    trade_logger.log_sell.assert_not_awaited()
    registry.mark_closed.assert_not_awaited()
    metrics.increment_executor_errors.assert_awaited_once_with("sell_failed")
    metrics.increment_critical_errors.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_sell_post_send_log_failure_does_not_mark_retryable_error() -> (
    None
):
    """A real sell receipt should not be downgraded into retryable ERROR state."""
    task, db_core, registry, executor, trade_logger, metrics = _make_task(
        config=_make_config(ENABLE_SOL_INPUT=False, SWAP_PROVIDER="direct")
    )
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    task.db = AsyncMock()
    task.db.extend_pipeline_boost_flag = AsyncMock()
    task.db.clear_pipeline_boost_flag = AsyncMock()

    db_core._execute_query_async = AsyncMock(
        return_value={"program_id": "prog", "quote_mint": "USDC_MINT"}
    )

    task.execution_handler = MagicMock()
    task.execution_handler.execute_sell = AsyncMock(
        return_value={"tx_sig": "sell_tx_1"}
    )
    trade_logger.log_sell = AsyncMock(side_effect=RuntimeError("log down"))

    pos = {
        "id": 101,
        "pool_address": "pool",
        "token_mint_address": "mint",
        "entry_qty": "1.0",
        "settlement_mint": USDC_MINT_ADDRESS,
    }

    ok = await task._execute_sell(pos, "reason")

    assert ok is False
    task.execution_handler.execute_sell.assert_awaited_once()
    trade_logger.log_sell.assert_awaited_once()
    registry.mark_closed.assert_not_awaited()
    metrics.increment_sells_executed.assert_not_awaited()
    metrics.increment_executor_errors.assert_not_awaited()
    metrics.increment_critical_errors.assert_awaited_once_with(
        "sell_post_send_reconciliation_failure"
    )

    status_updates = [
        call.args
        for call in db_core._execute_query_async.await_args_list
        if "UPDATE open_positions" in call.args[0]
    ]
    assert len(status_updates) == 1
    assert "SET status = 'ERROR'" not in status_updates[0][0]
    assert status_updates[0][1] == (
        monitor_module.POSITION_STATUS_EXIT_AMBIGUOUS,
        101,
    )


@pytest.mark.asyncio
async def test_execute_sell_non_actualized_receipt_marks_exit_ambiguous() -> None:
    """Quoted direct-exit receipts must fail closed through the post-send ambiguity path."""
    task, db_core, registry, executor, trade_logger, metrics = _make_task(
        config=_make_config(ENABLE_SOL_INPUT=False, SWAP_PROVIDER="direct")
    )
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    task.db = AsyncMock()
    task.db.extend_pipeline_boost_flag = AsyncMock()
    task.db.clear_pipeline_boost_flag = AsyncMock()

    db_core._execute_query_async = AsyncMock(
        return_value={"program_id": "prog", "quote_mint": "USDC_MINT"}
    )

    receipt_obj = {
        "tx_sig": "sell_tx_non_actualized",
        "fill_actualized": False,
        "input_mint": "mint",
        "output_mint": USDC_MINT_ADDRESS,
        "qty_in": Decimal("1.0"),
        "qty_out": Decimal("2.0"),
        "price_usd": Decimal("2.0"),
        "fee_lamports": 5000,
    }
    task.execution_handler = MagicMock()
    task.execution_handler.execute_sell = AsyncMock(return_value=receipt_obj)

    pos = {
        "id": 151,
        "pool_address": "pool",
        "token_mint_address": "mint",
        "entry_qty": "1.0",
        "settlement_mint": USDC_MINT_ADDRESS,
    }

    ok = await task._execute_sell(pos, "reason")

    assert ok is False
    task.execution_handler.execute_sell.assert_awaited_once()
    trade_logger.log_sell.assert_not_awaited()
    registry.mark_closed.assert_not_awaited()
    metrics.increment_executor_errors.assert_not_awaited()
    metrics.increment_critical_errors.assert_awaited_once_with(
        "sell_post_send_reconciliation_failure"
    )

    status_updates = [
        call.args
        for call in db_core._execute_query_async.await_args_list
        if "UPDATE open_positions" in call.args[0]
    ]
    assert len(status_updates) == 1
    assert status_updates[0][1] == (
        monitor_module.POSITION_STATUS_EXIT_AMBIGUOUS,
        151,
    )


@pytest.mark.asyncio
async def test_execute_sell_actualizes_direct_receipt_before_logging() -> None:
    """Direct exits with quoted receipts should reconstruct settled fills before log_sell."""
    task, db_core, registry, executor, trade_logger, metrics = _make_task(
        config=_make_config(ENABLE_SOL_INPUT=False, SWAP_PROVIDER="direct")
    )
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    task.db = AsyncMock()
    task.db.extend_pipeline_boost_flag = AsyncMock()
    task.db.clear_pipeline_boost_flag = AsyncMock()

    db_core._execute_query_async = AsyncMock(
        return_value={"program_id": "prog", "quote_mint": USDC_MINT_ADDRESS}
    )

    task.execution_handler = MagicMock()
    task.execution_handler.execute_sell = AsyncMock(
        return_value={
            "tx_sig": "sell_tx_actualized",
            "fill_actualized": False,
            "input_mint": "mint",
            "output_mint": USDC_MINT_ADDRESS,
            "qty_in": Decimal("1.0"),
            "qty_out": Decimal("2.0"),
            "price_usd": Decimal("2.0"),
            "fee_lamports": 5000,
            "slippage_bps": 125,
        }
    )
    task.recovery_manager = SimpleNamespace(
        reconstruct_sell_from_chain_detailed=AsyncMock(
            return_value=SimpleNamespace(
                receipt={
                    "tx_sig": "sell_tx_actualized",
                    "fill_actualized": True,
                    "input_mint": "mint",
                    "output_mint": USDC_MINT_ADDRESS,
                    "qty_in": Decimal("1.0"),
                    "qty_out": Decimal("2.4"),
                    "price_usd": Decimal("2.4"),
                    "fee_lamports": 5000,
                    "slot": 77,
                    "block_time": 88,
                },
                failure_reason=None,
            )
        )
    )

    pos = {
        "id": 152,
        "pool_address": "pool",
        "token_mint_address": "mint",
        "entry_qty": "1.0",
        "settlement_mint": USDC_MINT_ADDRESS,
    }

    ok = await task._execute_sell(pos, "reason")

    assert ok is True
    task.recovery_manager.reconstruct_sell_from_chain_detailed.assert_awaited_once_with(
        "sell_tx_actualized",
        input_mint="mint",
        output_mint=USDC_MINT_ADDRESS,
    )
    trade_logger.log_sell.assert_awaited_once()
    logged_receipt = trade_logger.log_sell.call_args.args[0]
    assert logged_receipt["fill_actualized"] is True
    assert logged_receipt["qty_out"] == Decimal("2.4")
    assert logged_receipt["slippage_bps"] == 125
    registry.mark_closed.assert_awaited_once_with(152, "SOLD", session=session)


@pytest.mark.asyncio
async def test_execute_sell_sol_exit_actualizes_direct_receipt_before_logging() -> None:
    """SOL-quoted direct exits should actualize transient-WSOL fills before log_sell."""
    task, db_core, registry, executor, trade_logger, metrics = _make_task(
        config=_make_config(
            ENABLE_SOL_INPUT=True,
            SWAP_PROVIDER="direct",
            SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=True,
            SOL_QUOTED_TRADING_USE_DIRECT_EXITS=True,
        )
    )
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    task.db = AsyncMock()
    task.db.extend_pipeline_boost_flag = AsyncMock()
    task.db.clear_pipeline_boost_flag = AsyncMock()

    db_core._execute_query_async = AsyncMock(
        return_value={"program_id": "prog", "quote_mint": WSOL_MINT_ADDRESS}
    )

    task.execution_handler = MagicMock()
    task.execution_handler.execute_sol_sell = AsyncMock(
        return_value={
            "tx_sig": "sell_tx_sol_actualized",
            "fill_actualized": False,
            "input_mint": "mint",
            "output_mint": WSOL_MINT_ADDRESS,
            "qty_in": Decimal("1.0"),
            "qty_out": Decimal("2.0"),
            "price_usd": Decimal("550.0"),
            "fee_lamports": 5000,
            "slippage_bps": 125,
        }
    )
    task.recovery_manager = SimpleNamespace(
        reconstruct_sell_from_chain_detailed=AsyncMock(
            return_value=SimpleNamespace(
                receipt={
                    "tx_sig": "sell_tx_sol_actualized",
                    "fill_actualized": True,
                    "input_mint": "mint",
                    "output_mint": WSOL_MINT_ADDRESS,
                    "qty_in": Decimal("1.0"),
                    "qty_out": Decimal("2.4"),
                    "price_usd": Decimal("2.4"),
                    "fee_lamports": 5000,
                    "slot": 77,
                    "block_time": 88,
                },
                failure_reason=None,
            )
        )
    )
    task.price_resolver = MagicMock()
    task.price_resolver.oracle = MagicMock()
    task.price_resolver.oracle.get_best_effort_sol_usd = AsyncMock(
        return_value=Decimal("275.0")
    )
    task.price_resolver.oracle.get_sol_usd_display = AsyncMock(
        return_value=Decimal("175.5")
    )

    pos = {
        "id": 153,
        "pool_address": "pool",
        "token_mint_address": "mint",
        "entry_qty": "1.0",
        "entry_fx_rate": Decimal("250.0"),
    }

    ok = await task._execute_sell(pos, "reason")

    assert ok is True
    task.execution_handler.execute_sol_sell.assert_awaited_once_with(
        input_mint="mint",
        qty_lamports=1_000_000,
        context_id="Pos_153",
        pool_address="pool",
        program_id="prog",
        sol_price_usd=Decimal("275.0"),
        fx_estimated=False,
    )
    task.recovery_manager.reconstruct_sell_from_chain_detailed.assert_awaited_once_with(
        "sell_tx_sol_actualized",
        input_mint="mint",
        output_mint=WSOL_MINT_ADDRESS,
    )
    trade_logger.log_sell.assert_awaited_once()
    logged_receipt = trade_logger.log_sell.call_args.args[0]
    assert logged_receipt["fill_actualized"] is True
    assert logged_receipt["qty_out"] == Decimal("2.4")
    assert logged_receipt["slippage_bps"] == 125
    assert logged_receipt["fx_rate"] == Decimal("275.0")
    assert logged_receipt["price_usd"] == Decimal("660.0")
    registry.mark_closed.assert_awaited_once_with(153, "SOLD", session=session)


@pytest.mark.asyncio
async def test_execute_sell_post_send_ambiguity_update_failure_still_fails_closed() -> (
    None
):
    """A post-send ambiguity write failure should not escape as an uncaught exception."""
    task, db_core, registry, executor, trade_logger, metrics = _make_task(
        config=_make_config(ENABLE_SOL_INPUT=False, SWAP_PROVIDER="direct")
    )
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    task.db = AsyncMock()
    task.db.extend_pipeline_boost_flag = AsyncMock()
    task.db.clear_pipeline_boost_flag = AsyncMock()

    db_core._execute_query_async = AsyncMock(
        side_effect=[
            {"program_id": "prog", "quote_mint": "USDC_MINT"},
            RuntimeError("ambiguity write down"),
        ]
    )

    task.execution_handler = MagicMock()
    task.execution_handler.execute_sell = AsyncMock(
        return_value={"tx_sig": "sell_tx_ambiguous"}
    )
    trade_logger.log_sell = AsyncMock(side_effect=RuntimeError("log down"))

    pos = {
        "id": 202,
        "pool_address": "pool",
        "token_mint_address": "mint",
        "entry_qty": "1.0",
        "settlement_mint": USDC_MINT_ADDRESS,
    }

    ok = await task._execute_sell(pos, "reason")

    assert ok is False
    task.execution_handler.execute_sell.assert_awaited_once()
    trade_logger.log_sell.assert_awaited_once()
    registry.mark_closed.assert_not_awaited()
    metrics.increment_executor_errors.assert_not_awaited()
    metrics.increment_critical_errors.assert_awaited_once_with(
        "sell_post_send_reconciliation_failure"
    )


@pytest.mark.asyncio
async def test_execute_sell_post_send_mark_closed_failure_marks_ambiguous() -> None:
    """A close-position failure after a real receipt should stay fail-closed."""
    task, db_core, registry, executor, trade_logger, metrics = _make_task(
        config=_make_config(ENABLE_SOL_INPUT=False, SWAP_PROVIDER="direct")
    )
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    task.db = AsyncMock()
    task.db.extend_pipeline_boost_flag = AsyncMock()
    task.db.clear_pipeline_boost_flag = AsyncMock()

    db_core._execute_query_async = AsyncMock(
        return_value={"program_id": "prog", "quote_mint": "USDC_MINT"}
    )

    task.execution_handler = MagicMock()
    task.execution_handler.execute_sell = AsyncMock(
        return_value={"tx_sig": "sell_tx_mark_closed"}
    )
    registry.mark_closed = AsyncMock(side_effect=RuntimeError("close down"))

    pos = {
        "id": 303,
        "pool_address": "pool",
        "token_mint_address": "mint",
        "entry_qty": "1.0",
        "settlement_mint": USDC_MINT_ADDRESS,
    }

    ok = await task._execute_sell(pos, "reason")

    assert ok is False
    trade_logger.log_sell.assert_awaited_once()
    registry.mark_closed.assert_awaited_once_with(303, "SOLD", session=session)
    task.db.extend_pipeline_boost_flag.assert_not_awaited()
    task.db.clear_pipeline_boost_flag.assert_not_awaited()
    metrics.increment_sells_executed.assert_not_awaited()
    metrics.increment_executor_errors.assert_not_awaited()
    metrics.increment_critical_errors.assert_awaited_once_with(
        "sell_post_send_reconciliation_failure"
    )

    status_updates = [
        call.args
        for call in db_core._execute_query_async.await_args_list
        if "UPDATE open_positions" in call.args[0]
    ]
    assert len(status_updates) == 1
    assert status_updates[0][1] == (
        monitor_module.POSITION_STATUS_EXIT_AMBIGUOUS,
        303,
    )


@pytest.mark.asyncio
async def test_execute_sell_post_send_boost_clear_failure_marks_ambiguous(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A boost-clear failure after mark_closed should stay in the post-send path."""
    task, db_core, registry, executor, trade_logger, metrics = _make_task(
        config=_make_config(ENABLE_SOL_INPUT=False, SWAP_PROVIDER="direct")
    )
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    monkeypatch.setattr(monitor_module, "OPEN_POSITION_STATE_FLOOR_ENABLED", True)
    monkeypatch.setattr(monitor_module, "POSITION_CLOSE_GRACE_PERIOD_MINUTES", 0)

    task.db = AsyncMock()
    task.db.extend_pipeline_boost_flag = AsyncMock()
    task.db.clear_pipeline_boost_flag = AsyncMock(
        side_effect=RuntimeError("boost clear down")
    )

    db_core._execute_query_async = AsyncMock(
        return_value={"program_id": "prog", "quote_mint": "USDC_MINT"}
    )

    task.execution_handler = MagicMock()
    task.execution_handler.execute_sell = AsyncMock(
        return_value={"tx_sig": "sell_tx_boost_clear"}
    )

    pos = {
        "id": 404,
        "pool_address": "pool",
        "token_mint_address": "mint",
        "entry_qty": "1.0",
        "settlement_mint": USDC_MINT_ADDRESS,
    }

    ok = await task._execute_sell(pos, "reason")

    assert ok is False
    trade_logger.log_sell.assert_awaited_once()
    registry.mark_closed.assert_awaited_once_with(404, "SOLD", session=session)
    task.db.clear_pipeline_boost_flag.assert_awaited_once_with("pool", session=session)
    metrics.increment_sells_executed.assert_not_awaited()
    metrics.increment_executor_errors.assert_not_awaited()
    metrics.increment_critical_errors.assert_awaited_once_with(
        "sell_post_send_reconciliation_failure"
    )

    status_updates = [
        call.args
        for call in db_core._execute_query_async.await_args_list
        if "UPDATE open_positions" in call.args[0]
    ]
    assert len(status_updates) == 1
    assert status_updates[0][1] == (
        monitor_module.POSITION_STATUS_EXIT_AMBIGUOUS,
        404,
    )


@pytest.mark.asyncio
async def test_execute_sell_real_logger_path_counts_sell_metric_once() -> None:
    """The real logger + monitor wiring should not double-count sell success metrics."""
    config = _make_config(ENABLE_SOL_INPUT=False, SWAP_PROVIDER="direct")
    task, db_core, registry, executor, _trade_logger, metrics = _make_task(
        config=config
    )
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    task.db = AsyncMock()
    task.db.extend_pipeline_boost_flag = AsyncMock()
    task.db.clear_pipeline_boost_flag = AsyncMock()
    task.db.insert_executed_trade = AsyncMock(return_value=501)

    db_core._execute_query_async = AsyncMock(
        return_value={"program_id": "prog", "quote_mint": "USDC_MINT"}
    )

    task.execution_handler = MagicMock()
    task.execution_handler.execute_sell = AsyncMock(
        return_value={
            "tx_sig": "sell_tx_real_logger",
            "qty_in": "1.0",
            "qty_out": "2.0",
            "fee_lamports": 10_000,
            "price_usd": "2.0",
        }
    )

    metrics.increment_sells_executed = AsyncMock(return_value=None)
    metrics.add_pnl = AsyncMock(return_value=None)
    metrics.increment_trades_in_profit = AsyncMock(return_value=None)
    metrics.increment_trades_in_loss = AsyncMock(return_value=None)
    metrics.increment_critical_errors = AsyncMock(return_value=None)

    price_oracle = MagicMock()
    price_oracle.lamports_to_usd = AsyncMock(return_value=Decimal("0.001"))
    bankroll = MagicMock()
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementBooked(new_balance=Decimal("1002.0"))
    )

    task.trade_logger = ExecutedTradesLogger(
        config,
        task.db,
        bankroll,
        price_oracle,
        metrics,
    )

    pos = {
        "id": 505,
        "pool_address": "pool",
        "token_mint_address": "mint",
        "entry_qty": Decimal("1.0"),
        "entry_price_usd": Decimal("1.0"),
        "settlement_mint": USDC_MINT_ADDRESS,
    }

    with patch(
        "helios.trading.logger.send_telegram_notification",
        new_callable=AsyncMock,
        return_value=True,
    ):
        ok = await task._execute_sell(pos, "reason")

    assert ok is True
    bankroll.commit_trade_settlement.assert_awaited_once_with(
        Decimal("1.999"), session=session
    )
    metrics.add_pnl.assert_awaited_once_with(0.999)
    metrics.increment_trades_in_profit.assert_awaited_once()
    metrics.increment_trades_in_loss.assert_not_awaited()
    metrics.increment_critical_errors.assert_not_awaited()
    metrics.increment_sells_executed.assert_awaited_once()


@pytest.mark.asyncio
async def test_process_error_retries_retries_or_fails() -> None:
    task, db_core, registry, *_ = _make_task()
    task._execute_sell = AsyncMock()

    db_core._execute_query_async = AsyncMock(
        return_value=[
            {"id": 1, "status": "ERROR", "retry_count": 0},
            {"id": 2, "status": "PENDING_EXIT", "retry_count": 999},
            {
                "id": 3,
                "status": "ERROR",
                "retry_count": monitor_module.MAX_EXIT_RETRIES,
            },
        ]
    )

    await task._process_error_retries()

    task._execute_sell.assert_any_await(
        {"id": 1, "status": "ERROR", "retry_count": 0}, "error_retry"
    )
    task._execute_sell.assert_any_await(
        {"id": 2, "status": "PENDING_EXIT", "retry_count": 999}, "pending_retry"
    )
    registry.mark_closed.assert_awaited_once_with(3, "FAILED")


@pytest.mark.asyncio
async def test_process_error_retries_continues_after_single_execute_sell_failure() -> (
    None
):
    """One unexpected sweeper sell failure should not stop later stuck positions."""
    task, db_core, registry, *_ = _make_task()
    task._execute_sell = AsyncMock(side_effect=[RuntimeError("sell boom"), None])

    db_core._execute_query_async = AsyncMock(
        return_value=[
            {"id": 10, "status": "ERROR", "retry_count": 0},
            {"id": 11, "status": "PENDING_EXIT", "retry_count": 999},
            {
                "id": 12,
                "status": "ERROR",
                "retry_count": monitor_module.MAX_EXIT_RETRIES,
            },
        ]
    )

    await task._process_error_retries()

    assert task._execute_sell.await_count == 2
    task._execute_sell.assert_any_await(
        {"id": 10, "status": "ERROR", "retry_count": 0}, "error_retry"
    )
    task._execute_sell.assert_any_await(
        {"id": 11, "status": "PENDING_EXIT", "retry_count": 999}, "pending_retry"
    )
    registry.mark_closed.assert_awaited_once_with(12, "FAILED")


@pytest.mark.asyncio
async def test_process_error_retries_query_includes_exit_ambiguous() -> None:
    """The error retry sweeper SQL must include EXIT_AMBIGUOUS so post-send sell
    reconciliation failures are not wedged forever invisible to recovery."""
    task, db_core, *_ = _make_task()
    task._execute_sell = AsyncMock()
    db_core._execute_query_async = AsyncMock(return_value=[])

    await task._process_error_retries()

    db_core._execute_query_async.assert_awaited_once()
    issued_query = db_core._execute_query_async.await_args.args[0]
    assert (
        monitor_module.POSITION_STATUS_EXIT_AMBIGUOUS in issued_query
    ), "process_error_retries SQL must select EXIT_AMBIGUOUS rows for recovery"


@pytest.mark.asyncio
async def test_process_error_retries_retries_exit_ambiguous_below_max() -> None:
    """EXIT_AMBIGUOUS positions below MAX_EXIT_RETRIES must be retried via
    _execute_sell with a distinct reason for operator audit."""
    task, db_core, registry, *_ = _make_task()
    task._execute_sell = AsyncMock()

    candidate = {
        "id": 401,
        "status": monitor_module.POSITION_STATUS_EXIT_AMBIGUOUS,
        "retry_count": 0,
    }
    db_core._execute_query_async = AsyncMock(return_value=[candidate])

    await task._process_error_retries()

    task._execute_sell.assert_awaited_once_with(candidate, "exit_ambiguous_retry")
    registry.mark_closed.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_error_retries_marks_failed_after_max_exit_ambiguous_retries() -> (
    None
):
    """EXIT_AMBIGUOUS positions that exhaust MAX_EXIT_RETRIES must be marked
    FAILED so operators get a clean terminal signal instead of a silent wedge."""
    task, db_core, registry, *_ = _make_task()
    task._execute_sell = AsyncMock()

    db_core._execute_query_async = AsyncMock(
        return_value=[
            {
                "id": 402,
                "status": monitor_module.POSITION_STATUS_EXIT_AMBIGUOUS,
                "retry_count": monitor_module.MAX_EXIT_RETRIES,
            }
        ]
    )

    await task._process_error_retries()

    task._execute_sell.assert_not_awaited()
    registry.mark_closed.assert_awaited_once_with(402, "FAILED")


class TestGetCachedPriceAdditionalBranches:
    @pytest.mark.asyncio
    async def test_get_cached_price_missing_token_mint_returns_none(self) -> None:
        """Missing token mint address is rejected early."""
        task, *_ = _make_task()
        resolver = AsyncMock()
        resolver.get_token_price_usd = AsyncMock()
        task.price_resolver = resolver

        price = await task._get_cached_price(
            {"id": 1, "pool_address": "pool", "token_mint_address": None}
        )
        assert price is None
        resolver.get_token_price_usd.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_get_cached_price_missing_token_mint_logger_failure_still_returns_none(
        self,
    ) -> None:
        """Broken error logging must not replace the early None contract."""
        task, *_ = _make_task()
        task.logger = _BrokenLogger()
        resolver = AsyncMock()
        resolver.get_token_price_usd = AsyncMock()
        task.price_resolver = resolver

        price = await task._get_cached_price(
            {"id": 1, "pool_address": "pool", "token_mint_address": None}
        )

        assert price is None
        resolver.get_token_price_usd.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_get_cached_price_cache_normalizes_naive_timestamps(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Cached naive timestamps are treated as UTC to avoid arithmetic errors."""
        monkeypatch.setattr(monitor_module, "TRADING_PRICE_CACHE_TTL_SECONDS", 60)
        monkeypatch.setattr(monitor_module, "LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS", 60)

        task, *_ = _make_task(config=_make_config(SKIP_PRICE_FRESHNESS_CHECK=False))

        now_naive = datetime.now().replace(tzinfo=None)
        task._price_cache["pool"] = (123.0, now_naive, now_naive)

        price = await task._get_cached_price(
            {"pool_address": "pool", "token_mint_address": "mint"}
        )
        assert price == 123.0

    @pytest.mark.asyncio
    async def test_get_cached_price_uses_price_resolver_and_caches_success(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Fresh resolver results are cached on the canonical sell-price path."""
        monkeypatch.setattr(monitor_module, "TRADING_PRICE_CACHE_TTL_SECONDS", 60)
        monkeypatch.setattr(monitor_module, "LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS", 60)

        task, *_ = _make_task(config=_make_config())

        naive_ts = datetime.now().replace(tzinfo=None)
        resolver = AsyncMock()
        resolver.get_token_price_usd = AsyncMock(
            return_value={"timestamp": naive_ts, "price_usd": Decimal("9.99")}
        )
        task.price_resolver = resolver

        price = await task._get_cached_price(
            {"pool_address": "pool_res", "token_mint_address": "mint"}
        )
        assert price == 9.99
        assert "pool_res" in task._price_cache
        cached_price, source_ts, _cached_at = task._price_cache["pool_res"]
        assert cached_price == 9.99
        assert source_ts.tzinfo is not None
        resolver.get_token_price_usd.assert_awaited_once_with(
            "pool_res", "mint", freshness_ttl_seconds=-1
        )

    @pytest.mark.asyncio
    async def test_get_cached_price_accepts_usd1_resolver_payload(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Monitor should accept real USD1 resolver semantics without callsite hacks."""
        monkeypatch.setattr(monitor_module, "TRADING_PRICE_CACHE_TTL_SECONDS", 60)
        monkeypatch.setattr(monitor_module, "LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS", 60)

        task, *_ = _make_task(config=_make_config())
        snapshot_ts = datetime.now(timezone.utc)
        trading = MagicMock()
        trading.get_latest_pool_snapshot_with_tokens = AsyncMock(
            return_value={
                "timestamp": snapshot_ts,
                "token1_address": "mint",
                "token2_address": USD1_MINT_ADDRESS,
                "token1_price_vs_token2": Decimal("1.23"),
                "token2_price_vs_token1": Decimal("0.8130081301"),
            }
        )
        oracle = MagicMock()
        oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("999.99"))
        task.price_resolver = PriceResolver(
            trading=trading, oracle=oracle, config=task.config
        )

        price = await task._get_cached_price(
            {"pool_address": "pool_usd1", "token_mint_address": "mint"}
        )

        assert price == 1.23
        cached_price, source_ts, _cached_at = task._price_cache["pool_usd1"]
        assert cached_price == 1.23
        assert source_ts.tzinfo is not None
        trading.get_latest_pool_snapshot_with_tokens.assert_awaited_once_with(
            "pool_usd1"
        )
        oracle.get_best_effort_sol_usd.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_get_cached_price_accepts_reversed_usd1_resolver_payload(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Monitor should also handle the token2-against-token1 USD1 orientation."""
        monkeypatch.setattr(monitor_module, "TRADING_PRICE_CACHE_TTL_SECONDS", 60)
        monkeypatch.setattr(monitor_module, "LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS", 60)

        task, *_ = _make_task(config=_make_config())
        snapshot_ts = datetime.now(timezone.utc)
        trading = MagicMock()
        trading.get_latest_pool_snapshot_with_tokens = AsyncMock(
            return_value={
                "timestamp": snapshot_ts,
                "token1_address": USD1_MINT_ADDRESS,
                "token2_address": "mint",
                "token1_price_vs_token2": Decimal("0.8130081301"),
                "token2_price_vs_token1": Decimal("1.23"),
            }
        )
        oracle = MagicMock()
        oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("999.99"))
        task.price_resolver = PriceResolver(
            trading=trading, oracle=oracle, config=task.config
        )

        price = await task._get_cached_price(
            {"pool_address": "pool_usd1_reversed", "token_mint_address": "mint"}
        )

        assert price == 1.23
        cached_price, source_ts, _cached_at = task._price_cache["pool_usd1_reversed"]
        assert cached_price == 1.23
        assert source_ts.tzinfo is not None
        trading.get_latest_pool_snapshot_with_tokens.assert_awaited_once_with(
            "pool_usd1_reversed"
        )
        oracle.get_best_effort_sol_usd.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_get_cached_price_malformed_resolver_payload_returns_none(
        self,
    ) -> None:
        """Resolver results without timestamp/price are treated as unavailable."""
        task, *_ = _make_task(config=_make_config())
        resolver = AsyncMock()
        resolver.get_token_price_usd = AsyncMock(
            return_value={"timestamp": None, "price_usd": Decimal("1")}
        )
        task.price_resolver = resolver

        price = await task._get_cached_price(
            {"pool_address": "pool_res2", "token_mint_address": "mint"}
        )
        assert price is None
        assert "pool_res2" not in task._price_cache

    @pytest.mark.asyncio
    async def test_get_cached_price_returns_none_when_resolver_unavailable(
        self,
    ) -> None:
        """Resolver absence fail-closes without populating the cache."""
        task, *_ = _make_task(config=_make_config())

        price = await task._get_cached_price(
            {"pool_address": "pool_missing_resolver", "token_mint_address": "mint"}
        )
        assert price is None
        assert "pool_missing_resolver" not in task._price_cache

    @pytest.mark.asyncio
    async def test_get_cached_price_resolver_unavailable_logger_failure_still_returns_none(
        self,
    ) -> None:
        """Broken resolver-unavailable logging must not replace the None fallback."""
        task, *_ = _make_task(config=_make_config())
        task.logger = _BrokenLogger()

        price = await task._get_cached_price(
            {"pool_address": "pool_missing_resolver", "token_mint_address": "mint"}
        )

        assert price is None
        assert "pool_missing_resolver" not in task._price_cache

    @pytest.mark.asyncio
    async def test_get_cached_price_returns_none_when_resolver_returns_none(
        self,
    ) -> None:
        """Resolver miss fail-closes without populating the cache."""
        task, *_ = _make_task(config=_make_config())
        resolver = AsyncMock()
        resolver.get_token_price_usd = AsyncMock(return_value=None)
        task.price_resolver = resolver

        price = await task._get_cached_price(
            {"pool_address": "pool_no_price", "token_mint_address": "mint"}
        )
        assert price is None
        assert "pool_no_price" not in task._price_cache
        resolver.get_token_price_usd.assert_awaited_once_with(
            "pool_no_price", "mint", freshness_ttl_seconds=-1
        )

    @pytest.mark.asyncio
    async def test_get_cached_price_resolver_exception_logger_failure_still_returns_none(
        self,
    ) -> None:
        """Broken error logging must not replace the resolver-exception None contract."""
        task, *_ = _make_task(config=_make_config())
        task.logger = _BrokenLogger()
        resolver = AsyncMock()
        resolver.get_token_price_usd = AsyncMock(
            side_effect=RuntimeError("resolver down")
        )
        task.price_resolver = resolver

        price = await task._get_cached_price(
            {"pool_address": "pool_boom", "token_mint_address": "mint"}
        )

        assert price is None
        assert "pool_boom" not in task._price_cache
        resolver.get_token_price_usd.assert_awaited_once_with(
            "pool_boom", "mint", freshness_ttl_seconds=-1
        )
