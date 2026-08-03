"""Bankroll bootstrap helpers for honest fresh-environment initialization."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import logging
from typing import Protocol

from helios.config import AppConfig
from helios.constants import USDC_MINT_ADDRESS, USD1_MINT_ADDRESS
from helios.database.trading import BankrollRow, TradingDataAccess
from helios.trading.capital_reconciliation import (
    WalletSpendableCapitalBreakdown,
    collect_wallet_spendable_capital_breakdown,
)
from helios.trading.wallet import WalletBalanceCache


LEGACY_BANKROLL_SEED_USD = Decimal("100000")


class SolPriceReader(Protocol):
    """Minimal SOL/USD reader contract for fresh-env bootstrap."""

    async def get_best_effort_sol_usd(self) -> Decimal | None:
        """Return the current best-effort SOL/USD price."""


@dataclass(frozen=True)
class BootstrapDecision:
    """Outcome of the honest bankroll-bootstrap decision tree."""

    action: str
    reason: str | None = None
    applied_balance_usd: Decimal | None = None
    wallet_breakdown: WalletSpendableCapitalBreakdown | None = None


def _log_best_effort(
    logger: logging.Logger,
    level: str,
    message: str,
    *args: object,
) -> None:
    """Emit a bootstrap log line without affecting startup flow."""
    try:
        getattr(logger, level)(message, *args)
    except Exception:
        pass


def _enabled_stable_settlement_mints(config: AppConfig) -> tuple[str, ...]:
    """Return enabled stable settlement rails for bootstrap semantics."""
    configured = getattr(config, "ENABLED_STABLE_SETTLEMENT_MINTS", None)
    if isinstance(configured, tuple) and configured:
        return tuple(str(mint) for mint in configured)
    if isinstance(configured, list) and configured:
        return tuple(str(mint) for mint in configured)

    enabled = [USDC_MINT_ADDRESS]
    if getattr(config, "ENABLE_USD1_SETTLEMENT", False):
        enabled.append(USD1_MINT_ADDRESS)
    return tuple(enabled)


def is_legacy_bootstrap_pattern(row: BankrollRow | None) -> bool:
    """Return whether the bankroll row matches the exact legacy seed pattern."""
    return (
        row is not None
        and row.bankroll_id == 1
        and row.balance_usd == LEGACY_BANKROLL_SEED_USD
    )


async def _compute_bootstrap_breakdown(
    *,
    trading_db: TradingDataAccess,
    wallet_cache: WalletBalanceCache,
    price_reader: SolPriceReader | None,
    config: AppConfig,
) -> WalletSpendableCapitalBreakdown:
    """Compute the wallet-derived spendability view for bootstrap."""
    return await collect_wallet_spendable_capital_breakdown(
        trading_db=trading_db,
        wallet_cache=wallet_cache,
        enabled_stable_mints=_enabled_stable_settlement_mints(config),
        stable_operational_floor_usd=Decimal(
            str(getattr(config, "MIN_STABLECOIN_OPERATIONAL_FLOOR_USD", Decimal("0")))
        ),
        enable_sol_input=bool(getattr(config, "ENABLE_SOL_INPUT", True)),
        sol_min_fee_buffer_lamports=int(
            getattr(config, "SOL_MIN_FEE_BUFFER_LAMPORTS", 50_000_000)
        ),
        price_reader=price_reader,
        allow_partial_sol_valuation=bool(
            getattr(config, "BANKROLL_BOOTSTRAP_ALLOW_STABLE_ONLY_DEGRADED", False)
        ),
    )


async def ensure_honest_bankroll_bootstrap(
    *,
    trading_db: TradingDataAccess,
    wallet_cache: WalletBalanceCache,
    price_reader: SolPriceReader | None,
    config: AppConfig,
    logger: logging.Logger,
) -> BootstrapDecision:
    """Ensure fresh environments bootstrap bankroll from wallet truth.

    Raises:
        RuntimeError: When a fresh bootstrap is required but cannot be completed
            honestly (for example due to missing wallet truth or missing SOL price).
    """
    if not getattr(config, "BANKROLL_BOOTSTRAP_FROM_WALLET_ENABLED", True):
        return BootstrapDecision(
            action="disabled",
            reason="bootstrap_from_wallet_disabled",
        )

    bankroll_row = await trading_db.get_bankroll_row()
    bootstrap_state = await trading_db.get_bankroll_bootstrap_state()
    row_missing = bankroll_row is None
    legacy_seed_present = is_legacy_bootstrap_pattern(bankroll_row)

    if row_missing and not bootstrap_state.is_fresh_environment:
        raise RuntimeError(
            "Missing trading_bankroll row in a non-fresh environment; refusing automatic bankroll bootstrap."
        )

    should_replace_legacy = legacy_seed_present and bootstrap_state.is_fresh_environment
    if not row_missing and not should_replace_legacy:
        if legacy_seed_present:
            _log_best_effort(
                logger,
                "info",
                "Leaving legacy bankroll seed untouched because the environment is not fresh.",
            )
            return BootstrapDecision(
                action="noop",
                reason="legacy_seed_present_in_non_fresh_environment",
            )

        return BootstrapDecision(action="noop", reason="existing_bankroll_row_kept")

    wallet_breakdown = await _compute_bootstrap_breakdown(
        trading_db=trading_db,
        wallet_cache=wallet_cache,
        price_reader=price_reader,
        config=config,
    )
    applied_balance_usd = wallet_breakdown.wallet_spendable_capital_usd
    if applied_balance_usd is None:
        raise RuntimeError(
            "Honest bankroll bootstrap requires a usable SOL price or explicit degraded stable-only bootstrap opt-in."
        )

    persisted_balance = await trading_db.upsert_bankroll_balance(applied_balance_usd)
    if row_missing:
        _log_best_effort(
            logger,
            "info",
            "Initialized fresh trading_bankroll from wallet-derived spendable capital: %s",
            persisted_balance,
        )
        return BootstrapDecision(
            action="initialized",
            applied_balance_usd=persisted_balance,
            wallet_breakdown=wallet_breakdown,
        )

    _log_best_effort(
        logger,
        "info",
        "Replaced legacy fresh-environment bankroll seed with wallet-derived spendable capital: %s",
        persisted_balance,
    )
    return BootstrapDecision(
        action="replaced_legacy_seed",
        applied_balance_usd=persisted_balance,
        wallet_breakdown=wallet_breakdown,
    )
