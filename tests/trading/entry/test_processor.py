"""Unit tests for `helios.trading.entry.processor.EntryProcessor`."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, create_autospec

import pytest
from solders.pubkey import Pubkey
from solana.rpc.async_api import AsyncClient

from helios.config import AppConfig
from helios.constants import (
    USDC_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    WSOL_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.database.core import DbCore
from helios.database.trading import TradingDataAccess
from helios.trading.bankroll import BankrollManager
from helios.trading.common.execution_handler import TradeExecutionHandler
from helios.trading.engine import BuyDecision, DecisionAndRiskEngine
from helios.trading.entry.processor import EntryProcessor
from helios.trading.entry.screening import TradeScreener
from helios.trading.executor import (
    DustTradeError,
    PermanentProgramError,
    TransactionConfirmationTimeoutError,
    TransactionFailedError,
)
from helios.trading.metrics import TradingMetricsManager
from helios.trading.price_oracle import SolUsdQuote
from helios.trading.result_types import (
    ReservationCreated,
    ReservationRejected,
    ReservationRollbackFailed,
    ReservationRolledBack,
)
from helios.trading.wallet import WalletBalanceCache
from helios.trading.wallet import (
    FreshSolBalanceUnavailableError,
    FreshWalletBalancesUnavailableError,
    WalletBalanceSnapshot,
)


@dataclass(frozen=True)
class Harness:
    processor: EntryProcessor
    config: AppConfig
    db_core: DbCore
    db: TradingDataAccess
    engine: DecisionAndRiskEngine
    bankroll: BankrollManager
    screener: TradeScreener
    execution_handler: TradeExecutionHandler
    metrics: TradingMetricsManager
    wallet_cache: WalletBalanceCache
    price_oracle: Any


def _async_cm(session: Any) -> MagicMock:
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=None)
    return cm


def _balance_resp(lamports: int) -> SimpleNamespace:
    return SimpleNamespace(value=lamports)


def _token_balance_resp(lamports: int) -> SimpleNamespace:
    return SimpleNamespace(value=SimpleNamespace(amount=str(lamports)))


def _sol_quote(
    *,
    price: Decimal = Decimal("50.0"),
    age_seconds: float = 0.0,
) -> SolUsdQuote:
    timestamp = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    return SolUsdQuote(
        price=price,
        timestamp=timestamp,
        confidence="HIGH",
        pools_used=("P1", "P2"),
        source="db_committee_snapshots",
        source_age_seconds=age_seconds,
        cache_age_seconds=0.0,
    )


@pytest.fixture
def harness(mocker, mock_app_config: AppConfig) -> Harness:
    """Build an EntryProcessor with autospecced dependencies and patched DAL."""
    mock_app_config.TRADING_DRY_RUN = False
    mock_app_config.ENABLE_SOL_INPUT = True
    mock_app_config.ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS,)
    mock_app_config.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD = Decimal("0")
    mock_app_config.SOL_TRADE_PRICE_MAX_AGE_SECONDS = 300
    mock_app_config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000

    db_core = create_autospec(DbCore, instance=True, spec_set=True)
    session = MagicMock()
    db_core.transaction_session.return_value = _async_cm(session)

    db = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    db.create_execution_intent = AsyncMock(return_value=None)
    db.get_unreconciled_rail_locks = AsyncMock(
        return_value={USDC_MINT_ADDRESS: Decimal("0")}
    )
    db.has_unreconciled_maintenance_lock = AsyncMock(return_value=False)
    db.update_pending_tx_sig = AsyncMock(return_value=None)
    db.update_intent_tx_signature = AsyncMock(return_value=None)
    db.update_intent_executed = AsyncMock(return_value=None)
    db.update_intent_failed = AsyncMock(return_value=None)
    mocker.patch("helios.trading.entry.processor.TradingDataAccess", return_value=db)

    engine = create_autospec(DecisionAndRiskEngine, instance=True, spec_set=True)
    engine.should_buy = AsyncMock(
        return_value=BuyDecision(
            should_buy=True, reason="approved", trade_size_usd=Decimal("100.00")
        )
    )

    bankroll = create_autospec(BankrollManager, instance=True, spec_set=True)
    bankroll.reserve_capital_atomic = AsyncMock(
        return_value=ReservationCreated(
            reservation_id=1,
            amount_usd=Decimal("100.00"),
        )
    )
    bankroll.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=1)
    )

    screener = create_autospec(TradeScreener, instance=True, spec_set=True)
    screener.check_token_security = AsyncMock(
        return_value=(True, None, {"status": "ok"})
    )

    execution_handler = create_autospec(
        TradeExecutionHandler, instance=True, spec_set=True
    )
    execution_handler.execute_buy = AsyncMock(return_value={"tx_sig": "tx_sig_1"})
    execution_handler.execute_sol_buy = AsyncMock(
        return_value={"tx_sig": "sol_tx_sig_1"}
    )

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_sniffer_blocked = AsyncMock(return_value=None)
    metrics.increment_executor_errors = AsyncMock(return_value=None)
    metrics.increment_critical_errors = AsyncMock(return_value=None)
    metrics.increment_trade_skip = AsyncMock(return_value=None)
    metrics.increment_wallet_capital_mismatch_skip = AsyncMock(return_value=None)
    metrics.increment_reservation_revalidation_reject = AsyncMock(return_value=None)

    wallet_cache = create_autospec(WalletBalanceCache, instance=True, spec_set=True)
    wallet_cache.get_sol_balance = AsyncMock(return_value=10_000_000_000)
    wallet_cache.get_fresh_sol_balance = AsyncMock(return_value=10_000_000_000)
    wallet_cache.get_fresh_balances = AsyncMock(
        return_value=WalletBalanceSnapshot(
            sol_lamports=10_000_000_000,
            stable_balances_lamports={USDC_MINT_ADDRESS: 10_000_000_000},
        )
    )
    wallet_cache.invalidate = MagicMock()

    price_oracle = MagicMock()
    price_oracle.get_best_effort_sol_usd_quote = AsyncMock(return_value=_sol_quote())
    price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.0"))

    processor = EntryProcessor(
        config=mock_app_config,
        db_core=db_core,
        engine=engine,
        bankroll=bankroll,
        screener=screener,
        execution_handler=execution_handler,
        metrics=metrics,
        wallet_cache=wallet_cache,
        price_oracle=price_oracle,
    )

    return Harness(
        processor=processor,
        config=mock_app_config,
        db_core=db_core,
        db=db,
        engine=engine,
        bankroll=bankroll,
        screener=screener,
        execution_handler=execution_handler,
        metrics=metrics,
        wallet_cache=wallet_cache,
        price_oracle=price_oracle,
    )


@pytest.fixture
def prediction(sample_prediction_data: dict[str, Any]) -> dict[str, Any]:
    """A BUY prediction shape compatible with EntryProcessor."""
    return {
        **sample_prediction_data,
        "pool_address": sample_prediction_data["pool_address"],
        "main_token_address": sample_prediction_data["main_token_address"],
        "quote_mint": USDC_MINT_ADDRESS,
        "program_id": "program_1",
    }


class TestInitializeResult:
    def test_initialize_result_requires_pool_address(self, harness: Harness) -> None:
        """Enforces prediction data integrity for pool_address."""
        with pytest.raises(ValueError, match="pool_address"):
            harness.processor._initialize_result(
                {"main_token_address": "x"}, worker_id="w"
            )


class TestHelpers:
    def test_is_sol_mint_accepts_wsol_aliases(self, harness: Harness) -> None:
        """Treats WSOL mint and address constants as SOL for quoting."""
        assert harness.processor._is_sol_mint(WSOL_MINT_ADDRESS) is True
        assert harness.processor._is_sol_mint(WSOL_ADDRESS) is True
        assert harness.processor._is_sol_mint("not_sol") is False


class TestGetCurrentSettlementMint:
    """Cover `_get_current_settlement_mint` fail-closed behavior."""

    def test_returns_sol_when_sol_quoted_and_enabled(self, harness: Harness) -> None:
        """WSOL-quoted predictions resolve to WSOL when SOL input is enabled."""
        harness.config.ENABLE_SOL_INPUT = True
        prediction = {"quote_mint": WSOL_MINT_ADDRESS}
        assert (
            harness.processor._get_current_settlement_mint(prediction)
            == WSOL_MINT_ADDRESS
        )

    def test_returns_quote_mint_when_enabled_stable(self, harness: Harness) -> None:
        """Enabled stable quote_mints resolve to themselves."""
        harness.config.ENABLED_STABLE_SETTLEMENT_MINTS = (
            USDC_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
        )
        prediction = {"quote_mint": USD1_MINT_ADDRESS}
        assert (
            harness.processor._get_current_settlement_mint(prediction)
            == USD1_MINT_ADDRESS
        )

    def test_returns_none_for_none_quote_mint(self, harness: Harness) -> None:
        """Missing quote_mint must not silently default to USDC."""
        prediction: dict[str, Any] = {"quote_mint": None}
        assert harness.processor._get_current_settlement_mint(prediction) is None

    def test_returns_none_for_unknown_quote_mint(self, harness: Harness) -> None:
        """Unrecognized quote_mints must fail closed."""
        prediction = {"quote_mint": "RandomUnknownMintAddress111111111111111"}
        assert harness.processor._get_current_settlement_mint(prediction) is None

    def test_returns_none_for_known_but_not_enabled_stable(
        self, harness: Harness
    ) -> None:
        """Known stable rails that are disabled must not silently normalize to USDC."""
        harness.config.ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS,)
        prediction = {"quote_mint": USD1_MINT_ADDRESS}
        assert harness.processor._get_current_settlement_mint(prediction) is None


class TestHasRealTxSignature:
    """Boundary tests for _has_real_tx_signature() placeholder detection.

    Targets triage survivors around processor.py:183-185.
    """

    @pytest.mark.parametrize(
        "tx_sig, expected",
        [
            pytest.param("", False, id="empty_string"),
            pytest.param("unknown", False, id="unknown_literal"),
            pytest.param("pending_abc123", False, id="pending_prefix"),
            pytest.param("pending_", False, id="pending_prefix_bare"),
            pytest.param(None, False, id="none"),
            pytest.param(123, False, id="integer"),
            pytest.param(
                "5xPz7KLNbcqVfeXQbJJfqbAZkLmZo9HXYD3boMxVjqQfKRmhLczHXfNKfamQv2ey",
                True,
                id="real_signature",
            ),
            pytest.param("abc123", True, id="short_real_sig"),
            pytest.param("unknow", True, id="near_miss_unknown"),
            pytest.param("pending", True, id="pending_without_underscore"),
        ],
    )
    def test_has_real_tx_signature_boundaries(
        self, tx_sig: object, expected: bool
    ) -> None:
        assert EntryProcessor._has_real_tx_signature(tx_sig) is expected


class TestProcessEarlyExits:
    @pytest.mark.asyncio
    async def test_process_decision_rejects_returns_skip_reason(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Stops after decision step and avoids downstream side effects."""
        harness.engine.should_buy.return_value = BuyDecision(
            should_buy=False,
            reason="prediction_set_reject",
            trade_size_usd=Decimal("0"),
        )

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["skip_reason"] == "prediction_set_reject"
        harness.screener.check_token_security.assert_not_awaited()
        harness.bankroll.reserve_capital_atomic.assert_not_awaited()
        harness.execution_handler.execute_buy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_process_security_block_increments_metric_and_stops(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Stops after screening failure and records a sniffer-blocked metric."""
        harness.screener.check_token_security.return_value = (
            False,
            "freeze_authority",
            {"safe": False},
        )

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["block_reason"] == "freeze_authority"
        assert result["security_result"] == {"safe": False}
        harness.metrics.increment_sniffer_blocked.assert_awaited_once()
        harness.bankroll.reserve_capital_atomic.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_process_security_block_metric_failure_still_returns_blocked_result(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """A sniffer-blocked metric outage should not override a blocked result."""
        harness.screener.check_token_security.return_value = (
            False,
            "freeze_authority",
            {"safe": False},
        )
        harness.metrics.increment_sniffer_blocked.side_effect = RuntimeError(
            "metric down"
        )

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["block_reason"] == "freeze_authority"
        assert result["security_result"] == {"safe": False}
        assert result.get("critical_failure") is not True
        harness.metrics.increment_sniffer_blocked.assert_awaited_once()
        harness.bankroll.reserve_capital_atomic.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_process_dry_run_skips_before_reservation(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Skips trade execution entirely when dry-run is enabled."""
        harness.config.TRADING_DRY_RUN = True

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["skip_reason"] == "dry_run"
        harness.bankroll.reserve_capital_atomic.assert_not_awaited()
        harness.db.create_execution_intent.assert_not_awaited()
        harness.db.update_pending_tx_sig.assert_not_awaited()
        harness.execution_handler.execute_buy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_process_dry_run_logger_failure_still_skips_before_reservation(
        self, harness: Harness, prediction: dict[str, Any], mocker
    ) -> None:
        """A dry-run info-log failure must not reopen the execution path."""
        harness.config.TRADING_DRY_RUN = True
        mocker.patch.object(
            harness.processor.logger, "info", side_effect=RuntimeError("log down")
        )

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["skip_reason"] == "dry_run"
        harness.bankroll.reserve_capital_atomic.assert_not_awaited()
        harness.execution_handler.execute_buy.assert_not_awaited()


class TestReservationAndIntent:
    @pytest.mark.asyncio
    async def test_process_persists_current_runtime_settlement_mint(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Execution intents persist the rail the current runtime actually spends."""
        await harness.processor.process(prediction, worker_id="w1")

        harness.db.create_execution_intent.assert_awaited_once_with(
            intent_id=ANY,
            pool_address=prediction["pool_address"],
            token_address=prediction["main_token_address"],
            worker_id="w1",
            trade_type="BUY",
            amount_usd=ANY,
            settlement_mint=USDC_MINT_ADDRESS,
            session=ANY,
            intent_scope="trade",
        )

    @pytest.mark.asyncio
    async def test_usd1_quoted_prediction_persists_matching_settlement_mint(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """USD1-quoted buys persist the USD1 settlement rail for downstream exit routing."""
        prediction["quote_mint"] = USD1_MINT_ADDRESS
        harness.config.ENABLED_STABLE_SETTLEMENT_MINTS = (
            USDC_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
        )
        harness.db.get_unreconciled_rail_locks.return_value = {
            USDC_MINT_ADDRESS: Decimal("0"),
            USD1_MINT_ADDRESS: Decimal("0"),
        }
        harness.wallet_cache.get_fresh_balances.return_value = WalletBalanceSnapshot(
            sol_lamports=10_000_000_000,
            stable_balances_lamports={
                USDC_MINT_ADDRESS: 10_000_000_000,
                USD1_MINT_ADDRESS: 10_000_000_000,
            },
        )

        await harness.processor.process(prediction, worker_id="w1")

        harness.db.create_execution_intent.assert_awaited_once_with(
            intent_id=ANY,
            pool_address=prediction["pool_address"],
            token_address=prediction["main_token_address"],
            worker_id="w1",
            trade_type="BUY",
            amount_usd=ANY,
            settlement_mint=USD1_MINT_ADDRESS,
            session=ANY,
            intent_scope="trade",
        )

    @pytest.mark.asyncio
    async def test_usd1_quoted_prediction_fails_closed_when_spendable_inventory_is_insufficient(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """USD1 entries persist the rail lock first, then fail closed on insufficient spendable inventory."""
        prediction["quote_mint"] = USD1_MINT_ADDRESS
        harness.config.ENABLED_STABLE_SETTLEMENT_MINTS = (
            USDC_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
        )
        harness.config.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD = Decimal("0.5")
        harness.db.get_unreconciled_rail_locks.return_value = {
            USDC_MINT_ADDRESS: Decimal("0"),
            USD1_MINT_ADDRESS: Decimal("100"),
        }
        harness.wallet_cache.get_fresh_balances.return_value = WalletBalanceSnapshot(
            sol_lamports=10_000_000_000,
            stable_balances_lamports={
                USDC_MINT_ADDRESS: 10_000_000_000,
                USD1_MINT_ADDRESS: 100_000_000,
            },
        )

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["skip_reason"] == "INSUFFICIENT_USD1_SPENDABLE_INVENTORY"
        assert result.get("reservation_rolled_back") is True
        harness.execution_handler.execute_buy.assert_not_awaited()
        harness.db.create_execution_intent.assert_awaited_once()
        assert (
            harness.db.create_execution_intent.await_args.kwargs["settlement_mint"]
            == USD1_MINT_ADDRESS
        )
        harness.db.update_intent_failed.assert_awaited_once_with(ANY)
        harness.metrics.increment_trade_skip.assert_awaited_once_with(
            side="BUY",
            quote="USD1",
            reason="INSUFFICIENT_USD1_SPENDABLE_INVENTORY",
        )
        harness.metrics.increment_wallet_capital_mismatch_skip.assert_awaited_once_with(
            side="BUY",
            quote="USD1",
            reason="INSUFFICIENT_USD1_SPENDABLE_INVENTORY",
        )

    @pytest.mark.asyncio
    async def test_unsupported_settlement_rolls_back_reservation_inline(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Missing/unknown quote_mint must inline-rollback the reservation (C1).

        Fail-closed: if _get_current_settlement_mint returns None after a
        successful reservation, the bankroll must be restored immediately so
        the capital is not dangling if Phase 3 reconciliation is aborted.
        """
        prediction["quote_mint"] = "RandomUnknownMintAddress111111111111111"
        harness.config.ENABLE_SOL_INPUT = False

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["skip_reason"] == "UNSUPPORTED_SETTLEMENT_RUNTIME"
        harness.bankroll.reserve_capital_atomic.assert_awaited_once()
        harness.bankroll.rollback_reservation.assert_awaited_once()
        assert (
            harness.bankroll.rollback_reservation.await_args.kwargs["reservation_id"]
            == 1
        )
        assert result.get("reservation_rolled_back") is True
        harness.db.create_execution_intent.assert_not_awaited()
        harness.execution_handler.execute_buy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_disabled_usd1_settlement_skips_before_reservation(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Unsupported stable quote rails must fail closed instead of normalizing to USDC."""
        prediction["quote_mint"] = USD1_MINT_ADDRESS
        harness.config.ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS,)

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["skip_reason"] == "UNSUPPORTED_SETTLEMENT_RUNTIME"
        harness.bankroll.reserve_capital_atomic.assert_not_awaited()
        harness.db.create_execution_intent.assert_not_awaited()
        harness.execution_handler.execute_buy.assert_not_awaited()
        harness.metrics.increment_trade_skip.assert_awaited_once_with(
            side="BUY",
            quote="USD1",
            reason="UNSUPPORTED_SETTLEMENT_RUNTIME",
        )

    @pytest.mark.asyncio
    async def test_usd1_inventory_unavailable_fails_closed_after_persisting_rail_lock(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """A fresh rail snapshot failure should fail the persisted rail lock and skip execution."""
        prediction["quote_mint"] = USD1_MINT_ADDRESS
        harness.config.ENABLED_STABLE_SETTLEMENT_MINTS = (
            USDC_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
        )
        harness.wallet_cache.get_fresh_balances.side_effect = (
            FreshWalletBalancesUnavailableError("fresh wallet balances unavailable")
        )

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["skip_reason"] == "USD1_INVENTORY_UNAVAILABLE"
        harness.db.create_execution_intent.assert_awaited_once()
        assert (
            harness.db.create_execution_intent.await_args.kwargs["settlement_mint"]
            == USD1_MINT_ADDRESS
        )
        harness.db.update_intent_failed.assert_awaited_once_with(ANY)
        harness.execution_handler.execute_buy.assert_not_awaited()
        harness.metrics.increment_wallet_capital_mismatch_skip.assert_awaited_once_with(
            side="BUY",
            quote="USD1",
            reason="USD1_INVENTORY_UNAVAILABLE",
        )

    @pytest.mark.asyncio
    async def test_process_insufficient_capital_sets_skip_reason(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Propagates insufficient capital as a skip result."""
        harness.bankroll.reserve_capital_atomic.return_value = ReservationRejected(
            code="insufficient_capital",
            message="Insufficient capital",
        )

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["skip_reason"] == "insufficient_capital"
        assert result["reservation_succeeded"] is False
        harness.db.create_execution_intent.assert_not_awaited()
        harness.metrics.increment_reservation_revalidation_reject.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_wallet_reconciled_reservation_reject_records_revalidation_metric(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Wallet-reconciled reservation rejects increment the new revalidation counter."""
        harness.config.LIVE_BUY_CAPITAL_SOURCE = "wallet_reconciled"
        harness.bankroll.reserve_capital_atomic.return_value = ReservationRejected(
            code="insufficient_capital",
            message="Insufficient deployable capital",
        )

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["skip_reason"] == "insufficient_capital"
        harness.metrics.increment_reservation_revalidation_reject.assert_awaited_once_with(
            reason="insufficient_capital"
        )

    @pytest.mark.asyncio
    async def test_intent_creation_failure_rolls_back_reservation_and_skips(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Rolls back PENDING reservation if DB intent creation fails."""
        harness.db.create_execution_intent.side_effect = RuntimeError("db down")

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["skip_reason"] == "INTENT_CREATION_FAILED"
        assert result.get("reservation_rolled_back") is True
        harness.bankroll.rollback_reservation.assert_awaited_once_with(
            reservation_id=1,
            notes=ANY,
        )
        harness.db.update_pending_tx_sig.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_intent_creation_failure_rollback_error_is_swallowed(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Does not crash if rollback fails after intent creation failure."""
        harness.db.create_execution_intent.side_effect = RuntimeError("db down")
        harness.bankroll.rollback_reservation.side_effect = RuntimeError("rb down")

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["skip_reason"] == "INTENT_CREATION_FAILED"
        assert result.get("reservation_rolled_back") is None


class TestExecuteTradeUsdc:
    @pytest.mark.asyncio
    async def test_invalid_route_exit_metadata_blocks_execution_before_reservation(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Malformed route exits fail closed before reservation or BUY execution."""

        prediction["exit_policy_id"] = "model_a_exit_v1"

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["execution_success"] is False
        assert result["skip_reason"] == "invalid_exit_metadata"
        harness.bankroll.reserve_capital_atomic.assert_not_awaited()
        harness.db.create_execution_intent.assert_not_awaited()
        harness.db.update_pending_tx_sig.assert_not_awaited()
        harness.execution_handler.execute_buy.assert_not_awaited()
        harness.metrics.increment_trade_skip.assert_awaited_once_with(
            side="BUY",
            quote="unknown",
            reason="invalid_exit_metadata",
        )

    @pytest.mark.asyncio
    async def test_execute_trade_success_persists_tx_sig_and_marks_intent_executed(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Executes a USDC buy and persists tx signature for reconciliation."""
        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["execution_success"] is True
        assert result["tx_signature"] == "tx_sig_1"
        assert harness.db.update_pending_tx_sig.await_count == 2
        harness.db.update_intent_executed.assert_awaited_once_with(ANY, "tx_sig_1")
        harness.wallet_cache.invalidate.assert_called_once()
        harness.metrics.increment_executor_errors.assert_not_awaited()
        harness.metrics.increment_critical_errors.assert_not_awaited()
        harness.execution_handler.execute_buy.assert_awaited_once_with(
            input_mint=USDC_MINT_ADDRESS,
            output_mint=prediction["main_token_address"],
            qty_usd=Decimal("100.00"),
            context_id=prediction["pool_address"],
            pool_address=prediction["pool_address"],
            program_id=prediction.get("program_id"),
            tx_sig_hook=ANY,
        )

    @pytest.mark.asyncio
    async def test_execute_trade_post_send_intent_persistence_failure_marks_critical_without_rollback(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """A post-send intent persistence failure leaves the claim for recovery."""
        harness.db.update_intent_executed.side_effect = RuntimeError("intent down")

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["execution_success"] is False
        assert result["critical_failure"] is True
        assert result["tx_signature"] == "tx_sig_1"
        assert "intent execution update failed" in (result["execution_error"] or "")
        harness.bankroll.rollback_reservation.assert_not_awaited()
        harness.db.update_intent_failed.assert_not_awaited()
        harness.metrics.increment_executor_errors.assert_not_awaited()
        harness.metrics.increment_critical_errors.assert_awaited_once_with(
            "buy_post_send_persistence_failure"
        )

    @pytest.mark.asyncio
    async def test_execute_trade_post_send_pending_sig_failure_still_attempts_intent_persistence(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Processor attempts both durability writes before classifying ambiguity."""
        harness.db.update_pending_tx_sig.side_effect = [None, RuntimeError("db down")]

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["execution_success"] is False
        assert result["critical_failure"] is True
        assert result["tx_signature"] == "tx_sig_1"
        assert "pending_tx_sig update failed" in (result["execution_error"] or "")
        harness.db.update_intent_executed.assert_awaited_once_with(ANY, "tx_sig_1")
        harness.bankroll.rollback_reservation.assert_not_awaited()
        harness.db.update_intent_failed.assert_not_awaited()
        harness.metrics.increment_critical_errors.assert_awaited_once_with(
            "buy_post_send_persistence_failure"
        )

    @pytest.mark.asyncio
    async def test_execute_trade_post_send_intent_executed_failure_falls_back_to_tx_sig_flush(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """H1: when update_intent_executed fails, the bare tx_signature is flushed.

        Closes the buy-side post-send seam where a successful on-chain BUY could
        leave intent.tx_signature NULL, preventing reaper recovery. The fallback
        writes the signature without touching execution_status; the reaper then
        finds the breadcrumb and recovers via on-chain verification.
        """
        harness.db.update_intent_executed.side_effect = RuntimeError("intent down")

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["execution_success"] is False
        assert result["critical_failure"] is True
        assert result["tx_signature"] == "tx_sig_1"
        # Original critical-failure error is still reported (no masking).
        assert "intent execution update failed" in (result["execution_error"] or "")
        # H1 fallback: bare tx_signature was durably flushed for reaper recovery.
        harness.db.update_intent_tx_signature.assert_awaited_once_with(ANY, "tx_sig_1")
        harness.bankroll.rollback_reservation.assert_not_awaited()
        harness.db.update_intent_failed.assert_not_awaited()
        harness.metrics.increment_critical_errors.assert_awaited_once_with(
            "buy_post_send_persistence_failure"
        )

    @pytest.mark.asyncio
    async def test_execute_trade_post_send_intent_fallback_failure_is_reported_without_masking(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """H1: if the fallback also fails, both errors surface and we stay critical.

        DB-down scenario: both update_intent_executed AND the
        update_intent_tx_signature fallback raise. The processor must still set
        critical_failure and surface both errors so operators see the full
        failure context.
        """
        harness.db.update_intent_executed.side_effect = RuntimeError("intent down")
        harness.db.update_intent_tx_signature.side_effect = RuntimeError(
            "fallback down"
        )

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["execution_success"] is False
        assert result["critical_failure"] is True
        assert result["tx_signature"] == "tx_sig_1"
        execution_error = result["execution_error"] or ""
        assert "intent execution update failed" in execution_error
        assert "intent tx_signature fallback failed" in execution_error
        harness.db.update_intent_tx_signature.assert_awaited_once_with(ANY, "tx_sig_1")
        harness.bankroll.rollback_reservation.assert_not_awaited()
        harness.db.update_intent_failed.assert_not_awaited()
        harness.metrics.increment_critical_errors.assert_awaited_once_with(
            "buy_post_send_persistence_failure"
        )

    @pytest.mark.asyncio
    async def test_execute_trade_post_send_intent_executed_success_skips_fallback(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """H1: the fallback only runs on update_intent_executed failure.

        Happy path: when update_intent_executed succeeds, the bare-signature
        fallback is NOT invoked (no extra DB write per trade).
        """
        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["execution_success"] is True
        harness.db.update_intent_executed.assert_awaited_once_with(ANY, "tx_sig_1")
        harness.db.update_intent_tx_signature.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_execute_trade_observed_tx_signature_timeout_is_critical_without_rollback(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """A real post-send tx signature must remain recoverable if confirmation fails."""

        async def _post_send_timeout(**kwargs: Any) -> dict[str, Any]:
            tx_sig_hook = kwargs["tx_sig_hook"]
            await tx_sig_hook("tx_sig_post_send")
            raise TransactionConfirmationTimeoutError("confirmation timeout")

        harness.execution_handler.execute_buy.side_effect = _post_send_timeout

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["execution_success"] is False
        assert result["critical_failure"] is True
        assert result["tx_signature"] == "tx_sig_post_send"
        assert "post-send failure after observed tx signature" in (
            result["execution_error"] or ""
        )
        harness.bankroll.rollback_reservation.assert_not_awaited()
        harness.db.update_intent_failed.assert_not_awaited()
        harness.db.update_intent_tx_signature.assert_awaited_once_with(
            ANY, "tx_sig_post_send"
        )
        harness.db.update_intent_executed.assert_not_awaited()
        harness.metrics.increment_critical_errors.assert_awaited_once_with(
            "buy_post_send_ambiguous"
        )

    @pytest.mark.asyncio
    async def test_execute_trade_observed_failed_tx_signature_rolls_back_without_critical(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """A definitive failed-on-chain tx after send should resolve as execution failure."""

        async def _post_send_failed(**kwargs: Any) -> dict[str, Any]:
            tx_sig_hook = kwargs["tx_sig_hook"]
            await tx_sig_hook("tx_sig_failed")
            raise TransactionFailedError("failed on-chain")

        harness.execution_handler.execute_buy.side_effect = _post_send_failed

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["execution_success"] is False
        assert result["critical_failure"] is False
        assert result["tx_signature"] == "tx_sig_failed"
        assert result["execution_error"] == "failed on-chain"
        assert result.get("reservation_rolled_back") is True
        harness.bankroll.rollback_reservation.assert_awaited_once()
        harness.db.update_intent_tx_signature.assert_awaited_once_with(
            ANY, "tx_sig_failed"
        )
        harness.db.update_intent_failed.assert_awaited_once_with(ANY)
        harness.metrics.increment_critical_errors.assert_not_awaited()
        harness.metrics.increment_executor_errors.assert_awaited_once_with(
            error_type="TransactionFailedError"
        )

    @pytest.mark.asyncio
    async def test_execute_trade_failure_rolls_back_marks_intent_failed_and_increments_metric(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """On execution failure, rolls back reservation and marks intent failed."""
        harness.execution_handler.execute_buy.side_effect = RuntimeError("boom")

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["execution_success"] is False
        assert result["execution_error"] == "boom"
        assert result.get("reservation_rolled_back") is True
        harness.bankroll.rollback_reservation.assert_awaited_once()
        harness.db.update_intent_failed.assert_awaited_once_with(ANY)
        harness.metrics.increment_executor_errors.assert_awaited_once_with(
            error_type="RuntimeError"
        )

    @pytest.mark.asyncio
    async def test_execute_trade_failure_rollback_exception_is_handled(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Handles rollback exceptions and continues best-effort failure handling."""
        harness.execution_handler.execute_buy.side_effect = RuntimeError("boom")
        harness.bankroll.rollback_reservation.side_effect = RuntimeError("rb boom")

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["execution_success"] is False
        assert result.get("reservation_rolled_back") is None
        harness.db.update_intent_failed.assert_awaited()
        harness.metrics.increment_executor_errors.assert_awaited_once_with(
            error_type="RuntimeError"
        )

    @pytest.mark.asyncio
    async def test_execute_trade_failure_rollback_unsuccessful_is_logged(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Does not set reservation_rolled_back when rollback returns False."""
        harness.execution_handler.execute_buy.side_effect = RuntimeError("boom")
        harness.bankroll.rollback_reservation.return_value = ReservationRollbackFailed(
            code="not_pending",
            message="already rolled back",
        )

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["execution_success"] is False
        assert result.get("reservation_rolled_back") is None

    @pytest.mark.asyncio
    async def test_execute_trade_failure_intent_failed_update_error_is_swallowed(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Does not raise if marking intent failed errors during execution failure handling."""
        harness.execution_handler.execute_buy.side_effect = RuntimeError("boom")
        harness.db.update_intent_failed.side_effect = RuntimeError("db down")

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["execution_success"] is False
        harness.metrics.increment_executor_errors.assert_awaited_once_with(
            error_type="RuntimeError"
        )

    @pytest.mark.asyncio
    async def test_execute_trade_failure_metrics_error_does_not_escalate_outcome(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Metrics failure should not convert a handled execution failure into a critical one."""
        harness.execution_handler.execute_buy.side_effect = RuntimeError("boom")
        harness.metrics.increment_executor_errors.side_effect = RuntimeError(
            "metrics down"
        )

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["execution_success"] is False
        assert result["execution_error"] == "boom"
        assert result["critical_failure"] is False
        assert result.get("reservation_rolled_back") is True
        harness.bankroll.rollback_reservation.assert_awaited_once()
        harness.db.update_intent_failed.assert_awaited_once_with(ANY)

    @pytest.mark.asyncio
    async def test_execute_trade_permanent_program_error_sets_permanent_failure(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Classifies PermanentProgramError as a permanent failure with code."""
        harness.execution_handler.execute_buy.side_effect = PermanentProgramError(
            "bad instruction", code=6014
        )

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["permanent_failure"] is True
        assert result["permanent_reason"] == "program_error_6014"

    @pytest.mark.asyncio
    async def test_execute_trade_dust_trade_error_sets_permanent_failure(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Classifies DustTradeError as a permanent failure (dust guard)."""
        harness.execution_handler.execute_buy.side_effect = DustTradeError("dust")

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["permanent_failure"] is True
        assert result["permanent_reason"] == "dust_guard"


class TestSolExecutionPreparation:
    @pytest.mark.asyncio
    async def test_prepare_sol_execution_no_price_oracle_rolls_back_and_skips(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Skips SOL execution if price oracle is unavailable."""
        harness.processor.price_oracle = None
        result = harness.processor._initialize_result(prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")
        result["reservation_id"] = 1

        params = await harness.processor._prepare_sol_execution(prediction, result)

        assert params is None
        assert result["skip_reason"] == "PRICE_ORACLE_UNAVAILABLE"
        harness.bankroll.rollback_reservation.assert_awaited_once_with(
            reservation_id=1, notes="PRICE_ORACLE_UNAVAILABLE"
        )

    @pytest.mark.asyncio
    async def test_prepare_sol_execution_no_price_oracle_logger_failure_still_skips(
        self, harness: Harness, prediction: dict[str, Any], mocker
    ) -> None:
        """A warning-log failure must not prevent the SOL skip rollback path."""
        harness.processor.price_oracle = None
        mocker.patch.object(
            harness.processor.logger, "warning", side_effect=RuntimeError("log down")
        )
        result = harness.processor._initialize_result(prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")
        result["reservation_id"] = 1

        params = await harness.processor._prepare_sol_execution(prediction, result)

        assert params is None
        assert result["skip_reason"] == "PRICE_ORACLE_UNAVAILABLE"
        harness.bankroll.rollback_reservation.assert_awaited_once_with(
            reservation_id=1, notes="PRICE_ORACLE_UNAVAILABLE"
        )

    @pytest.mark.asyncio
    async def test_prepare_sol_execution_price_unavailable_records_trade_skip_and_rolls_back(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Records a SOL trade skip when price is unavailable and rolls back reservation."""
        harness.price_oracle.get_best_effort_sol_usd_quote.return_value = None
        harness.price_oracle.get_best_effort_sol_usd.return_value = None
        result = harness.processor._initialize_result(prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")
        result["reservation_id"] = 1

        params = await harness.processor._prepare_sol_execution(prediction, result)

        assert params is None
        assert result["skip_reason"] == "SOL_PRICE_UNAVAILABLE"
        harness.metrics.increment_trade_skip.assert_awaited_once_with(
            side="BUY", quote="SOL", reason="PRICE_UNAVAILABLE"
        )
        harness.bankroll.rollback_reservation.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_prepare_sol_execution_trade_skip_metric_failure_is_swallowed(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Does not fail the flow if trade_skip metric recording raises."""
        harness.price_oracle.get_best_effort_sol_usd_quote.return_value = None
        harness.price_oracle.get_best_effort_sol_usd.return_value = None
        harness.metrics.increment_trade_skip.side_effect = RuntimeError("metrics down")
        result = harness.processor._initialize_result(prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")
        result["reservation_id"] = 1

        params = await harness.processor._prepare_sol_execution(prediction, result)

        assert params is None
        assert result["skip_reason"] == "SOL_PRICE_UNAVAILABLE"
        harness.bankroll.rollback_reservation.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_prepare_sol_execution_missing_wallet_cache_rolls_back_and_skips(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Skips SOL execution if wallet cache is unavailable for inventory checks."""
        harness.processor.wallet_cache = None
        result = harness.processor._initialize_result(prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")
        result["reservation_id"] = 1

        params = await harness.processor._prepare_sol_execution(prediction, result)

        assert params is None
        assert result["skip_reason"] == "WALLET_CACHE_UNAVAILABLE"
        harness.bankroll.rollback_reservation.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_prepare_sol_execution_insufficient_inventory_rolls_back_and_records_metric(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Skips SOL execution when wallet SOL inventory is insufficient."""
        harness.wallet_cache.get_fresh_sol_balance.return_value = (
            1  # far below required lamports
        )
        harness.config.SOL_MIN_FEE_BUFFER_LAMPORTS = 0
        result = harness.processor._initialize_result(prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")
        result["reservation_id"] = 1

        params = await harness.processor._prepare_sol_execution(prediction, result)

        assert params is None
        assert result["skip_reason"] == "INSUFFICIENT_SOL_INVENTORY"
        harness.metrics.increment_trade_skip.assert_awaited_once_with(
            side="BUY", quote="SOL", reason="INSUFFICIENT_INVENTORY"
        )
        harness.metrics.increment_wallet_capital_mismatch_skip.assert_awaited_once_with(
            side="BUY",
            quote="SOL",
            reason="INSUFFICIENT_INVENTORY",
        )
        harness.bankroll.rollback_reservation.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_prepare_sol_execution_insufficient_inventory_metric_failure_is_swallowed(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Does not fail the flow if trade_skip metric recording raises (inventory path)."""
        harness.wallet_cache.get_fresh_sol_balance.return_value = 1
        harness.config.SOL_MIN_FEE_BUFFER_LAMPORTS = 0
        harness.metrics.increment_trade_skip.side_effect = RuntimeError("metrics down")
        result = harness.processor._initialize_result(prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")
        result["reservation_id"] = 1

        params = await harness.processor._prepare_sol_execution(prediction, result)

        assert params is None
        assert result["skip_reason"] == "INSUFFICIENT_SOL_INVENTORY"
        harness.bankroll.rollback_reservation.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_prepare_sol_execution_inventory_unavailable_rolls_back_and_records_metric(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Skips SOL execution when a fresh SOL inventory read is unavailable."""
        harness.wallet_cache.get_fresh_sol_balance.side_effect = (
            FreshSolBalanceUnavailableError("rpc down")
        )
        result = harness.processor._initialize_result(prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")
        result["reservation_id"] = 1

        params = await harness.processor._prepare_sol_execution(prediction, result)

        assert params is None
        assert result["skip_reason"] == "SOL_INVENTORY_UNAVAILABLE"
        harness.metrics.increment_trade_skip.assert_awaited_once_with(
            side="BUY", quote="SOL", reason="INVENTORY_UNAVAILABLE"
        )
        harness.metrics.increment_wallet_capital_mismatch_skip.assert_awaited_once_with(
            side="BUY",
            quote="SOL",
            reason="INVENTORY_UNAVAILABLE",
        )
        harness.bankroll.rollback_reservation.assert_awaited_once_with(
            reservation_id=1,
            notes="SOL_INVENTORY_UNAVAILABLE",
        )

    @pytest.mark.asyncio
    async def test_prepare_sol_execution_inventory_unavailable_failed_rollback_leaves_flag_unset(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """A typed rollback failure must not mark the reservation as rolled back."""
        harness.wallet_cache.get_fresh_sol_balance.side_effect = (
            FreshSolBalanceUnavailableError("rpc down")
        )
        harness.bankroll.rollback_reservation.return_value = ReservationRollbackFailed(
            code="not_pending",
            message="not pending",
        )
        result = harness.processor._initialize_result(prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")
        result["reservation_id"] = 1

        params = await harness.processor._prepare_sol_execution(prediction, result)

        assert params is None
        assert result["skip_reason"] == "SOL_INVENTORY_UNAVAILABLE"
        assert result.get("reservation_rolled_back") is None
        harness.bankroll.rollback_reservation.assert_awaited_once_with(
            reservation_id=1,
            notes="SOL_INVENTORY_UNAVAILABLE",
        )

    @pytest.mark.asyncio
    async def test_prepare_sol_execution_active_sell_sol_maintenance_lock_rolls_back_and_skips(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """An unresolved SELL_SOL maintenance intent must block new SOL buys."""
        harness.wallet_cache.get_fresh_sol_balance.return_value = 10_000_000_000
        harness.db.has_unreconciled_maintenance_lock.return_value = True
        harness.config.SOL_MIN_FEE_BUFFER_LAMPORTS = 0
        result = harness.processor._initialize_result(prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")
        result["reservation_id"] = 1

        params = await harness.processor._prepare_sol_execution(prediction, result)

        assert params is None
        assert result["skip_reason"] == "SOL_MAINTENANCE_LOCKED"
        harness.metrics.increment_trade_skip.assert_awaited_once_with(
            side="BUY",
            quote="SOL",
            reason="MAINTENANCE_LOCKED",
        )
        harness.metrics.increment_wallet_capital_mismatch_skip.assert_awaited_once_with(
            side="BUY",
            quote="SOL",
            reason="MAINTENANCE_LOCKED",
        )
        harness.bankroll.rollback_reservation.assert_awaited_once_with(
            reservation_id=1,
            notes="SOL_MAINTENANCE_LOCKED",
        )
        harness.db.has_unreconciled_maintenance_lock.assert_awaited_once_with(
            WSOL_MINT_ADDRESS
        )

    @pytest.mark.asyncio
    async def test_prepare_sol_execution_success_returns_params(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Returns SOL execution params when price and inventory checks pass."""
        harness.price_oracle.get_best_effort_sol_usd_quote.return_value = _sol_quote(
            age_seconds=100.0
        )
        harness.config.SOL_TRADE_PRICE_MAX_AGE_SECONDS = 60
        harness.config.SOL_MIN_FEE_BUFFER_LAMPORTS = 0
        harness.wallet_cache.get_fresh_sol_balance.return_value = 10_000_000_000
        result = harness.processor._initialize_result(prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")

        params = await harness.processor._prepare_sol_execution(prediction, result)

        assert params is not None
        assert params["input_mint"] == WSOL_MINT_ADDRESS
        assert params["output_mint"] == prediction["main_token_address"]
        assert params["amount_usd"] == Decimal("100.00")
        assert isinstance(params["amount_lamports"], int)
        assert params["is_sol_quoted"] is True
        assert params["fx_estimated"] is True  # price_age=100s

    @pytest.mark.asyncio
    async def test_prepare_sol_execution_invalidate_refreshes_wallet_cache_and_skips(
        self, harness: Harness, prediction: dict[str, Any], monkeypatch
    ) -> None:
        """Invalidating a warm cache should force a fresh low-balance check and fail closed."""
        clock = {"now": 1_000.0}
        monkeypatch.setattr("time.monotonic", lambda: clock["now"])

        rpc_client = create_autospec(AsyncClient, instance=True, spec_set=True)
        rpc_client.get_balance = AsyncMock(return_value=_balance_resp(3_000_000_000))
        rpc_client.get_token_account_balance = AsyncMock(
            return_value=_token_balance_resp(0)
        )
        wallet_cache = WalletBalanceCache(
            rpc_client=rpc_client,
            wallet_pubkey=Pubkey.from_string("11111111111111111111111111111111"),
            usdc_mint=USDC_MINT_ADDRESS,
            ttl_seconds=15,
        )
        assert await wallet_cache.get_sol_balance() == 3_000_000_000

        rpc_client.get_balance.return_value = _balance_resp(1_000_000_000)
        wallet_cache.invalidate()
        harness.processor.wallet_cache = wallet_cache
        harness.config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000

        sol_prediction = {
            **prediction,
            "quote_mint": WSOL_MINT_ADDRESS,
            "program_id": "prog_sol",
        }
        result = harness.processor._initialize_result(sol_prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")
        result["reservation_id"] = 1

        params = await harness.processor._prepare_sol_execution(sol_prediction, result)

        assert params is None
        assert result["skip_reason"] == "INSUFFICIENT_SOL_INVENTORY"
        assert rpc_client.get_balance.await_count == 2
        harness.bankroll.rollback_reservation.assert_awaited_once_with(
            reservation_id=1,
            notes="INSUFFICIENT_SOL_INVENTORY",
        )

    @pytest.mark.asyncio
    async def test_prepare_sol_execution_warm_stale_high_cache_does_not_allow_trade(
        self, harness: Harness, prediction: dict[str, Any], monkeypatch
    ) -> None:
        """A warm stale high SOL cache should not bypass the fee-buffer inventory gate."""
        clock = {"now": 1_000.0}
        monkeypatch.setattr("time.monotonic", lambda: clock["now"])

        rpc_client = create_autospec(AsyncClient, instance=True, spec_set=True)
        rpc_client.get_balance = AsyncMock(return_value=_balance_resp(3_000_000_000))
        rpc_client.get_token_account_balance = AsyncMock(
            return_value=_token_balance_resp(0)
        )
        wallet_cache = WalletBalanceCache(
            rpc_client=rpc_client,
            wallet_pubkey=Pubkey.from_string("11111111111111111111111111111111"),
            usdc_mint=USDC_MINT_ADDRESS,
            ttl_seconds=15,
        )
        assert await wallet_cache.get_sol_balance() == 3_000_000_000

        # Actual wallet state drops below the requirement, but the cache is still warm.
        rpc_client.get_balance.return_value = _balance_resp(1_000_000_000)
        harness.processor.wallet_cache = wallet_cache
        harness.config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000

        sol_prediction = {
            **prediction,
            "quote_mint": WSOL_MINT_ADDRESS,
            "program_id": "prog_sol",
        }
        result = harness.processor._initialize_result(sol_prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")
        result["reservation_id"] = 1

        params = await harness.processor._prepare_sol_execution(sol_prediction, result)

        assert params is None
        assert result["skip_reason"] == "INSUFFICIENT_SOL_INVENTORY"
        assert rpc_client.get_balance.await_count == 2
        harness.bankroll.rollback_reservation.assert_awaited_once_with(
            reservation_id=1,
            notes="INSUFFICIENT_SOL_INVENTORY",
        )

    @pytest.mark.asyncio
    async def test_prepare_sol_execution_warm_cache_refresh_error_skips_trade(
        self, harness: Harness, prediction: dict[str, Any], monkeypatch
    ) -> None:
        """A fresh-read failure must skip instead of trusting warm cached SOL."""
        clock = {"now": 1_000.0}
        monkeypatch.setattr("time.monotonic", lambda: clock["now"])

        rpc_client = create_autospec(AsyncClient, instance=True, spec_set=True)
        rpc_client.get_balance = AsyncMock(return_value=_balance_resp(3_000_000_000))
        rpc_client.get_token_account_balance = AsyncMock(
            return_value=_token_balance_resp(0)
        )
        wallet_cache = WalletBalanceCache(
            rpc_client=rpc_client,
            wallet_pubkey=Pubkey.from_string("11111111111111111111111111111111"),
            usdc_mint=USDC_MINT_ADDRESS,
            ttl_seconds=15,
        )
        assert await wallet_cache.get_sol_balance() == 3_000_000_000

        rpc_client.get_balance.side_effect = RuntimeError("rpc down")
        harness.processor.wallet_cache = wallet_cache
        harness.config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000

        sol_prediction = {
            **prediction,
            "quote_mint": WSOL_MINT_ADDRESS,
            "program_id": "prog_sol",
        }
        result = harness.processor._initialize_result(sol_prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")
        result["reservation_id"] = 1

        params = await harness.processor._prepare_sol_execution(sol_prediction, result)

        assert params is None
        assert result["skip_reason"] == "SOL_INVENTORY_UNAVAILABLE"
        harness.metrics.increment_trade_skip.assert_awaited_once_with(
            side="BUY", quote="SOL", reason="INVENTORY_UNAVAILABLE"
        )
        harness.bankroll.rollback_reservation.assert_awaited_once_with(
            reservation_id=1,
            notes="SOL_INVENTORY_UNAVAILABLE",
        )


class TestExecuteSolBuy:
    @pytest.mark.asyncio
    async def test_execute_sol_buy_requires_program_id(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Requires a program_id on the prediction for direct swap execution."""
        sol_prediction = {**prediction, "quote_mint": WSOL_MINT_ADDRESS}
        sol_prediction.pop("program_id", None)
        result = harness.processor._initialize_result(sol_prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")

        with pytest.raises(ValueError, match="requires program_id"):
            await harness.processor._execute_sol_buy(
                sol_prediction,
                result,
                {
                    "output_mint": sol_prediction["main_token_address"],
                    "amount_lamports": 1_000_000_000,
                    "sol_price": Decimal("50.0"),
                    "fx_estimated": False,
                },
            )

    @pytest.mark.asyncio
    async def test_execute_sol_buy_attaches_fx_metadata_and_invalidates_cache(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Attaches `fx_rate`/`fx_estimated` to receipt and invalidates wallet cache."""
        sol_prediction = {
            **prediction,
            "quote_mint": WSOL_MINT_ADDRESS,
            "program_id": "prog_sol",
        }
        result = harness.processor._initialize_result(sol_prediction, worker_id="w1")
        params = {
            "output_mint": sol_prediction["main_token_address"],
            "amount_lamports": 1_000_000_000,
            "sol_price": Decimal("50.0"),
            "fx_estimated": True,
        }
        harness.execution_handler.execute_sol_buy.return_value = {"tx_sig": "sol_tx"}

        receipt = await harness.processor._execute_sol_buy(
            sol_prediction, result, params
        )

        assert receipt["tx_sig"] == "sol_tx"
        assert receipt["fx_rate"] == Decimal("50.0")
        assert receipt["fx_estimated"] is True
        assert receipt["pool_address"] == sol_prediction["pool_address"]
        harness.execution_handler.execute_sol_buy.assert_awaited_once_with(
            pool_address=sol_prediction["pool_address"],
            program_id="prog_sol",
            output_mint=sol_prediction["main_token_address"],
            sol_lamports=1_000_000_000,
            sol_price_usd=Decimal("50.0"),
            fx_estimated=True,
            context_id=sol_prediction["pool_address"],
            tx_sig_hook=None,
        )
        harness.wallet_cache.invalidate.assert_called_once()


class TestExecuteTradeSolPath:
    @pytest.mark.asyncio
    async def test_execute_trade_sol_path_returns_early_when_prepare_returns_none(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Does not attempt execution if SOL preparation fails (rollback handled in prepare)."""
        harness.processor.price_oracle = None
        sol_prediction = {
            **prediction,
            "quote_mint": WSOL_MINT_ADDRESS,
            "program_id": "prog_sol",
        }

        result = await harness.processor.process(sol_prediction, worker_id="w1")

        assert result["skip_reason"] == "PRICE_ORACLE_UNAVAILABLE"
        harness.db.update_pending_tx_sig.assert_not_awaited()
        harness.db.update_intent_failed.assert_awaited_once_with(ANY)
        harness.execution_handler.execute_buy.assert_not_awaited()
        harness.execution_handler.execute_sol_buy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_execute_trade_sol_path_executes_and_attaches_fx_metadata(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Executes SOL-route buy when quote mint is SOL and SOL input is enabled."""
        harness.config.SOL_MIN_FEE_BUFFER_LAMPORTS = 0
        sol_prediction = {
            **prediction,
            "quote_mint": WSOL_MINT_ADDRESS,
            "program_id": "prog_sol",
        }
        harness.execution_handler.execute_sol_buy.return_value = {"tx_sig": "sol_tx"}

        result = await harness.processor.process(sol_prediction, worker_id="w1")

        assert result["execution_success"] is True
        assert result["tx_signature"] == "sol_tx"
        assert harness.db.update_pending_tx_sig.await_count == 2
        assert result["execution_receipt"]["fx_rate"] == Decimal("50.0")
        assert "fx_estimated" in result["execution_receipt"]
        harness.wallet_cache.invalidate.assert_called()


class TestSolInventoryBoundary:
    """Exact boundary tests for SOL inventory gate: available_sol < required_sol."""

    @pytest.mark.asyncio
    async def test_available_equals_required_passes_inventory_gate(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """available_sol == required_sol passes (strict less-than gate)."""
        harness.price_oracle.get_best_effort_sol_usd_quote.return_value = _sol_quote()
        harness.config.SOL_TRADE_PRICE_MAX_AGE_SECONDS = 300
        harness.config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000

        result = harness.processor._initialize_result(prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")

        # Compute what required_sol will be: (trade_size / price) * 1e9 + buffer
        sol_amount = Decimal("100.00") / Decimal("50.0")
        sol_lamports = int(sol_amount * Decimal(10**9))
        required = sol_lamports + 50_000_000
        harness.wallet_cache.get_fresh_sol_balance.return_value = required

        params = await harness.processor._prepare_sol_execution(prediction, result)

        assert params is not None
        assert result.get("skip_reason") is None

    @pytest.mark.asyncio
    async def test_one_less_than_required_skips(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """available_sol == required_sol - 1 fails the inventory gate."""
        harness.price_oracle.get_best_effort_sol_usd_quote.return_value = _sol_quote()
        harness.config.SOL_TRADE_PRICE_MAX_AGE_SECONDS = 300
        harness.config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000

        result = harness.processor._initialize_result(prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")
        result["reservation_id"] = 1

        sol_amount = Decimal("100.00") / Decimal("50.0")
        sol_lamports = int(sol_amount * Decimal(10**9))
        required = sol_lamports + 50_000_000
        harness.wallet_cache.get_fresh_sol_balance.return_value = required - 1

        params = await harness.processor._prepare_sol_execution(prediction, result)

        assert params is None
        assert result["skip_reason"] == "INSUFFICIENT_SOL_INVENTORY"


class TestFxEstimatedBoundary:
    """Boundary tests for fx_estimated flag: price_age > 60."""

    @pytest.mark.asyncio
    async def test_fx_estimated_false_at_exactly_60s(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """price_age == 60s should NOT set fx_estimated (strict greater-than)."""
        harness.price_oracle.get_best_effort_sol_usd_quote.return_value = _sol_quote(
            age_seconds=60.0
        )
        harness.config.SOL_TRADE_PRICE_MAX_AGE_SECONDS = 300
        harness.config.SOL_MIN_FEE_BUFFER_LAMPORTS = 0
        harness.wallet_cache.get_fresh_sol_balance.return_value = 10_000_000_000

        result = harness.processor._initialize_result(prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")

        params = await harness.processor._prepare_sol_execution(prediction, result)

        assert params is not None
        assert params["fx_estimated"] is False

    @pytest.mark.asyncio
    async def test_fx_estimated_true_at_61s(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """price_age == 61s should set fx_estimated to True."""
        harness.price_oracle.get_best_effort_sol_usd_quote.return_value = _sol_quote(
            age_seconds=61.0
        )
        harness.config.SOL_TRADE_PRICE_MAX_AGE_SECONDS = 300
        harness.config.SOL_MIN_FEE_BUFFER_LAMPORTS = 0
        harness.wallet_cache.get_fresh_sol_balance.return_value = 10_000_000_000

        result = harness.processor._initialize_result(prediction, worker_id="w1")
        result["trade_size"] = Decimal("100.00")

        params = await harness.processor._prepare_sol_execution(prediction, result)

        assert params is not None
        assert params["fx_estimated"] is True


class TestProcessCatchAll:
    @pytest.mark.asyncio
    async def test_process_unexpected_error_marks_critical_failure_and_marks_intent_failed(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Marks the run as critical_failure and best-effort updates the intent."""

        async def _boom(_prediction: dict[str, Any], result: dict[str, Any]) -> bool:
            result["intent_id"] = "intent_1"
            raise RuntimeError("unexpected")

        harness.processor._reserve_and_create_intent = AsyncMock(side_effect=_boom)  # type: ignore[method-assign]

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["critical_failure"] is True
        harness.db.update_intent_failed.assert_awaited_once_with("intent_1")

    @pytest.mark.asyncio
    async def test_process_intent_failed_update_error_is_swallowed(
        self, harness: Harness, prediction: dict[str, Any]
    ) -> None:
        """Does not raise if updating failed intent errors during critical handling."""

        async def _boom(_prediction: dict[str, Any], result: dict[str, Any]) -> bool:
            result["intent_id"] = "intent_1"
            raise RuntimeError("unexpected")

        harness.processor._reserve_and_create_intent = AsyncMock(side_effect=_boom)  # type: ignore[method-assign]
        harness.db.update_intent_failed.side_effect = RuntimeError("db down")

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["critical_failure"] is True

    @pytest.mark.asyncio
    async def test_process_critical_logging_failure_still_marks_critical_failure(
        self, harness: Harness, prediction: dict[str, Any], mocker
    ) -> None:
        """Critical-path logger failures must not suppress critical handling."""

        async def _boom(_prediction: dict[str, Any], result: dict[str, Any]) -> bool:
            result["intent_id"] = "intent_1"
            raise RuntimeError("unexpected")

        harness.processor._reserve_and_create_intent = AsyncMock(side_effect=_boom)  # type: ignore[method-assign]
        harness.db.update_intent_failed.side_effect = RuntimeError("db down")
        mocker.patch.object(
            harness.processor.logger, "critical", side_effect=RuntimeError("log down")
        )
        mocker.patch.object(
            harness.processor.logger, "error", side_effect=RuntimeError("log down")
        )

        result = await harness.processor.process(prediction, worker_id="w1")

        assert result["critical_failure"] is True
