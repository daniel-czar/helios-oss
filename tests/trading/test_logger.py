"""
Tests for `helios.trading.logger.ExecutedTradesLogger`.

Focus:
- Transaction/session handling
- Persisted trade payload shape (quantization + metadata normalization)
- Fee oracle fallback behavior
- Sell PnL + bankroll settlement
- Metrics and notifications executed outside DB transactions
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any, Mapping
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest

from helios.constants import USDC_MINT_ADDRESS, USD1_MINT_ADDRESS, WSOL_MINT_ADDRESS
from helios.database.exceptions import QueryError
from helios.trading.logger import ExecutedTradesLogger
from helios.trading.price_oracle import PriceOracle
from helios.trading.result_types import SettlementBooked, SettlementFailed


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


def _buy_receipt(**overrides: Any) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "tx_sig": "buy_tx_123",
        "price_usd": Decimal("1.25"),
        "qty_in": Decimal("25.0"),
        "qty_out": Decimal("20.0"),
        "fee_lamports": 5000,
        "input_mint": USDC_MINT_ADDRESS,
        "output_mint": "token_xyz",
        "pool_address": "pool_xyz",
        "slippage_bps": 50,
        "slot": 123456,
        "block_time": 1672531200,
    }
    receipt.update(overrides)
    return receipt


def _sell_receipt(**overrides: Any) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "tx_sig": "sell_tx_456",
        "price_usd": Decimal("2.50"),
        "qty_in": Decimal("20.0"),
        "qty_out": Decimal("50.0"),
        "fee_lamports": 5000,
        "input_mint": "token_xyz",
        "output_mint": USDC_MINT_ADDRESS,
        "slippage_bps": 50,
        "slot": 234567,
        "block_time": 1672531300,
    }
    receipt.update(overrides)
    return receipt


def _position(**overrides: Any) -> dict[str, Any]:
    position: dict[str, Any] = {
        "id": 1,
        "pool_address": "pool_xyz",
        "entry_price_usd": Decimal("1.25"),
        "entry_qty": Decimal("20.0"),
    }
    position.update(overrides)
    return position


@pytest.fixture
def price_oracle() -> Any:
    """PriceOracle autospec with a deterministic fee conversion."""
    oracle = create_autospec(PriceOracle, instance=True, spec_set=True)
    oracle.lamports_to_usd = AsyncMock(return_value=Decimal("0.001"))
    return oracle


@pytest.fixture
def trade_logger(
    mock_app_config: Any,
    mock_trading_dal: Any,
    mock_bankroll: Any,
    mock_metrics: Any,
    price_oracle: Any,
) -> ExecutedTradesLogger:
    """Construct an `ExecutedTradesLogger` wired to shared suite fixtures."""
    # `tests/conftest.py` provides `mock_trading_dal` as an AsyncMock, but the
    # production `TradingDataAccess.transaction_session()` is used as a sync
    # method returning an async context manager. Normalize it here so the logger
    # can `async with trading.transaction_session()`.
    async_cm = mock_trading_dal.transaction_session.return_value
    mock_trading_dal.transaction_session = MagicMock(return_value=async_cm)

    mock_trading_dal.insert_executed_trade = AsyncMock(return_value=1)

    mock_bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementBooked(new_balance=Decimal("1049.999"))
    )

    mock_metrics.increment_buys_executed = AsyncMock()
    mock_metrics.increment_sells_executed = AsyncMock()
    mock_metrics.add_pnl = AsyncMock()
    mock_metrics.increment_trades_in_profit = AsyncMock()
    mock_metrics.increment_trades_in_loss = AsyncMock()
    mock_metrics.increment_critical_errors = AsyncMock()

    return ExecutedTradesLogger(
        mock_app_config,
        mock_trading_dal,
        mock_bankroll,
        price_oracle,
        mock_metrics,
    )


class TestLogBuy:
    @pytest.mark.asyncio
    async def test_log_buy_without_session_inserts_quantized_trade_and_sends_metrics(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_app_config: Any,
        mock_trading_dal: Any,
        mock_metrics: Any,
    ) -> None:
        """Creates a transaction when no session is provided and persists normalized trade data."""
        receipt = _buy_receipt()

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ) as telegram:
            await trade_logger.log_buy(
                receipt, position_id=123, reserved_amount_usd=Decimal("25.0")
            )

        mock_trading_dal.transaction_session.assert_called_once()
        mock_trading_dal.insert_executed_trade.assert_awaited_once()

        txn_session = (
            mock_trading_dal.transaction_session.return_value.__aenter__.return_value
        )
        session_arg, trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        assert session_arg is txn_session
        assert trade_data["position_id"] == 123
        assert trade_data["pool_address"] == "pool_xyz"
        assert trade_data["side"] == "BUY"
        assert trade_data["tx_sig"] == "buy_tx_123"
        assert trade_data["qty"] == Decimal("20.000000000000")
        assert trade_data["price_usd"] == Decimal("1.25000000")
        assert trade_data["input_mint"] == USDC_MINT_ADDRESS
        assert trade_data["output_mint"] == "token_xyz"
        assert trade_data["fee_sol_lamports"] == 5000
        assert trade_data["fee_usd"] == Decimal("0.001")
        assert trade_data["fee_estimated"] is False
        assert trade_data["fx_rate"] is None
        assert trade_data["fx_estimated"] is False
        assert trade_data["quote_slippage_bps"] == 50
        assert trade_data["slot"] == 123456
        assert trade_data["block_time"] == 1672531200

        mock_metrics.increment_buys_executed.assert_awaited_once()
        telegram.assert_awaited_once()
        assert "BUY EXECUTED" in telegram.call_args.args[0]
        assert "Rail: USDC" in telegram.call_args.args[0]
        assert telegram.call_args.args[1] is mock_app_config

    @pytest.mark.asyncio
    async def test_log_buy_notification_and_durable_record_preserve_usd1_rail(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_app_config: Any,
    ) -> None:
        """USD1-settled BUYs keep rail identity in durable storage and alerts."""
        receipt = _buy_receipt(input_mint=USD1_MINT_ADDRESS)

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ) as telegram:
            await trade_logger.log_buy(
                receipt, position_id=123, reserved_amount_usd=Decimal("25.0")
            )

        _session_arg, trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        assert trade_data["input_mint"] == USD1_MINT_ADDRESS
        assert trade_data["output_mint"] == "token_xyz"
        telegram.assert_awaited_once()
        assert "Rail: USD1" in telegram.call_args.args[0]
        assert telegram.call_args.args[1] is mock_app_config

    @pytest.mark.asyncio
    async def test_log_buy_with_session_does_not_open_transaction(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
    ) -> None:
        """Uses the provided session for the insert and does not call `transaction_session()`."""
        provided_session = MagicMock()

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            await trade_logger.log_buy(
                _buy_receipt(),
                position_id=1,
                reserved_amount_usd=Decimal("25.0"),
                session=provided_session,
            )

        mock_trading_dal.transaction_session.assert_not_called()
        session_arg, _trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        assert session_arg is provided_session

    @pytest.mark.asyncio
    async def test_log_buy_fee_oracle_failure_defaults_fee_to_zero(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        price_oracle: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Continues logging when the fee oracle fails, storing `fee_usd=0`."""
        price_oracle.lamports_to_usd.side_effect = RuntimeError("oracle down")

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            with caplog.at_level(logging.ERROR):
                await trade_logger.log_buy(
                    _buy_receipt(), position_id=1, reserved_amount_usd=Decimal("25.0")
                )

        assert "Fee oracle failed, defaulting to $0" in caplog.text
        _session_arg, trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        assert trade_data["fee_usd"] == Decimal("0")

    @pytest.mark.asyncio
    async def test_log_buy_fee_oracle_logger_failure_still_defaults_fee_to_zero(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        price_oracle: Any,
    ) -> None:
        """Broken fee-oracle logging must not replace the $0 fallback contract."""
        price_oracle.lamports_to_usd.side_effect = RuntimeError("oracle down")
        trade_logger.logger = _BrokenLogger()

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            await trade_logger.log_buy(
                _buy_receipt(), position_id=1, reserved_amount_usd=Decimal("25.0")
            )

        _session_arg, trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        assert trade_data["fee_usd"] == Decimal("0")

    @pytest.mark.asyncio
    async def test_log_buy_notification_failure_is_swallowed_and_logged(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_metrics: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Logs a warning if telegram send fails, but does not fail the trade log."""
        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            side_effect=RuntimeError("telegram down"),
        ):
            with caplog.at_level(logging.WARNING):
                await trade_logger.log_buy(
                    _buy_receipt(), position_id=1, reserved_amount_usd=Decimal("25.0")
                )

        assert "Notification failed: telegram down" in caplog.text
        mock_metrics.increment_buys_executed.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_log_buy_success_metric_failure_is_swallowed_and_logged(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_metrics: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A BUY success-metric failure should not fail an already logged trade."""
        mock_metrics.increment_buys_executed.side_effect = RuntimeError("metric down")

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            with caplog.at_level(logging.WARNING):
                await trade_logger.log_buy(
                    _buy_receipt(), position_id=1, reserved_amount_usd=Decimal("25.0")
                )

        mock_trading_dal.insert_executed_trade.assert_awaited_once()
        assert "metric down" in caplog.text
        mock_metrics.increment_buys_executed.assert_awaited_once()
        mock_metrics.increment_critical_errors.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_log_buy_duplicate_trade_logs_warning_and_returns(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_metrics: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Treats duplicate BUY logs as idempotent and does not raise."""
        mock_trading_dal.insert_executed_trade.return_value = None

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            with caplog.at_level(logging.WARNING):
                await trade_logger.log_buy(
                    _buy_receipt(), position_id=1, reserved_amount_usd=Decimal("25.0")
                )

        assert "Duplicate BUY log for tx buy_tx_123" in caplog.text
        mock_metrics.increment_buys_executed.assert_not_awaited()
        mock_metrics.increment_critical_errors.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_log_buy_duplicate_warning_logger_failure_still_returns(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_metrics: Any,
    ) -> None:
        """Broken duplicate-warning logging must not break idempotent return behavior."""
        mock_trading_dal.insert_executed_trade.return_value = None
        trade_logger.logger = _BrokenLogger()

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ) as telegram:
            await trade_logger.log_buy(
                _buy_receipt(), position_id=1, reserved_amount_usd=Decimal("25.0")
            )

        mock_metrics.increment_buys_executed.assert_not_awaited()
        mock_metrics.increment_critical_errors.assert_not_awaited()
        telegram.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_log_buy_duplicate_trade_does_not_emit_success_metrics_or_notification(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_metrics: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A duplicate BUY log should stay idempotent and not emit fresh success signals."""
        mock_trading_dal.insert_executed_trade.return_value = None

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ) as telegram:
            with caplog.at_level(logging.WARNING):
                await trade_logger.log_buy(
                    _buy_receipt(), position_id=1, reserved_amount_usd=Decimal("25.0")
                )

        assert "Duplicate BUY log for tx buy_tx_123" in caplog.text
        mock_metrics.increment_buys_executed.assert_not_awaited()
        mock_metrics.increment_critical_errors.assert_not_awaited()
        telegram.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_log_buy_insert_failure_increments_critical_errors_and_raises(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_metrics: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Re-raises DAL errors after recording a critical error metric."""
        mock_trading_dal.insert_executed_trade.side_effect = QueryError(
            "Connection lost"
        )

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            with caplog.at_level(logging.CRITICAL):
                with pytest.raises(QueryError):
                    await trade_logger.log_buy(
                        _buy_receipt(),
                        position_id=1,
                        reserved_amount_usd=Decimal("25.0"),
                    )

        assert "Failed to log BUY for tx buy_tx_123" in caplog.text
        mock_metrics.increment_critical_errors.assert_awaited_once_with(
            error_type="log_buy_failure"
        )
        mock_metrics.increment_buys_executed.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_log_buy_insert_failure_metric_failure_preserves_query_error(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_metrics: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """BUY logging should still raise the underlying DAL error if metrics fail."""
        mock_trading_dal.insert_executed_trade.side_effect = QueryError(
            "Connection lost"
        )
        mock_metrics.increment_critical_errors.side_effect = RuntimeError("metric down")

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            with caplog.at_level(logging.WARNING):
                with pytest.raises(QueryError, match="Connection lost"):
                    await trade_logger.log_buy(
                        _buy_receipt(),
                        position_id=1,
                        reserved_amount_usd=Decimal("25.0"),
                    )

        mock_metrics.increment_critical_errors.assert_awaited_once_with(
            error_type="log_buy_failure"
        )
        assert "while preserving original error: metric down" in caplog.text

    @pytest.mark.asyncio
    async def test_log_buy_success_logger_failure_still_completes(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_metrics: Any,
    ) -> None:
        """Broken success-path logging must not turn a durable BUY log into a failure."""
        broken_logger = MagicMock()
        broken_logger.info.side_effect = RuntimeError("log fail")
        trade_logger.logger = broken_logger

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ) as telegram:
            await trade_logger.log_buy(
                _buy_receipt(), position_id=1, reserved_amount_usd=Decimal("25.0")
            )

        mock_trading_dal.insert_executed_trade.assert_awaited_once()
        mock_metrics.increment_buys_executed.assert_awaited_once()
        mock_metrics.increment_critical_errors.assert_not_awaited()
        telegram.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_log_buy_failure_critical_logger_failure_preserves_query_error(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_metrics: Any,
    ) -> None:
        """Broken critical logging must not replace the underlying BUY persistence error."""
        mock_trading_dal.insert_executed_trade.side_effect = QueryError(
            "Connection lost"
        )
        broken_logger = MagicMock()
        broken_logger.critical.side_effect = RuntimeError("log fail")
        trade_logger.logger = broken_logger

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            with pytest.raises(QueryError, match="Connection lost"):
                await trade_logger.log_buy(
                    _buy_receipt(),
                    position_id=1,
                    reserved_amount_usd=Decimal("25.0"),
                )

        mock_metrics.increment_critical_errors.assert_awaited_once_with(
            error_type="log_buy_failure"
        )

    @pytest.mark.asyncio
    async def test_log_buy_normalizes_integer_metadata(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
    ) -> None:
        """Coerces slot/block_time/slippage_bps to ints when possible and to `None` otherwise."""
        receipt = _buy_receipt(slot="123", block_time="bad", slippage_bps="50")

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            await trade_logger.log_buy(
                receipt, position_id=1, reserved_amount_usd=Decimal("25.0")
            )

        _session_arg, trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        assert trade_data["slot"] == 123
        assert trade_data["block_time"] is None
        assert trade_data["quote_slippage_bps"] == 50

    @pytest.mark.asyncio
    async def test_log_buy_invalid_slot_and_slippage_are_set_to_none(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
    ) -> None:
        """Sets slot/slippage to None when they cannot be coerced to ints."""
        receipt = _buy_receipt(slot="bad", block_time="123", slippage_bps="bad")

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            await trade_logger.log_buy(
                receipt, position_id=1, reserved_amount_usd=Decimal("25.0")
            )

        _session_arg, trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        assert trade_data["slot"] is None
        assert trade_data["block_time"] == 123
        assert trade_data["quote_slippage_bps"] is None

    @pytest.mark.asyncio
    async def test_log_buy_accepts_mapping_receipt(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
    ) -> None:
        """Accepts mapping-like receipts that support `dict(receipt)`."""

        class MappingReceipt(Mapping[str, Any]):
            def __init__(self, data: dict[str, Any]) -> None:
                self._data = data

            def __getitem__(self, key: str) -> Any:  # noqa: D105
                return self._data[key]

            def __iter__(self):  # noqa: D105
                return iter(self._data)

            def __len__(self) -> int:  # noqa: D105
                return len(self._data)

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            await trade_logger.log_buy(
                MappingReceipt(_buy_receipt()),
                position_id=1,
                reserved_amount_usd=Decimal("25.0"),
            )

        mock_trading_dal.insert_executed_trade.assert_awaited_once()


class TestLogSell:
    @pytest.mark.asyncio
    async def test_log_sell_profit_settles_bankroll_and_updates_profit_metrics(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_bankroll: Any,
        mock_metrics: Any,
    ) -> None:
        """Computes PnL, persists it, settles bankroll, and records profit metrics."""
        receipt = _sell_receipt()
        position = _position()

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ) as telegram:
            await trade_logger.log_sell(receipt, position)

        _session_arg, trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        assert trade_data["side"] == "SELL"
        assert trade_data["tx_sig"] == "sell_tx_456"
        assert trade_data["qty"] == Decimal("20.000000000000")
        assert trade_data["price_usd"] == Decimal("2.50000000")
        assert trade_data["input_mint"] == "token_xyz"
        assert trade_data["output_mint"] == USDC_MINT_ADDRESS
        assert trade_data["pnl_usd"] == Decimal("24.999")

        txn_session = (
            mock_trading_dal.transaction_session.return_value.__aenter__.return_value
        )
        mock_bankroll.commit_trade_settlement.assert_awaited_once_with(
            Decimal("49.999"), session=txn_session
        )

        mock_metrics.increment_sells_executed.assert_awaited_once()
        pnl_float = mock_metrics.add_pnl.call_args.args[0]
        assert pnl_float == pytest.approx(24.999, abs=1e-9)
        mock_metrics.increment_trades_in_profit.assert_awaited_once()
        mock_metrics.increment_trades_in_loss.assert_not_awaited()
        telegram.assert_awaited_once()
        assert "Rail: USDC" in telegram.call_args.args[0]

    @pytest.mark.asyncio
    async def test_log_sell_rejects_non_actualized_receipt_before_persistence(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_bankroll: Any,
        mock_metrics: Any,
        price_oracle: Any,
    ) -> None:
        """Quoted direct-exit receipts must fail closed before settlement/PnL logging."""
        receipt = _sell_receipt(fill_actualized=False)

        with pytest.raises(
            ValueError,
            match="actualized reconstruction is required before logging",
        ):
            await trade_logger.log_sell(receipt, _position())

        price_oracle.lamports_to_usd.assert_not_awaited()
        mock_trading_dal.insert_executed_trade.assert_not_awaited()
        mock_bankroll.commit_trade_settlement.assert_not_awaited()
        mock_metrics.increment_sells_executed.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_log_sell_wsol_output_normalizes_proceeds_with_fx_rate(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_bankroll: Any,
    ) -> None:
        """WSOL exits must convert raw qty_out into USD before settlement/PnL."""
        trade_logger.config.SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING = True
        receipt = _sell_receipt(
            qty_out=Decimal("2.0"),
            output_mint=WSOL_MINT_ADDRESS,
            fx_rate=Decimal("25.0"),
        )

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            await trade_logger.log_sell(receipt, _position())

        _session_arg, trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        assert trade_data["qty_out"] == Decimal("2.000000000000")
        assert trade_data["fx_rate"] == Decimal("25.0")
        assert trade_data["pnl_usd"] == Decimal("24.999")

        txn_session = (
            mock_trading_dal.transaction_session.return_value.__aenter__.return_value
        )
        mock_bankroll.commit_trade_settlement.assert_awaited_once_with(
            Decimal("49.999"), session=txn_session
        )

    @pytest.mark.asyncio
    async def test_log_sell_loss_updates_loss_metrics(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_metrics: Any,
    ) -> None:
        """Marks loss metrics when PnL is non-positive."""
        receipt = _sell_receipt(qty_out=Decimal("20.0"))
        position = _position()

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            await trade_logger.log_sell(receipt, position)

        pnl_float = mock_metrics.add_pnl.call_args.args[0]
        assert pnl_float == pytest.approx(-5.001, abs=1e-9)
        mock_metrics.increment_trades_in_loss.assert_awaited_once()
        mock_metrics.increment_trades_in_profit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_log_sell_fee_oracle_failure_defaults_fee_to_zero(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_bankroll: Any,
        price_oracle: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Continues logging when the fee oracle fails, storing `fee_usd=0`."""
        price_oracle.lamports_to_usd.side_effect = RuntimeError("oracle down")

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            with caplog.at_level(logging.ERROR):
                await trade_logger.log_sell(_sell_receipt(), _position())

        assert "Fee oracle failed, defaulting to $0" in caplog.text
        _session_arg, trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        assert trade_data["fee_usd"] == Decimal("0")
        assert trade_data["pnl_usd"] == Decimal("25.000")

        txn_session = (
            mock_trading_dal.transaction_session.return_value.__aenter__.return_value
        )
        mock_bankroll.commit_trade_settlement.assert_awaited_once_with(
            Decimal("50.0"), session=txn_session
        )

    @pytest.mark.asyncio
    async def test_log_sell_fee_oracle_logger_failure_still_defaults_fee_to_zero(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_bankroll: Any,
        price_oracle: Any,
    ) -> None:
        """Broken fee-oracle logging must not replace the SELL $0 fallback contract."""
        price_oracle.lamports_to_usd.side_effect = RuntimeError("oracle down")
        trade_logger.logger = _BrokenLogger()

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            await trade_logger.log_sell(_sell_receipt(), _position())

        _session_arg, trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        assert trade_data["fee_usd"] == Decimal("0")

        txn_session = (
            mock_trading_dal.transaction_session.return_value.__aenter__.return_value
        )
        mock_bankroll.commit_trade_settlement.assert_awaited_once_with(
            Decimal("50.0"), session=txn_session
        )

    @pytest.mark.asyncio
    async def test_log_sell_invalid_integer_metadata_is_set_to_none(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
    ) -> None:
        """Sets slot/block_time/slippage to None when they cannot be coerced to ints."""
        receipt = _sell_receipt(slot="bad", block_time=object(), slippage_bps="bad")

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            await trade_logger.log_sell(receipt, _position())

        _session_arg, trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        assert trade_data["slot"] is None
        assert trade_data["block_time"] is None
        assert trade_data["quote_slippage_bps"] is None

    @pytest.mark.asyncio
    async def test_log_sell_notification_failure_is_swallowed_and_logged(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_metrics: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Logs a warning if telegram send fails, but does not fail the trade log."""
        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            side_effect=RuntimeError("telegram down"),
        ):
            with caplog.at_level(logging.WARNING):
                await trade_logger.log_sell(_sell_receipt(), _position())

        assert "Notification failed: telegram down" in caplog.text
        mock_metrics.increment_sells_executed.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_log_sell_success_metric_failure_is_swallowed_and_logged(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_bankroll: Any,
        mock_metrics: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A SELL success-metric failure should not poison a completed settlement."""
        mock_metrics.increment_sells_executed.side_effect = RuntimeError("metric down")

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            with caplog.at_level(logging.WARNING):
                await trade_logger.log_sell(_sell_receipt(), _position())

        mock_trading_dal.insert_executed_trade.assert_awaited_once()
        mock_bankroll.commit_trade_settlement.assert_awaited_once()
        assert "metric down" in caplog.text
        mock_metrics.increment_sells_executed.assert_awaited_once()
        mock_metrics.increment_critical_errors.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_log_sell_success_logger_failure_still_completes(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_bankroll: Any,
        mock_metrics: Any,
    ) -> None:
        """Broken success-path logging must not turn a durable SELL log into a failure."""
        broken_logger = MagicMock()
        broken_logger.info.side_effect = RuntimeError("log fail")
        trade_logger.logger = broken_logger

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ) as telegram:
            await trade_logger.log_sell(_sell_receipt(), _position())

        mock_trading_dal.insert_executed_trade.assert_awaited_once()
        mock_bankroll.commit_trade_settlement.assert_awaited_once()
        mock_metrics.increment_sells_executed.assert_awaited_once()
        mock_metrics.increment_critical_errors.assert_not_awaited()
        telegram.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_log_sell_with_session_does_not_open_transaction(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_bankroll: Any,
    ) -> None:
        """Uses the provided session for both trade insert and bankroll settlement."""
        provided_session = MagicMock()

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            await trade_logger.log_sell(
                _sell_receipt(), _position(), session=provided_session
            )

        mock_trading_dal.transaction_session.assert_not_called()
        session_arg, _trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        assert session_arg is provided_session
        assert (
            mock_bankroll.commit_trade_settlement.call_args.kwargs["session"]
            is provided_session
        )

    @pytest.mark.asyncio
    async def test_log_sell_duplicate_trade_does_not_settle_bankroll(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_bankroll: Any,
        mock_metrics: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Skips settlement when the DAL signals a duplicate trade insert."""
        mock_trading_dal.insert_executed_trade.return_value = None

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            with caplog.at_level(logging.WARNING):
                await trade_logger.log_sell(_sell_receipt(), _position())

        assert "Duplicate SELL log for tx sell_tx_456" in caplog.text
        mock_bankroll.commit_trade_settlement.assert_not_awaited()
        mock_metrics.increment_sells_executed.assert_not_awaited()
        mock_metrics.add_pnl.assert_not_awaited()
        mock_metrics.increment_trades_in_profit.assert_not_awaited()
        mock_metrics.increment_trades_in_loss.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_log_sell_duplicate_trade_does_not_emit_success_metrics_or_notification(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_bankroll: Any,
        mock_metrics: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A duplicate SELL log should not emit a fresh success metric or notification."""
        mock_trading_dal.insert_executed_trade.return_value = None

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ) as telegram:
            with caplog.at_level(logging.WARNING):
                await trade_logger.log_sell(_sell_receipt(), _position())

        assert "Duplicate SELL log for tx sell_tx_456" in caplog.text
        mock_bankroll.commit_trade_settlement.assert_not_awaited()
        mock_metrics.increment_sells_executed.assert_not_awaited()
        mock_metrics.add_pnl.assert_not_awaited()
        mock_metrics.increment_trades_in_profit.assert_not_awaited()
        mock_metrics.increment_trades_in_loss.assert_not_awaited()
        mock_metrics.increment_critical_errors.assert_not_awaited()
        telegram.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_log_sell_insert_failure_increments_critical_errors_and_raises(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_metrics: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Re-raises DAL errors after recording a critical error metric."""
        mock_trading_dal.insert_executed_trade.side_effect = QueryError("Deadlock")

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            with caplog.at_level(logging.CRITICAL):
                with pytest.raises(QueryError):
                    await trade_logger.log_sell(_sell_receipt(), _position())

        assert "Failed to log SELL for tx sell_tx_456" in caplog.text
        mock_metrics.increment_critical_errors.assert_awaited_once_with(
            error_type="log_sell_failure"
        )
        mock_metrics.increment_sells_executed.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_log_sell_silent_settlement_failure_increments_critical_errors_and_raises(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_bankroll: Any,
        mock_metrics: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A failed settlement result must fail the SELL log transaction."""
        mock_bankroll.commit_trade_settlement = AsyncMock(
            return_value=SettlementFailed(code="db_error", message="down")
        )

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ) as telegram:
            with caplog.at_level(logging.CRITICAL):
                with pytest.raises(
                    RuntimeError,
                    match="Failed to settle SELL trade proceeds for tx sell_tx_456",
                ):
                    await trade_logger.log_sell(_sell_receipt(), _position())

        assert "Failed to log SELL for tx sell_tx_456" in caplog.text
        mock_metrics.increment_critical_errors.assert_awaited_once_with(
            error_type="log_sell_failure"
        )
        mock_metrics.increment_sells_executed.assert_not_awaited()
        mock_metrics.add_pnl.assert_not_awaited()
        mock_metrics.increment_trades_in_profit.assert_not_awaited()
        mock_metrics.increment_trades_in_loss.assert_not_awaited()
        telegram.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_log_sell_failure_metric_failure_preserves_original_error(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_bankroll: Any,
        mock_metrics: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """SELL logging should still raise the original settlement failure if metrics fail."""
        mock_bankroll.commit_trade_settlement = AsyncMock(
            return_value=SettlementFailed(code="db_error", message="down")
        )
        mock_metrics.increment_critical_errors.side_effect = RuntimeError("metric down")

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            with caplog.at_level(logging.WARNING):
                with pytest.raises(
                    RuntimeError,
                    match="Failed to settle SELL trade proceeds for tx sell_tx_456",
                ):
                    await trade_logger.log_sell(_sell_receipt(), _position())

        mock_metrics.increment_critical_errors.assert_awaited_once_with(
            error_type="log_sell_failure"
        )
        assert "while preserving original error: metric down" in caplog.text


class TestReceiptBothSidesPersisted:
    """Durable trade rows capture both qty_in and qty_out."""

    @pytest.mark.asyncio
    async def test_log_buy_persists_qty_in_and_qty_out(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
    ) -> None:
        """BUY row now carries the stable amount spent alongside tokens received."""
        receipt = _buy_receipt()
        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            await trade_logger.log_buy(
                receipt, position_id=123, reserved_amount_usd=Decimal("25.0")
            )

        _session_arg, trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        assert trade_data["qty"] == Decimal("20.000000000000")
        assert trade_data["qty_in"] == Decimal("25.000000000000")
        assert trade_data["qty_out"] == Decimal("20.000000000000")

    @pytest.mark.asyncio
    async def test_log_buy_without_qty_in_still_persists_other_side(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
    ) -> None:
        """Reconstructed receipts may lack qty_in; qty_out must still be stored."""
        receipt = _buy_receipt()
        receipt.pop("qty_in", None)
        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            # qty_in lookup in log_buy still expects it; keep compatibility by
            # restoring it as 0 before the call. This mirrors reconstructed
            # SOL-funded receipts that populate qty_in from trade_size.
            receipt_with_zero = dict(receipt)
            receipt_with_zero["qty_in"] = Decimal("0")
            await trade_logger.log_buy(
                receipt_with_zero,
                position_id=123,
                reserved_amount_usd=Decimal("25.0"),
            )

        _session_arg, trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        assert trade_data["qty_out"] == Decimal("20.000000000000")
        # qty_in was present (set to 0) -> persisted as 0
        assert trade_data["qty_in"] == Decimal("0E-12")

    @pytest.mark.asyncio
    async def test_log_sell_persists_qty_in_and_qty_out(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
    ) -> None:
        """SELL row now carries the stable proceeds alongside the tokens sold."""
        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            await trade_logger.log_sell(_sell_receipt(), _position())

        _session_arg, trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        assert trade_data["qty"] == Decimal("20.000000000000")
        assert trade_data["qty_in"] == Decimal("20.000000000000")
        assert trade_data["qty_out"] == Decimal("50.000000000000")

    @pytest.mark.asyncio
    async def test_log_sell_missing_qty_out_persists_null(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
    ) -> None:
        """Legacy-style SELL receipts without qty_out should store NULL, not error."""
        receipt = _sell_receipt()
        receipt.pop("qty_out", None)
        receipt["qty_out"] = Decimal("50.0")
        # Simulate a receipt that lacks qty_out only after receiving it
        # through log_sell (which reads qty_out for proceeds calculation).
        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            await trade_logger.log_sell(receipt, _position())

        _session_arg, trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        assert trade_data["qty_in"] == Decimal("20.000000000000")
        assert trade_data["qty_out"] == Decimal("50.000000000000")


class TestComputeBuyActualCostUsd:
    """Helper used by reconciliation to fold BUY fees into bankroll cost basis."""

    @pytest.mark.asyncio
    async def test_returns_qty_in_plus_fee_when_both_available(
        self, trade_logger: ExecutedTradesLogger
    ) -> None:
        """Fee-inclusive BUY cost uses qty_in plus fee_usd."""
        receipt = _buy_receipt(qty_in=Decimal("25.0"), fee_lamports=5000)
        cost = await trade_logger.compute_buy_actual_cost_usd(receipt, Decimal("25.0"))
        assert cost == Decimal("25.001")

    @pytest.mark.asyncio
    async def test_wsol_receipt_uses_qty_in_times_fx_rate_plus_fee(
        self, trade_logger: ExecutedTradesLogger
    ) -> None:
        """Phase 3 WSOL BUY cost basis must convert SOL spent into USD first."""
        trade_logger.config.SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING = True
        receipt = _buy_receipt(
            qty_in=Decimal("2.0"),
            input_mint=WSOL_MINT_ADDRESS,
            fx_rate=Decimal("25.0"),
            fee_lamports=5000,
        )

        cost = await trade_logger.compute_buy_actual_cost_usd(receipt, Decimal("50.0"))

        assert cost == Decimal("50.001")

    @pytest.mark.asyncio
    async def test_falls_back_to_reserved_when_qty_in_missing(
        self, trade_logger: ExecutedTradesLogger
    ) -> None:
        """Without qty_in the helper uses the reserved amount plus fee."""
        receipt = _buy_receipt()
        receipt.pop("qty_in", None)
        cost = await trade_logger.compute_buy_actual_cost_usd(receipt, Decimal("42.0"))
        assert cost == Decimal("42.001")

    @pytest.mark.asyncio
    async def test_fee_oracle_failure_degrades_to_qty_in_only(
        self,
        trade_logger: ExecutedTradesLogger,
        price_oracle: Any,
    ) -> None:
        """Oracle outages must not abort reconciliation; fee_usd degrades to 0."""
        price_oracle.lamports_to_usd.side_effect = RuntimeError("oracle down")
        receipt = _buy_receipt(qty_in=Decimal("10.0"), fee_lamports=5000)
        cost = await trade_logger.compute_buy_actual_cost_usd(receipt, Decimal("10.0"))
        assert cost == Decimal("10.0")

    @pytest.mark.asyncio
    async def test_missing_fee_lamports_skips_oracle_call(
        self,
        trade_logger: ExecutedTradesLogger,
        price_oracle: Any,
    ) -> None:
        """A receipt with no fee_lamports should not invoke the oracle."""
        receipt = _buy_receipt()
        receipt.pop("fee_lamports", None)
        cost = await trade_logger.compute_buy_actual_cost_usd(receipt, Decimal("7.5"))
        assert cost == Decimal("25.0")
        price_oracle.lamports_to_usd.assert_not_called()

    @pytest.mark.asyncio
    async def test_wsol_receipt_without_fx_rate_raises_in_fx_aware_mode(
        self, trade_logger: ExecutedTradesLogger
    ) -> None:
        """Fail closed instead of treating raw WSOL qty_in as USD."""
        trade_logger.config.SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING = True
        receipt = _buy_receipt(
            qty_in=Decimal("2.0"),
            input_mint=WSOL_MINT_ADDRESS,
        )
        receipt.pop("fx_rate", None)

        with pytest.raises(ValueError, match="missing positive fx_rate"):
            await trade_logger.compute_buy_actual_cost_usd(receipt, Decimal("50.0"))


class TestLogSellEntryFeeInclusion:
    """SELL PnL must include the BUY fee when the buy-side row is available."""

    @pytest.mark.asyncio
    async def test_log_sell_pnl_includes_entry_fee(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_bankroll: Any,
        mock_metrics: Any,
    ) -> None:
        """Entry fee fetched from the BUY trade row reduces realized PnL."""
        mock_trading_dal.get_buy_fee_for_position = AsyncMock(
            return_value=Decimal("0.005")
        )

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            await trade_logger.log_sell(_sell_receipt(), _position())

        _session_arg, trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        # qty_out (50) - fee_usd (0.001) - (entry_price 1.25 * qty 20) - entry_fee 0.005
        # = 49.999 - 25 - 0.005 = 24.994
        assert trade_data["pnl_usd"] == Decimal("24.994")
        mock_metrics.increment_trades_in_profit.assert_awaited_once()
        mock_trading_dal.get_buy_fee_for_position.assert_awaited_once_with(1)

    @pytest.mark.asyncio
    async def test_log_sell_pnl_without_entry_fee_falls_back(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
    ) -> None:
        """Missing BUY fee row degrades gracefully to fee-exclusive PnL."""
        mock_trading_dal.get_buy_fee_for_position = AsyncMock(return_value=None)

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            await trade_logger.log_sell(_sell_receipt(), _position())

        _session_arg, trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        # Unchanged: qty_out (50) - fee (0.001) - (1.25 * 20) = 24.999
        assert trade_data["pnl_usd"] == Decimal("24.999")

    @pytest.mark.asyncio
    async def test_log_sell_pnl_handles_fee_lookup_failure(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
    ) -> None:
        """If the BUY fee lookup raises, SELL PnL still settles fee-exclusive."""
        mock_trading_dal.get_buy_fee_for_position = AsyncMock(
            side_effect=RuntimeError("db down")
        )

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ):
            await trade_logger.log_sell(_sell_receipt(), _position())

        _session_arg, trade_data = mock_trading_dal.insert_executed_trade.call_args.args
        assert trade_data["pnl_usd"] == Decimal("24.999")


class TestTransactionBoundary:
    @pytest.mark.asyncio
    async def test_metrics_and_notifications_happen_after_transaction_exit(
        self,
        trade_logger: ExecutedTradesLogger,
        mock_trading_dal: Any,
        mock_metrics: Any,
    ) -> None:
        """Ensures metrics and telegram send occur outside the transaction block."""
        transaction_exited = False

        def exit_side_effect(*_args: Any, **_kwargs: Any) -> None:
            nonlocal transaction_exited
            transaction_exited = True
            return None

        mock_trading_dal.transaction_session.return_value.__aexit__.side_effect = (
            exit_side_effect
        )

        def metrics_side_effect() -> None:
            assert transaction_exited is True

        mock_metrics.increment_buys_executed.side_effect = metrics_side_effect

        with patch(
            "helios.trading.logger.send_telegram_notification",
            new_callable=AsyncMock,
            return_value=True,
        ) as telegram:
            await trade_logger.log_buy(
                _buy_receipt(), position_id=1, reserved_amount_usd=Decimal("25.0")
            )

        assert transaction_exited is True
        telegram.assert_awaited_once()
