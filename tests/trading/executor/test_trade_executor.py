"""Unit tests for TradeExecutor (main orchestrator).

This suite focuses on TradeExecutor's public API and its orchestration logic:
- Quote + slippage enforcement
- Optional dust guard
- Receipt construction (decimals handling, JSON-serializable output)
- Direct swap routing (USDC and SOL paths)
- Metrics/error recording and RPC/Jito plumbing
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest

from helios.constants import (
    MAX_SLIPPAGE_BPS,
    USDC_DECIMALS,
    USDC_MINT_ADDRESS,
    USD1_DECIMALS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.trading.direct_swap import UnsupportedAMMError
from helios.trading.executor import (
    ApiError,
    ConfigurationError,
    DustTradeError,
    ExecutorError,
    JupiterExecutor,
    SlippageError,
    TradeExecutor,
    TransactionFailedError,
)
from helios.trading.executor.decimals_cache import TokenDecimalsCache
from helios.trading.executor.direct_executor import DirectSwapExecutor
from helios.trading.executor.http_client import JupiterHttpClient
from helios.trading.executor.jito_adapter import JitoAdapter
from helios.trading.executor.quote_service import JupiterQuoteService
from helios.trading.executor.rpc_pool import RpcClientPool
from helios.trading.executor.transaction_sender import TransactionSender


@pytest.fixture
def config(mock_app_config):
    """Default config used by TradeExecutor (mutable per-test)."""
    mock_app_config.JUPITER_API_BASE_URL = "https://api.jup.ag"
    mock_app_config.SWAP_PROVIDER = "jupiter"
    mock_app_config.SOL_QUOTED_TRADING_USE_DIRECT_EXITS = False
    mock_app_config.ENABLED_STABLE_SETTLEMENT_MINTS = (
        USDC_MINT_ADDRESS,
        USD1_MINT_ADDRESS,
    )
    mock_app_config.DUST_GUARD_ENABLED = False
    mock_app_config.DUST_MIN_OUT_TOKENS = 0.001
    mock_app_config.DIRECT_SWAP_BUY_SLIPPAGE_BPS = None
    mock_app_config.DIRECT_SWAP_SELL_SLIPPAGE_BPS = None
    return mock_app_config


@pytest.fixture
def wallet():
    """Real Keypair (required for pubkey() string in Jupiter transaction build)."""
    from solders.keypair import Keypair

    return Keypair()


@pytest.fixture
def metrics():
    """Minimal metrics surface used by TradeExecutor."""
    m = MagicMock()
    m.increment_executor_errors = AsyncMock()

    observe = MagicMock()
    m.h_executor_latency = MagicMock()
    m.h_executor_latency.labels = MagicMock(return_value=MagicMock(observe=observe))
    return m


@pytest.fixture
def http_client():
    http = create_autospec(JupiterHttpClient, instance=True)
    http.client = MagicMock()
    http.base_url = "https://api.jup.ag"
    http.close = AsyncMock()
    return http


@pytest.fixture
def rpc_pool():
    pool = create_autospec(RpcClientPool, instance=True)
    pool.__len__.return_value = 1
    pool.current = MagicMock()
    pool._endpoints = ["https://rpc1", "https://rpc2"]
    pool._clients = [MagicMock(name="client1"), MagicMock(name="client2")]
    pool.close_all = AsyncMock()
    return pool


@pytest.fixture
def decimals_cache():
    cache = create_autospec(TokenDecimalsCache, instance=True)
    cache.get_or_fetch.return_value = 6
    return cache


@pytest.fixture
def quote_service():
    service = create_autospec(JupiterQuoteService, instance=True)
    service.get_quote.return_value = {
        "slippageBps": 30,
        "inAmount": "1000000",
        "outAmount": "1000000",
    }
    service.build_swap_transaction.return_value = "tx_data"
    return service


@pytest.fixture
def tx_sender():
    sender = create_autospec(TransactionSender, instance=True)
    sender.send_and_confirm.return_value = ("sig", 123, 456, 5000)
    return sender


@pytest.fixture
def jito_adapter():
    jito = create_autospec(JitoAdapter, instance=True)
    jito.is_available.return_value = True
    jito.get_effective_sol_price.return_value = Decimal("200")
    return jito


@pytest.fixture
def direct_executor():
    direct = create_autospec(DirectSwapExecutor, instance=True)
    direct.is_supported.return_value = True
    direct.execute.return_value = {
        "tx_sig": "direct_sig",
        "price_usd": Decimal("1.0"),
        "qty_in": Decimal("10.0"),
        "qty_out": Decimal("100.0"),
        "fee_lamports": 5000,
        "input_mint": USDC_MINT_ADDRESS,
        "output_mint": "TOKEN",
        "slippage_bps": 100,
        "slot": 123,
        "block_time": 456,
    }
    return direct


@pytest.fixture
def executor(
    config,
    wallet,
    metrics,
    http_client,
    rpc_pool,
    decimals_cache,
    quote_service,
    tx_sender,
    jito_adapter,
    direct_executor,
):
    """TradeExecutor with all external dependencies injected as mocks."""
    with patch(
        "helios.trading.executor.trade_executor.build_swap_provider"
    ) as mock_provider:
        mock_provider.return_value = SimpleNamespace(
            base_url="https://api.jup.ag", headers={}
        )
        return TradeExecutor(
            config=config,
            wallet=wallet,
            metrics=metrics,
            http_client=http_client,
            rpc_pool=rpc_pool,
            decimals_cache=decimals_cache,
            quote_service=quote_service,
            tx_sender=tx_sender,
            jito_adapter=jito_adapter,
            direct_executor=direct_executor,
        )


def test_jupiter_executor_is_alias_for_trade_executor() -> None:
    """JupiterExecutor is an alias for TradeExecutor for backward compatibility."""
    assert JupiterExecutor is TradeExecutor


class TestTradeExecutor:
    @pytest.mark.asyncio
    async def test_slippage_equal_to_max_is_allowed(
        self, executor, quote_service, tx_sender
    ) -> None:
        """Slippage exactly equal to max is allowed."""
        quote_service.get_quote.return_value = {
            "slippageBps": 100,
            "inAmount": "1000000",
            "outAmount": "1000000",
        }
        quote_service.build_swap_transaction.return_value = "tx_data"
        tx_sender.send_and_confirm.return_value = ("sig", 123, 456, 5000)

        receipt = await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("1"),
            slippage_bps=100,
        )

        assert receipt["tx_sig"] == "sig"

    @pytest.mark.asyncio
    async def test_buy_accepts_usd1_input_and_scales_lamports_with_usd1_decimals(
        self, executor, quote_service
    ) -> None:
        """Stable buys should accept USD1 as an explicit USD-like settlement rail."""
        quote_service.get_quote.return_value = {
            "slippageBps": 50,
            "inAmount": "2500000",
            "outAmount": "5000000",
        }

        receipt = await executor.buy(
            input_mint=USD1_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("2.5"),
            slippage_bps=100,
        )

        assert receipt["tx_sig"] == "sig"
        quote_service.get_quote.assert_awaited_once_with(
            USD1_MINT_ADDRESS,
            "TokenMint",
            int(Decimal("2.5") * Decimal(10**USD1_DECIMALS)),
            100,
        )

    @pytest.mark.asyncio
    async def test_slippage_above_max_raises_error(
        self, executor, quote_service, metrics
    ) -> None:
        """Slippage above max raises SlippageError and records a metric."""
        quote_service.get_quote.return_value = {
            "slippageBps": 101,
            "inAmount": "1000000",
            "outAmount": "1000000",
        }

        with pytest.raises(SlippageError, match="101bps exceeds max of 100bps"):
            await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint="TokenMint",
                qty_usd=Decimal("1"),
                slippage_bps=100,
            )

        metrics.increment_executor_errors.assert_awaited_once_with(
            error_type="slippage"
        )

    @pytest.mark.asyncio
    async def test_dust_guard_rejects_small_trades(
        self, executor, config, quote_service, decimals_cache, metrics
    ) -> None:
        """Dust guard rejects trades below threshold."""
        config.DUST_GUARD_ENABLED = True
        config.DUST_MIN_OUT_TOKENS = 1.0

        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "1000000",
            "outAmount": "100000000",
        }
        decimals_cache.get_or_fetch.return_value = 9  # 0.1 tokens

        with pytest.raises(DustTradeError, match="dust floor"):
            await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint="TokenMint",
                qty_usd=Decimal("1"),
                slippage_bps=50,
            )

        metrics.increment_executor_errors.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_dust_guard_allows_sufficient_trades(
        self, executor, config, quote_service, decimals_cache
    ) -> None:
        """Dust guard allows trades above threshold."""
        config.DUST_GUARD_ENABLED = True
        config.DUST_MIN_OUT_TOKENS = 1.0

        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "1000000",
            "outAmount": "10000000000",
        }
        decimals_cache.get_or_fetch.return_value = 9  # 10 tokens

        receipt = await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("1"),
            slippage_bps=50,
        )

        assert receipt["tx_sig"] == "sig"

    @pytest.mark.asyncio
    async def test_dust_guard_logger_failure_still_skips_failed_guard(
        self, executor, config, quote_service, decimals_cache
    ) -> None:
        """Logger failures must not override the dust-guard skip fallback."""
        config.DUST_GUARD_ENABLED = True
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "1000000",
            "outAmount": "1000000",
        }
        decimals_cache.get_or_fetch.side_effect = [
            RuntimeError("decimals down"),
            6,
            6,
        ]
        executor.logger = MagicMock()
        executor.logger.debug.side_effect = RuntimeError("logger broken")

        receipt = await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("1"),
            slippage_bps=50,
        )

        assert receipt["tx_sig"] == "sig"

    @pytest.mark.asyncio
    async def test_dust_guard_disabled_by_default(
        self, executor, quote_service, decimals_cache
    ) -> None:
        """Dust guard is disabled by default."""
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "1000000",
            "outAmount": "1",
        }
        decimals_cache.get_or_fetch.return_value = 9

        receipt = await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("1"),
            slippage_bps=50,
        )

        assert receipt["tx_sig"] == "sig"

    @pytest.mark.asyncio
    async def test_buy_uses_correct_lamport_conversion(
        self, executor, quote_service
    ) -> None:
        """Buy converts USD to lamports correctly (10^6)."""
        await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("100"),
            slippage_bps=50,
        )

        args = quote_service.get_quote.call_args.args
        assert args[2] == 100 * 10**USDC_DECIMALS

    @pytest.mark.asyncio
    async def test_buy_fractional_lamport_rounding(
        self, executor, quote_service
    ) -> None:
        """Fractional lamports are rounded down."""
        await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("0.1234567"),
            slippage_bps=50,
        )

        args = quote_service.get_quote.call_args.args
        assert args[2] == 123456

    @pytest.mark.asyncio
    async def test_buy_receipt_decimal_calculations(
        self, executor, quote_service, decimals_cache
    ) -> None:
        """Buy receipt calculates decimals correctly."""
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "100000000",  # 100 USDC (6 decimals)
            "outAmount": "50000000000",  # 50 tokens (9 decimals)
        }
        decimals_cache.get_or_fetch.side_effect = [6, 9]

        receipt = await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("100"),
            slippage_bps=50,
        )

        assert receipt["qty_in"] == Decimal("100")
        assert receipt["qty_out"] == Decimal("50")
        assert receipt["price_usd"] == Decimal("2")

    @pytest.mark.asyncio
    async def test_sell_receipt_decimal_calculations(
        self, executor, quote_service, decimals_cache
    ) -> None:
        """Sell receipt calculates decimals correctly."""
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "1000000000",  # 1 token (9 decimals)
            "outAmount": "2000000",  # 2 USDC (6 decimals)
        }
        decimals_cache.get_or_fetch.side_effect = [9, 6]

        receipt = await executor.sell(
            input_mint="TokenMint",
            output_mint=USDC_MINT_ADDRESS,
            qty_token=1_000_000_000,
            slippage_bps=50,
        )

        assert receipt["qty_in"] == Decimal("1")
        assert receipt["qty_out"] == Decimal("2")
        assert receipt["price_usd"] == Decimal("2")

    @pytest.mark.asyncio
    async def test_sell_receipt_treats_usd1_output_as_usd_like(
        self, executor, quote_service, decimals_cache
    ) -> None:
        """Stable exits should price token -> USD1 just like token -> USDC."""
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "3000000000",  # 3 tokens (9 decimals)
            "outAmount": "4500000",  # 4.5 USD1 (6 decimals)
        }
        decimals_cache.get_or_fetch.side_effect = [9, 6]

        receipt = await executor.sell(
            input_mint="TokenMint",
            output_mint=USD1_MINT_ADDRESS,
            qty_token=3_000_000_000,
            slippage_bps=50,
        )

        assert receipt["qty_in"] == Decimal("3")
        assert receipt["qty_out"] == Decimal("4.5")
        assert receipt["price_usd"] == Decimal("1.5")

    @pytest.mark.asyncio
    async def test_receipt_monetary_fields_are_decimal(
        self, executor, quote_service, decimals_cache
    ) -> None:
        """Trade receipt monetary fields are Decimal for precision."""
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "100000000",
            "outAmount": "50000000",
        }
        decimals_cache.get_or_fetch.return_value = 6

        receipt = await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("100.5"),
            slippage_bps=50,
        )

        assert isinstance(receipt["price_usd"], Decimal)
        assert isinstance(receipt["qty_in"], Decimal)
        assert isinstance(receipt["qty_out"], Decimal)

    @pytest.mark.asyncio
    async def test_concurrent_swaps(self, executor, quote_service) -> None:
        """Concurrent swap requests are handled correctly."""
        tasks = [
            executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint=f"Token{i}",
                qty_usd=Decimal("100"),
                slippage_bps=50,
            )
            for i in range(5)
        ]
        results = await asyncio.gather(*tasks)

        assert len(results) == 5
        assert all(r["tx_sig"] == "sig" for r in results)
        assert quote_service.get_quote.call_count == 5

    @pytest.mark.asyncio
    async def test_api_error_records_metric(
        self, executor, quote_service, metrics
    ) -> None:
        """ApiError records api_failure metric."""
        quote_service.get_quote.side_effect = ApiError("Connection failed")

        with pytest.raises(ApiError):
            await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint="Token",
                qty_usd=Decimal("100"),
                slippage_bps=50,
            )

        metrics.increment_executor_errors.assert_awaited_once_with(
            error_type="api_failure"
        )

    @pytest.mark.asyncio
    async def test_api_error_metric_failure_preserves_api_error(
        self, executor, quote_service, metrics
    ) -> None:
        """Metrics failure must not replace the public ApiError contract."""
        quote_service.get_quote.side_effect = ApiError("Connection failed")
        metrics.increment_executor_errors.side_effect = RuntimeError("metric down")

        with pytest.raises(ApiError, match="Connection failed"):
            await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint="Token",
                qty_usd=Decimal("100"),
                slippage_bps=50,
            )

        metrics.increment_executor_errors.assert_awaited_once_with(
            error_type="api_failure"
        )

    @pytest.mark.asyncio
    async def test_api_error_metric_and_logger_failure_preserves_api_error(
        self, executor, quote_service, metrics
    ) -> None:
        """Logger failures must not replace the public ApiError contract."""
        quote_service.get_quote.side_effect = ApiError("Connection failed")
        metrics.increment_executor_errors.side_effect = RuntimeError("metric down")
        executor.logger = MagicMock()
        executor.logger.warning.side_effect = RuntimeError("logger broken")

        with pytest.raises(ApiError, match="Connection failed"):
            await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint="Token",
                qty_usd=Decimal("100"),
                slippage_bps=50,
            )

        metrics.increment_executor_errors.assert_awaited_once_with(
            error_type="api_failure"
        )

    @pytest.mark.asyncio
    async def test_slippage_metric_failure_preserves_slippage_error(
        self, executor, quote_service, metrics
    ) -> None:
        """Metrics failure must not replace the public SlippageError contract."""
        quote_service.get_quote.return_value = {
            "slippageBps": 101,
            "inAmount": "1000000",
            "outAmount": "1000000",
        }
        metrics.increment_executor_errors.side_effect = RuntimeError("metric down")

        with pytest.raises(SlippageError, match="101bps exceeds max of 100bps"):
            await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint="TokenMint",
                qty_usd=Decimal("1"),
                slippage_bps=100,
            )

        metrics.increment_executor_errors.assert_awaited_once_with(
            error_type="slippage"
        )

    @pytest.mark.asyncio
    async def test_transaction_failed_records_metric(
        self, executor, tx_sender, metrics
    ) -> None:
        """TransactionFailedError records tx_failed metric."""
        tx_sender.send_and_confirm.side_effect = TransactionFailedError("Timed out")

        with pytest.raises(TransactionFailedError):
            await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint="Token",
                qty_usd=Decimal("100"),
                slippage_bps=50,
            )

        metrics.increment_executor_errors.assert_awaited_once_with(
            error_type="tx_failed"
        )

    @pytest.mark.asyncio
    async def test_transaction_failed_metric_failure_preserves_tx_failed_error(
        self, executor, tx_sender, metrics
    ) -> None:
        """Metrics failure must not replace the public TransactionFailedError contract."""
        tx_sender.send_and_confirm.side_effect = TransactionFailedError("Timed out")
        metrics.increment_executor_errors.side_effect = RuntimeError("metric down")

        with pytest.raises(TransactionFailedError, match="Timed out"):
            await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint="Token",
                qty_usd=Decimal("100"),
                slippage_bps=50,
            )

        metrics.increment_executor_errors.assert_awaited_once_with(
            error_type="tx_failed"
        )

    @pytest.mark.asyncio
    async def test_close_closes_all_resources(
        self, executor, http_client, rpc_pool
    ) -> None:
        """close() closes HTTP client and RPC pool."""
        await executor.close()

        http_client.close.assert_awaited_once()
        rpc_pool.close_all.assert_awaited_once()

    def test_rpc_client_property_returns_current(self, executor, rpc_pool) -> None:
        """rpc_client property returns current client from pool."""
        sentinel_client = object()
        rpc_pool.current = sentinel_client
        assert executor.rpc_client is sentinel_client

    def test_rpc_pool_property_returns_shared_pool(self, executor, rpc_pool) -> None:
        """rpc_pool property exposes the shared pool for startup/worker read failover."""
        assert executor.rpc_pool is rpc_pool

    def test_cycle_rpc_client_cycles_pool(self, executor, rpc_pool) -> None:
        """_cycle_rpc_client cycles the RPC pool."""
        executor._cycle_rpc_client()
        rpc_pool.cycle.assert_called_once()


class TestTradeExecutorEdgeCases:
    @pytest.mark.asyncio
    async def test_zero_amount_trade(
        self, executor, quote_service, decimals_cache
    ) -> None:
        """Zero amount trade is processed."""
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "0",
            "outAmount": "0",
        }
        decimals_cache.get_or_fetch.return_value = 6

        receipt = await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="Token",
            qty_usd=Decimal("0"),
            slippage_bps=50,
        )

        assert receipt["tx_sig"] == "sig"
        assert receipt["qty_in"] == Decimal("0")
        assert receipt["qty_out"] == Decimal("0")

    @pytest.mark.asyncio
    async def test_very_large_amount_trade(self, executor, quote_service) -> None:
        """Very large amount trade is processed."""
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "999999999999999",
            "outAmount": "888888888888888",
        }

        receipt = await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="Token",
            qty_usd=Decimal("999999999.999999"),
            slippage_bps=50,
        )
        assert receipt["tx_sig"] == "sig"

    @pytest.mark.asyncio
    async def test_unexpected_error_wraps_in_executor_error(
        self, executor, quote_service, metrics
    ) -> None:
        """Unexpected errors are wrapped in ExecutorError and record a metric."""
        quote_service.get_quote.side_effect = RuntimeError("Unexpected!")

        with pytest.raises(ExecutorError, match="Unexpected swap execution error"):
            await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint="Token",
                qty_usd=Decimal("100"),
                slippage_bps=50,
            )

        metrics.increment_executor_errors.assert_awaited_once_with(
            error_type="unexpected"
        )

    @pytest.mark.asyncio
    async def test_unexpected_error_metric_failure_still_wraps_in_executor_error(
        self, executor, quote_service, metrics
    ) -> None:
        """Metrics failure must not prevent wrapping unexpected errors as ExecutorError."""
        quote_service.get_quote.side_effect = RuntimeError("Unexpected!")
        metrics.increment_executor_errors.side_effect = RuntimeError("metric down")

        with pytest.raises(ExecutorError, match="Unexpected swap execution error"):
            await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint="Token",
                qty_usd=Decimal("100"),
                slippage_bps=50,
            )

        metrics.increment_executor_errors.assert_awaited_once_with(
            error_type="unexpected"
        )


class TestTradeExecutorSOLRoutes:
    @pytest.mark.asyncio
    async def test_sell_to_sol_uses_aggregator_when_direct_exits_disabled(
        self, executor, quote_service, direct_executor
    ) -> None:
        """sell_to_sol keeps the legacy aggregator path when direct exits are off."""
        executor.config.SWAP_PROVIDER = "direct"
        executor.config.SOL_QUOTED_TRADING_USE_DIRECT_EXITS = False
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "1000000000",
            "outAmount": "100000000",
        }

        receipt = await executor.sell_to_sol(
            input_mint="TokenMint", qty_token=1_000_000_000, slippage_bps=50
        )

        assert receipt["tx_sig"] == "sig"
        assert quote_service.get_quote.call_args.args[1] == WSOL_MINT_ADDRESS
        direct_executor.execute.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_sell_to_sol_uses_direct_executor_when_enabled(
        self, executor, config, quote_service, direct_executor
    ) -> None:
        """sell_to_sol routes through the direct executor when the Phase 4 flag is on."""
        config.SWAP_PROVIDER = "direct"
        config.SOL_QUOTED_TRADING_USE_DIRECT_EXITS = True
        config.DIRECT_SWAP_SELL_SLIPPAGE_BPS = 175
        direct_executor.execute.return_value = {
            "tx_sig": "direct_sell_sol_sig",
            "price_usd": Decimal("275.0"),
            "qty_in": Decimal("10.0"),
            "qty_out": Decimal("1.5"),
            "fee_lamports": 5_000,
            "input_mint": "TokenMint",
            "output_mint": WSOL_MINT_ADDRESS,
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 456,
        }

        receipt = await executor.sell_to_sol(
            input_mint="TokenMint",
            qty_token=1_000_000_000,
            slippage_bps=50,
            pool_address="PoolAddress",
            program_id="ProgramId",
            sol_price_usd=Decimal("225.0"),
            fx_estimated=True,
        )

        assert receipt["tx_sig"] == "direct_sell_sol_sig"
        quote_service.get_quote.assert_not_awaited()
        direct_executor.execute.assert_awaited_once()
        call_kwargs = direct_executor.execute.call_args.kwargs
        assert call_kwargs["input_mint"] == "TokenMint"
        assert call_kwargs["output_mint"] == WSOL_MINT_ADDRESS
        assert call_kwargs["amount"] == 1_000_000_000
        assert call_kwargs["slippage_bps"] == 50
        assert call_kwargs["sol_price_usd"] == Decimal("225.0")
        assert call_kwargs["fx_estimated"] is True

    @pytest.mark.asyncio
    async def test_sell_to_sol_direct_requires_program_metadata(
        self, executor, config
    ) -> None:
        """sell_to_sol fails closed when direct exits are enabled without program metadata."""
        config.SOL_QUOTED_TRADING_USE_DIRECT_EXITS = True

        with pytest.raises(ConfigurationError, match="program_id"):
            await executor.sell_to_sol(
                input_mint="TokenMint",
                qty_token=1_000_000_000,
                slippage_bps=50,
                pool_address="PoolAddress",
                program_id=None,
            )

    @pytest.mark.asyncio
    async def test_sell_to_sol_records_latency(self, executor, metrics) -> None:
        """sell_to_sol records sell_sol latency."""
        await executor.sell_to_sol(
            input_mint="TokenMint", qty_token=1_000_000, slippage_bps=50
        )
        metrics.h_executor_latency.labels.assert_called_with(op="sell_sol")


class TestTradeExecutorStartupProbes:
    @pytest.mark.asyncio
    async def test_probe_aggregated_usd_route_quotes_and_builds_without_send(
        self, executor, quote_service, tx_sender
    ) -> None:
        """USD-sized startup probes must stop after quote/build without sending."""
        result = await executor.probe_aggregated_usd_route(
            input_mint=USD1_MINT_ADDRESS,
            output_mint=WSOL_MINT_ADDRESS,
            qty_usd=Decimal("25"),
        )

        assert result == {
            "in_amount_lamports": 1_000_000,
            "out_amount_lamports": 1_000_000,
        }
        quote_service.get_quote.assert_awaited_once_with(
            USD1_MINT_ADDRESS,
            WSOL_MINT_ADDRESS,
            25 * (10**USD1_DECIMALS),
            MAX_SLIPPAGE_BPS,
        )
        quote_service.build_swap_transaction.assert_awaited_once()
        tx_sender.send_and_confirm.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_probe_aggregated_route_quotes_and_builds_without_send(
        self, executor, quote_service, tx_sender
    ) -> None:
        """Lamport-sized startup probes must stop after quote/build without sending."""
        result = await executor.probe_aggregated_route(
            input_mint=WSOL_MINT_ADDRESS,
            output_mint=USDC_MINT_ADDRESS,
            amount_lamports=100_000_000,
        )

        assert result == {
            "in_amount_lamports": 1_000_000,
            "out_amount_lamports": 1_000_000,
        }
        quote_service.get_quote.assert_awaited_once_with(
            WSOL_MINT_ADDRESS,
            USDC_MINT_ADDRESS,
            100_000_000,
            MAX_SLIPPAGE_BPS,
        )
        quote_service.build_swap_transaction.assert_awaited_once()
        tx_sender.send_and_confirm.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_probe_entry_route_uses_aggregated_probe_when_not_direct(
        self, executor, quote_service
    ) -> None:
        result = await executor.probe_entry_route(
            input_mint=USD1_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("25"),
        )

        assert result == {
            "in_amount_lamports": 1_000_000,
            "out_amount_lamports": 1_000_000,
        }
        quote_service.get_quote.assert_awaited_once_with(
            USD1_MINT_ADDRESS,
            "TokenMint",
            25 * (10**USD1_DECIMALS),
            MAX_SLIPPAGE_BPS,
        )

    @pytest.mark.asyncio
    async def test_probe_entry_route_uses_direct_probe_when_configured(
        self, executor, config, direct_executor
    ) -> None:
        config.SWAP_PROVIDER = "direct"
        direct_executor.probe_route.return_value = {
            "in_amount_lamports": 25 * (10**USD1_DECIMALS),
            "out_amount_lamports": 2_500_000_000,
        }

        result = await executor.probe_entry_route(
            input_mint=USD1_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("25"),
            pool_address="Pool111",
            program_id="Program111",
        )

        assert result["out_amount_lamports"] == 2_500_000_000
        direct_executor.probe_route.assert_awaited_once_with(
            pool_address="Pool111",
            program_id="Program111",
            input_mint=USD1_MINT_ADDRESS,
            output_mint="TokenMint",
            amount=25 * (10**USD1_DECIMALS),
            slippage_bps=MAX_SLIPPAGE_BPS,
        )

    @pytest.mark.asyncio
    async def test_probe_exit_route_uses_direct_probe_when_configured(
        self, executor, config, direct_executor
    ) -> None:
        config.SWAP_PROVIDER = "direct"
        direct_executor.probe_route.return_value = {
            "in_amount_lamports": 2_500_000_000,
            "out_amount_lamports": 2_400_000,
        }

        result = await executor.probe_exit_route(
            input_mint="TokenMint",
            output_mint=USD1_MINT_ADDRESS,
            amount_lamports=2_500_000_000,
            pool_address="Pool111",
            program_id="Program111",
        )

        assert result["out_amount_lamports"] == 2_400_000
        direct_executor.probe_route.assert_awaited_once_with(
            pool_address="Pool111",
            program_id="Program111",
            input_mint="TokenMint",
            output_mint=USD1_MINT_ADDRESS,
            amount=2_500_000_000,
            slippage_bps=MAX_SLIPPAGE_BPS,
        )


class TestTradeExecutorDirectSwaps:
    @pytest.mark.asyncio
    async def test_buy_uses_direct_swap_when_configured(
        self, executor, config, direct_executor
    ) -> None:
        """buy() uses direct swap when SWAP_PROVIDER=direct and preserves the passed slippage."""
        config.SWAP_PROVIDER = "direct"

        receipt = await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("10"),
            slippage_bps=50,
            pool_address="PoolAddress",
            program_id="ProgramId",
        )

        assert receipt["tx_sig"] == "direct_sig"
        call_kwargs = direct_executor.execute.call_args.kwargs
        assert call_kwargs["input_mint"] == USDC_MINT_ADDRESS
        assert call_kwargs["slippage_bps"] == 50

    @pytest.mark.asyncio
    async def test_buy_direct_does_not_hard_override_retry_slippage_with_config(
        self, executor, config, direct_executor
    ) -> None:
        """Configured direct-buy base belongs in the handler, not in every executor retry."""
        config.SWAP_PROVIDER = "direct"
        config.DIRECT_SWAP_BUY_SLIPPAGE_BPS = 200

        await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("10"),
            slippage_bps=250,
            pool_address="PoolAddress",
            program_id="ProgramId",
        )

        assert direct_executor.execute.call_args.kwargs["slippage_bps"] == 250

    @pytest.mark.asyncio
    async def test_buy_direct_passes_tx_sig_hook_to_direct_executor(
        self, executor, config, direct_executor
    ) -> None:
        """Direct buy routes the tx-signature hook into the direct executor path."""
        config.SWAP_PROVIDER = "direct"
        tx_sig_hook = AsyncMock(return_value=None)

        await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("10"),
            slippage_bps=50,
            pool_address="PoolAddress",
            program_id="ProgramId",
            tx_sig_hook=tx_sig_hook,
        )

        assert direct_executor.execute.call_args.kwargs["tx_sig_hook"] is tx_sig_hook

    @pytest.mark.asyncio
    async def test_buy_direct_requires_program_id(self, executor, config) -> None:
        """Direct buy requires program_id."""
        config.SWAP_PROVIDER = "direct"
        with pytest.raises(ConfigurationError, match="program_id"):
            await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint="TokenMint",
                qty_usd=Decimal("10"),
                slippage_bps=50,
                pool_address="Pool",
                program_id=None,
            )

    @pytest.mark.asyncio
    async def test_buy_direct_requires_pool_address(self, executor, config) -> None:
        """Direct buy requires pool_address."""
        config.SWAP_PROVIDER = "direct"
        with pytest.raises(ConfigurationError, match="pool_address"):
            await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint="TokenMint",
                qty_usd=Decimal("10"),
                slippage_bps=50,
                pool_address=None,
                program_id="Program",
            )

    @pytest.mark.asyncio
    async def test_buy_direct_raises_unsupported_amm(
        self, executor, config, direct_executor
    ) -> None:
        """Direct buy raises UnsupportedAMMError when program is unsupported."""
        config.SWAP_PROVIDER = "direct"
        direct_executor.is_supported.return_value = False

        with pytest.raises(UnsupportedAMMError, match="not supported"):
            await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint="TokenMint",
                qty_usd=Decimal("10"),
                slippage_bps=50,
                pool_address="PoolAddress",
                program_id="UnsupportedProgram",
            )

    @pytest.mark.asyncio
    async def test_sell_uses_direct_swap_when_configured(
        self, executor, config, direct_executor
    ) -> None:
        """sell() uses direct swap when SWAP_PROVIDER=direct without pinning retries."""
        config.SWAP_PROVIDER = "direct"
        config.DIRECT_SWAP_SELL_SLIPPAGE_BPS = 150
        direct_executor.execute.return_value = {
            "tx_sig": "direct_sell_sig",
            "price_usd": Decimal("1.0"),
            "qty_in": Decimal("100.0"),
            "qty_out": Decimal("10.0"),
            "fee_lamports": 5000,
            "input_mint": "TOKEN",
            "output_mint": USDC_MINT_ADDRESS,
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 456,
        }

        receipt = await executor.sell(
            input_mint="TokenMint",
            output_mint=USDC_MINT_ADDRESS,
            qty_token=100_000_000,
            slippage_bps=50,
            pool_address="PoolAddress",
            program_id="ProgramId",
        )

        assert receipt["tx_sig"] == "direct_sell_sig"
        call_kwargs = direct_executor.execute.call_args.kwargs
        assert call_kwargs["output_mint"] == USDC_MINT_ADDRESS
        assert call_kwargs["slippage_bps"] == 50

    @pytest.mark.asyncio
    async def test_sell_direct_falls_back_to_passed_slippage_when_no_override(
        self, executor, config, direct_executor
    ) -> None:
        """Direct exits should keep working when no dedicated sell override is configured."""
        config.SWAP_PROVIDER = "direct"
        config.DIRECT_SWAP_SELL_SLIPPAGE_BPS = None

        await executor.sell(
            input_mint="TokenMint",
            output_mint=USDC_MINT_ADDRESS,
            qty_token=100_000_000,
            slippage_bps=125,
            pool_address="PoolAddress",
            program_id="ProgramId",
        )

        assert direct_executor.execute.call_args.kwargs["slippage_bps"] == 125

    @pytest.mark.asyncio
    async def test_sell_direct_requires_program_id(self, executor, config) -> None:
        """Direct sell requires program_id (fail-closed)."""
        config.SWAP_PROVIDER = "direct"
        with pytest.raises(ConfigurationError, match="program_id"):
            await executor.sell(
                input_mint="TokenMint",
                output_mint=USDC_MINT_ADDRESS,
                qty_token=1,
                slippage_bps=50,
                pool_address="PoolAddress",
                program_id=None,
            )

    @pytest.mark.asyncio
    async def test_sell_direct_requires_pool_address(self, executor, config) -> None:
        """Direct sell requires pool_address (fail-closed)."""
        config.SWAP_PROVIDER = "direct"
        with pytest.raises(ConfigurationError, match="pool_address"):
            await executor.sell(
                input_mint="TokenMint",
                output_mint=USDC_MINT_ADDRESS,
                qty_token=1,
                slippage_bps=50,
                pool_address=None,
                program_id="ProgramId",
            )

    @pytest.mark.asyncio
    async def test_sell_direct_raises_unsupported_amm(
        self, executor, config, direct_executor
    ) -> None:
        """Direct sell raises UnsupportedAMMError when program is unsupported."""
        config.SWAP_PROVIDER = "direct"
        direct_executor.is_supported.return_value = False

        with pytest.raises(UnsupportedAMMError, match="not supported"):
            await executor.sell(
                input_mint="TokenMint",
                output_mint=USDC_MINT_ADDRESS,
                qty_token=1,
                slippage_bps=50,
                pool_address="PoolAddress",
                program_id="UnsupportedProgram",
            )


class TestTradeExecutorResilienceBranches:
    @pytest.mark.asyncio
    async def test_executor_error_passthrough_does_not_record_unexpected_metric(
        self, executor, quote_service, metrics
    ) -> None:
        """ExecutorError is re-raised (not wrapped) and does not record `unexpected`."""
        quote_service.build_swap_transaction.side_effect = ExecutorError("boom")

        with pytest.raises(ExecutorError, match="boom"):
            await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint="Token",
                qty_usd=Decimal("1"),
                slippage_bps=50,
            )

        metrics.increment_executor_errors.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_dust_guard_internal_failure_is_non_fatal(
        self, executor, config, quote_service, decimals_cache
    ) -> None:
        """Dust guard exceptions are swallowed so trades don't fail due to validation drift."""
        config.DUST_GUARD_ENABLED = True
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "1000000",
            "outAmount": "1000000",
        }

        # First call is dust-guard lookup; subsequent calls are receipt decimals.
        decimals_cache.get_or_fetch.side_effect = [
            RuntimeError("decimals lookup failed"),
            6,
            6,
        ]
        executor.logger = MagicMock()

        receipt = await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("1"),
            slippage_bps=50,
        )

        assert receipt["tx_sig"] == "sig"
        executor.logger.debug.assert_called()

    @pytest.mark.asyncio
    async def test_latency_metrics_failure_is_swallowed(
        self, executor, metrics
    ) -> None:
        """Latency observation failures do not break trading flows."""
        metrics.h_executor_latency.labels.return_value.observe.side_effect = (
            RuntimeError("metrics down")
        )

        receipt = await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="Token",
            qty_usd=Decimal("1"),
            slippage_bps=50,
        )

        assert receipt["tx_sig"] == "sig"


class TestTradeExecutorBuyWithSOL:
    @pytest.mark.asyncio
    async def test_buy_with_sol_executes_direct_swap(
        self, executor, direct_executor
    ) -> None:
        """buy_with_sol executes direct swap using SOL."""
        direct_executor.execute.return_value = {
            "tx_sig": "sol_buy_sig",
            "price_usd": Decimal("0.01"),
            "qty_in": Decimal("0.1"),
            "qty_out": Decimal("1000.0"),
            "fee_lamports": 5000,
            "input_mint": WSOL_MINT_ADDRESS,
            "output_mint": "TOKEN",
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 456,
        }

        receipt = await executor.buy_with_sol(
            output_mint="TokenMint",
            sol_lamports=100_000_000,
            sol_price_usd=Decimal("150.0"),
            fx_estimated=True,
            pool_address="PoolAddress",
            program_id="ProgramId",
            slippage_bps=50,
        )

        assert receipt["tx_sig"] == "sol_buy_sig"
        call_kwargs = direct_executor.execute.call_args.kwargs
        assert call_kwargs["input_mint"] == WSOL_MINT_ADDRESS
        assert call_kwargs["amount"] == 100_000_000
        assert call_kwargs["sol_price_usd"] == Decimal("150.0")
        assert call_kwargs["fx_estimated"] is True

    @pytest.mark.asyncio
    async def test_buy_with_sol_passes_tx_sig_hook_to_direct_executor(
        self, executor, direct_executor
    ) -> None:
        """SOL direct-buy routes the tx-signature hook into the direct executor."""
        tx_sig_hook = AsyncMock(return_value=None)

        await executor.buy_with_sol(
            output_mint="TokenMint",
            sol_lamports=100_000_000,
            sol_price_usd=Decimal("150.0"),
            fx_estimated=False,
            pool_address="PoolAddress",
            program_id="ProgramId",
            slippage_bps=50,
            tx_sig_hook=tx_sig_hook,
        )

        assert direct_executor.execute.call_args.kwargs["tx_sig_hook"] is tx_sig_hook

    @pytest.mark.asyncio
    async def test_buy_with_sol_requires_program_id(self, executor) -> None:
        """buy_with_sol raises ConfigurationError without program_id."""
        with pytest.raises(ConfigurationError, match="program_id"):
            await executor.buy_with_sol(
                output_mint="TokenMint",
                sol_lamports=100_000_000,
                sol_price_usd=Decimal("150.0"),
                fx_estimated=False,
                pool_address="PoolAddress",
                program_id="",
                slippage_bps=50,
            )

    @pytest.mark.asyncio
    async def test_buy_with_sol_requires_pool_address(self, executor) -> None:
        """buy_with_sol raises ConfigurationError without pool_address."""
        with pytest.raises(ConfigurationError, match="pool_address"):
            await executor.buy_with_sol(
                output_mint="TokenMint",
                sol_lamports=100_000_000,
                sol_price_usd=Decimal("150.0"),
                fx_estimated=False,
                pool_address="",
                program_id="ProgramId",
                slippage_bps=50,
            )

    @pytest.mark.asyncio
    async def test_buy_with_sol_raises_unsupported_amm(
        self, executor, direct_executor
    ) -> None:
        """buy_with_sol raises UnsupportedAMMError for unsupported programs."""
        direct_executor.is_supported.return_value = False

        with pytest.raises(UnsupportedAMMError, match="does not support"):
            await executor.buy_with_sol(
                output_mint="TokenMint",
                sol_lamports=100_000_000,
                sol_price_usd=Decimal("150.0"),
                fx_estimated=False,
                pool_address="PoolAddress",
                program_id="UnsupportedProgram",
                slippage_bps=50,
            )


class TestTradeExecutorJitoIntegration:
    def test_is_jito_available_delegates_to_adapter(
        self, executor, jito_adapter
    ) -> None:
        """is_jito_available delegates to Jito adapter."""
        jito_adapter.is_available.return_value = True
        assert executor.is_jito_available() is True

        jito_adapter.is_available.return_value = False
        assert executor.is_jito_available() is False

    def test_set_price_oracle_sets_on_jito(self, executor, jito_adapter) -> None:
        """set_price_oracle sets the oracle on Jito adapter."""
        oracle = object()
        executor.set_price_oracle(oracle)  # type: ignore[arg-type]
        jito_adapter.set_price_oracle.assert_called_once_with(oracle)


class TestTradeExecutorRPCProperties:
    def test_rpc_client_setter_sets_override(self, executor, rpc_pool) -> None:
        """rpc_client setter sets override on pool."""
        client = object()
        executor.rpc_client = client
        rpc_pool.set_override.assert_called_once_with(client)

    def test_rpc_client_deleter_clears_override(self, executor, rpc_pool) -> None:
        """del rpc_client clears override on pool."""
        del executor.rpc_client
        rpc_pool.clear_override.assert_called_once()

    def test_rpc_endpoints_property(self, executor, rpc_pool) -> None:
        """rpc_endpoints property returns endpoints list."""
        assert executor.rpc_endpoints == rpc_pool._endpoints

    def test_rpc_clients_property(self, executor, rpc_pool) -> None:
        """rpc_clients property returns clients list."""
        assert executor.rpc_clients == rpc_pool._clients

    def test_wallet_property(self, executor, wallet) -> None:
        """wallet property returns the wallet."""
        assert executor.wallet is wallet


class TestMutationCoverage:
    """Tests targeting mutation-testing survivors in financial arithmetic.

    Each test documents which source line(s) and mutation operator(s) it kills.
    """

    # ── Cluster 1: direct buy lamport conversion (line 275) ──────────────

    @pytest.mark.asyncio
    async def test_direct_buy_exact_lamport_amount(
        self, executor, config, direct_executor
    ) -> None:
        """Direct buy converts qty_usd to lamports: int(qty_usd * 10**6)."""
        config.SWAP_PROVIDER = "direct"
        await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("25.5"),
            slippage_bps=50,
            pool_address="Pool",
            program_id="Prog",
        )
        assert direct_executor.execute.call_args.kwargs["amount"] == 25_500_000

    @pytest.mark.asyncio
    async def test_direct_buy_fractional_lamport_truncation(
        self, executor, config, direct_executor
    ) -> None:
        """Direct buy truncates sub-lamport fractions."""
        config.SWAP_PROVIDER = "direct"
        await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("1.1234567"),
            slippage_bps=50,
            pool_address="Pool",
            program_id="Prog",
        )
        # 1.1234567 * 10^6 = 1_123_456.7 → int → 1_123_456
        assert direct_executor.execute.call_args.kwargs["amount"] == 1_123_456

    # ── Cluster 3: _calculate_trade_value_usd (lines 425-431) ───────────

    @pytest.mark.asyncio
    async def test_buy_trade_value_usd_from_input_lamports(
        self, executor, quote_service, tx_sender
    ) -> None:
        """Buy (USDC input) trade_value_usd = amount_lamports / 10^6, not outAmount."""
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "5000000",
            "outAmount": "99000000",  # asymmetric: wrong branch would give 99
        }
        await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("5"),
            slippage_bps=50,
        )
        assert tx_sender.send_and_confirm.call_args.kwargs[
            "trade_value_usd"
        ] == Decimal("5")

    @pytest.mark.asyncio
    async def test_sell_trade_value_usd_from_output_amount(
        self, executor, quote_service, tx_sender
    ) -> None:
        """Sell (non-USDC input) trade_value_usd = outAmount / 10^6."""
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "1000000000",
            "outAmount": "7500000",  # 7.5 USDC
        }
        await executor.sell(
            input_mint="TokenMint",
            output_mint=USDC_MINT_ADDRESS,
            qty_token=1_000_000_000,
            slippage_bps=50,
        )
        # Wrong branch would give 1_000_000_000 / 10^6 = 1000
        assert tx_sender.send_and_confirm.call_args.kwargs[
            "trade_value_usd"
        ] == Decimal("7.5")

    @pytest.mark.asyncio
    async def test_sell_trade_value_usd_low_sort_mint(
        self, executor, quote_service, tx_sender
    ) -> None:
        """Non-USDC mint alphabetically before USDC still uses outAmount branch.

        Kills == → <= mutation on the USDC_MINT_ADDRESS comparison.
        """
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "500000000",
            "outAmount": "3000000",  # 3 USDC
        }
        # "A..." sorts before USDC_MINT_ADDRESS ("EPj...")
        await executor.sell(
            input_mint="ATokenBeforeUSDCInSortOrder",
            output_mint=USDC_MINT_ADDRESS,
            qty_token=500_000_000,
            slippage_bps=50,
        )
        # If == mutated to <=: "AToken..." <= "EPj..." is True → wrong branch → 500
        assert tx_sender.send_and_confirm.call_args.kwargs[
            "trade_value_usd"
        ] == Decimal("3")

    @pytest.mark.asyncio
    async def test_stable_leg_trade_value_does_not_fetch_sol_price(
        self, executor, quote_service, tx_sender, jito_adapter
    ) -> None:
        """A stable leg values the trade on its own; no SOL price is passed."""
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "1000000000",
            "outAmount": "7500000",  # 7.5 USDC
        }
        await executor.sell(
            input_mint="TokenMint",
            output_mint=USDC_MINT_ADDRESS,
            qty_token=1_000_000_000,
            slippage_bps=50,
        )
        assert tx_sender.send_and_confirm.call_args.kwargs["sol_price_usd"] is None
        jito_adapter.get_effective_sol_price.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_sell_to_wsol_trade_value_from_sol_output(
        self, executor, quote_service, tx_sender, jito_adapter
    ) -> None:
        """Token → WSOL: value = SOL out x the tip strategy's SOL price, passed along."""
        jito_adapter.is_configured = True
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "1000000000",
            "outAmount": "500000000",  # 0.5 SOL
        }
        await executor.sell(
            input_mint="TokenMint",
            output_mint=WSOL_MINT_ADDRESS,
            qty_token=1_000_000_000,
            slippage_bps=50,
        )
        kwargs = tx_sender.send_and_confirm.call_args.kwargs
        # 0.5 SOL x $200; the tip cap is then 0.5 SOL x JITO_MAX_TIP_PCT
        assert kwargs["trade_value_usd"] == Decimal("100")
        assert kwargs["sol_price_usd"] == Decimal("200")
        jito_adapter.get_effective_sol_price.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_wsol_input_trade_value_from_input_lamports(
        self, executor, quote_service, tx_sender, jito_adapter
    ) -> None:
        """WSOL → token: value = SOL in x the tip strategy's SOL price."""
        jito_adapter.is_configured = True
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "250000000",
            "outAmount": "99000000000",  # token amount; must not be used
        }
        await executor.swap_lamports(
            input_mint=WSOL_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_lamports=250_000_000,  # 0.25 SOL
            slippage_bps=50,
        )
        kwargs = tx_sender.send_and_confirm.call_args.kwargs
        assert kwargs["trade_value_usd"] == Decimal("50")
        assert kwargs["sol_price_usd"] == Decimal("200")

    @pytest.mark.asyncio
    async def test_wsol_leg_skips_sol_price_when_jito_not_configured(
        self, executor, quote_service, tx_sender, jito_adapter
    ) -> None:
        """Without Jito the tip cap is unused, so no SOL price is fetched."""
        jito_adapter.is_configured = False
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "1000000000",
            "outAmount": "500000000",  # 0.5 SOL
        }
        await executor.sell(
            input_mint="TokenMint",
            output_mint=WSOL_MINT_ADDRESS,
            qty_token=1_000_000_000,
            slippage_bps=50,
        )
        kwargs = tx_sender.send_and_confirm.call_args.kwargs
        assert kwargs["trade_value_usd"] == Decimal("0")
        assert kwargs["sol_price_usd"] is None
        jito_adapter.get_effective_sol_price.assert_not_awaited()

    # ── Cluster 4: _build_receipt arithmetic (lines 457-470) ────────────

    @pytest.mark.asyncio
    async def test_buy_receipt_fractional_qty_preserved(
        self, executor, quote_service, decimals_cache, rpc_pool
    ) -> None:
        """Receipt preserves fractional qty (true division, not floor division)."""
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "1000001",  # 1.000001 USDC
            "outAmount": "3000001",
        }
        decimals_cache.get_or_fetch.side_effect = [6, 6]
        receipt = await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("1"),
            slippage_bps=50,
        )
        assert receipt["qty_in"] == Decimal("1000001") / Decimal("1000000")
        assert receipt["qty_out"] == Decimal("3000001") / Decimal("1000000")
        assert receipt["price_usd"] == Decimal("1000001") / Decimal("3000001")
        assert decimals_cache.get_or_fetch.await_args_list[0].args == (
            USDC_MINT_ADDRESS,
            rpc_pool,
        )
        assert decimals_cache.get_or_fetch.await_args_list[1].args == (
            "TokenMint",
            rpc_pool,
        )

    @pytest.mark.asyncio
    async def test_sell_receipt_fractional_price_preserved(
        self, executor, quote_service, decimals_cache, rpc_pool
    ) -> None:
        """Sell receipt preserves fractional price (true division, not floor)."""
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "3000000001",  # 3.000000001 tokens (9 dec)
            "outAmount": "7000001",  # 7.000001 USDC (6 dec)
        }
        decimals_cache.get_or_fetch.side_effect = [9, 6]
        receipt = await executor.sell(
            input_mint="TokenMint",
            output_mint=USDC_MINT_ADDRESS,
            qty_token=3_000_000_001,
            slippage_bps=50,
        )
        expected_in = Decimal("3000000001") / Decimal("1000000000")
        expected_out = Decimal("7000001") / Decimal("1000000")
        assert receipt["qty_in"] == expected_in
        assert receipt["qty_out"] == expected_out
        assert receipt["price_usd"] == expected_out / expected_in
        assert decimals_cache.get_or_fetch.await_args_list[0].args == (
            "TokenMint",
            rpc_pool,
        )
        assert decimals_cache.get_or_fetch.await_args_list[1].args == (
            USDC_MINT_ADDRESS,
            rpc_pool,
        )

    @pytest.mark.asyncio
    async def test_sell_receipt_price_is_output_over_input(
        self, executor, quote_service, decimals_cache
    ) -> None:
        """Sell price = USDC_out / tokens_in, not the inverse."""
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "2000000000",  # 2 tokens (9 dec)
            "outAmount": "10000000",  # 10 USDC (6 dec)
        }
        decimals_cache.get_or_fetch.side_effect = [9, 6]
        receipt = await executor.sell(
            input_mint="TokenMint",
            output_mint=USDC_MINT_ADDRESS,
            qty_token=2_000_000_000,
            slippage_bps=50,
        )
        # Correct: 10 / 2 = 5. Swapped: 2 / 10 = 0.2
        assert receipt["price_usd"] == Decimal("5")

    @pytest.mark.asyncio
    async def test_sell_zero_input_returns_zero_price(
        self, executor, quote_service, decimals_cache
    ) -> None:
        """Sell with zero input tokens returns zero price (no ZeroDivisionError)."""
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "0",
            "outAmount": "1000000",
        }
        decimals_cache.get_or_fetch.side_effect = [9, 6]
        receipt = await executor.sell(
            input_mint="TokenMint",
            output_mint=USDC_MINT_ADDRESS,
            qty_token=0,
            slippage_bps=50,
        )
        # If > mutated to >=: 0 >= 0 → True → ZeroDivisionError
        assert receipt["price_usd"] == Decimal("0")

    @pytest.mark.asyncio
    async def test_buy_sub_token_output_price_correct(
        self, executor, quote_service, decimals_cache
    ) -> None:
        """Buy with output qty < 1 token computes correct price."""
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "500000",  # 0.5 USDC (6 dec)
            "outAmount": "500000",  # 0.5 tokens (6 dec)
        }
        decimals_cache.get_or_fetch.side_effect = [6, 6]
        receipt = await executor.buy(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="TokenMint",
            qty_usd=Decimal("0.5"),
            slippage_bps=50,
        )
        # qty_out = 0.5. If > 0 mutated to > 1: 0.5 > 1 → False → price = 0
        assert receipt["price_usd"] == Decimal("1")

    @pytest.mark.asyncio
    async def test_sell_sub_token_input_price_correct(
        self, executor, quote_service, decimals_cache
    ) -> None:
        """Sell with < 1 full token input computes correct price."""
        quote_service.get_quote.return_value = {
            "slippageBps": 30,
            "inAmount": "500000000",  # 0.5 tokens (9 dec)
            "outAmount": "1000000",  # 1 USDC (6 dec)
        }
        decimals_cache.get_or_fetch.side_effect = [9, 6]
        receipt = await executor.sell(
            input_mint="TokenMint",
            output_mint=USDC_MINT_ADDRESS,
            qty_token=500_000_000,
            slippage_bps=50,
        )
        # qty_in = 0.5. If > 0 mutated to > 1: 0.5 > 1 → False → price = 0
        assert receipt["price_usd"] == Decimal("2")
