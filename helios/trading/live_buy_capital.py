"""Live BUY capital snapshot helpers for Phase C sizing migration."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import logging
from typing import Literal

from helios.config import AppConfig
from helios.database.exceptions import QueryError
from helios.database.trading import TradingDataAccess
from helios.trading.capital_reconciliation import (
    SolPriceReader,
    collect_wallet_spendable_capital_breakdown,
)
from helios.trading.wallet import WalletBalanceCache


ZERO_DECIMAL = Decimal("0")
LiveBuyCapitalSource = Literal["ledger", "wallet_reconciled"]


@dataclass(frozen=True)
class LiveBuyCapitalSnapshot:
    """Typed BUY-capital snapshot used by engine, reservations, and heartbeat."""

    capital_source: LiveBuyCapitalSource
    ledger_bankroll_usd: Decimal | None
    wallet_spendable_capital_usd: Decimal | None
    unbacked_pending_reservations_total_usd: Decimal | None
    reserve_policy_usd: Decimal
    deployable_capital_usd: Decimal | None
    is_degraded: bool
    degraded_reason: str | None


def build_ledger_live_buy_capital_snapshot(
    *,
    ledger_bankroll_usd: Decimal | None,
    reserve_policy_usd: Decimal,
) -> LiveBuyCapitalSnapshot:
    """Return a ledger-backed live-buy snapshot for flag-off compatibility."""
    if ledger_bankroll_usd is None:
        return build_unavailable_live_buy_capital_snapshot(
            capital_source="ledger",
            reserve_policy_usd=reserve_policy_usd,
            degraded_reason="ledger_bankroll_unavailable",
        )
    return LiveBuyCapitalSnapshot(
        capital_source="ledger",
        ledger_bankroll_usd=ledger_bankroll_usd,
        wallet_spendable_capital_usd=None,
        unbacked_pending_reservations_total_usd=ZERO_DECIMAL,
        reserve_policy_usd=reserve_policy_usd,
        deployable_capital_usd=max(
            ZERO_DECIMAL, ledger_bankroll_usd - reserve_policy_usd
        ),
        is_degraded=False,
        degraded_reason=None,
    )


def build_unavailable_live_buy_capital_snapshot(
    *,
    capital_source: LiveBuyCapitalSource,
    reserve_policy_usd: Decimal,
    degraded_reason: str,
    ledger_bankroll_usd: Decimal | None = None,
    wallet_spendable_capital_usd: Decimal | None = None,
    unbacked_pending_reservations_total_usd: Decimal | None = None,
) -> LiveBuyCapitalSnapshot:
    """Return a degraded snapshot when the operational capital view is unavailable."""
    return LiveBuyCapitalSnapshot(
        capital_source=capital_source,
        ledger_bankroll_usd=ledger_bankroll_usd,
        wallet_spendable_capital_usd=wallet_spendable_capital_usd,
        unbacked_pending_reservations_total_usd=unbacked_pending_reservations_total_usd,
        reserve_policy_usd=reserve_policy_usd,
        deployable_capital_usd=None,
        is_degraded=True,
        degraded_reason=degraded_reason,
    )


class LiveBuyCapitalProvider:
    """Compose wallet-derived spendability into a deployable BUY-capital snapshot."""

    def __init__(
        self,
        *,
        trading_db: TradingDataAccess,
        wallet_cache: WalletBalanceCache,
        price_reader: SolPriceReader | None,
        config: AppConfig,
    ) -> None:
        self.trading_db = trading_db
        self.wallet_cache = wallet_cache
        self.price_reader = price_reader
        self.config = config
        self.logger = logging.getLogger(self.__class__.__name__)

    def _log_best_effort(self, method_name: str, message: str, *args: object) -> None:
        try:
            getattr(self.logger, method_name)(message, *args)
        except Exception:
            pass

    async def _get_ledger_bankroll_best_effort(self) -> Decimal | None:
        """Return the current ledger bankroll when available."""
        try:
            return await self.trading_db.get_bankroll_balance()
        except QueryError as exc:
            self._log_best_effort(
                "warning",
                "Failed to fetch ledger bankroll for live-buy snapshot: %s",
                exc,
            )
            return None

    async def get_wallet_reconciled_snapshot(self) -> LiveBuyCapitalSnapshot:
        """Return the current wallet-reconciled BUY-capital snapshot."""
        reserve_policy_usd = self.config.MIN_RESERVE_CAPITAL_USD
        try:
            wallet_breakdown = await collect_wallet_spendable_capital_breakdown(
                trading_db=self.trading_db,
                wallet_cache=self.wallet_cache,
                enabled_stable_mints=getattr(
                    self.config,
                    "ENABLED_STABLE_SETTLEMENT_MINTS",
                    (),
                ),
                stable_operational_floor_usd=Decimal(
                    str(self.config.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD)
                ),
                enable_sol_input=bool(getattr(self.config, "ENABLE_SOL_INPUT", True)),
                sol_min_fee_buffer_lamports=int(
                    getattr(self.config, "SOL_MIN_FEE_BUFFER_LAMPORTS", 0)
                ),
                price_reader=self.price_reader,
                allow_partial_sol_valuation=False,
            )
        except Exception as exc:
            self._log_best_effort(
                "warning",
                "Failed to collect wallet spendable capital for Phase C snapshot: %s",
                exc,
            )
            return build_unavailable_live_buy_capital_snapshot(
                capital_source="wallet_reconciled",
                reserve_policy_usd=reserve_policy_usd,
                degraded_reason="wallet_spendable_capital_unavailable",
                ledger_bankroll_usd=await self._get_ledger_bankroll_best_effort(),
            )

        try:
            unbacked_pending_reservations_total_usd = (
                await self.trading_db.get_unbacked_pending_reservations_total()
            )
        except QueryError as exc:
            self._log_best_effort(
                "warning",
                "Failed to fetch unbacked pending reservations for Phase C snapshot: %s",
                exc,
            )
            return build_unavailable_live_buy_capital_snapshot(
                capital_source="wallet_reconciled",
                reserve_policy_usd=reserve_policy_usd,
                degraded_reason="unbacked_pending_reservations_unavailable",
                ledger_bankroll_usd=await self._get_ledger_bankroll_best_effort(),
                wallet_spendable_capital_usd=wallet_breakdown.wallet_spendable_capital_usd,
            )

        ledger_bankroll_usd = await self._get_ledger_bankroll_best_effort()
        if (
            wallet_breakdown.is_degraded
            or wallet_breakdown.wallet_spendable_capital_usd is None
        ):
            return build_unavailable_live_buy_capital_snapshot(
                capital_source="wallet_reconciled",
                reserve_policy_usd=reserve_policy_usd,
                degraded_reason=wallet_breakdown.degraded_reason
                or "wallet_spendable_capital_unavailable",
                ledger_bankroll_usd=ledger_bankroll_usd,
                wallet_spendable_capital_usd=wallet_breakdown.wallet_spendable_capital_usd,
                unbacked_pending_reservations_total_usd=(
                    unbacked_pending_reservations_total_usd
                ),
            )

        deployable_capital_usd = max(
            ZERO_DECIMAL,
            wallet_breakdown.wallet_spendable_capital_usd
            - unbacked_pending_reservations_total_usd
            - reserve_policy_usd,
        )
        return LiveBuyCapitalSnapshot(
            capital_source="wallet_reconciled",
            ledger_bankroll_usd=ledger_bankroll_usd,
            wallet_spendable_capital_usd=wallet_breakdown.wallet_spendable_capital_usd,
            unbacked_pending_reservations_total_usd=(
                unbacked_pending_reservations_total_usd
            ),
            reserve_policy_usd=reserve_policy_usd,
            deployable_capital_usd=deployable_capital_usd,
            is_degraded=False,
            degraded_reason=None,
        )
