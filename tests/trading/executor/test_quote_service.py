# tests/trading/executor/test_quote_service.py
"""Unit tests for JupiterQuoteService."""

from solders.pubkey import Pubkey
from spl.token.instructions import get_associated_token_address
import pytest
from unittest.mock import MagicMock, AsyncMock

from helios.constants import USDC_MINT_ADDRESS, USD1_MINT_ADDRESS, WSOL_MINT_ADDRESS


class MockHttpClient:
    """Mock HTTP client for testing."""

    def __init__(self, base_url: str = "https://api.jup.ag/swap/v1"):
        self._base_url = base_url
        self.make_request = AsyncMock()

    @property
    def base_url(self):
        return self._base_url


class MockMetrics:
    """Mock metrics manager for testing."""

    def __init__(self):
        self.h_executor_latency = MagicMock()
        self.h_executor_latency.labels = MagicMock(return_value=MagicMock())


class TestJupiterQuoteService:
    """Tests for JupiterQuoteService component."""

    @pytest.fixture
    def config(self, mock_app_config):
        """Create mock config from shared AppConfig-backed defaults."""
        mock_app_config.DYNAMIC_SLIPPAGE = False
        mock_app_config.RESTRICT_INTERMEDIATE_TOKENS = None
        mock_app_config.ONLY_DIRECT_ROUTES = None
        mock_app_config.DYNAMIC_COMPUTE_UNIT_LIMIT = True
        return mock_app_config

    @pytest.fixture
    def http_client(self):
        """Create mock HTTP client."""
        return MockHttpClient()

    @pytest.fixture
    def metrics(self):
        """Create mock metrics."""
        return MockMetrics()

    @pytest.fixture
    def quote_service(self, config, http_client, metrics):
        """Create a quote service instance."""
        from helios.trading.executor.quote_service import JupiterQuoteService

        return JupiterQuoteService(config, http_client, metrics)

    # --- get_quote tests ---

    @pytest.mark.asyncio
    async def test_get_quote_constructs_correct_url(self, quote_service, http_client):
        """get_quote sends request to correct URL."""
        http_client.make_request.return_value = {
            "inputMint": "USDC",
            "outputMint": "SOL",
            "inAmount": "1000000",
            "outAmount": "100",
            "slippageBps": 50,
        }

        await quote_service.get_quote(
            input_mint="USDC_MINT",
            output_mint="SOL_MINT",
            amount=1000000,
            slippage_bps=50,
        )

        http_client.make_request.assert_called_once()
        call_args = http_client.make_request.call_args
        assert call_args[0][0] == "GET"
        assert call_args[0][1] == "https://api.jup.ag/swap/v1/quote"

    @pytest.mark.asyncio
    async def test_get_quote_includes_required_params(self, quote_service, http_client):
        """get_quote includes required query parameters."""
        http_client.make_request.return_value = {"slippageBps": 50}

        await quote_service.get_quote(
            input_mint="INPUT_MINT",
            output_mint="OUTPUT_MINT",
            amount=2000000,
            slippage_bps=100,
        )

        call_kwargs = http_client.make_request.call_args.kwargs
        params = call_kwargs["params"]
        assert params["inputMint"] == "INPUT_MINT"
        assert params["outputMint"] == "OUTPUT_MINT"
        assert params["amount"] == 2000000
        assert params["slippageBps"] == 100

    @pytest.mark.asyncio
    async def test_get_quote_with_dynamic_slippage(self, config, http_client, metrics):
        """get_quote includes dynamicSlippage when enabled."""
        from helios.trading.executor.quote_service import JupiterQuoteService

        config.DYNAMIC_SLIPPAGE = True
        service = JupiterQuoteService(config, http_client, metrics)
        http_client.make_request.return_value = {"slippageBps": 50}

        await service.get_quote(
            input_mint="IN", output_mint="OUT", amount=100, slippage_bps=50
        )

        call_kwargs = http_client.make_request.call_args.kwargs
        params = call_kwargs["params"]
        assert params.get("dynamicSlippage") == "true"

    @pytest.mark.asyncio
    async def test_get_quote_with_restrict_intermediate_tokens(
        self, config, http_client, metrics
    ):
        """get_quote includes restrictIntermediateTokens when enabled."""
        from helios.trading.executor.quote_service import JupiterQuoteService

        config.RESTRICT_INTERMEDIATE_TOKENS = True
        service = JupiterQuoteService(config, http_client, metrics)
        http_client.make_request.return_value = {"slippageBps": 50}

        await service.get_quote(
            input_mint="IN", output_mint="OUT", amount=100, slippage_bps=50
        )

        call_kwargs = http_client.make_request.call_args.kwargs
        params = call_kwargs["params"]
        assert params.get("restrictIntermediateTokens") == "true"

    @pytest.mark.asyncio
    async def test_get_quote_enforces_restrict_intermediate_for_enabled_stable_input(
        self, config, http_client, metrics
    ):
        """Stable-settled BUYs must force restrictIntermediateTokens on the aggregator.

        Aggregated quotes with a USD-like stable input must not allow Jupiter
        to route through a different stable internally.
        """
        from helios.constants import USDC_MINT_ADDRESS, USD1_MINT_ADDRESS
        from helios.trading.executor.quote_service import JupiterQuoteService

        config.ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS, USD1_MINT_ADDRESS)
        service = JupiterQuoteService(config, http_client, metrics)
        http_client.make_request.return_value = {"slippageBps": 50}

        await service.get_quote(
            input_mint=USD1_MINT_ADDRESS,
            output_mint="SOME_TOKEN_MINT",
            amount=1_000_000,
            slippage_bps=50,
        )

        params = http_client.make_request.call_args.kwargs["params"]
        assert params.get("restrictIntermediateTokens") == "true"

    @pytest.mark.asyncio
    async def test_get_quote_does_not_auto_restrict_stable_to_wsol_maintenance(
        self, config, http_client, metrics
    ):
        """Maintenance stable->WSOL routes must not inherit the hot-path restriction."""
        from helios.constants import (
            USDC_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
            WSOL_MINT_ADDRESS,
        )
        from helios.trading.executor.quote_service import JupiterQuoteService

        config.ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS, USD1_MINT_ADDRESS)
        service = JupiterQuoteService(config, http_client, metrics)
        http_client.make_request.return_value = {"slippageBps": 50}

        await service.get_quote(
            input_mint=USD1_MINT_ADDRESS,
            output_mint=WSOL_MINT_ADDRESS,
            amount=1_000_000,
            slippage_bps=50,
        )

        params = http_client.make_request.call_args.kwargs["params"]
        assert "restrictIntermediateTokens" not in params

    @pytest.mark.asyncio
    async def test_get_quote_does_not_auto_restrict_stable_to_stable_maintenance(
        self, config, http_client, metrics
    ):
        """Maintenance stable->stable routes may use more flexible aggregator routing."""
        from helios.constants import USDC_MINT_ADDRESS, USD1_MINT_ADDRESS
        from helios.trading.executor.quote_service import JupiterQuoteService

        config.ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS, USD1_MINT_ADDRESS)
        service = JupiterQuoteService(config, http_client, metrics)
        http_client.make_request.return_value = {"slippageBps": 50}

        await service.get_quote(
            input_mint=USD1_MINT_ADDRESS,
            output_mint=USDC_MINT_ADDRESS,
            amount=1_000_000,
            slippage_bps=50,
        )

        params = http_client.make_request.call_args.kwargs["params"]
        assert "restrictIntermediateTokens" not in params

    @pytest.mark.asyncio
    async def test_get_quote_allows_explicit_override_for_stable_input(
        self, config, http_client, metrics
    ):
        """Operators can explicitly disable the route-shape restriction."""
        from helios.constants import USDC_MINT_ADDRESS
        from helios.trading.executor.quote_service import JupiterQuoteService

        config.ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS,)
        config.RESTRICT_INTERMEDIATE_TOKENS = False
        service = JupiterQuoteService(config, http_client, metrics)
        http_client.make_request.return_value = {"slippageBps": 50}

        await service.get_quote(
            input_mint=USDC_MINT_ADDRESS,
            output_mint="SOME_TOKEN_MINT",
            amount=1_000_000,
            slippage_bps=50,
        )

        params = http_client.make_request.call_args.kwargs["params"]
        assert "restrictIntermediateTokens" not in params

    @pytest.mark.asyncio
    async def test_get_quote_does_not_restrict_for_non_stable_input(
        self, config, http_client, metrics
    ):
        """Non-stable input (e.g. WSOL, token mint) must not auto-enable the restriction."""
        from helios.constants import USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS
        from helios.trading.executor.quote_service import JupiterQuoteService

        config.ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS,)
        service = JupiterQuoteService(config, http_client, metrics)
        http_client.make_request.return_value = {"slippageBps": 50}

        await service.get_quote(
            input_mint=WSOL_MINT_ADDRESS,
            output_mint=USDC_MINT_ADDRESS,
            amount=1_000_000,
            slippage_bps=50,
        )

        params = http_client.make_request.call_args.kwargs["params"]
        assert "restrictIntermediateTokens" not in params

    @pytest.mark.asyncio
    async def test_get_quote_with_only_direct_routes(
        self, config, http_client, metrics
    ):
        """get_quote includes onlyDirectRoutes when enabled."""
        from helios.trading.executor.quote_service import JupiterQuoteService

        config.ONLY_DIRECT_ROUTES = True
        service = JupiterQuoteService(config, http_client, metrics)
        http_client.make_request.return_value = {"slippageBps": 50}

        await service.get_quote(
            input_mint="IN", output_mint="OUT", amount=100, slippage_bps=50
        )

        call_kwargs = http_client.make_request.call_args.kwargs
        params = call_kwargs["params"]
        assert params.get("onlyDirectRoutes") == "true"

    @pytest.mark.asyncio
    async def test_get_quote_returns_response(self, quote_service, http_client):
        """get_quote returns the API response."""
        expected_response = {
            "inputMint": "USDC",
            "outputMint": "TOKEN",
            "inAmount": "1000000",
            "outAmount": "12345",
            "slippageBps": 50,
        }
        http_client.make_request.return_value = expected_response

        result = await quote_service.get_quote(
            input_mint="USDC", output_mint="TOKEN", amount=1000000, slippage_bps=50
        )

        assert result == expected_response

    @pytest.mark.asyncio
    async def test_get_quote_logger_failure_still_returns_response(
        self, quote_service, http_client
    ):
        """Logger failures must not override a successful quote response."""
        expected_response = {
            "inputMint": "USDC",
            "outputMint": "TOKEN",
            "inAmount": "1000000",
            "outAmount": "12345",
            "slippageBps": 50,
        }
        http_client.make_request.return_value = expected_response
        quote_service._logger = MagicMock()
        quote_service._logger.info.side_effect = RuntimeError("logger broken")

        result = await quote_service.get_quote(
            input_mint="USDC", output_mint="TOKEN", amount=1000000, slippage_bps=50
        )

        assert result == expected_response

    @pytest.mark.asyncio
    async def test_get_quote_records_latency_metric(
        self, quote_service, http_client, metrics
    ):
        """get_quote records route latency metric."""
        http_client.make_request.return_value = {"slippageBps": 50}

        await quote_service.get_quote(
            input_mint="IN", output_mint="OUT", amount=100, slippage_bps=50
        )

        metrics.h_executor_latency.labels.assert_called_with(op="route")
        metrics.h_executor_latency.labels().observe.assert_called()

    # --- build_swap_transaction tests ---

    @pytest.mark.asyncio
    async def test_build_swap_transaction_constructs_correct_url(
        self, quote_service, http_client
    ):
        """build_swap_transaction sends request to correct URL."""
        http_client.make_request.return_value = {"swapTransaction": "base64_tx_data"}

        await quote_service.build_swap_transaction(
            quote_response={"inputMint": "IN", "outputMint": "OUT"},
            user_pubkey="USER_PUBKEY_STRING",
        )

        http_client.make_request.assert_called_once()
        call_args = http_client.make_request.call_args
        assert call_args[0][0] == "POST"
        assert call_args[0][1] == "https://api.jup.ag/swap/v1/swap"

    @pytest.mark.asyncio
    async def test_build_swap_transaction_includes_quote_and_pubkey(
        self, quote_service, http_client
    ):
        """build_swap_transaction includes quoteResponse and userPublicKey."""
        http_client.make_request.return_value = {"swapTransaction": "base64_tx_data"}
        quote = {"inputMint": "IN", "outputMint": "OUT", "slippageBps": 50}

        await quote_service.build_swap_transaction(
            quote_response=quote, user_pubkey="MY_PUBKEY"
        )

        call_kwargs = http_client.make_request.call_args.kwargs
        payload = call_kwargs["json"]
        assert payload["quoteResponse"] == quote
        assert payload["userPublicKey"] == "MY_PUBKEY"
        assert payload["wrapAndUnwrapSol"] is True

    @pytest.mark.asyncio
    async def test_build_swap_transaction_uses_appconfig_default_priority_level(
        self, quote_service, http_client
    ):
        """build_swap_transaction defaults to AppConfig's veryHigh priority."""
        http_client.make_request.return_value = {"swapTransaction": "tx"}

        await quote_service.build_swap_transaction(quote_response={}, user_pubkey="PK")

        payload = http_client.make_request.call_args.kwargs["json"]
        prio = payload["prioritizationFeeLamports"]
        assert prio["priorityLevelWithMaxLamports"]["priorityLevel"] == "veryHigh"
        assert prio["priorityLevelWithMaxLamports"]["maxLamports"] == 10_000_000

    @pytest.mark.asyncio
    async def test_build_swap_transaction_priority_level_high(
        self, config, http_client, metrics
    ):
        """build_swap_transaction uses structured priority when level is 'high'."""
        from helios.trading.executor.quote_service import JupiterQuoteService

        config.PRIORITY_LEVEL = "high"
        service = JupiterQuoteService(config, http_client, metrics)
        http_client.make_request.return_value = {"swapTransaction": "tx"}

        await service.build_swap_transaction(quote_response={}, user_pubkey="PK")

        call_kwargs = http_client.make_request.call_args.kwargs
        payload = call_kwargs["json"]
        prio = payload["prioritizationFeeLamports"]
        assert "priorityLevelWithMaxLamports" in prio
        assert prio["priorityLevelWithMaxLamports"]["priorityLevel"] == "high"
        assert prio["priorityLevelWithMaxLamports"]["maxLamports"] == 10_000_000

    @pytest.mark.asyncio
    async def test_build_swap_transaction_priority_level_auto(
        self, config, http_client, metrics
    ):
        """build_swap_transaction uses 'auto' when priority level is auto."""
        from helios.trading.executor.quote_service import JupiterQuoteService

        config.PRIORITY_LEVEL = "auto"
        service = JupiterQuoteService(config, http_client, metrics)
        http_client.make_request.return_value = {"swapTransaction": "tx"}

        await service.build_swap_transaction(quote_response={}, user_pubkey="PK")

        call_kwargs = http_client.make_request.call_args.kwargs
        payload = call_kwargs["json"]
        assert payload["prioritizationFeeLamports"] == "auto"

    @pytest.mark.asyncio
    async def test_build_swap_transaction_returns_tx_string(
        self, quote_service, http_client
    ):
        """build_swap_transaction returns the swapTransaction string."""
        http_client.make_request.return_value = {"swapTransaction": "SGVsbG8gV29ybGQh"}

        result = await quote_service.build_swap_transaction(
            quote_response={}, user_pubkey="PK"
        )

        assert result == "SGVsbG8gV29ybGQh"

    @pytest.mark.asyncio
    async def test_build_swap_transaction_logger_failure_still_returns_tx(
        self, quote_service, http_client
    ):
        """Logger failures must not override a successful swap transaction result."""
        http_client.make_request.return_value = {"swapTransaction": "SGVsbG8gV29ybGQh"}
        quote_service._logger = MagicMock()
        quote_service._logger.info.side_effect = RuntimeError("logger broken")

        result = await quote_service.build_swap_transaction(
            quote_response={"slippageBps": 50}, user_pubkey="PK"
        )

        assert result == "SGVsbG8gV29ybGQh"

    @pytest.mark.asyncio
    async def test_build_swap_transaction_raises_on_missing_tx(
        self, quote_service, http_client
    ):
        """build_swap_transaction raises ApiError if no swapTransaction."""
        from helios.trading.executor.types import ApiError

        http_client.make_request.return_value = {"otherField": "value"}

        with pytest.raises(ApiError) as exc_info:
            await quote_service.build_swap_transaction(
                quote_response={}, user_pubkey="PK"
            )

        assert "no swapTransaction" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_build_swap_transaction_with_dynamic_slippage(
        self, config, http_client, metrics
    ):
        """build_swap_transaction includes dynamicSlippage when enabled."""
        from helios.trading.executor.quote_service import JupiterQuoteService

        config.DYNAMIC_SLIPPAGE = True
        service = JupiterQuoteService(config, http_client, metrics)
        http_client.make_request.return_value = {"swapTransaction": "tx"}

        await service.build_swap_transaction(quote_response={}, user_pubkey="PK")

        call_kwargs = http_client.make_request.call_args.kwargs
        payload = call_kwargs["json"]
        assert payload.get("dynamicSlippage") is True

    @pytest.mark.asyncio
    async def test_build_swap_transaction_includes_fee_account_for_platform_fee(
        self, config, http_client, metrics
    ):
        """Quotes with platformFee must include a matching feeAccount at build time."""
        from helios.trading.executor.quote_service import JupiterQuoteService

        config.ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS, USD1_MINT_ADDRESS)
        service = JupiterQuoteService(config, http_client, metrics)
        http_client.make_request.return_value = {"swapTransaction": "tx"}
        user_pubkey = "11111111111111111111111111111111"
        quote = {
            "inputMint": USD1_MINT_ADDRESS,
            "outputMint": WSOL_MINT_ADDRESS,
            "platformFee": {"amount": "12345", "feeBps": 20},
        }

        await service.build_swap_transaction(
            quote_response=quote, user_pubkey=user_pubkey
        )

        payload = http_client.make_request.call_args.kwargs["json"]
        expected_fee_account = get_associated_token_address(
            Pubkey.from_string(user_pubkey),
            Pubkey.from_string(USD1_MINT_ADDRESS),
        )
        assert payload["feeAccount"] == str(expected_fee_account)

    @pytest.mark.asyncio
    async def test_build_swap_transaction_omits_fee_account_without_platform_fee(
        self, quote_service, http_client
    ):
        """No feeAccount is needed when the quote carries no platform fee."""
        http_client.make_request.return_value = {"swapTransaction": "tx"}

        await quote_service.build_swap_transaction(
            quote_response={
                "inputMint": USDC_MINT_ADDRESS,
                "outputMint": WSOL_MINT_ADDRESS,
            },
            user_pubkey="11111111111111111111111111111111",
        )

        payload = http_client.make_request.call_args.kwargs["json"]
        assert "feeAccount" not in payload

    # --- No RPC dependency tests ---

    def test_quote_service_has_no_rpc_dependency(self, quote_service):
        """QuoteService should not have any RPC client reference."""
        # Verify the service doesn't have rpc_client, rpc_pool, or decimals_cache
        assert not hasattr(quote_service, "rpc_client")
        assert not hasattr(quote_service, "_rpc_client")
        assert not hasattr(quote_service, "rpc_pool")
        assert not hasattr(quote_service, "_rpc_pool")
        assert not hasattr(quote_service, "decimals_cache")
        assert not hasattr(quote_service, "_decimals")
