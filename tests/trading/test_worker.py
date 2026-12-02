"""
Integration-leaning tests for `helios.trading.worker.TradingWorker`.

These tests aim to exercise higher-level orchestration behavior with minimal
patching of internal methods, focusing on the worker's lifecycle logic:
- Security checker initialization (in-house TokenSafetyChecker wiring)
- Main run loop gating and failure handling
- Startup reconciliation "halt on ambiguity" strategy
- Multi-currency maintenance helpers (rebalance + inventory snapshot)
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, create_autospec, patch

import pytest

from helios.config import AppConfig
from helios.constants import (
    INTENT_RECONCILIATION_TIMEOUT_SECONDS,
    LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS,
    PREDICTION_FRESHNESS_THRESHOLD_SECONDS,
    TRADING_REAPER_RUN_INTERVAL_SECONDS,
    TRADING_WORKER_SLEEP_EMPTY_BATCH,
    USDC_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.database.trading import BankrollDriftRuntimeContext
from helios.trading.result_types import (
    ReservationRollbackFailed,
    ReservationRolledBack,
)
from helios.trading.wallet import WalletBalanceSnapshot
from helios.trading.wallet import FreshWalletBalancesUnavailableError


class MetricsPort:
    g_inventory_nav = None
    g_inventory_sol = None
    g_inventory_usdc = None
    g_inventory_usd1 = None
    g_stablecoin_floor_ratio = None
    g_stablecoin_floor_breach = None
    g_maintenance_recovery_blocked = None

    async def increment_system_halt(self, reason: str, count: int = 1) -> None: ...

    async def increment_critical_errors(
        self, error_type: str, count: int = 1
    ) -> None: ...

    async def increment_rebalance_skip(self, reason: str, count: int = 1) -> None: ...

    async def increment_rebalance_triggered(
        self, direction: str, count: int = 1
    ) -> None: ...

    async def increment_recovery_outcome(
        self, stage: str, result: str, count: int = 1
    ) -> None: ...

    async def increment_maintenance_swap(
        self, direction: str, result: str, count: int = 1
    ) -> None: ...

    async def consume_confirmed_wallet_capital_mismatch_skip_delta(self) -> int: ...

    def record_bankroll_reconciliation(self, snapshot: Any) -> None: ...

    def record_bankroll_drift_evaluation(self, evaluation: Any) -> None: ...


class WalletCachePort:
    async def get_balances(self) -> tuple[int, int]: ...

    async def get_fresh_balances(self) -> tuple[int, int]: ...

    async def get_sol_balance(self) -> int: ...

    async def get_fresh_sol_balance(self) -> int: ...


class PriceOraclePort:
    async def get_best_effort_sol_usd(self) -> Decimal | None: ...


class TradingDalPort:
    async def create_execution_intent(
        self,
        *,
        intent_id: str,
        pool_address: str,
        token_address: str,
        worker_id: str,
        trade_type: str,
        amount_usd: Decimal,
        settlement_mint: str,
        intent_scope: str = "trade",
        session: Any | None = None,
    ) -> None: ...

    async def get_pending_reservations_without_positions(
        self,
    ) -> list[dict[str, Any]]: ...

    async def get_unreconciled_intents_for_claim(
        self, pool_address: str
    ) -> list[dict[str, Any]]: ...

    async def get_unreconciled_intents_for_scope(
        self, intent_scope: str
    ) -> list[dict[str, Any]]: ...

    async def clear_claims_and_mark_failed(
        self, session: Any, pool_addresses: list[str]
    ) -> None: ...

    async def clear_claim_after_reservation_rollback(
        self, session: Any, pool_address: str
    ) -> None: ...

    async def get_unreconciled_rail_locks(
        self,
        settlement_mints: list[str] | tuple[str, ...],
        intent_scopes: list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Decimal]: ...

    async def get_bankroll_balance(self) -> Decimal | None: ...

    async def get_bankroll_drift_runtime_context(
        self,
    ) -> BankrollDriftRuntimeContext: ...

    async def mark_predictions_skipped(
        self, session: Any, pool_addresses: list[str]
    ) -> None: ...

    async def update_intent_failed(self, intent_id: str) -> None: ...

    async def update_intent_executed(
        self, intent_id: str, tx_signature: str
    ) -> None: ...

    async def update_intent_tx_signature(
        self, intent_id: str, tx_signature: str
    ) -> None: ...

    async def update_intent_reconciled(self, session: Any, intent_id: str) -> None: ...

    async def record_inventory_snapshot(
        self,
        *,
        sol_balance_lamports: int,
        usdc_balance_lamports: int,
        usd1_balance_lamports: int = 0,
        sol_usd_rate: Decimal | None,
        idle_inventory_nav_usd: Decimal | None,
        aggregate_stable_nav_usd: Decimal | None = None,
        stablecoin_operational_floor_usd: Decimal | None = None,
        usdc_floor_ratio: Decimal | None = None,
        usd1_floor_ratio: Decimal | None = None,
        status: str,
    ) -> Any: ...


class BankrollPort:
    async def rollback_reservation(
        self, *, reservation_id: int, notes: str
    ) -> ReservationRolledBack | ReservationRollbackFailed: ...


def _make_worker_config(mock_app_config: MagicMock) -> MagicMock:
    mock_app_config.SOLANA_RPC_ENDPOINTS = ["https://test-rpc.invalid"]
    mock_app_config.SECURITY_CHECK_ENABLED = True
    mock_app_config.BLOCK_ON_FREEZE_AUTHORITY = True
    mock_app_config.BLOCK_ON_TRANSFER_HOOK = True
    mock_app_config.WARN_ON_MINT_AUTHORITY = True
    mock_app_config.EMPIRICAL_HONEYPOT_ENABLED = True
    mock_app_config.EMPIRICAL_MIN_BUYS = 10
    mock_app_config.EMPIRICAL_WINDOW_MINUTES = 30

    mock_app_config.TRADING_ENABLED = True
    # Worker tests exercise live execution; dry-run tests opt back in.
    mock_app_config.TRADING_DRY_RUN = False
    mock_app_config.ENABLE_SOL_INPUT = True
    mock_app_config.SOL_REPLENISHMENT_THRESHOLD_LAMPORTS = 25_000_000
    mock_app_config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000

    mock_app_config.REBALANCE_CHECK_INTERVAL_SECONDS = 0
    mock_app_config.REBALANCE_FAILURE_BACKOFF_SECONDS = 1800
    mock_app_config.TARGET_SOL_ALLOCATION_PCT = Decimal("0.50")
    mock_app_config.REBALANCE_DRIFT_THRESHOLD_PCT = Decimal("0.10")
    mock_app_config.REBALANCE_MAX_AMOUNT_USD = Decimal("500.00")
    mock_app_config.REBALANCE_MIN_AMOUNT_USD = Decimal("10.00")
    mock_app_config.ENABLE_USD1_SETTLEMENT = False
    mock_app_config.ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS,)
    mock_app_config.ENABLED_STABLE_BUCKET_SHARES = {USDC_MINT_ADDRESS: Decimal("1.00")}
    mock_app_config.USDC_SHARE_STABLE_BUCKET = Decimal("1.00")
    mock_app_config.USD1_SHARE_STABLE_BUCKET = Decimal("0.00")
    mock_app_config.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD = Decimal("0.00")
    mock_app_config.BANKROLL_RECONCILIATION_ENABLED = True
    mock_app_config.BANKROLL_RECONCILIATION_INTERVAL_SECONDS = 300
    mock_app_config.BANKROLL_DRIFT_WARN_ABS_USD = Decimal("10.00")
    mock_app_config.BANKROLL_DRIFT_WARN_RATIO = Decimal("0.10")
    mock_app_config.BANKROLL_DRIFT_ALERT_CONSECUTIVE_BREACHES = 3
    mock_app_config.BANKROLL_DRIFT_LOG_COOLDOWN_SECONDS = 1800
    mock_app_config.BANKROLL_DRIFT_MISMATCH_SKIP_ESCALATION_THRESHOLD = 1

    return mock_app_config


def _make_worker_minimal(
    *,
    config: AppConfig,
    db_core: Any,
    db: Any,
    bankroll: Any,
    metrics: Any,
    wallet_cache: Any | None = None,
    price_oracle: Any | None = None,
) -> Any:
    from helios.trading.worker import TradingWorker

    worker = TradingWorker.__new__(TradingWorker)
    worker.config = config
    worker.db_core = db_core
    worker.db = db
    worker.bankroll = bankroll
    worker.metrics = metrics
    worker.wallet_cache = wallet_cache
    worker.price_oracle = price_oracle
    worker.execution_handler = MagicMock(
        execute_buy=AsyncMock(return_value={"tx_sig": "maint_buy"}),
        execute_sell=AsyncMock(return_value={"tx_sig": "maint_sell"}),
        execute_maintenance_buy=AsyncMock(return_value={"tx_sig": "maint_buy"}),
        execute_maintenance_sell=AsyncMock(return_value={"tx_sig": "maint_sell"}),
    )
    worker.shutdown_event = asyncio.Event()
    worker.worker_id = "worker_test"
    worker.logger = MagicMock()
    worker._running = False
    worker._inventory_swap_in_flight = False
    worker._pause_announced = None
    worker._entry_disabled_announced = None
    worker._next_bankroll_reconciliation_eligible_at = datetime.now(
        timezone.utc
    ) + timedelta(days=1)
    worker._bankroll_drift_breach_streak = 0
    worker._last_bankroll_drift_state = None
    worker._last_bankroll_drift_warning_at = None
    return worker


def _rebalance_delay_seconds(worker: Any) -> float:
    return (
        worker._next_rebalance_eligible_at - worker._last_rebalance_check
    ).total_seconds()


class _FakeSignatureStatus:
    def __init__(
        self,
        err: Any,
        confirmation_status: str | None = "confirmed",
        confirmations: int | None = 1,
    ):
        self.err = err
        self.confirmation_status = confirmation_status if err is None else None
        self.confirmations = confirmations if err is None else None


class TestFreshnessThresholds:
    def test_frozen_t2_claim_helpers_use_three_minute_thresholds(
        self, mock_app_config, mock_db_core
    ) -> None:
        """Frozen T+2 claim freshness should drop to 180 seconds on both checks."""
        config = _make_worker_config(mock_app_config)
        config.FRONTIER_RUNTIME_FAMILY = "frozen_t2_binary"
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        assert worker._prediction_freshness_threshold_seconds() == 180
        assert worker._entry_liquidity_freshness_threshold_seconds() == 180

    def test_decision_funnel_claim_helpers_use_policy_thresholds(
        self, mock_app_config, mock_db_core
    ) -> None:
        """Decision funnel freshness uses the policy object, not legacy fallthrough."""
        config = _make_worker_config(mock_app_config)
        config.FRONTIER_RUNTIME_FAMILY = "decision_funnel_v1"
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        assert worker._prediction_freshness_threshold_seconds() == 180
        assert worker._entry_liquidity_freshness_threshold_seconds() == 180


@pytest.mark.asyncio
async def test_run_bankroll_reconciliation_records_snapshot() -> None:
    config = _make_worker_config(MagicMock(spec=AppConfig))
    config.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD = Decimal("10.00")
    db = create_autospec(TradingDalPort, instance=True, spec_set=True)
    db.get_bankroll_balance = AsyncMock(return_value=Decimal("120"))
    db.get_bankroll_drift_runtime_context = AsyncMock(
        return_value=BankrollDriftRuntimeContext(
            pending_capital_reservation_count=0,
            unreconciled_trade_intent_count=0,
            unreconciled_maintenance_intent_count=0,
        )
    )
    db.get_unreconciled_rail_locks = AsyncMock(
        return_value={USDC_MINT_ADDRESS: Decimal("5")}
    )
    wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
    wallet_cache.get_fresh_balances = AsyncMock(
        return_value=WalletBalanceSnapshot(
            sol_lamports=1_000_000_000,
            stable_balances_lamports={USDC_MINT_ADDRESS: 50_000_000},
        )
    )
    price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
    price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("100"))
    metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
    metrics.consume_confirmed_wallet_capital_mismatch_skip_delta = AsyncMock(
        return_value=0
    )

    worker = _make_worker_minimal(
        config=config,
        db_core=MagicMock(),
        db=db,
        bankroll=MagicMock(),
        metrics=metrics,
        wallet_cache=wallet_cache,
        price_oracle=price_oracle,
    )
    worker._next_bankroll_reconciliation_eligible_at = datetime.now(
        timezone.utc
    ) - timedelta(seconds=1)

    await worker._run_bankroll_reconciliation()

    metrics.record_bankroll_reconciliation.assert_called_once()
    metrics.record_bankroll_drift_evaluation.assert_called_once()
    snapshot = metrics.record_bankroll_reconciliation.call_args.args[0]
    evaluation = metrics.record_bankroll_drift_evaluation.call_args.args[0]
    assert snapshot.is_degraded is False
    assert snapshot.drift_usd == Decimal("10")
    assert snapshot.wallet_breakdown is not None
    assert snapshot.wallet_breakdown.wallet_spendable_capital_usd == Decimal("130")
    assert evaluation.state == "candidate"
    assert evaluation.breach_streak == 1
    assert worker._next_bankroll_reconciliation_eligible_at > datetime.now(
        timezone.utc
    ) - timedelta(seconds=1)


@pytest.mark.asyncio
async def test_run_bankroll_reconciliation_records_degraded_snapshot_on_wallet_failure() -> (
    None
):
    config = _make_worker_config(MagicMock(spec=AppConfig))
    db = create_autospec(TradingDalPort, instance=True, spec_set=True)
    db.get_bankroll_balance = AsyncMock(return_value=Decimal("100"))
    db.get_bankroll_drift_runtime_context = AsyncMock(
        return_value=BankrollDriftRuntimeContext(
            pending_capital_reservation_count=0,
            unreconciled_trade_intent_count=0,
            unreconciled_maintenance_intent_count=0,
        )
    )
    db.get_unreconciled_rail_locks = AsyncMock(return_value={})
    wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
    wallet_cache.get_fresh_balances = AsyncMock(
        side_effect=FreshWalletBalancesUnavailableError("no fresh balances")
    )
    metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
    metrics.consume_confirmed_wallet_capital_mismatch_skip_delta = AsyncMock(
        return_value=0
    )

    worker = _make_worker_minimal(
        config=config,
        db_core=MagicMock(),
        db=db,
        bankroll=MagicMock(),
        metrics=metrics,
        wallet_cache=wallet_cache,
        price_oracle=None,
    )
    worker._next_bankroll_reconciliation_eligible_at = datetime.now(
        timezone.utc
    ) - timedelta(seconds=1)

    await worker._run_bankroll_reconciliation()

    metrics.record_bankroll_reconciliation.assert_called_once()
    metrics.record_bankroll_drift_evaluation.assert_called_once()
    snapshot = metrics.record_bankroll_reconciliation.call_args.args[0]
    evaluation = metrics.record_bankroll_drift_evaluation.call_args.args[0]
    assert snapshot.is_degraded is True
    assert snapshot.wallet_breakdown is None
    assert snapshot.ledger_bankroll_usd == Decimal("100")
    assert evaluation.state == "degraded"


@pytest.mark.asyncio
async def test_run_bankroll_reconciliation_records_degraded_snapshot_on_ledger_failure() -> (
    None
):
    config = _make_worker_config(MagicMock(spec=AppConfig))
    db = create_autospec(TradingDalPort, instance=True, spec_set=True)
    db.get_bankroll_balance = AsyncMock(side_effect=RuntimeError("db unavailable"))
    db.get_bankroll_drift_runtime_context = AsyncMock(
        return_value=BankrollDriftRuntimeContext(
            pending_capital_reservation_count=0,
            unreconciled_trade_intent_count=0,
            unreconciled_maintenance_intent_count=0,
        )
    )
    db.get_unreconciled_rail_locks = AsyncMock(
        return_value={USDC_MINT_ADDRESS: Decimal("5")}
    )
    wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
    wallet_cache.get_fresh_balances = AsyncMock(
        return_value=WalletBalanceSnapshot(
            sol_lamports=1_000_000_000,
            stable_balances_lamports={USDC_MINT_ADDRESS: 50_000_000},
        )
    )
    price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
    price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("100"))
    metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
    metrics.consume_confirmed_wallet_capital_mismatch_skip_delta = AsyncMock(
        return_value=0
    )

    worker = _make_worker_minimal(
        config=config,
        db_core=MagicMock(),
        db=db,
        bankroll=MagicMock(),
        metrics=metrics,
        wallet_cache=wallet_cache,
        price_oracle=price_oracle,
    )
    worker._next_bankroll_reconciliation_eligible_at = datetime.now(
        timezone.utc
    ) - timedelta(seconds=1)

    await worker._run_bankroll_reconciliation()

    metrics.record_bankroll_reconciliation.assert_called_once()
    metrics.record_bankroll_drift_evaluation.assert_called_once()
    snapshot = metrics.record_bankroll_reconciliation.call_args.args[0]
    evaluation = metrics.record_bankroll_drift_evaluation.call_args.args[0]
    assert snapshot.is_degraded is True
    assert snapshot.ledger_bankroll_usd is None
    assert snapshot.wallet_breakdown is not None
    assert snapshot.degraded_reason == "ledger_read_failed:RuntimeError"
    assert evaluation.state == "degraded"


@pytest.mark.asyncio
async def test_run_bankroll_reconciliation_warns_once_for_continuous_anomalous_state() -> (
    None
):
    config = _make_worker_config(MagicMock(spec=AppConfig))
    config.BANKROLL_DRIFT_ALERT_CONSECUTIVE_BREACHES = 1
    config.BANKROLL_DRIFT_LOG_COOLDOWN_SECONDS = 3600
    db = create_autospec(TradingDalPort, instance=True, spec_set=True)
    db.get_bankroll_balance = AsyncMock(return_value=Decimal("120"))
    db.get_bankroll_drift_runtime_context = AsyncMock(
        return_value=BankrollDriftRuntimeContext(
            pending_capital_reservation_count=0,
            unreconciled_trade_intent_count=0,
            unreconciled_maintenance_intent_count=0,
        )
    )
    db.get_unreconciled_rail_locks = AsyncMock(
        return_value={USDC_MINT_ADDRESS: Decimal("5")}
    )
    wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
    wallet_cache.get_fresh_balances = AsyncMock(
        return_value=WalletBalanceSnapshot(
            sol_lamports=1_000_000_000,
            stable_balances_lamports={USDC_MINT_ADDRESS: 50_000_000},
        )
    )
    price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
    price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("100"))
    metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
    metrics.consume_confirmed_wallet_capital_mismatch_skip_delta = AsyncMock(
        side_effect=[0, 0]
    )

    worker = _make_worker_minimal(
        config=config,
        db_core=MagicMock(),
        db=db,
        bankroll=MagicMock(),
        metrics=metrics,
        wallet_cache=wallet_cache,
        price_oracle=price_oracle,
    )
    worker.logger = MagicMock()
    worker._next_bankroll_reconciliation_eligible_at = datetime.now(
        timezone.utc
    ) - timedelta(seconds=1)

    await worker._run_bankroll_reconciliation()

    first_warning_count = worker.logger.warning.call_count
    assert first_warning_count == 1
    assert worker._last_bankroll_drift_state == "anomalous"

    worker._next_bankroll_reconciliation_eligible_at = datetime.now(
        timezone.utc
    ) - timedelta(seconds=1)
    await worker._run_bankroll_reconciliation()

    assert worker.logger.warning.call_count == first_warning_count


@pytest.mark.asyncio
async def test_run_bankroll_reconciliation_uses_confirmed_mismatch_delta_for_immediate_anomaly() -> (
    None
):
    config = _make_worker_config(MagicMock(spec=AppConfig))
    config.BANKROLL_DRIFT_WARN_ABS_USD = Decimal("9999")
    db = create_autospec(TradingDalPort, instance=True, spec_set=True)
    db.get_bankroll_balance = AsyncMock(return_value=Decimal("120"))
    db.get_bankroll_drift_runtime_context = AsyncMock(
        return_value=BankrollDriftRuntimeContext(
            pending_capital_reservation_count=0,
            unreconciled_trade_intent_count=0,
            unreconciled_maintenance_intent_count=0,
        )
    )
    db.get_unreconciled_rail_locks = AsyncMock(return_value={})
    wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
    wallet_cache.get_fresh_balances = AsyncMock(
        return_value=WalletBalanceSnapshot(
            sol_lamports=0,
            stable_balances_lamports={USDC_MINT_ADDRESS: 120_000_000},
        )
    )
    price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
    price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("100"))
    metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
    metrics.consume_confirmed_wallet_capital_mismatch_skip_delta = AsyncMock(
        return_value=1
    )

    worker = _make_worker_minimal(
        config=config,
        db_core=MagicMock(),
        db=db,
        bankroll=MagicMock(),
        metrics=metrics,
        wallet_cache=wallet_cache,
        price_oracle=price_oracle,
    )
    worker._next_bankroll_reconciliation_eligible_at = datetime.now(
        timezone.utc
    ) - timedelta(seconds=1)

    await worker._run_bankroll_reconciliation()

    evaluation = metrics.record_bankroll_drift_evaluation.call_args.args[0]
    assert evaluation.state == "anomalous"
    assert evaluation.confirmed_wallet_capital_mismatch_skip_delta == 1


class _FakeSignatureStatusesResponse:
    def __init__(self, value: Any):
        self.value = value


VALID_SIGNATURE = "1111111111111111111111111111111111111111111111111111111111111111"


def _assert_signature_status_lookup(
    mock: AsyncMock,
    expected_signature: str,
    *,
    call_index: int = 0,
    expected_kwargs: dict[str, Any] | None = None,
) -> None:
    """Assert a status lookup used the expected signature string value."""
    awaited_call = mock.await_args_list[call_index]
    signatures = awaited_call.args[0]
    assert len(signatures) == 1
    assert str(signatures[0]) == expected_signature
    if expected_kwargs is not None:
        assert awaited_call.kwargs == expected_kwargs


class TestSecurityCheckerInitialization:
    """Integration-ish tests for in-house security checker wiring."""

    def test_initialize_security_checker_disabled_returns_none(
        self, mock_app_config, mock_db_core
    ):
        """Returns `None` and avoids RPC wiring when disabled via config."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.SECURITY_CHECK_ENABLED = False
        executor = MagicMock()

        worker = TradingWorker.__new__(TradingWorker)
        worker.logger = MagicMock()
        worker._security_rpc_client = None
        worker._mint_info_provider = None

        with patch("helios.trading.worker.SolanaAsyncClient") as solana_client_cls:
            checker = TradingWorker._initialize_security_checker(
                worker, config, mock_db_core, executor
            )

        assert checker is None
        solana_client_cls.assert_not_called()

    def test_initialize_security_checker_enabled_builds_components(
        self, mock_app_config, mock_db_core
    ):
        """Creates MintInfoProvider and TokenSafetyChecker with the shared RPC pool."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        executor = MagicMock()
        executor.rpc_pool = MagicMock(name="rpc_pool")
        worker = TradingWorker.__new__(TradingWorker)
        worker.logger = MagicMock()
        worker._security_rpc_client = None
        worker._mint_info_provider = None

        with (
            patch("helios.trading.worker.MintInfoProvider") as mint_provider_cls,
            patch("helios.trading.worker.TokenSafetyChecker") as checker_cls,
        ):
            mint_provider = MagicMock()
            mint_provider_cls.return_value = mint_provider

            checker = MagicMock()
            checker_cls.return_value = checker

            result = TradingWorker._initialize_security_checker(
                worker, config, mock_db_core, executor
            )

        assert result is checker
        assert worker._security_rpc_client is None
        assert worker._mint_info_provider is mint_provider
        mint_provider_cls.assert_called_once_with(
            rpc_client=executor.rpc_pool, max_size=5000
        )
        checker_cls.assert_called_once_with(
            mint_info_source=mint_provider,
            db_core=mock_db_core,
            block_on_freeze_authority=True,
            block_on_transfer_hook=True,
            warn_on_mint_authority=True,
            empirical_honeypot_enabled=True,
            empirical_min_buys=10,
            empirical_window_minutes=30,
        )

    def test_initialize_security_checker_success_logger_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Broken success-path logging must not disable the checker."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        executor = MagicMock()
        executor.rpc_pool = MagicMock(name="rpc_pool")
        worker = TradingWorker.__new__(TradingWorker)
        worker.logger = MagicMock()
        worker.logger.info.side_effect = RuntimeError("logger down")
        worker._security_rpc_client = None
        worker._mint_info_provider = None

        with (
            patch("helios.trading.worker.MintInfoProvider") as mint_provider_cls,
            patch("helios.trading.worker.TokenSafetyChecker") as checker_cls,
        ):
            mint_provider = MagicMock()
            mint_provider_cls.return_value = mint_provider

            checker = MagicMock()
            checker_cls.return_value = checker

            result = TradingWorker._initialize_security_checker(
                worker, config, mock_db_core, executor
            )

        assert result is checker

    def test_initialize_security_checker_error_logger_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Broken error-path logging must still preserve fail-open startup behavior."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        executor = MagicMock()
        executor.rpc_pool = MagicMock(name="rpc_pool")
        worker = TradingWorker.__new__(TradingWorker)
        worker.logger = MagicMock()
        worker.logger.error.side_effect = RuntimeError("logger down")

        with patch(
            "helios.trading.worker.MintInfoProvider",
            side_effect=RuntimeError("rpc down"),
        ):
            result = TradingWorker._initialize_security_checker(
                worker, config, mock_db_core, executor
            )

        assert result is None

    def test_initialize_security_checker_exception_returns_none(
        self, mock_app_config, mock_db_core
    ):
        """Initialization errors are swallowed and return `None` (fail-closed)."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        executor = MagicMock()
        executor.rpc_pool = MagicMock(name="rpc_pool")
        worker = TradingWorker.__new__(TradingWorker)
        worker.logger = MagicMock()

        with patch(
            "helios.trading.worker.MintInfoProvider",
            side_effect=RuntimeError("rpc down"),
        ):
            result = TradingWorker._initialize_security_checker(
                worker, config, mock_db_core, executor
            )

        assert result is None
        worker.logger.error.assert_called_once()


class TestWorkerInitAndLifecycle:
    """Tests for `TradingWorker.__init__`, `cleanup`, `stop`, and helper utilities."""

    def test_init_wires_components_and_state(self, mock_app_config, mock_db_core):
        """Constructs the orchestrator and wires core components with expected dependencies."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)

        engine = MagicMock()
        executor = MagicMock()
        registry = MagicMock()
        bankroll = MagicMock()
        trade_logger = MagicMock()
        price_oracle = MagicMock()
        metrics = MagicMock()
        shutdown_event = asyncio.Event()
        wallet_cache = MagicMock()

        security_checker = MagicMock()

        with (
            patch(
                "helios.trading.worker.uuid.uuid4",
                return_value=MagicMock(hex="abcdef1234567890"),
            ),
            patch("helios.trading.worker.TradingDataAccess") as trading_dal_cls,
            patch("helios.trading.worker.SafetyGatekeeper") as safety_cls,
            patch(
                "helios.trading.worker.TradeExecutionHandler"
            ) as execution_handler_cls,
            patch("helios.trading.worker.TradeScreener") as screener_cls,
            patch("helios.trading.worker.RecoveryManager") as recovery_cls,
            patch("helios.trading.worker.EntryProcessor") as processor_cls,
            patch("helios.trading.worker.ReconciliationHandler") as reconciliation_cls,
            patch(
                "helios.trading.worker.TradingWorker._initialize_security_checker",
                return_value=security_checker,
            ) as init_security_mock,
        ):
            trading_dal = MagicMock()
            trading_dal_cls.return_value = trading_dal
            safety = MagicMock()
            safety_cls.return_value = safety
            execution_handler = MagicMock()
            execution_handler_cls.return_value = execution_handler
            screener = MagicMock()
            screener_cls.return_value = screener
            recovery_manager = MagicMock()
            recovery_cls.return_value = recovery_manager
            processor = MagicMock()
            processor_cls.return_value = processor
            reconciliation_handler = MagicMock()
            reconciliation_cls.return_value = reconciliation_handler

            worker = TradingWorker(
                config=config,
                db_core=mock_db_core,
                engine=engine,
                executor=executor,
                registry=registry,
                bankroll=bankroll,
                trade_logger=trade_logger,
                price_oracle=price_oracle,
                metrics=metrics,
                shutdown_event=shutdown_event,
                wallet_cache=wallet_cache,
            )

        assert worker.worker_id == "worker_abcdef12"
        assert worker.shutdown_event is shutdown_event
        assert worker.wallet_cache is wallet_cache
        assert worker.price_oracle is price_oracle
        assert worker._running is False
        assert worker._inventory_swap_in_flight is False
        assert worker._pause_announced is None
        assert worker._entry_disabled_announced is None

        trading_dal_cls.assert_called_once_with(mock_db_core)
        safety_cls.assert_called_once_with(mock_db_core)
        execution_handler_cls.assert_called_once_with(config, executor)
        init_security_mock.assert_called_once_with(config, mock_db_core, executor)
        screener_cls.assert_called_once_with(config, security_checker, metrics)
        recovery_cls.assert_called_once_with(
            config, mock_db_core, trading_dal, bankroll, executor, trade_logger, metrics
        )
        processor_cls.assert_called_once_with(
            config,
            mock_db_core,
            engine,
            bankroll,
            screener,
            execution_handler,
            metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        reconciliation_cls.assert_called_once_with(
            config,
            mock_db_core,
            bankroll,
            registry,
            trade_logger,
            metrics,
            recovery_manager,
        )

    @pytest.mark.asyncio
    async def test_cleanup_closes_security_rpc_client(
        self, mock_app_config, mock_db_core
    ):
        """Ensures `cleanup()` calls screener cleanup and closes the security RPC client."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.screener = MagicMock(cleanup=AsyncMock())
        worker._security_rpc_client = AsyncMock()
        worker._security_rpc_client.close = AsyncMock()
        worker._running = True

        await TradingWorker.cleanup(worker)

        worker.screener.cleanup.assert_awaited_once()
        worker._security_rpc_client.close.assert_awaited_once()
        assert worker._running is False

    @pytest.mark.asyncio
    async def test_cleanup_logs_warning_when_security_rpc_client_close_fails(
        self, mock_app_config, mock_db_core
    ):
        """Close failures are logged and do not raise."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.screener = MagicMock(cleanup=AsyncMock())
        worker._security_rpc_client = AsyncMock()
        worker._security_rpc_client.close = AsyncMock(
            side_effect=RuntimeError("close failed")
        )

        await TradingWorker.cleanup(worker)

        worker.logger.warning.assert_called_once()

    @pytest.mark.asyncio
    async def test_cleanup_treats_security_rpc_client_close_logging_as_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Logger failures during security RPC close handling do not escape cleanup."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.screener = MagicMock(cleanup=AsyncMock())
        worker._security_rpc_client = AsyncMock()
        worker._security_rpc_client.close = AsyncMock(
            side_effect=RuntimeError("close failed")
        )
        worker.logger.warning.side_effect = RuntimeError("logger failed")
        worker._running = True

        await TradingWorker.cleanup(worker)

        worker.screener.cleanup.assert_awaited_once()
        worker._security_rpc_client.close.assert_awaited_once()
        worker.logger.warning.assert_called_once()
        assert worker._running is False

    def test_stop_sets_running_false(self, mock_app_config, mock_db_core):
        """`stop()` flips the internal running flag."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker._running = True

        TradingWorker.stop(worker)
        assert worker._running is False

    def test_should_run_reaper_respects_interval_and_shutdown(
        self, mock_app_config, mock_db_core
    ):
        """Reaper runs after interval elapses unless shutdown is set."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        last_run = datetime.now(timezone.utc) - timedelta(
            seconds=TRADING_REAPER_RUN_INTERVAL_SECONDS + 1
        )
        assert TradingWorker._should_run_reaper(worker, last_run) is True

        worker.shutdown_event.set()
        assert TradingWorker._should_run_reaper(worker, last_run) is False

    @pytest.mark.asyncio
    async def test_interruptible_sleep_times_out_normally(
        self, mock_app_config, mock_db_core
    ):
        """A normal timeout in interruptible sleep is swallowed."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        await TradingWorker._interruptible_sleep(worker, 0.001)

    @pytest.mark.asyncio
    async def test_interruptible_sleep_returns_early_when_shutdown_set(
        self, mock_app_config, mock_db_core
    ):
        """Shutdown event interrupts sleep without waiting for timeout."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.shutdown_event.set()
        await TradingWorker._interruptible_sleep(worker, 60.0)


class TestRunLoop:
    """Integration-ish tests for the main worker loop."""

    @pytest.mark.asyncio
    async def test_run_startup_reconciliation_ambiguous_halts_and_records_metric(
        self, mock_app_config, mock_db_core
    ):
        """Halts immediately when startup reconciliation returns -1."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
        )

        worker._reconcile_stuck_reservations_on_startup = AsyncMock(return_value=-1)
        await TradingWorker.run(worker)

        assert worker._running is False
        metrics.increment_system_halt.assert_awaited_once_with(
            reason="RECONCILIATION_AMBIGUOUS"
        )

    @pytest.mark.asyncio
    async def test_run_startup_reconciliation_metrics_failure_does_not_block_halt(
        self, mock_app_config, mock_db_core
    ):
        """Metrics failures during halt recording must not prevent halting."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        metrics.increment_system_halt = AsyncMock(
            side_effect=RuntimeError("metrics down")
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
        )
        worker._reconcile_stuck_reservations_on_startup = AsyncMock(return_value=-1)

        await TradingWorker.run(worker)

        assert worker._running is False
        metrics.increment_system_halt.assert_awaited_once_with(
            reason="RECONCILIATION_AMBIGUOUS"
        )

    @pytest.mark.asyncio
    async def test_run_startup_reconciliation_positive_logs_info(
        self, mock_app_config, mock_db_core
    ):
        """Positive reconciliation result logs the roll-back count."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
        )
        worker.shutdown_event.set()  # skip loop body after reconciliation
        worker._reconcile_stuck_reservations_on_startup = AsyncMock(return_value=2)

        await TradingWorker.run(worker)

        assert any(
            c.args and "Startup reconciliation completed" in str(c.args[0])
            for c in worker.logger.info.call_args_list
        )

    @pytest.mark.asyncio
    async def test_run_fee_buffer_breach_halts_worker(
        self, mock_app_config, mock_db_core
    ):
        """Fee buffer breach halts the worker and avoids processing."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.recovery_manager = MagicMock(reap_stale_claims=AsyncMock())
        worker.safety = MagicMock(is_trading_paused=AsyncMock(return_value=False))

        worker._reconcile_stuck_reservations_on_startup = AsyncMock(return_value=0)
        worker._check_fee_buffer = AsyncMock(return_value=False)
        worker._process_batch = AsyncMock()

        await TradingWorker.run(worker)

        assert worker._running is False
        worker._process_batch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_trading_disabled_sleeps_and_skips_processing(
        self, mock_app_config, mock_db_core
    ):
        """TRADING_ENABLED=false triggers empty-batch sleep and skips processing."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.TRADING_ENABLED = False

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.recovery_manager = MagicMock(reap_stale_claims=AsyncMock())
        worker.safety = MagicMock(is_trading_paused=AsyncMock(return_value=False))

        worker._reconcile_stuck_reservations_on_startup = AsyncMock(return_value=0)
        worker._check_fee_buffer = AsyncMock(return_value=True)
        worker._process_batch = AsyncMock()

        async def _sleep_and_stop(_: float) -> None:
            worker.shutdown_event.set()

        with patch(
            "helios.trading.worker.asyncio.sleep",
            new=AsyncMock(side_effect=_sleep_and_stop),
        ) as sleep_mock:
            await asyncio.wait_for(TradingWorker.run(worker), timeout=1.0)

        sleep_mock.assert_awaited()
        worker._process_batch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_trading_paused_sleeps_and_skips_processing(
        self, mock_app_config, mock_db_core
    ):
        """Safety pause triggers empty-batch sleep and skips processing."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.TRADING_ENABLED = True

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.recovery_manager = MagicMock(reap_stale_claims=AsyncMock())
        worker.safety = MagicMock(is_trading_paused=AsyncMock(return_value=True))

        worker._reconcile_stuck_reservations_on_startup = AsyncMock(return_value=0)
        worker._check_fee_buffer = AsyncMock(return_value=True)
        worker._process_batch = AsyncMock()

        async def _sleep_and_stop(_: float) -> None:
            worker.shutdown_event.set()

        with patch(
            "helios.trading.worker.asyncio.sleep",
            new=AsyncMock(side_effect=_sleep_and_stop),
        ) as sleep_mock:
            await asyncio.wait_for(TradingWorker.run(worker), timeout=1.0)

        sleep_mock.assert_awaited()
        worker._process_batch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_processed_zero_uses_empty_batch_sleep(
        self, mock_app_config, mock_db_core
    ):
        """A processed_count of 0 uses TRADING_WORKER_SLEEP_EMPTY_BATCH via interruptible sleep."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.ENABLE_SOL_INPUT = False

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.recovery_manager = MagicMock(reap_stale_claims=AsyncMock())
        worker.safety = MagicMock(is_trading_paused=AsyncMock(return_value=False))

        worker._reconcile_stuck_reservations_on_startup = AsyncMock(return_value=0)
        worker._check_fee_buffer = AsyncMock(return_value=True)
        worker._process_batch = AsyncMock(return_value=0)
        worker._should_run_reaper = MagicMock(return_value=False)

        async def _sleep_and_stop(duration: float) -> None:
            assert duration == TRADING_WORKER_SLEEP_EMPTY_BATCH
            worker.shutdown_event.set()

        worker._interruptible_sleep = AsyncMock(side_effect=_sleep_and_stop)

        await asyncio.wait_for(TradingWorker.run(worker), timeout=1.0)

        worker._interruptible_sleep.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_single_iteration_processes_batch_reaper_and_sol_tasks(
        self, mock_app_config, mock_db_core
    ):
        """Runs one loop iteration: fee buffer, gating, batch, reaper, and SOL tasks."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        recovery_manager = MagicMock()
        recovery_manager.reap_stale_claims = AsyncMock()
        safety = MagicMock()
        safety.is_trading_paused = AsyncMock(return_value=False)

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=create_autospec(PriceOraclePort, instance=True, spec_set=True),
        )
        worker.recovery_manager = recovery_manager
        worker.safety = safety

        worker._reconcile_stuck_reservations_on_startup = AsyncMock(return_value=0)
        worker._check_fee_buffer = AsyncMock(return_value=True)
        worker._process_batch = AsyncMock(return_value=1)
        worker._should_run_reaper = MagicMock(return_value=True)
        worker._check_and_replenish_sol = AsyncMock()
        worker._check_and_rebalance = AsyncMock()
        worker._log_inventory_snapshot = AsyncMock()

        async def _sleep_and_stop(_: float) -> None:
            worker.shutdown_event.set()

        worker._interruptible_sleep = AsyncMock(side_effect=_sleep_and_stop)

        await asyncio.wait_for(TradingWorker.run(worker), timeout=1.0)

        worker._check_fee_buffer.assert_awaited_once()
        worker._process_batch.assert_awaited_once()
        recovery_manager.reap_stale_claims.assert_awaited_once()
        worker._check_and_replenish_sol.assert_awaited_once()
        worker._check_and_rebalance.assert_awaited_once()
        worker._log_inventory_snapshot.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_unhandled_exception_increments_critical_errors_and_sleeps(
        self, mock_app_config, mock_db_core
    ):
        """Unhandled exceptions in the loop increment metrics and back off."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
        )
        worker.recovery_manager = MagicMock(reap_stale_claims=AsyncMock())
        worker.safety = MagicMock(is_trading_paused=AsyncMock(return_value=False))

        worker._reconcile_stuck_reservations_on_startup = AsyncMock(return_value=0)
        worker._check_fee_buffer = AsyncMock(return_value=True)
        worker._process_batch = AsyncMock(side_effect=RuntimeError("boom"))
        worker._should_run_reaper = MagicMock(return_value=False)

        async def _sleep_and_stop(_: float) -> None:
            worker.shutdown_event.set()

        with patch(
            "helios.trading.worker.asyncio.sleep",
            new=AsyncMock(side_effect=_sleep_and_stop),
        ):
            await asyncio.wait_for(TradingWorker.run(worker), timeout=1.0)

        metrics.increment_critical_errors.assert_awaited_once_with(
            error_type="worker_crash"
        )

    @pytest.mark.asyncio
    async def test_run_unhandled_exception_metric_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Worker crash metrics should not be allowed to crash the main loop."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        metrics.increment_critical_errors = AsyncMock(
            side_effect=RuntimeError("metric down")
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
        )
        worker.recovery_manager = MagicMock(reap_stale_claims=AsyncMock())
        worker.safety = MagicMock(is_trading_paused=AsyncMock(return_value=False))

        worker._reconcile_stuck_reservations_on_startup = AsyncMock(return_value=0)
        worker._check_fee_buffer = AsyncMock(return_value=True)
        worker._process_batch = AsyncMock(side_effect=RuntimeError("boom"))
        worker._should_run_reaper = MagicMock(return_value=False)

        async def _sleep_and_stop(_: float) -> None:
            worker.shutdown_event.set()

        with patch(
            "helios.trading.worker.asyncio.sleep",
            new=AsyncMock(side_effect=_sleep_and_stop),
        ) as sleep_mock:
            await asyncio.wait_for(TradingWorker.run(worker), timeout=1.0)

        metrics.increment_critical_errors.assert_awaited_once_with(
            error_type="worker_crash"
        )
        sleep_mock.assert_awaited()

    @pytest.mark.asyncio
    async def test_run_fee_buffer_halt_logger_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Broken halt logging must not prevent the worker from stopping."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.recovery_manager = MagicMock(reap_stale_claims=AsyncMock())
        worker.safety = MagicMock(is_trading_paused=AsyncMock(return_value=False))
        worker.logger.critical.side_effect = RuntimeError("logger down")

        worker._reconcile_stuck_reservations_on_startup = AsyncMock(return_value=0)
        worker._check_fee_buffer = AsyncMock(return_value=False)
        worker._process_batch = AsyncMock()

        await TradingWorker.run(worker)

        assert worker._running is False
        worker._process_batch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_unhandled_exception_logger_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Broken crash logging must not bypass critical-error metrics and backoff."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
        )
        worker.recovery_manager = MagicMock(reap_stale_claims=AsyncMock())
        worker.safety = MagicMock(is_trading_paused=AsyncMock(return_value=False))
        worker.logger.critical.side_effect = RuntimeError("logger down")

        worker._reconcile_stuck_reservations_on_startup = AsyncMock(return_value=0)
        worker._check_fee_buffer = AsyncMock(return_value=True)
        worker._process_batch = AsyncMock(side_effect=RuntimeError("boom"))
        worker._should_run_reaper = MagicMock(return_value=False)

        async def _sleep_and_stop(_: float) -> None:
            worker.shutdown_event.set()

        with patch(
            "helios.trading.worker.asyncio.sleep",
            new=AsyncMock(side_effect=_sleep_and_stop),
        ) as sleep_mock:
            await asyncio.wait_for(TradingWorker.run(worker), timeout=1.0)

        metrics.increment_critical_errors.assert_awaited_once_with(
            error_type="worker_crash"
        )
        sleep_mock.assert_awaited()


class TestRuntimeDecisionGateLogging:
    """Focused tests for best-effort runtime gate logging."""

    def test_check_trading_enabled_logger_failure_preserves_false_return(
        self, mock_app_config, mock_db_core
    ):
        """Broken gate logging must not re-enable trading."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.TRADING_ENABLED = False

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.logger.warning.side_effect = RuntimeError("logger down")

        enabled = TradingWorker._check_trading_enabled(worker)

        assert enabled is False
        assert worker._entry_disabled_announced is True

    @pytest.mark.asyncio
    async def test_check_trading_paused_logger_failure_preserves_pause(
        self, mock_app_config, mock_db_core
    ):
        """Broken pause logging must not reopen entry flow."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.safety = MagicMock(is_trading_paused=AsyncMock(return_value=True))
        worker.logger.warning.side_effect = RuntimeError("logger down")

        paused = await TradingWorker._check_trading_paused(worker)

        assert paused is True
        assert worker._pause_announced is True


class TestStartupReconciliation:
    """Tests for `_reconcile_stuck_reservations_on_startup` strategy and DAL interactions."""

    @pytest.mark.asyncio
    async def test_reconcile_no_stuck_returns_zero(self, mock_app_config, mock_db_core):
        """No stuck reservations -> returns 0 and avoids RPC calls."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(return_value=[])
        db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        with patch("helios.trading.worker.SolanaAsyncClient") as solana_client_cls:
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == 0
        solana_client_cls.assert_not_called()

    @pytest.mark.asyncio
    async def test_reconcile_no_stuck_logger_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Broken no-stuck logging must not turn a clean startup into a halt."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(return_value=[])
        db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.logger.info.side_effect = RuntimeError("logger down")

        with patch("helios.trading.worker.SolanaAsyncClient") as solana_client_cls:
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == 0
        solana_client_cls.assert_not_called()

    @pytest.mark.asyncio
    async def test_reconcile_confirmed_success_halts_without_rollback(
        self, mock_app_config, mock_db_core
    ):
        """Confirmed success on-chain but no position -> returns -1 (halt)."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 1,
                    "prediction_pool_address": "pool1",
                    "pending_tx_sig": "sig_ok",
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])

        bankroll = AsyncMock(spec=BankrollPort)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=bankroll,
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock(
            return_value=_FakeSignatureStatusesResponse(
                [_FakeSignatureStatus(err=None)]
            )
        )
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == -1
        bankroll.rollback_reservation.assert_not_awaited()
        rpc_client.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reconcile_confirmed_success_reconstructs_unique_intent_with_settlement_mint(
        self, mock_app_config, mock_db_core
    ):
        """Confirmed startup trades reconstruct from the persisted intent and preserve the rail."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 11,
                    "prediction_pool_address": "pool_usd1_recover",
                    "pending_tx_sig": "sig_usd1_recover",
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(
            return_value=[
                {
                    "intent_id": "intent_usd1",
                    "pool_address": "pool_usd1_recover",
                    "token_address": "mint_usd1_recover",
                    "amount_usd": Decimal("25.00"),
                    "settlement_mint": USD1_MINT_ADDRESS,
                    "tx_signature": None,
                    "created_at": datetime.now(timezone.utc),
                }
            ]
        )
        db.update_intent_executed = AsyncMock(return_value=None)

        bankroll = AsyncMock(spec=BankrollPort)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=bankroll,
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.recovery_manager = MagicMock()
        worker.recovery_manager._reconstruct_position_from_intent = AsyncMock(
            return_value=True
        )

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock(
            return_value=_FakeSignatureStatusesResponse(
                [_FakeSignatureStatus(err=None)]
            )
        )
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == 0
        db.update_intent_executed.assert_awaited_once_with(
            "intent_usd1",
            "sig_usd1_recover",
        )
        worker.recovery_manager._reconstruct_position_from_intent.assert_awaited_once()
        reconstructed_intent = (
            worker.recovery_manager._reconstruct_position_from_intent.await_args.args[0]
        )
        assert reconstructed_intent["tx_signature"] == "sig_usd1_recover"
        assert reconstructed_intent["settlement_mint"] == USD1_MINT_ADDRESS
        bankroll.rollback_reservation.assert_not_awaited()
        rpc_client.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reconcile_signature_status_falls_back_to_raw_string_payload(
        self, mock_app_config, mock_db_core
    ):
        """Startup reconciliation retries with a raw string when Signature payloads are rejected."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 13,
                    "prediction_pool_address": "pool_signature_fallback",
                    "pending_tx_sig": VALID_SIGNATURE,
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])

        bankroll = AsyncMock(spec=BankrollPort)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=bankroll,
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock(
            side_effect=[
                TypeError("signature objects unsupported"),
                _FakeSignatureStatusesResponse([_FakeSignatureStatus(err=None)]),
            ]
        )
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == -1
        assert rpc_client.get_signature_statuses.await_count == 2
        _assert_signature_status_lookup(
            rpc_client.get_signature_statuses,
            VALID_SIGNATURE,
            call_index=0,
            expected_kwargs={"search_transaction_history": True},
        )
        assert not isinstance(
            rpc_client.get_signature_statuses.await_args_list[0].args[0][0],
            str,
        )
        _assert_signature_status_lookup(
            rpc_client.get_signature_statuses,
            VALID_SIGNATURE,
            call_index=1,
            expected_kwargs={"search_transaction_history": True},
        )
        assert isinstance(
            rpc_client.get_signature_statuses.await_args_list[1].args[0][0],
            str,
        )
        bankroll.rollback_reservation.assert_not_awaited()
        rpc_client.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reconcile_signature_status_falls_back_to_secondary_rpc_and_switches_executor(
        self, mock_app_config, mock_db_core
    ):
        """Startup reconciliation should try later configured RPCs before halting."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.SOLANA_RPC_ENDPOINTS = [
            "https://rpc-primary.invalid/token",
            "https://rpc-secondary.invalid",
        ]
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 14,
                    "prediction_pool_address": "pool_rpc_endpoint_fallback",
                    "pending_tx_sig": VALID_SIGNATURE,
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])
        db.clear_claims_and_mark_failed = AsyncMock(return_value=None)

        bankroll = AsyncMock(spec=BankrollPort)
        bankroll.rollback_reservation = AsyncMock(
            return_value=ReservationRolledBack(reservation_id=14)
        )
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=bankroll,
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        primary_rpc = AsyncMock()
        primary_rpc.get_signature_statuses = AsyncMock(
            side_effect=RuntimeError("primary rpc down")
        )
        secondary_rpc = AsyncMock()
        secondary_rpc.get_signature_statuses = AsyncMock(
            return_value=_FakeSignatureStatusesResponse(
                [_FakeSignatureStatus(err={"InstructionError": [0, "Custom"]})]
            )
        )
        recovery_executor = MagicMock()
        recovery_executor.rpc_clients = [primary_rpc, secondary_rpc]
        recovery_executor.rpc_endpoints = list(config.SOLANA_RPC_ENDPOINTS)
        recovery_executor.switch_rpc_endpoint = MagicMock()
        worker.recovery_manager = MagicMock(executor=recovery_executor)

        result = await TradingWorker._reconcile_stuck_reservations_on_startup(worker)

        assert result == 1
        _assert_signature_status_lookup(
            primary_rpc.get_signature_statuses,
            VALID_SIGNATURE,
            expected_kwargs={"search_transaction_history": True},
        )
        _assert_signature_status_lookup(
            secondary_rpc.get_signature_statuses,
            VALID_SIGNATURE,
            expected_kwargs={"search_transaction_history": True},
        )
        recovery_executor.switch_rpc_endpoint.assert_called_once_with(1)
        bankroll.rollback_reservation.assert_awaited_once_with(
            reservation_id=14, notes="STARTUP_RECONCILIATION"
        )
        db.clear_claims_and_mark_failed.assert_awaited_once_with(
            ANY,
            ["pool_rpc_endpoint_fallback"],
        )

    @pytest.mark.asyncio
    async def test_reconcile_signature_status_falls_back_when_primary_response_is_unknown(
        self, mock_app_config, mock_db_core
    ):
        """A non-classifying primary response should not block later definitive RPC answers."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.SOLANA_RPC_ENDPOINTS = [
            "https://rpc-primary.invalid/token",
            "https://rpc-secondary.invalid",
        ]
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 15,
                    "prediction_pool_address": "pool_rpc_unknown_then_failed",
                    "pending_tx_sig": VALID_SIGNATURE,
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])
        db.clear_claims_and_mark_failed = AsyncMock(return_value=None)

        bankroll = AsyncMock(spec=BankrollPort)
        bankroll.rollback_reservation = AsyncMock(
            return_value=ReservationRolledBack(reservation_id=15)
        )
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=bankroll,
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        primary_rpc = AsyncMock()
        primary_rpc.get_signature_statuses = AsyncMock(
            return_value=_FakeSignatureStatusesResponse([])
        )
        secondary_rpc = AsyncMock()
        secondary_rpc.get_signature_statuses = AsyncMock(
            return_value=_FakeSignatureStatusesResponse(
                [_FakeSignatureStatus(err={"InstructionError": [0, "Custom"]})]
            )
        )
        recovery_executor = MagicMock()
        recovery_executor.rpc_clients = [primary_rpc, secondary_rpc]
        recovery_executor.rpc_endpoints = list(config.SOLANA_RPC_ENDPOINTS)
        recovery_executor.switch_rpc_endpoint = MagicMock()
        worker.recovery_manager = MagicMock(executor=recovery_executor)

        result = await TradingWorker._reconcile_stuck_reservations_on_startup(worker)

        assert result == 1
        _assert_signature_status_lookup(
            primary_rpc.get_signature_statuses,
            VALID_SIGNATURE,
            expected_kwargs={"search_transaction_history": True},
        )
        _assert_signature_status_lookup(
            secondary_rpc.get_signature_statuses,
            VALID_SIGNATURE,
            expected_kwargs={"search_transaction_history": True},
        )
        recovery_executor.switch_rpc_endpoint.assert_called_once_with(1)
        bankroll.rollback_reservation.assert_awaited_once_with(
            reservation_id=15, notes="STARTUP_RECONCILIATION"
        )
        db.clear_claims_and_mark_failed.assert_awaited_once_with(
            ANY,
            ["pool_rpc_unknown_then_failed"],
        )

    @pytest.mark.asyncio
    async def test_reconcile_confirmed_success_clears_stale_sibling_intents(
        self, mock_app_config, mock_db_core
    ):
        """Confirmed startup reconstruction clears stale sibling intents from the same claim."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        stale_created_at = datetime.now(timezone.utc) - timedelta(
            seconds=INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
        )
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 12,
                    "prediction_pool_address": "pool_cleanup_siblings",
                    "pending_tx_sig": "sig_cleanup_siblings",
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(
            return_value=[
                {
                    "intent_id": "intent_selected",
                    "pool_address": "pool_cleanup_siblings",
                    "token_address": "mint_cleanup_siblings",
                    "amount_usd": Decimal("25.00"),
                    "settlement_mint": USD1_MINT_ADDRESS,
                    "tx_signature": None,
                    "created_at": datetime.now(timezone.utc),
                },
                {
                    "intent_id": "intent_stale_sibling",
                    "pool_address": "pool_cleanup_siblings",
                    "token_address": "mint_cleanup_siblings",
                    "amount_usd": Decimal("25.00"),
                    "settlement_mint": USD1_MINT_ADDRESS,
                    "tx_signature": None,
                    "created_at": stale_created_at,
                },
            ]
        )
        db.update_intent_executed = AsyncMock(return_value=None)

        bankroll = AsyncMock(spec=BankrollPort)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=bankroll,
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.recovery_manager = MagicMock()
        worker.recovery_manager._reconstruct_position_from_intent = AsyncMock(
            return_value=True
        )

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock(
            return_value=_FakeSignatureStatusesResponse(
                [_FakeSignatureStatus(err=None)]
            )
        )
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == 0
        worker.recovery_manager._reconstruct_position_from_intent.assert_awaited_once()
        assert (
            worker.recovery_manager._reconstruct_position_from_intent.await_args.kwargs[
                "sibling_intent_ids_to_fail"
            ]
            == ["intent_stale_sibling"]
        )
        bankroll.rollback_reservation.assert_not_awaited()
        rpc_client.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reconcile_halts_when_confirmed_signature_has_fresh_unsigned_sibling_intent(
        self, mock_app_config, mock_db_core
    ):
        """Confirmed startup recovery halts if another fresh non-durable intent still exists."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 12,
                    "prediction_pool_address": "pool_startup_ambiguous",
                    "pending_tx_sig": "sig_confirmed",
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(
            return_value=[
                {
                    "intent_id": "intent_confirmed",
                    "tx_signature": None,
                    "settlement_mint": USD1_MINT_ADDRESS,
                    "created_at": datetime.now(timezone.utc),
                },
                {
                    "intent_id": "intent_fresh_sibling",
                    "tx_signature": None,
                    "settlement_mint": USD1_MINT_ADDRESS,
                    "created_at": datetime.now(timezone.utc),
                },
            ]
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.recovery_manager = MagicMock()
        worker.recovery_manager._reconstruct_position_from_intent = AsyncMock(
            return_value=True
        )

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock(
            return_value=_FakeSignatureStatusesResponse(
                [_FakeSignatureStatus(err=None)]
            )
        )
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == -1
        assert rpc_client.get_signature_statuses.await_count == 1
        _assert_signature_status_lookup(
            rpc_client.get_signature_statuses,
            "sig_confirmed",
            expected_kwargs={"search_transaction_history": True},
        )
        db.update_intent_executed.assert_not_awaited()
        worker.recovery_manager._reconstruct_position_from_intent.assert_not_awaited()
        worker.bankroll.rollback_reservation.assert_not_awaited()
        rpc_client.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reconcile_halt_logger_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Broken halt logging must still preserve startup halt behavior."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 1,
                    "prediction_pool_address": "pool1",
                    "pending_tx_sig": "sig_ok",
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])

        bankroll = AsyncMock(spec=BankrollPort)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=bankroll,
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.logger.critical.side_effect = RuntimeError("logger down")

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock(
            return_value=_FakeSignatureStatusesResponse(
                [_FakeSignatureStatus(err=None)]
            )
        )
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == -1
        bankroll.rollback_reservation.assert_not_awaited()
        rpc_client.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reconcile_unknown_status_halts(self, mock_app_config, mock_db_core):
        """Unknown/expired signature status -> returns -1 (halt)."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 1,
                    "prediction_pool_address": "pool1",
                    "pending_tx_sig": "sig_unknown",
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock(
            return_value=_FakeSignatureStatusesResponse([None])
        )
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == -1
        rpc_client.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reconcile_rpc_error_halts(self, mock_app_config, mock_db_core):
        """RPC errors during signature verification halt for safety."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 1,
                    "prediction_pool_address": "pool1",
                    "pending_tx_sig": "sig_err",
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock(
            side_effect=RuntimeError("rpc failed")
        )
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == -1
        rpc_client.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reconcile_outer_exception_halts(self, mock_app_config, mock_db_core):
        """Unexpected errors (e.g., DAL failure) halt for safety."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            side_effect=RuntimeError("db down")
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        result = await TradingWorker._reconcile_stuck_reservations_on_startup(worker)
        assert result == -1

    @pytest.mark.asyncio
    async def test_reconcile_failed_tx_rolls_back_and_clears_claims_as_failed(
        self, mock_app_config, mock_db_core
    ):
        """Confirmed failed tx -> auto-rollback and fully clear the claim."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 7,
                    "prediction_pool_address": "pool7",
                    "pending_tx_sig": "sig_failed",
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])
        db.clear_claims_and_mark_failed = AsyncMock()

        bankroll = AsyncMock(spec=BankrollPort)
        bankroll.rollback_reservation = AsyncMock(
            return_value=ReservationRolledBack(reservation_id=7)
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=bankroll,
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock(
            return_value=_FakeSignatureStatusesResponse(
                [_FakeSignatureStatus(err={"code": 1})]
            )
        )
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == 1
        bankroll.rollback_reservation.assert_awaited_once_with(
            reservation_id=7, notes="STARTUP_RECONCILIATION"
        )
        db.clear_claims_and_mark_failed.assert_awaited_once_with(ANY, ["pool7"])
        rpc_client.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reconcile_no_real_signature_rolls_back_without_rpc_status_check(
        self, mock_app_config, mock_db_core
    ):
        """No real signature ('unknown' / 'pending_*') skips status check and auto-rolls back."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 2,
                    "prediction_pool_address": "pool2",
                    "pending_tx_sig": "unknown",
                },
                {
                    "id": 3,
                    "prediction_pool_address": "pool3",
                    "pending_tx_sig": "pending_abc",
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])
        db.clear_claims_and_mark_failed = AsyncMock()

        bankroll = AsyncMock(spec=BankrollPort)
        bankroll.rollback_reservation = AsyncMock(
            return_value=ReservationRolledBack(reservation_id=2)
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=bankroll,
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock()
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == 2
        rpc_client.get_signature_statuses.assert_not_awaited()
        assert bankroll.rollback_reservation.await_count == 2
        assert db.clear_claims_and_mark_failed.await_count == 2
        rpc_client.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reconcile_rollback_logger_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Broken rollback-path logging must not suppress safe startup rollback."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 2,
                    "prediction_pool_address": "pool2",
                    "pending_tx_sig": "unknown",
                }
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])
        db.clear_claims_and_mark_failed = AsyncMock()

        bankroll = AsyncMock(spec=BankrollPort)
        bankroll.rollback_reservation = AsyncMock(
            return_value=ReservationRolledBack(reservation_id=2)
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=bankroll,
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.logger.warning.side_effect = RuntimeError("logger down")

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock()
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == 1
        rpc_client.get_signature_statuses.assert_not_awaited()
        bankroll.rollback_reservation.assert_awaited_once_with(
            reservation_id=2, notes="STARTUP_RECONCILIATION"
        )
        db.clear_claims_and_mark_failed.assert_awaited_once_with(ANY, ["pool2"])
        rpc_client.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reconcile_uses_intent_signature_when_pending_signature_is_not_real(
        self, mock_app_config, mock_db_core
    ):
        """A real signature on execution intents is sufficient to halt for manual review."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 4,
                    "prediction_pool_address": "pool4",
                    "pending_tx_sig": "pending_abc",
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(
            return_value=[{"intent_id": "intent_1", "tx_signature": "sig_intent"}]
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock(
            return_value=_FakeSignatureStatusesResponse(
                [_FakeSignatureStatus(err=None)]
            )
        )
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == -1
        assert rpc_client.get_signature_statuses.await_count == 1
        _assert_signature_status_lookup(
            rpc_client.get_signature_statuses,
            "sig_intent",
            expected_kwargs={"search_transaction_history": True},
        )
        worker.bankroll.rollback_reservation.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reconcile_halts_when_single_intent_has_conflicting_real_signature(
        self, mock_app_config, mock_db_core
    ):
        """A single conflicting real intent signature must halt instead of being rewritten."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 41,
                    "prediction_pool_address": "pool_conflicting_sig",
                    "pending_tx_sig": "sig_from_reservation",
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(
            return_value=[
                {
                    "intent_id": "intent_conflict",
                    "tx_signature": "sig_from_intent",
                    "created_at": datetime.now(timezone.utc),
                }
            ]
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock(
            return_value=_FakeSignatureStatusesResponse(
                [_FakeSignatureStatus(err=None)]
            )
        )
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == -1
        rpc_client.get_signature_statuses.assert_not_awaited()
        db.update_intent_executed.assert_not_awaited()
        worker.bankroll.rollback_reservation.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reconcile_fresh_missing_signature_intent_halts_without_rpc_status_check(
        self, mock_app_config, mock_db_core
    ):
        """Fresh non-durable intents halt startup reconciliation without an RPC lookup."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 5,
                    "prediction_pool_address": "pool5",
                    "pending_tx_sig": "pending_abc",
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(
            return_value=[
                {
                    "intent_id": "intent_fresh",
                    "tx_signature": None,
                    "created_at": datetime.now(timezone.utc),
                }
            ]
        )
        db.update_intent_failed = AsyncMock()
        db.clear_claims_and_mark_failed = AsyncMock()

        bankroll = AsyncMock(spec=BankrollPort)
        bankroll.rollback_reservation = AsyncMock(
            return_value=ReservationRolledBack(reservation_id=5)
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=bankroll,
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock()
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == -1
        rpc_client.get_signature_statuses.assert_not_awaited()
        db.update_intent_failed.assert_not_awaited()
        bankroll.rollback_reservation.assert_not_awaited()
        db.clear_claims_and_mark_failed.assert_not_awaited()
        rpc_client.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reconcile_expired_missing_signature_intent_marks_failed_then_rolls_back(
        self, mock_app_config, mock_db_core
    ):
        """Expired non-durable intents are failed before startup rollback."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 6,
                    "prediction_pool_address": "pool6",
                    "pending_tx_sig": "pending_abc",
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(
            return_value=[
                {
                    "intent_id": "intent_expired",
                    "tx_signature": None,
                    "created_at": datetime.now(timezone.utc)
                    - timedelta(seconds=INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5),
                }
            ]
        )
        db.update_intent_failed = AsyncMock()
        db.clear_claims_and_mark_failed = AsyncMock()

        bankroll = AsyncMock(spec=BankrollPort)
        bankroll.rollback_reservation = AsyncMock(
            return_value=ReservationRolledBack(reservation_id=6)
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=bankroll,
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock()
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == 1
        rpc_client.get_signature_statuses.assert_not_awaited()
        db.update_intent_failed.assert_awaited_once_with("intent_expired")
        bankroll.rollback_reservation.assert_awaited_once_with(
            reservation_id=6, notes="STARTUP_RECONCILIATION"
        )
        db.clear_claims_and_mark_failed.assert_awaited_once_with(ANY, ["pool6"])
        rpc_client.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reconcile_rollback_failure_does_not_clear_claims(
        self, mock_app_config, mock_db_core
    ):
        """Rollback failure logs and leaves claim state untouched."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 9,
                    "prediction_pool_address": "pool9",
                    "pending_tx_sig": "unknown",
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])
        db.clear_claims_and_mark_failed = AsyncMock()

        bankroll = AsyncMock(spec=BankrollPort)
        bankroll.rollback_reservation = AsyncMock(
            return_value=ReservationRollbackFailed(
                code="not_pending",
                message="not pending",
            )
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=bankroll,
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock()
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == 0
        db.clear_claims_and_mark_failed.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reconcile_cleanup_failure_after_rollback_disarms_claim_then_halts(
        self, mock_app_config, mock_db_core
    ):
        """Cleanup failure after rollback should still clear stale refund state."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 10,
                    "prediction_pool_address": "pool10",
                    "pending_tx_sig": "unknown",
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])
        db.clear_claims_and_mark_failed = AsyncMock(
            side_effect=RuntimeError("claim cleanup down")
        )
        db.clear_claim_after_reservation_rollback = AsyncMock()

        bankroll = AsyncMock(spec=BankrollPort)
        bankroll.rollback_reservation = AsyncMock(
            return_value=ReservationRolledBack(reservation_id=10)
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=bankroll,
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock()
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == -1
        bankroll.rollback_reservation.assert_awaited_once_with(
            reservation_id=10, notes="STARTUP_RECONCILIATION"
        )
        db.clear_claims_and_mark_failed.assert_awaited_once_with(ANY, ["pool10"])
        db.clear_claim_after_reservation_rollback.assert_awaited_once_with(
            ANY, "pool10"
        )
        rpc_client.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reconcile_confirmed_failed_real_tx_marks_single_synthetic_intent_failed(
        self, mock_app_config, mock_db_core
    ):
        """A confirmed failed startup tx must release the linked synthetic intent lock."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 11,
                    "prediction_pool_address": "pool11",
                    "pending_tx_sig": "REAL_SIG_FAILED_STARTUP",
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(
            return_value=[
                {
                    "intent_id": 901,
                    "tx_signature": "pending_deadbeef",
                    "created_at": datetime.now(timezone.utc),
                }
            ]
        )
        db.update_intent_failed = AsyncMock()
        db.clear_claims_and_mark_failed = AsyncMock()

        bankroll = AsyncMock(spec=BankrollPort)
        bankroll.rollback_reservation = AsyncMock(
            return_value=ReservationRolledBack(reservation_id=11)
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=bankroll,
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock(
            return_value=_FakeSignatureStatusesResponse(
                [_FakeSignatureStatus(err={"InstructionError": [0, "Custom"]})]
            )
        )
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == 1
        db.update_intent_failed.assert_awaited_once_with(901)
        bankroll.rollback_reservation.assert_awaited_once_with(
            reservation_id=11, notes="STARTUP_RECONCILIATION"
        )
        db.clear_claims_and_mark_failed.assert_awaited_once_with(ANY, ["pool11"])
        assert rpc_client.get_signature_statuses.await_count == 1
        _assert_signature_status_lookup(
            rpc_client.get_signature_statuses,
            "REAL_SIG_FAILED_STARTUP",
            expected_kwargs={"search_transaction_history": True},
        )
        rpc_client.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reconcile_confirmed_failed_real_tx_with_fresh_sibling_halts_for_manual_review(
        self, mock_app_config, mock_db_core
    ):
        """A fresh non-durable sibling keeps confirmed-failure startup recovery ambiguous."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_pending_reservations_without_positions = AsyncMock(
            return_value=[
                {
                    "id": 12,
                    "prediction_pool_address": "pool12",
                    "pending_tx_sig": "REAL_SIG_FAILED_AMBIGUOUS",
                },
            ]
        )
        db.get_unreconciled_intents_for_claim = AsyncMock(
            return_value=[
                {
                    "intent_id": 902,
                    "tx_signature": "REAL_SIG_FAILED_AMBIGUOUS",
                    "created_at": datetime.now(timezone.utc),
                },
                {
                    "intent_id": 903,
                    "tx_signature": None,
                    "created_at": datetime.now(timezone.utc),
                },
            ]
        )

        bankroll = AsyncMock(spec=BankrollPort)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=bankroll,
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        rpc_client = AsyncMock()
        rpc_client.get_signature_statuses = AsyncMock(
            return_value=_FakeSignatureStatusesResponse(
                [_FakeSignatureStatus(err={"InstructionError": [0, "Custom"]})]
            )
        )
        rpc_client.close = AsyncMock()

        with patch("helios.trading.worker.SolanaAsyncClient", return_value=rpc_client):
            result = await TradingWorker._reconcile_stuck_reservations_on_startup(
                worker
            )

        assert result == -1
        db.update_intent_failed.assert_not_awaited()
        bankroll.rollback_reservation.assert_not_awaited()
        db.clear_claims_and_mark_failed.assert_not_awaited()
        assert rpc_client.get_signature_statuses.await_count == 1
        _assert_signature_status_lookup(
            rpc_client.get_signature_statuses,
            "REAL_SIG_FAILED_AMBIGUOUS",
            expected_kwargs={"search_transaction_history": True},
        )
        rpc_client.close.assert_awaited_once()


class TestRebalancing:
    """Tests for `_check_and_rebalance` multi-currency inventory drift logic."""

    @pytest.mark.asyncio
    async def test_check_and_rebalance_first_call_sets_timestamp_and_returns(
        self, mock_app_config, mock_db_core
    ):
        """First call initializes the last-check timestamp and returns (no balance reads)."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.REBALANCE_CHECK_INTERVAL_SECONDS = 3600
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock()

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
            wallet_cache=wallet_cache,
            price_oracle=create_autospec(PriceOraclePort, instance=True, spec_set=True),
        )

        await TradingWorker._check_and_rebalance(worker)

        assert hasattr(worker, "_last_rebalance_check")
        assert hasattr(worker, "_next_rebalance_eligible_at")
        assert _rebalance_delay_seconds(worker) == 3600
        wallet_cache.get_fresh_balances.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_and_rebalance_revisits_outstanding_maintenance_before_interval_gate(
        self, mock_app_config, mock_db_core
    ):
        """Outstanding maintenance recovery is not deferred behind the rebalance interval."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.REBALANCE_CHECK_INTERVAL_SECONDS = 3600
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock()

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_intents_for_scope = AsyncMock(
            return_value=[
                {
                    "intent_id": "maintenance_expired",
                    "tx_signature": None,
                    "created_at": datetime.now(timezone.utc)
                    - timedelta(seconds=INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5),
                }
            ]
        )
        db.update_intent_failed = AsyncMock(return_value=None)

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
            wallet_cache=wallet_cache,
            price_oracle=create_autospec(PriceOraclePort, instance=True, spec_set=True),
        )
        worker._last_rebalance_check = datetime.now(timezone.utc)

        await TradingWorker._check_and_rebalance(worker)

        db.get_unreconciled_intents_for_scope.assert_awaited_once_with("maintenance")
        db.update_intent_failed.assert_awaited_once_with("maintenance_expired")
        wallet_cache.get_fresh_balances.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_and_rebalance_swap_in_flight_skips(
        self, mock_app_config, mock_db_core
    ):
        """Swap-in-flight guard prevents rebalance work."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.REBALANCE_CHECK_INTERVAL_SECONDS = 3600
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock()

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
            wallet_cache=wallet_cache,
            price_oracle=create_autospec(PriceOraclePort, instance=True, spec_set=True),
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)
        worker._inventory_swap_in_flight = True

        await TradingWorker._check_and_rebalance(worker)

        wallet_cache.get_fresh_balances.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_and_rebalance_skips_new_swap_while_fresh_maintenance_intent_is_outstanding(
        self, mock_app_config, mock_db_core
    ):
        """A fresh maintenance intent blocks another maintenance cycle after restart."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock()

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_intents_for_scope = AsyncMock(
            return_value=[
                {
                    "intent_id": "maintenance_pending",
                    "tx_signature": None,
                    "created_at": datetime.now(timezone.utc),
                }
            ]
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
            wallet_cache=wallet_cache,
            price_oracle=create_autospec(PriceOraclePort, instance=True, spec_set=True),
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        db.get_unreconciled_intents_for_scope.assert_awaited_once_with("maintenance")
        wallet_cache.get_fresh_balances.assert_not_awaited()
        worker.execution_handler.execute_maintenance_buy.assert_not_awaited()
        worker.execution_handler.execute_maintenance_sell.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_and_rebalance_recovers_confirmed_maintenance_intent_before_next_cycle(
        self, mock_app_config, mock_db_core
    ):
        """A persisted maintenance tx is reconciled before the worker considers another swap."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = MagicMock()
        wallet_cache.invalidate = MagicMock()
        wallet_cache.get_fresh_balances = AsyncMock()

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_intents_for_scope = AsyncMock(
            return_value=[
                {
                    "intent_id": "maintenance_exec",
                    "tx_signature": "MAINT_SIG_CONFIRMED",
                    "created_at": datetime.now(timezone.utc) - timedelta(seconds=30),
                }
            ]
        )
        db.update_intent_reconciled = AsyncMock()
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=create_autospec(PriceOraclePort, instance=True, spec_set=True),
        )
        worker.recovery_manager = MagicMock()
        worker.recovery_manager._verify_trade_on_chain = AsyncMock(
            return_value="confirmed"
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        db.get_unreconciled_intents_for_scope.assert_awaited_once_with("maintenance")
        worker.recovery_manager._verify_trade_on_chain.assert_awaited_once_with(
            "MAINT_SIG_CONFIRMED"
        )
        db.update_intent_reconciled.assert_awaited_once_with(ANY, "maintenance_exec")
        wallet_cache.invalidate.assert_called_once()
        wallet_cache.get_fresh_balances.assert_not_awaited()
        worker.execution_handler.execute_maintenance_buy.assert_not_awaited()
        worker.execution_handler.execute_maintenance_sell.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_and_rebalance_blocks_unknown_maintenance_intent_before_next_cycle(
        self, mock_app_config, mock_db_core
    ):
        """An unresolved maintenance tx keeps the rail lock live and blocks another swap."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = MagicMock()
        wallet_cache.invalidate = MagicMock()
        wallet_cache.get_fresh_balances = AsyncMock()

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_intents_for_scope = AsyncMock(
            return_value=[
                {
                    "intent_id": "maintenance_exec_unknown",
                    "tx_signature": "MAINT_SIG_UNKNOWN",
                    "created_at": datetime.now(timezone.utc) - timedelta(seconds=30),
                }
            ]
        )
        db.update_intent_failed = AsyncMock()
        db.update_intent_reconciled = AsyncMock()
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        metrics.g_maintenance_recovery_blocked = MagicMock()
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=create_autospec(PriceOraclePort, instance=True, spec_set=True),
        )
        worker.recovery_manager = MagicMock()
        worker.recovery_manager._verify_trade_on_chain = AsyncMock(
            return_value="unknown"
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        db.get_unreconciled_intents_for_scope.assert_awaited_once_with("maintenance")
        worker.recovery_manager._verify_trade_on_chain.assert_awaited_once_with(
            "MAINT_SIG_UNKNOWN"
        )
        db.update_intent_failed.assert_not_awaited()
        db.update_intent_reconciled.assert_not_awaited()
        wallet_cache.invalidate.assert_not_called()
        wallet_cache.get_fresh_balances.assert_not_awaited()
        worker.execution_handler.execute_maintenance_buy.assert_not_awaited()
        worker.execution_handler.execute_maintenance_sell.assert_not_awaited()
        metrics.increment_rebalance_skip.assert_awaited_once_with(
            reason="OUTSTANDING_MAINTENANCE_RECOVERY"
        )
        metrics.g_maintenance_recovery_blocked.set.assert_called_once_with(1.0)

    @pytest.mark.asyncio
    async def test_maintenance_unknown_verification_timeout_escalates(
        self, mock_app_config, mock_db_core
    ):
        """An intent stuck in unknown verification past timeout is escalated."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.MAINTENANCE_UNKNOWN_VERIFICATION_TIMEOUT_SECONDS = 600
        wallet_cache = MagicMock()
        wallet_cache.invalidate = MagicMock()
        wallet_cache.get_fresh_balances = AsyncMock()

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_intents_for_scope = AsyncMock(
            return_value=[
                {
                    "intent_id": "maintenance_timeout_victim",
                    "tx_signature": "MAINT_SIG_STUCK",
                    "created_at": datetime.now(timezone.utc) - timedelta(seconds=900),
                }
            ]
        )
        db.update_intent_failed = AsyncMock()
        db.update_intent_reconciled = AsyncMock()
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        metrics.g_maintenance_recovery_blocked = MagicMock()
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=create_autospec(PriceOraclePort, instance=True, spec_set=True),
        )
        worker.recovery_manager = MagicMock()
        worker.recovery_manager._verify_trade_on_chain = AsyncMock(
            return_value="unknown"
        )

        had_outstanding = (
            await TradingWorker._reconcile_outstanding_maintenance_intents(worker)
        )

        assert had_outstanding is True
        db.update_intent_failed.assert_awaited_once_with("maintenance_timeout_victim")
        metrics.increment_recovery_outcome.assert_awaited_once_with(
            stage="maintenance_recovery", result="unknown_timeout_escalated"
        )
        metrics.g_maintenance_recovery_blocked.set.assert_called_once_with(0.0)
        wallet_cache.invalidate.assert_not_called()

    @pytest.mark.asyncio
    async def test_check_and_rebalance_drift_within_threshold_noop(
        self, mock_app_config, mock_db_core
    ):
        """Small drift below threshold does not trigger rebalance."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.REBALANCE_DRIFT_THRESHOLD_PCT = Decimal("0.20")
        config.TARGET_SOL_ALLOCATION_PCT = Decimal("0.50")
        config.REBALANCE_CHECK_INTERVAL_SECONDS = 3600

        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=(250_000_000, 5_000_000_000)
        )  # 250 USDC, 5 SOL
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("25.00"))

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        metrics.increment_rebalance_triggered.assert_not_awaited()
        metrics.increment_rebalance_skip.assert_not_awaited()
        assert _rebalance_delay_seconds(worker) == 3600

    @pytest.mark.asyncio
    async def test_check_and_rebalance_updates_floor_gauges_from_fresh_snapshot(
        self, mock_app_config, mock_db_core
    ):
        """Fresh rebalance snapshots should refresh stable floor observability gauges."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.REBALANCE_DRIFT_THRESHOLD_PCT = Decimal("0.20")
        config.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD = Decimal("100.00")

        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=WalletBalanceSnapshot(
                sol_lamports=2_000_000_000,
                stable_balances_lamports={
                    USDC_MINT_ADDRESS: 50_000_000,
                    USD1_MINT_ADDRESS: 150_000_000,
                },
            )
        )
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_intents_for_scope = AsyncMock(return_value=[])
        db.get_unreconciled_rail_locks = AsyncMock(
            return_value={
                USDC_MINT_ADDRESS: Decimal("0"),
                USD1_MINT_ADDRESS: Decimal("0"),
                WSOL_MINT_ADDRESS: Decimal("0"),
            }
        )
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        usdc_ratio = MagicMock()
        usd1_ratio = MagicMock()
        usdc_breach = MagicMock()
        usd1_breach = MagicMock()
        metrics.g_stablecoin_floor_ratio = MagicMock(
            labels=MagicMock(side_effect=[usdc_ratio, usd1_ratio])
        )
        metrics.g_stablecoin_floor_breach = MagicMock(
            labels=MagicMock(side_effect=[usdc_breach, usd1_breach])
        )
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        metrics.g_stablecoin_floor_ratio.labels.assert_any_call(mint=USDC_MINT_ADDRESS)
        metrics.g_stablecoin_floor_ratio.labels.assert_any_call(mint=USD1_MINT_ADDRESS)
        usdc_ratio.set.assert_called_once_with(pytest.approx(0.5))
        usd1_ratio.set.assert_called_once_with(pytest.approx(1.5))
        usdc_breach.set.assert_called_once_with(1.0)
        usd1_breach.set.assert_called_once_with(0.0)

    @pytest.mark.asyncio
    async def test_check_and_rebalance_floor_gauge_failure_does_not_set_backoff(
        self, mock_app_config, mock_db_core
    ):
        """Broken floor-gauge metrics must not change rebalance control flow."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.REBALANCE_CHECK_INTERVAL_SECONDS = 3600
        config.REBALANCE_FAILURE_BACKOFF_SECONDS = 1800
        config.REBALANCE_DRIFT_THRESHOLD_PCT = Decimal("0.20")
        config.TARGET_SOL_ALLOCATION_PCT = Decimal("0.50")
        config.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD = Decimal("100.00")

        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=WalletBalanceSnapshot(
                sol_lamports=5_000_000_000,
                stable_balances_lamports={
                    USDC_MINT_ADDRESS: 250_000_000,
                    USD1_MINT_ADDRESS: 0,
                },
            )
        )
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("25.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_intents_for_scope = AsyncMock(return_value=[])
        db.get_unreconciled_rail_locks = AsyncMock(
            return_value={
                USDC_MINT_ADDRESS: Decimal("0"),
                USD1_MINT_ADDRESS: Decimal("0"),
                WSOL_MINT_ADDRESS: Decimal("0"),
            }
        )

        class _BrokenGauge:
            def labels(self, **_labels):
                raise RuntimeError("metric label failure")

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        metrics.g_stablecoin_floor_ratio = _BrokenGauge()
        metrics.g_stablecoin_floor_breach = _BrokenGauge()
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)
        worker.logger = MagicMock()

        await TradingWorker._check_and_rebalance(worker)

        assert _rebalance_delay_seconds(worker) == 3600
        metrics.increment_rebalance_triggered.assert_not_awaited()
        worker.logger.exception.assert_called()

    @pytest.mark.asyncio
    async def test_check_and_rebalance_floor_gauge_failure_still_executes_plan(
        self, mock_app_config, mock_db_core
    ):
        """Broken floor-gauge metrics must not suppress maintenance rebalancing."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.REBALANCE_CHECK_INTERVAL_SECONDS = 3600
        config.TARGET_SOL_ALLOCATION_PCT = Decimal("0.50")
        config.REBALANCE_DRIFT_THRESHOLD_PCT = Decimal("0.10")
        config.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD = Decimal("100.00")

        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=WalletBalanceSnapshot(
                sol_lamports=1_000_000_000,
                stable_balances_lamports={USDC_MINT_ADDRESS: 200_000_000},
            )
        )
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_rail_locks = AsyncMock(
            return_value={
                USDC_MINT_ADDRESS: Decimal("0"),
                WSOL_MINT_ADDRESS: Decimal("0"),
            }
        )

        class _BrokenGauge:
            def labels(self, **_labels):
                raise RuntimeError("metric label failure")

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        metrics.g_stablecoin_floor_ratio = _BrokenGauge()
        metrics.g_stablecoin_floor_breach = _BrokenGauge()
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)
        worker._execute_maintenance_swap_plan = AsyncMock(return_value=object())

        await TradingWorker._check_and_rebalance(worker)

        metrics.increment_rebalance_triggered.assert_awaited_once_with(
            direction="BUY_SOL"
        )
        worker._execute_maintenance_swap_plan.assert_awaited_once()
        assert _rebalance_delay_seconds(worker) == 3600

    @pytest.mark.asyncio
    async def test_check_and_rebalance_total_nav_too_low_skips(
        self, mock_app_config, mock_db_core
    ):
        """Very small inventory NAV skips rebalancing entirely."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.REBALANCE_CHECK_INTERVAL_SECONDS = 3600
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=(10_000_000, 1_000_000_000)
        )  # 10 USDC, 1 SOL

        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(
            return_value=Decimal("50.00")
        )  # NAV = 60 < 100

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        worker.logger.debug.assert_called_once()
        metrics.increment_rebalance_triggered.assert_not_awaited()
        metrics.increment_rebalance_skip.assert_not_awaited()
        assert _rebalance_delay_seconds(worker) == 3600

    @pytest.mark.asyncio
    async def test_check_and_rebalance_triggers_buy_sol_metric_when_drift_high(
        self, mock_app_config, mock_db_core
    ):
        """High drift below target -> emits BUY_SOL rebalance metric."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.REBALANCE_CHECK_INTERVAL_SECONDS = 3600
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=(200_000_000, 1_000_000_000)
        )  # 200 USDC, 1 SOL
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        metrics.increment_rebalance_triggered.assert_awaited_once_with(
            direction="BUY_SOL"
        )
        metrics.increment_rebalance_skip.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_and_rebalance_executes_buy_sol_maintenance_swap(
        self, mock_app_config, mock_db_core
    ):
        """Top-level stable overweight executes one stable->SOL maintenance swap."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.REBALANCE_CHECK_INTERVAL_SECONDS = 3600
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=WalletBalanceSnapshot(
                sol_lamports=1_000_000_000,
                stable_balances_lamports={USDC_MINT_ADDRESS: 200_000_000},
            )
        )
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_rail_locks = AsyncMock(
            return_value={USDC_MINT_ADDRESS: Decimal("0")}
        )
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        db.get_unreconciled_rail_locks.assert_awaited_once_with(
            (USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS),
            intent_scopes=("trade", "maintenance"),
        )
        worker.execution_handler.execute_maintenance_buy.assert_awaited_once_with(
            input_mint=USDC_MINT_ADDRESS,
            output_mint=WSOL_MINT_ADDRESS,
            qty_usd=Decimal("75.00"),
            context_id="maintenance:BUY_SOL",
            tx_sig_hook=ANY,
        )
        worker.execution_handler.execute_maintenance_sell.assert_not_awaited()
        db.create_execution_intent.assert_awaited_once()
        db.update_intent_tx_signature.assert_awaited_once_with(ANY, "maint_buy")
        db.update_intent_executed.assert_awaited_once_with(ANY, "maint_buy")
        db.update_intent_reconciled.assert_awaited_once_with(ANY, ANY)
        metrics.increment_rebalance_triggered.assert_awaited_once_with(
            direction="BUY_SOL"
        )
        metrics.increment_maintenance_swap.assert_awaited_once_with(
            direction="BUY_SOL",
            result="success",
        )
        assert worker._inventory_swap_in_flight is False
        assert _rebalance_delay_seconds(worker) == 3600

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("sol_lamports", "direction"),
        [(1_000_000_000, "BUY_SOL"), (10_000_000_000, "SELL_SOL")],
    )
    async def test_check_and_rebalance_dry_run_skips_maintenance_swap(
        self, mock_app_config, mock_db_core, sol_lamports: int, direction: str
    ):
        """Dry run logs and skips a selected plan without sending a swap."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.TRADING_DRY_RUN = True
        config.REBALANCE_CHECK_INTERVAL_SECONDS = 3600
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=WalletBalanceSnapshot(
                sol_lamports=sol_lamports,
                stable_balances_lamports={USDC_MINT_ADDRESS: 200_000_000},
            )
        )
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_intents_for_scope = AsyncMock(return_value=[])
        db.get_unreconciled_rail_locks = AsyncMock(
            return_value={USDC_MINT_ADDRESS: Decimal("0")}
        )
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        worker.execution_handler.execute_maintenance_buy.assert_not_awaited()
        worker.execution_handler.execute_maintenance_sell.assert_not_awaited()
        db.create_execution_intent.assert_not_awaited()
        metrics.increment_rebalance_triggered.assert_not_awaited()
        metrics.increment_rebalance_skip.assert_awaited_once_with(reason="DRY_RUN")
        dry_run_logs = [
            call
            for call in worker.logger.info.call_args_list
            if str(call.args[0]).startswith("DRY RUN")
        ]
        assert len(dry_run_logs) == 1
        assert direction in dry_run_logs[0].args
        assert worker._inventory_swap_in_flight is False
        # A skipped plan consumes the normal cadence, not the failure backoff.
        assert _rebalance_delay_seconds(worker) == 3600

    @pytest.mark.asyncio
    async def test_check_and_rebalance_dry_run_skip_metric_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """A failing skip metric must not let the dry-run plan through."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.TRADING_DRY_RUN = True
        config.REBALANCE_CHECK_INTERVAL_SECONDS = 3600
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=WalletBalanceSnapshot(
                sol_lamports=1_000_000_000,
                stable_balances_lamports={USDC_MINT_ADDRESS: 200_000_000},
            )
        )
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_intents_for_scope = AsyncMock(return_value=[])
        db.get_unreconciled_rail_locks = AsyncMock(
            return_value={USDC_MINT_ADDRESS: Decimal("0")}
        )
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        metrics.increment_rebalance_skip = AsyncMock(
            side_effect=RuntimeError("metrics down")
        )
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        worker.execution_handler.execute_maintenance_buy.assert_not_awaited()
        worker.execution_handler.execute_maintenance_sell.assert_not_awaited()
        metrics.increment_rebalance_skip.assert_awaited_once_with(reason="DRY_RUN")
        worker.logger.exception.assert_called()
        assert _rebalance_delay_seconds(worker) == 3600

    @pytest.mark.asyncio
    async def test_check_and_rebalance_failed_maintenance_swap_uses_failure_backoff(
        self, mock_app_config, mock_db_core
    ):
        """A failed maintenance attempt should back off instead of retrying every loop."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=WalletBalanceSnapshot(
                sol_lamports=1_000_000_000,
                stable_balances_lamports={USDC_MINT_ADDRESS: 200_000_000},
            )
        )
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_rail_locks = AsyncMock(
            return_value={USDC_MINT_ADDRESS: Decimal("0")}
        )
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)
        worker._execute_maintenance_swap_plan = AsyncMock(return_value=None)

        await TradingWorker._check_and_rebalance(worker)

        metrics.increment_rebalance_triggered.assert_awaited_once_with(
            direction="BUY_SOL"
        )
        worker._execute_maintenance_swap_plan.assert_awaited_once()
        assert _rebalance_delay_seconds(worker) == 1800

    @pytest.mark.asyncio
    async def test_check_and_rebalance_self_strand_guard_skips(
        self, mock_app_config, mock_db_core
    ):
        """Rebalance fee would breach fee buffer -> skips and records metric."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000

        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=(500_000_000, 60_000_000)
        )  # 500 USDC, 0.06 SOL
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        metrics.increment_rebalance_skip.assert_awaited_once_with(
            reason="SELF_STRAND_GUARD"
        )
        metrics.increment_rebalance_triggered.assert_not_awaited()
        assert _rebalance_delay_seconds(worker) == 1800

    @pytest.mark.asyncio
    async def test_check_and_rebalance_self_strand_guard_metrics_failure_is_logged(
        self, mock_app_config, mock_db_core
    ):
        """Metrics failures in skip-path are logged and do not raise."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000

        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=(500_000_000, 60_000_000)
        )  # triggers self-strand
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        metrics.increment_rebalance_skip = AsyncMock(
            side_effect=RuntimeError("metrics down")
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        worker.logger.exception.assert_called_once()
        assert _rebalance_delay_seconds(worker) == 1800

    @pytest.mark.asyncio
    async def test_check_and_rebalance_price_unavailable_noop(
        self, mock_app_config, mock_db_core
    ):
        """Missing SOL price -> does not attempt rebalance."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=(200_000_000, 1_000_000_000)
        )

        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=None)

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        metrics.increment_rebalance_triggered.assert_not_awaited()
        metrics.increment_rebalance_skip.assert_not_awaited()
        assert _rebalance_delay_seconds(worker) == 1800

    @pytest.mark.asyncio
    async def test_check_and_rebalance_price_unavailable_logger_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Broken skip logging must not turn a no-price skip into an exception."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=(200_000_000, 1_000_000_000)
        )

        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=None)

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)
        worker.logger.warning.side_effect = RuntimeError("logger down")

        await TradingWorker._check_and_rebalance(worker)

        metrics.increment_rebalance_triggered.assert_not_awaited()
        metrics.increment_rebalance_skip.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_and_rebalance_metrics_failure_on_trigger_is_logged(
        self, mock_app_config, mock_db_core
    ):
        """Metrics failures in trigger-path are logged and do not raise."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=(200_000_000, 1_000_000_000)
        )  # BUY_SOL trigger
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        metrics.increment_rebalance_triggered = AsyncMock(
            side_effect=RuntimeError("metrics down")
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)
        worker.logger.exception.assert_called_once()

    @pytest.mark.asyncio
    async def test_check_and_rebalance_trigger_logger_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Broken trigger-path logging must not suppress rebalance metrics."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=(200_000_000, 1_000_000_000)
        )
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)
        worker.logger.info.side_effect = RuntimeError("logger down")

        await TradingWorker._check_and_rebalance(worker)

        metrics.increment_rebalance_triggered.assert_awaited_once_with(
            direction="BUY_SOL"
        )

    @pytest.mark.asyncio
    async def test_check_and_rebalance_wallet_error_is_caught(
        self, mock_app_config, mock_db_core
    ):
        """Unexpected errors in rebalance check are caught and logged."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            side_effect=RuntimeError("wallet down")
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
            wallet_cache=wallet_cache,
            price_oracle=create_autospec(PriceOraclePort, instance=True, spec_set=True),
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)
        worker.logger.error.assert_called_once()

    @pytest.mark.asyncio
    async def test_check_and_rebalance_executes_usdc_to_usd1_maintenance_when_top_level_balanced(
        self, mock_app_config, mock_db_core
    ):
        """Stable-bucket drift executes one USDC->USD1 maintenance swap off hot path."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.ENABLE_USD1_SETTLEMENT = True
        config.ENABLED_STABLE_BUCKET_SHARES = {
            USDC_MINT_ADDRESS: Decimal("0.50"),
            USD1_MINT_ADDRESS: Decimal("0.50"),
        }

        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=WalletBalanceSnapshot(
                sol_lamports=6_000_000_000,
                stable_balances_lamports={
                    USDC_MINT_ADDRESS: 600_000_000,
                    USD1_MINT_ADDRESS: 0,
                },
            )
        )
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("100.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_rail_locks = AsyncMock(
            return_value={
                USDC_MINT_ADDRESS: Decimal("0"),
                USD1_MINT_ADDRESS: Decimal("0"),
            }
        )
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        db.get_unreconciled_rail_locks.assert_awaited_once_with(
            (USDC_MINT_ADDRESS, USD1_MINT_ADDRESS, WSOL_MINT_ADDRESS),
            intent_scopes=("trade", "maintenance"),
        )
        worker.execution_handler.execute_maintenance_buy.assert_awaited_once_with(
            input_mint=USDC_MINT_ADDRESS,
            output_mint=USD1_MINT_ADDRESS,
            qty_usd=Decimal("300.00"),
            context_id="maintenance:USDC_TO_USD1",
            tx_sig_hook=ANY,
        )
        worker.execution_handler.execute_maintenance_sell.assert_not_awaited()
        db.create_execution_intent.assert_awaited_once()
        db.update_intent_tx_signature.assert_awaited_once_with(ANY, "maint_buy")
        db.update_intent_executed.assert_awaited_once_with(ANY, "maint_buy")
        db.update_intent_reconciled.assert_awaited_once_with(ANY, ANY)
        metrics.increment_rebalance_triggered.assert_awaited_once_with(
            direction="USDC_TO_USD1"
        )
        metrics.increment_maintenance_swap.assert_awaited_once_with(
            direction="USDC_TO_USD1",
            result="success",
        )

    @pytest.mark.asyncio
    async def test_check_and_rebalance_uses_spendable_inventory_for_stable_bucket_drift(
        self, mock_app_config, mock_db_core
    ):
        """Locked rails still trigger stable-bucket repair from free inventory elsewhere."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.ENABLE_USD1_SETTLEMENT = True
        config.ENABLED_STABLE_BUCKET_SHARES = {
            USDC_MINT_ADDRESS: Decimal("0.50"),
            USD1_MINT_ADDRESS: Decimal("0.50"),
        }

        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=WalletBalanceSnapshot(
                sol_lamports=6_000_000_000,
                stable_balances_lamports={
                    USDC_MINT_ADDRESS: 300_000_000,
                    USD1_MINT_ADDRESS: 300_000_000,
                },
            )
        )
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("100.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_rail_locks = AsyncMock(
            return_value={
                USDC_MINT_ADDRESS: Decimal("0"),
                USD1_MINT_ADDRESS: Decimal("300"),
            }
        )
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        worker.execution_handler.execute_maintenance_buy.assert_awaited_once_with(
            input_mint=USDC_MINT_ADDRESS,
            output_mint=USD1_MINT_ADDRESS,
            qty_usd=Decimal("150.00"),
            context_id="maintenance:USDC_TO_USD1",
            tx_sig_hook=ANY,
        )
        worker.execution_handler.execute_maintenance_sell.assert_not_awaited()
        metrics.increment_rebalance_triggered.assert_awaited_once_with(
            direction="USDC_TO_USD1"
        )

    @pytest.mark.asyncio
    async def test_check_and_rebalance_executes_only_one_swap_when_top_level_and_stable_drift_both_exist(
        self, mock_app_config, mock_db_core
    ):
        """One maintenance cycle prioritizes one top-level swap over cascading follow-ups."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.ENABLE_USD1_SETTLEMENT = True
        config.ENABLED_STABLE_BUCKET_SHARES = {
            USDC_MINT_ADDRESS: Decimal("0.50"),
            USD1_MINT_ADDRESS: Decimal("0.50"),
        }

        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=WalletBalanceSnapshot(
                sol_lamports=1_000_000_000,
                stable_balances_lamports={
                    USDC_MINT_ADDRESS: 400_000_000,
                    USD1_MINT_ADDRESS: 0,
                },
            )
        )
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("100.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_rail_locks = AsyncMock(
            return_value={
                USDC_MINT_ADDRESS: Decimal("0"),
                USD1_MINT_ADDRESS: Decimal("0"),
            }
        )
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        worker.execution_handler.execute_maintenance_buy.assert_awaited_once_with(
            input_mint=USDC_MINT_ADDRESS,
            output_mint=WSOL_MINT_ADDRESS,
            qty_usd=Decimal("150.00"),
            context_id="maintenance:BUY_SOL",
            tx_sig_hook=ANY,
        )
        worker.execution_handler.execute_maintenance_sell.assert_not_awaited()
        metrics.increment_rebalance_triggered.assert_awaited_once_with(
            direction="BUY_SOL"
        )
        metrics.increment_maintenance_swap.assert_awaited_once_with(
            direction="BUY_SOL",
            result="success",
        )

    @pytest.mark.asyncio
    async def test_check_and_rebalance_triggers_sell_sol_metric_when_drift_high(
        self, mock_app_config, mock_db_core
    ):
        """High drift above target -> emits SELL_SOL rebalance metric."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=(200_000_000, 10_000_000_000)
        )  # 200 USDC, 10 SOL

        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        metrics.increment_rebalance_triggered.assert_awaited_once_with(
            direction="SELL_SOL"
        )

    @pytest.mark.asyncio
    async def test_check_and_rebalance_executes_sell_sol_maintenance_swap_and_persists_intent(
        self, mock_app_config, mock_db_core
    ):
        """Top-level SOL overweight executes one SELL_SOL maintenance swap with a durable intent."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=WalletBalanceSnapshot(
                sol_lamports=10_000_000_000,
                stable_balances_lamports={USDC_MINT_ADDRESS: 200_000_000},
            )
        )
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_intents_for_scope = AsyncMock(return_value=[])
        db.get_unreconciled_rail_locks = AsyncMock(
            return_value={USDC_MINT_ADDRESS: Decimal("0")}
        )
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        worker.execution_handler.execute_maintenance_buy.assert_not_awaited()
        worker.execution_handler.execute_maintenance_sell.assert_awaited_once_with(
            input_mint=WSOL_MINT_ADDRESS,
            output_mint=USDC_MINT_ADDRESS,
            qty_lamports=3_000_000_000,
            context_id="maintenance:SELL_SOL",
            tx_sig_hook=ANY,
        )
        db.create_execution_intent.assert_awaited_once()
        create_kwargs = db.create_execution_intent.await_args.kwargs
        assert create_kwargs["pool_address"] == "maintenance:SELL_SOL"
        assert create_kwargs["settlement_mint"] == WSOL_MINT_ADDRESS
        assert create_kwargs["amount_usd"] == Decimal("150.00")
        db.update_intent_tx_signature.assert_awaited_once_with(ANY, "maint_sell")
        db.update_intent_executed.assert_awaited_once_with(ANY, "maint_sell")
        db.update_intent_reconciled.assert_awaited_once_with(ANY, ANY)
        metrics.increment_rebalance_triggered.assert_awaited_once_with(
            direction="SELL_SOL"
        )
        metrics.increment_maintenance_swap.assert_awaited_once_with(
            direction="SELL_SOL",
            result="success",
        )

    @pytest.mark.asyncio
    async def test_check_and_rebalance_preserves_durable_tx_signature_when_executed_update_fails(
        self, mock_app_config, mock_db_core
    ):
        """Observed maintenance tx signatures are persisted before executed-status writes."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=WalletBalanceSnapshot(
                sol_lamports=1_000_000_000,
                stable_balances_lamports={USDC_MINT_ADDRESS: 200_000_000},
            )
        )
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_intents_for_scope = AsyncMock(return_value=[])
        db.get_unreconciled_rail_locks = AsyncMock(
            return_value={USDC_MINT_ADDRESS: Decimal("0")}
        )
        db.update_intent_tx_signature = AsyncMock(return_value=None)
        db.update_intent_executed = AsyncMock(side_effect=RuntimeError("db down"))
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        async def _maintenance_buy(**kwargs: Any) -> dict[str, str]:
            await kwargs["tx_sig_hook"]("maint_buy_partial")
            return {"tx_sig": "maint_buy_partial"}

        worker.execution_handler.execute_maintenance_buy = AsyncMock(
            side_effect=_maintenance_buy
        )

        await TradingWorker._check_and_rebalance(worker)

        db.create_execution_intent.assert_awaited_once()
        db.update_intent_tx_signature.assert_awaited_once_with(
            ANY,
            "maint_buy_partial",
        )
        db.update_intent_executed.assert_awaited_once_with(ANY, "maint_buy_partial")
        db.update_intent_failed.assert_not_awaited()
        db.update_intent_reconciled.assert_not_awaited()
        metrics.increment_maintenance_swap.assert_awaited_once_with(
            direction="BUY_SOL",
            result="manual_required",
        )

    @pytest.mark.asyncio
    async def test_check_and_rebalance_retries_tx_signature_persistence_when_hook_write_fails(
        self, mock_app_config, mock_db_core
    ):
        """Observed maintenance tx signatures are retried in error handling if the first write fails."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=WalletBalanceSnapshot(
                sol_lamports=1_000_000_000,
                stable_balances_lamports={USDC_MINT_ADDRESS: 200_000_000},
            )
        )
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_intents_for_scope = AsyncMock(return_value=[])
        db.get_unreconciled_rail_locks = AsyncMock(
            return_value={USDC_MINT_ADDRESS: Decimal("0")}
        )
        db.update_intent_tx_signature = AsyncMock(
            side_effect=[RuntimeError("db down"), None]
        )
        db.update_intent_executed = AsyncMock(return_value=None)
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        async def _maintenance_buy(**kwargs: Any) -> dict[str, str]:
            await kwargs["tx_sig_hook"]("maint_buy_retry")
            return {"tx_sig": "maint_buy_retry"}

        worker.execution_handler.execute_maintenance_buy = AsyncMock(
            side_effect=_maintenance_buy
        )

        await TradingWorker._check_and_rebalance(worker)

        db.create_execution_intent.assert_awaited_once()
        assert db.update_intent_tx_signature.await_count == 2
        db.update_intent_tx_signature.assert_any_await(ANY, "maint_buy_retry")
        db.update_intent_executed.assert_not_awaited()
        db.update_intent_failed.assert_not_awaited()
        db.update_intent_reconciled.assert_not_awaited()
        metrics.increment_maintenance_swap.assert_awaited_once_with(
            direction="BUY_SOL",
            result="manual_required",
        )

    @pytest.mark.asyncio
    async def test_check_and_rebalance_sell_sol_skipped_when_wsol_lock_consumes_all_sol(
        self, mock_app_config, mock_db_core
    ):
        """WSOL rail lock for a pending SOL-quoted BUY blocks SELL_SOL maintenance."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=WalletBalanceSnapshot(
                sol_lamports=10_000_000_000,
                stable_balances_lamports={USDC_MINT_ADDRESS: 200_000_000},
            )
        )
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_intents_for_scope = AsyncMock(return_value=[])
        db.get_unreconciled_rail_locks = AsyncMock(
            return_value={
                USDC_MINT_ADDRESS: Decimal("0"),
                WSOL_MINT_ADDRESS: Decimal("300"),
            }
        )
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        db.get_unreconciled_rail_locks.assert_awaited_once_with(
            (USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS),
            intent_scopes=("trade", "maintenance"),
        )
        worker.execution_handler.execute_maintenance_sell.assert_not_awaited()
        worker.execution_handler.execute_maintenance_buy.assert_not_awaited()
        metrics.increment_rebalance_triggered.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_and_rebalance_buy_sol_skipped_when_stable_lock_explains_drift(
        self, mock_app_config, mock_db_core
    ):
        """Pending stable commitment cannot trigger top-level BUY_SOL.

        Uses a single-rail stable bucket so stable-bucket drift cannot run,
        isolating the top-level gate: raw NAV says stable-heavy (drift 25%),
        but after the pending USDC lock the effective NAV is balanced (0%),
        so maintenance must skip BUY_SOL instead of front-running from the
        same rail while it still carries committed capital.
        """
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        # Single-rail stable bucket disables the bucket-level rebalance entirely.
        config.ENABLE_USD1_SETTLEMENT = False

        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=WalletBalanceSnapshot(
                sol_lamports=2_000_000_000,
                stable_balances_lamports={
                    USDC_MINT_ADDRESS: 600_000_000,
                },
            )
        )
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("100.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_intents_for_scope = AsyncMock(return_value=[])
        # Raw: stable=$600, SOL=$200, drift=25% -> BUY_SOL direction.
        # Pending 400 USDC lock -> effective stable=$200, SOL=$200, drift=0%.
        db.get_unreconciled_rail_locks = AsyncMock(
            return_value={
                USDC_MINT_ADDRESS: Decimal("400"),
                WSOL_MINT_ADDRESS: Decimal("0"),
            }
        )
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        await TradingWorker._check_and_rebalance(worker)

        worker.execution_handler.execute_maintenance_buy.assert_not_awaited()
        worker.execution_handler.execute_maintenance_sell.assert_not_awaited()
        metrics.increment_rebalance_triggered.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_and_rebalance_tx_signature_retries_survive_multiple_db_failures(
        self, mock_app_config, mock_db_core
    ):
        """Durable breadcrumb preservation retries past multiple transient DB failures."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_balances = AsyncMock(
            return_value=WalletBalanceSnapshot(
                sol_lamports=1_000_000_000,
                stable_balances_lamports={USDC_MINT_ADDRESS: 200_000_000},
            )
        )
        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.get_unreconciled_intents_for_scope = AsyncMock(return_value=[])
        db.get_unreconciled_rail_locks = AsyncMock(
            return_value={
                USDC_MINT_ADDRESS: Decimal("0"),
                WSOL_MINT_ADDRESS: Decimal("0"),
            }
        )
        # Hook call fails, then three retries fail, then the fourth retry
        # succeeds (5 total calls to update_intent_tx_signature).
        db.update_intent_tx_signature = AsyncMock(
            side_effect=[
                RuntimeError("db flake 1"),
                RuntimeError("db flake 2"),
                RuntimeError("db flake 3"),
                RuntimeError("db flake 4"),
                None,
            ]
        )
        db.update_intent_executed = AsyncMock(return_value=None)
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_rebalance_check = datetime.now(timezone.utc) - timedelta(days=1)

        async def _maintenance_buy(**kwargs: Any) -> dict[str, str]:
            await kwargs["tx_sig_hook"]("maint_buy_durable")
            return {"tx_sig": "maint_buy_durable"}

        worker.execution_handler.execute_maintenance_buy = AsyncMock(
            side_effect=_maintenance_buy
        )

        await TradingWorker._check_and_rebalance(worker)

        assert db.update_intent_tx_signature.await_count == 5
        db.update_intent_tx_signature.assert_any_await(ANY, "maint_buy_durable")
        db.update_intent_failed.assert_not_awaited()
        metrics.increment_maintenance_swap.assert_awaited_once_with(
            direction="BUY_SOL",
            result="manual_required",
        )

    @pytest.mark.asyncio
    async def test_persist_maintenance_tx_signature_retries_gives_up_after_max_attempts(
        self, mock_app_config, mock_db_core
    ):
        """The retry helper returns False only after exhausting its attempt budget."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.update_intent_tx_signature = AsyncMock(
            side_effect=RuntimeError("db flat out down")
        )
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        result = await TradingWorker._persist_maintenance_tx_signature_with_retries(
            worker,
            "maintenance_id",
            "tx_sig_doomed",
            max_attempts=3,
            initial_delay_seconds=0.0,
        )

        assert result is False
        assert db.update_intent_tx_signature.await_count == 3


class TestInventorySnapshotLogging:
    """Tests for `_log_inventory_snapshot` periodic inventory telemetry."""

    @pytest.mark.asyncio
    async def test_log_inventory_snapshot_price_unavailable_records_snapshot_and_updates_raw_gauges(
        self, mock_app_config, mock_db_core
    ):
        """Records a PRICE_UNAVAILABLE snapshot while still refreshing raw balance gauges."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_balances = AsyncMock(return_value=(123_000_000, 456_000_000))

        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=None)

        db = AsyncMock(spec=TradingDalPort)
        db.record_inventory_snapshot = AsyncMock(return_value=None)

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        metrics.g_inventory_nav = MagicMock()
        metrics.g_inventory_sol = MagicMock()
        metrics.g_inventory_usdc = MagicMock()
        metrics.g_inventory_usd1 = MagicMock()
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_inventory_log = datetime.now(timezone.utc) - timedelta(hours=2)

        await TradingWorker._log_inventory_snapshot(worker)

        db.record_inventory_snapshot.assert_awaited_once_with(
            sol_balance_lamports=456_000_000,
            usdc_balance_lamports=123_000_000,
            usd1_balance_lamports=0,
            sol_usd_rate=None,
            idle_inventory_nav_usd=None,
            aggregate_stable_nav_usd=Decimal("123"),
            stablecoin_operational_floor_usd=Decimal("0.00"),
            usdc_floor_ratio=None,
            usd1_floor_ratio=None,
            status="PRICE_UNAVAILABLE",
        )
        metrics.g_inventory_nav.set.assert_not_called()
        metrics.g_inventory_sol.set.assert_called_once_with(456_000_000)
        metrics.g_inventory_usdc.set.assert_called_once_with(123_000_000)
        metrics.g_inventory_usd1.set.assert_called_once_with(0)

    @pytest.mark.asyncio
    async def test_log_inventory_snapshot_price_available_records_snapshot_and_updates_gauges(
        self, mock_app_config, mock_db_core
    ):
        """Computes NAV and updates gauges when a best-effort SOL price is available."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_balances = AsyncMock(
            return_value=(200_000_000, 1_000_000_000)
        )  # 200 USDC, 1 SOL

        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.record_inventory_snapshot = AsyncMock(
            return_value=None
        )  # avoid hitting the log f-string branch

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        metrics.g_inventory_nav = MagicMock()
        metrics.g_inventory_sol = MagicMock()
        metrics.g_inventory_usdc = MagicMock()
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_inventory_log = datetime.now(timezone.utc) - timedelta(hours=2)

        await TradingWorker._log_inventory_snapshot(worker)

        expected_idle_nav = Decimal("200") + (Decimal("1") * Decimal("50.00"))
        db.record_inventory_snapshot.assert_awaited_once_with(
            sol_balance_lamports=1_000_000_000,
            usdc_balance_lamports=200_000_000,
            usd1_balance_lamports=0,
            sol_usd_rate=Decimal("50.00"),
            idle_inventory_nav_usd=expected_idle_nav,
            aggregate_stable_nav_usd=Decimal("200"),
            stablecoin_operational_floor_usd=Decimal("0.00"),
            usdc_floor_ratio=None,
            usd1_floor_ratio=None,
            status="VALID",
        )

        metrics.g_inventory_nav.set.assert_called_once_with(
            pytest.approx(float(expected_idle_nav))
        )
        metrics.g_inventory_sol.set.assert_called_once_with(1_000_000_000)
        metrics.g_inventory_usdc.set.assert_called_once_with(200_000_000)

    @pytest.mark.asyncio
    async def test_log_inventory_snapshot_updates_floor_gauges_via_shared_helper(
        self, mock_app_config, mock_db_core
    ):
        """Inventory snapshots should keep floor gauges in sync via the shared helper."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD = Decimal("100.00")
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_balances = AsyncMock(
            return_value=WalletBalanceSnapshot(
                sol_lamports=1_000_000_000,
                stable_balances_lamports={
                    USDC_MINT_ADDRESS: 150_000_000,
                    USD1_MINT_ADDRESS: 25_000_000,
                },
            )
        )

        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.record_inventory_snapshot = AsyncMock(return_value=None)

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        metrics.g_inventory_nav = MagicMock()
        metrics.g_inventory_sol = MagicMock()
        metrics.g_inventory_usdc = MagicMock()
        usdc_ratio = MagicMock()
        usd1_ratio = MagicMock()
        usdc_breach = MagicMock()
        usd1_breach = MagicMock()
        metrics.g_stablecoin_floor_ratio = MagicMock(
            labels=MagicMock(side_effect=[usdc_ratio, usd1_ratio])
        )
        metrics.g_stablecoin_floor_breach = MagicMock(
            labels=MagicMock(side_effect=[usdc_breach, usd1_breach])
        )
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_inventory_log = datetime.now(timezone.utc) - timedelta(hours=2)

        await TradingWorker._log_inventory_snapshot(worker)

        usdc_ratio.set.assert_called_once_with(pytest.approx(1.5))
        usd1_ratio.set.assert_called_once_with(pytest.approx(0.25))
        usdc_breach.set.assert_called_once_with(0.0)
        usd1_breach.set.assert_called_once_with(1.0)

    @pytest.mark.asyncio
    async def test_log_inventory_snapshot_first_call_sets_timestamp_and_returns(
        self, mock_app_config, mock_db_core
    ):
        """First call sets the last-log timestamp and returns without writing."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.record_inventory_snapshot = AsyncMock()

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
            wallet_cache=create_autospec(WalletCachePort, instance=True, spec_set=True),
            price_oracle=create_autospec(PriceOraclePort, instance=True, spec_set=True),
        )

        await TradingWorker._log_inventory_snapshot(worker)

        assert hasattr(worker, "_last_inventory_log")
        db.record_inventory_snapshot.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_log_inventory_snapshot_wallet_error_is_caught(
        self, mock_app_config, mock_db_core
    ):
        """Wallet/cache errors are caught and logged."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_balances = AsyncMock(side_effect=RuntimeError("wallet down"))

        db = AsyncMock(spec=TradingDalPort)
        db.record_inventory_snapshot = AsyncMock()

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        metrics.g_inventory_nav = MagicMock()
        metrics.g_inventory_sol = MagicMock()
        metrics.g_inventory_usdc = MagicMock()

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=create_autospec(PriceOraclePort, instance=True, spec_set=True),
        )
        worker._last_inventory_log = datetime.now(timezone.utc) - timedelta(hours=2)

        await TradingWorker._log_inventory_snapshot(worker)

        worker.logger.error.assert_called_once()
        db.record_inventory_snapshot.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_log_inventory_snapshot_truthy_snapshot_id_logs_and_updates_gauges(
        self, mock_app_config, mock_db_core
    ):
        """Truthy snapshot id logs info and updates gauges without raising."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_balances = AsyncMock(return_value=(200_000_000, 1_000_000_000))

        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.record_inventory_snapshot = AsyncMock(
            return_value=1
        )  # trigger `if snapshot_id:`

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        metrics.g_inventory_nav = MagicMock()
        metrics.g_inventory_sol = MagicMock()
        metrics.g_inventory_usdc = MagicMock()
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_inventory_log = datetime.now(timezone.utc) - timedelta(hours=2)

        await TradingWorker._log_inventory_snapshot(worker)

        worker.logger.error.assert_not_called()
        worker.logger.info.assert_called_once()
        metrics.g_inventory_nav.set.assert_called_once()
        metrics.g_inventory_sol.set.assert_called_once_with(1_000_000_000)
        metrics.g_inventory_usdc.set.assert_called_once_with(200_000_000)

    @pytest.mark.asyncio
    async def test_log_inventory_snapshot_success_logger_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Broken success-path logging must not skip gauge updates."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_balances = AsyncMock(return_value=(200_000_000, 1_000_000_000))

        price_oracle = create_autospec(PriceOraclePort, instance=True, spec_set=True)
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

        db = AsyncMock(spec=TradingDalPort)
        db.record_inventory_snapshot = AsyncMock(return_value=1)

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        metrics.g_inventory_nav = MagicMock()
        metrics.g_inventory_sol = MagicMock()
        metrics.g_inventory_usdc = MagicMock()
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )
        worker._last_inventory_log = datetime.now(timezone.utc) - timedelta(hours=2)
        worker.logger.info.side_effect = RuntimeError("logger down")

        await TradingWorker._log_inventory_snapshot(worker)

        worker.logger.error.assert_not_called()
        metrics.g_inventory_nav.set.assert_called_once()
        metrics.g_inventory_sol.set.assert_called_once_with(1_000_000_000)
        metrics.g_inventory_usdc.set.assert_called_once_with(200_000_000)


class TestProcessBatchOrchestration:
    """Tests for `_process_batch` using real gather+reconcile orchestration."""

    @pytest.mark.asyncio
    async def test_process_batch_runs_parallel_processing_and_reconcile(
        self, mock_app_config, mock_db_core
    ):
        """Claim -> parallel process -> reconcile; returns number of claimed predictions."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        claimed = [
            {"pool_address": "pool_1"},
            {"pool_address": "pool_2"},
            {"pool_address": "pool_3"},
        ]
        worker._claim_batch = AsyncMock(return_value=claimed)

        processor = MagicMock()
        processor.process = AsyncMock(side_effect=["r1", "r2", "r3"])
        worker.processor = processor

        reconciliation_handler = MagicMock()
        reconciliation_handler.reconcile_batch = AsyncMock()
        worker.reconciliation_handler = reconciliation_handler

        processed_count = await TradingWorker._process_batch(worker)

        assert processed_count == 3
        assert processor.process.await_count == 3
        reconciliation_handler.reconcile_batch.assert_awaited_once_with(
            ["r1", "r2", "r3"]
        )

    @pytest.mark.asyncio
    async def test_process_batch_continues_after_single_processor_exception(
        self, mock_app_config, mock_db_core
    ):
        """One unexpected processor failure should not abort later claimed predictions."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        poison_prediction = {"pool_address": "pool_poison"}
        good_prediction = {"pool_address": "pool_good"}
        worker._claim_batch = AsyncMock(
            return_value=[poison_prediction, good_prediction]
        )

        async def _process(prediction: dict[str, Any], worker_id: str) -> Any:
            assert worker_id == "worker_test"
            if prediction["pool_address"] == "pool_poison":
                raise RuntimeError("poison")
            return {
                "pool_address": "pool_good",
                "prediction": good_prediction,
                "critical_failure": False,
            }

        processor = MagicMock()
        processor.process = AsyncMock(side_effect=_process)
        worker.processor = processor

        reconciliation_handler = MagicMock()
        reconciliation_handler.reconcile_batch = AsyncMock()
        worker.reconciliation_handler = reconciliation_handler

        processed_count = await TradingWorker._process_batch(worker)

        assert processed_count == 2
        results = reconciliation_handler.reconcile_batch.await_args.args[0]
        assert any(result["pool_address"] == "pool_good" for result in results)
        assert any(
            result["pool_address"] == "pool_poison"
            and result.get("critical_failure") is True
            for result in results
        )

    @pytest.mark.asyncio
    async def test_process_batch_phase_logging_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Broken phase logging must not block processing or reconciliation."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        claimed = [{"pool_address": "pool_1"}, {"pool_address": "pool_2"}]
        worker._claim_batch = AsyncMock(return_value=claimed)
        worker.logger.info.side_effect = RuntimeError("logger down")

        processor = MagicMock()
        processor.process = AsyncMock(side_effect=["r1", "r2"])
        worker.processor = processor

        reconciliation_handler = MagicMock()
        reconciliation_handler.reconcile_batch = AsyncMock()
        worker.reconciliation_handler = reconciliation_handler

        processed_count = await TradingWorker._process_batch(worker)

        assert processed_count == 2
        reconciliation_handler.reconcile_batch.assert_awaited_once_with(["r1", "r2"])

    @pytest.mark.asyncio
    async def test_process_batch_processor_exception_logger_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Broken crash logging must still return a critical-failure result."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        poison_prediction = {"pool_address": "pool_poison"}
        good_prediction = {"pool_address": "pool_good"}
        worker._claim_batch = AsyncMock(
            return_value=[poison_prediction, good_prediction]
        )
        worker.logger.critical.side_effect = RuntimeError("logger down")

        async def _process(prediction: dict[str, Any], worker_id: str) -> Any:
            assert worker_id == "worker_test"
            if prediction["pool_address"] == "pool_poison":
                raise RuntimeError("poison")
            return {
                "pool_address": "pool_good",
                "prediction": good_prediction,
                "critical_failure": False,
            }

        processor = MagicMock()
        processor.process = AsyncMock(side_effect=_process)
        worker.processor = processor

        reconciliation_handler = MagicMock()
        reconciliation_handler.reconcile_batch = AsyncMock()
        worker.reconciliation_handler = reconciliation_handler

        processed_count = await TradingWorker._process_batch(worker)

        assert processed_count == 2
        results = reconciliation_handler.reconcile_batch.await_args.args[0]
        assert any(
            result["pool_address"] == "pool_poison"
            and result.get("critical_failure") is True
            for result in results
        )

    @pytest.mark.asyncio
    async def test_process_batch_propagates_processor_cancellation(
        self, mock_app_config, mock_db_core
    ):
        """Worker shutdown cancellation should still abort the batch."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        worker._claim_batch = AsyncMock(return_value=[{"pool_address": "pool_cancel"}])

        async def _process(_: dict[str, Any], worker_id: str) -> Any:
            assert worker_id == "worker_test"
            raise asyncio.CancelledError()

        processor = MagicMock()
        processor.process = AsyncMock(side_effect=_process)
        worker.processor = processor

        reconciliation_handler = MagicMock()
        reconciliation_handler.reconcile_batch = AsyncMock()
        worker.reconciliation_handler = reconciliation_handler

        with pytest.raises(asyncio.CancelledError):
            await TradingWorker._process_batch(worker)

        reconciliation_handler.reconcile_batch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_process_batch_empty_claim_returns_zero(
        self, mock_app_config, mock_db_core
    ):
        """No claims -> returns 0 and does not call processor/reconciler."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker._claim_batch = AsyncMock(return_value=[])
        worker.processor = MagicMock(process=AsyncMock())
        worker.reconciliation_handler = MagicMock(reconcile_batch=AsyncMock())

        processed_count = await TradingWorker._process_batch(worker)

        assert processed_count == 0
        worker.processor.process.assert_not_awaited()
        worker.reconciliation_handler.reconcile_batch.assert_not_awaited()


class TestClaimBatch:
    """Tests for Phase 1 claim + staleness/liquidity override behavior."""

    @pytest.mark.asyncio
    async def test_claim_batch_skips_stale_prediction_without_fresh_liquidity(
        self, mock_app_config, mock_db_core
    ):
        """Stale predictions are skipped unless liquidity is fresh (override)."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)

        now = datetime.now(timezone.utc)
        stale_ts = now - timedelta(seconds=PREDICTION_FRESHNESS_THRESHOLD_SECONDS + 5)
        fresh_ts = now - timedelta(
            seconds=max(PREDICTION_FRESHNESS_THRESHOLD_SECONDS - 5, 1)
        )

        pred_skip = {"pool_address": "pool_skip", "ts_utc": stale_ts}
        pred_override = {"pool_address": "pool_override", "ts_utc": stale_ts}
        pred_fresh = {"pool_address": "pool_fresh", "ts_utc": fresh_ts}

        db = AsyncMock(spec=TradingDalPort)
        db.get_and_lock_unprocessed_predictions = AsyncMock(
            return_value=[pred_skip, pred_override, pred_fresh]
        )
        db.mark_predictions_skipped = AsyncMock()

        async def _liq_age(pool_address: str, session: Any | None = None) -> int | None:
            if pool_address == "pool_override":
                return max(0, LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS - 1)
            return None

        db.get_pool_liquidity_age_seconds = AsyncMock(side_effect=_liq_age)

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        claimed = await TradingWorker._claim_batch(worker)

        assert [p["pool_address"] for p in claimed] == ["pool_override", "pool_fresh"]
        db.mark_predictions_skipped.assert_awaited_once_with(ANY, ["pool_skip"])

    @pytest.mark.asyncio
    async def test_claim_batch_malformed_prediction_does_not_block_later_fresh_prediction(
        self, mock_app_config, mock_db_core
    ):
        """One malformed claimed row should be skipped instead of poisoning the whole batch."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)

        now = datetime.now(timezone.utc)
        pred_bad = {"pool_address": "pool_claim_poison"}
        pred_good = {
            "pool_address": "pool_claim_good",
            "ts_utc": now
            - timedelta(seconds=max(PREDICTION_FRESHNESS_THRESHOLD_SECONDS - 5, 1)),
        }

        db = AsyncMock(spec=TradingDalPort)
        db.get_and_lock_unprocessed_predictions = AsyncMock(
            return_value=[pred_bad, pred_good]
        )
        db.mark_predictions_skipped = AsyncMock()
        db.get_pool_liquidity_age_seconds = AsyncMock(return_value=None)

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        claimed = await TradingWorker._claim_batch(worker)

        assert [p["pool_address"] for p in claimed] == ["pool_claim_good"]
        db.mark_predictions_skipped.assert_awaited_once_with(ANY, ["pool_claim_poison"])

    @pytest.mark.asyncio
    async def test_claim_batch_malformed_prediction_logger_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Broken malformed-row logging must not poison later fresh predictions."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)

        now = datetime.now(timezone.utc)
        pred_bad = {"pool_address": "pool_claim_poison"}
        pred_good = {
            "pool_address": "pool_claim_good_after_logger_failure",
            "ts_utc": now
            - timedelta(seconds=max(PREDICTION_FRESHNESS_THRESHOLD_SECONDS - 5, 1)),
        }

        db = AsyncMock(spec=TradingDalPort)
        db.get_and_lock_unprocessed_predictions = AsyncMock(
            return_value=[pred_bad, pred_good]
        )
        db.mark_predictions_skipped = AsyncMock()
        db.get_pool_liquidity_age_seconds = AsyncMock(return_value=None)

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.logger.error.side_effect = RuntimeError("logger down")

        claimed = await TradingWorker._claim_batch(worker)

        assert [p["pool_address"] for p in claimed] == [
            "pool_claim_good_after_logger_failure"
        ]
        db.mark_predictions_skipped.assert_awaited_once_with(ANY, ["pool_claim_poison"])

    @pytest.mark.asyncio
    async def test_claim_batch_skip_write_failure_does_not_block_later_fresh_prediction(
        self, mock_app_config, mock_db_core
    ):
        """A malformed-row skip write failure should not poison later claimed predictions."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)

        now = datetime.now(timezone.utc)
        pred_bad = {"pool_address": "pool_claim_skip_write_failure", "ts_utc": "bad"}
        pred_good = {
            "pool_address": "pool_claim_good_after_skip_failure",
            "ts_utc": now
            - timedelta(seconds=max(PREDICTION_FRESHNESS_THRESHOLD_SECONDS - 5, 1)),
        }

        db = AsyncMock(spec=TradingDalPort)
        db.get_and_lock_unprocessed_predictions = AsyncMock(
            return_value=[pred_bad, pred_good]
        )
        db.mark_predictions_skipped = AsyncMock(side_effect=RuntimeError("db down"))
        db.get_pool_liquidity_age_seconds = AsyncMock(return_value=None)

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        claimed = await TradingWorker._claim_batch(worker)

        assert [p["pool_address"] for p in claimed] == [
            "pool_claim_good_after_skip_failure"
        ]
        db.mark_predictions_skipped.assert_awaited_once_with(
            ANY, ["pool_claim_skip_write_failure"]
        )

    @pytest.mark.asyncio
    async def test_claim_batch_stale_skip_write_failure_does_not_block_later_fresh_prediction(
        self, mock_app_config, mock_db_core
    ):
        """A stale-row skip write failure should not poison later claimed predictions."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)

        now = datetime.now(timezone.utc)
        pred_stale = {
            "pool_address": "pool_stale_skip_write_failure",
            "ts_utc": now
            - timedelta(seconds=PREDICTION_FRESHNESS_THRESHOLD_SECONDS + 5),
        }
        pred_good = {
            "pool_address": "pool_claim_good_after_stale_skip_failure",
            "ts_utc": now
            - timedelta(seconds=max(PREDICTION_FRESHNESS_THRESHOLD_SECONDS - 5, 1)),
        }

        db = AsyncMock(spec=TradingDalPort)
        db.get_and_lock_unprocessed_predictions = AsyncMock(
            return_value=[pred_stale, pred_good]
        )
        db.mark_predictions_skipped = AsyncMock(side_effect=RuntimeError("db down"))
        db.get_pool_liquidity_age_seconds = AsyncMock(return_value=None)

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        claimed = await TradingWorker._claim_batch(worker)

        assert [p["pool_address"] for p in claimed] == [
            "pool_claim_good_after_stale_skip_failure"
        ]
        db.get_pool_liquidity_age_seconds.assert_awaited_once_with(
            "pool_stale_skip_write_failure"
        )
        db.mark_predictions_skipped.assert_awaited_once_with(
            ANY, ["pool_stale_skip_write_failure"]
        )

    @pytest.mark.asyncio
    async def test_claim_batch_liquidity_lookup_failure_does_not_block_later_fresh_prediction(
        self, mock_app_config, mock_db_core
    ):
        """A stale-row liquidity lookup failure should not poison later claimed predictions."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)

        now = datetime.now(timezone.utc)
        pred_stale = {
            "pool_address": "pool_stale_liq_lookup_failure",
            "ts_utc": now
            - timedelta(seconds=PREDICTION_FRESHNESS_THRESHOLD_SECONDS + 5),
        }
        pred_good = {
            "pool_address": "pool_claim_good_after_liq_lookup_failure",
            "ts_utc": now
            - timedelta(seconds=max(PREDICTION_FRESHNESS_THRESHOLD_SECONDS - 5, 1)),
        }

        db = AsyncMock(spec=TradingDalPort)
        db.get_and_lock_unprocessed_predictions = AsyncMock(
            return_value=[pred_stale, pred_good]
        )
        db.mark_predictions_skipped = AsyncMock()
        db.get_pool_liquidity_age_seconds = AsyncMock(
            side_effect=RuntimeError("db down")
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        claimed = await TradingWorker._claim_batch(worker)

        assert [p["pool_address"] for p in claimed] == [
            "pool_claim_good_after_liq_lookup_failure"
        ]
        db.get_pool_liquidity_age_seconds.assert_awaited_once_with(
            "pool_stale_liq_lookup_failure"
        )
        db.mark_predictions_skipped.assert_awaited_once_with(
            ANY, ["pool_stale_liq_lookup_failure"]
        )

    @pytest.mark.asyncio
    async def test_claim_batch_liquidity_bypass_logger_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Broken bypass logging must not block fresh-liquidity overrides."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)

        now = datetime.now(timezone.utc)
        stale_ts = now - timedelta(seconds=PREDICTION_FRESHNESS_THRESHOLD_SECONDS + 5)
        fresh_ts = now - timedelta(
            seconds=max(PREDICTION_FRESHNESS_THRESHOLD_SECONDS - 5, 1)
        )

        pred_override = {"pool_address": "pool_override", "ts_utc": stale_ts}
        pred_fresh = {"pool_address": "pool_fresh", "ts_utc": fresh_ts}

        db = AsyncMock(spec=TradingDalPort)
        db.get_and_lock_unprocessed_predictions = AsyncMock(
            return_value=[pred_override, pred_fresh]
        )
        db.mark_predictions_skipped = AsyncMock()
        db.get_pool_liquidity_age_seconds = AsyncMock(
            return_value=max(0, LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS - 1)
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.logger.info.side_effect = RuntimeError("logger down")

        claimed = await TradingWorker._claim_batch(worker)

        assert [p["pool_address"] for p in claimed] == ["pool_override", "pool_fresh"]
        db.mark_predictions_skipped.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_claim_batch_skip_write_logger_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Broken skip-write error logging must not poison later claimed predictions."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)

        now = datetime.now(timezone.utc)
        pred_bad = {"pool_address": "pool_claim_skip_write_logger", "ts_utc": "bad"}
        pred_good = {
            "pool_address": "pool_claim_good_after_skip_logger_failure",
            "ts_utc": now
            - timedelta(seconds=max(PREDICTION_FRESHNESS_THRESHOLD_SECONDS - 5, 1)),
        }

        db = AsyncMock(spec=TradingDalPort)
        db.get_and_lock_unprocessed_predictions = AsyncMock(
            return_value=[pred_bad, pred_good]
        )
        db.mark_predictions_skipped = AsyncMock(side_effect=RuntimeError("db down"))
        db.get_pool_liquidity_age_seconds = AsyncMock(return_value=None)

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        worker.logger.error.side_effect = RuntimeError("logger down")

        claimed = await TradingWorker._claim_batch(worker)

        assert [p["pool_address"] for p in claimed] == [
            "pool_claim_good_after_skip_logger_failure"
        ]
        db.mark_predictions_skipped.assert_awaited_once_with(
            ANY, ["pool_claim_skip_write_logger"]
        )

    @pytest.mark.asyncio
    async def test_claim_batch_nondict_row_does_not_block_later_fresh_prediction(
        self, mock_app_config, mock_db_core
    ):
        """A non-dict claimed row should not poison a later valid prediction."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)

        now = datetime.now(timezone.utc)
        pred_good = {
            "pool_address": "pool_claim_good_after_nondict_row",
            "ts_utc": now
            - timedelta(seconds=max(PREDICTION_FRESHNESS_THRESHOLD_SECONDS - 5, 1)),
        }

        db = AsyncMock(spec=TradingDalPort)
        db.get_and_lock_unprocessed_predictions = AsyncMock(
            return_value=["bad-claimed-row", pred_good]
        )
        db.mark_predictions_skipped = AsyncMock()
        db.get_pool_liquidity_age_seconds = AsyncMock(return_value=None)

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        claimed = await TradingWorker._claim_batch(worker)

        assert [p["pool_address"] for p in claimed] == [
            "pool_claim_good_after_nondict_row"
        ]
        db.mark_predictions_skipped.assert_not_awaited()
        db.get_pool_liquidity_age_seconds.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_claim_batch_empty_returns_empty_list(
        self, mock_app_config, mock_db_core
    ):
        """No unprocessed predictions -> returns empty list."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        db = AsyncMock(spec=TradingDalPort)
        db.get_and_lock_unprocessed_predictions = AsyncMock(return_value=[])

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=db,
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )

        claimed = await TradingWorker._claim_batch(worker)
        assert claimed == []


class TestSolMaintenanceHelpers:
    """Tests for `_check_and_replenish_sol` and `_check_fee_buffer` safety behavior."""

    @pytest.mark.asyncio
    async def test_check_and_replenish_sol_swap_in_flight_noop(
        self, mock_app_config, mock_db_core
    ):
        """Swap-in-flight guard makes replenishment a no-op."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_balances = AsyncMock()

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
            wallet_cache=wallet_cache,
        )
        worker._inventory_swap_in_flight = True

        await TradingWorker._check_and_replenish_sol(worker)
        wallet_cache.get_balances.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_and_replenish_sol_wallet_error_is_logged(
        self, mock_app_config, mock_db_core
    ):
        """Wallet/cache errors are caught and logged."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_balances = AsyncMock(side_effect=RuntimeError("wallet down"))

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
            wallet_cache=wallet_cache,
        )

        await TradingWorker._check_and_replenish_sol(worker)
        worker.logger.error.assert_called_once()

    @pytest.mark.asyncio
    async def test_check_and_replenish_sol_logs_when_below_threshold(
        self, mock_app_config, mock_db_core
    ):
        """Below replenishment threshold logs informational message (placeholder behavior)."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.SOL_REPLENISHMENT_THRESHOLD_LAMPORTS = 100_000_000

        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_balances = AsyncMock(return_value=(10_000_000, 50_000_000))

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
            wallet_cache=wallet_cache,
        )

        await TradingWorker._check_and_replenish_sol(worker)
        assert any(
            "SOL balance below replenishment threshold" in str(c.args[0])
            for c in worker.logger.info.call_args_list
        )

    @pytest.mark.asyncio
    async def test_check_and_replenish_sol_logger_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Broken replenishment logging must not bubble out of the helper."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.SOL_REPLENISHMENT_THRESHOLD_LAMPORTS = 100_000_000

        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_balances = AsyncMock(return_value=(10_000_000, 50_000_000))

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
            wallet_cache=wallet_cache,
        )
        worker.logger.info.side_effect = RuntimeError("logger down")

        await TradingWorker._check_and_replenish_sol(worker)

    @pytest.mark.asyncio
    async def test_check_fee_buffer_disabled_or_missing_wallet_is_noop_true(
        self, mock_app_config, mock_db_core
    ):
        """Fee-buffer check is a no-op when SOL input disabled or wallet cache missing."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.ENABLE_SOL_INPUT = False

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
        )
        assert await TradingWorker._check_fee_buffer(worker) is True

        config2 = _make_worker_config(mock_app_config)
        config2.ENABLE_SOL_INPUT = True
        worker2 = _make_worker_minimal(
            config=config2,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=create_autospec(MetricsPort, instance=True, spec_set=True),
            wallet_cache=None,
        )
        assert await TradingWorker._check_fee_buffer(worker2) is True

    @pytest.mark.asyncio
    async def test_check_fee_buffer_wallet_error_halts_and_records_metric(
        self, mock_app_config, mock_db_core
    ):
        """Wallet failures fail-closed (return False) and attempt to record halt metric."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)

        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_sol_balance = AsyncMock(
            side_effect=RuntimeError("wallet error")
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
        )

        result = await TradingWorker._check_fee_buffer(worker)
        assert result is False
        metrics.increment_system_halt.assert_awaited_once_with(
            reason="FEE_BUFFER_CHECK_ERROR"
        )

    @pytest.mark.asyncio
    async def test_check_fee_buffer_wallet_error_metrics_failure_is_logged(
        self, mock_app_config, mock_db_core
    ):
        """Metrics failures during error handling are logged and do not raise."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        metrics.increment_system_halt = AsyncMock(
            side_effect=RuntimeError("metrics down")
        )

        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_sol_balance = AsyncMock(
            side_effect=RuntimeError("wallet error")
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
        )

        result = await TradingWorker._check_fee_buffer(worker)
        assert result is False
        worker.logger.exception.assert_called_once()

    @pytest.mark.asyncio
    async def test_check_fee_buffer_breach_halts_and_records_metric(
        self, mock_app_config, mock_db_core
    ):
        """Breach of the critical fee buffer halts new entries."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_sol_balance = AsyncMock(return_value=1_000_000)

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
        )

        result = await TradingWorker._check_fee_buffer(worker)
        assert result is False
        metrics.increment_system_halt.assert_awaited_once_with(
            reason="FEE_BUFFER_BREACH"
        )

    @pytest.mark.asyncio
    async def test_check_fee_buffer_breach_metrics_failure_is_logged(
        self, mock_app_config, mock_db_core
    ):
        """Metrics failures during breach handling are logged and do not raise."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        metrics.increment_system_halt = AsyncMock(
            side_effect=RuntimeError("metrics down")
        )

        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_sol_balance = AsyncMock(return_value=1_000_000)

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
        )

        result = await TradingWorker._check_fee_buffer(worker)
        assert result is False
        worker.logger.exception.assert_called_once()

    @pytest.mark.asyncio
    async def test_check_fee_buffer_breach_logger_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Broken breach logging must not bypass fail-closed halting."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_sol_balance = AsyncMock(return_value=1_000_000)

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
        )
        worker.logger.critical.side_effect = RuntimeError("logger down")

        result = await TradingWorker._check_fee_buffer(worker)

        assert result is False
        metrics.increment_system_halt.assert_awaited_once_with(
            reason="FEE_BUFFER_BREACH"
        )

    @pytest.mark.asyncio
    async def test_check_fee_buffer_metric_logger_failure_is_best_effort(
        self, mock_app_config, mock_db_core
    ):
        """Broken metric-failure logging must still preserve fail-closed behavior."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        metrics.increment_system_halt = AsyncMock(
            side_effect=RuntimeError("metrics down")
        )

        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_sol_balance = AsyncMock(
            side_effect=RuntimeError("wallet error")
        )

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
        )
        worker.logger.exception.side_effect = RuntimeError("logger down")

        result = await TradingWorker._check_fee_buffer(worker)

        assert result is False

    @pytest.mark.asyncio
    async def test_check_fee_buffer_ok_returns_true(
        self, mock_app_config, mock_db_core
    ):
        """Healthy fee buffer returns True."""
        from helios.trading.worker import TradingWorker

        config = _make_worker_config(mock_app_config)
        config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000

        metrics = create_autospec(MetricsPort, instance=True, spec_set=True)
        wallet_cache = create_autospec(WalletCachePort, instance=True, spec_set=True)
        wallet_cache.get_fresh_sol_balance = AsyncMock(return_value=100_000_000)

        worker = _make_worker_minimal(
            config=config,
            db_core=mock_db_core,
            db=AsyncMock(spec=TradingDalPort),
            bankroll=AsyncMock(spec=BankrollPort),
            metrics=metrics,
            wallet_cache=wallet_cache,
        )

        assert await TradingWorker._check_fee_buffer(worker) is True
        metrics.increment_system_halt.assert_not_awaited()
