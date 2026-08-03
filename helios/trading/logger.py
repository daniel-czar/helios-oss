# helios/trading/logger.py
from collections.abc import Awaitable, Callable, Mapping
import logging
from decimal import Decimal
from typing import Any, Optional

from helios.config import AppConfig
from helios.constants import (
    USDC_MINT_ADDRESS,
    USDT_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.database.trading import TradingDataAccess
from helios.monitoring.monitoring_utils import send_telegram_notification
from helios.trading.bankroll import BankrollManager
from helios.trading.executor import TradeReceipt
from helios.trading.fx_accounting import (
    decimal_from_value,
    is_wsol_buy_receipt,
    is_wsol_sell_receipt,
)
from helios.trading.metrics import TradingMetricsManager
from helios.trading.price_oracle import PriceOracle
from helios.trading.result_types import SettlementBooked


class ExecutedTradesLogger:
    """Handles the logging of executed trades to the database and notifications.

    This class is responsible for the "reconciliation" step after a trade has
    been executed. It records the trade details, calculates P&L for sells,
    updates the bankroll, and sends out notifications.
    """

    def __init__(
        self,
        config: AppConfig,
        trading: TradingDataAccess,
        bankroll: BankrollManager,
        price_oracle: PriceOracle,
        metrics: TradingMetricsManager,
    ):
        """Initialize the trade logger.

        Args:
            config: The application configuration object.
            trading: Trading data access for writing trade records.
            bankroll: The bankroll manager for settling funds.
            price_oracle: Used to convert transaction fees to USD.
            metrics: The metrics manager for tracking trade stats.
        """
        self.config = config
        self.trading = trading
        self.bankroll = bankroll
        self.price_oracle = price_oracle
        self.metrics = metrics
        self.logger = logging.getLogger(self.__class__.__name__)

    def _log_best_effort(
        self,
        method_name: str,
        message: str,
        *args: Any,
        exc_info: Any | None = None,
    ) -> None:
        """Emit a log message without letting logger failures alter trade flow."""

        try:
            method = getattr(self.logger, method_name)
            if exc_info is None:
                method(message, *args)
            else:
                method(message, *args, exc_info=exc_info)
        except Exception:
            pass

    @staticmethod
    def _receipt_mint(receipt: Mapping[str, Any], key: str) -> str | None:
        """Extract an optional mint string from a receipt-like payload."""
        mint_value = receipt.get(key)
        if isinstance(mint_value, str) and mint_value:
            return mint_value
        return None

    @staticmethod
    def _settlement_rail_label(mint_address: str | None) -> str:
        """Return a short operator-facing label for a settlement rail."""
        if mint_address == USDC_MINT_ADDRESS:
            return "USDC"
        if mint_address == USDT_MINT_ADDRESS:
            return "USDT"
        if mint_address == USD1_MINT_ADDRESS:
            return "USD1"
        if mint_address == WSOL_MINT_ADDRESS:
            return "SOL"
        if mint_address is None:
            return "unknown"
        return mint_address

    def _fx_aware_accounting_enabled(self) -> bool:
        """Return whether Phase 3 WSOL accounting is enabled."""
        return bool(
            getattr(self.config, "SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING", False)
        )

    @staticmethod
    def _require_positive_fx_rate(
        receipt: Mapping[str, Any], *, context: str
    ) -> Decimal:
        """Return a positive FX rate or raise for unsafe WSOL accounting."""
        fx_rate = decimal_from_value(receipt.get("fx_rate"))
        if fx_rate is None or fx_rate <= Decimal("0"):
            raise ValueError(f"WSOL {context} receipt missing positive fx_rate")
        return fx_rate

    def _gross_buy_cost_usd(
        self, receipt: Mapping[str, Any], reserved_amount_usd: Decimal
    ) -> Decimal:
        """Return BUY gross cost before adding fee_usd."""
        qty_in = decimal_from_value(receipt.get("qty_in"))
        if qty_in is None:
            return Decimal(str(reserved_amount_usd))
        if self._fx_aware_accounting_enabled() and is_wsol_buy_receipt(receipt):
            return qty_in * self._require_positive_fx_rate(receipt, context="BUY")
        return qty_in

    def _gross_sell_proceeds_usd(self, receipt: Mapping[str, Any]) -> Decimal:
        """Return SELL gross proceeds before subtracting fee_usd."""
        qty_out = decimal_from_value(receipt.get("qty_out"))
        if qty_out is None:
            raise ValueError("SELL receipt missing qty_out")
        if self._fx_aware_accounting_enabled() and is_wsol_sell_receipt(receipt):
            return qty_out * self._require_positive_fx_rate(receipt, context="SELL")
        return qty_out

    async def _emit_success_metric_best_effort(
        self,
        metric_name: str,
        tx_sig: str,
        emit_metric: Callable[[], Awaitable[object]],
    ) -> None:
        """Emit post-success observability without poisoning durable trade state."""
        try:
            await emit_metric()
        except Exception as exc:
            self._log_best_effort(
                "warning",
                "Failed to record %s for tx %s after durable trade success: %s",
                metric_name,
                tx_sig,
                exc,
            )

    async def _emit_failure_metric_best_effort(
        self,
        metric_name: str,
        tx_sig: str,
        emit_metric: Callable[[], Awaitable[object]],
    ) -> None:
        """Emit failure-path observability without masking the original error."""
        try:
            await emit_metric()
        except Exception as exc:
            self._log_best_effort(
                "warning",
                "Failed to record %s for tx %s while preserving original error: %s",
                metric_name,
                tx_sig,
                exc,
            )

    async def _lookup_entry_fee_usd(self, position_id: Optional[int]) -> Decimal:
        """Return the BUY-side fee for the given position, or ``Decimal("0")``.

        Best-effort: any exception, missing row, or non-numeric value resolves
        to zero so SELL PnL degrades to fee-exclusive rather than failing.
        """
        if position_id is None:
            return Decimal("0")
        try:
            fee = await self.trading.get_buy_fee_for_position(position_id)
        except Exception as e:
            self._log_best_effort(
                "error",
                "Failed to fetch BUY fee for position %s: %s",
                position_id,
                e,
            )
            return Decimal("0")
        if isinstance(fee, Decimal):
            return fee
        if fee is None:
            return Decimal("0")
        try:
            return Decimal(str(fee))
        except Exception:
            return Decimal("0")

    async def compute_buy_fee_usd(self, receipt: dict[str, Any]) -> Decimal:
        """Convert the BUY receipt's ``fee_lamports`` to USD via the price oracle.

        Returns ``Decimal("0")`` if ``fee_lamports`` is missing or the oracle
        fails — the same best-effort policy used by the log path.
        """
        fee_lamports = receipt.get("fee_lamports")
        if fee_lamports is None:
            return Decimal("0")
        try:
            return await self.price_oracle.lamports_to_usd(fee_lamports)
        except Exception as e:
            self._log_best_effort("error", f"Fee oracle failed, defaulting to $0: {e}")
            return Decimal("0")

    async def compute_buy_actual_cost_usd(
        self, receipt: dict[str, Any], reserved_amount_usd: Decimal
    ) -> Decimal:
        """Return the fee-inclusive USD cost for a BUY receipt.

        Uses ``qty_in`` when present (the confirmed stable amount spent) and
        falls back to ``reserved_amount_usd`` when ``qty_in`` is absent.
        """
        fee_usd = await self.compute_buy_fee_usd(receipt)
        return self._gross_buy_cost_usd(receipt, reserved_amount_usd) + fee_usd

    async def log_buy(
        self,
        receipt: dict[str, Any],
        position_id: int,
        reserved_amount_usd: Decimal,
        session: Optional[Any] = None,
    ) -> None:
        """Log a successful buy execution.

        Args:
            receipt: The `TradeReceipt` from the executor.
            position_id: The database ID of the newly created `open_positions` record.
            reserved_amount_usd: The amount of capital that was reserved for this trade.
            session: An optional database transaction session for atomic logging.
        """
        # Calculate values needed for both DB operations and notifications.
        # Use the fee-inclusive helper so reconstructed
        # receipts without qty_in degrade gracefully to the reserved amount
        # instead of raising a KeyError mid-transaction.
        fee_usd = await self.compute_buy_fee_usd(receipt)
        actual_cost_usd = await self.compute_buy_actual_cost_usd(
            receipt, reserved_amount_usd
        )

        # Attach derived values to receipt for downstream logging
        # (FX-related fields may already be present for SOL-quoted routes)
        receipt = dict(receipt)
        receipt.setdefault("fee_usd", fee_usd)

        # Use provided session or create a new one
        should_create_transaction = session is None
        txn_session = session if session else None

        if should_create_transaction:
            async with self.trading.transaction_session() as txn_session:
                trade_logged = await self._execute_buy_log(
                    txn_session,
                    receipt,
                    position_id,
                    reserved_amount_usd,
                    actual_cost_usd,
                )
        else:
            trade_logged = await self._execute_buy_log(
                session,
                receipt,
                position_id,
                reserved_amount_usd,
                actual_cost_usd,
            )

        if not trade_logged:
            return

        # Update metrics and send notification (outside transaction)
        tx_sig = str(receipt.get("tx_sig", "unknown"))
        await self._emit_success_metric_best_effort(
            "BUY execution metric",
            tx_sig,
            self.metrics.increment_buys_executed,
        )
        pool_address = receipt.get("pool_address", "unknown")
        settlement_label = self._settlement_rail_label(
            self._receipt_mint(receipt, "input_mint")
        )
        alert_msg = (
            f"🔵 BUY EXECUTED\nPool: {pool_address[:10]}..."
            f"\nRail: {settlement_label}"
            f"\nQty: {receipt['qty_out']:.4f}\nCost: ${actual_cost_usd:.2f}"
        )
        try:
            await send_telegram_notification(alert_msg, self.config)
        except Exception as e:
            self._log_best_effort("warning", f"Notification failed: {e}")

    async def _execute_buy_log(
        self,
        session: Any,
        receipt: dict[str, Any],
        position_id: int,
        reserved_amount_usd: Decimal,
        actual_cost_usd: Decimal,
    ) -> bool:
        """Internal helper to execute buy logging within a database transaction."""
        try:
            # Extract FX and fee metadata (may be absent for USDC-quoted trades)
            fee_usd = receipt.get("fee_usd")
            fee_estimated = bool(receipt.get("fee_estimated", False))
            fx_rate = receipt.get("fx_rate")
            fx_estimated = bool(receipt.get("fx_estimated", False))

            # Quantize to stable precision for storage and normalize metadata
            qty_out = Decimal(str(receipt["qty_out"])).quantize(Decimal("1e-12"))
            qty_in_raw = receipt.get("qty_in")
            qty_in_quantized: Optional[Decimal]
            if qty_in_raw is None:
                qty_in_quantized = None
            else:
                try:
                    qty_in_quantized = Decimal(str(qty_in_raw)).quantize(
                        Decimal("1e-12")
                    )
                except Exception:
                    qty_in_quantized = None
            price_usd = Decimal(str(receipt["price_usd"])).quantize(Decimal("1e-8"))
            # Normalize integer metadata locally
            slot_val = receipt.get("slot")
            try:
                slot_val = int(slot_val) if slot_val is not None else None
            except (TypeError, ValueError):
                slot_val = None
            block_time_val = receipt.get("block_time")
            try:
                block_time_val = (
                    int(block_time_val) if block_time_val is not None else None
                )
            except (TypeError, ValueError):
                block_time_val = None
            slippage_bps_val = receipt.get("slippage_bps")
            try:
                slippage_bps_val = (
                    int(slippage_bps_val) if slippage_bps_val is not None else None
                )
            except (TypeError, ValueError):
                slippage_bps_val = None
            # Persist both sides of the BUY receipt. ``qty``
            # stays as qty_out for legacy consumers; ``qty_in`` captures the
            # stable amount spent on-chain.
            trade_data = {
                "position_id": position_id,
                "pool_address": receipt.get("pool_address", ""),
                "side": "BUY",
                "tx_sig": (
                    receipt.get("tx_sig")
                    if isinstance(receipt, dict)
                    else receipt["tx_sig"]
                ),
                "qty": qty_out,
                "qty_in": qty_in_quantized,
                "qty_out": qty_out,
                "price_usd": price_usd,
                "input_mint": self._receipt_mint(receipt, "input_mint"),
                "output_mint": self._receipt_mint(receipt, "output_mint"),
                "fee_sol_lamports": receipt["fee_lamports"],  # Updated column name
                "fee_usd": fee_usd,
                "fee_estimated": fee_estimated,
                "fx_rate": fx_rate,
                "fx_estimated": fx_estimated,
                "quote_slippage_bps": slippage_bps_val,
                "slot": slot_val,
                "block_time": block_time_val,
            }
            trade_id = await self.trading.insert_executed_trade(session, trade_data)
            if trade_id is None:
                self._log_best_effort(
                    "warning",
                    f"Duplicate BUY log for tx {receipt['tx_sig']}. Aborting transaction.",
                )
                return False
            self._log_best_effort(
                "info",
                f"Successfully logged BUY trade {trade_id} for position {position_id}.",
            )
            return True
        except Exception as e:
            self._log_best_effort(
                "critical",
                f"Failed to log BUY for tx {receipt['tx_sig']}: {e}",
                exc_info=True,
            )
            tx_sig = str(receipt.get("tx_sig", "unknown"))
            await self._emit_failure_metric_best_effort(
                "log_buy_failure metric",
                tx_sig,
                lambda: self.metrics.increment_critical_errors(
                    error_type="log_buy_failure"
                ),
            )
            raise

    async def log_sell(
        self,
        receipt: TradeReceipt,
        position: dict[str, Any],
        session: Optional[Any] = None,
    ) -> None:
        """Log a successful sell execution.

        Args:
            receipt: The `TradeReceipt` from the executor.
            position: The dictionary representing the `open_positions` record being closed.
            session: An optional database transaction session for atomic logging.
        """
        if receipt.get("fill_actualized") is False:
            raise ValueError(
                "SELL receipt still carries quoted fill data; actualized "
                "reconstruction is required before logging"
            )

        # Calculate values needed for both DB operations and notifications
        try:
            fee_usd = await self.price_oracle.lamports_to_usd(receipt["fee_lamports"])
        except Exception as e:
            self._log_best_effort("error", f"Fee oracle failed, defaulting to $0: {e}")
            fee_usd = Decimal("0")
        net_proceeds_usd = self._gross_sell_proceeds_usd(receipt) - fee_usd
        # Include entry fee in realized PnL. Fall back to
        # fee-exclusive PnL if the BUY fee row is missing (legacy positions)
        # or the lookup fails.
        entry_fee_usd = await self._lookup_entry_fee_usd(position.get("id"))
        initial_cost_usd = (
            position["entry_price_usd"] * position["entry_qty"] + entry_fee_usd
        )
        pnl = net_proceeds_usd - initial_cost_usd

        # Attach derived values to receipt for downstream logging
        receipt_data: dict[str, Any] = dict(receipt)
        receipt_data.setdefault("fee_usd", fee_usd)

        # Use provided session or create a new one
        should_create_transaction = session is None

        if should_create_transaction:
            async with self.trading.transaction_session() as txn_session:
                trade_logged = await self._execute_sell_log(
                    txn_session, receipt_data, position, net_proceeds_usd, pnl
                )
        else:
            trade_logged = await self._execute_sell_log(
                session, receipt_data, position, net_proceeds_usd, pnl
            )

        if not trade_logged:
            return

        # Update metrics and send notification (outside transaction)
        tx_sig = str(receipt_data.get("tx_sig", "unknown"))
        await self._emit_success_metric_best_effort(
            "SELL execution metric",
            tx_sig,
            self.metrics.increment_sells_executed,
        )
        await self._emit_success_metric_best_effort(
            "SELL PnL metric",
            tx_sig,
            lambda: self.metrics.add_pnl(float(pnl)),
        )
        if pnl > 0:
            await self._emit_success_metric_best_effort(
                "SELL profit-count metric",
                tx_sig,
                self.metrics.increment_trades_in_profit,
            )
        else:
            await self._emit_success_metric_best_effort(
                "SELL loss-count metric",
                tx_sig,
                self.metrics.increment_trades_in_loss,
            )

        emoji = "🟢" if pnl > 0 else "🔴"
        pool_address = position.get("pool_address", "unknown")
        settlement_label = self._settlement_rail_label(
            self._receipt_mint(receipt_data, "output_mint")
        )
        alert_msg = (
            f"{emoji} SELL EXECUTED\nPool: {pool_address[:10]}..."
            f"\nRail: {settlement_label}"
            f"\nProceeds: ${net_proceeds_usd:.2f}\nPnL: ${pnl:+.2f}"
        )
        try:
            await send_telegram_notification(alert_msg, self.config)
        except Exception as e:
            self._log_best_effort("warning", f"Notification failed: {e}")

    async def _execute_sell_log(
        self,
        session: Any,
        receipt: dict[str, Any],
        position: dict[str, Any],
        net_proceeds_usd: Decimal,
        pnl: Decimal,
    ) -> bool:
        """Internal helper to execute sell logging within a database transaction."""
        try:
            # Extract FX and fee metadata (may be absent for USDC-quoted trades)
            fee_usd = receipt.get("fee_usd")
            fee_estimated = bool(receipt.get("fee_estimated", False))
            fx_rate = receipt.get("fx_rate")
            fx_estimated = bool(receipt.get("fx_estimated", False))

            # Quantize to stable precision for storage and normalize metadata
            qty_in = Decimal(str(receipt["qty_in"])).quantize(Decimal("1e-12"))
            qty_out_raw = receipt.get("qty_out")
            qty_out_quantized: Optional[Decimal]
            if qty_out_raw is None:
                qty_out_quantized = None
            else:
                try:
                    qty_out_quantized = Decimal(str(qty_out_raw)).quantize(
                        Decimal("1e-12")
                    )
                except Exception:
                    qty_out_quantized = None
            price_usd = Decimal(str(receipt["price_usd"])).quantize(Decimal("1e-8"))
            # Normalize integer metadata locally
            slot_val = receipt.get("slot")
            try:
                slot_val = int(slot_val) if slot_val is not None else None
            except (TypeError, ValueError):
                slot_val = None
            block_time_val = receipt.get("block_time")
            try:
                block_time_val = (
                    int(block_time_val) if block_time_val is not None else None
                )
            except (TypeError, ValueError):
                block_time_val = None
            slippage_bps_val = receipt.get("slippage_bps")
            try:
                slippage_bps_val = (
                    int(slippage_bps_val) if slippage_bps_val is not None else None
                )
            except (TypeError, ValueError):
                slippage_bps_val = None
            # Persist both sides of the SELL receipt. ``qty``
            # stays as qty_in for legacy consumers; ``qty_out`` captures the
            # stable amount received on-chain.
            trade_data = {
                "position_id": position["id"],
                "pool_address": position.get("pool_address", ""),
                "side": "SELL",
                "tx_sig": (
                    receipt.get("tx_sig")
                    if isinstance(receipt, dict)
                    else receipt["tx_sig"]
                ),
                "qty": qty_in,
                "qty_in": qty_in,
                "qty_out": qty_out_quantized,
                "price_usd": price_usd,
                "input_mint": self._receipt_mint(receipt, "input_mint"),
                "output_mint": self._receipt_mint(receipt, "output_mint"),
                "fee_sol_lamports": receipt["fee_lamports"],  # Updated column name
                "fee_usd": fee_usd,
                "fee_estimated": fee_estimated,
                "fx_rate": fx_rate,
                "fx_estimated": fx_estimated,
                "pnl_usd": pnl,
                "quote_slippage_bps": slippage_bps_val,
                "slot": slot_val,
                "block_time": block_time_val,
            }
            trade_id = await self.trading.insert_executed_trade(session, trade_data)
            if trade_id is None:
                self._log_best_effort(
                    "warning",
                    f"Duplicate SELL log for tx {receipt['tx_sig']}. Aborting transaction.",
                )
                return False
            settlement_result = await self.bankroll.commit_trade_settlement(
                net_proceeds_usd, session=session
            )
            if not isinstance(settlement_result, SettlementBooked):
                raise RuntimeError(
                    f"Failed to settle SELL trade proceeds for tx {receipt['tx_sig']}"
                )
            self._log_best_effort(
                "info",
                f"Successfully logged SELL trade {trade_id} for position {position['id']}.",
            )
            return True
        except Exception as e:
            self._log_best_effort(
                "critical",
                f"Failed to log SELL for tx {receipt['tx_sig']}: {e}",
                exc_info=True,
            )
            tx_sig = str(receipt.get("tx_sig", "unknown"))
            await self._emit_failure_metric_best_effort(
                "log_sell_failure metric",
                tx_sig,
                lambda: self.metrics.increment_critical_errors(
                    error_type="log_sell_failure"
                ),
            )
            raise
