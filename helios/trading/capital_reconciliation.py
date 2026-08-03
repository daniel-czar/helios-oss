"""Wallet-derived trading-capital reconciliation helpers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Protocol

from helios.constants import WSOL_MINT_ADDRESS
from helios.database.trading import TradingDataAccess
from helios.trading.inventory import build_spendable_rail_inventory
from helios.trading.wallet import WalletBalanceCache, WalletBalanceSnapshot


ZERO_DECIMAL = Decimal("0")
LAMPORTS_PER_SOL = Decimal("1000000000")


class SolPriceReader(Protocol):
    """Minimal SOL/USD price-reader contract for reconciliation helpers."""

    async def get_best_effort_sol_usd(self) -> Decimal | None:
        """Return the best-effort SOL/USD price or ``None`` when unavailable."""


@dataclass(frozen=True)
class WalletSpendableCapitalBreakdown:
    """Operational wallet-spendability view for bankroll reconciliation."""

    enabled_stable_mints: tuple[str, ...]
    raw_stable_capital_usd: Decimal
    locked_stable_capital_usd: Decimal
    configured_stable_operational_floor_usd_total: Decimal
    spendable_stable_capital_usd: Decimal
    raw_sol_lamports: int
    configured_sol_fee_buffer_lamports: int
    locked_sol_usd: Decimal
    locked_sol_lamports: int | None
    spendable_sol_lamports: int
    sol_price_usd: Decimal | None
    spendable_sol_usd: Decimal | None
    wallet_spendable_capital_usd: Decimal | None
    is_partial: bool
    degraded_reason: str | None

    @property
    def is_degraded(self) -> bool:
        """Return whether the breakdown is partial or otherwise degraded."""
        return self.degraded_reason is not None


@dataclass(frozen=True)
class BankrollReconciliationSnapshot:
    """Ledger-vs-wallet bankroll reconciliation snapshot."""

    collected_at: datetime
    ledger_bankroll_usd: Decimal | None
    wallet_breakdown: WalletSpendableCapitalBreakdown | None
    drift_usd: Decimal | None
    drift_ratio: Decimal | None
    degraded_reason: str | None

    @property
    def is_degraded(self) -> bool:
        """Return whether reconciliation is degraded or partial."""
        return self.degraded_reason is not None


def _normalize_decimal(value: Decimal | int | str) -> Decimal:
    """Normalize a numeric input to ``Decimal``."""
    return Decimal(str(value))


def _compute_spendable_sol_lamports(
    *,
    raw_sol_lamports: int,
    sol_fee_buffer_lamports: int,
    locked_sol_lamports: int | None,
) -> int:
    """Return fee-buffer- and lock-adjusted spendable SOL lamports."""
    post_buffer = max(0, raw_sol_lamports - sol_fee_buffer_lamports)
    if locked_sol_lamports is None:
        return post_buffer
    return max(0, post_buffer - locked_sol_lamports)


def build_wallet_spendable_capital_breakdown(
    *,
    snapshot: WalletBalanceSnapshot,
    enabled_stable_mints: tuple[str, ...],
    rail_locked_usd: dict[str, Decimal],
    stable_operational_floor_usd: Decimal,
    enable_sol_input: bool,
    sol_min_fee_buffer_lamports: int,
    sol_price_usd: Decimal | None,
    allow_partial_sol_valuation: bool = False,
) -> WalletSpendableCapitalBreakdown:
    """Build a lock-adjusted, floor-adjusted operational capital view.

    Args:
        snapshot: Fresh wallet snapshot for the trading wallet.
        enabled_stable_mints: Stable settlement rails enabled for the runtime.
        rail_locked_usd: USD-denominated unreconciled lock amounts keyed by mint.
        stable_operational_floor_usd: Per-rail stable operational floor.
        enable_sol_input: Whether SOL spendability is part of runtime capital.
        sol_min_fee_buffer_lamports: SOL fee-buffer floor that must remain untouched.
        sol_price_usd: Current SOL/USD price when available.
        allow_partial_sol_valuation: Whether to undercount to stable-only capital when
            SOL is enabled but SOL/USD is unavailable.

    Returns:
        A typed breakdown suitable for runtime reconciliation, bootstrap, or
        one-off correction flows.
    """
    filtered_snapshot = WalletBalanceSnapshot(
        sol_lamports=snapshot.sol_lamports,
        stable_balances_lamports={
            settlement_mint: snapshot.get_stable_balance(settlement_mint)
            for settlement_mint in enabled_stable_mints
        },
    )
    stable_locks = {
        settlement_mint: _normalize_decimal(
            rail_locked_usd.get(settlement_mint, ZERO_DECIMAL)
        )
        for settlement_mint in enabled_stable_mints
    }
    stable_inventory = build_spendable_rail_inventory(
        filtered_snapshot,
        stable_locks,
        stable_operational_floor_usd,
    )

    raw_stable_capital_usd = sum(
        (inventory.fresh_rail_balance_usd for inventory in stable_inventory.values()),
        ZERO_DECIMAL,
    )
    locked_stable_capital_usd = sum(stable_locks.values(), ZERO_DECIMAL)
    configured_stable_floor_total = stable_operational_floor_usd * Decimal(
        len(enabled_stable_mints)
    )
    spendable_stable_capital_usd = sum(
        (
            max(ZERO_DECIMAL, inventory.spendable_rail_balance_usd)
            for inventory in stable_inventory.values()
        ),
        ZERO_DECIMAL,
    )

    raw_sol_lamports = int(snapshot.sol_lamports)
    locked_sol_usd = _normalize_decimal(rail_locked_usd.get(WSOL_MINT_ADDRESS, "0"))
    locked_sol_lamports: int | None = None
    spendable_sol_lamports = 0
    spendable_sol_usd: Decimal | None = ZERO_DECIMAL
    wallet_spendable_capital_usd: Decimal | None = spendable_stable_capital_usd
    degraded_reason: str | None = None
    is_partial = False

    if enable_sol_input:
        if sol_price_usd is not None and sol_price_usd > ZERO_DECIMAL:
            locked_sol_lamports = min(
                raw_sol_lamports,
                int((locked_sol_usd / sol_price_usd) * LAMPORTS_PER_SOL),
            )
            spendable_sol_lamports = _compute_spendable_sol_lamports(
                raw_sol_lamports=raw_sol_lamports,
                sol_fee_buffer_lamports=sol_min_fee_buffer_lamports,
                locked_sol_lamports=locked_sol_lamports,
            )
            spendable_sol_usd = (
                Decimal(spendable_sol_lamports) / LAMPORTS_PER_SOL
            ) * sol_price_usd
            wallet_spendable_capital_usd = (
                spendable_stable_capital_usd + spendable_sol_usd
            )
        else:
            spendable_sol_lamports = _compute_spendable_sol_lamports(
                raw_sol_lamports=raw_sol_lamports,
                sol_fee_buffer_lamports=sol_min_fee_buffer_lamports,
                locked_sol_lamports=None,
            )
            spendable_sol_usd = None
            degraded_reason = "sol_price_unavailable"
            if allow_partial_sol_valuation:
                wallet_spendable_capital_usd = spendable_stable_capital_usd
                is_partial = True
            else:
                wallet_spendable_capital_usd = None
    else:
        spendable_sol_lamports = 0
        spendable_sol_usd = ZERO_DECIMAL

    return WalletSpendableCapitalBreakdown(
        enabled_stable_mints=enabled_stable_mints,
        raw_stable_capital_usd=raw_stable_capital_usd,
        locked_stable_capital_usd=locked_stable_capital_usd,
        configured_stable_operational_floor_usd_total=configured_stable_floor_total,
        spendable_stable_capital_usd=spendable_stable_capital_usd,
        raw_sol_lamports=raw_sol_lamports,
        configured_sol_fee_buffer_lamports=sol_min_fee_buffer_lamports,
        locked_sol_usd=locked_sol_usd,
        locked_sol_lamports=locked_sol_lamports,
        spendable_sol_lamports=spendable_sol_lamports,
        sol_price_usd=sol_price_usd,
        spendable_sol_usd=spendable_sol_usd,
        wallet_spendable_capital_usd=wallet_spendable_capital_usd,
        is_partial=is_partial,
        degraded_reason=degraded_reason,
    )


async def collect_wallet_spendable_capital_breakdown(
    *,
    trading_db: TradingDataAccess,
    wallet_cache: WalletBalanceCache,
    enabled_stable_mints: tuple[str, ...],
    stable_operational_floor_usd: Decimal,
    enable_sol_input: bool,
    sol_min_fee_buffer_lamports: int,
    price_reader: SolPriceReader | None = None,
    allow_partial_sol_valuation: bool = False,
    sol_price_override_usd: Decimal | None = None,
) -> WalletSpendableCapitalBreakdown:
    """Fetch fresh runtime data and return a typed spendability breakdown."""
    fresh_snapshot = await wallet_cache.get_fresh_balances()
    locked_mints = enabled_stable_mints + (
        (WSOL_MINT_ADDRESS,) if enable_sol_input else ()
    )
    rail_locked_usd = await trading_db.get_unreconciled_rail_locks(
        locked_mints,
        intent_scopes=("trade", "maintenance"),
    )
    sol_price_usd = sol_price_override_usd
    if sol_price_usd is None and enable_sol_input and price_reader is not None:
        sol_price_usd = await price_reader.get_best_effort_sol_usd()

    return build_wallet_spendable_capital_breakdown(
        snapshot=fresh_snapshot,
        enabled_stable_mints=enabled_stable_mints,
        rail_locked_usd=rail_locked_usd,
        stable_operational_floor_usd=stable_operational_floor_usd,
        enable_sol_input=enable_sol_input,
        sol_min_fee_buffer_lamports=sol_min_fee_buffer_lamports,
        sol_price_usd=sol_price_usd,
        allow_partial_sol_valuation=allow_partial_sol_valuation,
    )


def build_bankroll_reconciliation_snapshot(
    *,
    ledger_bankroll_usd: Decimal | None,
    wallet_breakdown: WalletSpendableCapitalBreakdown | None,
    collected_at: datetime | None = None,
    degraded_reason: str | None = None,
) -> BankrollReconciliationSnapshot:
    """Combine ledger and wallet views into a single reconciliation snapshot."""
    collected = collected_at or datetime.now(timezone.utc)
    drift_usd: Decimal | None = None
    drift_ratio: Decimal | None = None
    effective_degraded_reason = degraded_reason
    if (
        effective_degraded_reason is None
        and wallet_breakdown is not None
        and wallet_breakdown.degraded_reason is not None
    ):
        effective_degraded_reason = wallet_breakdown.degraded_reason
    if effective_degraded_reason is None and ledger_bankroll_usd is None:
        effective_degraded_reason = "ledger_bankroll_unavailable"

    if (
        ledger_bankroll_usd is not None
        and wallet_breakdown is not None
        and wallet_breakdown.wallet_spendable_capital_usd is not None
    ):
        drift_usd = wallet_breakdown.wallet_spendable_capital_usd - ledger_bankroll_usd
        if ledger_bankroll_usd == ZERO_DECIMAL:
            drift_ratio = ZERO_DECIMAL if drift_usd == ZERO_DECIMAL else None
        else:
            drift_ratio = drift_usd / ledger_bankroll_usd

    return BankrollReconciliationSnapshot(
        collected_at=collected,
        ledger_bankroll_usd=ledger_bankroll_usd,
        wallet_breakdown=wallet_breakdown,
        drift_usd=drift_usd,
        drift_ratio=drift_ratio,
        degraded_reason=effective_degraded_reason,
    )
