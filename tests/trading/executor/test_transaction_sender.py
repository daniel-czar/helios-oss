# tests/trading/executor/test_transaction_sender.py
"""Unit tests for TransactionSender.

Migrated from tests/trading/test_executor.py and test_executor_mutation_killers.py
to align with the new modular executor package structure.
"""

import base64
import itertools
import pytest
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
import httpx
from solana.rpc.core import RPCException


class MockConfig:
    """Mock configuration for testing."""

    def __init__(self):
        self.JUPITER_SLIPPAGE_ERROR_CODES = {6001, 6017, 6004}
        self.JUPITER_PERMANENT_PROGRAM_ERRORS = {6014, 6008}


class MockRpcPool:
    """Mock RPC client pool for testing."""

    def __init__(self, clients: list, endpoints: list):
        self._clients = clients
        self._endpoints = endpoints
        self._idx = 0
        self._override = None

    @property
    def current(self):
        if self._override is not None:
            return self._override
        return self._clients[self._idx]

    @property
    def current_endpoint(self):
        return self._endpoints[self._idx]

    @property
    def current_endpoint_label(self):
        return self._endpoints[self._idx]

    def cycle(self):
        self._idx = (self._idx + 1) % len(self._clients)

    def set_override(self, client):
        self._override = client

    def clear_override(self):
        self._override = None

    def get_client_at_index(self, idx: int):
        return self._clients[idx]

    def get_endpoint_at_index(self, idx: int):
        return self._endpoints[idx]

    def switch_to_index(self, idx: int):
        self._idx = idx

    def __len__(self):
        return len(self._clients)


class TestTransactionSender:
    """Tests for TransactionSender component."""

    @pytest.fixture
    def config(self):
        """Create mock config."""
        return MockConfig()

    @pytest.fixture
    def mock_wallet(self):
        """Create mock wallet."""
        from solders.keypair import Keypair

        return Keypair()

    @pytest.fixture
    def mock_rpc_client(self):
        """Create mock RPC client."""
        client = MagicMock()
        client.send_raw_transaction = AsyncMock()
        client.get_signature_statuses = AsyncMock()
        client.get_transaction = AsyncMock()
        return client

    @pytest.fixture
    def rpc_pool(self, mock_rpc_client):
        """Create RPC pool with single client."""
        return MockRpcPool(clients=[mock_rpc_client], endpoints=["http://rpc1"])

    @pytest.fixture
    def mock_jito(self):
        """Create mock Jito adapter."""
        jito = MagicMock()
        jito.is_available.return_value = False
        jito.is_configured = False
        jito.record_fallback = MagicMock()
        return jito

    @pytest.fixture
    def mock_error_decoder(self):
        """Create mock error decoder."""
        decoder = MagicMock()
        decoder.decode = AsyncMock(return_value=(None, ""))
        return decoder

    @pytest.fixture
    def metrics(self):
        """Create mock metrics."""
        m = MagicMock()
        m.increment_executor_errors = AsyncMock()
        return m

    @pytest.fixture
    def sender(
        self, config, mock_wallet, rpc_pool, mock_jito, mock_error_decoder, metrics
    ):
        """Create TransactionSender instance."""
        from helios.trading.executor.transaction_sender import TransactionSender

        return TransactionSender(
            config, mock_wallet, rpc_pool, mock_jito, mock_error_decoder, metrics
        )

    # --- Basic send flow tests ---

    @pytest.mark.asyncio
    async def test_send_via_rpc_success(self, sender, mock_rpc_client):
        """Transaction is sent via RPC and returns signature."""
        # Create a valid base64-encoded transaction
        tx_bytes = b"valid_transaction_bytes_here_1234567890"
        tx_b64 = base64.b64encode(tx_bytes).decode()

        mock_rpc_client.send_raw_transaction.return_value = MagicMock(
            value="tx_sig_123"
        )

        with patch(
            "helios.trading.executor.transaction_sender.VersionedTransaction"
        ) as mock_vt:
            mock_tx = MagicMock()
            mock_tx.message = MagicMock()
            mock_vt.from_bytes.return_value = mock_tx
            mock_vt.return_value = MagicMock(__bytes__=lambda self: b"signed_tx")

            result = await sender._send_via_rpc(tx_b64)

        assert result == "tx_sig_123"
        mock_rpc_client.send_raw_transaction.assert_called_once()

    @pytest.mark.asyncio
    async def test_send_cycles_rpc_on_failure(
        self, sender, config, mock_wallet, mock_jito, mock_error_decoder, metrics
    ):
        """RPC failures cause cycling to next endpoint."""
        from helios.trading.executor.transaction_sender import (
            TransactionSender,
        )

        client1 = MagicMock()
        client1.send_raw_transaction = AsyncMock(
            side_effect=RPCException("Connection failed")
        )

        client2 = MagicMock()
        client2.send_raw_transaction = AsyncMock(
            return_value=MagicMock(value="tx_sig_456")
        )

        pool = MockRpcPool(
            clients=[client1, client2], endpoints=["http://rpc1", "http://rpc2"]
        )

        sender = TransactionSender(
            config, mock_wallet, pool, mock_jito, mock_error_decoder, metrics
        )

        tx_bytes = b"test_tx"
        tx_b64 = base64.b64encode(tx_bytes).decode()

        with patch(
            "helios.trading.executor.transaction_sender.VersionedTransaction"
        ) as mock_vt:
            mock_tx = MagicMock()
            mock_tx.message = MagicMock()
            mock_vt.from_bytes.return_value = mock_tx
            mock_vt.return_value = MagicMock(__bytes__=lambda self: b"signed")

            result = await sender._send_via_rpc(tx_b64)

        assert result == "tx_sig_456"
        assert pool._idx == 1  # Cycled to second client

    @pytest.mark.asyncio
    async def test_send_raises_after_all_rpcs_fail(
        self, sender, config, mock_wallet, mock_jito, mock_error_decoder, metrics
    ):
        """TransactionFailedError raised when all RPCs fail."""
        from helios.trading.executor.transaction_sender import (
            TransactionSender,
            TransactionFailedError,
        )

        client1 = MagicMock()
        client1.send_raw_transaction = AsyncMock(side_effect=RPCException("Failed"))

        client2 = MagicMock()
        client2.send_raw_transaction = AsyncMock(
            side_effect=httpx.RequestError("Network")
        )

        pool = MockRpcPool(
            clients=[client1, client2], endpoints=["http://rpc1", "http://rpc2"]
        )

        sender = TransactionSender(
            config, mock_wallet, pool, mock_jito, mock_error_decoder, metrics
        )

        tx_bytes = b"test_tx"
        tx_b64 = base64.b64encode(tx_bytes).decode()

        with patch(
            "helios.trading.executor.transaction_sender.VersionedTransaction"
        ) as mock_vt:
            mock_tx = MagicMock()
            mock_tx.message = MagicMock()
            mock_vt.from_bytes.return_value = mock_tx
            mock_vt.return_value = MagicMock(__bytes__=lambda self: b"signed")

            with pytest.raises(TransactionFailedError, match="all RPC endpoints"):
                await sender._send_via_rpc(tx_b64)

    # --- Confirmation tests ---

    @pytest.mark.asyncio
    async def test_confirmation_success_finalized(self, sender, mock_rpc_client):
        """Transaction is confirmed when status shows finalized."""

        status = MagicMock()
        status.err = None
        status.confirmation_status = MagicMock(name="finalized")
        status.confirmations = None
        status.slot = 12345

        mock_rpc_client.get_signature_statuses.return_value = MagicMock(value=[status])

        tx_response = MagicMock()
        tx_response.value = MagicMock(slot=12345, block_time=1699999999)
        tx_response.value.meta = MagicMock(fee=5000)
        mock_rpc_client.get_transaction.return_value = tx_response

        result = await sender._confirm_transaction("tx_sig_abc")

        assert result[0] == "tx_sig_abc"
        assert result[1] == 12345
        assert result[2] == 1699999999
        assert result[3] == 5000

    @pytest.mark.asyncio
    async def test_confirmation_success_confirmed_with_count(
        self, sender, mock_rpc_client
    ):
        """Transaction is confirmed when confirmations >= 1."""
        status = MagicMock()
        status.err = None
        status.confirmation_status = MagicMock(name="confirmed")
        status.confirmations = 5
        status.slot = 12346

        mock_rpc_client.get_signature_statuses.return_value = MagicMock(value=[status])

        tx_response = MagicMock()
        tx_response.value = MagicMock(slot=12346, block_time=1700000000)
        tx_response.value.meta = MagicMock(fee=6000)
        mock_rpc_client.get_transaction.return_value = tx_response

        result = await sender._confirm_transaction("tx_sig_def")

        assert result[0] == "tx_sig_def"
        assert result[1] == 12346

    @pytest.mark.asyncio
    async def test_confirmation_null_confirmations_means_finalized(
        self, sender, mock_rpc_client
    ):
        """confirmations=None with slot means finalized.

        Kills mutant: incorrect finalized detection.
        """
        status = MagicMock()
        status.err = None
        status.confirmation_status = None
        status.confirmations = None
        status.slot = 12347

        mock_rpc_client.get_signature_statuses.return_value = MagicMock(value=[status])

        tx_response = MagicMock()
        tx_response.value = MagicMock(slot=12347, block_time=None)
        tx_response.value.meta = None
        mock_rpc_client.get_transaction.return_value = tx_response
        sender._probe_raw_fee_across_rpcs = AsyncMock(return_value=None)

        result = await sender._confirm_transaction("tx_sig_ghi")

        assert result[0] == "tx_sig_ghi"
        assert result[1] == 12347

    @pytest.mark.asyncio
    async def test_confirmation_backfills_block_time_from_slot_when_missing(
        self, sender, mock_rpc_client
    ):
        """Missing transaction block_time is backfilled from get_block_time(slot)."""
        status = MagicMock()
        status.err = None
        status.confirmation_status = MagicMock(name="finalized")
        status.confirmations = None
        status.slot = 12349

        mock_rpc_client.get_signature_statuses.return_value = MagicMock(value=[status])

        tx_response = MagicMock()
        tx_response.value = MagicMock(slot=12349, block_time=None)
        tx_response.value.meta = MagicMock(fee=7000)
        mock_rpc_client.get_transaction.return_value = tx_response
        mock_rpc_client.get_block_time = AsyncMock(
            return_value=MagicMock(value=1700001111)
        )

        result = await sender._confirm_transaction("tx_sig_block_time")

        assert result[0] == "tx_sig_block_time"
        assert result[1] == 12349
        assert result[2] == 1700001111
        assert result[3] == 7000
        mock_rpc_client.get_block_time.assert_awaited_once_with(12349)

    @pytest.mark.asyncio
    async def test_confirmation_retries_transaction_lookup_when_initial_value_missing(
        self, sender, mock_rpc_client
    ):
        """A missing first get_transaction result is retried via RPC probing before fee falls back."""
        status = MagicMock()
        status.err = None
        status.confirmation_status = MagicMock(name="finalized")
        status.confirmations = None
        status.slot = 12350

        mock_rpc_client.get_signature_statuses.return_value = MagicMock(value=[status])

        missing_response = MagicMock(value=None)
        tx_value = MagicMock(slot=12350, block_time=1700002222)
        tx_value.meta = MagicMock(fee=5000)
        complete_response = MagicMock(value=tx_value)
        mock_rpc_client.get_transaction.side_effect = [
            missing_response,
            complete_response,
        ]

        result = await sender._confirm_transaction("tx_sig_retry_details")

        assert result[0] == "tx_sig_retry_details"
        assert result[1] == 12350
        assert result[2] == 1700002222
        assert result[3] == 5000
        assert mock_rpc_client.get_transaction.await_count == 2

    @pytest.mark.asyncio
    async def test_confirmation_retries_when_initial_fee_metadata_missing(
        self, sender, mock_rpc_client
    ):
        """A missing first fee is retried via RPC probing before persisting a zero fallback."""
        status = MagicMock()
        status.err = None
        status.confirmation_status = MagicMock(name="finalized")
        status.confirmations = None
        status.slot = 12351

        mock_rpc_client.get_signature_statuses.return_value = MagicMock(value=[status])

        incomplete_value = MagicMock(slot=12351, block_time=1700003333)
        incomplete_value.meta = None
        complete_value = MagicMock(slot=12351, block_time=1700003333)
        complete_value.meta = MagicMock(fee=5000)
        mock_rpc_client.get_transaction.side_effect = [
            MagicMock(value=incomplete_value),
            MagicMock(value=complete_value),
        ]

        result = await sender._confirm_transaction("tx_sig_retry_fee")

        assert result[0] == "tx_sig_retry_fee"
        assert result[1] == 12351
        assert result[2] == 1700003333
        assert result[3] == 5000
        assert mock_rpc_client.get_transaction.await_count == 2

    @pytest.mark.asyncio
    async def test_confirmation_backfills_fee_via_raw_rpc_when_meta_missing(
        self, sender, mock_rpc_client
    ):
        """Raw JSON-RPC fee lookup fills the gap when solders metadata omits meta.fee."""
        status = MagicMock()
        status.err = None
        status.confirmation_status = MagicMock(name="finalized")
        status.confirmations = None
        status.slot = 12352

        mock_rpc_client.get_signature_statuses.return_value = MagicMock(value=[status])

        incomplete_value = MagicMock(slot=12352, block_time=1700004444)
        incomplete_value.meta = None
        mock_rpc_client.get_transaction.return_value = MagicMock(value=incomplete_value)
        sender._probe_raw_fee_across_rpcs = AsyncMock(return_value=5000)

        result = await sender._confirm_transaction("tx_sig_raw_fee")

        assert result[0] == "tx_sig_raw_fee"
        assert result[1] == 12352
        assert result[2] == 1700004444
        assert result[3] == 5000
        sender._probe_raw_fee_across_rpcs.assert_awaited_once_with(
            "tx_sig_raw_fee",
            attempts=10,
            retry_delay_seconds=1.0,
        )

    # --- Timeout tests ---

    @pytest.mark.asyncio
    async def test_confirmation_timeout_after_90_seconds(self, sender, mock_rpc_client):
        """Transaction times out after 90 seconds.

        Kills mutant: changing >= to > in timeout check.
        """
        from helios.trading.executor.transaction_sender import TransactionFailedError

        # Status never shows confirmed
        mock_rpc_client.get_signature_statuses.return_value = MagicMock(value=[None])

        with patch("helios.trading.executor.transaction_sender.time.time") as mock_time:
            # Start at 0, then jump to exactly 90 seconds
            mock_time.side_effect = [0, 90, 90]

            with patch(
                "helios.trading.executor.transaction_sender.asyncio.sleep",
                new_callable=AsyncMock,
            ):
                with pytest.raises(TransactionFailedError, match="timed out"):
                    await sender._confirm_transaction("tx_sig_timeout")

    @pytest.mark.asyncio
    async def test_confirmation_at_89_seconds_continues(self, sender, mock_rpc_client):
        """Transaction confirmation continues at 89.999 seconds.

        Kills mutant: off-by-one in timeout check.
        """
        status = MagicMock()
        status.err = None
        status.confirmation_status = MagicMock(name="finalized")
        status.confirmations = None
        status.slot = 12348

        # First check returns None, second returns confirmed
        mock_rpc_client.get_signature_statuses.side_effect = [
            MagicMock(value=[None]),
            MagicMock(value=[status]),
        ]

        tx_response = MagicMock()
        tx_response.value = MagicMock(slot=12348, block_time=None)
        tx_response.value.meta = None
        mock_rpc_client.get_transaction.return_value = tx_response
        sender._probe_raw_fee_across_rpcs = AsyncMock(return_value=None)

        with patch("helios.trading.executor.transaction_sender.time.time") as mock_time:
            # First check at 0s, second at 89.999s (still under timeout)
            mock_time.side_effect = [0, 1, 89.999, 89.999]

            with patch(
                "helios.trading.executor.transaction_sender.asyncio.sleep",
                new_callable=AsyncMock,
            ):
                result = await sender._confirm_transaction("tx_sig_ok")

        assert result[0] == "tx_sig_ok"

    # --- Secondary probe tests ---

    @pytest.mark.asyncio
    async def test_secondary_probe_triggers_after_20_seconds(
        self, sender, config, mock_wallet, mock_jito, mock_error_decoder, metrics
    ):
        """Secondary RPC probe triggers after 20 seconds, not at exactly 20.

        Kills mutant: changing > 20 to >= 20.
        """
        from helios.trading.executor.transaction_sender import TransactionSender

        primary = MagicMock()
        primary.get_signature_statuses = AsyncMock(return_value=MagicMock(value=[None]))
        primary.get_transaction = AsyncMock(return_value=MagicMock(value=None))

        secondary = MagicMock()
        secondary.get_transaction = AsyncMock(
            return_value=MagicMock(value=MagicMock(slot=777, block_time=999, meta=None))
        )

        pool = MockRpcPool(
            clients=[primary, secondary], endpoints=["primary", "secondary"]
        )

        sender = TransactionSender(
            config, mock_wallet, pool, mock_jito, mock_error_decoder, metrics
        )
        sender._probe_raw_fee_across_rpcs = AsyncMock(return_value=None)

        # Test at > 20 seconds - should probe secondary
        with patch("helios.trading.executor.transaction_sender.time.time") as mock_time:
            mock_time.side_effect = [0, 20.001, 20.001, 20.001]

            with patch(
                "helios.trading.executor.transaction_sender.asyncio.sleep",
                new_callable=AsyncMock,
            ):
                result = await sender._confirm_transaction("tx_sig_probe")

        assert result[0] == "tx_sig_probe"
        assert result[1] == 777
        secondary.get_transaction.assert_called()

    # --- Error handling tests ---

    @pytest.mark.asyncio
    async def test_slippage_error_raises_slippage_onchain_error(
        self, sender, mock_rpc_client, mock_error_decoder, metrics
    ):
        """Slippage error codes raise SlippageOnchainError."""
        from helios.trading.executor.types import SlippageOnchainError

        status = MagicMock()
        status.err = "InstructionErrorCustom(6001)"
        status.confirmation_status = None
        status.confirmations = None
        status.slot = None

        mock_rpc_client.get_signature_statuses.return_value = MagicMock(value=[status])
        mock_error_decoder.decode.return_value = (6001, "SlippageToleranceExceeded")

        with pytest.raises(SlippageOnchainError) as exc_info:
            await sender._check_status("tx_sig_slip")

        assert exc_info.value.code == 6001
        metrics.increment_executor_errors.assert_called_with("slippage_error_6001")

    @pytest.mark.asyncio
    async def test_slippage_error_metric_failure_preserves_slippage_onchain_error(
        self, sender, mock_rpc_client, mock_error_decoder, metrics
    ):
        """Metrics failure must not replace SlippageOnchainError."""
        from helios.trading.executor.types import SlippageOnchainError

        status = MagicMock()
        status.err = "InstructionErrorCustom(6001)"
        status.confirmation_status = None
        status.confirmations = None
        status.slot = None

        mock_rpc_client.get_signature_statuses.return_value = MagicMock(value=[status])
        mock_error_decoder.decode.return_value = (6001, "SlippageToleranceExceeded")
        metrics.increment_executor_errors.side_effect = RuntimeError("metric down")

        with pytest.raises(SlippageOnchainError, match="On-chain slippage error 6001"):
            await sender._check_status("tx_sig_slip_metric")

        metrics.increment_executor_errors.assert_called_with("slippage_error_6001")

    @pytest.mark.asyncio
    async def test_pumpswap_6004_raises_slippage_onchain_error(
        self, sender, mock_rpc_client, mock_error_decoder, metrics
    ):
        """PumpSwap ExceededSlippage is retryable slippage, not a permanent failure."""
        from helios.trading.executor.types import SlippageOnchainError

        status = MagicMock()
        status.err = "InstructionErrorCustom(6004)"
        status.confirmation_status = None
        status.confirmations = None
        status.slot = None

        mock_rpc_client.get_signature_statuses.return_value = MagicMock(value=[status])
        mock_error_decoder.decode.return_value = (6004, "ExceededSlippage")

        with pytest.raises(SlippageOnchainError) as exc_info:
            await sender._check_status("tx_sig_pumpswap_slip")

        assert exc_info.value.code == 6004
        metrics.increment_executor_errors.assert_called_with("slippage_error_6004")

    @pytest.mark.asyncio
    async def test_pumpswap_6004_log_fallback_raises_slippage_onchain_error(
        self, sender, mock_rpc_client, metrics
    ):
        """Log fallback should still classify PumpSwap ExceededSlippage as retryable."""
        from helios.trading.executor.error_decoder import ProgramErrorDecoder
        from helios.trading.executor.types import SlippageOnchainError

        sender._error_decoder = ProgramErrorDecoder()

        status = MagicMock()
        status.err = "some unknown error text"
        status.confirmation_status = None
        status.confirmations = None
        status.slot = None

        mock_rpc_client.get_signature_statuses.return_value = MagicMock(value=[status])
        tx_meta = MagicMock()
        tx_meta.meta.log_messages = [
            "Program invoked",
            "Program log: Error Code: ExceededSlippage",
            "Program failed",
        ]
        mock_rpc_client.get_transaction.return_value = MagicMock(value=tx_meta)

        with pytest.raises(SlippageOnchainError) as exc_info:
            await sender._check_status("tx_sig_pumpswap_slip_logs")

        assert exc_info.value.code == 6004
        metrics.increment_executor_errors.assert_called_with("slippage_error_6004")

    @pytest.mark.asyncio
    async def test_permanent_error_raises_permanent_program_error(
        self, sender, mock_rpc_client, mock_error_decoder, metrics
    ):
        """Permanent error codes raise PermanentProgramError."""
        from helios.trading.executor.types import PermanentProgramError

        status = MagicMock()
        status.err = "InstructionErrorCustom(6014)"
        status.confirmation_status = None
        status.confirmations = None
        status.slot = None

        mock_rpc_client.get_signature_statuses.return_value = MagicMock(value=[status])
        mock_error_decoder.decode.return_value = (6014, "PermanentError")

        with pytest.raises(PermanentProgramError) as exc_info:
            await sender._check_status("tx_sig_perm")

        assert exc_info.value.code == 6014
        metrics.increment_executor_errors.assert_called_with(
            "program_error_permanent_6014"
        )

    @pytest.mark.asyncio
    async def test_permanent_error_metric_failure_preserves_permanent_program_error(
        self, sender, mock_rpc_client, mock_error_decoder, metrics
    ):
        """Metrics failure must not replace PermanentProgramError."""
        from helios.trading.executor.types import PermanentProgramError

        status = MagicMock()
        status.err = "InstructionErrorCustom(6014)"
        status.confirmation_status = None
        status.confirmations = None
        status.slot = None

        mock_rpc_client.get_signature_statuses.return_value = MagicMock(value=[status])
        mock_error_decoder.decode.return_value = (6014, "PermanentError")
        metrics.increment_executor_errors.side_effect = RuntimeError("metric down")

        with pytest.raises(PermanentProgramError, match="Permanent program error 6014"):
            await sender._check_status("tx_sig_perm_metric")

        metrics.increment_executor_errors.assert_called_with(
            "program_error_permanent_6014"
        )

    @pytest.mark.asyncio
    async def test_unknown_error_raises_transaction_failed(
        self, sender, mock_rpc_client, mock_error_decoder
    ):
        """Unknown error codes raise TransactionFailedError."""
        from helios.trading.executor.types import TransactionFailedError

        status = MagicMock()
        status.err = "Some unknown error"
        status.confirmation_status = None
        status.confirmations = None
        status.slot = None

        mock_rpc_client.get_signature_statuses.return_value = MagicMock(value=[status])
        mock_error_decoder.decode.return_value = (None, "Some unknown error")

        with pytest.raises(TransactionFailedError, match="failed on-chain"):
            await sender._check_status("tx_sig_unk")

    # --- RPC cycling during confirmation ---

    @pytest.mark.asyncio
    async def test_rpc_cycles_on_confirmation_failure(
        self, sender, config, mock_wallet, mock_jito, mock_error_decoder, metrics
    ):
        """RPC failures during confirmation cause cycling."""
        from helios.trading.executor.transaction_sender import TransactionSender

        client1 = MagicMock()
        client1.get_signature_statuses = AsyncMock(side_effect=RPCException("Failed"))
        client1.get_transaction = AsyncMock(return_value=MagicMock(value=None))

        status = MagicMock()
        status.err = None
        status.confirmation_status = MagicMock(name="finalized")
        status.confirmations = None
        status.slot = 12345

        client2 = MagicMock()
        client2.get_signature_statuses = AsyncMock(
            return_value=MagicMock(value=[status])
        )
        client2.get_transaction = AsyncMock(
            return_value=MagicMock(
                value=MagicMock(slot=12345, block_time=None, meta=None)
            )
        )

        pool = MockRpcPool(clients=[client1, client2], endpoints=["rpc1", "rpc2"])

        sender = TransactionSender(
            config, mock_wallet, pool, mock_jito, mock_error_decoder, metrics
        )

        with patch("helios.trading.executor.transaction_sender.time.time") as mock_time:
            # Allow unlimited calls to time.time while still simulating progress.
            mock_time.side_effect = itertools.chain([0, 1, 2, 3], itertools.repeat(3))

            with patch(
                "helios.trading.executor.transaction_sender.asyncio.sleep",
                new_callable=AsyncMock,
            ):
                result = await sender._confirm_transaction("tx_sig_cycle")

        assert result[0] == "tx_sig_cycle"
        # First client should have been queried and failed, second should succeed.
        client1.get_signature_statuses.assert_awaited()
        client2.get_signature_statuses.assert_awaited()
        # Pool should now be pointing at client2
        assert sender._rpc_pool.current is client2

    @pytest.mark.asyncio
    async def test_confirmation_warning_logger_failure_still_cycles_rpc(
        self, config, mock_wallet, mock_jito, mock_error_decoder, metrics
    ):
        """Logger failures must not override confirmation-time RPC cycling."""
        from helios.trading.executor.transaction_sender import TransactionSender

        client1 = MagicMock()
        client1.get_signature_statuses = AsyncMock(side_effect=RPCException("Failed"))
        client1.get_transaction = AsyncMock(return_value=MagicMock(value=None))

        status = MagicMock()
        status.err = None
        status.confirmation_status = MagicMock(name="finalized")
        status.confirmations = None
        status.slot = 12345

        client2 = MagicMock()
        client2.get_signature_statuses = AsyncMock(
            return_value=MagicMock(value=[status])
        )
        client2.get_transaction = AsyncMock(
            return_value=MagicMock(
                value=MagicMock(slot=12345, block_time=None, meta=None)
            )
        )

        pool = MockRpcPool(clients=[client1, client2], endpoints=["rpc1", "rpc2"])

        sender = TransactionSender(
            config, mock_wallet, pool, mock_jito, mock_error_decoder, metrics
        )
        sender._logger = MagicMock()
        sender._logger.warning.side_effect = RuntimeError("logger broken")
        sender._probe_raw_fee_across_rpcs = AsyncMock(return_value=None)

        with patch("helios.trading.executor.transaction_sender.time.time") as mock_time:
            mock_time.side_effect = itertools.chain([0, 1, 2, 3], itertools.repeat(3))

            with patch(
                "helios.trading.executor.transaction_sender.asyncio.sleep",
                new_callable=AsyncMock,
            ):
                result = await sender._confirm_transaction("tx_sig_cycle")

        assert result[0] == "tx_sig_cycle"
        assert sender._rpc_pool.current is client2

    # --- Versioned transaction handling ---

    @pytest.mark.asyncio
    async def test_versioned_transaction_signing_type_error_fallback(
        self, sender, mock_rpc_client, mock_wallet
    ):
        """Handles TypeError during versioned transaction signing."""
        tx_bytes = b"test_tx_data"
        tx_b64 = base64.b64encode(tx_bytes).decode()

        mock_rpc_client.send_raw_transaction.return_value = MagicMock(
            value="tx_sig_789"
        )

        with patch(
            "helios.trading.executor.transaction_sender.VersionedTransaction"
        ) as mock_vt:
            mock_tx = MagicMock()
            mock_tx.message = MagicMock()
            mock_vt.from_bytes.return_value = mock_tx

            # First call raises TypeError, simulating old wallet interface
            call_count = [0]

            def side_effect(*args, **kwargs):
                call_count[0] += 1
                if call_count[0] == 1:
                    raise TypeError("Expected signature")
                return MagicMock(__bytes__=lambda self: b"signed")

            mock_vt.side_effect = side_effect

            result = await sender._send_via_rpc(tx_b64)

        assert result == "tx_sig_789"

    # --- Fee extraction tests ---

    def test_extract_fee_from_meta_attribute(self, sender):
        """Extracts fee from meta.fee attribute."""
        tx_value = MagicMock()
        tx_value.meta = MagicMock(fee=7500)

        fee = sender._extract_fee(tx_value)
        assert fee == 7500

    def test_extract_fee_from_meta_dict(self, sender):
        """Extracts fee from meta dict-style access."""
        tx_value = MagicMock()
        # Provide a meta object that behaves like the JSON-RPC dict-style response
        meta = MagicMock()
        meta.fee = None  # Attribute missing; should fall back to .get()
        meta.get = MagicMock(return_value=8000)
        tx_value.meta = meta

        fee = sender._extract_fee(tx_value)
        assert fee == 8000

    def test_extract_fee_returns_none_when_no_meta(self, sender):
        """Returns None when meta is None."""
        tx_value = MagicMock()
        tx_value.meta = None

        fee = sender._extract_fee(tx_value)
        assert fee is None

    # --- is_confirmed boundary tests ---

    def test_is_confirmed_finalized_status(self, sender):
        """Status 'finalized' is confirmed."""
        status = MagicMock()
        status.confirmation_status = MagicMock(name="finalized")
        status.confirmations = None
        status.slot = 12345

        assert sender._is_confirmed(status) is True

    def test_is_confirmed_confirmed_status(self, sender):
        """Status 'confirmed' is confirmed."""
        status = MagicMock()
        status.confirmation_status = MagicMock(name="confirmed")
        status.confirmations = None
        status.slot = 12345

        assert sender._is_confirmed(status) is True

    def test_is_confirmed_with_confirmations_count(self, sender):
        """Status with confirmations >= 1 is confirmed."""
        status = MagicMock()
        status.confirmation_status = None
        status.confirmations = 1
        status.slot = 12345

        assert sender._is_confirmed(status) is True

    def test_is_confirmed_with_zero_confirmations_not_confirmed(self, sender):
        """Status with confirmations == 0 is not confirmed (unless other criteria)."""
        status = MagicMock()
        status.confirmation_status = None
        status.confirmations = 0
        status.slot = 12345

        # 0 confirmations but has slot - this is the null confirmations case
        # Actually, confirmations=0 is different from confirmations=None
        # With confirmations=0 and no confirmation_status, it's not confirmed
        result = sender._is_confirmed(status)
        # The logic is: is_confirmed_via_count = isinstance(confirmations, int) and confirmations >= 1
        # confirmations=0 does not satisfy >= 1, so this path is False
        # is_finalized_via_null = confirmations is None and slot is not None
        # confirmations=0 is not None, so this is False
        assert result is False

    def test_is_confirmed_null_confirmations_with_slot_is_finalized(self, sender):
        """Null confirmations with slot means finalized."""
        status = MagicMock()
        status.confirmation_status = None
        status.confirmations = None
        status.slot = 12345

        assert sender._is_confirmed(status) is True

    # --- Wallet property test ---

    def test_wallet_property_returns_wallet(self, sender, mock_wallet):
        """wallet property returns the wallet."""
        assert sender.wallet is mock_wallet

    # --- _probe_all_rpcs tests ---

    @pytest.mark.asyncio
    async def test_probe_all_rpcs_finds_finalized_tx(
        self, config, mock_wallet, mock_jito, mock_error_decoder, metrics
    ):
        """_probe_all_rpcs finds transaction in secondary RPC."""
        from helios.trading.executor.transaction_sender import TransactionSender

        primary = MagicMock()
        primary.get_transaction = AsyncMock(return_value=MagicMock(value=None))

        secondary = MagicMock()
        tx_value = MagicMock(slot=123, block_time=456)
        tx_value.meta = MagicMock(fee=789)
        secondary.get_transaction = AsyncMock(return_value=MagicMock(value=tx_value))

        pool = MockRpcPool(
            clients=[primary, secondary],
            endpoints=["http://primary", "http://secondary"],
        )

        sender = TransactionSender(
            config, mock_wallet, pool, mock_jito, mock_error_decoder, metrics
        )

        result = await sender._probe_all_rpcs("tx_sig_probe")

        assert result is not None
        assert result[0] == "tx_sig_probe"
        assert result[1] == 123
        assert result[2] == 456
        assert result[3] == 789
        # Should have switched to secondary index
        assert pool._idx == 1

    @pytest.mark.asyncio
    async def test_probe_all_rpcs_backfills_block_time_from_slot(
        self, config, mock_wallet, mock_jito, mock_error_decoder, metrics
    ):
        """Fallback probing also backfills block_time when get_transaction omits it."""
        from helios.trading.executor.transaction_sender import TransactionSender

        primary = MagicMock()
        primary.get_transaction = AsyncMock(return_value=MagicMock(value=None))

        secondary = MagicMock()
        tx_value = MagicMock(slot=321, block_time=None)
        tx_value.meta = MagicMock(fee=654)
        secondary.get_transaction = AsyncMock(return_value=MagicMock(value=tx_value))
        secondary.get_block_time = AsyncMock(return_value=MagicMock(value=987))

        pool = MockRpcPool(
            clients=[primary, secondary],
            endpoints=["http://primary", "http://secondary"],
        )

        sender = TransactionSender(
            config, mock_wallet, pool, mock_jito, mock_error_decoder, metrics
        )

        result = await sender._probe_all_rpcs("tx_sig_probe_block_time")

        assert result is not None
        assert result[0] == "tx_sig_probe_block_time"
        assert result[1] == 321
        assert result[2] == 987
        assert result[3] == 654
        secondary.get_block_time.assert_awaited_once_with(321)
        assert pool._idx == 1

    @pytest.mark.asyncio
    async def test_probe_all_rpcs_info_logger_failure_still_returns_result(
        self, config, mock_wallet, mock_jito, mock_error_decoder, metrics
    ):
        """Logger failures must not override successful fallback probe results."""
        from helios.trading.executor.transaction_sender import TransactionSender

        primary = MagicMock()
        primary.get_transaction = AsyncMock(return_value=MagicMock(value=None))

        secondary = MagicMock()
        tx_value = MagicMock(slot=123, block_time=456)
        tx_value.meta = MagicMock(fee=789)
        secondary.get_transaction = AsyncMock(return_value=MagicMock(value=tx_value))

        pool = MockRpcPool(
            clients=[primary, secondary],
            endpoints=["http://primary", "http://secondary"],
        )

        sender = TransactionSender(
            config, mock_wallet, pool, mock_jito, mock_error_decoder, metrics
        )
        sender._logger = MagicMock()
        sender._logger.info.side_effect = RuntimeError("logger broken")

        result = await sender._probe_all_rpcs("tx_sig_probe")

        assert result is not None
        assert result[0] == "tx_sig_probe"
        assert result[1] == 123
        assert result[2] == 456
        assert result[3] == 789
        assert pool._idx == 1

    @pytest.mark.asyncio
    async def test_probe_all_rpcs_returns_none_if_not_found(
        self, config, mock_wallet, mock_jito, mock_error_decoder, metrics
    ):
        """_probe_all_rpcs returns None if transaction not found in any RPC."""
        from helios.trading.executor.transaction_sender import TransactionSender

        client1 = MagicMock()
        client1.get_transaction = AsyncMock(return_value=MagicMock(value=None))

        client2 = MagicMock()
        client2.get_transaction = AsyncMock(return_value=MagicMock(value=None))

        pool = MockRpcPool(
            clients=[client1, client2], endpoints=["http://rpc1", "http://rpc2"]
        )

        sender = TransactionSender(
            config, mock_wallet, pool, mock_jito, mock_error_decoder, metrics
        )

        result = await sender._probe_all_rpcs("tx_sig_missing")

        assert result is None

    @pytest.mark.asyncio
    async def test_probe_all_rpcs_handles_rpc_errors(
        self, config, mock_wallet, mock_jito, mock_error_decoder, metrics
    ):
        """_probe_all_rpcs continues probing if some RPCs throw errors."""
        from helios.trading.executor.transaction_sender import TransactionSender

        client1 = MagicMock()
        client1.get_transaction = AsyncMock(side_effect=Exception("RPC error"))

        tx_value = MagicMock(slot=999, block_time=888)
        tx_value.meta = None
        client2 = MagicMock()
        client2.get_transaction = AsyncMock(return_value=MagicMock(value=tx_value))

        pool = MockRpcPool(
            clients=[client1, client2], endpoints=["http://rpc1", "http://rpc2"]
        )

        sender = TransactionSender(
            config, mock_wallet, pool, mock_jito, mock_error_decoder, metrics
        )

        result = await sender._probe_all_rpcs("tx_sig_retry")

        assert result is not None
        assert result[0] == "tx_sig_retry"
        assert result[1] == 999
        assert pool._idx == 1  # Switched to working RPC

    # --- _try_jito_send tests ---

    @pytest.mark.asyncio
    async def test_try_jito_send_returns_disabled_when_not_configured(
        self, sender, mock_jito
    ):
        """_try_jito_send returns ('disabled', None) when Jito is not configured."""
        mock_jito.is_available.return_value = False
        mock_jito.is_configured = False

        tx_sig, reason = await sender._try_jito_send("tx_b64", None, None, 0)

        assert tx_sig is None
        assert reason == "disabled"

    @pytest.mark.asyncio
    async def test_try_jito_send_returns_disabled_when_no_trade_value(
        self, sender, mock_jito
    ):
        """_try_jito_send returns ('disabled', None) when trade_value_usd is None."""
        mock_jito.is_available.return_value = True
        mock_jito.is_configured = True

        tx_sig, reason = await sender._try_jito_send("tx_b64", None, None, 0)

        assert tx_sig is None
        assert reason == "disabled"

    @pytest.mark.asyncio
    async def test_try_jito_send_returns_circuit_open_when_unavailable(
        self, sender, mock_jito
    ):
        """_try_jito_send returns ('circuit_open', None) when Jito circuit is open."""
        mock_jito.is_available.return_value = False
        mock_jito.is_configured = True

        tx_sig, reason = await sender._try_jito_send("tx_b64", Decimal("100"), None, 0)

        assert tx_sig is None
        assert reason == "circuit_open"

    @pytest.mark.asyncio
    async def test_try_jito_send_success(self, sender, mock_jito):
        """_try_jito_send returns signature on success."""
        mock_jito.is_available.return_value = True
        mock_jito.is_configured = True
        mock_jito.get_effective_sol_price = AsyncMock(return_value=Decimal("200"))
        mock_jito.send = AsyncMock(return_value=("jito_tx_sig", 1000))

        tx_sig, reason = await sender._try_jito_send("tx_b64", Decimal("100"), None, 0)

        assert tx_sig == "jito_tx_sig"
        assert reason is None
        mock_jito.send.assert_called_once()

    @pytest.mark.asyncio
    async def test_try_jito_send_circuit_open_error_fallback(self, sender, mock_jito):
        """_try_jito_send returns circuit_open on JitoCircuitOpenError."""
        from helios.trading.executor.jito_adapter import JitoCircuitOpenError

        mock_jito.is_available.return_value = True
        mock_jito.is_configured = True
        mock_jito.get_effective_sol_price = AsyncMock(return_value=Decimal("200"))
        mock_jito.send = AsyncMock(side_effect=JitoCircuitOpenError("Circuit open"))

        tx_sig, reason = await sender._try_jito_send("tx_b64", Decimal("100"), None, 0)

        assert tx_sig is None
        assert reason == "circuit_open"

    @pytest.mark.asyncio
    async def test_try_jito_send_logger_failure_still_returns_circuit_open(
        self, sender, mock_jito
    ):
        """Logger failures must not override Jito-to-RPC fallback."""
        from helios.trading.executor.jito_adapter import JitoCircuitOpenError

        mock_jito.is_available.return_value = True
        mock_jito.is_configured = True
        mock_jito.get_effective_sol_price = AsyncMock(return_value=Decimal("200"))
        mock_jito.send = AsyncMock(side_effect=JitoCircuitOpenError("Circuit open"))
        sender._logger = MagicMock()
        sender._logger.warning.side_effect = RuntimeError("logger broken")

        tx_sig, reason = await sender._try_jito_send("tx_b64", Decimal("100"), None, 0)

        assert tx_sig is None
        assert reason == "circuit_open"

    @pytest.mark.asyncio
    async def test_try_jito_send_too_large_error_fallback(self, sender, mock_jito):
        """_try_jito_send returns too_large on TransactionTooLargeError."""
        from helios.trading.executor.jito_adapter import TransactionTooLargeError

        mock_jito.is_available.return_value = True
        mock_jito.is_configured = True
        mock_jito.get_effective_sol_price = AsyncMock(return_value=Decimal("200"))
        mock_jito.send = AsyncMock(side_effect=TransactionTooLargeError("Too large"))

        tx_sig, reason = await sender._try_jito_send("tx_b64", Decimal("100"), None, 0)

        assert tx_sig is None
        assert reason == "too_large"

    @pytest.mark.asyncio
    async def test_try_jito_send_sender_error_fallback(self, sender, mock_jito):
        """_try_jito_send returns sender_error on SenderError."""
        from helios.trading.executor.jito_adapter import SenderError

        mock_jito.is_available.return_value = True
        mock_jito.is_configured = True
        mock_jito.get_effective_sol_price = AsyncMock(return_value=Decimal("200"))
        mock_jito.send = AsyncMock(side_effect=SenderError("Send failed"))

        tx_sig, reason = await sender._try_jito_send("tx_b64", Decimal("100"), None, 0)

        assert tx_sig is None
        assert reason == "sender_error"

    @pytest.mark.asyncio
    async def test_try_jito_send_unexpected_error_fallback(self, sender, mock_jito):
        """_try_jito_send returns sender_error on unexpected errors."""
        mock_jito.is_available.return_value = True
        mock_jito.is_configured = True
        mock_jito.get_effective_sol_price = AsyncMock(return_value=Decimal("200"))
        mock_jito.send = AsyncMock(side_effect=RuntimeError("Unexpected"))

        tx_sig, reason = await sender._try_jito_send("tx_b64", Decimal("100"), None, 0)

        assert tx_sig is None
        assert reason == "sender_error"

    @pytest.mark.asyncio
    async def test_try_jito_send_uses_provided_sol_price(self, sender, mock_jito):
        """_try_jito_send uses provided SOL price instead of fetching."""
        mock_jito.is_available.return_value = True
        mock_jito.is_configured = True
        mock_jito.send = AsyncMock(return_value=("jito_sig", 500))

        tx_sig, reason = await sender._try_jito_send(
            "tx_b64",
            Decimal("100"),
            150.0,
            0,  # Provide SOL price
        )

        assert tx_sig == "jito_sig"
        # Should use Decimal("150.0") as sol_price_usd
        call_kwargs = mock_jito.send.call_args.kwargs
        assert call_kwargs["sol_price_usd"] == Decimal("150.0")

    @pytest.mark.asyncio
    async def test_try_jito_send_accepts_decimal_sol_price(self, sender, mock_jito):
        """Direct SOL routes may pass Decimal SOL/USD prices through unchanged."""
        mock_jito.is_available.return_value = True
        mock_jito.is_configured = True
        mock_jito.send = AsyncMock(return_value=("jito_sig", 500))

        tx_sig, reason = await sender._try_jito_send(
            "tx_b64",
            Decimal("100"),
            Decimal("151.25"),
            0,
        )

        assert tx_sig == "jito_sig"
        assert reason is None
        call_kwargs = mock_jito.send.call_args.kwargs
        assert call_kwargs["sol_price_usd"] == Decimal("151.25")

    # --- send_and_confirm integration tests ---

    @pytest.mark.asyncio
    async def test_send_and_confirm_uses_jito_when_available(
        self, config, mock_wallet, mock_error_decoder, metrics, mock_rpc_client
    ):
        """send_and_confirm uses Jito when available."""
        from helios.trading.executor.transaction_sender import TransactionSender

        mock_jito = MagicMock()
        mock_jito.is_available.return_value = True
        mock_jito.is_configured = True
        mock_jito.get_effective_sol_price = AsyncMock(return_value=Decimal("200"))
        mock_jito.send = AsyncMock(return_value=("jito_tx_sig", 1000))
        mock_jito.record_fallback = MagicMock()

        pool = MockRpcPool(clients=[mock_rpc_client], endpoints=["http://rpc1"])

        sender = TransactionSender(
            config, mock_wallet, pool, mock_jito, mock_error_decoder, metrics
        )

        # Mock confirmation
        status = MagicMock()
        status.err = None
        status.confirmation_status = MagicMock(name="finalized")
        status.confirmations = None
        status.slot = 12345

        mock_rpc_client.get_signature_statuses.return_value = MagicMock(value=[status])
        tx_value = MagicMock(slot=12345, block_time=999)
        tx_value.meta = MagicMock(fee=5000)
        mock_rpc_client.get_transaction.return_value = MagicMock(value=tx_value)

        result = await sender.send_and_confirm("tx_b64", trade_value_usd=Decimal("100"))

        assert result[0] == "jito_tx_sig"
        mock_jito.send.assert_called_once()
        # record_fallback should not be called on success
        mock_jito.record_fallback.assert_not_called()

    @pytest.mark.asyncio
    async def test_send_and_confirm_falls_back_to_rpc(
        self, config, mock_wallet, mock_error_decoder, metrics, mock_rpc_client
    ):
        """send_and_confirm falls back to RPC when Jito fails."""
        from helios.trading.executor.transaction_sender import TransactionSender

        mock_jito = MagicMock()
        mock_jito.is_available.return_value = False
        mock_jito.is_configured = True
        mock_jito.record_fallback = MagicMock()

        pool = MockRpcPool(clients=[mock_rpc_client], endpoints=["http://rpc1"])

        sender = TransactionSender(
            config, mock_wallet, pool, mock_jito, mock_error_decoder, metrics
        )

        # Mock RPC send
        mock_rpc_client.send_raw_transaction.return_value = MagicMock(
            value="rpc_tx_sig"
        )

        # Mock confirmation
        status = MagicMock()
        status.err = None
        status.confirmation_status = MagicMock(name="finalized")
        status.confirmations = None
        status.slot = 12346

        mock_rpc_client.get_signature_statuses.return_value = MagicMock(value=[status])
        tx_value = MagicMock(slot=12346, block_time=1000)
        tx_value.meta = MagicMock(fee=6000)
        mock_rpc_client.get_transaction.return_value = MagicMock(value=tx_value)

        with patch(
            "helios.trading.executor.transaction_sender.VersionedTransaction"
        ) as mock_vt:
            mock_tx = MagicMock()
            mock_tx.message = MagicMock()
            mock_vt.from_bytes.return_value = mock_tx
            mock_vt.return_value = MagicMock(__bytes__=lambda self: b"signed")

            tx_bytes = b"dummy_tx"
            tx_b64 = base64.b64encode(tx_bytes).decode()
            result = await sender.send_and_confirm(
                tx_b64, trade_value_usd=Decimal("100")
            )

        assert result[0] == "rpc_tx_sig"
        mock_jito.record_fallback.assert_called_with("circuit_open")

    @pytest.mark.asyncio
    async def test_send_and_confirm_invokes_tx_sig_hook_before_confirmation(
        self, config, mock_wallet, mock_error_decoder, metrics, mock_rpc_client
    ):
        """The tx signature hook runs as soon as the send returns a durable signature."""
        from helios.trading.executor.transaction_sender import TransactionSender

        mock_jito = MagicMock()
        mock_jito.is_available.return_value = False
        mock_jito.is_configured = True
        mock_jito.record_fallback = MagicMock()

        pool = MockRpcPool(clients=[mock_rpc_client], endpoints=["http://rpc1"])

        sender = TransactionSender(
            config, mock_wallet, pool, mock_jito, mock_error_decoder, metrics
        )

        mock_rpc_client.send_raw_transaction.return_value = MagicMock(
            value="rpc_tx_sig_hook"
        )

        status = MagicMock()
        status.err = None
        status.confirmation_status = MagicMock(name="finalized")
        status.confirmations = None
        status.slot = 12347
        mock_rpc_client.get_signature_statuses.return_value = MagicMock(value=[status])
        tx_value = MagicMock(slot=12347, block_time=1001)
        tx_value.meta = MagicMock(fee=6001)
        mock_rpc_client.get_transaction.return_value = MagicMock(value=tx_value)

        tx_sig_hook = AsyncMock(return_value=None)

        with patch(
            "helios.trading.executor.transaction_sender.VersionedTransaction"
        ) as mock_vt:
            mock_tx = MagicMock()
            mock_tx.message = MagicMock()
            mock_vt.from_bytes.return_value = mock_tx
            mock_vt.return_value = MagicMock(__bytes__=lambda self: b"signed")

            tx_bytes = b"dummy_tx"
            tx_b64 = base64.b64encode(tx_bytes).decode()
            result = await sender.send_and_confirm(
                tx_b64,
                trade_value_usd=Decimal("100"),
                tx_sig_hook=tx_sig_hook,
            )

        assert result[0] == "rpc_tx_sig_hook"
        tx_sig_hook.assert_awaited_once_with("rpc_tx_sig_hook")

    @pytest.mark.asyncio
    async def test_send_via_rpc_warning_logger_failure_still_cycles_to_next_endpoint(
        self, config, mock_wallet, mock_jito, mock_error_decoder, metrics
    ):
        """Logger failures must not override RPC cycling after send failure."""
        from helios.trading.executor.transaction_sender import TransactionSender

        client1 = MagicMock()
        client1.send_raw_transaction = AsyncMock(
            side_effect=RPCException("Connection failed")
        )

        client2 = MagicMock()
        client2.send_raw_transaction = AsyncMock(
            return_value=MagicMock(value="tx_sig_456")
        )

        pool = MockRpcPool(
            clients=[client1, client2], endpoints=["http://rpc1", "http://rpc2"]
        )

        sender = TransactionSender(
            config, mock_wallet, pool, mock_jito, mock_error_decoder, metrics
        )
        sender._logger = MagicMock()
        sender._logger.warning.side_effect = RuntimeError("logger broken")

        tx_bytes = b"test_tx"
        tx_b64 = base64.b64encode(tx_bytes).decode()

        with patch(
            "helios.trading.executor.transaction_sender.VersionedTransaction"
        ) as mock_vt:
            mock_tx = MagicMock()
            mock_tx.message = MagicMock()
            mock_vt.from_bytes.return_value = mock_tx
            mock_vt.return_value = MagicMock(__bytes__=lambda self: b"signed")

            result = await sender._send_via_rpc(tx_b64)

        assert result == "tx_sig_456"
        assert pool._idx == 1

    # --- _fetch_details tests ---

    @pytest.mark.asyncio
    async def test_fetch_details_returns_slot_on_get_transaction_failure(
        self, sender, mock_rpc_client
    ):
        """_fetch_details returns slot from status when get_transaction fails."""
        status = MagicMock()
        status.confirmation_status = MagicMock(name="finalized")
        status.confirmations = None
        status.slot = 99999

        mock_rpc_client.get_transaction.side_effect = Exception("RPC error")
        sender._probe_raw_fee_across_rpcs = AsyncMock(return_value=None)

        result = await sender._fetch_details("tx_sig_fallback", status)

        assert result[0] == "tx_sig_fallback"
        assert result[1] == 99999
        assert result[2] is None
        assert result[3] is None

    @pytest.mark.asyncio
    async def test_fetch_details_debug_logger_failure_still_returns_slot_fallback(
        self, sender, mock_rpc_client
    ):
        """Logger failures must not override confirmed-slot fallback details."""
        status = MagicMock()
        status.confirmation_status = MagicMock(name="finalized")
        status.confirmations = None
        status.slot = 99999

        mock_rpc_client.get_transaction.side_effect = Exception("RPC error")
        sender._logger = MagicMock()
        sender._logger.info.side_effect = RuntimeError("logger info broken")
        sender._logger.debug.side_effect = RuntimeError("logger debug broken")
        sender._probe_raw_fee_across_rpcs = AsyncMock(return_value=None)

        result = await sender._fetch_details("tx_sig_fallback", status)

        assert result[0] == "tx_sig_fallback"
        assert result[1] == 99999
        assert result[2] is None
        assert result[3] is None

    @pytest.mark.asyncio
    async def test_fetch_details_backfills_raw_fee_on_get_transaction_failure(
        self, sender, mock_rpc_client
    ):
        """_fetch_details still backfills fee when it only has the confirmed slot."""
        status = MagicMock()
        status.confirmation_status = MagicMock(name="finalized")
        status.confirmations = None
        status.slot = 99999

        mock_rpc_client.get_transaction.side_effect = Exception("RPC error")
        sender._probe_raw_fee_across_rpcs = AsyncMock(return_value=5000)

        result = await sender._fetch_details("tx_sig_fallback_fee", status)

        assert result[0] == "tx_sig_fallback_fee"
        assert result[1] == 99999
        assert result[2] is None
        assert result[3] == 5000
        sender._probe_raw_fee_across_rpcs.assert_awaited_once_with(
            "tx_sig_fallback_fee",
            attempts=10,
            retry_delay_seconds=1.0,
        )

    @pytest.mark.asyncio
    async def test_probe_raw_fee_retries_until_fee_available(
        self, config, mock_wallet, mock_jito, mock_error_decoder, metrics
    ):
        """Raw fee probing retries briefly to ride out post-confirmation lag."""
        from helios.trading.executor.transaction_sender import TransactionSender

        pool = MockRpcPool(clients=[MagicMock()], endpoints=["http://rpc1"])
        sender = TransactionSender(
            config, mock_wallet, pool, mock_jito, mock_error_decoder, metrics
        )
        sender._fetch_fee_via_raw_rpc = AsyncMock(side_effect=[None, None, 5000])

        with patch(
            "helios.trading.executor.transaction_sender.asyncio.sleep",
            new_callable=AsyncMock,
        ) as mock_sleep:
            result = await sender._probe_raw_fee_across_rpcs(
                "tx_sig_retry_fee",
                attempts=3,
                retry_delay_seconds=1.0,
            )

        assert result == 5000
        assert sender._fetch_fee_via_raw_rpc.await_count == 3
        assert mock_sleep.await_count == 2

    # --- _handle_error config edge cases ---

    @pytest.mark.asyncio
    async def test_handle_error_with_invalid_config_codes(
        self, config, mock_wallet, mock_jito, mock_error_decoder, metrics
    ):
        """_handle_error handles invalid config error codes gracefully."""
        from helios.trading.executor.transaction_sender import TransactionSender
        from helios.trading.executor.types import SlippageOnchainError

        # Set invalid config values
        config.JUPITER_SLIPPAGE_ERROR_CODES = "not_a_set"  # Invalid

        pool = MockRpcPool(clients=[MagicMock()], endpoints=["http://rpc1"])
        sender = TransactionSender(
            config, mock_wallet, pool, mock_jito, mock_error_decoder, metrics
        )

        mock_error_decoder.decode.return_value = (6001, "SlippageToleranceExceeded")

        # Should use default codes, which now include PumpSwap 6004 as retryable slippage.
        with pytest.raises(SlippageOnchainError):
            await sender._handle_error("tx_sig", "some error")
