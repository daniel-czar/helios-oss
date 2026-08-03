"""Unit tests for attempt propagation in direct swaps.

These tests verify that the `attempt` parameter flows:
`TradeExecutor.buy/sell(...) -> DirectSwapExecutor.execute(..., attempt=...)`.

This is a safety contract used for retry/jito escalation logic.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from helios.config import AppConfig
from helios.constants import USDC_MINT_ADDRESS
from helios.trading.direct_swap.registry import RAYDIUM_CPMM_PROGRAM
from helios.trading.executor.direct_executor import DirectSwapExecutor
from helios.trading.executor.trade_executor import TradeExecutor
from helios.trading.executor.transaction_sender import TransactionSender


class TestAttemptThreading:
    """Test that attempt parameter flows through direct swap execution."""

    @pytest.fixture
    def direct_swap_config(self, mock_app_config: Any) -> AppConfig:
        """Config tuned for deterministic direct swap unit tests."""
        mock_app_config.SWAP_PROVIDER = "direct"
        mock_app_config.DIRECT_SWAP_BUY_SLIPPAGE_BPS = 1000
        mock_app_config.DIRECT_SWAP_SELL_SLIPPAGE_BPS = 1500
        mock_app_config.PRIORITY_FEE_LAMPORTS = 5000
        mock_app_config.JUP_PROVIDER = "JUP_V1"

        # `TradeExecutor.__init__` evaluates this attribute even in direct mode.
        mock_app_config.JUPITER_API_BASE_URL = "https://example.invalid"
        return mock_app_config

    @pytest.fixture
    def executor(self, direct_swap_config: AppConfig) -> TradeExecutor:
        """TradeExecutor with injected mocks (no RPC/HTTP/Jito initialization)."""
        wallet = MagicMock()
        metrics = MagicMock()

        fake_http = MagicMock()
        fake_http.client = MagicMock()

        direct_executor = MagicMock(spec=DirectSwapExecutor)
        direct_executor.is_supported.return_value = True
        direct_executor.execute = AsyncMock(  # type: ignore[method-assign]
            return_value={
                "tx_sig": "test_sig",
                "price_usd": Decimal("0"),
                "qty_in": Decimal("10"),
                "qty_out": Decimal("1000"),
                "fee_lamports": 5000,
                "input_mint": USDC_MINT_ADDRESS,
                "output_mint": "output_mint",
                "slippage_bps": 1000,
                "slot": None,
                "block_time": None,
            }
        )

        tx_sender = create_autospec(TransactionSender, instance=True, spec_set=True)
        tx_sender.send_and_confirm = AsyncMock(
            return_value=("tx_sig", None, None, 5000)
        )  # type: ignore[method-assign]

        return TradeExecutor(
            config=direct_swap_config,
            wallet=wallet,  # type: ignore[arg-type]
            metrics=metrics,  # type: ignore[arg-type]
            http_client=fake_http,
            rpc_pool=MagicMock(),
            decimals_cache=MagicMock(),
            quote_service=MagicMock(),
            tx_sender=tx_sender,  # type: ignore[arg-type]
            jito_adapter=MagicMock(),
            direct_executor=direct_executor,  # type: ignore[arg-type]
        )

    @pytest.mark.asyncio
    async def test_buy_passes_attempt_to_direct_swap(self, executor):
        """Test that buy() passes attempt parameter to _execute_direct_swap()."""
        pool_address = "7XawhbbxtsRcQA8KTkHT9f9nc6d69UwqCDh6U5EEbEmX"
        program_id = RAYDIUM_CPMM_PROGRAM
        output_mint = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"

        await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint=output_mint,
            qty_usd=Decimal("10.0"),
            slippage_bps=100,
            pool_address=pool_address,
            program_id=program_id,
            attempt=2,
        )

        # Verify attempt was passed through and the caller-selected slippage survives.
        executor._direct.execute.assert_called_once()  # type: ignore[attr-defined]
        call_kwargs = executor._direct.execute.call_args.kwargs  # type: ignore[attr-defined]
        assert call_kwargs.get("attempt") == 2
        assert call_kwargs.get("slippage_bps") == 100

    @pytest.mark.asyncio
    async def test_sell_passes_attempt_to_direct_swap(self, executor):
        """Test that sell() passes attempt parameter to _execute_direct_swap()."""
        pool_address = "7XawhbbxtsRcQA8KTkHT9f9nc6d69UwqCDh6U5EEbEmX"
        program_id = RAYDIUM_CPMM_PROGRAM
        input_mint = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"

        executor._direct.execute.reset_mock()  # type: ignore[attr-defined]
        await executor.sell(
            input_mint=input_mint,
            output_mint=USDC_MINT_ADDRESS,
            qty_token=1_000_000_000,  # 1000 tokens with 6 decimals
            slippage_bps=100,
            pool_address=pool_address,
            program_id=program_id,
            attempt=3,
        )

        executor._direct.execute.assert_called_once()  # type: ignore[attr-defined]
        call_kwargs = executor._direct.execute.call_args.kwargs  # type: ignore[attr-defined]
        assert call_kwargs.get("attempt") == 3
        assert call_kwargs.get("slippage_bps") == 100

    @pytest.mark.asyncio
    async def test_direct_swap_passes_attempt_to_send(self, executor):
        """Test that _execute_direct_swap passes attempt to _send_and_confirm_transaction."""
        pool_address = "7XawhbbxtsRcQA8KTkHT9f9nc6d69UwqCDh6U5EEbEmX"
        program_id = RAYDIUM_CPMM_PROGRAM

        executor._tx_sender.send_and_confirm.reset_mock()  # type: ignore[attr-defined]

        async def mock_execute(**kwargs: Any) -> dict[str, Any]:
            await executor._tx_sender.send_and_confirm(  # type: ignore[attr-defined]
                "mock_tx_b64",
                trade_value_usd=Decimal("10.0"),
                attempt=int(kwargs.get("attempt", 0)),
            )
            return {
                "tx_sig": "test_sig",
                "price_usd": Decimal("0"),
                "qty_in": Decimal("10"),
                "qty_out": Decimal("1000"),
                "fee_lamports": 5000,
                "input_mint": USDC_MINT_ADDRESS,
                "output_mint": "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263",
                "slippage_bps": 1000,
                "slot": None,
                "block_time": None,
            }

        executor._direct.execute.side_effect = mock_execute  # type: ignore[attr-defined]

        await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263",
            qty_usd=Decimal("10.0"),
            slippage_bps=100,
            pool_address=pool_address,
            program_id=program_id,
            attempt=2,
        )

        executor._tx_sender.send_and_confirm.assert_called_once()  # type: ignore[attr-defined]
        call_kwargs = executor._tx_sender.send_and_confirm.call_args.kwargs  # type: ignore[attr-defined]
        assert call_kwargs.get("attempt") == 2

    @pytest.mark.asyncio
    async def test_default_attempt_is_zero(self, executor):
        """Test that attempt defaults to 0 when not specified."""
        pool_address = "7XawhbbxtsRcQA8KTkHT9f9nc6d69UwqCDh6U5EEbEmX"
        program_id = RAYDIUM_CPMM_PROGRAM
        output_mint = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"

        executor._direct.execute.reset_mock()  # type: ignore[attr-defined]
        await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint=output_mint,
            qty_usd=Decimal("10.0"),
            slippage_bps=100,
            pool_address=pool_address,
            program_id=program_id,
        )

        executor._direct.execute.assert_called_once()  # type: ignore[attr-defined]
        call_kwargs = executor._direct.execute.call_args.kwargs  # type: ignore[attr-defined]
        assert call_kwargs.get("attempt") == 0
