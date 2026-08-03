"""Unit tests for centralized trade execution slippage retries."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock, call, create_autospec, patch

import pytest

from helios.constants import (
    MAX_EXIT_SLIPPAGE_BPS,
    MAX_SLIPPAGE_BPS,
    USDC_MINT_ADDRESS,
)
from helios.trading.common.execution_handler import TradeExecutionHandler
from helios.trading.executor import (
    JupiterExecutor,
    PermanentProgramError,
    SlippageOnchainError,
)
from helios.trading.executor.types import TradeReceipt


def _make_receipt(*, tx_sig: str) -> TradeReceipt:
    return TradeReceipt(
        tx_sig=tx_sig,
        price_usd=1.0,
        qty_in=1.0,
        qty_out=1.0,
        fee_lamports=5_000,
        input_mint="in",
        output_mint="out",
        slippage_bps=50,
        slot=None,
        block_time=None,
    )


@pytest.fixture
def mock_jupiter_executor() -> JupiterExecutor:
    executor = create_autospec(JupiterExecutor, instance=True, spec_set=True)
    executor.buy.return_value = _make_receipt(tx_sig="buy")
    executor.buy_with_sol.return_value = _make_receipt(tx_sig="buy_sol")
    executor.sell.return_value = _make_receipt(tx_sig="sell")
    executor.sell_to_sol.return_value = _make_receipt(tx_sig="sell_sol")
    executor.swap_usd.return_value = _make_receipt(tx_sig="swap_usd")
    executor.swap_lamports.return_value = _make_receipt(tx_sig="swap_lamports")
    return executor


class TestTradeExecutionHandlerBuyPaths:
    @pytest.mark.asyncio
    async def test_execute_buy_success_calls_executor_buy_with_base_bps_and_attempt0(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """Calls `executor.buy` with computed starting slippage and attempt=0."""
        mock_app_config.SWAP_PROVIDER = "direct"
        mock_app_config.DIRECT_SWAP_BUY_SLIPPAGE_BPS = 200
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)

        output_mint = "TokenMint111111111111111111111111111111111"
        qty_usd = Decimal("12.34")
        pool_address = "Pool1111111111111111111111111111111111111"
        program_id = "Prog1111111111111111111111111111111111111"

        receipt = await handler.execute_buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint=output_mint,
            qty_usd=qty_usd,
            context_id=pool_address,
            pool_address=pool_address,
            program_id=program_id,
        )

        assert receipt["tx_sig"] == "buy"

        mock_jupiter_executor.buy.assert_awaited_once_with(
            input_mint=USDC_MINT_ADDRESS,
            output_mint=output_mint,
            qty_usd=qty_usd,
            slippage_bps=200,
            attempt=0,
            pool_address=pool_address,
            program_id=program_id,
            tx_sig_hook=None,
        )

    @pytest.mark.asyncio
    async def test_execute_sol_buy_success_calls_executor_buy_with_sol_with_base_bps_and_attempt0(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """Routes SOL buys via `executor.buy_with_sol` with attempt=0."""
        mock_app_config.DIRECT_SWAP_BUY_SLIPPAGE_BPS = 200
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)

        pool_address = "Pool1111111111111111111111111111111111111"
        program_id = "Prog1111111111111111111111111111111111111"
        output_mint = "TokenMint111111111111111111111111111111111"
        sol_lamports = 1_234_567_890

        receipt = await handler.execute_sol_buy(
            pool_address=pool_address,
            program_id=program_id,
            output_mint=output_mint,
            sol_lamports=sol_lamports,
            sol_price_usd=Decimal("150.0"),
            fx_estimated=True,
            context_id=pool_address,
        )

        assert receipt["tx_sig"] == "buy_sol"

        mock_jupiter_executor.buy_with_sol.assert_awaited_once_with(
            output_mint=output_mint,
            sol_lamports=sol_lamports,
            sol_price_usd=Decimal("150.0"),
            fx_estimated=True,
            pool_address=pool_address,
            program_id=program_id,
            slippage_bps=200,
            attempt=0,
            tx_sig_hook=None,
        )


class TestTradeExecutionHandlerSellPaths:
    @pytest.mark.asyncio
    async def test_execute_sell_success_calls_executor_sell_with_exit_slippage_and_attempt0(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """Calls `executor.sell` with `MAX_EXIT_SLIPPAGE_BPS` and attempt=0."""
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)

        input_mint = "TokenMint111111111111111111111111111111111"
        qty_lamports = 42
        pool_address = "Pool1111111111111111111111111111111111111"
        program_id = "Prog1111111111111111111111111111111111111"

        receipt = await handler.execute_sell(
            input_mint=input_mint,
            output_mint=USDC_MINT_ADDRESS,
            qty_lamports=qty_lamports,
            context_id="position_123",
            pool_address=pool_address,
            program_id=program_id,
        )

        assert receipt["tx_sig"] == "sell"

        mock_jupiter_executor.sell.assert_awaited_once_with(
            input_mint=input_mint,
            output_mint=USDC_MINT_ADDRESS,
            qty_token=qty_lamports,
            slippage_bps=MAX_EXIT_SLIPPAGE_BPS,
            attempt=0,
            pool_address=pool_address,
            program_id=program_id,
        )

    @pytest.mark.asyncio
    async def test_execute_sol_sell_success_calls_executor_sell_to_sol_with_exit_slippage_and_attempt0(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """Routes SOL exits via `executor.sell_to_sol` with attempt=0."""
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)

        input_mint = "TokenMint111111111111111111111111111111111"
        qty_lamports = 123_456
        pool_address = "Pool1111111111111111111111111111111111111"
        program_id = "Prog1111111111111111111111111111111111111"
        sol_price_usd = Decimal("245.50")

        receipt = await handler.execute_sol_sell(
            input_mint=input_mint,
            qty_lamports=qty_lamports,
            context_id="position_123",
            pool_address=pool_address,
            program_id=program_id,
            sol_price_usd=sol_price_usd,
            fx_estimated=True,
        )

        assert receipt["tx_sig"] == "sell_sol"

        mock_jupiter_executor.sell_to_sol.assert_awaited_once_with(
            input_mint=input_mint,
            qty_token=qty_lamports,
            slippage_bps=MAX_EXIT_SLIPPAGE_BPS,
            attempt=0,
            pool_address=pool_address,
            program_id=program_id,
            sol_price_usd=sol_price_usd,
            fx_estimated=True,
        )

    @pytest.mark.asyncio
    async def test_execute_sol_sell_retries_direct_exits_from_configured_base_to_ceiling(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """SOL-quoted direct exits should climb from configured sell base BPS."""
        mock_app_config.SWAP_PROVIDER = "direct"
        mock_app_config.SOL_QUOTED_TRADING_USE_DIRECT_EXITS = True
        mock_app_config.SLIPPAGE_RETRY_ENABLED = True
        mock_app_config.SLIPPAGE_RETRY_MAX_ATTEMPTS = 2
        mock_app_config.SLIPPAGE_RETRY_STEP_BPS = 200
        mock_app_config.SLIPPAGE_RETRY_CEILING_BPS = 1000
        mock_app_config.DIRECT_SWAP_SELL_SLIPPAGE_BPS = 1200
        mock_app_config.DIRECT_SWAP_SELL_SLIPPAGE_CEILING_BPS = 1600
        receipt = _make_receipt(tx_sig="direct_sell_sol")
        mock_jupiter_executor.sell_to_sol.side_effect = [
            SlippageOnchainError("slippage", code=6004),
            SlippageOnchainError("slippage", code=6004),
            receipt,
        ]
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)

        result = await handler.execute_sol_sell(
            input_mint="TokenMint111111111111111111111111111111111",
            qty_lamports=1_000_000,
            context_id="position_123",
            pool_address="Pool1111111111111111111111111111111111111",
            program_id="Prog1111111111111111111111111111111111111",
            sol_price_usd=Decimal("225"),
            fx_estimated=False,
        )

        assert result is receipt
        assert mock_jupiter_executor.sell_to_sol.await_args_list == [
            call(
                input_mint="TokenMint111111111111111111111111111111111",
                qty_token=1_000_000,
                slippage_bps=1200,
                attempt=0,
                pool_address="Pool1111111111111111111111111111111111111",
                program_id="Prog1111111111111111111111111111111111111",
                sol_price_usd=Decimal("225"),
                fx_estimated=False,
            ),
            call(
                input_mint="TokenMint111111111111111111111111111111111",
                qty_token=1_000_000,
                slippage_bps=1400,
                attempt=1,
                pool_address="Pool1111111111111111111111111111111111111",
                program_id="Prog1111111111111111111111111111111111111",
                sol_price_usd=Decimal("225"),
                fx_estimated=False,
            ),
            call(
                input_mint="TokenMint111111111111111111111111111111111",
                qty_token=1_000_000,
                slippage_bps=1600,
                attempt=2,
                pool_address="Pool1111111111111111111111111111111111111",
                program_id="Prog1111111111111111111111111111111111111",
                sol_price_usd=Decimal("225"),
                fx_estimated=False,
            ),
        ]

    @pytest.mark.asyncio
    async def test_execute_sol_sell_without_direct_exits_ignores_direct_sell_ladder(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """Aggregator SOL exits must not inherit the direct-sell rescue ladder."""
        mock_app_config.SWAP_PROVIDER = "direct"
        mock_app_config.SOL_QUOTED_TRADING_USE_DIRECT_EXITS = False
        mock_app_config.SLIPPAGE_RETRY_ENABLED = True
        mock_app_config.SLIPPAGE_RETRY_MAX_ATTEMPTS = 1
        mock_app_config.SLIPPAGE_RETRY_STEP_BPS = 50
        mock_app_config.SLIPPAGE_RETRY_CEILING_BPS = 200
        mock_app_config.DIRECT_SWAP_SELL_SLIPPAGE_BPS = 1200
        mock_app_config.DIRECT_SWAP_SELL_SLIPPAGE_CEILING_BPS = 3000
        mock_app_config.DIRECT_SWAP_SELL_SLIPPAGE_RETRY_MAX_ATTEMPTS = 9
        receipt = _make_receipt(tx_sig="aggregated_sell_sol")
        mock_jupiter_executor.sell_to_sol.side_effect = [
            SlippageOnchainError("slippage", code=6004),
            receipt,
        ]
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)

        result = await handler.execute_sol_sell(
            input_mint="TokenMint111111111111111111111111111111111",
            qty_lamports=1_000_000,
            context_id="position_123",
            pool_address="Pool1111111111111111111111111111111111111",
            program_id="Prog1111111111111111111111111111111111111",
            sol_price_usd=Decimal("225"),
            fx_estimated=False,
        )

        assert result is receipt
        assert [
            awaited.kwargs["slippage_bps"]
            for awaited in mock_jupiter_executor.sell_to_sol.await_args_list
        ] == [MAX_EXIT_SLIPPAGE_BPS, 150]
        assert [
            awaited.kwargs["attempt"]
            for awaited in mock_jupiter_executor.sell_to_sol.await_args_list
        ] == [0, 1]

    @pytest.mark.asyncio
    async def test_execute_maintenance_buy_uses_aggregated_swap_path(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """Off-hot-path maintenance buys bypass direct routing and use `swap_usd`."""
        mock_app_config.DIRECT_SWAP_BUY_SLIPPAGE_BPS = 200
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)

        receipt = await handler.execute_maintenance_buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="WSOL_MINT",
            qty_usd=Decimal("25"),
            context_id="maintenance:BUY_SOL",
        )

        assert receipt["tx_sig"] == "swap_usd"
        mock_jupiter_executor.swap_usd.assert_awaited_once_with(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="WSOL_MINT",
            qty_usd=Decimal("25"),
            slippage_bps=MAX_SLIPPAGE_BPS,
            attempt=0,
            tx_sig_hook=None,
        )

    @pytest.mark.asyncio
    async def test_execute_maintenance_sell_uses_aggregated_swap_path(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """Off-hot-path maintenance sells bypass direct routing and use `swap_lamports`."""
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)

        receipt = await handler.execute_maintenance_sell(
            input_mint="WSOL_MINT",
            output_mint=USDC_MINT_ADDRESS,
            qty_lamports=123_456,
            context_id="maintenance:SELL_SOL",
        )

        assert receipt["tx_sig"] == "swap_lamports"
        mock_jupiter_executor.swap_lamports.assert_awaited_once_with(
            input_mint="WSOL_MINT",
            output_mint=USDC_MINT_ADDRESS,
            qty_lamports=123_456,
            slippage_bps=MAX_EXIT_SLIPPAGE_BPS,
            attempt=0,
            tx_sig_hook=None,
        )

    @pytest.mark.asyncio
    async def test_execute_maintenance_sell_ignores_direct_sell_override(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """Maintenance sells stay on aggregator slippage defaults even in direct mode."""
        mock_app_config.SWAP_PROVIDER = "direct"
        mock_app_config.DIRECT_SWAP_SELL_SLIPPAGE_BPS = 150
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)

        await handler.execute_maintenance_sell(
            input_mint="WSOL_MINT",
            output_mint=USDC_MINT_ADDRESS,
            qty_lamports=123_456,
            context_id="maintenance:SELL_SOL",
        )

        assert (
            mock_jupiter_executor.swap_lamports.await_args.kwargs["slippage_bps"]
            == MAX_EXIT_SLIPPAGE_BPS
        )

    @pytest.mark.asyncio
    async def test_execute_maintenance_sell_passes_tx_sig_hook_to_executor(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """Maintenance tx hooks are threaded into the executor send path."""
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)
        tx_sig_hook = AsyncMock(return_value=None)

        receipt = await handler.execute_maintenance_sell(
            input_mint="WSOL_MINT",
            output_mint=USDC_MINT_ADDRESS,
            qty_lamports=123_456,
            context_id="maintenance:SELL_SOL",
            tx_sig_hook=tx_sig_hook,
        )

        assert receipt["tx_sig"] == "swap_lamports"
        mock_jupiter_executor.swap_lamports.assert_awaited_once_with(
            input_mint="WSOL_MINT",
            output_mint=USDC_MINT_ADDRESS,
            qty_lamports=123_456,
            slippage_bps=MAX_EXIT_SLIPPAGE_BPS,
            attempt=0,
            tx_sig_hook=tx_sig_hook,
        )


class TestTradeExecutionHandlerRetryLogic:
    @pytest.mark.asyncio
    async def test_execute_with_retries_slippage_then_success_increments_bps_and_attempt(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """Retries after slippage error, stepping bps and incrementing attempt."""
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)
        handler.retry_enabled = True
        handler.max_attempts = 3
        handler.step_bps = 25

        receipt = _make_receipt(tx_sig="ok")
        execution_func = AsyncMock(
            side_effect=[
                SlippageOnchainError("slippage", code=6001),
                receipt,
            ]
        )

        result = await handler._execute_with_retries(
            execution_func=execution_func,
            base_bps=50,
            ceiling_bps=100,
            context_id="ctx",
            context_desc="BUY",
        )

        assert result is receipt
        assert execution_func.await_args_list == [call(50, 0), call(75, 1)]

    @pytest.mark.asyncio
    async def test_execute_buy_retries_direct_entries_from_configured_base_to_ceiling(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """Direct-entry buys should climb from configured base BPS instead of pinning retries."""
        mock_app_config.SWAP_PROVIDER = "direct"
        mock_app_config.SLIPPAGE_RETRY_ENABLED = True
        mock_app_config.SLIPPAGE_RETRY_MAX_ATTEMPTS = 2
        mock_app_config.SLIPPAGE_RETRY_STEP_BPS = 50
        mock_app_config.SLIPPAGE_RETRY_CEILING_BPS = 300
        mock_app_config.DIRECT_SWAP_BUY_SLIPPAGE_BPS = 200
        receipt = _make_receipt(tx_sig="direct_buy")
        mock_jupiter_executor.buy.side_effect = [
            SlippageOnchainError("slippage", code=6004),
            SlippageOnchainError("slippage", code=6004),
            receipt,
        ]
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)

        result = await handler.execute_buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="TokenMint111111111111111111111111111111111",
            qty_usd=Decimal("10"),
            context_id="Pool1111111111111111111111111111111111111",
            pool_address="Pool1111111111111111111111111111111111111",
            program_id="Prog1111111111111111111111111111111111111",
        )

        assert result is receipt
        assert mock_jupiter_executor.buy.await_args_list == [
            call(
                input_mint=USDC_MINT_ADDRESS,
                output_mint="TokenMint111111111111111111111111111111111",
                qty_usd=Decimal("10"),
                slippage_bps=200,
                attempt=0,
                pool_address="Pool1111111111111111111111111111111111111",
                program_id="Prog1111111111111111111111111111111111111",
                tx_sig_hook=None,
            ),
            call(
                input_mint=USDC_MINT_ADDRESS,
                output_mint="TokenMint111111111111111111111111111111111",
                qty_usd=Decimal("10"),
                slippage_bps=250,
                attempt=1,
                pool_address="Pool1111111111111111111111111111111111111",
                program_id="Prog1111111111111111111111111111111111111",
                tx_sig_hook=None,
            ),
            call(
                input_mint=USDC_MINT_ADDRESS,
                output_mint="TokenMint111111111111111111111111111111111",
                qty_usd=Decimal("10"),
                slippage_bps=300,
                attempt=2,
                pool_address="Pool1111111111111111111111111111111111111",
                program_id="Prog1111111111111111111111111111111111111",
                tx_sig_hook=None,
            ),
        ]

    @pytest.mark.asyncio
    async def test_execute_sell_retries_direct_exits_from_configured_base_to_ceiling(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """Direct exits should climb from configured sell base BPS instead of pinning retries."""
        mock_app_config.SWAP_PROVIDER = "direct"
        mock_app_config.SLIPPAGE_RETRY_ENABLED = True
        mock_app_config.SLIPPAGE_RETRY_MAX_ATTEMPTS = 2
        mock_app_config.SLIPPAGE_RETRY_STEP_BPS = 50
        mock_app_config.SLIPPAGE_RETRY_CEILING_BPS = 300
        mock_app_config.DIRECT_SWAP_SELL_SLIPPAGE_BPS = 150
        receipt = _make_receipt(tx_sig="direct_sell")
        mock_jupiter_executor.sell.side_effect = [
            SlippageOnchainError("slippage", code=6004),
            SlippageOnchainError("slippage", code=6004),
            receipt,
        ]
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)

        result = await handler.execute_sell(
            input_mint="TokenMint111111111111111111111111111111111",
            output_mint=USDC_MINT_ADDRESS,
            qty_lamports=1_000_000,
            context_id="position_123",
            pool_address="Pool1111111111111111111111111111111111111",
            program_id="Prog1111111111111111111111111111111111111",
        )

        assert result is receipt
        assert mock_jupiter_executor.sell.await_args_list == [
            call(
                input_mint="TokenMint111111111111111111111111111111111",
                output_mint=USDC_MINT_ADDRESS,
                qty_token=1_000_000,
                slippage_bps=150,
                attempt=0,
                pool_address="Pool1111111111111111111111111111111111111",
                program_id="Prog1111111111111111111111111111111111111",
            ),
            call(
                input_mint="TokenMint111111111111111111111111111111111",
                output_mint=USDC_MINT_ADDRESS,
                qty_token=1_000_000,
                slippage_bps=200,
                attempt=1,
                pool_address="Pool1111111111111111111111111111111111111",
                program_id="Prog1111111111111111111111111111111111111",
            ),
            call(
                input_mint="TokenMint111111111111111111111111111111111",
                output_mint=USDC_MINT_ADDRESS,
                qty_token=1_000_000,
                slippage_bps=250,
                attempt=2,
                pool_address="Pool1111111111111111111111111111111111111",
                program_id="Prog1111111111111111111111111111111111111",
            ),
        ]

    @pytest.mark.asyncio
    async def test_execute_sell_uses_direct_sell_rescue_ladder_from_render_like_config(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """Production direct sells should retry well beyond the global entry ceiling."""
        mock_app_config.SWAP_PROVIDER = "direct"
        mock_app_config.SLIPPAGE_RETRY_ENABLED = True
        mock_app_config.SLIPPAGE_RETRY_MAX_ATTEMPTS = 2
        mock_app_config.SLIPPAGE_RETRY_STEP_BPS = 200
        mock_app_config.SLIPPAGE_RETRY_CEILING_BPS = 1000
        mock_app_config.DIRECT_SWAP_SELL_SLIPPAGE_BPS = 1200
        mock_app_config.DIRECT_SWAP_SELL_SLIPPAGE_CEILING_BPS = 3000
        mock_app_config.DIRECT_SWAP_SELL_SLIPPAGE_RETRY_MAX_ATTEMPTS = 9
        receipt = _make_receipt(tx_sig="direct_sell_rescued")
        mock_jupiter_executor.sell.side_effect = [
            *(SlippageOnchainError("slippage", code=6004) for _ in range(9)),
            receipt,
        ]
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)

        result = await handler.execute_sell(
            input_mint="TokenMint111111111111111111111111111111111",
            output_mint=USDC_MINT_ADDRESS,
            qty_lamports=1_000_000,
            context_id="position_123",
            pool_address="Pool1111111111111111111111111111111111111",
            program_id="Prog1111111111111111111111111111111111111",
        )

        assert result is receipt
        assert [
            awaited.kwargs["slippage_bps"]
            for awaited in mock_jupiter_executor.sell.await_args_list
        ] == list(range(1200, 3001, 200))
        assert [
            awaited.kwargs["attempt"]
            for awaited in mock_jupiter_executor.sell.await_args_list
        ] == list(range(10))

    @pytest.mark.asyncio
    async def test_execute_with_retries_logger_failures_still_retry_and_succeed(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """Best-effort retry logging must not block slippage escalation or success."""
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)
        handler.retry_enabled = True
        handler.max_attempts = 3
        handler.step_bps = 25

        receipt = _make_receipt(tx_sig="ok")
        execution_func = AsyncMock(
            side_effect=[
                SlippageOnchainError("slippage", code=6001),
                receipt,
            ]
        )

        with (
            patch(
                "helios.trading.common.execution_handler.logger.info",
                side_effect=RuntimeError("logger down"),
            ),
            patch(
                "helios.trading.common.execution_handler.logger.warning",
                side_effect=RuntimeError("logger down"),
            ),
        ):
            result = await handler._execute_with_retries(
                execution_func=execution_func,
                base_bps=50,
                ceiling_bps=100,
                context_id="ctx",
                context_desc="BUY",
            )

        assert result is receipt
        assert execution_func.await_args_list == [call(50, 0), call(75, 1)]

    @pytest.mark.asyncio
    async def test_execute_with_retries_slippage_exhausted_by_max_attempts_raises(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """Raises when slippage persists beyond `max_attempts`."""
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)
        handler.retry_enabled = True
        handler.max_attempts = 1
        handler.step_bps = 10

        execution_func = AsyncMock(
            side_effect=[
                SlippageOnchainError("slippage-first"),
                SlippageOnchainError("slippage-second"),
            ]
        )

        with pytest.raises(SlippageOnchainError):
            await handler._execute_with_retries(
                execution_func=execution_func,
                base_bps=50,
                ceiling_bps=100,
                context_id="ctx",
                context_desc="SELL",
            )

        assert execution_func.await_args_list == [call(50, 0), call(60, 1)]

    @pytest.mark.asyncio
    async def test_execute_with_retries_slippage_exhausted_by_ceiling_raises_without_retry(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """Raises immediately when the current slippage is already at the ceiling."""
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)
        handler.retry_enabled = True
        handler.max_attempts = 10
        handler.step_bps = 10

        execution_func = AsyncMock(side_effect=SlippageOnchainError("slippage"))

        with pytest.raises(SlippageOnchainError):
            await handler._execute_with_retries(
                execution_func=execution_func,
                base_bps=100,
                ceiling_bps=100,
                context_id="ctx",
                context_desc="SELL",
            )

        assert execution_func.await_args_list == [call(100, 0)]

    @pytest.mark.asyncio
    async def test_execute_with_retries_retry_disabled_raises_without_retry(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """Does not retry slippage errors when `retry_enabled` is False."""
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)
        handler.retry_enabled = False

        execution_func = AsyncMock(side_effect=SlippageOnchainError("slippage"))

        with pytest.raises(SlippageOnchainError):
            await handler._execute_with_retries(
                execution_func=execution_func,
                base_bps=50,
                ceiling_bps=100,
                context_id="ctx",
                context_desc="BUY",
            )

        assert execution_func.await_args_list == [call(50, 0)]

    @pytest.mark.asyncio
    async def test_execute_with_retries_permanent_program_error_does_not_retry(
        self, mock_app_config, mock_jupiter_executor: JupiterExecutor
    ) -> None:
        """Never retries `PermanentProgramError` regardless of retry settings."""
        handler = TradeExecutionHandler(mock_app_config, mock_jupiter_executor)
        handler.retry_enabled = True
        handler.max_attempts = 3

        execution_func = AsyncMock(
            side_effect=PermanentProgramError("permanent", code=123)
        )

        with pytest.raises(PermanentProgramError):
            await handler._execute_with_retries(
                execution_func=execution_func,
                base_bps=50,
                ceiling_bps=200,
                context_id="ctx",
                context_desc="BUY",
            )

        assert execution_func.await_args_list == [call(50, 0)]
