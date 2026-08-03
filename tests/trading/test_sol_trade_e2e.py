"""
End-to-end style test for SOL-quoted BUY flow in EntryProcessor.

Covers:
- Capital reservation via Two-Phase Reservation Protocol
- SOL sizing and SOL route execution
- FX metadata attachment on execution receipt
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from types import SimpleNamespace
from decimal import Decimal
from datetime import datetime, timezone

from helios.config import AppConfig
from helios.trading.entry.processor import EntryProcessor
from helios.trading.price_oracle import SolUsdQuote
from helios.trading.result_types import ReservationCreated
from helios.constants import WSOL_MINT_ADDRESS


@pytest.mark.asyncio
async def test_sol_quoted_buy_full_flow():
    """SOL-quoted prediction goes through reserve → execute SOL route with FX metadata."""
    config = MagicMock(spec=AppConfig)
    config.TRADING_DRY_RUN = False
    config.ENABLE_SOL_INPUT = True
    config.USDC_MINT_ADDRESS = "USDC_MINT"
    config.SOL_TRADE_PRICE_MAX_AGE_SECONDS = 300
    config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000

    db_core = MagicMock()
    # Transaction session for execution intent
    async_cm = MagicMock()
    session = MagicMock()
    async_cm.__aenter__ = AsyncMock(return_value=session)
    async_cm.__aexit__ = AsyncMock(return_value=None)
    db_core.transaction_session.return_value = async_cm

    # DAO stub for intents and pending signatures
    dao = AsyncMock()
    dao.create_execution_intent = AsyncMock()
    dao.update_pending_tx_sig = AsyncMock()
    dao.update_intent_executed = AsyncMock()
    dao.has_unreconciled_maintenance_lock = AsyncMock(return_value=False)
    dao.get_unreconciled_rail_locks = AsyncMock(return_value={})

    # Patch TradingDataAccess used inside EntryProcessor to our stub
    with patch("helios.trading.entry.processor.TradingDataAccess") as mock_td:
        mock_td.return_value = dao

        engine = MagicMock()
        engine.should_buy = AsyncMock(
            return_value=SimpleNamespace(
                should_buy=True, trade_size_usd=Decimal("100.00")
            )
        )

        bankroll = AsyncMock()
        bankroll.reserve_capital_atomic = AsyncMock(
            return_value=ReservationCreated(
                reservation_id=1,
                amount_usd=Decimal("100.00"),
            )
        )

        screener = MagicMock()
        screener.check_token_security = AsyncMock(
            return_value=(True, None, {"score": 100})
        )

        wallet_cache = SimpleNamespace()
        # Enough SOL to cover trade + fee buffer
        wallet_cache.get_sol_balance = AsyncMock(return_value=2_500_000_000)
        wallet_cache.get_fresh_sol_balance = AsyncMock(return_value=2_500_000_000)
        wallet_cache.invalidate = MagicMock()

        price_oracle = AsyncMock()
        price_oracle.get_best_effort_sol_usd_quote = AsyncMock(
            return_value=SolUsdQuote(
                price=Decimal("50.0"),
                timestamp=datetime.now(timezone.utc),
                confidence="HIGH",
                pools_used=("P1", "P2"),
                source="db_committee_snapshots",
                source_age_seconds=0.0,
                cache_age_seconds=0.0,
            )
        )
        price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.0"))

        execution_handler = MagicMock()
        execution_handler.execute_sol_buy = AsyncMock(
            return_value={
                "tx_sig": "sol_route_tx",
                "qty_in": 2.0,
                "qty_out": 100.0,
                "fee_lamports": 10_000_000,
                "price_usd": "0.50",
            }
        )

        metrics = AsyncMock()

        processor = EntryProcessor(
            config=config,
            db_core=db_core,
            engine=engine,
            bankroll=bankroll,
            screener=screener,
            execution_handler=execution_handler,
            metrics=metrics,
            wallet_cache=wallet_cache,
            price_oracle=price_oracle,
        )

        prediction = {
            "id": 1,
            "pool_address": "pool_sol_e2e",
            "main_token_address": "TokenMint123",
            "quote_mint": WSOL_MINT_ADDRESS,
            "program_id": "prog_sol",
            "ts_utc": datetime.now(timezone.utc),
        }

        result = await processor.process(prediction, worker_id="worker_e2e")

        # Reservation and intent created
        bankroll.reserve_capital_atomic.assert_awaited_once()
        dao.create_execution_intent.assert_awaited_once()
        assert result["reservation_succeeded"] is True
        assert result.get("reservation_id") == 1

        # Pending tx sig written at least once (pending_* and then final tx_sig)
        assert dao.update_pending_tx_sig.await_count >= 1

        # SOL route used via execute_sol_buy and FX metadata attached
        execution_handler.execute_sol_buy.assert_awaited_once()
        assert result["execution_success"] is True
        receipt = result["execution_receipt"]
        assert receipt["tx_sig"] == "sol_route_tx"
        assert receipt.get("fx_rate") == Decimal("50.0")
        assert receipt.get("fx_estimated") in (True, False)
