# tests/trading/executor/test_rpc_pool.py
"""Unit tests for RpcClientPool."""

import pytest
from unittest.mock import MagicMock, AsyncMock, patch


class MockConfig:
    """Mock configuration for testing."""

    def __init__(
        self,
        endpoints: list[str],
        *,
        read_max_rounds: int = 3,
        read_retry_delay_seconds: float = 3.0,
    ):
        self.SOLANA_RPC_ENDPOINTS = endpoints
        self.TRADING_RPC_READ_MAX_ROUNDS = read_max_rounds
        self.TRADING_RPC_READ_RETRY_DELAY_SECONDS = read_retry_delay_seconds


class TestRpcClientPool:
    """Tests for RpcClientPool component."""

    @pytest.fixture
    def mock_async_client(self):
        """Create a mock AsyncClient."""
        client = MagicMock()
        client.close = AsyncMock()
        return client

    @patch("solana.rpc.async_api.AsyncClient")
    def test_pool_creates_clients_from_config(self, mock_client_class):
        """Constructor creates clients from config endpoints."""
        from helios.trading.executor.rpc_pool import RpcClientPool

        mock_client_class.return_value = MagicMock()
        config = MockConfig(endpoints=["http://rpc1", "http://rpc2", "http://rpc3"])

        pool = RpcClientPool(config)

        assert len(pool) == 3
        assert mock_client_class.call_count == 3
        mock_client_class.assert_any_call("http://rpc1")
        mock_client_class.assert_any_call("http://rpc2")
        mock_client_class.assert_any_call("http://rpc3")

    @patch("solana.rpc.async_api.AsyncClient")
    def test_current_returns_first_client_initially(self, mock_client_class):
        """current property returns first client initially."""
        from helios.trading.executor.rpc_pool import RpcClientPool

        clients = [MagicMock(name=f"client_{i}") for i in range(3)]
        mock_client_class.side_effect = clients
        config = MockConfig(endpoints=["http://a", "http://b", "http://c"])

        pool = RpcClientPool(config)

        assert pool.current is clients[0]

    @patch("solana.rpc.async_api.AsyncClient")
    def test_current_endpoint_returns_first_endpoint_initially(self, mock_client_class):
        """current_endpoint property returns first endpoint initially."""
        from helios.trading.executor.rpc_pool import RpcClientPool

        mock_client_class.return_value = MagicMock()
        config = MockConfig(endpoints=["http://a", "http://b"])

        pool = RpcClientPool(config)

        assert pool.current_endpoint == "http://a"

    @patch("solana.rpc.async_api.AsyncClient")
    def test_cycle_rotates_to_next_endpoint(self, mock_client_class):
        """cycle() rotates to the next endpoint."""
        from helios.trading.executor.rpc_pool import RpcClientPool

        clients = [MagicMock(name=f"client_{i}") for i in range(3)]
        mock_client_class.side_effect = clients
        config = MockConfig(endpoints=["http://a", "http://b", "http://c"])

        pool = RpcClientPool(config)
        assert pool.current_endpoint == "http://a"

        pool.cycle()
        assert pool.current_endpoint == "http://b"
        assert pool.current is clients[1]

        pool.cycle()
        assert pool.current_endpoint == "http://c"
        assert pool.current is clients[2]

    @patch("solana.rpc.async_api.AsyncClient")
    def test_cycle_wraps_around(self, mock_client_class):
        """cycle() wraps around to first endpoint."""
        from helios.trading.executor.rpc_pool import RpcClientPool

        clients = [MagicMock(name=f"client_{i}") for i in range(2)]
        mock_client_class.side_effect = clients
        config = MockConfig(endpoints=["http://a", "http://b"])

        pool = RpcClientPool(config)
        pool.cycle()  # Now at http://b
        pool.cycle()  # Should wrap to http://a

        assert pool.current_endpoint == "http://a"
        assert pool.current is clients[0]

    @patch("solana.rpc.async_api.AsyncClient")
    def test_cycle_logger_failure_still_rotates_endpoint(self, mock_client_class):
        """Logger failures must not override endpoint cycling."""
        from helios.trading.executor.rpc_pool import RpcClientPool

        clients = [MagicMock(name=f"client_{i}") for i in range(2)]
        mock_client_class.side_effect = clients
        config = MockConfig(endpoints=["http://a", "http://b"])

        pool = RpcClientPool(config)
        pool._logger = MagicMock()
        pool._logger.warning.side_effect = RuntimeError("logger broken")

        pool.cycle()

        assert pool.current_endpoint == "http://b"
        assert pool.current is clients[1]

    @patch("solana.rpc.async_api.AsyncClient")
    def test_set_override_returns_override_client(self, mock_client_class):
        """set_override() causes current to return the override client."""
        from helios.trading.executor.rpc_pool import RpcClientPool

        clients = [MagicMock(name=f"client_{i}") for i in range(2)]
        mock_client_class.side_effect = clients
        config = MockConfig(endpoints=["http://a", "http://b"])

        pool = RpcClientPool(config)
        mock_override = MagicMock(name="override_client")
        pool.set_override(mock_override)

        assert pool.current is mock_override

    @patch("solana.rpc.async_api.AsyncClient")
    def test_clear_override_returns_to_pool(self, mock_client_class):
        """clear_override() returns to pooled client."""
        from helios.trading.executor.rpc_pool import RpcClientPool

        clients = [MagicMock(name=f"client_{i}") for i in range(2)]
        mock_client_class.side_effect = clients
        config = MockConfig(endpoints=["http://a", "http://b"])

        pool = RpcClientPool(config)
        mock_override = MagicMock(name="override_client")
        pool.set_override(mock_override)
        pool.clear_override()

        assert pool.current is clients[0]

    @pytest.mark.asyncio
    @patch("solana.rpc.async_api.AsyncClient")
    async def test_close_all_closes_all_clients(self, mock_client_class):
        """close_all() closes all client connections."""
        from helios.trading.executor.rpc_pool import RpcClientPool

        clients = [MagicMock() for _ in range(2)]
        for c in clients:
            c.close = AsyncMock()
        mock_client_class.side_effect = clients
        config = MockConfig(endpoints=["http://a", "http://b"])

        pool = RpcClientPool(config)
        await pool.close_all()

        for c in clients:
            c.close.assert_called_once()

    # --- Public accessor methods (Fix #2) ---

    @patch("solana.rpc.async_api.AsyncClient")
    def test_get_client_at_index_returns_correct_client(self, mock_client_class):
        """get_client_at_index() returns client at specified index."""
        from helios.trading.executor.rpc_pool import RpcClientPool

        clients = [MagicMock(name=f"client_{i}") for i in range(3)]
        mock_client_class.side_effect = clients
        config = MockConfig(endpoints=["http://a", "http://b", "http://c"])

        pool = RpcClientPool(config)

        assert pool.get_client_at_index(0) is clients[0]
        assert pool.get_client_at_index(1) is clients[1]
        assert pool.get_client_at_index(2) is clients[2]

    @patch("solana.rpc.async_api.AsyncClient")
    def test_get_endpoint_at_index_returns_correct_endpoint(self, mock_client_class):
        """get_endpoint_at_index() returns endpoint URL at specified index."""
        from helios.trading.executor.rpc_pool import RpcClientPool

        mock_client_class.return_value = MagicMock()
        config = MockConfig(endpoints=["http://first", "http://second", "http://third"])

        pool = RpcClientPool(config)

        assert pool.get_endpoint_at_index(0) == "http://first"
        assert pool.get_endpoint_at_index(1) == "http://second"
        assert pool.get_endpoint_at_index(2) == "http://third"

    @patch("solana.rpc.async_api.AsyncClient")
    def test_switch_to_index_changes_current(self, mock_client_class):
        """switch_to_index() changes the current client index."""
        from helios.trading.executor.rpc_pool import RpcClientPool

        clients = [MagicMock(name=f"client_{i}") for i in range(3)]
        mock_client_class.side_effect = clients
        config = MockConfig(endpoints=["http://a", "http://b", "http://c"])

        pool = RpcClientPool(config)
        assert pool.current is clients[0]

        pool.switch_to_index(2)
        assert pool.current is clients[2]
        assert pool.current_endpoint == "http://c"

        pool.switch_to_index(1)
        assert pool.current is clients[1]
        assert pool.current_endpoint == "http://b"

    @patch("solana.rpc.async_api.AsyncClient")
    def test_switch_to_index_ignores_invalid_index(self, mock_client_class):
        """switch_to_index() ignores invalid indices."""
        from helios.trading.executor.rpc_pool import RpcClientPool

        clients = [MagicMock(name=f"client_{i}") for i in range(2)]
        mock_client_class.side_effect = clients
        config = MockConfig(endpoints=["http://a", "http://b"])

        pool = RpcClientPool(config)
        pool.switch_to_index(1)  # Valid
        assert pool.current is clients[1]

        pool.switch_to_index(99)  # Invalid - should be ignored
        assert pool.current is clients[1]  # Unchanged

        pool.switch_to_index(-1)  # Invalid - should be ignored
        assert pool.current is clients[1]  # Unchanged

    @patch("solana.rpc.async_api.AsyncClient")
    def test_len_returns_pool_size(self, mock_client_class):
        """__len__() returns the number of clients in the pool."""
        from helios.trading.executor.rpc_pool import RpcClientPool

        mock_client_class.return_value = MagicMock()
        config = MockConfig(endpoints=["http://a", "http://b", "http://c", "http://d"])

        pool = RpcClientPool(config)

        assert len(pool) == 4

    @patch("solana.rpc.async_api.AsyncClient")
    def test_override_does_not_affect_cycling(self, mock_client_class):
        """Override client does not affect the internal cycling index."""
        from helios.trading.executor.rpc_pool import RpcClientPool

        clients = [MagicMock(name=f"client_{i}") for i in range(3)]
        mock_client_class.side_effect = clients
        config = MockConfig(endpoints=["http://a", "http://b", "http://c"])

        pool = RpcClientPool(config)
        override = MagicMock(name="override")
        pool.set_override(override)

        # Current should be override
        assert pool.current is override

        # But cycling should still work internally
        pool.cycle()
        # Current endpoint should have advanced even with override
        assert pool.current_endpoint == "http://b"

        # After clearing override, should be at new position
        pool.clear_override()
        assert pool.current is clients[1]

    @pytest.mark.asyncio
    @patch("solana.rpc.async_api.AsyncClient")
    async def test_read_with_failover_falls_back_immediately_without_sleep(
        self, mock_client_class
    ):
        """A single endpoint failure should fall through to the next RPC immediately."""
        from helios.trading.executor.rpc_pool import RpcClientPool

        clients = [MagicMock(name="client_0"), MagicMock(name="client_1")]
        mock_client_class.side_effect = clients
        config = MockConfig(
            endpoints=["http://a", "http://b"],
            read_max_rounds=3,
            read_retry_delay_seconds=3.0,
        )
        pool = RpcClientPool(config)

        async def _reader(client):
            if client is clients[0]:
                raise RuntimeError("rpc down")
            return "ok"

        with patch(
            "helios.trading.executor.rpc_pool.asyncio.sleep", new=AsyncMock()
        ) as sleep_mock:
            result = await pool.read_with_failover(
                _reader,
                operation_name="test read",
            )

        assert result == "ok"
        assert pool.current is clients[1]
        sleep_mock.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("solana.rpc.async_api.AsyncClient")
    async def test_read_with_failover_retries_after_full_sweep(self, mock_client_class):
        """A retry delay is used only after every configured endpoint failed."""
        from helios.trading.executor.rpc_pool import RpcClientPool

        clients = [MagicMock(name="client_0"), MagicMock(name="client_1")]
        mock_client_class.side_effect = clients
        config = MockConfig(
            endpoints=["http://a", "http://b"],
            read_max_rounds=3,
            read_retry_delay_seconds=2.5,
        )
        pool = RpcClientPool(config)
        call_counter = 0

        async def _reader(client):
            nonlocal call_counter
            call_counter += 1
            if call_counter <= 2:
                raise RuntimeError("rpc down")
            return client

        with patch(
            "helios.trading.executor.rpc_pool.asyncio.sleep", new=AsyncMock()
        ) as sleep_mock:
            result = await pool.read_with_failover(
                _reader,
                operation_name="test read",
            )

        assert result is clients[0]
        assert pool.current is clients[0]
        sleep_mock.assert_awaited_once_with(2.5)

    @pytest.mark.asyncio
    @patch("solana.rpc.async_api.AsyncClient")
    async def test_read_with_failover_raises_when_all_rounds_fail(
        self, mock_client_class
    ):
        """Exhausting all endpoints across all rounds raises a typed error."""
        from helios.trading.executor.rpc_pool import (
            RpcClientPool,
            RpcReadUnavailableError,
        )

        clients = [MagicMock(name="client_0"), MagicMock(name="client_1")]
        mock_client_class.side_effect = clients
        config = MockConfig(
            endpoints=["http://a", "http://b"],
            read_max_rounds=2,
            read_retry_delay_seconds=0.0,
        )
        pool = RpcClientPool(config)

        async def _reader(_client):
            raise TimeoutError("still down")

        with pytest.raises(
            RpcReadUnavailableError,
            match="test read unavailable after RPC failover",
        ):
            await pool.read_with_failover(
                _reader,
                operation_name="test read",
            )
