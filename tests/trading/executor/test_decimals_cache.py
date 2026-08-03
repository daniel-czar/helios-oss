# tests/trading/executor/test_decimals_cache.py
"""Unit tests for TokenDecimalsCache.

Migrated from tests/trading/test_executor.py and test_executor_mutation_killers.py
to align with the new modular executor package structure.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

from helios.trading.executor.decimals_cache import TokenDecimalsCache
from helios.trading.executor.rpc_pool import RpcClientPool
from helios.trading.executor.types import ExecutorError


class TestTokenDecimalsCache:
    """Tests for TokenDecimalsCache component."""

    @pytest.fixture
    def cache(self):
        """Create a fresh cache instance."""
        return TokenDecimalsCache()

    @pytest.fixture
    def mock_rpc_client(self):
        """Create a mock RPC client."""
        return AsyncMock()

    # --- Basic cache operations ---

    def test_get_returns_none_for_unknown_mint(self, cache):
        """get() returns None for uncached mints."""
        unknown_mint = "9n4nbM75f5Ui33ZbPYXn59EwSgE8CGsHtAeTH5YFeJ9E"
        assert cache.get(unknown_mint) is None

    def test_set_and_get_caches_decimals(self, cache):
        """set() stores decimals that can be retrieved with get()."""
        mint = "TestMintAddress123456789"
        cache.set(mint, 8)
        assert cache.get(mint) == 8

    def test_set_overwrites_existing_value(self, cache):
        """set() overwrites previously cached values."""
        mint = "TestMint"
        cache.set(mint, 6)
        cache.set(mint, 9)
        assert cache.get(mint) == 9

    # --- Pre-populated tokens ---

    def test_usdc_precached_with_6_decimals(self, cache):
        """USDC is pre-cached with 6 decimals.

        Kills mutant: changing USDC decimals constant.
        """
        usdc = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
        assert cache.get(usdc) == 6
        assert cache.get(usdc) != 9  # Explicit mutant killer

    def test_usdt_precached_with_6_decimals(self, cache):
        """USDT is pre-cached with 6 decimals."""
        usdt = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
        assert cache.get(usdt) == 6

    def test_usd1_precached_with_6_decimals(self, cache):
        """USD1 is pre-cached with 6 decimals.

        Prevents an RPC call during post-send receipt building on the first
        aggregated USD1 trade.
        """
        usd1 = "USD1ttGY1N17NEEHLmELoaybftRBUSErhqYiQzvEmuB"
        assert cache.get(usd1) == 6

    @pytest.mark.asyncio
    async def test_usd1_get_or_fetch_does_not_hit_rpc(self, cache, mock_rpc_client):
        """USD1 should resolve from the pre-cache without an RPC call."""
        usd1 = "USD1ttGY1N17NEEHLmELoaybftRBUSErhqYiQzvEmuB"
        decimals = await cache.get_or_fetch(usd1, mock_rpc_client)
        assert decimals == 6
        mock_rpc_client.get_token_supply.assert_not_called()

    def test_wsol_precached_with_9_decimals(self, cache):
        """wSOL is pre-cached with 9 decimals."""
        wsol = "So11111111111111111111111111111111111111112"
        assert cache.get(wsol) == 9

    # --- get_or_fetch with cache hit ---

    @pytest.mark.asyncio
    async def test_get_or_fetch_returns_cached_without_rpc_call(
        self, cache, mock_rpc_client
    ):
        """get_or_fetch returns cached value without calling RPC."""
        usdc = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"

        decimals = await cache.get_or_fetch(usdc, mock_rpc_client)

        assert decimals == 6
        mock_rpc_client.get_token_supply.assert_not_called()

    # --- get_or_fetch with RPC fetch ---

    @pytest.mark.asyncio
    async def test_get_or_fetch_fetches_attr_style_response(
        self, cache, mock_rpc_client
    ):
        """get_or_fetch handles attribute-style RPC response (resp.value.decimals)."""
        with patch("solders.pubkey.Pubkey.from_string") as mock_pubkey:
            mock_pubkey.return_value = object()

            # Attribute-style response
            mock_value = MagicMock()
            mock_value.decimals = 8
            mock_response = MagicMock()
            mock_response.value = mock_value
            mock_rpc_client.get_token_supply.return_value = mock_response

            mint = "NewMintBase58Address123"
            decimals = await cache.get_or_fetch(mint, mock_rpc_client)

            assert decimals == 8
            assert cache.get(mint) == 8  # Should be cached now

    @pytest.mark.asyncio
    async def test_get_or_fetch_fetches_dict_style_response(
        self, cache, mock_rpc_client
    ):
        """get_or_fetch handles dict-style RPC response (resp["value"]["decimals"])."""
        with patch("solders.pubkey.Pubkey.from_string") as mock_pubkey:
            mock_pubkey.return_value = object()

            # Dict-style response with string decimals
            mock_rpc_client.get_token_supply.return_value = {"value": {"decimals": "9"}}

            mint = "AnotherNewMintBase58"
            decimals = await cache.get_or_fetch(mint, mock_rpc_client)

            assert decimals == 9
            assert cache.get(mint) == 9

    @pytest.mark.asyncio
    async def test_get_or_fetch_fetches_dict_style_int_decimals(
        self, cache, mock_rpc_client
    ):
        """get_or_fetch handles dict-style RPC response with int decimals."""
        with patch("solders.pubkey.Pubkey.from_string") as mock_pubkey:
            mock_pubkey.return_value = object()

            # Dict-style response with int decimals
            mock_rpc_client.get_token_supply.return_value = {"value": {"decimals": 6}}

            mint = "ThirdMintBase58"
            decimals = await cache.get_or_fetch(mint, mock_rpc_client)

            assert decimals == 6

    @pytest.mark.asyncio
    async def test_get_or_fetch_uses_rpc_pool_failover_when_available(
        self, cache, mock_rpc_client
    ):
        """Pool-backed callers should resolve decimals through the shared failover helper."""
        with patch("solders.pubkey.Pubkey.from_string") as mock_pubkey:
            mock_pubkey.return_value = object()

            mock_value = MagicMock()
            mock_value.decimals = 8
            mock_response = MagicMock()
            mock_response.value = mock_value

            async def _read_with_failover(reader, *, operation_name):
                assert operation_name == "token decimals fetch for PoolBackedMint"
                return await reader(mock_rpc_client)

            rpc_pool = create_autospec(RpcClientPool, instance=True)
            rpc_pool.read_with_failover = AsyncMock(side_effect=_read_with_failover)
            mock_rpc_client.get_token_supply.return_value = mock_response

            decimals = await cache.get_or_fetch("PoolBackedMint", rpc_pool)

            assert decimals == 8
            rpc_pool.read_with_failover.assert_awaited_once()

    # --- Error handling ---

    @pytest.mark.asyncio
    async def test_get_or_fetch_raises_executor_error_on_failure(
        self, cache, mock_rpc_client
    ):
        """get_or_fetch raises ExecutorError on RPC failure.

        This is conservative behavior - we don't want to proceed with an
        incorrect decimal assumption that could cause financial loss.
        """
        with patch("solders.pubkey.Pubkey.from_string") as mock_pubkey:
            mock_pubkey.return_value = object()
            mock_rpc_client.get_token_supply.side_effect = Exception(
                "RPC connection failed"
            )

            mint = "FailingMintBase58"

            with pytest.raises(ExecutorError, match="Cannot determine token decimals"):
                await cache.get_or_fetch(mint, mock_rpc_client)

    @pytest.mark.asyncio
    async def test_get_or_fetch_raises_on_rpc_timeout(self, cache, mock_rpc_client):
        """get_or_fetch raises ExecutorError on RPC timeout."""
        import asyncio

        with patch("solders.pubkey.Pubkey.from_string") as mock_pubkey:
            mock_pubkey.return_value = object()
            mock_rpc_client.get_token_supply.side_effect = asyncio.TimeoutError(
                "Timeout"
            )

            mint = "TimeoutMint"

            with pytest.raises(ExecutorError, match="Cannot determine token decimals"):
                await cache.get_or_fetch(mint, mock_rpc_client)

    @pytest.mark.asyncio
    async def test_get_or_fetch_logger_failure_still_raises_executor_error(
        self, cache, mock_rpc_client
    ):
        """Logger failures must not replace the typed decimals lookup error."""
        with patch("solders.pubkey.Pubkey.from_string") as mock_pubkey:
            mock_pubkey.return_value = object()
            mock_rpc_client.get_token_supply.side_effect = Exception(
                "RPC connection failed"
            )
            cache._logger = MagicMock()
            cache._logger.error.side_effect = RuntimeError("logger broken")

            with pytest.raises(ExecutorError, match="Cannot determine token decimals"):
                await cache.get_or_fetch("FailingMintBase58", mock_rpc_client)

    # --- Boundary conditions ---

    @pytest.mark.asyncio
    async def test_decimals_0_is_valid(self, cache, mock_rpc_client):
        """Tokens with 0 decimals should work correctly."""
        with patch("solders.pubkey.Pubkey.from_string") as mock_pubkey:
            mock_pubkey.return_value = object()

            mock_value = MagicMock()
            mock_value.decimals = 0
            mock_response = MagicMock()
            mock_response.value = mock_value
            mock_rpc_client.get_token_supply.return_value = mock_response

            mint = "ZeroDecimalMint"
            decimals = await cache.get_or_fetch(mint, mock_rpc_client)

            assert decimals == 0

    @pytest.mark.asyncio
    async def test_decimals_18_is_valid(self, cache, mock_rpc_client):
        """Tokens with high decimals (like 18) should work correctly."""
        with patch("solders.pubkey.Pubkey.from_string") as mock_pubkey:
            mock_pubkey.return_value = object()

            mock_value = MagicMock()
            mock_value.decimals = 18
            mock_response = MagicMock()
            mock_response.value = mock_value
            mock_rpc_client.get_token_supply.return_value = mock_response

            mint = "HighDecimalMint"
            decimals = await cache.get_or_fetch(mint, mock_rpc_client)

            assert decimals == 18

    # --- Concurrency safety ---

    @pytest.mark.asyncio
    async def test_concurrent_fetches_for_same_mint(self, cache, mock_rpc_client):
        """Concurrent fetches for the same mint should work correctly."""
        import asyncio

        with patch("solders.pubkey.Pubkey.from_string") as mock_pubkey:
            mock_pubkey.return_value = object()

            mock_value = MagicMock()
            mock_value.decimals = 7
            mock_response = MagicMock()
            mock_response.value = mock_value
            mock_rpc_client.get_token_supply.return_value = mock_response

            mint = "ConcurrentMint"

            # Launch multiple concurrent fetches
            results = await asyncio.gather(
                *[cache.get_or_fetch(mint, mock_rpc_client) for _ in range(5)]
            )

            # All results should be the same
            assert all(r == 7 for r in results)
            # Value should be cached
            assert cache.get(mint) == 7
