"""Unit tests for Phase C live-buy capital snapshots."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock, create_autospec

import pytest

from helios.config import AppConfig
from helios.constants import USDC_MINT_ADDRESS
from helios.database.exceptions import QueryError
from helios.database.trading import TradingDataAccess
from helios.trading.live_buy_capital import LiveBuyCapitalProvider
from helios.trading.price_oracle import PriceOracle
from helios.trading.wallet import (
    FreshWalletBalancesUnavailableError,
    WalletBalanceCache,
    WalletBalanceSnapshot,
)


@pytest.fixture
def live_buy_config(mock_app_config: AppConfig) -> AppConfig:
    """Configure the minimum fields used by the live-buy capital provider."""
    mock_app_config.ENABLE_SOL_INPUT = False
    mock_app_config.ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS,)
    mock_app_config.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD = Decimal("0")
    mock_app_config.MIN_RESERVE_CAPITAL_USD = Decimal("100")
    mock_app_config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000
    return mock_app_config


@pytest.fixture
def trading_db() -> TradingDataAccess:
    """Autospecced DAL dependency for provider tests."""
    db = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    db.get_unreconciled_rail_locks = AsyncMock(
        return_value={USDC_MINT_ADDRESS: Decimal("0")}
    )
    db.get_unbacked_pending_reservations_total = AsyncMock(return_value=Decimal("50"))
    db.get_bankroll_balance = AsyncMock(return_value=Decimal("450"))
    return db


@pytest.fixture
def wallet_cache() -> WalletBalanceCache:
    """Autospecced wallet cache for provider tests."""
    cache = create_autospec(WalletBalanceCache, instance=True, spec_set=True)
    cache.get_fresh_balances = AsyncMock(
        return_value=WalletBalanceSnapshot(
            sol_lamports=0,
            stable_balances_lamports={USDC_MINT_ADDRESS: 500_000_000},
        )
    )
    return cache


@pytest.fixture
def price_reader() -> PriceOracle:
    """Autospecced price reader used by reconciliation helpers."""
    oracle = create_autospec(PriceOracle, instance=True, spec_set=True)
    oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("150"))
    return oracle


@pytest.fixture
def provider(
    trading_db: TradingDataAccess,
    wallet_cache: WalletBalanceCache,
    price_reader: PriceOracle,
    live_buy_config: AppConfig,
) -> LiveBuyCapitalProvider:
    """Construct a live-buy capital provider with mocked dependencies."""
    return LiveBuyCapitalProvider(
        trading_db=trading_db,
        wallet_cache=wallet_cache,
        price_reader=price_reader,
        config=live_buy_config,
    )


@pytest.mark.asyncio
async def test_wallet_reconciled_snapshot_computes_deployable_capital(
    provider: LiveBuyCapitalProvider,
) -> None:
    """Healthy snapshots subtract only unbacked reservations and reserve policy."""
    snapshot = await provider.get_wallet_reconciled_snapshot()

    assert snapshot.capital_source == "wallet_reconciled"
    assert snapshot.is_degraded is False
    assert snapshot.wallet_spendable_capital_usd == Decimal("500")
    assert snapshot.unbacked_pending_reservations_total_usd == Decimal("50")
    assert snapshot.deployable_capital_usd == Decimal("350")
    assert snapshot.ledger_bankroll_usd == Decimal("450")


@pytest.mark.asyncio
async def test_wallet_reconciled_snapshot_uses_fresh_wallet_reads(
    provider: LiveBuyCapitalProvider,
    wallet_cache: WalletBalanceCache,
) -> None:
    """Phase C sizing must use fresh wallet reads, not the cached TTL path."""
    await provider.get_wallet_reconciled_snapshot()

    wallet_cache.get_fresh_balances.assert_awaited_once()
    wallet_cache.get_balances.assert_not_awaited()


@pytest.mark.asyncio
async def test_wallet_reconciled_snapshot_clamps_negative_deployable_to_zero(
    provider: LiveBuyCapitalProvider,
    trading_db: TradingDataAccess,
) -> None:
    """Deployable capital clamps at zero when deductions exceed spendable capital."""
    trading_db.get_unbacked_pending_reservations_total.return_value = Decimal("450")

    snapshot = await provider.get_wallet_reconciled_snapshot()

    assert snapshot.is_degraded is False
    assert snapshot.deployable_capital_usd == Decimal("0")


@pytest.mark.asyncio
async def test_wallet_reconciled_snapshot_degrades_when_wallet_breakdown_unavailable(
    provider: LiveBuyCapitalProvider,
    wallet_cache: WalletBalanceCache,
) -> None:
    """Wallet snapshot failures fail closed for Phase C sizing."""
    wallet_cache.get_fresh_balances.side_effect = FreshWalletBalancesUnavailableError(
        "fresh wallet balances unavailable"
    )

    snapshot = await provider.get_wallet_reconciled_snapshot()

    assert snapshot.is_degraded is True
    assert snapshot.degraded_reason == "wallet_spendable_capital_unavailable"
    assert snapshot.deployable_capital_usd is None
    assert snapshot.unbacked_pending_reservations_total_usd is None


@pytest.mark.asyncio
async def test_wallet_reconciled_snapshot_preserves_unknown_unbacked_pending_total(
    provider: LiveBuyCapitalProvider,
    trading_db: TradingDataAccess,
) -> None:
    """A failed reservation-context read must stay unknown, not silently zero."""
    trading_db.get_unbacked_pending_reservations_total.side_effect = QueryError("db")

    snapshot = await provider.get_wallet_reconciled_snapshot()

    assert snapshot.is_degraded is True
    assert snapshot.degraded_reason == "unbacked_pending_reservations_unavailable"
    assert snapshot.wallet_spendable_capital_usd == Decimal("500")
    assert snapshot.unbacked_pending_reservations_total_usd is None
    assert snapshot.deployable_capital_usd is None


@pytest.mark.asyncio
async def test_wallet_reconciled_snapshot_does_not_fail_closed_on_ledger_read_error(
    provider: LiveBuyCapitalProvider,
    trading_db: TradingDataAccess,
) -> None:
    """Ledger comparison reads are best-effort and must not degrade Phase C sizing."""
    trading_db.get_bankroll_balance.side_effect = QueryError("db down")

    snapshot = await provider.get_wallet_reconciled_snapshot()

    assert snapshot.is_degraded is False
    assert snapshot.ledger_bankroll_usd is None
    assert snapshot.deployable_capital_usd == Decimal("350")
