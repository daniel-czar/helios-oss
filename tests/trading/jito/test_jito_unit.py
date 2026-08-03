import warnings
from decimal import Decimal
from typing import Dict
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
import pytest_asyncio

from solders.keypair import Keypair

from helios.trading.jito.executor_integration import (
    JitoExecutorIntegration,
    JitoCircuitOpenError,
)
from helios.trading.jito.tip_strategy import AdaptiveTipStrategy
from helios.trading.jito.tip_oracle import (
    JitoTipOracle,
    FALLBACK_TIPS,
    LAMPORTS_PER_SOL,
)
from helios.trading.jito.sender import (
    HeliusSender,
    SenderError,
    TransactionTooLargeError,
)
from helios.trading.executor import JupiterExecutor
from helios.config import AppConfig
from helios.trading.metrics import TradingMetricsManager


warnings.filterwarnings("ignore", category=ResourceWarning, message=".*Unclosed.*")


# ---------------------------------------------------------------------------
# Fixtures for Jito integration
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_oracle() -> JitoTipOracle:
    """Mock JitoTipOracle that returns predictable values."""
    oracle = MagicMock(spec=JitoTipOracle)
    oracle.get_tip_lamports = AsyncMock(return_value=50_000)
    oracle.get_all_percentiles = AsyncMock(
        return_value={
            "p25": int(FALLBACK_TIPS["p25"] * LAMPORTS_PER_SOL),
            "p50": int(FALLBACK_TIPS["p50"] * LAMPORTS_PER_SOL),
            "p75": int(FALLBACK_TIPS["p75"] * LAMPORTS_PER_SOL),
            "p95": int(FALLBACK_TIPS["p95"] * LAMPORTS_PER_SOL),
            "p99": int(FALLBACK_TIPS["p99"] * LAMPORTS_PER_SOL),
        }
    )
    return oracle


@pytest.fixture
def mock_sender() -> HeliusSender:
    """Mock HeliusSender that returns a fake signature."""
    sender = MagicMock(spec=HeliusSender)
    sender.send_with_tip = AsyncMock(return_value="mock_signature_12345")
    return sender


@pytest.fixture
def mock_strategy() -> AdaptiveTipStrategy:
    """Real AdaptiveTipStrategy with test config."""
    return AdaptiveTipStrategy(
        tip_percentiles=["p50", "p50", "p75", "p95"],
        max_tip_pct=Decimal("0.05"),
        min_tip_lamports=10_000,
    )


@pytest.fixture
def integration(mock_oracle, mock_sender, mock_strategy) -> JitoExecutorIntegration:
    """JitoExecutorIntegration with mocked dependencies."""
    return JitoExecutorIntegration(
        oracle=mock_oracle,
        strategy=mock_strategy,
        sender=mock_sender,
        cb_failure_threshold=3,
        cb_suspension_seconds=60,
    )


@pytest.fixture
def dummy_wallet() -> Keypair:
    """Real Keypair for signing; only pubkey/signature used by mocks."""
    return Keypair()


# ---------------------------------------------------------------------------
# 1. Circuit Breaker State Machine (JitoExecutorIntegration)
# ---------------------------------------------------------------------------


def test_cb_initial_state_available(integration: JitoExecutorIntegration) -> None:
    assert integration.is_available() is True


def test_integration_init_swallows_metrics_init_errors(
    mock_oracle, mock_sender, mock_strategy
) -> None:
    """Initialization should never fail due to metric setup exceptions."""
    with patch(
        "helios.trading.jito.executor_integration._safe_set",
        side_effect=RuntimeError("metrics down"),
    ):
        integration = JitoExecutorIntegration(
            oracle=mock_oracle,
            strategy=mock_strategy,
            sender=mock_sender,
            cb_failure_threshold=3,
            cb_suspension_seconds=60,
        )
    assert integration.is_available() is True


def test_cb_single_failure_stays_available(
    integration: JitoExecutorIntegration,
) -> None:
    integration._record_failure()
    assert integration._consecutive_failures == 1
    assert integration.is_available() is True


def test_cb_threshold_triggers_suspension(integration: JitoExecutorIntegration) -> None:
    integration._record_failure()
    integration._record_failure()
    integration._record_failure()
    assert integration._consecutive_failures == 3
    assert integration.is_available() is False


@patch("helios.trading.jito.executor_integration.time.monotonic")
def test_cb_suspended_until_timeout(
    mock_monotonic, integration: JitoExecutorIntegration
) -> None:
    mock_monotonic.return_value = 0.0
    integration._record_failure()
    integration._record_failure()
    integration._record_failure()
    # During suspension window
    mock_monotonic.return_value = 30.0
    assert integration.is_available() is False


@patch("helios.trading.jito.executor_integration.time.monotonic")
def test_cb_recovers_after_timeout(
    mock_monotonic, integration: JitoExecutorIntegration
) -> None:
    mock_monotonic.return_value = 0.0
    integration._record_failure()
    integration._record_failure()
    integration._record_failure()
    assert integration._suspended_until is not None
    # Move beyond suspension window
    mock_monotonic.return_value = integration._suspended_until + 1.0
    assert integration.is_available() is True
    assert integration._consecutive_failures == 0


@patch("helios.trading.jito.executor_integration.time.monotonic")
def test_cb_recovery_swallows_metrics_set_errors(
    mock_monotonic, integration: JitoExecutorIntegration
) -> None:
    """Recovery path should remain functional even if gauge set fails."""
    mock_monotonic.return_value = 0.0
    integration._record_failure()
    integration._record_failure()
    integration._record_failure()
    assert integration._suspended_until is not None

    with patch(
        "helios.trading.jito.executor_integration._safe_set",
        side_effect=RuntimeError("metrics down"),
    ):
        mock_monotonic.return_value = integration._suspended_until + 1.0
        assert integration.is_available() is True
        assert integration._consecutive_failures == 0


def test_cb_success_resets_counter(integration: JitoExecutorIntegration) -> None:
    integration._record_failure()
    integration._record_failure()
    assert integration._consecutive_failures == 2
    integration._record_success()
    assert integration._consecutive_failures == 0
    # Two more failures should not open CB (threshold is 3)
    integration._record_failure()
    integration._record_failure()
    assert integration.is_available() is True


def test_get_circuit_breaker_status(integration: JitoExecutorIntegration) -> None:
    integration._record_failure()
    status: Dict[str, object] = integration.get_circuit_breaker_status()
    assert "available" in status
    assert "consecutive_failures" in status
    assert "failure_threshold" in status
    assert "suspended_until" in status
    assert "suspension_seconds" in status
    assert status["consecutive_failures"] == 1
    assert status["failure_threshold"] == 3


# ---------------------------------------------------------------------------
# 2. send_with_mev_protection() Paths
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_success_path(
    integration: JitoExecutorIntegration, dummy_wallet: Keypair
) -> None:
    tx_sig, tip_lamports = await integration.send_with_mev_protection(
        swap_tx_base64="Cg==",  # minimal base64 payload; sender is mocked
        wallet=dummy_wallet,
        trade_value_usd=Decimal("50.0"),
        sol_price_usd=Decimal("250.0"),
        attempt=0,
    )
    assert tx_sig == "mock_signature_12345"
    assert isinstance(tip_lamports, int)
    assert integration._consecutive_failures == 0


@pytest.mark.asyncio
async def test_send_sender_error_triggers_cb_failure(
    integration: JitoExecutorIntegration,
    mock_sender: HeliusSender,
    dummy_wallet: Keypair,
) -> None:
    integration.sender.send_with_tip = AsyncMock(side_effect=SenderError("boom"))
    assert integration._consecutive_failures == 0
    with pytest.raises(SenderError):
        await integration.send_with_mev_protection(
            swap_tx_base64="Cg==",
            wallet=dummy_wallet,
            trade_value_usd=Decimal("50.0"),
            sol_price_usd=Decimal("250.0"),
            attempt=0,
        )
    assert integration._consecutive_failures == 1


@pytest.mark.asyncio
async def test_send_too_large_does_not_trigger_cb(
    integration: JitoExecutorIntegration,
    mock_sender: HeliusSender,
    dummy_wallet: Keypair,
) -> None:
    integration.sender.send_with_tip = AsyncMock(
        side_effect=TransactionTooLargeError("too big")
    )
    assert integration._consecutive_failures == 0
    with pytest.raises(TransactionTooLargeError):
        await integration.send_with_mev_protection(
            swap_tx_base64="Cg==",
            wallet=dummy_wallet,
            trade_value_usd=Decimal("50.0"),
            sol_price_usd=Decimal("250.0"),
            attempt=0,
        )
    # Per-transaction size issue should not count as CB failure
    assert integration._consecutive_failures == 0


@pytest.mark.asyncio
@patch("helios.trading.jito.executor_integration.time.monotonic")
async def test_send_circuit_open_raises_immediately(
    mock_monotonic,
    integration: JitoExecutorIntegration,
    dummy_wallet: Keypair,
) -> None:
    mock_monotonic.return_value = 0.0
    # Force CB open
    integration._suspended_until = 60.0
    with pytest.raises(JitoCircuitOpenError):
        await integration.send_with_mev_protection(
            swap_tx_base64="Cg==",
            wallet=dummy_wallet,
            trade_value_usd=Decimal("50.0"),
            sol_price_usd=Decimal("250.0"),
            attempt=0,
        )


@pytest.mark.asyncio
@patch("helios.trading.jito.executor_integration.c_jito_submissions_total")
@patch("helios.trading.jito.executor_integration.h_jito_tip_lamports")
@patch("helios.trading.jito.executor_integration.h_jito_submission_duration_seconds")
async def test_send_records_metrics_on_success(
    mock_duration_hist,
    mock_tip_hist,
    mock_submissions,
    integration: JitoExecutorIntegration,
    dummy_wallet: Keypair,
) -> None:
    # Configure labels() to return a mock with inc()
    labeled_counter = MagicMock()
    mock_submissions.labels.return_value = labeled_counter

    await integration.send_with_mev_protection(
        swap_tx_base64="Cg==",
        wallet=dummy_wallet,
        trade_value_usd=Decimal("50.0"),
        sol_price_usd=Decimal("250.0"),
        attempt=0,
    )

    mock_submissions.labels.assert_called_with(status="success")
    assert labeled_counter.inc.call_count == 1
    assert mock_tip_hist.observe.called
    assert mock_duration_hist.observe.called


@pytest.mark.asyncio
@patch("helios.trading.jito.executor_integration.c_jito_submissions_total")
@patch("helios.trading.jito.executor_integration.h_jito_submission_duration_seconds")
async def test_send_too_large_records_metrics_and_does_not_trip_cb(
    mock_duration_hist,
    mock_submissions,
    integration: JitoExecutorIntegration,
    dummy_wallet: Keypair,
) -> None:
    """Records `too_large` metrics and does not increment circuit breaker failures."""
    integration.strategy.calculate_tip = AsyncMock(return_value=50_000)  # type: ignore[method-assign]
    integration.sender.send_with_tip = AsyncMock(
        side_effect=TransactionTooLargeError("too big")
    )
    labeled_counter = MagicMock()
    mock_submissions.labels.return_value = labeled_counter

    with pytest.raises(TransactionTooLargeError):
        await integration.send_with_mev_protection(
            swap_tx_base64="Cg==",
            wallet=dummy_wallet,
            trade_value_usd=Decimal("50.0"),
            sol_price_usd=Decimal("250.0"),
            attempt=0,
        )

    mock_submissions.labels.assert_called_with(status="too_large")
    labeled_counter.inc.assert_called_once_with()
    assert mock_duration_hist.observe.called
    assert integration._consecutive_failures == 0


@pytest.mark.asyncio
@patch("helios.trading.jito.executor_integration.time.monotonic")
@patch("helios.trading.jito.executor_integration.c_jito_submissions_total")
@patch("helios.trading.jito.executor_integration.h_jito_submission_duration_seconds")
async def test_send_circuit_open_records_metrics_and_fast_fails(
    mock_duration_hist,
    mock_submissions,
    mock_monotonic,
    integration: JitoExecutorIntegration,
    dummy_wallet: Keypair,
) -> None:
    """Fast-fails when circuit is open and records `circuit_open` submission metrics."""
    mock_monotonic.return_value = 0.0
    integration._suspended_until = 60.0
    integration.strategy.calculate_tip = AsyncMock()  # type: ignore[method-assign]

    labeled_counter = MagicMock()
    mock_submissions.labels.return_value = labeled_counter

    with pytest.raises(JitoCircuitOpenError):
        await integration.send_with_mev_protection(
            swap_tx_base64="Cg==",
            wallet=dummy_wallet,
            trade_value_usd=Decimal("50.0"),
            sol_price_usd=Decimal("250.0"),
            attempt=0,
        )

    mock_submissions.labels.assert_called_with(status="circuit_open")
    labeled_counter.inc.assert_called_once_with()
    assert mock_duration_hist.observe.called
    integration.strategy.calculate_tip.assert_not_called()  # type: ignore[attr-defined]


def test_record_failure_trips_cb_calls_metrics_helpers(
    integration: JitoExecutorIntegration,
) -> None:
    """Trips circuit breaker at threshold and invokes `_safe_set` / `_safe_inc`."""
    with (
        patch("helios.trading.jito.executor_integration._safe_set") as safe_set,
        patch("helios.trading.jito.executor_integration._safe_inc") as safe_inc,
        patch(
            "helios.trading.jito.executor_integration.g_jito_circuit_breaker_state", "g"
        ),
        patch(
            "helios.trading.jito.executor_integration.c_jito_circuit_breaker_trips_total",
            "c",
        ),
    ):
        integration._record_failure()
        integration._record_failure()
        integration._record_failure()

        safe_set.assert_called_with("g", 1.0)
        safe_inc.assert_called_with("c", 1.0)


def test_record_failure_trips_cb_swallows_metrics_exceptions(
    integration: JitoExecutorIntegration,
) -> None:
    """Trip should not raise even if metric helper calls fail."""
    with patch(
        "helios.trading.jito.executor_integration._safe_set",
        side_effect=RuntimeError("metrics down"),
    ):
        integration._record_failure()
        integration._record_failure()
        integration._record_failure()
    assert integration.is_available() is False


@pytest.mark.asyncio
async def test_get_current_tip_percentiles_delegates_to_oracle(
    integration: JitoExecutorIntegration,
) -> None:
    """Delegates to oracle.get_all_percentiles()."""
    integration.oracle.get_all_percentiles = AsyncMock(return_value={"p50": 123})  # type: ignore[method-assign]
    result = await integration.get_current_tip_percentiles()
    assert result == {"p50": 123}
    integration.oracle.get_all_percentiles.assert_awaited_once()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_send_success_swallows_metrics_failures(
    integration: JitoExecutorIntegration, dummy_wallet: Keypair
) -> None:
    """Transaction path succeeds even if metrics helpers raise."""
    integration.strategy.calculate_tip = AsyncMock(return_value=50_000)  # type: ignore[method-assign]
    integration.sender.send_with_tip = AsyncMock(return_value="sig")  # type: ignore[method-assign]

    with (
        patch(
            "helios.trading.jito.executor_integration._safe_label",
            side_effect=RuntimeError("labels down"),
        ),
        patch(
            "helios.trading.jito.executor_integration._safe_observe",
            side_effect=RuntimeError("observe down"),
        ),
    ):
        sig, tip = await integration.send_with_mev_protection(
            swap_tx_base64="Cg==",
            wallet=dummy_wallet,
            trade_value_usd=Decimal("50.0"),
            sol_price_usd=Decimal("250.0"),
            attempt=0,
        )

    assert sig == "sig"
    assert tip == 50_000


@pytest.mark.asyncio
@patch("helios.trading.jito.executor_integration.time.monotonic")
async def test_send_circuit_open_swallows_metrics_failures(
    mock_monotonic, integration: JitoExecutorIntegration, dummy_wallet: Keypair
) -> None:
    """Circuit-open fast-fail still occurs even if metrics hooks raise."""
    mock_monotonic.return_value = 0.0
    integration._suspended_until = 60.0

    with (
        patch(
            "helios.trading.jito.executor_integration._safe_label",
            side_effect=RuntimeError("labels down"),
        ),
        patch(
            "helios.trading.jito.executor_integration._safe_observe",
            side_effect=RuntimeError("observe down"),
        ),
    ):
        with pytest.raises(JitoCircuitOpenError):
            await integration.send_with_mev_protection(
                swap_tx_base64="Cg==",
                wallet=dummy_wallet,
                trade_value_usd=Decimal("50.0"),
                sol_price_usd=Decimal("250.0"),
                attempt=0,
            )


@pytest.mark.asyncio
async def test_send_too_large_swallows_metrics_failures(
    integration: JitoExecutorIntegration, dummy_wallet: Keypair
) -> None:
    """TransactionTooLargeError still propagates even if metrics hooks raise."""
    integration.strategy.calculate_tip = AsyncMock(return_value=50_000)  # type: ignore[method-assign]
    integration.sender.send_with_tip = AsyncMock(
        side_effect=TransactionTooLargeError("too big")
    )  # type: ignore[method-assign]

    with (
        patch(
            "helios.trading.jito.executor_integration._safe_label",
            side_effect=RuntimeError("labels down"),
        ),
        patch(
            "helios.trading.jito.executor_integration._safe_observe",
            side_effect=RuntimeError("observe down"),
        ),
    ):
        with pytest.raises(TransactionTooLargeError):
            await integration.send_with_mev_protection(
                swap_tx_base64="Cg==",
                wallet=dummy_wallet,
                trade_value_usd=Decimal("50.0"),
                sol_price_usd=Decimal("250.0"),
                attempt=0,
            )


@pytest.mark.asyncio
async def test_send_sender_error_swallows_metrics_failures(
    integration: JitoExecutorIntegration, dummy_wallet: Keypair
) -> None:
    """SenderError propagates and failure is recorded even if metrics hooks raise."""
    integration.strategy.calculate_tip = AsyncMock(return_value=50_000)  # type: ignore[method-assign]
    integration.sender.send_with_tip = AsyncMock(side_effect=SenderError("boom"))  # type: ignore[method-assign]

    with (
        patch(
            "helios.trading.jito.executor_integration._safe_label",
            side_effect=RuntimeError("labels down"),
        ),
        patch(
            "helios.trading.jito.executor_integration._safe_observe",
            side_effect=RuntimeError("observe down"),
        ),
    ):
        with pytest.raises(SenderError):
            await integration.send_with_mev_protection(
                swap_tx_base64="Cg==",
                wallet=dummy_wallet,
                trade_value_usd=Decimal("50.0"),
                sol_price_usd=Decimal("250.0"),
                attempt=0,
            )

    assert integration._consecutive_failures == 1


def test_is_available_logger_failure_still_recovers_circuit_breaker() -> None:
    """Broken recovery logging must not prevent circuit-breaker auto-recovery."""
    integration = JitoExecutorIntegration(
        oracle=MagicMock(spec=JitoTipOracle),
        strategy=MagicMock(spec=AdaptiveTipStrategy),
        sender=MagicMock(spec=HeliusSender),
    )
    integration._suspended_until = 0.0
    integration._consecutive_failures = 2
    integration._logger = MagicMock()
    integration._logger.info.side_effect = RuntimeError("logger down")

    with patch(
        "helios.trading.jito.executor_integration.time.monotonic", return_value=1.0
    ):
        assert integration.is_available() is True

    assert integration._suspended_until is None
    assert integration._consecutive_failures == 0


@pytest.mark.asyncio
async def test_send_too_large_logger_failure_still_propagates(
    integration: JitoExecutorIntegration, dummy_wallet: Keypair
) -> None:
    """Broken warning logging must not replace TransactionTooLargeError."""
    integration.strategy.calculate_tip = AsyncMock(return_value=50_000)  # type: ignore[method-assign]
    integration.sender.send_with_tip = AsyncMock(
        side_effect=TransactionTooLargeError("too big")
    )  # type: ignore[method-assign]
    integration._logger = MagicMock()
    integration._logger.warning.side_effect = RuntimeError("logger down")

    with pytest.raises(TransactionTooLargeError):
        await integration.send_with_mev_protection(
            swap_tx_base64="Cg==",
            wallet=dummy_wallet,
            trade_value_usd=Decimal("50.0"),
            sol_price_usd=Decimal("250.0"),
            attempt=0,
        )


@pytest.mark.asyncio
async def test_send_sender_error_logger_failure_still_propagates(
    integration: JitoExecutorIntegration, dummy_wallet: Keypair
) -> None:
    """Broken error logging must not replace SenderError handling."""
    integration.strategy.calculate_tip = AsyncMock(return_value=50_000)  # type: ignore[method-assign]
    integration.sender.send_with_tip = AsyncMock(side_effect=SenderError("boom"))  # type: ignore[method-assign]
    integration._logger = MagicMock()
    integration._logger.error.side_effect = RuntimeError("logger down")

    with pytest.raises(SenderError):
        await integration.send_with_mev_protection(
            swap_tx_base64="Cg==",
            wallet=dummy_wallet,
            trade_value_usd=Decimal("50.0"),
            sol_price_usd=Decimal("250.0"),
            attempt=0,
        )

    assert integration._consecutive_failures == 1


# ---------------------------------------------------------------------------
# 3. Tip Strategy (AdaptiveTipStrategy)
# ---------------------------------------------------------------------------


def test_percentile_for_attempt_in_range() -> None:
    strategy = AdaptiveTipStrategy(
        tip_percentiles=["p50", "p50", "p75", "p95"],
        max_tip_pct=Decimal("0.05"),
        min_tip_lamports=10_000,
    )
    assert strategy.get_percentile_for_attempt(0) == "p50"
    assert strategy.get_percentile_for_attempt(1) == "p50"
    assert strategy.get_percentile_for_attempt(2) == "p75"
    assert strategy.get_percentile_for_attempt(3) == "p95"


def test_percentile_for_attempt_beyond_range() -> None:
    strategy = AdaptiveTipStrategy(
        tip_percentiles=["p50", "p75"],
        max_tip_pct=Decimal("0.05"),
        min_tip_lamports=10_000,
    )
    assert strategy.get_percentile_for_attempt(5) == "p75"


@pytest.mark.asyncio
async def test_calculate_tip_respects_max_pct_cap() -> None:
    oracle = MagicMock(spec=JitoTipOracle)
    oracle.get_tip_lamports = AsyncMock(return_value=1_000_000_000)  # 1 SOL
    strategy = AdaptiveTipStrategy(
        tip_percentiles=["p50"],
        max_tip_pct=Decimal("0.05"),
        min_tip_lamports=10_000,
    )
    trade_value_usd = Decimal("10")  # $10
    sol_price_usd = Decimal("10")  # 1 SOL
    tip = await strategy.calculate_tip(
        trade_value_usd, sol_price_usd, oracle, attempt=0
    )
    # Max tip is 5% of 1 SOL = 0.05 SOL
    assert tip == int(0.05 * LAMPORTS_PER_SOL)


@pytest.mark.asyncio
async def test_calculate_tip_respects_min_floor() -> None:
    oracle = MagicMock(spec=JitoTipOracle)
    oracle.get_tip_lamports = AsyncMock(return_value=100)  # tiny tip
    strategy = AdaptiveTipStrategy(
        tip_percentiles=["p50"],
        max_tip_pct=Decimal("0.05"),
        min_tip_lamports=10_000,
    )
    trade_value_usd = Decimal("10")
    sol_price_usd = Decimal("10")
    tip = await strategy.calculate_tip(
        trade_value_usd, sol_price_usd, oracle, attempt=0
    )
    assert tip == 10_000  # floor enforced


@pytest.mark.asyncio
async def test_calculate_tip_uses_oracle_when_below_cap() -> None:
    oracle = MagicMock(spec=JitoTipOracle)
    oracle.get_tip_lamports = AsyncMock(return_value=200_000)
    strategy = AdaptiveTipStrategy(
        tip_percentiles=["p50"],
        max_tip_pct=Decimal("0.50"),
        min_tip_lamports=10_000,
    )
    trade_value_usd = Decimal("10")
    sol_price_usd = Decimal("1000")  # very small trade in SOL
    tip = await strategy.calculate_tip(
        trade_value_usd, sol_price_usd, oracle, attempt=0
    )
    # Cap is huge relative to oracle tip; oracle tip should be used
    assert tip == 200_000


@pytest.mark.asyncio
async def test_calculate_tip_zero_sol_price_fallback() -> None:
    oracle = MagicMock(spec=JitoTipOracle)
    oracle.get_tip_lamports = AsyncMock(return_value=50_000)
    strategy = AdaptiveTipStrategy(
        tip_percentiles=["p50"],
        max_tip_pct=Decimal("0.05"),
        min_tip_lamports=10_000,
    )
    trade_value_usd = Decimal("10")
    sol_price_usd = Decimal("0")
    tip = await strategy.calculate_tip(
        trade_value_usd, sol_price_usd, oracle, attempt=0
    )
    # Should not crash; should return some sensible lamport value >= floor
    assert isinstance(tip, int)
    assert tip >= 10_000


@pytest.mark.asyncio
async def test_calculate_tip_zero_sol_price_logger_failure_still_uses_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Logger failures must not override the fallback cap path."""
    oracle = MagicMock(spec=JitoTipOracle)
    oracle.get_tip_lamports = AsyncMock(return_value=50_000)
    strategy = AdaptiveTipStrategy(
        tip_percentiles=["p50"],
        max_tip_pct=Decimal("0.05"),
        min_tip_lamports=10_000,
    )
    broken_logger = MagicMock()
    broken_logger.warning.side_effect = RuntimeError("logger broken")
    broken_logger.debug.side_effect = RuntimeError("logger broken")
    monkeypatch.setattr("helios.trading.jito.tip_strategy.logger", broken_logger)

    tip = await strategy.calculate_tip(
        trade_value_usd=Decimal("10"),
        sol_price_usd=Decimal("0"),
        oracle=oracle,
        attempt=0,
    )

    assert tip == 50_000


@pytest.mark.asyncio
async def test_calculate_tip_debug_logger_failure_still_returns_tip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Logger failures must not override the successful tip return path."""
    oracle = MagicMock(spec=JitoTipOracle)
    oracle.get_tip_lamports = AsyncMock(return_value=200_000)
    strategy = AdaptiveTipStrategy(
        tip_percentiles=["p50"],
        max_tip_pct=Decimal("0.50"),
        min_tip_lamports=10_000,
    )
    broken_logger = MagicMock()
    broken_logger.debug.side_effect = RuntimeError("logger broken")
    monkeypatch.setattr("helios.trading.jito.tip_strategy.logger", broken_logger)

    tip = await strategy.calculate_tip(
        trade_value_usd=Decimal("10"),
        sol_price_usd=Decimal("1000"),
        oracle=oracle,
        attempt=0,
    )

    assert tip == 200_000


def test_validate_percentile_rejects_invalid() -> None:
    with pytest.raises(ValueError):
        AdaptiveTipStrategy(
            tip_percentiles=["p999"],
            max_tip_pct=Decimal("0.05"),
            min_tip_lamports=10_000,
        )


def test_get_max_attempts_returns_configured_length() -> None:
    """Reports configured escalation depth."""
    strategy = AdaptiveTipStrategy(
        tip_percentiles=["p50", "p75", "p95"],
        max_tip_pct=Decimal("0.05"),
        min_tip_lamports=10_000,
    )
    assert strategy.get_max_attempts() == 3


# ---------------------------------------------------------------------------
# 4. Tip Oracle (JitoTipOracle)
# ---------------------------------------------------------------------------


class _DummyResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class _DummyClient:
    def __init__(self, payload):
        self._payload = payload
        self.get_calls = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        pass

    async def get(self, *args, **kwargs):
        self.get_calls += 1
        return _DummyResponse(self._payload)


@pytest.mark.asyncio
async def test_oracle_fetches_on_first_call(monkeypatch) -> None:
    payload = [
        {
            "landed_tips_25th_percentile": 0.00001,
            "landed_tips_50th_percentile": 0.00005,
            "landed_tips_75th_percentile": 0.0002,
            "landed_tips_95th_percentile": 0.001,
            "landed_tips_99th_percentile": 0.01,
        }
    ]
    client = _DummyClient(payload)

    def _factory(*args, **kwargs):
        return client

    monkeypatch.setattr("helios.trading.jito.tip_oracle.httpx.AsyncClient", _factory)

    oracle = JitoTipOracle(cache_ttl_seconds=30)
    tip = await oracle.get_tip_lamports("p50")

    assert client.get_calls == 1
    assert tip == int(0.00005 * LAMPORTS_PER_SOL)


@pytest.mark.asyncio
async def test_oracle_uses_cache_when_fresh(monkeypatch) -> None:
    payload = [
        {
            "landed_tips_25th_percentile": 0.00001,
            "landed_tips_50th_percentile": 0.00005,
            "landed_tips_75th_percentile": 0.0002,
            "landed_tips_95th_percentile": 0.001,
            "landed_tips_99th_percentile": 0.01,
        }
    ]
    client = _DummyClient(payload)

    def _factory(*args, **kwargs):
        return client

    monkeypatch.setattr("helios.trading.jito.tip_oracle.httpx.AsyncClient", _factory)

    oracle = JitoTipOracle(cache_ttl_seconds=30)
    await oracle.get_tip_lamports("p50")
    await oracle.get_tip_lamports("p75")

    # HTTP should be called only once due to cache
    assert client.get_calls == 1


@pytest.mark.asyncio
async def test_oracle_refreshes_when_stale(monkeypatch) -> None:
    payload = [
        {
            "landed_tips_25th_percentile": 0.00001,
            "landed_tips_50th_percentile": 0.00005,
            "landed_tips_75th_percentile": 0.0002,
            "landed_tips_95th_percentile": 0.001,
            "landed_tips_99th_percentile": 0.01,
        }
    ]
    client = _DummyClient(payload)

    def _factory(*args, **kwargs):
        return client

    monkeypatch.setattr("helios.trading.jito.tip_oracle.httpx.AsyncClient", _factory)

    oracle = JitoTipOracle(cache_ttl_seconds=30)
    # Seed cache with current time, then force staleness
    await oracle.get_tip_lamports("p50")
    oracle._cache_time -= 1000  # type: ignore[attr-defined]
    await oracle.get_tip_lamports("p75")

    # HTTP should be called twice: once initially, once after staleness
    assert client.get_calls == 2


@pytest.mark.asyncio
async def test_get_all_percentiles_returns_dict(monkeypatch) -> None:
    payload = [
        {
            "landed_tips_25th_percentile": 0.00001,
            "landed_tips_50th_percentile": 0.00005,
            "landed_tips_75th_percentile": 0.0002,
            "landed_tips_95th_percentile": 0.001,
            "landed_tips_99th_percentile": 0.01,
        }
    ]
    client = _DummyClient(payload)

    def _factory(*args, **kwargs):
        return client

    monkeypatch.setattr("helios.trading.jito.tip_oracle.httpx.AsyncClient", _factory)

    oracle = JitoTipOracle(cache_ttl_seconds=30)
    percentiles = await oracle.get_all_percentiles()

    assert set(percentiles.keys()) == {"p25", "p50", "p75", "p95", "p99"}
    assert percentiles["p25"] == int(0.00001 * LAMPORTS_PER_SOL)


# ---------------------------------------------------------------------------
# 5. Executor Integration (JupiterExecutor – Jito-related methods only)
# ---------------------------------------------------------------------------


@pytest.fixture
def executor_config(mock_app_config) -> AppConfig:
    """AppConfig-backed config layered with the Jito-specific test surface."""
    cfg = mock_app_config
    cfg.USDC_MINT_ADDRESS = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
    cfg.SOLANA_RPC_ENDPOINTS = ["https://api.mainnet-beta.solana.com"]
    cfg.JUPITER_API_TIMEOUT_SECONDS = 30
    cfg.JUPITER_MAX_RETRIES = 1
    cfg.JUPITER_BACKOFF_CAP_SECONDS = 1
    cfg.JUP_PROVIDER = "JUP_V1"
    cfg.JUPITER_API_KEY = ""
    cfg.JUPITER_V1_BASE_URL = "https://lite-api.jup.ag/swap/v1"
    cfg.QUICKNODE_JUP_BASE_URL = "https://public.jupiterapi.com"
    cfg.JUPITER_API_BASE_URL = cfg.JUPITER_V1_BASE_URL
    cfg.DYNAMIC_COMPUTE_UNIT_LIMIT = True
    cfg.DYNAMIC_SLIPPAGE = False
    cfg.RESTRICT_INTERMEDIATE_TOKENS = None
    cfg.ONLY_DIRECT_ROUTES = None
    cfg.JUPITER_CB_FAILURES = 5
    cfg.JUPITER_CB_RECOVERY_SECONDS = 60
    cfg.CB_HALF_OPEN_MAX_SUCCESSES = 2
    cfg.JUPITER_SLIPPAGE_ERROR_CODES = {6001, 6017}
    cfg.JUPITER_PERMANENT_PROGRAM_ERRORS = {6014, 6008}
    cfg.DUST_GUARD_ENABLED = False
    cfg.DUST_MIN_OUT_TOKENS = 0.001
    # Jito-specific config
    cfg.JITO_ENABLED = True
    cfg.HELIUS_RPC_URL = "https://mainnet.helius-rpc.com"
    cfg.HELIUS_API_KEY = ""
    cfg.HELIUS_SENDER_ENDPOINT = "https://ewr-sender.helius-rpc.com/fast"
    cfg.JITO_TIP_CACHE_TTL_SECONDS = 30
    cfg.JITO_TIP_PERCENTILES = ["p50", "p50", "p75", "p95"]
    cfg.JITO_MAX_TIP_PCT = Decimal("0.05")
    cfg.JITO_MIN_TIP_LAMPORTS = 10_000
    cfg.JITO_CB_FAILURE_THRESHOLD = 3
    cfg.JITO_CB_SUSPENSION_SECONDS = 60
    return cfg


@pytest.fixture
def executor_wallet() -> Keypair:
    return Keypair()


@pytest.fixture
def executor_metrics() -> TradingMetricsManager:
    metrics = Mock(spec=TradingMetricsManager)
    metrics.increment_executor_errors = AsyncMock()
    metrics.increment_circuit_breaker_trip = AsyncMock()
    metrics.increment_circuit_breaker_fast_fail = AsyncMock()
    return metrics


@pytest_asyncio.fixture
async def jito_executor(
    executor_config, executor_wallet, executor_metrics
) -> JupiterExecutor:
    """JupiterExecutor instance with Jito enabled; external RPC clients mocked."""
    with patch("solana.rpc.async_api.AsyncClient", return_value=AsyncMock()):
        executor = JupiterExecutor(executor_config, executor_wallet, executor_metrics)
        # Ensure HTTP client is closed after tests to avoid warnings
        try:
            yield executor
        finally:
            try:
                if hasattr(executor, "_http") and getattr(
                    executor._http, "client", None
                ):
                    await executor._http.client.aclose()
            except Exception:
                pass


@pytest_asyncio.fixture
async def jito_executor_disabled(
    executor_config, executor_wallet, executor_metrics
) -> JupiterExecutor:
    cfg = executor_config
    cfg.JITO_ENABLED = False
    with patch("solana.rpc.async_api.AsyncClient", return_value=AsyncMock()):
        executor = JupiterExecutor(cfg, executor_wallet, executor_metrics)
        try:
            yield executor
        finally:
            try:
                if hasattr(executor, "_http") and getattr(
                    executor._http, "client", None
                ):
                    await executor._http.client.aclose()
            except Exception:
                pass


@pytest.mark.asyncio
async def test_is_jito_available_when_enabled_and_cb_closed(
    jito_executor: JupiterExecutor,
) -> None:
    # Test that Jito is available through the public API
    # (internal implementation uses JitoAdapter, not direct integration)
    assert jito_executor.is_jito_available() is True


@pytest.mark.asyncio
async def test_is_jito_available_when_disabled(
    jito_executor_disabled: JupiterExecutor,
) -> None:
    # When JITO_ENABLED is False, JitoAdapter returns False for is_available()
    assert jito_executor_disabled.is_jito_available() is False


@pytest.mark.asyncio
async def test_is_jito_available_when_cb_open(jito_executor: JupiterExecutor) -> None:
    # Mock the JitoAdapter to simulate circuit breaker open
    # Since we can't access internal _jito directly, mock its is_available method
    with patch.object(jito_executor._jito, "is_available", return_value=False):
        assert jito_executor.is_jito_available() is False


@pytest.mark.asyncio
async def test_set_price_oracle_wires_correctly(jito_executor: JupiterExecutor) -> None:
    from helios.trading.price_oracle import PriceOracle

    mock_price_oracle = Mock(spec=PriceOracle)
    # Mock the JitoAdapter's set_price_oracle method to verify it's called
    with patch.object(jito_executor._jito, "set_price_oracle") as mock_set:
        jito_executor.set_price_oracle(mock_price_oracle)
        mock_set.assert_called_once_with(mock_price_oracle)
