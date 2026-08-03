"""Tests for `helios.trading.metrics` (Prometheus + heartbeat interval counters)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
import math
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest
from prometheus_client import CollectorRegistry

from helios.config import AppConfig
from helios.constants import USDC_MINT_ADDRESS
from helios.monitoring import metrics_base
from helios.trading.bankroll import BankrollManager
from helios.trading.capital_reconciliation import (
    build_bankroll_reconciliation_snapshot,
    build_wallet_spendable_capital_breakdown,
)
from helios.trading.drift_detector import BankrollDriftEvaluation
from helios.trading.live_buy_capital import (
    LiveBuyCapitalProvider,
    LiveBuyCapitalSnapshot,
)
from helios.trading.metrics import TradingMetricsManager, _normalize_exec_error
from helios.trading.wallet import WalletBalanceSnapshot


def _reset_metrics_base_state() -> None:
    with metrics_base._factory_lock:
        metrics_base._factory_cache.clear()
        metrics_base._factory_conflicts_logged.clear()
    metrics_base._collectors_registered = False
    metrics_base._collectors_registered_by_registry.clear()


def _get_metric_value(metrics_text: str, selector: str) -> float:
    """Return the first sample value matching a metric name/selector."""
    for line in metrics_text.splitlines():
        if not line or line.startswith("#"):
            continue
        if line.startswith(selector + " ") or line.startswith(selector + "{"):
            return float(line.split()[-1])
    return 0.0


def _get_labeled_metric_value(
    metrics_text: str, name: str, labels: dict[str, str]
) -> float:
    """Return a sample value for a metric with a specific label set (order-insensitive)."""
    needles = [f'{k}="{v}"' for k, v in labels.items()]
    for line in metrics_text.splitlines():
        if not line or line.startswith("#"):
            continue
        if not line.startswith(name + "{"):
            continue
        if all(needle in line for needle in needles):
            return float(line.split()[-1])
    return 0.0


@pytest.fixture
def mgr(reset_prometheus_registry, mock_app_config: AppConfig) -> TradingMetricsManager:
    """A fresh metrics manager with an autospecced bankroll dependency."""
    mock_app_config.METRICS_ENABLED = True

    bankroll = create_autospec(BankrollManager, instance=True, spec_set=True)
    bankroll.get_available_capital = AsyncMock(return_value=Decimal("0"))

    return TradingMetricsManager(config=mock_app_config, bankroll_manager=bankroll)


class TestDisabledMode:
    @pytest.mark.asyncio
    async def test_metrics_disabled_uses_noop_handles_and_preserves_internal_state(
        self, mock_app_config: AppConfig
    ) -> None:
        """Disabled mode keeps heartbeat bookkeeping but exports no live samples."""
        mock_app_config.METRICS_ENABLED = False
        registry = CollectorRegistry()
        bankroll = create_autospec(BankrollManager, instance=True, spec_set=True)
        bankroll.get_available_capital = AsyncMock(return_value=Decimal("0"))

        with (
            patch("helios.monitoring.metrics_base.REGISTRY", new=registry),
            patch("helios.trading.metrics.REGISTRY", new=registry),
        ):
            _reset_metrics_base_state()
            mgr = TradingMetricsManager(
                config=mock_app_config,
                bankroll_manager=bankroll,
            )

            await mgr.increment_buys_executed(2)
            await mgr.increment_executor_errors("api_failure")
            await mgr.add_pnl(1.25)

            text = await mgr.get_prometheus_metrics()

            assert mgr.cnt_buys.__class__.__name__ == "_NoOpCounter"
            assert mgr.cnt_exec_errors.__class__.__name__ == "_NoOpCounter"
            assert mgr.g_bankroll.__class__.__name__ == "_NoOpGauge"
            assert mgr._interval_counters["buys_executed"] == 2
            assert mgr._interval_counters["executor_errors"] == 1
            assert mgr.pnl_total == pytest.approx(1.25)
            assert "helios_trading_" not in text

        _reset_metrics_base_state()


class TestNormalizeExecError:
    def test_normalize_exec_error_bounded_labels(self) -> None:
        """Normalizes dynamic error codes to bounded Prometheus label values."""
        assert _normalize_exec_error("slippage_error_6001") == "slippage"
        assert (
            _normalize_exec_error("program_error_permanent_6014")
            == "program_error_permanent"
        )
        assert _normalize_exec_error("api_failure") == "api_failure"
        assert _normalize_exec_error("unknown_anything") == "unexpected"


class TestCountersAndGauges:
    @pytest.mark.asyncio
    async def test_increment_buys_updates_interval_and_prom_counter(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Increments both the interval counter and cumulative Prometheus counter."""
        base = _get_metric_value(
            await mgr.get_prometheus_metrics(), "helios_trading_buys_executed_total"
        )

        await mgr.increment_buys_executed(2)

        assert mgr._interval_counters["buys_executed"] == 2
        now = _get_metric_value(
            await mgr.get_prometheus_metrics(), "helios_trading_buys_executed_total"
        )
        assert now >= base + 2

    @pytest.mark.asyncio
    async def test_increment_executor_errors_normalizes_label_and_updates_interval(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Normalizes executor error types and increments both interval + labeled counter."""
        perm_sel = (
            'helios_trading_executor_errors_total{type="program_error_permanent"}'
        )
        slip_sel = 'helios_trading_executor_errors_total{type="slippage"}'
        base_perm = _get_metric_value(await mgr.get_prometheus_metrics(), perm_sel)
        base_slip = _get_metric_value(await mgr.get_prometheus_metrics(), slip_sel)

        await mgr.increment_executor_errors("program_error_permanent_6014")
        await mgr.increment_executor_errors("slippage_error_6001", 3)

        assert mgr._interval_counters["executor_errors"] == 4
        now_perm = _get_metric_value(await mgr.get_prometheus_metrics(), perm_sel)
        now_slip = _get_metric_value(await mgr.get_prometheus_metrics(), slip_sel)
        assert now_perm >= base_perm + 1
        assert now_slip >= base_slip + 3

    @pytest.mark.asyncio
    async def test_increment_boost_flag_write_failed_updates_interval_and_prom_counter(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Tracks Phase 3 boost-flag write failures so ops can alarm on sustained outages.

        The boost flag is observability-only (signals the pipeline service to
        sample a new pool more aggressively). With M2, a boost write failure
        is best-effort — the trade is durable but the pool reverts to default
        sampling. A sustained boost-flag outage degrades data-quality for the
        Exit Model and the lifecycle floor without surfacing as a trade-side
        error. This counter gives ops a Prometheus signal to alarm on.
        """
        sel = "helios_trading_boost_flag_write_failed_total"
        base = _get_metric_value(await mgr.get_prometheus_metrics(), sel)

        await mgr.increment_boost_flag_write_failed()
        await mgr.increment_boost_flag_write_failed(2)

        assert mgr._interval_counters["boost_flag_write_failed"] == 3
        now = _get_metric_value(await mgr.get_prometheus_metrics(), sel)
        assert now >= base + 3

    @pytest.mark.asyncio
    async def test_add_pnl_updates_internal_total_and_gauge(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Tracks realized PnL in memory and exports it via a gauge."""
        await mgr.add_pnl(1.25)
        await mgr.add_pnl(-0.5)

        assert mgr.pnl_total == 0.75
        metrics_text = await mgr.get_prometheus_metrics()
        gauge = _get_metric_value(metrics_text, "helios_trading_realized_pnl_usd")
        assert gauge == pytest.approx(0.75)
        assert "helios_trading_realized_pnl_usd_total" not in metrics_text

    @pytest.mark.asyncio
    async def test_trade_skip_increments_labeled_counter(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Exports trade skips as a labeled cumulative counter."""
        base = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_trade_skip_total",
            {"side": "BUY", "quote": "USDC", "reason": "insufficient_liquidity"},
        )

        await mgr.increment_trade_skip(
            side="BUY", quote="USDC", reason="insufficient_liquidity", count=2
        )

        now = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_trade_skip_total",
            {"side": "BUY", "quote": "USDC", "reason": "insufficient_liquidity"},
        )
        assert now >= base + 2

    @pytest.mark.asyncio
    async def test_wallet_capital_mismatch_skip_increments_labeled_counter(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Exports wallet-side spendability vetoes separately from generic skips."""
        base = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_wallet_capital_mismatch_skip_total",
            {
                "side": "BUY",
                "quote": "USDC",
                "reason": "INSUFFICIENT_USDC_SPENDABLE_INVENTORY",
            },
        )

        await mgr.increment_wallet_capital_mismatch_skip(
            side="BUY",
            quote="USDC",
            reason="INSUFFICIENT_USDC_SPENDABLE_INVENTORY",
        )

        now = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_wallet_capital_mismatch_skip_total",
            {
                "side": "BUY",
                "quote": "USDC",
                "reason": "INSUFFICIENT_USDC_SPENDABLE_INVENTORY",
            },
        )
        assert now >= base + 1

    @pytest.mark.asyncio
    async def test_confirmed_wallet_capital_mismatch_delta_is_reason_filtered(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Tracks only confirmed spendability shortfalls in the detector delta."""
        await mgr.increment_wallet_capital_mismatch_skip(
            side="BUY",
            quote="USDC",
            reason="USDC_INVENTORY_UNAVAILABLE",
        )
        await mgr.increment_wallet_capital_mismatch_skip(
            side="BUY",
            quote="SOL",
            reason="MAINTENANCE_LOCKED",
        )
        await mgr.increment_wallet_capital_mismatch_skip(
            side="BUY",
            quote="USDC",
            reason="INSUFFICIENT_USDC_SPENDABLE_INVENTORY",
            count=2,
        )
        await mgr.increment_wallet_capital_mismatch_skip(
            side="BUY",
            quote="SOL",
            reason="INSUFFICIENT_INVENTORY",
        )

        first_delta = await mgr.consume_confirmed_wallet_capital_mismatch_skip_delta()
        second_delta = await mgr.consume_confirmed_wallet_capital_mismatch_skip_delta()

        assert first_delta == 3
        assert second_delta == 0

    @pytest.mark.asyncio
    async def test_reservation_revalidation_reject_counter_exports_reason(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Exports reservation-time revalidation rejects via a labeled counter."""
        base = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_reservation_revalidation_reject_total",
            {"reason": "insufficient_capital"},
        )

        await mgr.increment_reservation_revalidation_reject(
            "insufficient_capital", count=2
        )

        now = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_reservation_revalidation_reject_total",
            {"reason": "insufficient_capital"},
        )
        assert now >= base + 2

    @pytest.mark.asyncio
    async def test_sol_usd_unavailable_counter_is_exported(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Exports the trading-side SOL/USD unavailability counter."""
        base = _get_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_sol_usd_unavailable_total",
        )

        mgr.c_sol_usd_unavailable_total.inc()

        now = _get_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_sol_usd_unavailable_total",
        )
        assert now >= base + 1

    @pytest.mark.asyncio
    async def test_record_portfolio_valuation_exports_new_gauges(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Exports the latest best-effort portfolio valuation snapshot."""
        updated_at = datetime(2026, 4, 21, 12, 15, tzinfo=timezone.utc)

        mgr.record_portfolio_valuation(
            total_value_usd=Decimal("312.5"),
            wallet_cash_value_usd=Decimal("275"),
            open_positions_value_usd=Decimal("37.5"),
            open_positions_total=2,
            open_positions_priced=1,
            open_positions_unpriced=1,
            is_degraded=True,
            updated_at=updated_at,
        )

        metrics_text = await mgr.get_prometheus_metrics()
        assert _get_metric_value(
            metrics_text, "helios_trading_portfolio_total_value_usd"
        ) == pytest.approx(312.5)
        assert _get_metric_value(
            metrics_text, "helios_trading_portfolio_wallet_cash_value_usd"
        ) == pytest.approx(275.0)
        assert _get_metric_value(
            metrics_text, "helios_trading_portfolio_open_positions_value_usd"
        ) == pytest.approx(37.5)
        assert _get_metric_value(
            metrics_text, "helios_trading_portfolio_open_positions_count"
        ) == pytest.approx(2.0)
        assert _get_metric_value(
            metrics_text, "helios_trading_portfolio_open_positions_priced"
        ) == pytest.approx(1.0)
        assert _get_metric_value(
            metrics_text, "helios_trading_portfolio_open_positions_unpriced"
        ) == pytest.approx(1.0)
        assert _get_metric_value(
            metrics_text, "helios_trading_portfolio_valuation_degraded"
        ) == pytest.approx(1.0)
        assert _get_metric_value(
            metrics_text,
            "helios_trading_portfolio_valuation_last_updated_unixtime",
        ) == pytest.approx(updated_at.timestamp())

    @pytest.mark.asyncio
    async def test_record_portfolio_valuation_exports_unknown_values_as_nan(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Unknown portfolio valuation components remain unknown in Prometheus."""
        updated_at = datetime(2026, 4, 21, 12, 16, tzinfo=timezone.utc)

        mgr.record_portfolio_valuation(
            total_value_usd=None,
            wallet_cash_value_usd=None,
            open_positions_value_usd=None,
            open_positions_total=None,
            open_positions_priced=None,
            open_positions_unpriced=None,
            is_degraded=True,
            updated_at=updated_at,
        )

        metrics_text = await mgr.get_prometheus_metrics()
        assert math.isnan(
            _get_metric_value(metrics_text, "helios_trading_portfolio_total_value_usd")
        )
        assert math.isnan(
            _get_metric_value(
                metrics_text, "helios_trading_portfolio_wallet_cash_value_usd"
            )
        )
        assert math.isnan(
            _get_metric_value(
                metrics_text, "helios_trading_portfolio_open_positions_value_usd"
            )
        )
        assert math.isnan(
            _get_metric_value(
                metrics_text, "helios_trading_portfolio_open_positions_count"
            )
        )
        assert math.isnan(
            _get_metric_value(
                metrics_text, "helios_trading_portfolio_open_positions_priced"
            )
        )
        assert math.isnan(
            _get_metric_value(
                metrics_text, "helios_trading_portfolio_open_positions_unpriced"
            )
        )
        assert _get_metric_value(
            metrics_text, "helios_trading_portfolio_valuation_degraded"
        ) == pytest.approx(1.0)
        assert _get_metric_value(
            metrics_text,
            "helios_trading_portfolio_valuation_last_updated_unixtime",
        ) == pytest.approx(updated_at.timestamp())

    @pytest.mark.asyncio
    async def test_record_bankroll_reconciliation_updates_new_gauges(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Exports the latest ledger-vs-wallet reconciliation snapshot."""
        breakdown = build_wallet_spendable_capital_breakdown(
            snapshot=WalletBalanceSnapshot(
                sol_lamports=1_000_000_000,
                stable_balances_lamports={USDC_MINT_ADDRESS: 50_000_000},
            ),
            enabled_stable_mints=(USDC_MINT_ADDRESS,),
            rail_locked_usd={USDC_MINT_ADDRESS: Decimal("5")},
            stable_operational_floor_usd=Decimal("10"),
            enable_sol_input=True,
            sol_min_fee_buffer_lamports=50_000_000,
            sol_price_usd=Decimal("100"),
        )
        snapshot = build_bankroll_reconciliation_snapshot(
            ledger_bankroll_usd=Decimal("120"),
            wallet_breakdown=breakdown,
            collected_at=datetime(2026, 4, 20, 12, 0, tzinfo=timezone.utc),
        )
        expected_success_unixtime = snapshot.collected_at.timestamp()

        mgr.record_bankroll_reconciliation(snapshot)

        metrics_text = await mgr.get_prometheus_metrics()
        assert _get_metric_value(
            metrics_text, "helios_trading_ledger_bankroll_usd"
        ) == pytest.approx(120.0)
        assert _get_metric_value(
            metrics_text, "helios_trading_wallet_spendable_capital_usd"
        ) == pytest.approx(130.0)
        assert _get_metric_value(
            metrics_text, "helios_trading_bankroll_drift_usd"
        ) == pytest.approx(10.0)
        assert _get_metric_value(
            metrics_text, "helios_trading_bankroll_drift_ratio"
        ) == pytest.approx(10.0 / 120.0)
        assert _get_metric_value(
            metrics_text,
            "helios_trading_bankroll_reconciliation_last_success_unixtime",
        ) == pytest.approx(expected_success_unixtime)
        assert _get_metric_value(
            metrics_text, "helios_trading_bankroll_reconciliation_degraded"
        ) == pytest.approx(0.0)

    @pytest.mark.asyncio
    async def test_record_bankroll_reconciliation_does_not_mark_success_without_ledger(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Keeps reconciliation degraded when no ledger bankroll was available."""
        breakdown = build_wallet_spendable_capital_breakdown(
            snapshot=WalletBalanceSnapshot(
                sol_lamports=1_000_000_000,
                stable_balances_lamports={USDC_MINT_ADDRESS: 50_000_000},
            ),
            enabled_stable_mints=(USDC_MINT_ADDRESS,),
            rail_locked_usd={USDC_MINT_ADDRESS: Decimal("5")},
            stable_operational_floor_usd=Decimal("10"),
            enable_sol_input=True,
            sol_min_fee_buffer_lamports=50_000_000,
            sol_price_usd=Decimal("100"),
        )
        snapshot = build_bankroll_reconciliation_snapshot(
            ledger_bankroll_usd=None,
            wallet_breakdown=breakdown,
            collected_at=datetime(2026, 4, 20, 12, 0, tzinfo=timezone.utc),
        )

        mgr.record_bankroll_reconciliation(snapshot)

        metrics_text = await mgr.get_prometheus_metrics()
        assert _get_metric_value(
            metrics_text, "helios_trading_bankroll_reconciliation_degraded"
        ) == pytest.approx(1.0)
        assert _get_metric_value(
            metrics_text,
            "helios_trading_bankroll_reconciliation_last_success_unixtime",
        ) == pytest.approx(0.0)

    @pytest.mark.asyncio
    async def test_record_bankroll_drift_evaluation_exports_detector_gauges(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Exports the latest detector state, streak, and contextual counts."""
        evaluation = BankrollDriftEvaluation(
            state="anomalous",
            reason="confirmed_mismatch_impact",
            breach_streak=4,
            has_business_impact=True,
            confirmed_wallet_capital_mismatch_skip_delta=2,
            pending_capital_reservation_count=0,
            unreconciled_trade_intent_count=1,
            unreconciled_maintenance_intent_count=2,
        )

        mgr.record_bankroll_drift_evaluation(evaluation)

        metrics_text = await mgr.get_prometheus_metrics()
        assert _get_labeled_metric_value(
            metrics_text,
            "helios_trading_bankroll_drift_state",
            {"state": "anomalous"},
        ) == pytest.approx(1.0)
        assert _get_labeled_metric_value(
            metrics_text,
            "helios_trading_bankroll_drift_state",
            {"state": "healthy"},
        ) == pytest.approx(0.0)
        assert _get_metric_value(
            metrics_text, "helios_trading_bankroll_drift_breach_streak"
        ) == pytest.approx(4.0)
        assert _get_metric_value(
            metrics_text, "helios_trading_bankroll_drift_has_business_impact"
        ) == pytest.approx(1.0)
        assert _get_metric_value(
            metrics_text, "helios_trading_bankroll_pending_capital_reservations"
        ) == pytest.approx(0.0)
        assert _get_metric_value(
            metrics_text, "helios_trading_bankroll_unreconciled_trade_intents"
        ) == pytest.approx(1.0)
        assert _get_metric_value(
            metrics_text, "helios_trading_bankroll_unreconciled_maintenance_intents"
        ) == pytest.approx(2.0)

    @pytest.mark.asyncio
    async def test_record_live_buy_capital_snapshot_exports_phase_c_gauges(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Exports the latest live-buy deployable-capital snapshot."""
        snapshot = LiveBuyCapitalSnapshot(
            capital_source="wallet_reconciled",
            ledger_bankroll_usd=Decimal("210"),
            wallet_spendable_capital_usd=Decimal("250"),
            unbacked_pending_reservations_total_usd=Decimal("15"),
            reserve_policy_usd=Decimal("10"),
            deployable_capital_usd=Decimal("225"),
            is_degraded=False,
            degraded_reason=None,
        )

        mgr.record_live_buy_capital_snapshot(snapshot)

        metrics_text = await mgr.get_prometheus_metrics()
        assert _get_metric_value(
            metrics_text, "helios_trading_live_buy_deployable_capital_usd"
        ) == pytest.approx(225.0)
        assert _get_metric_value(
            metrics_text,
            "helios_trading_live_buy_unbacked_pending_reservations_usd",
        ) == pytest.approx(15.0)
        assert _get_metric_value(
            metrics_text, "helios_trading_live_buy_capital_degraded"
        ) == pytest.approx(0.0)
        assert _get_labeled_metric_value(
            metrics_text,
            "helios_trading_live_buy_capital_source",
            {"source": "wallet_reconciled"},
        ) == pytest.approx(1.0)

    @pytest.mark.asyncio
    async def test_record_live_buy_capital_snapshot_exports_unknown_unbacked_as_nan(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Unknown reservation context must remain unknown in Prometheus."""
        snapshot = LiveBuyCapitalSnapshot(
            capital_source="wallet_reconciled",
            ledger_bankroll_usd=Decimal("210"),
            wallet_spendable_capital_usd=Decimal("250"),
            unbacked_pending_reservations_total_usd=None,
            reserve_policy_usd=Decimal("10"),
            deployable_capital_usd=None,
            is_degraded=True,
            degraded_reason="unbacked_pending_reservations_unavailable",
        )

        mgr.record_live_buy_capital_snapshot(snapshot)

        metrics_text = await mgr.get_prometheus_metrics()
        assert math.isnan(
            _get_metric_value(
                metrics_text,
                "helios_trading_live_buy_unbacked_pending_reservations_usd",
            )
        )

    @pytest.mark.asyncio
    async def test_entry_liquidity_gate_metrics_export_floor_and_counters(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Exports the configured floor plus low-liquidity gate counters."""
        floor = _get_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_entry_liquidity_floor_usd",
        )
        assert floor == pytest.approx(5000.0)

        base_candidates = _get_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_low_liquidity_confident_buy_candidates_total",
        )
        base_skips = _get_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_entry_liquidity_gate_skips_total",
        )

        await mgr.increment_low_liquidity_confident_buy_candidates(2)
        await mgr.increment_entry_liquidity_gate_skips(3)

        now_candidates = _get_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_low_liquidity_confident_buy_candidates_total",
        )
        now_skips = _get_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_entry_liquidity_gate_skips_total",
        )
        assert now_candidates >= base_candidates + 2
        assert now_skips >= base_skips + 3

    @pytest.mark.asyncio
    async def test_circuit_breaker_events_increment_labeled_counter(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Exports circuit breaker events as a labeled cumulative counter."""
        base_trip = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_circuit_events_total",
            {"service": "jupiter", "event": "trip"},
        )
        base_fast = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_circuit_events_total",
            {"service": "jupiter", "event": "fast_fail"},
        )

        await mgr.increment_circuit_breaker_trip(service="jupiter", count=1)
        await mgr.increment_circuit_breaker_fast_fail(service="jupiter", count=2)

        now_trip = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_circuit_events_total",
            {"service": "jupiter", "event": "trip"},
        )
        now_fast = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_circuit_events_total",
            {"service": "jupiter", "event": "fast_fail"},
        )
        assert now_trip >= base_trip + 1
        assert now_fast >= base_fast + 2

    @pytest.mark.asyncio
    async def test_interval_reset_does_not_reset_cumulative_counters(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Resets interval-only counters without touching cumulative Prometheus counters."""
        base = _get_metric_value(
            await mgr.get_prometheus_metrics(), "helios_trading_sells_executed_total"
        )

        await mgr.increment_sells_executed(1)
        assert mgr._interval_counters["sells_executed"] == 1

        async with mgr._lock:  # intentional: testing reset semantics
            mgr._reset_interval_counters()

        assert mgr._interval_counters["sells_executed"] == 0
        now = _get_metric_value(
            await mgr.get_prometheus_metrics(), "helios_trading_sells_executed_total"
        )
        assert now >= base + 1

    @pytest.mark.asyncio
    async def test_interval_only_counters_do_not_require_prometheus(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Tracks heartbeat-only counters that are not exported as Prometheus metrics."""
        await mgr.increment_low_score_trades(2)
        await mgr.increment_stale_predictions_skipped(3)
        await mgr.increment_stale_liquidity_rejections(4)
        await mgr.increment_stale_claims_reaped(5)
        await mgr.increment_stale_data_exit_skips(6)

        assert mgr._interval_counters["low_score_trades"] == 2
        assert mgr._interval_counters["stale_predictions_skipped"] == 3
        assert mgr._interval_counters["stale_liquidity_rejections"] == 4
        assert mgr._interval_counters["stale_claims_reaped"] == 5
        assert mgr._interval_counters["stale_data_exit_skips"] == 6

    @pytest.mark.asyncio
    async def test_sniffer_event_counters_update_interval_and_labeled_prometheus(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Exports sniffer events with a bounded `event` label and keeps interval counts."""
        bypass_sel = {"event": "bypassed"}
        err_sel = {"event": "error"}
        base_bypass = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_sniffer_events_total",
            bypass_sel,
        )
        base_err = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_sniffer_events_total",
            err_sel,
        )

        await mgr.increment_sniffer_bypassed(2)
        await mgr.increment_sniffer_errors(3)

        assert mgr._interval_counters["sniffer_bypassed"] == 2
        assert mgr._interval_counters["sniffer_errors"] == 3
        now_bypass = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_sniffer_events_total",
            bypass_sel,
        )
        now_err = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_sniffer_events_total",
            err_sel,
        )
        assert now_bypass >= base_bypass + 2
        assert now_err >= base_err + 3

    @pytest.mark.asyncio
    async def test_safety_counters_increment_labeled_prometheus(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Exports rebalance/system halt events as labeled cumulative counters."""
        reb_skip = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_rebalance_skip_total",
            {"reason": "no_quote_balance"},
        )
        reb_trig = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_rebalance_triggered_total",
            {"direction": "to_usdc"},
        )
        halt = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_system_halt_total",
            {"reason": "circuit_breaker"},
        )

        await mgr.increment_rebalance_skip(reason="no_quote_balance", count=1)
        await mgr.increment_rebalance_triggered(direction="to_usdc", count=2)
        await mgr.increment_system_halt(reason="circuit_breaker", count=3)

        now_reb_skip = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_rebalance_skip_total",
            {"reason": "no_quote_balance"},
        )
        now_reb_trig = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_rebalance_triggered_total",
            {"direction": "to_usdc"},
        )
        now_halt = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_system_halt_total",
            {"reason": "circuit_breaker"},
        )
        assert now_reb_skip >= reb_skip + 1
        assert now_reb_trig >= reb_trig + 2
        assert now_halt >= halt + 3

    @pytest.mark.asyncio
    async def test_positions_recovered_increments_counter(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Exports recovered position count as a cumulative counter."""
        base = _get_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_positions_recovered_total",
        )

        await mgr.increment_positions_recovered(4)

        now = _get_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_positions_recovered_total",
        )
        assert now >= base + 4

    @pytest.mark.asyncio
    async def test_recovery_and_maintenance_outcome_counters_export_labeled_samples(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Exports recovery and maintenance outcomes with bounded labeled counters."""
        base_recovery = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_recovery_outcome_total",
            {"stage": "startup", "result": "recovered"},
        )
        base_maintenance = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_maintenance_swap_total",
            {"direction": "BUY_SOL", "result": "success"},
        )

        await mgr.increment_recovery_outcome(stage="startup", result="recovered")
        await mgr.increment_maintenance_swap(
            direction="BUY_SOL", result="success", count=2
        )

        now_recovery = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_recovery_outcome_total",
            {"stage": "startup", "result": "recovered"},
        )
        now_maintenance = _get_labeled_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_maintenance_swap_total",
            {"direction": "BUY_SOL", "result": "success"},
        )
        assert now_recovery >= base_recovery + 1
        assert now_maintenance >= base_maintenance + 2

    @pytest.mark.asyncio
    async def test_maintenance_recovery_blocked_gauge_exports_current_state(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Exports whether maintenance recovery is currently blocking new work."""
        mgr.g_maintenance_recovery_blocked.set(1.0)

        blocked = _get_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_maintenance_recovery_blocked",
        )
        assert blocked == pytest.approx(1.0)


class TestHeartbeat:
    @pytest.mark.asyncio
    async def test_send_heartbeat_sends_telegram_and_updates_bankroll_gauge(
        self, reset_prometheus_registry, mock_app_config: AppConfig, mocker
    ) -> None:
        """Formats and sends a heartbeat message and updates the bankroll gauge."""
        mock_app_config.METRICS_ENABLED = True
        bankroll = create_autospec(BankrollManager, instance=True, spec_set=True)
        bankroll.get_available_capital = AsyncMock(return_value=Decimal("123.45"))
        mgr = TradingMetricsManager(config=mock_app_config, bankroll_manager=bankroll)

        telegram = mocker.patch(
            "helios.trading.metrics.send_telegram_notification", new_callable=AsyncMock
        )

        await mgr.increment_buys_executed(2)
        await mgr.increment_sells_executed(1)
        await mgr.increment_trades_in_profit(2)
        await mgr.increment_trades_in_loss(1)
        await mgr.increment_executor_errors("api_failure", 3)
        await mgr.increment_critical_errors("db_down", 1)
        await mgr.increment_sniffer_checks(4)
        await mgr.increment_sniffer_cache_hits(2)
        await mgr.increment_sniffer_blocked(1)
        await mgr.increment_low_score_trades(1)
        await mgr.add_pnl(5.0)

        await mgr._send_heartbeat()

        telegram.assert_awaited_once()
        message, cfg = telegram.await_args.args
        assert cfg is mock_app_config
        assert "Helios Trading Heartbeat" in message
        assert "Capital Source: ledger" in message
        assert "Deployable Capital: $113.45" in message
        assert "Buys Executed: 2" in message
        assert "Sells Executed: 1" in message
        assert "Executor Errors: 3" in message
        assert "Critical Errors: 1" in message
        assert "Total Checks: 4" in message
        assert "Blocked (Security): 1" in message
        assert "Low Score Trades: 1" in message

        bankroll_g = _get_metric_value(
            await mgr.get_prometheus_metrics(), "helios_trading_bankroll_balance_usd"
        )
        assert bankroll_g == pytest.approx(123.45)

    @pytest.mark.asyncio
    async def test_send_heartbeat_wallet_reconciled_uses_provider_snapshot(
        self, reset_prometheus_registry, mock_app_config: AppConfig, mocker
    ) -> None:
        """Wallet-reconciled heartbeat includes deployable-capital snapshot details."""
        mock_app_config.LIVE_BUY_CAPITAL_SOURCE = "wallet_reconciled"
        bankroll = create_autospec(BankrollManager, instance=True, spec_set=True)
        bankroll.get_available_capital = AsyncMock(return_value=Decimal("123.45"))
        provider = create_autospec(LiveBuyCapitalProvider, instance=True, spec_set=True)
        provider.get_wallet_reconciled_snapshot = AsyncMock(
            return_value=LiveBuyCapitalSnapshot(
                capital_source="wallet_reconciled",
                ledger_bankroll_usd=Decimal("123.45"),
                wallet_spendable_capital_usd=Decimal("500.00"),
                unbacked_pending_reservations_total_usd=Decimal("25.00"),
                reserve_policy_usd=Decimal("10.00"),
                deployable_capital_usd=Decimal("465.00"),
                is_degraded=False,
                degraded_reason=None,
            )
        )
        mgr = TradingMetricsManager(
            config=mock_app_config,
            bankroll_manager=bankroll,
            live_buy_capital_provider=provider,
        )
        telegram = mocker.patch(
            "helios.trading.metrics.send_telegram_notification", new_callable=AsyncMock
        )

        await mgr._send_heartbeat()

        telegram.assert_awaited_once()
        message, _cfg = telegram.await_args.args
        bankroll.get_available_capital.assert_not_awaited()
        assert "Capital Source: wallet_reconciled" in message
        assert "Deployable Capital: $465.00" in message
        assert "Wallet Spendable Capital: $500.00" in message
        assert "Unbacked Pending Reservations: $25.00" in message

    @pytest.mark.asyncio
    async def test_send_heartbeat_wallet_reconciled_preserves_missing_ledger_comparison(
        self, reset_prometheus_registry, mock_app_config: AppConfig, mocker
    ) -> None:
        """Wallet-reconciled heartbeat must not backfill a failed direct ledger read."""
        mock_app_config.LIVE_BUY_CAPITAL_SOURCE = "wallet_reconciled"
        bankroll = create_autospec(BankrollManager, instance=True, spec_set=True)
        bankroll.get_available_capital = AsyncMock(return_value=Decimal("0"))
        provider = create_autospec(LiveBuyCapitalProvider, instance=True, spec_set=True)
        provider.get_wallet_reconciled_snapshot = AsyncMock(
            return_value=LiveBuyCapitalSnapshot(
                capital_source="wallet_reconciled",
                ledger_bankroll_usd=None,
                wallet_spendable_capital_usd=Decimal("500.00"),
                unbacked_pending_reservations_total_usd=Decimal("25.00"),
                reserve_policy_usd=Decimal("10.00"),
                deployable_capital_usd=Decimal("465.00"),
                is_degraded=False,
                degraded_reason=None,
            )
        )
        mgr = TradingMetricsManager(
            config=mock_app_config,
            bankroll_manager=bankroll,
            live_buy_capital_provider=provider,
        )
        telegram = mocker.patch(
            "helios.trading.metrics.send_telegram_notification", new_callable=AsyncMock
        )

        await mgr._send_heartbeat()

        telegram.assert_awaited_once()
        message, _cfg = telegram.await_args.args
        bankroll.get_available_capital.assert_not_awaited()
        assert "Bankroll: unavailable" in message
        ledger_gauge = _get_metric_value(
            await mgr.get_prometheus_metrics(), "helios_trading_ledger_bankroll_usd"
        )
        assert math.isnan(ledger_gauge)

    @pytest.mark.asyncio
    async def test_send_heartbeat_wallet_reconciled_shows_unknown_unbacked_pending(
        self, reset_prometheus_registry, mock_app_config: AppConfig, mocker
    ) -> None:
        """Heartbeat must not display zero when reservation context is unknown."""
        mock_app_config.LIVE_BUY_CAPITAL_SOURCE = "wallet_reconciled"
        bankroll = create_autospec(BankrollManager, instance=True, spec_set=True)
        provider = create_autospec(LiveBuyCapitalProvider, instance=True, spec_set=True)
        provider.get_wallet_reconciled_snapshot = AsyncMock(
            return_value=LiveBuyCapitalSnapshot(
                capital_source="wallet_reconciled",
                ledger_bankroll_usd=Decimal("123.45"),
                wallet_spendable_capital_usd=Decimal("500.00"),
                unbacked_pending_reservations_total_usd=None,
                reserve_policy_usd=Decimal("10.00"),
                deployable_capital_usd=None,
                is_degraded=True,
                degraded_reason="unbacked_pending_reservations_unavailable",
            )
        )
        mgr = TradingMetricsManager(
            config=mock_app_config,
            bankroll_manager=bankroll,
            live_buy_capital_provider=provider,
        )
        telegram = mocker.patch(
            "helios.trading.metrics.send_telegram_notification", new_callable=AsyncMock
        )

        await mgr._send_heartbeat()

        telegram.assert_awaited_once()
        message, _cfg = telegram.await_args.args
        assert "Unbacked Pending Reservations: unavailable" in message
        unbacked_gauge = _get_metric_value(
            await mgr.get_prometheus_metrics(),
            "helios_trading_live_buy_unbacked_pending_reservations_usd",
        )
        assert math.isnan(unbacked_gauge)

    @pytest.mark.asyncio
    async def test_run_heartbeat_loop_calls_send_and_resets_interval_counters(
        self, reset_prometheus_registry, mock_app_config: AppConfig, monkeypatch
    ) -> None:
        """Triggers heartbeat send on timeout and resets interval counters after."""
        monkeypatch.setattr(
            "helios.trading.metrics.TRADING_HEARTBEAT_INTERVAL_SECONDS", 0.01
        )

        shutdown_event = asyncio.Event()
        bankroll = create_autospec(BankrollManager, instance=True, spec_set=True)
        bankroll.get_available_capital = AsyncMock(return_value=Decimal("0"))
        mgr = TradingMetricsManager(
            config=mock_app_config,
            bankroll_manager=bankroll,
            shutdown_event=shutdown_event,
        )

        await mgr.increment_buys_executed(1)

        async def _send_then_stop() -> None:
            shutdown_event.set()

        mgr._send_heartbeat = AsyncMock(side_effect=_send_then_stop)  # type: ignore[method-assign]

        await mgr.run_heartbeat_loop()

        mgr._send_heartbeat.assert_awaited_once()  # type: ignore[attr-defined]
        assert mgr._interval_counters["buys_executed"] == 0

    @pytest.mark.asyncio
    async def test_run_heartbeat_loop_exits_immediately_when_shutdown_set(
        self, reset_prometheus_registry, mock_app_config: AppConfig
    ) -> None:
        """Breaks out of the wait when shutdown is signaled (no heartbeat send)."""
        shutdown_event = asyncio.Event()
        bankroll = create_autospec(BankrollManager, instance=True, spec_set=True)
        bankroll.get_available_capital = AsyncMock(return_value=Decimal("0"))
        mgr = TradingMetricsManager(
            config=mock_app_config,
            bankroll_manager=bankroll,
            shutdown_event=shutdown_event,
        )

        mgr._send_heartbeat = AsyncMock()  # type: ignore[method-assign]
        asyncio.get_running_loop().call_later(0.01, shutdown_event.set)

        await mgr.run_heartbeat_loop()

        mgr._send_heartbeat.assert_not_awaited()  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_run_heartbeat_loop_logs_error_when_send_fails(
        self,
        reset_prometheus_registry,
        mock_app_config: AppConfig,
        caplog: pytest.LogCaptureFixture,
        monkeypatch,
    ) -> None:
        """Logs and continues cleanup if a heartbeat send raises unexpectedly."""
        monkeypatch.setattr(
            "helios.trading.metrics.TRADING_HEARTBEAT_INTERVAL_SECONDS", 0.01
        )

        shutdown_event = asyncio.Event()
        bankroll = create_autospec(BankrollManager, instance=True, spec_set=True)
        bankroll.get_available_capital = AsyncMock(return_value=Decimal("0"))
        mgr = TradingMetricsManager(
            config=mock_app_config,
            bankroll_manager=bankroll,
            shutdown_event=shutdown_event,
        )

        async def _fail_then_stop() -> None:
            shutdown_event.set()
            raise RuntimeError("boom")

        mgr._send_heartbeat = AsyncMock(side_effect=_fail_then_stop)  # type: ignore[method-assign]

        with caplog.at_level("ERROR"):
            await mgr.run_heartbeat_loop()

        assert "Failed to send heartbeat" in caplog.text

    @pytest.mark.asyncio
    async def test_run_heartbeat_loop_logger_failure_still_continues(
        self, reset_prometheus_registry, mock_app_config: AppConfig
    ) -> None:
        """Error logging failures must not kill the heartbeat loop before the next wait."""
        shutdown_event = asyncio.Event()
        bankroll = create_autospec(BankrollManager, instance=True, spec_set=True)
        bankroll.get_available_capital = AsyncMock(return_value=Decimal("0"))
        mgr = TradingMetricsManager(
            config=mock_app_config,
            bankroll_manager=bankroll,
            shutdown_event=shutdown_event,
        )
        await mgr.increment_buys_executed(1)
        mgr._send_heartbeat = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
        mgr.logger.error = MagicMock(side_effect=RuntimeError("logger down"))

        calls = {"count": 0}

        async def _fake_wait_for(awaitable, timeout):  # noqa: ANN001
            close = getattr(awaitable, "close", None)
            if callable(close):
                close()
            calls["count"] += 1
            if calls["count"] == 1:
                raise asyncio.TimeoutError()
            raise asyncio.CancelledError()

        with patch("helios.trading.metrics.asyncio.wait_for", new=_fake_wait_for):
            with pytest.raises(asyncio.CancelledError):
                await mgr.run_heartbeat_loop()

        assert mgr._interval_counters["buys_executed"] == 0

    @pytest.mark.asyncio
    async def test_send_heartbeat_logger_failure_still_sends_telegram(
        self, reset_prometheus_registry, mock_app_config: AppConfig, mocker
    ) -> None:
        """Best-effort info logging must not block the heartbeat notification."""
        bankroll = create_autospec(BankrollManager, instance=True, spec_set=True)
        bankroll.get_available_capital = AsyncMock(return_value=Decimal("123.45"))
        mgr = TradingMetricsManager(config=mock_app_config, bankroll_manager=bankroll)
        mgr.logger.info = MagicMock(side_effect=RuntimeError("logger down"))

        telegram = mocker.patch(
            "helios.trading.metrics.send_telegram_notification", new_callable=AsyncMock
        )

        await mgr._send_heartbeat()

        telegram.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_send_heartbeat_bankroll_gauge_falls_back_to_float(
        self, reset_prometheus_registry, mock_app_config: AppConfig, mocker
    ) -> None:
        """Uses `float(value)` if `Decimal(value)` conversion fails."""

        class _FloatableButNotDecimal:
            def __float__(self) -> float:
                return 12.34

            def __format__(self, spec: str) -> str:
                return format(float(self), spec)

        telegram = mocker.patch(
            "helios.trading.metrics.send_telegram_notification", new_callable=AsyncMock
        )

        bankroll = create_autospec(BankrollManager, instance=True, spec_set=True)
        bankroll.get_available_capital = AsyncMock(
            return_value=_FloatableButNotDecimal()
        )
        mgr = TradingMetricsManager(config=mock_app_config, bankroll_manager=bankroll)

        await mgr._send_heartbeat()

        telegram.assert_awaited_once()
        bankroll_g = _get_metric_value(
            await mgr.get_prometheus_metrics(), "helios_trading_bankroll_balance_usd"
        )
        assert bankroll_g == pytest.approx(12.34)

    @pytest.mark.asyncio
    async def test_send_heartbeat_bankroll_gauge_update_failures_are_swallowed(
        self, reset_prometheus_registry, mock_app_config: AppConfig, mocker
    ) -> None:
        """Swallows gauge update failures and still sends the heartbeat message."""

        class _FormattableButNotFloatOrDecimal:
            def __float__(self) -> float:
                raise TypeError("no float")

            def __format__(self, spec: str) -> str:
                return format(0.0, spec)

        telegram = mocker.patch(
            "helios.trading.metrics.send_telegram_notification", new_callable=AsyncMock
        )

        bankroll = create_autospec(BankrollManager, instance=True, spec_set=True)
        bankroll.get_available_capital = AsyncMock(
            return_value=_FormattableButNotFloatOrDecimal()
        )
        mgr = TradingMetricsManager(config=mock_app_config, bankroll_manager=bankroll)

        await mgr._send_heartbeat()

        telegram.assert_awaited_once()


class TestPrometheusExport:
    @pytest.mark.asyncio
    async def test_get_prometheus_metrics_returns_fallback_on_error(
        self, mgr: TradingMetricsManager, mocker
    ) -> None:
        """Returns a stable fallback string if prometheus export fails."""
        mocker.patch(
            "helios.trading.metrics.generate_latest", side_effect=RuntimeError("nope")
        )

        text = await mgr.get_prometheus_metrics()

        assert text == "# metrics unavailable\n"

    @pytest.mark.asyncio
    async def test_export_omits_dead_price_oracle_latency_metric(
        self, mgr: TradingMetricsManager
    ) -> None:
        """Does not export the removed dead trading price-oracle latency family."""
        text = await mgr.get_prometheus_metrics()

        assert "helios_trading_price_oracle_latency_seconds" not in text
