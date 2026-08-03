"""
Tests for SOL-quoted exits in PriceMonitorTask.

Verifies:
- SOL-quoted pools exit to WSOL
- FX metadata (fx_rate, fx_estimated) is attached for SELL receipts
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from decimal import Decimal

from helios.config import AppConfig
from helios.constants import WSOL_MINT_ADDRESS
from helios.trading.tasks.monitor import PriceMonitorTask


@pytest.mark.asyncio
async def test_sol_quoted_sell_populates_exit_fx_metadata():
    """SOL-quoted SELL should exit to SOL and attach FX metadata."""
    config = MagicMock(spec=AppConfig)
    config.ENABLE_SOL_INPUT = True
    config.SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING = True
    config.MAX_EXIT_SLIPPAGE_BPS = 100
    config.SLIPPAGE_RETRY_ENABLED = False
    config.SLIPPAGE_RETRY_MAX_ATTEMPTS = 0
    config.SLIPPAGE_RETRY_STEP_BPS = 50
    config.SLIPPAGE_RETRY_BASE_BPS = 50
    config.MAX_SLIPPAGE_BPS = 100
    config.SLIPPAGE_RETRY_CEILING_BPS = 200
    config.OPEN_POSITION_STATE_FLOOR_ENABLED = False
    config.POSITION_CLOSE_GRACE_PERIOD_MINUTES = 0
    config.SOL_USD_FALLBACK = Decimal("42.0")

    db_core = MagicMock()
    # Transaction session context manager
    async_cm = MagicMock()
    session = MagicMock()
    async_cm.__aenter__ = AsyncMock(return_value=session)
    async_cm.__aexit__ = AsyncMock(return_value=None)
    db_core.transaction_session.return_value = async_cm

    # Pool metadata: SOL-quoted pool
    db_core._execute_query_async = AsyncMock(
        return_value={"program_id": "prog_sol", "quote_mint": WSOL_MINT_ADDRESS}
    )

    # Patch TradingDataAccess created inside PriceMonitorTask
    with patch("helios.trading.tasks.monitor.TradingDataAccess") as mock_td:
        trading_db = MagicMock()
        trading_db.extend_pipeline_boost_flag = AsyncMock()
        trading_db.clear_pipeline_boost_flag = AsyncMock()
        mock_td.return_value = trading_db

        registry = MagicMock()
        registry.mark_closed = AsyncMock()

        executor = MagicMock()
        executor.sell_to_sol = AsyncMock(
            return_value={
                "tx_sig": "sell_sol_tx",
                "price_usd": "1.5",
                "qty_in": Decimal("100"),
                "qty_out": Decimal("150"),
                "fee_lamports": 5_000_000,
                "input_mint": "TokenMint123",
                "output_mint": WSOL_MINT_ADDRESS,
                "slippage_bps": 100,
            }
        )
        executor._decimals_cache = MagicMock()
        executor._decimals_cache.get_or_fetch = AsyncMock(return_value=6)

        trade_logger = MagicMock()
        trade_logger.log_sell = AsyncMock()

        metrics = MagicMock()
        metrics.increment_sells_executed = AsyncMock()
        metrics.increment_executor_errors = AsyncMock()
        price_resolver = MagicMock()
        price_resolver.oracle = MagicMock()
        price_resolver.oracle.get_best_effort_sol_usd = AsyncMock(
            return_value=Decimal("55.0")
        )
        price_resolver.oracle.get_sol_usd_display = AsyncMock(
            return_value=Decimal("42.0")
        )

        monitor = PriceMonitorTask(
            config=config,
            db_core=db_core,
            registry=registry,
            executor=executor,
            trade_logger=trade_logger,
            metrics=metrics,
            price_resolver=price_resolver,
        )

        position = {
            "id": 1,
            "pool_address": "pool_sol",
            "token_mint_address": "TokenMint123",
            "entry_qty": Decimal("100"),
            "entry_price_usd": Decimal("1.0"),
            "entry_fx_rate": Decimal("50.0"),
        }

        success = await monitor._execute_sell(position, "take_profit")

        assert success is True
        executor.sell_to_sol.assert_awaited_once()

        # Inspect receipt passed to log_sell for FX metadata
        assert trade_logger.log_sell.call_count == 1
        args, _kwargs = trade_logger.log_sell.call_args
        receipt_arg = args[0]
        position_arg = args[1]
        assert position_arg["id"] == 1
        assert receipt_arg["output_mint"] == WSOL_MINT_ADDRESS
        assert receipt_arg.get("fx_rate") == Decimal("55.0")
        assert receipt_arg.get("fx_estimated") is False
