"""Unit tests for honest bankroll bootstrap decisions."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, create_autospec

import pytest

from helios.config import AppConfig
from helios.constants import USDC_MINT_ADDRESS
from helios.database.trading import (
    BankrollBootstrapState,
    BankrollRow,
    TradingDataAccess,
)
from helios.trading.bootstrap import ensure_honest_bankroll_bootstrap
from helios.trading.wallet import WalletBalanceCache, WalletBalanceSnapshot


class PriceReaderPort:
    async def get_best_effort_sol_usd(self) -> Decimal | None: ...


def _fresh_bootstrap_state() -> BankrollBootstrapState:
    return BankrollBootstrapState(
        executed_trade_count=0,
        open_position_count=0,
        pending_capital_reservation_count=0,
        unreconciled_trade_intent_count=0,
        unreconciled_maintenance_intent_count=0,
    )


@pytest.mark.asyncio
async def test_bootstrap_initializes_missing_row_from_wallet(
    mock_app_config: AppConfig,
) -> None:
    mock_app_config.ENABLE_SOL_INPUT = False
    mock_app_config.ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS,)
    mock_app_config.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD = Decimal("10")
    trading_db = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_db.get_bankroll_row = AsyncMock(return_value=None)
    trading_db.get_bankroll_bootstrap_state = AsyncMock(
        return_value=_fresh_bootstrap_state()
    )
    trading_db.get_unreconciled_rail_locks = AsyncMock(
        return_value={USDC_MINT_ADDRESS: Decimal("5")}
    )
    trading_db.upsert_bankroll_balance = AsyncMock(return_value=Decimal("35"))
    wallet_cache = create_autospec(WalletBalanceCache, instance=True, spec_set=True)
    wallet_cache.get_fresh_balances = AsyncMock(
        return_value=WalletBalanceSnapshot(
            sol_lamports=0,
            stable_balances_lamports={USDC_MINT_ADDRESS: 50_000_000},
        )
    )

    decision = await ensure_honest_bankroll_bootstrap(
        trading_db=trading_db,
        wallet_cache=wallet_cache,
        price_reader=None,
        config=mock_app_config,
        logger=logging.getLogger("test"),
    )

    assert decision.action == "initialized"
    assert decision.applied_balance_usd == Decimal("35")
    trading_db.upsert_bankroll_balance.assert_awaited_once_with(Decimal("35"))


@pytest.mark.asyncio
async def test_bootstrap_replaces_legacy_seed_only_when_environment_is_fresh(
    mock_app_config: AppConfig,
) -> None:
    mock_app_config.ENABLE_SOL_INPUT = False
    mock_app_config.ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS,)
    trading_db = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_db.get_bankroll_row = AsyncMock(
        return_value=BankrollRow(
            bankroll_id=1,
            balance_usd=Decimal("100000"),
            updated_ts=datetime.now(timezone.utc),
        )
    )
    trading_db.get_bankroll_bootstrap_state = AsyncMock(
        return_value=_fresh_bootstrap_state()
    )
    trading_db.get_unreconciled_rail_locks = AsyncMock(
        return_value={USDC_MINT_ADDRESS: Decimal("0")}
    )
    trading_db.upsert_bankroll_balance = AsyncMock(return_value=Decimal("50"))
    wallet_cache = create_autospec(WalletBalanceCache, instance=True, spec_set=True)
    wallet_cache.get_fresh_balances = AsyncMock(
        return_value=WalletBalanceSnapshot(
            sol_lamports=0,
            stable_balances_lamports={USDC_MINT_ADDRESS: 50_000_000},
        )
    )

    decision = await ensure_honest_bankroll_bootstrap(
        trading_db=trading_db,
        wallet_cache=wallet_cache,
        price_reader=None,
        config=mock_app_config,
        logger=logging.getLogger("test"),
    )

    assert decision.action == "replaced_legacy_seed"
    trading_db.upsert_bankroll_balance.assert_awaited_once_with(Decimal("50"))


@pytest.mark.asyncio
async def test_bootstrap_keeps_legacy_seed_when_environment_is_not_fresh(
    mock_app_config: AppConfig,
) -> None:
    mock_app_config.ENABLE_SOL_INPUT = False
    trading_db = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_db.get_bankroll_row = AsyncMock(
        return_value=BankrollRow(
            bankroll_id=1,
            balance_usd=Decimal("100000"),
            updated_ts=datetime.now(timezone.utc),
        )
    )
    trading_db.get_bankroll_bootstrap_state = AsyncMock(
        return_value=BankrollBootstrapState(
            executed_trade_count=1,
            open_position_count=0,
            pending_capital_reservation_count=0,
            unreconciled_trade_intent_count=0,
            unreconciled_maintenance_intent_count=0,
        )
    )
    wallet_cache = create_autospec(WalletBalanceCache, instance=True, spec_set=True)

    decision = await ensure_honest_bankroll_bootstrap(
        trading_db=trading_db,
        wallet_cache=wallet_cache,
        price_reader=None,
        config=mock_app_config,
        logger=logging.getLogger("test"),
    )

    assert decision.action == "noop"
    assert decision.reason == "legacy_seed_present_in_non_fresh_environment"
    trading_db.upsert_bankroll_balance.assert_not_awaited()


@pytest.mark.asyncio
async def test_bootstrap_missing_row_non_fresh_raises(
    mock_app_config: AppConfig,
) -> None:
    trading_db = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_db.get_bankroll_row = AsyncMock(return_value=None)
    trading_db.get_bankroll_bootstrap_state = AsyncMock(
        return_value=BankrollBootstrapState(
            executed_trade_count=1,
            open_position_count=0,
            pending_capital_reservation_count=0,
            unreconciled_trade_intent_count=0,
            unreconciled_maintenance_intent_count=0,
        )
    )
    wallet_cache = create_autospec(WalletBalanceCache, instance=True, spec_set=True)

    with pytest.raises(
        RuntimeError,
        match="Missing trading_bankroll row in a non-fresh environment",
    ):
        await ensure_honest_bankroll_bootstrap(
            trading_db=trading_db,
            wallet_cache=wallet_cache,
            price_reader=None,
            config=mock_app_config,
            logger=logging.getLogger("test"),
        )


@pytest.mark.asyncio
async def test_bootstrap_refuses_degraded_sol_valuation_by_default(
    mock_app_config: AppConfig,
) -> None:
    mock_app_config.ENABLE_SOL_INPUT = True
    mock_app_config.BANKROLL_BOOTSTRAP_ALLOW_STABLE_ONLY_DEGRADED = False
    mock_app_config.ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS,)
    trading_db = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_db.get_bankroll_row = AsyncMock(return_value=None)
    trading_db.get_bankroll_bootstrap_state = AsyncMock(
        return_value=_fresh_bootstrap_state()
    )
    trading_db.get_unreconciled_rail_locks = AsyncMock(
        return_value={USDC_MINT_ADDRESS: Decimal("0")}
    )
    wallet_cache = create_autospec(WalletBalanceCache, instance=True, spec_set=True)
    wallet_cache.get_fresh_balances = AsyncMock(
        return_value=WalletBalanceSnapshot(
            sol_lamports=1_000_000_000,
            stable_balances_lamports={USDC_MINT_ADDRESS: 50_000_000},
        )
    )
    price_reader = create_autospec(PriceReaderPort, instance=True, spec_set=True)
    price_reader.get_best_effort_sol_usd = AsyncMock(return_value=None)

    with pytest.raises(
        RuntimeError,
        match="Honest bankroll bootstrap requires a usable SOL price",
    ):
        await ensure_honest_bankroll_bootstrap(
            trading_db=trading_db,
            wallet_cache=wallet_cache,
            price_reader=price_reader,
            config=mock_app_config,
            logger=logging.getLogger("test"),
        )


@pytest.mark.asyncio
async def test_bootstrap_allows_degraded_stable_only_valuation_when_opted_in(
    mock_app_config: AppConfig,
) -> None:
    mock_app_config.ENABLE_SOL_INPUT = True
    mock_app_config.BANKROLL_BOOTSTRAP_ALLOW_STABLE_ONLY_DEGRADED = True
    mock_app_config.ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS,)
    trading_db = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_db.get_bankroll_row = AsyncMock(return_value=None)
    trading_db.get_bankroll_bootstrap_state = AsyncMock(
        return_value=_fresh_bootstrap_state()
    )
    trading_db.get_unreconciled_rail_locks = AsyncMock(
        return_value={USDC_MINT_ADDRESS: Decimal("0")}
    )
    trading_db.upsert_bankroll_balance = AsyncMock(return_value=Decimal("50"))
    wallet_cache = create_autospec(WalletBalanceCache, instance=True, spec_set=True)
    wallet_cache.get_fresh_balances = AsyncMock(
        return_value=WalletBalanceSnapshot(
            sol_lamports=1_000_000_000,
            stable_balances_lamports={USDC_MINT_ADDRESS: 50_000_000},
        )
    )
    price_reader = create_autospec(PriceReaderPort, instance=True, spec_set=True)
    price_reader.get_best_effort_sol_usd = AsyncMock(return_value=None)

    decision = await ensure_honest_bankroll_bootstrap(
        trading_db=trading_db,
        wallet_cache=wallet_cache,
        price_reader=price_reader,
        config=mock_app_config,
        logger=logging.getLogger("test"),
    )

    assert decision.action == "initialized"
    assert decision.applied_balance_usd == Decimal("50")
    assert decision.wallet_breakdown is not None
    assert decision.wallet_breakdown.wallet_spendable_capital_usd == Decimal("50")
    assert decision.wallet_breakdown.spendable_sol_usd is None
    assert decision.wallet_breakdown.is_partial is True
    assert decision.wallet_breakdown.degraded_reason == "sol_price_unavailable"
    trading_db.upsert_bankroll_balance.assert_awaited_once_with(Decimal("50"))
