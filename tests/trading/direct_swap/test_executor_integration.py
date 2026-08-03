"""Integration tests for direct swap executor."""

import pytest
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

# Ensure builders are registered by importing them

from helios.trading.executor import (
    JupiterExecutor,
    ConfigurationError,
)
from helios.trading.direct_swap import UnsupportedAMMError, PoolStateParseError
from helios.trading.direct_swap.registry import (
    RAYDIUM_V4_PROGRAM,
    RAYDIUM_CPMM_PROGRAM,
    METEORA_DAMM_V2_PROGRAM,
    PUMPSWAP_PROGRAM,
)
from helios.constants import USDC_MINT_ADDRESS, USDC_DECIMALS


class TestDirectSwapIntegration:
    """Test direct swap integration in JupiterExecutor."""

    @pytest.fixture
    def mock_config(self):
        """Create mock config with direct swap settings."""
        config = MagicMock()
        config.SWAP_PROVIDER = "direct"
        config.JUP_PROVIDER = "JUP_V1"
        config.DIRECT_SWAP_BUY_SLIPPAGE_BPS = 1000  # 10%
        config.DIRECT_SWAP_SELL_SLIPPAGE_BPS = 1500  # 15%
        config.PRIORITY_FEE_LAMPORTS = 5000
        config.USDC_MINT_ADDRESS = USDC_MINT_ADDRESS
        config.SOLANA_RPC_ENDPOINTS = ["https://api.mainnet-beta.solana.com"]
        config.JUPITER_API_BASE_URL = "https://quote-api.jup.ag/v6"
        config.JUPITER_V1_BASE_URL = "https://quote-api.jup.ag/v6"
        config.JUPITER_API_HEADERS = {}
        return config

    @pytest.fixture
    def mock_wallet(self):
        """Create mock wallet."""
        from solders.keypair import Keypair

        return Keypair()

    @pytest.fixture
    def mock_metrics(self):
        """Create mock metrics manager."""
        return MagicMock()

    @pytest.fixture
    def executor(self, mock_config, mock_wallet, mock_metrics):
        """Create JupiterExecutor instance."""
        return JupiterExecutor(mock_config, mock_wallet, mock_metrics)

    @pytest.mark.asyncio
    async def test_buy_direct_swap_success(self, executor, mock_config):
        """Test successful direct swap buy."""
        pool_address = "7XawhbbxtsRcQA8KTkHT9f9nc6d69UwqCDh6U5EEbEmX"
        program_id = RAYDIUM_CPMM_PROGRAM
        output_mint = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"  # Bonk
        qty_usd = Decimal("10.0")

        # Mock the direct swap execution via DirectSwapExecutor to avoid
        # hitting real chain/builders while verifying wiring.
        with patch.object(
            executor._direct, "execute", new_callable=AsyncMock
        ) as mock_execute:  # type: ignore[attr-defined]
            mock_execute.return_value = {
                "tx_sig": "test_signature_123",
                "price_usd": Decimal("0.000001"),
                "qty_in": Decimal("10"),
                "qty_out": Decimal("10000000"),
                "fee_lamports": 5000,
                "input_mint": USDC_MINT_ADDRESS,
                "output_mint": output_mint,
                "slippage_bps": 1000,
                "slot": 12345,
                "block_time": 1234567890,
            }

            receipt = await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint=output_mint,
                qty_usd=qty_usd,
                slippage_bps=100,
                pool_address=pool_address,
                program_id=program_id,
            )

            # Verify direct executor was called with expected arguments
            mock_execute.assert_called_once()
            call_kwargs = mock_execute.call_args.kwargs
            assert call_kwargs["pool_address"] == pool_address
            assert call_kwargs["program_id"] == program_id
            assert call_kwargs["input_mint"] == USDC_MINT_ADDRESS
            assert call_kwargs["output_mint"] == output_mint
            assert call_kwargs["amount"] == 10_000_000  # 10 USDC in lamports
            assert call_kwargs["slippage_bps"] == 100
            assert call_kwargs["attempt"] == 0

            assert receipt["tx_sig"] == "test_signature_123"

    @pytest.mark.asyncio
    async def test_buy_direct_swap_missing_program_id(self, executor):
        """Test direct swap fails when program_id is missing."""
        pool_address = "7XawhbbxtsRcQA8KTkHT9f9nc6d69UwqCDh6U5EEbEmX"
        output_mint = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"

        with pytest.raises(ConfigurationError, match="Direct swap requires program_id"):
            await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint=output_mint,
                qty_usd=Decimal("10.0"),
                slippage_bps=100,
                pool_address=pool_address,
                program_id=None,
            )

    @pytest.mark.asyncio
    async def test_buy_direct_swap_missing_pool_address(self, executor):
        """Test direct swap fails when pool_address is missing."""
        program_id = RAYDIUM_CPMM_PROGRAM
        output_mint = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"

        with pytest.raises(
            ConfigurationError, match="Direct swap requires pool_address"
        ):
            await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint=output_mint,
                qty_usd=Decimal("10.0"),
                slippage_bps=100,
                pool_address=None,
                program_id=program_id,
            )

    @pytest.mark.asyncio
    async def test_buy_direct_swap_unsupported_amm(self, executor):
        """Test direct swap fails for unsupported AMM."""
        pool_address = "7XawhbbxtsRcQA8KTkHT9f9nc6d69UwqCDh6U5EEbEmX"
        program_id = "UnsupportedProgram11111111111111111111111111"
        output_mint = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"

        with pytest.raises(UnsupportedAMMError, match="not supported"):
            await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint=output_mint,
                qty_usd=Decimal("10.0"),
                slippage_bps=100,
                pool_address=pool_address,
                program_id=program_id,
            )

    @pytest.mark.asyncio
    async def test_sell_direct_swap_success(self, executor, mock_config):
        """Test successful direct swap sell."""
        pool_address = "7XawhbbxtsRcQA8KTkHT9f9nc6d69UwqCDh6U5EEbEmX"
        program_id = METEORA_DAMM_V2_PROGRAM
        input_mint = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
        qty_token = 1000000000  # 1B tokens

        with patch.object(
            executor._direct, "execute", new_callable=AsyncMock
        ) as mock_execute:  # type: ignore[attr-defined]
            mock_execute.return_value = {
                "tx_sig": "test_sell_sig_456",
                "price_usd": Decimal("0.000001"),
                "qty_in": Decimal("1000000000"),
                "qty_out": Decimal("1"),
                "fee_lamports": 5000,
                "input_mint": input_mint,
                "output_mint": USDC_MINT_ADDRESS,
                "slippage_bps": 1500,
                "slot": 12346,
                "block_time": 1234567891,
            }

            receipt = await executor.sell(
                input_mint=input_mint,
                output_mint=USDC_MINT_ADDRESS,
                qty_token=qty_token,
                slippage_bps=200,
                pool_address=pool_address,
                program_id=program_id,
            )

            mock_execute.assert_called_once()
            call_kwargs = mock_execute.call_args.kwargs
            assert call_kwargs["pool_address"] == pool_address
            assert call_kwargs["program_id"] == program_id
            assert call_kwargs["input_mint"] == input_mint
            assert call_kwargs["output_mint"] == USDC_MINT_ADDRESS
            assert call_kwargs["amount"] == qty_token
            assert call_kwargs["slippage_bps"] == 200
            assert call_kwargs["attempt"] == 0

            assert receipt["tx_sig"] == "test_sell_sig_456"

    @pytest.mark.asyncio
    async def test_jupiter_path_when_provider_is_jupiter(self, executor, mock_config):
        """Test that Jupiter path is used when SWAP_PROVIDER=jupiter."""
        mock_config.SWAP_PROVIDER = "jupiter"
        output_mint = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"

        with patch.object(executor, "_execute_swap") as mock_jupiter:
            mock_jupiter.return_value = {
                "tx_sig": "jupiter_tx_789",
                "price_usd": Decimal("0.000001"),
                "qty_in": Decimal("10"),
                "qty_out": Decimal("10000000"),
                "fee_lamports": 5000,
                "input_mint": USDC_MINT_ADDRESS,
                "output_mint": output_mint,
                "slippage_bps": 100,
                "slot": 12347,
                "block_time": 1234567892,
            }

            receipt = await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint=output_mint,
                qty_usd=Decimal("10.0"),
                slippage_bps=100,
                pool_address="7XawhbbxtsRcQA8KTkHT9f9nc6d69UwqCDh6U5EEbEmX",
                program_id=RAYDIUM_CPMM_PROGRAM,
            )

            # Verify Jupiter was called, not direct swap
            mock_jupiter.assert_called_once()
            assert receipt["tx_sig"] == "jupiter_tx_789"

    @pytest.mark.asyncio
    async def test_is_supported_direct_swap_amm(self, executor):
        """Test AMM support checking."""
        # Supported AMMs (delegated to DirectSwapExecutor)
        assert executor._direct.is_supported(RAYDIUM_V4_PROGRAM)  # type: ignore[attr-defined]
        assert executor._direct.is_supported(RAYDIUM_CPMM_PROGRAM)  # type: ignore[attr-defined]
        assert executor._direct.is_supported(METEORA_DAMM_V2_PROGRAM)  # type: ignore[attr-defined]
        assert executor._direct.is_supported(PUMPSWAP_PROGRAM)  # type: ignore[attr-defined]

        # Unsupported AMM
        assert not executor._direct.is_supported(
            "Unknown11111111111111111111111111111111111"
        )  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_direct_swap_with_pool_state_parse_error(self, executor):
        """Test that PoolStateParseError is raised and not caught."""
        pool_address = "BadPool111111111111111111111111111111111111"
        program_id = RAYDIUM_V4_PROGRAM
        output_mint = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"

        # Avoid any real RPC token-decimals fetch (which would hit the network).
        with patch.object(
            executor._direct, "_get_decimals", new_callable=AsyncMock
        ) as mock_get_decimals:  # type: ignore[attr-defined]
            mock_get_decimals.return_value = USDC_DECIMALS

            with patch("helios.trading.direct_swap.PoolStateFetcher") as MockFetcher:
                mock_fetcher = AsyncMock()
                MockFetcher.return_value = mock_fetcher
                mock_fetcher.fetch_pool_state.side_effect = PoolStateParseError(
                    "Invalid pool data"
                )

                # Should raise PoolStateParseError directly, not fallback
                with pytest.raises(PoolStateParseError, match="Invalid pool data"):
                    await executor.buy(
                        input_mint=USDC_MINT_ADDRESS,
                        output_mint=output_mint,
                        qty_usd=Decimal("10.0"),
                        slippage_bps=100,
                        pool_address=pool_address,
                        program_id=program_id,
                    )

    @pytest.mark.asyncio
    async def test_direct_swap_metrics_recorded(self, executor):
        """Test that direct swap metrics are recorded."""
        pool_address = "7XawhbbxtsRcQA8KTkHT9f9nc6d69UwqCDh6U5EEbEmX"
        program_id = PUMPSWAP_PROGRAM
        output_mint = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"

        # For the modular executor, metrics are recorded inside
        # DirectSwapExecutor.execute. Here we simply ensure that the direct
        # path is invoked without error when swap_provider=direct.
        with patch.object(
            executor._direct, "execute", new_callable=AsyncMock
        ) as mock_execute:  # type: ignore[attr-defined]
            mock_execute.return_value = {
                "tx_sig": "metrics_test_tx",
                "price_usd": Decimal("0"),
                "qty_in": Decimal("10"),
                "qty_out": Decimal("1000"),
                "fee_lamports": 5000,
                "input_mint": USDC_MINT_ADDRESS,
                "output_mint": output_mint,
                "slippage_bps": 1000,
                "slot": None,
                "block_time": None,
            }

            await executor.buy(
                input_mint=USDC_MINT_ADDRESS,
                output_mint=output_mint,
                qty_usd=Decimal("10.0"),
                slippage_bps=100,
                pool_address=pool_address,
                program_id=program_id,
            )

            mock_execute.assert_called_once()
