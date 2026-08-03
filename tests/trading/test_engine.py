# tests/trading/test_engine.py
"""
Tests for the DecisionAndRiskEngine with conformal prediction support.

Updated to reflect:
- New conformal prediction checks (buy_prediction_set)
- Live entry liquidity contract
- Reserve capital enforcement
- Updated rejection reasons
"""

import logging
import pytest
from decimal import Decimal
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, AsyncMock, create_autospec

# NOTE: This module previously deleted cached `helios.trading.*` /
# `helios.security.*` modules from sys.modules at import time ("module cache
# clearing for test isolation"). That partial invalidation split class
# identities between already-imported modules (e.g.
# `helios.trading.entry.processor` kept the old `SolUsdQuote`) and modules
# re-imported afterwards, breaking isinstance() checks in later tests
# (e.g. tests/trading/test_sol_trade_e2e.py). It has been removed; the shared
# module cache is left intact.

from helios.config import AppConfig
from helios.constants import (
    LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS,
    POSITION_COOLDOWN_MINUTES,
)
from helios.trading.engine import DecisionAndRiskEngine
from helios.trading.bankroll import BankrollManager
from helios.trading.live_buy_capital import (
    LiveBuyCapitalProvider,
    LiveBuyCapitalSnapshot,
)
from helios.database.trading import TradingDataAccess
from helios.database.exceptions import QueryError

# A sample prediction from the outbox - now includes conformal prediction set
SAMPLE_PREDICTION = {
    "pool_address": "pool_winner_1",
    "main_token_address": "main_token_1",
    "buy_probability": 0.85,
    "buy_prediction_set": [1],  # Conformal prediction: certain positive
    "entry_liquidity_usd": 12500.0,
    "quote_mint": "USDC",
    "ts_utc": datetime.now(timezone.utc),
}


@pytest.fixture
def mock_bankroll(mocker) -> MagicMock:
    """Mocks the BankrollManager."""
    mock = mocker.MagicMock(spec=BankrollManager)
    # Default to a healthy bankroll
    mock.get_available_capital = AsyncMock(return_value=Decimal("10000.0"))
    return mock


@pytest.fixture
def mock_trading_dal(mocker) -> MagicMock:
    """Mocks the TradingDataAccess."""
    mock = mocker.MagicMock(spec=TradingDataAccess)
    # Default to fresh liquidity data
    mock.get_latest_liquidity_with_timestamp = AsyncMock(
        return_value={
            "liquidity_usd": Decimal("50000.0"),
            "timestamp": datetime.now(timezone.utc),
        }
    )
    # Mock cooldown check
    mock.get_recent_positions_for_pool = AsyncMock(return_value=[])
    return mock


@pytest.fixture
def app_config(mocker) -> AppConfig:
    """Provides a test configuration."""
    config = mocker.MagicMock(spec=AppConfig)
    # Set all needed attributes
    config.MIN_RESERVE_CAPITAL_USD = Decimal("10.0")
    config.MIN_TRADE_SIZE_USD = Decimal("10.0")
    config.MAX_TRADE_SIZE_USD = Decimal("100.0")
    config.FIXED_TRADE_SIZE_USD = Decimal("0")
    config.RISK_PCT = Decimal("0.01")
    config.MIN_LIQ_USD = Decimal("1000.0")
    config.ENTRY_ELIGIBILITY_MIN_LIQUIDITY_USD = Decimal("5000.0")
    config.LIVE_BUY_CAPITAL_SOURCE = "ledger"
    config.FRONTIER_RUNTIME_FAMILY = "legacy_prediction_set"
    # New flag to optionally bypass freshness during validation
    config.SKIP_LIQUIDITY_FRESHNESS_CHECK = False
    return config


@pytest.fixture
def engine(
    mock_trading_dal: MagicMock, mock_bankroll: MagicMock, app_config: AppConfig
) -> DecisionAndRiskEngine:
    """Provides a configured DecisionAndRiskEngine instance."""
    return DecisionAndRiskEngine(
        db_handler=mock_trading_dal, bankroll_manager=mock_bankroll, config=app_config
    )


@pytest.mark.asyncio
async def test_should_buy_success_percentage_sizing(
    engine: DecisionAndRiskEngine, app_config: AppConfig, mocker
):
    """
    Tests the happy path for a BUY decision using percentage-based sizing.
    """
    # GIVEN: A high probability prediction with conformal certainty
    mocker.patch.object(app_config, "FIXED_TRADE_SIZE_USD", Decimal("0"))
    mocker.patch.object(app_config, "RISK_PCT", Decimal("0.01"))  # 1% risk

    # WHEN: The engine evaluates the prediction
    decision = await engine.should_buy(SAMPLE_PREDICTION)

    # THEN: It should approve the buy and calculate the correct size
    assert decision.should_buy is True
    assert decision.reason == "all_checks_passed"
    # Expected size: (10000 bankroll - 10 reserve) * 1% = 99.90
    assert decision.trade_size_usd == pytest.approx(Decimal("99.90"))


@pytest.mark.asyncio
async def test_should_buy_success_fixed_sizing(
    engine: DecisionAndRiskEngine, app_config: AppConfig, mocker
):
    """
    Tests the happy path for a BUY decision using fixed USD sizing.
    Feature: FEAT-102
    """
    # GIVEN: Fixed trade sizing is enabled in the config
    fixed_size = Decimal("25.0")
    mocker.patch.object(app_config, "FIXED_TRADE_SIZE_USD", fixed_size)

    # WHEN: The engine evaluates the prediction
    decision = await engine.should_buy(SAMPLE_PREDICTION)

    # THEN: It should approve the buy with the fixed trade size
    assert decision.should_buy is True
    assert decision.reason == "all_checks_passed"
    assert decision.trade_size_usd == fixed_size


@pytest.mark.asyncio
async def test_reject_prediction_set_empty(engine: DecisionAndRiskEngine):
    """
    Tests rejection when the runtime prediction set is empty.
    """
    # GIVEN: A prediction with empty conformal set
    prediction = SAMPLE_PREDICTION.copy()
    prediction["buy_prediction_set"] = []

    # WHEN: The engine evaluates the prediction
    decision = await engine.should_buy(prediction)

    # THEN: Should reject with prediction_set_reject reason
    assert decision.should_buy is False
    assert decision.reason == "prediction_set_reject"
    assert decision.trade_size_usd == Decimal(0)


@pytest.mark.asyncio
async def test_reject_prediction_set_negative_only(engine: DecisionAndRiskEngine):
    """
    Tests rejection when the runtime prediction set contains only 0.
    """
    # GIVEN: A prediction with only negative in conformal set
    prediction = SAMPLE_PREDICTION.copy()
    prediction["buy_prediction_set"] = [0]

    # WHEN: The engine evaluates the prediction
    decision = await engine.should_buy(prediction)

    # THEN: Should reject with prediction_set_reject reason
    assert decision.should_buy is False
    assert decision.reason == "prediction_set_reject"
    assert decision.trade_size_usd == Decimal(0)


@pytest.mark.asyncio
async def test_reject_prediction_set_ambiguous(engine: DecisionAndRiskEngine):
    """
    Tests rejection when the runtime prediction set is ambiguous {0,1}.
    """
    # GIVEN: A prediction with ambiguous conformal set
    prediction = SAMPLE_PREDICTION.copy()
    prediction["buy_prediction_set"] = [0, 1]

    # WHEN: The engine evaluates the prediction
    decision = await engine.should_buy(prediction)

    # THEN: Should reject with prediction_set_ambiguous reason
    assert decision.should_buy is False
    assert decision.reason == "prediction_set_ambiguous"
    assert decision.trade_size_usd == Decimal(0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "prediction_set",
    [
        [1, 1],
        [True],
        ["1"],
        (1,),
        [1, 0],
    ],
)
async def test_reject_malformed_positive_prediction_sets(
    engine: DecisionAndRiskEngine, prediction_set: object
) -> None:
    """Only exact raw singleton list `[1]` can pass the live BUY gate."""

    prediction = SAMPLE_PREDICTION.copy()
    prediction["buy_prediction_set"] = prediction_set

    decision = await engine.should_buy(prediction)

    assert decision.should_buy is False
    assert decision.reason == "prediction_set_ambiguous"
    assert decision.trade_size_usd == Decimal(0)


@pytest.mark.asyncio
async def test_low_buy_probability_does_not_block_confident_entry(
    engine: DecisionAndRiskEngine,
):
    """
    Low raw buy_probability remains observability-only once prediction-set and
    liquidity gates pass.
    """
    low_prob_prediction = SAMPLE_PREDICTION.copy()
    low_prob_prediction["buy_probability"] = 0.40

    decision = await engine.should_buy(low_prob_prediction)

    assert decision.should_buy is True
    assert decision.reason == "all_checks_passed"
    assert decision.trade_size_usd > 0


@pytest.mark.asyncio
async def test_missing_buy_probability_does_not_block_confident_entry(
    engine: DecisionAndRiskEngine,
):
    """
    Missing raw buy_probability should not reject an otherwise valid confident buy.
    """
    prediction = SAMPLE_PREDICTION.copy()
    prediction.pop("buy_probability", None)

    decision = await engine.should_buy(prediction)
    assert decision.should_buy is True
    assert decision.reason == "all_checks_passed"
    assert decision.trade_size_usd > 0


@pytest.mark.asyncio
async def test_buy_probability_equal_to_old_threshold_remains_allowed(
    engine: DecisionAndRiskEngine,
):
    """
    A raw probability of exactly 0.5 is still allowed, but not because of a gate.
    """
    prediction = SAMPLE_PREDICTION.copy()
    prediction["buy_probability"] = Decimal("0.50")

    decision = await engine.should_buy(prediction)
    assert decision.should_buy is True
    assert decision.reason == "all_checks_passed"
    assert decision.trade_size_usd > 0


@pytest.mark.asyncio
async def test_reject_entry_liquidity_below_floor(engine: DecisionAndRiskEngine):
    """Reject confident buys when frozen ex-ante entry liquidity is below the floor."""
    prediction = SAMPLE_PREDICTION.copy()
    prediction["entry_liquidity_usd"] = 4999.99

    decision = await engine.should_buy(prediction)

    assert decision.should_buy is False
    assert decision.reason == "entry_liquidity_below_floor"
    assert decision.trade_size_usd == Decimal(0)


@pytest.mark.asyncio
async def test_reject_missing_entry_liquidity_contract(engine: DecisionAndRiskEngine):
    """Fail closed when the live-entry liquidity contract field is missing."""
    prediction = SAMPLE_PREDICTION.copy()
    prediction.pop("entry_liquidity_usd", None)

    decision = await engine.should_buy(prediction)

    assert decision.should_buy is False
    assert decision.reason == "entry_liquidity_contract_missing"
    assert decision.trade_size_usd == Decimal(0)


@pytest.mark.asyncio
async def test_reject_missing_entry_liquidity_contract_metric_failure_does_not_abort(
    mock_trading_dal: MagicMock,
    mock_bankroll: MagicMock,
    app_config: AppConfig,
    caplog: pytest.LogCaptureFixture,
):
    """Metric emission failures on the missing-contract path remain best-effort."""
    metrics = MagicMock()
    metrics.increment_trade_skip = AsyncMock(side_effect=RuntimeError("metrics down"))

    engine = DecisionAndRiskEngine(
        db_handler=mock_trading_dal,
        bankroll_manager=mock_bankroll,
        config=app_config,
        metrics=metrics,
    )

    prediction = SAMPLE_PREDICTION.copy()
    prediction.pop("entry_liquidity_usd", None)

    caplog.set_level(logging.ERROR)
    decision = await engine.should_buy(prediction)

    assert decision.should_buy is False
    assert decision.reason == "entry_liquidity_contract_missing"
    metrics.increment_trade_skip.assert_awaited_once_with(
        side="BUY",
        quote="USDC",
        reason="entry_liquidity_contract_missing",
    )
    assert "Failed to record missing entry liquidity contract metric" in caplog.text


@pytest.mark.asyncio
async def test_reject_entry_liquidity_below_floor_records_metrics(
    mock_trading_dal: MagicMock,
    mock_bankroll: MagicMock,
    app_config: AppConfig,
):
    """Below-floor rejections should record the full low-liquidity metric cohort."""
    metrics = MagicMock()
    metrics.increment_low_liquidity_confident_buy_candidates = AsyncMock(
        return_value=None
    )
    metrics.increment_entry_liquidity_gate_skips = AsyncMock(return_value=None)
    metrics.increment_trade_skip = AsyncMock(return_value=None)

    engine = DecisionAndRiskEngine(
        db_handler=mock_trading_dal,
        bankroll_manager=mock_bankroll,
        config=app_config,
        metrics=metrics,
    )

    prediction = SAMPLE_PREDICTION.copy()
    prediction["entry_liquidity_usd"] = Decimal("4999.99")

    decision = await engine.should_buy(prediction)

    assert decision.should_buy is False
    assert decision.reason == "entry_liquidity_below_floor"
    metrics.increment_low_liquidity_confident_buy_candidates.assert_awaited_once()
    metrics.increment_entry_liquidity_gate_skips.assert_awaited_once()
    metrics.increment_trade_skip.assert_awaited_once_with(
        side="BUY",
        quote="USDC",
        reason="entry_liquidity_below_floor",
    )


@pytest.mark.asyncio
async def test_nonfinite_entry_liquidity_payload_fails_closed_as_contract_missing(
    engine: DecisionAndRiskEngine,
    mock_trading_dal: MagicMock,
) -> None:
    """Non-finite entry-liquidity payloads should be treated as invalid contract data."""
    prediction = SAMPLE_PREDICTION.copy()
    prediction["entry_liquidity_usd"] = "NaN"

    decision = await engine.should_buy(prediction)

    assert decision.should_buy is False
    assert decision.reason == "entry_liquidity_contract_missing"
    mock_trading_dal.get_latest_liquidity_with_timestamp.assert_not_awaited()


def test_nonfinite_entry_liquidity_floor_config_defaults_to_fallback(
    mock_trading_dal: MagicMock,
    mock_bankroll: MagicMock,
    app_config: AppConfig,
) -> None:
    """Non-finite config values should not become the active live-entry floor."""
    app_config.ENTRY_ELIGIBILITY_MIN_LIQUIDITY_USD = "NaN"

    engine = DecisionAndRiskEngine(
        db_handler=mock_trading_dal,
        bankroll_manager=mock_bankroll,
        config=app_config,
    )

    assert engine.entry_liquidity_floor_usd == Decimal("5000.0")


def test_nonfinite_entry_liquidity_floor_logger_failure_still_defaults_to_fallback(
    mock_trading_dal: MagicMock,
    mock_bankroll: MagicMock,
    app_config: AppConfig,
    mocker,
) -> None:
    """A warning-log failure must not block the fallback floor configuration."""
    app_config.ENTRY_ELIGIBILITY_MIN_LIQUIDITY_USD = "NaN"
    broken_logger = mocker.MagicMock()
    broken_logger.warning.side_effect = RuntimeError("log down")
    mocker.patch("helios.trading.engine.logging.getLogger", return_value=broken_logger)

    engine = DecisionAndRiskEngine(
        db_handler=mock_trading_dal,
        bankroll_manager=mock_bankroll,
        config=app_config,
    )

    assert engine.entry_liquidity_floor_usd == Decimal("5000.0")


@pytest.mark.asyncio
async def test_reject_insufficient_liquidity(
    engine: DecisionAndRiskEngine,
    mock_trading_dal: MagicMock,
    app_config: AppConfig,
    mocker,
):
    """
    Tests that a trade is rejected if the pool's liquidity is too low.
    """
    # GIVEN: The pool has liquidity below the minimum threshold
    mocker.patch.object(app_config, "MIN_LIQ_USD", Decimal("10000.0"))
    mock_trading_dal.get_latest_liquidity_with_timestamp = AsyncMock(
        return_value={
            "liquidity_usd": Decimal("5000.0"),
            "timestamp": datetime.now(timezone.utc),
        }
    )

    # WHEN: The engine evaluates the prediction
    decision = await engine.should_buy(SAMPLE_PREDICTION)

    # THEN: The decision should be to not buy and size 0
    assert decision.should_buy is False
    assert decision.reason == "insufficient_liquidity"
    assert decision.trade_size_usd == Decimal(0)


@pytest.mark.asyncio
async def test_reject_stale_liquidity_data(
    engine: DecisionAndRiskEngine, mock_trading_dal: MagicMock
):
    """
    Tests that a trade is rejected if the liquidity data is stale.
    Issue: HELIOS-057
    """
    # GIVEN: The liquidity data is older than the freshness threshold
    stale_timestamp = datetime.now(timezone.utc) - timedelta(
        seconds=LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS + 1
    )
    mock_trading_dal.get_latest_liquidity_with_timestamp = AsyncMock(
        return_value={"liquidity_usd": Decimal("50000.0"), "timestamp": stale_timestamp}
    )

    # WHEN: The engine evaluates the prediction
    decision = await engine.should_buy(SAMPLE_PREDICTION)

    # THEN: The decision should be to not buy and size 0
    assert decision.should_buy is False
    assert decision.reason == "stale_liquidity_data"
    assert decision.trade_size_usd == Decimal(0)


@pytest.mark.asyncio
async def test_reject_stale_liquidity_data_with_unix_timestamp(
    engine: DecisionAndRiskEngine, mock_trading_dal: MagicMock
):
    """Unix liquidity timestamps should also be evaluated for staleness."""
    stale_timestamp = (
        datetime.now(timezone.utc)
        - timedelta(seconds=LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS + 1)
    ).timestamp()
    mock_trading_dal.get_latest_liquidity_with_timestamp = AsyncMock(
        return_value={"liquidity_usd": Decimal("50000.0"), "timestamp": stale_timestamp}
    )

    decision = await engine.should_buy(SAMPLE_PREDICTION)

    assert decision.should_buy is False
    assert decision.reason == "stale_liquidity_data"
    assert decision.trade_size_usd == Decimal(0)


def test_frozen_t2_uses_three_minute_liquidity_freshness_window(
    mock_trading_dal: MagicMock,
    mock_bankroll: MagicMock,
    app_config: AppConfig,
) -> None:
    """Frozen T+2 BUY entry should tighten the liquidity freshness window to 180s."""
    app_config.FRONTIER_RUNTIME_FAMILY = "frozen_t2_binary"

    engine = DecisionAndRiskEngine(
        db_handler=mock_trading_dal,
        bankroll_manager=mock_bankroll,
        config=app_config,
    )

    assert engine._liquidity_freshness_threshold_seconds() == 180


def test_decision_funnel_uses_policy_liquidity_freshness_window(
    mock_trading_dal: MagicMock,
    mock_bankroll: MagicMock,
    app_config: AppConfig,
) -> None:
    """Decision funnel BUY entry uses the explicit runtime-family policy."""
    app_config.FRONTIER_RUNTIME_FAMILY = "decision_funnel_v1"

    engine = DecisionAndRiskEngine(
        db_handler=mock_trading_dal,
        bankroll_manager=mock_bankroll,
        config=app_config,
    )

    assert engine._liquidity_freshness_threshold_seconds() == 180


@pytest.mark.asyncio
async def test_reject_below_minimum_reserve(
    engine: DecisionAndRiskEngine,
    mock_bankroll: MagicMock,
    app_config: AppConfig,
    mocker,
):
    """
    Tests that a trade is rejected if the bankroll is at or below the minimum reserve.
    Feature: FEAT-102
    """
    # GIVEN: The available capital is equal to the minimum reserve
    mocker.patch.object(app_config, "MIN_RESERVE_CAPITAL_USD", Decimal("1000.0"))
    mock_bankroll.get_available_capital = AsyncMock(return_value=Decimal("1000.0"))

    # WHEN: The engine evaluates the prediction
    decision = await engine.should_buy(SAMPLE_PREDICTION)

    # THEN: The decision should be to not buy
    assert decision.should_buy is False
    assert decision.reason == "below_reserve_capital"


@pytest.mark.asyncio
async def test_size_trade_clamps_to_max(
    engine: DecisionAndRiskEngine,
    app_config: AppConfig,
    mock_bankroll: MagicMock,
    mocker,
):
    """
    Tests that the trade size is clamped to MAX_TRADE_SIZE_USD.
    """
    # GIVEN: A large bankroll that would result in a size > max
    mocker.patch.object(app_config, "FIXED_TRADE_SIZE_USD", Decimal("0"))
    mocker.patch.object(app_config, "RISK_PCT", Decimal("0.01"))
    mocker.patch.object(app_config, "MAX_TRADE_SIZE_USD", Decimal("100.0"))
    mock_bankroll.get_available_capital = AsyncMock(return_value=Decimal("20000.0"))

    # WHEN: The engine sizes the trade
    size = await engine.size_trade()

    # THEN: The size should be clamped to the max trade size
    assert size == app_config.MAX_TRADE_SIZE_USD


@pytest.mark.asyncio
async def test_size_trade_returns_zero_if_below_min(
    engine: DecisionAndRiskEngine,
    app_config: AppConfig,
    mock_bankroll: MagicMock,
    mocker,
):
    """
    Tests that trade size is 0 if the calculated amount is below the minimum.
    """
    # GIVEN: A small bankroll where the calculated size is less than the minimum
    mocker.patch.object(app_config, "FIXED_TRADE_SIZE_USD", Decimal("0"))
    mocker.patch.object(app_config, "RISK_PCT", Decimal("0.01"))
    mocker.patch.object(app_config, "MIN_TRADE_SIZE_USD", Decimal("10.0"))
    mock_bankroll.get_available_capital = AsyncMock(return_value=Decimal("500.0"))

    # WHEN: The engine sizes the trade
    size = await engine.size_trade()

    # THEN: The size should be zero, effectively preventing the trade
    assert size == Decimal("0")


@pytest.mark.asyncio
async def test_size_trade_caps_at_usable_capital(
    engine: DecisionAndRiskEngine,
    app_config: AppConfig,
    mock_bankroll: MagicMock,
    mocker,
):
    """
    Trade size must never exceed usable capital (available - reserve).
    """
    mocker.patch.object(app_config, "MIN_RESERVE_CAPITAL_USD", Decimal("1000"))
    mocker.patch.object(app_config, "FIXED_TRADE_SIZE_USD", Decimal("10000"))
    mocker.patch.object(app_config, "MAX_TRADE_SIZE_USD", Decimal("20000"))
    mock_bankroll.get_available_capital = AsyncMock(return_value=Decimal("5000"))

    size = await engine.size_trade()
    # Usable capital = 5000 - 1000 = 4000; this caps fixed size
    assert size == Decimal("4000")


class TestShouldBuyEdgeCases:
    """Test edge cases and error scenarios in should_buy decision logic."""

    @pytest.mark.asyncio
    async def test_should_buy_missing_pool_address_returns_data_integrity_error(
        self,
        engine: DecisionAndRiskEngine,
        mock_bankroll: MagicMock,
        mock_trading_dal: MagicMock,
    ):
        """Missing `pool_address` should reject before any external calls."""
        prediction = SAMPLE_PREDICTION.copy()
        prediction.pop("pool_address", None)

        decision = await engine.should_buy(prediction)

        assert decision.should_buy is False
        assert decision.reason == "data_integrity_error"
        assert decision.trade_size_usd == Decimal("0")
        mock_bankroll.get_available_capital.assert_not_awaited()
        mock_trading_dal.get_recent_positions_for_pool.assert_not_awaited()
        mock_trading_dal.get_latest_liquidity_with_timestamp.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_should_buy_missing_pool_address_logger_failure_returns_integrity_error(
        self,
        engine: DecisionAndRiskEngine,
        mock_bankroll: MagicMock,
        mock_trading_dal: MagicMock,
        mocker,
    ):
        """An error-log failure must not change the data-integrity rejection."""
        prediction = SAMPLE_PREDICTION.copy()
        prediction.pop("pool_address", None)
        mocker.patch.object(
            engine.logger, "error", side_effect=RuntimeError("log down")
        )

        decision = await engine.should_buy(prediction)

        assert decision.should_buy is False
        assert decision.reason == "data_integrity_error"
        assert decision.trade_size_usd == Decimal("0")
        mock_bankroll.get_available_capital.assert_not_awaited()
        mock_trading_dal.get_recent_positions_for_pool.assert_not_awaited()
        mock_trading_dal.get_latest_liquidity_with_timestamp.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_should_buy_insufficient_usable_capital(
        self,
        engine: DecisionAndRiskEngine,
        app_config: AppConfig,
        mock_bankroll: MagicMock,
        mocker,
    ):
        """Test rejection due to insufficient usable capital for minimum trade."""
        # GIVEN: Available capital that after reserve doesn't meet minimum trade size
        mocker.patch.object(app_config, "MIN_RESERVE_CAPITAL_USD", Decimal("1000.0"))
        mocker.patch.object(app_config, "MIN_TRADE_SIZE_USD", Decimal("100.0"))
        mock_bankroll.get_available_capital = AsyncMock(
            return_value=Decimal("1050.0")
        )  # Only $50 usable

        prediction = SAMPLE_PREDICTION.copy()

        # WHEN: Checking if should buy
        decision = await engine.should_buy(prediction)

        # THEN: Should reject due to insufficient bankroll
        assert decision.should_buy is False
        assert decision.reason == "insufficient_bankroll"
        assert decision.trade_size_usd == Decimal("0")

    @pytest.mark.asyncio
    async def test_should_buy_cooldown_active(
        self, engine: DecisionAndRiskEngine, mocker
    ):
        """Test rejection when pool is on cooldown."""
        # GIVEN: Pool is on cooldown
        mocker.patch.object(
            engine, "_is_cooldown_active", new_callable=AsyncMock, return_value=True
        )

        prediction = SAMPLE_PREDICTION.copy()

        # WHEN: Checking if should buy
        decision = await engine.should_buy(prediction)

        # THEN: Should reject due to cooldown
        assert decision.should_buy is False
        assert decision.reason == "on_cooldown"
        assert decision.trade_size_usd == Decimal("0")

    @pytest.mark.asyncio
    async def test_should_buy_no_liquidity_data(
        self, engine: DecisionAndRiskEngine, mock_trading_dal: MagicMock
    ):
        """Test rejection when no liquidity data available."""
        # GIVEN: No liquidity data available
        mock_trading_dal.get_latest_liquidity_with_timestamp = AsyncMock(
            return_value=None
        )

        prediction = SAMPLE_PREDICTION.copy()

        # WHEN: Checking if should buy
        decision = await engine.should_buy(prediction)

        # THEN: Should reject due to no liquidity data
        assert decision.should_buy is False
        assert decision.reason == "no_liquidity_data"
        assert decision.trade_size_usd == Decimal("0")

    @pytest.mark.asyncio
    async def test_should_buy_rejects_unrecognized_liquidity_timestamp_type(
        self, engine: DecisionAndRiskEngine, mock_trading_dal: MagicMock
    ):
        """Unrecognized liquidity timestamps should be treated as stale."""
        mock_trading_dal.get_latest_liquidity_with_timestamp = AsyncMock(
            return_value={
                "liquidity_usd": Decimal("50000.0"),
                "timestamp": "2024-01-01",
            }
        )

        decision = await engine.should_buy(SAMPLE_PREDICTION)

        assert decision.should_buy is False
        assert decision.reason == "stale_liquidity_data"
        assert decision.trade_size_usd == Decimal("0")

    @pytest.mark.asyncio
    async def test_should_buy_allows_stale_liquidity_when_skip_freshness_check(
        self,
        engine: DecisionAndRiskEngine,
        mock_trading_dal: MagicMock,
        app_config: AppConfig,
        mocker,
    ):
        """Validation mode can bypass freshness checks for stale liquidity."""
        mocker.patch.object(app_config, "SKIP_LIQUIDITY_FRESHNESS_CHECK", True)
        mocker.patch.object(app_config, "FIXED_TRADE_SIZE_USD", Decimal("25.0"))

        stale_timestamp = datetime.now(timezone.utc) - timedelta(
            seconds=LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS + 1
        )
        mock_trading_dal.get_latest_liquidity_with_timestamp = AsyncMock(
            return_value={
                "liquidity_usd": Decimal("50000.0"),
                "timestamp": stale_timestamp,
            }
        )

        decision = await engine.should_buy(SAMPLE_PREDICTION)

        assert decision.should_buy is True
        assert decision.reason == "all_checks_passed"
        assert decision.trade_size_usd == Decimal("25.0")

    @pytest.mark.asyncio
    async def test_should_buy_liquidity_check_query_error(
        self, engine: DecisionAndRiskEngine, mock_trading_dal: MagicMock
    ):
        """Test rejection when liquidity check raises QueryError."""
        # GIVEN: Liquidity check raises QueryError
        mock_trading_dal.get_latest_liquidity_with_timestamp = AsyncMock(
            side_effect=QueryError("Database error")
        )

        prediction = SAMPLE_PREDICTION.copy()

        # WHEN: Checking if should buy
        decision = await engine.should_buy(prediction)

        # THEN: Should reject due to liquidity check error
        assert decision.should_buy is False
        assert decision.reason == "liquidity_check_error"
        assert decision.trade_size_usd == Decimal("0")

    @pytest.mark.asyncio
    async def test_should_buy_size_trade_below_minimum(
        self, engine: DecisionAndRiskEngine, app_config: AppConfig, mocker
    ):
        """Test rejection when size_trade returns value below minimum."""
        # GIVEN: size_trade returns a value below minimum (bug scenario)
        mocker.patch.object(app_config, "MIN_TRADE_SIZE_USD", Decimal("100.0"))
        mocker.patch.object(
            engine, "size_trade", new_callable=AsyncMock, return_value=Decimal("50.0")
        )

        prediction = SAMPLE_PREDICTION.copy()

        # WHEN: Checking if should buy
        decision = await engine.should_buy(prediction)

        # THEN: Should reject due to sizing error
        assert decision.should_buy is False
        assert decision.reason == "sizing_error"
        assert decision.trade_size_usd == Decimal("0")

    @pytest.mark.asyncio
    async def test_missing_conformal_set_defaults_to_empty(
        self, engine: DecisionAndRiskEngine
    ):
        """Test that missing buy_prediction_set is treated as empty set."""
        # GIVEN: Prediction without buy_prediction_set
        prediction = {
            "pool_address": "test_pool",
            "buy_probability": 0.9,
            # No buy_prediction_set
        }

        # WHEN: Checking if should buy
        decision = await engine.should_buy(prediction)

        # THEN: Should reject with prediction_set_reject (empty set)
        assert decision.should_buy is False
        assert decision.reason == "prediction_set_reject"


class TestSizeTradeEdgeCases:
    """Test edge cases in trade sizing logic."""

    @pytest.mark.asyncio
    async def test_size_trade_usable_capital_below_minimum(
        self,
        engine: DecisionAndRiskEngine,
        app_config: AppConfig,
        mock_bankroll: MagicMock,
        mocker,
    ):
        """Test size_trade returns 0 when usable capital is below minimum trade size."""
        # GIVEN: Usable capital below minimum trade size
        mocker.patch.object(app_config, "MIN_RESERVE_CAPITAL_USD", Decimal("1000.0"))
        mocker.patch.object(app_config, "MIN_TRADE_SIZE_USD", Decimal("100.0"))
        mock_bankroll.get_available_capital = AsyncMock(
            return_value=Decimal("1050.0")
        )  # Only $50 usable

        # WHEN: Sizing trade
        size = await engine.size_trade()

        # THEN: Should return 0
        assert size == Decimal("0")

    @pytest.mark.asyncio
    async def test_size_trade_respects_reserve(
        self,
        engine: DecisionAndRiskEngine,
        app_config: AppConfig,
        mock_bankroll: MagicMock,
        mocker,
    ):
        """Test that sizing properly accounts for reserve capital."""
        # GIVEN: Specific capital and reserve settings
        mocker.patch.object(app_config, "MIN_RESERVE_CAPITAL_USD", Decimal("100.0"))
        mocker.patch.object(app_config, "RISK_PCT", Decimal("0.10"))  # 10%
        mocker.patch.object(app_config, "FIXED_TRADE_SIZE_USD", Decimal("0"))
        mock_bankroll.get_available_capital = AsyncMock(return_value=Decimal("1100.0"))

        # WHEN: Sizing trade
        size = await engine.size_trade()

        # THEN: Should be 10% of usable capital (1100 - 100 = 1000 * 0.10 = 100)
        assert size == Decimal("100.0")


class TestCooldownLogic:
    """Test cooldown checking logic."""

    @pytest.mark.asyncio
    async def test_is_cooldown_active_no_recent_positions(
        self, engine: DecisionAndRiskEngine, mock_trading_dal: MagicMock
    ):
        """Test cooldown check when no recent positions exist."""
        # GIVEN: No recent positions for the pool
        mock_trading_dal.get_recent_positions_for_pool = AsyncMock(return_value=[])

        # WHEN: Checking cooldown
        is_active = await engine._is_cooldown_active("test_pool")

        # THEN: Should not be on cooldown
        assert is_active is False

    @pytest.mark.asyncio
    async def test_is_cooldown_active_with_recent_position(
        self, engine: DecisionAndRiskEngine, mock_trading_dal: MagicMock
    ):
        """Test cooldown check with recent position within cooldown period."""
        recent_time = datetime.now(timezone.utc) - timedelta(minutes=1)
        mock_trading_dal.get_recent_positions_for_pool = AsyncMock(
            return_value=[
                {
                    "id": 1,
                    "pool_address": "test_pool",
                    "opened_ts": recent_time,
                    "status": "SOLD",
                }
            ]
        )

        # WHEN: Checking cooldown
        is_active = await engine._is_cooldown_active("test_pool")

        # THEN: Should be on cooldown
        assert is_active is True

    @pytest.mark.asyncio
    async def test_is_cooldown_active_with_old_position(
        self, engine: DecisionAndRiskEngine, mock_trading_dal: MagicMock
    ):
        """Test cooldown check with old position outside cooldown period."""
        old_time = datetime.now(timezone.utc) - timedelta(
            minutes=POSITION_COOLDOWN_MINUTES + 1
        )
        mock_trading_dal.get_recent_positions_for_pool = AsyncMock(
            return_value=[
                {
                    "id": 1,
                    "pool_address": "test_pool",
                    "opened_ts": old_time,
                    "status": "SOLD",
                }
            ]
        )

        # WHEN: Checking cooldown
        is_active = await engine._is_cooldown_active("test_pool")

        # THEN: Should not be on cooldown
        assert is_active is False

    @pytest.mark.asyncio
    async def test_is_cooldown_active_skips_positions_missing_opened_ts(
        self, engine: DecisionAndRiskEngine, mock_trading_dal: MagicMock
    ):
        """Positions without `opened_ts` should be ignored."""
        mock_trading_dal.get_recent_positions_for_pool = AsyncMock(
            return_value=[{"id": 1, "pool_address": "test_pool", "opened_ts": None}]
        )

        is_active = await engine._is_cooldown_active("test_pool")

        assert is_active is False

    @pytest.mark.asyncio
    async def test_is_cooldown_active_accepts_unix_timestamp_opened_ts(
        self, engine: DecisionAndRiskEngine, mock_trading_dal: MagicMock
    ):
        """Unix timestamps should be normalized to UTC datetimes."""
        opened_ts = (datetime.now(timezone.utc) - timedelta(minutes=1)).timestamp()
        mock_trading_dal.get_recent_positions_for_pool = AsyncMock(
            return_value=[
                {"id": 1, "pool_address": "test_pool", "opened_ts": opened_ts}
            ]
        )

        is_active = await engine._is_cooldown_active("test_pool")

        assert is_active is True

    @pytest.mark.asyncio
    async def test_is_cooldown_active_normalizes_naive_datetime_opened_ts(
        self, engine: DecisionAndRiskEngine, mock_trading_dal: MagicMock
    ):
        """Naive datetimes should be treated as UTC for cooldown math."""
        opened_ts = (datetime.now(timezone.utc) - timedelta(minutes=1)).replace(
            tzinfo=None
        )
        mock_trading_dal.get_recent_positions_for_pool = AsyncMock(
            return_value=[
                {"id": 1, "pool_address": "test_pool", "opened_ts": opened_ts}
            ]
        )

        is_active = await engine._is_cooldown_active("test_pool")

        assert is_active is True

    @pytest.mark.asyncio
    async def test_is_cooldown_active_skips_unrecognized_opened_ts_type(
        self, engine: DecisionAndRiskEngine, mock_trading_dal: MagicMock, caplog
    ):
        """Unrecognized opened_ts types should be logged and ignored."""
        mock_trading_dal.get_recent_positions_for_pool = AsyncMock(
            return_value=[
                {"id": 1, "pool_address": "test_pool", "opened_ts": "2024-01-01"}
            ]
        )

        caplog.set_level(logging.WARNING)
        is_active = await engine._is_cooldown_active("test_pool")

        assert is_active is False
        assert "Unrecognized opened_ts type" in caplog.text

    @pytest.mark.asyncio
    async def test_is_cooldown_active_returns_false_on_db_error(
        self, engine: DecisionAndRiskEngine, mock_trading_dal: MagicMock, caplog
    ):
        """Cooldown check failures should not block trades."""
        mock_trading_dal.get_recent_positions_for_pool = AsyncMock(
            side_effect=Exception("DB down")
        )

        caplog.set_level(logging.WARNING)
        is_active = await engine._is_cooldown_active("test_pool")

        assert is_active is False
        assert "COOLDOWN CHECK FAILED" in caplog.text


# Tests for threshold boundaries
class TestThresholdBoundaries:
    @pytest.mark.asyncio
    async def test_should_buy_allows_when_usable_equals_min_trade(
        self,
        engine: DecisionAndRiskEngine,
        app_config: AppConfig,
        mock_bankroll: MagicMock,
        mocker,
    ):
        """Equality at the MIN_TRADE_SIZE_USD boundary should still allow a trade.
        Kills: ReplaceComparisonOperator_Lt_LtE mutations.
        """
        # Arrange: usable_capital = available - reserve = 190 - 100 = 90 == MIN_TRADE_SIZE_USD
        mocker.patch.object(app_config, "MIN_RESERVE_CAPITAL_USD", Decimal("100"))
        mocker.patch.object(app_config, "MIN_TRADE_SIZE_USD", Decimal("90"))
        mocker.patch.object(app_config, "FIXED_TRADE_SIZE_USD", Decimal("90"))
        mock_bankroll.get_available_capital = AsyncMock(return_value=Decimal("190"))

        prediction = SAMPLE_PREDICTION.copy()
        decision = await engine.should_buy(prediction)
        assert decision.should_buy is True
        assert decision.reason == "all_checks_passed"
        assert decision.trade_size_usd == Decimal("90")

    @pytest.mark.asyncio
    async def test_should_buy_allows_when_liquidity_equals_threshold(
        self,
        engine: DecisionAndRiskEngine,
        mock_trading_dal: MagicMock,
        app_config: AppConfig,
        mocker,
    ):
        """Equality at the MIN_LIQ_USD boundary should still allow a trade.
        Kills: ReplaceComparisonOperator_Lt_LtE mutations.
        """
        mocker.patch.object(app_config, "MIN_LIQ_USD", Decimal("1000"))
        # Fresh liquidity exactly at the threshold
        mock_trading_dal.get_latest_liquidity_with_timestamp = AsyncMock(
            return_value={
                "liquidity_usd": Decimal("1000"),
                "timestamp": datetime.now(timezone.utc),
            }
        )
        mocker.patch.object(app_config, "MIN_TRADE_SIZE_USD", Decimal("50"))
        mocker.patch.object(app_config, "FIXED_TRADE_SIZE_USD", Decimal("75"))

        prediction = SAMPLE_PREDICTION.copy()
        decision = await engine.should_buy(prediction)
        assert decision.should_buy is True
        assert decision.reason == "all_checks_passed"
        assert decision.trade_size_usd == Decimal("75")


class TestLoggingSemantics:
    @pytest.mark.asyncio
    async def test_cooldown_failure_logger_failure_still_allows_trade(
        self,
        engine: DecisionAndRiskEngine,
        mock_trading_dal: MagicMock,
        mocker,
    ):
        """Cooldown warning logs are best-effort and must not block evaluation."""
        mock_trading_dal.get_recent_positions_for_pool.side_effect = RuntimeError(
            "db down"
        )
        mocker.patch.object(
            engine.logger, "warning", side_effect=RuntimeError("log down")
        )

        active = await engine._is_cooldown_active("pool_X")

        assert active is False

    @pytest.mark.asyncio
    async def test_size_trade_logs_percentage_factor_correctly(
        self,
        engine: DecisionAndRiskEngine,
        app_config: AppConfig,
        mock_bankroll: MagicMock,
        mocker,
        caplog,
    ):
        """The percentage string in the debug log must be RISK_PCT * 100 (not +100).
        Kills: ReplaceBinaryOperator_Mul_Add mutations.
        """
        mocker.patch.object(app_config, "FIXED_TRADE_SIZE_USD", Decimal("0"))
        mocker.patch.object(app_config, "RISK_PCT", Decimal("0.01"))  # 1%
        mock_bankroll.get_available_capital = AsyncMock(return_value=Decimal("10000"))
        caplog.set_level(logging.DEBUG)
        _ = await engine.size_trade()
        assert any(
            "Using percentage-based sizing: 1.0%" in rec.getMessage()
            for rec in caplog.records
        ), "Expected '1.0%' in size_trade debug log, but it was not found."

    @pytest.mark.asyncio
    async def test_fixed_zero_uses_percentage_mode(
        self,
        engine: DecisionAndRiskEngine,
        app_config: AppConfig,
        mock_bankroll: MagicMock,
        mocker,
        caplog,
    ):
        """FIXED=0 should fall back to percentage sizing with a positive size."""
        mocker.patch.object(app_config, "MIN_RESERVE_CAPITAL_USD", Decimal("0"))
        mocker.patch.object(app_config, "FIXED_TRADE_SIZE_USD", Decimal("0"))
        mocker.patch.object(app_config, "RISK_PCT", Decimal("0.10"))
        mock_bankroll.get_available_capital = AsyncMock(return_value=Decimal("1000"))

        caplog.set_level(logging.DEBUG)
        size = await engine.size_trade()

        assert size == Decimal("100")
        assert any(
            "Using percentage-based sizing" in rec.getMessage()
            for rec in caplog.records
        )

    @pytest.mark.asyncio
    async def test_fixed_negative_falls_back_to_percentage(
        self,
        engine: DecisionAndRiskEngine,
        app_config: AppConfig,
        mock_bankroll: MagicMock,
        mocker,
        caplog,
    ):
        """Negative FIXED trade size must be ignored in favor of percentage sizing."""
        mocker.patch.object(app_config, "MIN_RESERVE_CAPITAL_USD", Decimal("0"))
        mocker.patch.object(app_config, "FIXED_TRADE_SIZE_USD", Decimal("-25"))
        mocker.patch.object(app_config, "RISK_PCT", Decimal("0.10"))
        mock_bankroll.get_available_capital = AsyncMock(return_value=Decimal("1000"))

        caplog.set_level(logging.DEBUG)
        size = await engine.size_trade()

        assert size == Decimal("100")
        assert any(
            "Using percentage-based sizing" in rec.getMessage()
            for rec in caplog.records
        )

    @pytest.mark.asyncio
    async def test_cooldown_log_shows_future_until_timestamp(
        self, engine: DecisionAndRiskEngine, mock_trading_dal: MagicMock, caplog
    ):
        """The cooldown log must show 'opened_ts + cooldown', i.e., a future timestamp.
        Kills: ReplaceBinaryOperator_Add_Sub mutations.
        """
        opened_ts = datetime.now(timezone.utc) - timedelta(minutes=5)
        mock_trading_dal.get_recent_positions_for_pool = AsyncMock(
            return_value=[
                {
                    "id": 1,
                    "pool_address": "pool_X",
                    "opened_ts": opened_ts,
                    "status": "SOLD",
                }
            ]
        )
        caplog.set_level(logging.DEBUG)
        active = await engine._is_cooldown_active("pool_X")
        assert active is True
        msgs = [
            rec.getMessage()
            for rec in caplog.records
            if "on cooldown until" in rec.getMessage()
        ]
        assert msgs, "Expected a cooldown 'until' debug message to be logged."
        last = msgs[-1]
        until_str = last.split("until ", 1)[1]
        until_dt = datetime.fromisoformat(until_str)
        expected_dt = opened_ts + timedelta(minutes=POSITION_COOLDOWN_MINUTES)
        assert until_dt > opened_ts
        assert abs((until_dt - expected_dt).total_seconds()) < 2.0


class TestWalletReconciledSizing:
    @pytest.mark.asyncio
    async def test_should_buy_wallet_reconciled_uses_deployable_capital(
        self,
        mock_trading_dal: MagicMock,
        mock_bankroll: MagicMock,
        app_config: AppConfig,
        mocker,
    ) -> None:
        """Wallet-reconciled mode sizes from deployable capital instead of ledger bankroll."""
        app_config.LIVE_BUY_CAPITAL_SOURCE = "wallet_reconciled"
        mock_bankroll.get_available_capital = AsyncMock(return_value=Decimal("10.0"))
        provider = create_autospec(LiveBuyCapitalProvider, instance=True, spec_set=True)
        provider.get_wallet_reconciled_snapshot = AsyncMock(
            return_value=LiveBuyCapitalSnapshot(
                capital_source="wallet_reconciled",
                ledger_bankroll_usd=Decimal("10.0"),
                wallet_spendable_capital_usd=Decimal("500.0"),
                unbacked_pending_reservations_total_usd=Decimal("25.0"),
                reserve_policy_usd=Decimal("10.0"),
                deployable_capital_usd=Decimal("465.0"),
                is_degraded=False,
                degraded_reason=None,
            )
        )
        mocker.patch.object(app_config, "FIXED_TRADE_SIZE_USD", Decimal("0"))
        mocker.patch.object(app_config, "RISK_PCT", Decimal("0.10"))
        engine = DecisionAndRiskEngine(
            db_handler=mock_trading_dal,
            bankroll_manager=mock_bankroll,
            config=app_config,
            live_buy_capital_provider=provider,
        )

        decision = await engine.should_buy(SAMPLE_PREDICTION)

        assert decision.should_buy is True
        assert decision.trade_size_usd == Decimal("46.5")
        provider.get_wallet_reconciled_snapshot.assert_awaited_once()
        mock_bankroll.get_available_capital.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_should_buy_wallet_reconciled_rejects_degraded_snapshot(
        self,
        mock_trading_dal: MagicMock,
        mock_bankroll: MagicMock,
        app_config: AppConfig,
    ) -> None:
        """Wallet-reconciled mode fails closed when the capital snapshot is degraded."""
        app_config.LIVE_BUY_CAPITAL_SOURCE = "wallet_reconciled"
        provider = create_autospec(LiveBuyCapitalProvider, instance=True, spec_set=True)
        provider.get_wallet_reconciled_snapshot = AsyncMock(
            return_value=LiveBuyCapitalSnapshot(
                capital_source="wallet_reconciled",
                ledger_bankroll_usd=Decimal("200.0"),
                wallet_spendable_capital_usd=None,
                unbacked_pending_reservations_total_usd=Decimal("0"),
                reserve_policy_usd=Decimal("10.0"),
                deployable_capital_usd=None,
                is_degraded=True,
                degraded_reason="wallet_spendable_capital_unavailable",
            )
        )
        engine = DecisionAndRiskEngine(
            db_handler=mock_trading_dal,
            bankroll_manager=mock_bankroll,
            config=app_config,
            live_buy_capital_provider=provider,
        )

        decision = await engine.should_buy(SAMPLE_PREDICTION)

        assert decision.should_buy is False
        assert decision.reason == "capital_snapshot_unavailable"

    @pytest.mark.asyncio
    async def test_size_trade_wallet_reconciled_snapshot_argument_is_reused(
        self,
        mock_trading_dal: MagicMock,
        mock_bankroll: MagicMock,
        app_config: AppConfig,
        mocker,
    ) -> None:
        """Direct sizing with a snapshot uses the passed deployable capital."""
        app_config.LIVE_BUY_CAPITAL_SOURCE = "wallet_reconciled"
        mocker.patch.object(app_config, "FIXED_TRADE_SIZE_USD", Decimal("0"))
        mocker.patch.object(app_config, "RISK_PCT", Decimal("0.20"))
        engine = DecisionAndRiskEngine(
            db_handler=mock_trading_dal,
            bankroll_manager=mock_bankroll,
            config=app_config,
        )
        snapshot = LiveBuyCapitalSnapshot(
            capital_source="wallet_reconciled",
            ledger_bankroll_usd=Decimal("100.0"),
            wallet_spendable_capital_usd=Decimal("200.0"),
            unbacked_pending_reservations_total_usd=Decimal("20.0"),
            reserve_policy_usd=Decimal("10.0"),
            deployable_capital_usd=Decimal("170.0"),
            is_degraded=False,
            degraded_reason=None,
        )

        size = await engine.size_trade(snapshot)

        assert size == Decimal("34.0")
        mock_bankroll.get_available_capital.assert_not_awaited()
