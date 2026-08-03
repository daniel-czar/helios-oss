"""Unit tests for `helios.trading.direct_swap.monitoring`.

These tests validate:
- Prometheus metric helpers wire labels correctly and increment/observe
- ExecutionOutcome logging updates success/failure metrics
- Failure reason classification is stable
"""

from __future__ import annotations

from typing import Optional
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest

from helios.monitoring import metrics_base
from helios.trading.direct_swap import monitoring
from helios.trading.direct_swap.protocol import ExecutionOutcome
from helios.trading.direct_swap.registry import RAYDIUM_V4_PROGRAM


def _reset_metrics_base_state() -> None:
    with metrics_base._factory_lock:
        metrics_base._factory_cache.clear()
        metrics_base._factory_conflicts_logged.clear()
    metrics_base._collectors_registered = False
    metrics_base._collectors_registered_by_registry.clear()


def _counter_value(counter: Counter, **labels: str) -> float:
    child = counter.labels(**labels)
    return float(child._value.get())  # type: ignore[attr-defined]


def _histogram_count(hist: Histogram, **labels: str) -> int:
    metric = next(iter(hist.collect()))
    for sample in metric.samples:
        if sample.name.endswith("_count") and sample.labels == labels:
            return int(sample.value)
    raise AssertionError(f"Missing histogram count sample for labels={labels}")


class TestMetricHelpers:
    def test_record_helpers_increment_counters(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """record_* functions increment counters for provided labels."""
        registry = CollectorRegistry()
        attempts = Counter(
            "helios_direct_swap_attempts_total_test",
            "attempts",
            ["amm_type", "direction"],
            registry=registry,
        )
        success = Counter(
            "helios_direct_swap_success_total_test",
            "success",
            ["amm_type", "direction"],
            registry=registry,
        )
        failures = Counter(
            "helios_direct_swap_failures_total_test",
            "failures",
            ["amm_type", "direction", "reason"],
            registry=registry,
        )
        latency = Histogram(
            "helios_direct_swap_latency_seconds_test",
            "latency",
            ["amm_type", "phase"],
            registry=registry,
        )

        monkeypatch.setattr(monitoring, "c_direct_swap_attempts", attempts)
        monkeypatch.setattr(monitoring, "c_direct_swap_success", success)
        monkeypatch.setattr(monitoring, "c_direct_swap_failures", failures)
        monkeypatch.setattr(monitoring, "h_direct_swap_latency", latency)

        monitoring.record_attempt("raydium_v4", "buy")
        monitoring.record_success("raydium_v4", "buy")
        monitoring.record_failure("raydium_v4", "buy", "slippage")
        monitoring.observe_latency("raydium_v4", "fetch_state", 0.25)

        assert _counter_value(attempts, amm_type="raydium_v4", direction="buy") == 1.0
        assert _counter_value(success, amm_type="raydium_v4", direction="buy") == 1.0
        assert (
            _counter_value(
                failures, amm_type="raydium_v4", direction="buy", reason="slippage"
            )
            == 1.0
        )
        assert (
            _histogram_count(latency, amm_type="raydium_v4", phase="fetch_state") == 1
        )

    def test_record_helpers_swallow_metric_failures(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Metric backend failures must not raise from monitoring helpers."""

        class _BrokenCounter:
            def labels(self, **kwargs: str) -> "_BrokenCounter":
                return self

            def inc(self) -> None:
                raise RuntimeError("metric broken")

        class _BrokenHistogram:
            def labels(self, **kwargs: str) -> "_BrokenHistogram":
                return self

            def observe(self, value: float) -> None:
                raise RuntimeError("metric broken")

        monkeypatch.setattr(monitoring, "c_direct_swap_attempts", _BrokenCounter())
        monkeypatch.setattr(monitoring, "c_direct_swap_success", _BrokenCounter())
        monkeypatch.setattr(monitoring, "c_direct_swap_failures", _BrokenCounter())
        monkeypatch.setattr(monitoring, "h_direct_swap_latency", _BrokenHistogram())

        monitoring.record_attempt("raydium_v4", "buy")
        monitoring.record_success("raydium_v4", "buy")
        monitoring.record_failure("raydium_v4", "buy", "slippage")
        monitoring.observe_latency("raydium_v4", "fetch_state", 0.25)

    def test_disabled_lazy_metrics_do_not_register_samples(self) -> None:
        """Disabled bootstrap keeps direct-swap lazy metrics unexported."""
        registry = CollectorRegistry()

        with patch("helios.monitoring.metrics_base.REGISTRY", new=registry):
            _reset_metrics_base_state()
            metrics_base.init_metrics("direct_swap", enabled=False)

            monitoring.record_attempt("raydium_v4", "buy")
            monitoring.record_success("raydium_v4", "buy")
            monitoring.record_failure("raydium_v4", "buy", "slippage")
            monitoring.observe_latency("raydium_v4", "fetch_state", 0.25)

            assert generate_latest(registry).decode() == ""

        _reset_metrics_base_state()

    def test_enabled_lazy_metrics_register_samples(self) -> None:
        """Enabled bootstrap exposes direct-swap lazy metrics through the registry."""
        registry = CollectorRegistry()

        with patch("helios.monitoring.metrics_base.REGISTRY", new=registry):
            _reset_metrics_base_state()
            metrics_base.init_metrics("direct_swap", enabled=True)

            monitoring.record_attempt("raydium_v4", "buy")
            monitoring.record_success("raydium_v4", "buy")
            monitoring.record_failure("raydium_v4", "buy", "slippage")
            monitoring.observe_latency("raydium_v4", "fetch_state", 0.25)

            text = generate_latest(registry).decode()

            assert (
                'helios_direct_swap_attempts_total{amm_type="raydium_v4",direction="buy"} 1.0'
                in text
            )
            assert (
                'helios_direct_swap_success_total{amm_type="raydium_v4",direction="buy"} 1.0'
                in text
            )
            assert (
                'helios_direct_swap_failures_total{amm_type="raydium_v4",direction="buy",reason="slippage"} 1.0'
                in text
            )
            assert (
                'helios_direct_swap_latency_seconds_count{amm_type="raydium_v4",phase="fetch_state"} 1.0'
                in text
            )

        _reset_metrics_base_state()


class TestFailureClassification:
    @pytest.mark.parametrize(
        ("reason", "expected"),
        [
            (None, "unknown"),
            ("", "unknown"),
            ("Slippage tolerance exceeded", "slippage"),
            ("insufficient funds", "insufficient_balance"),
            ("TIMEOUT waiting for confirmation", "timeout"),
            ("RPC error: 429", "rpc_error"),
            ("Network unreachable", "rpc_error"),
            ("some other revert", "other"),
        ],
    )
    def test_classify_failure_reason(
        self, reason: Optional[str], expected: str
    ) -> None:
        """Classifies common revert reasons into stable labels."""
        assert monitoring._classify_failure_reason(reason) == expected  # type: ignore[attr-defined]


class TestExecutionOutcomeLogging:
    def test_log_execution_outcome_success_updates_metrics(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Success path increments success counter and logs at info."""
        record_success = MagicMock()
        record_failure = MagicMock()
        logger_info = MagicMock()
        logger_warning = MagicMock()

        monkeypatch.setattr(monitoring, "record_success", record_success)
        monkeypatch.setattr(monitoring, "record_failure", record_failure)
        monkeypatch.setattr(monitoring.logger, "info", logger_info)
        monkeypatch.setattr(monitoring.logger, "warning", logger_warning)

        outcome = ExecutionOutcome(
            pool_address="11111111111111111111111111111111",
            program_id=RAYDIUM_V4_PROGRAM,
            direction="BUY",
            input_mint="So11111111111111111111111111111111111111112",
            output_mint="11111111111111111111111111111111",
            amount_in=1_000,
            expected_out=900,
            min_out=800,
            slippage_bps=1000,
            success=True,
            attempt=0,
            builder_used="RaydiumV4Builder",
            tx_sig="sig",
        )

        monitoring.log_execution_outcome(outcome)

        record_success.assert_called_once_with("raydium_v4", "buy")
        record_failure.assert_not_called()
        logger_info.assert_called_once()
        logger_warning.assert_not_called()

    def test_log_execution_outcome_success_logger_failure_is_best_effort(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Logger failures must not override successful outcome handling."""
        record_success = MagicMock()
        record_failure = MagicMock()
        logger_info = MagicMock(side_effect=RuntimeError("logger broken"))

        monkeypatch.setattr(monitoring, "record_success", record_success)
        monkeypatch.setattr(monitoring, "record_failure", record_failure)
        monkeypatch.setattr(monitoring.logger, "info", logger_info)

        outcome = ExecutionOutcome(
            pool_address="11111111111111111111111111111111",
            program_id=RAYDIUM_V4_PROGRAM,
            direction="BUY",
            input_mint="So11111111111111111111111111111111111111112",
            output_mint="11111111111111111111111111111111",
            amount_in=1_000,
            expected_out=900,
            min_out=800,
            slippage_bps=1000,
            success=True,
            attempt=0,
            builder_used="RaydiumV4Builder",
            tx_sig="sig",
        )

        monitoring.log_execution_outcome(outcome)

        record_success.assert_called_once_with("raydium_v4", "buy")
        record_failure.assert_not_called()

    def test_log_execution_outcome_failure_updates_metrics_with_classified_reason(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Failure path increments failures counter with classified reason and logs warning."""
        record_success = MagicMock()
        record_failure = MagicMock()
        logger_info = MagicMock()
        logger_warning = MagicMock()

        monkeypatch.setattr(monitoring, "record_success", record_success)
        monkeypatch.setattr(monitoring, "record_failure", record_failure)
        monkeypatch.setattr(monitoring.logger, "info", logger_info)
        monkeypatch.setattr(monitoring.logger, "warning", logger_warning)

        outcome = ExecutionOutcome(
            pool_address="11111111111111111111111111111111",
            program_id="Unknown11111111111111111111111111111111111",
            direction="SELL",
            input_mint="11111111111111111111111111111111",
            output_mint="So11111111111111111111111111111111111111112",
            amount_in=1_000,
            expected_out=900,
            min_out=800,
            slippage_bps=1000,
            success=False,
            attempt=2,
            builder_used="Unknown",
            revert_reason="Slippage exceeded",
        )

        monitoring.log_execution_outcome(outcome)

        record_success.assert_not_called()
        record_failure.assert_called_once_with("unknown", "sell", "slippage")
        logger_info.assert_not_called()
        logger_warning.assert_called_once()

    def test_log_execution_outcome_failure_logger_failure_is_best_effort(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Logger failures must not override failed outcome handling."""
        record_success = MagicMock()
        record_failure = MagicMock()
        logger_warning = MagicMock(side_effect=RuntimeError("logger broken"))

        monkeypatch.setattr(monitoring, "record_success", record_success)
        monkeypatch.setattr(monitoring, "record_failure", record_failure)
        monkeypatch.setattr(monitoring.logger, "warning", logger_warning)

        outcome = ExecutionOutcome(
            pool_address="11111111111111111111111111111111",
            program_id="Unknown11111111111111111111111111111111111",
            direction="SELL",
            input_mint="11111111111111111111111111111111",
            output_mint="So11111111111111111111111111111111111111112",
            amount_in=1_000,
            expected_out=900,
            min_out=800,
            slippage_bps=1000,
            success=False,
            attempt=2,
            builder_used="Unknown",
            revert_reason="Slippage exceeded",
        )

        monitoring.log_execution_outcome(outcome)

        record_success.assert_not_called()
        record_failure.assert_called_once_with("unknown", "sell", "slippage")
