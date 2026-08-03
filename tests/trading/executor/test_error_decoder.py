# tests/trading/executor/test_error_decoder.py
"""Unit tests for ProgramErrorDecoder."""

import pytest
from unittest.mock import MagicMock, AsyncMock


class TestProgramErrorDecoder:
    """Tests for ProgramErrorDecoder component."""

    @pytest.fixture
    def decoder(self):
        """Create a decoder instance."""
        from helios.trading.executor.error_decoder import ProgramErrorDecoder

        return ProgramErrorDecoder()

    @pytest.fixture
    def mock_rpc_client(self):
        """Create a mock RPC client."""
        client = MagicMock()
        client.get_transaction = AsyncMock(return_value=MagicMock(value=None))
        return client

    # --- Pattern 0: InstructionErrorCustom format ---

    @pytest.mark.asyncio
    async def test_decode_instruction_error_custom_6001(self, decoder, mock_rpc_client):
        """Decodes InstructionErrorCustom(6001) format."""
        status_err = "InstructionError(2, InstructionErrorCustom(6001))"

        code, text = await decoder.decode("txsig123", status_err, mock_rpc_client)

        assert code == 6001
        assert "InstructionErrorCustom(6001)" in text

    @pytest.mark.asyncio
    async def test_decode_instruction_error_custom_6017(self, decoder, mock_rpc_client):
        """Decodes InstructionErrorCustom(6017) format."""
        status_err = "InstructionError(3, InstructionErrorCustom(6017))"

        code, text = await decoder.decode("txsig123", status_err, mock_rpc_client)

        assert code == 6017

    # --- Pattern 1: Hex format ---

    @pytest.mark.asyncio
    async def test_decode_hex_format_6001(self, decoder, mock_rpc_client):
        """Decodes hex format 0x1771 (6001)."""
        status_err = "Program failed: error 0x1771"

        code, text = await decoder.decode("txsig123", status_err, mock_rpc_client)

        assert code == 6001

    @pytest.mark.asyncio
    async def test_decode_hex_format_6017(self, decoder, mock_rpc_client):
        """Decodes hex format 0x1781 (6017)."""
        status_err = "Program failed: error 0x1781"

        code, text = await decoder.decode("txsig123", status_err, mock_rpc_client)

        assert code == 6017

    @pytest.mark.asyncio
    async def test_decode_hex_format_6004(self, decoder, mock_rpc_client):
        """Decodes hex format 0x1774 (6004)."""
        status_err = "Program failed: error 0x1774"

        code, text = await decoder.decode("txsig123", status_err, mock_rpc_client)

        assert code == 6004

    # --- Pattern 2: "error:" prefix ---

    @pytest.mark.asyncio
    async def test_decode_error_colon_format(self, decoder, mock_rpc_client):
        """Decodes 'error: 6001' format."""
        status_err = "Failed - custom program error: 6001"

        code, text = await decoder.decode("txsig123", status_err, mock_rpc_client)

        assert code == 6001

    @pytest.mark.asyncio
    async def test_decode_error_space_format(self, decoder, mock_rpc_client):
        """Decodes 'error 6017' format."""
        status_err = "Transaction error 6017 occurred"

        code, text = await decoder.decode("txsig123", status_err, mock_rpc_client)

        assert code == 6017

    # --- Pattern 3: Standalone known codes ---

    @pytest.mark.asyncio
    async def test_decode_standalone_6001(self, decoder, mock_rpc_client):
        """Decodes standalone 6001 in text."""
        status_err = "Some failure 6001 happened"

        code, text = await decoder.decode("txsig123", status_err, mock_rpc_client)

        assert code == 6001

    @pytest.mark.asyncio
    async def test_decode_standalone_6008(self, decoder, mock_rpc_client):
        """Decodes standalone 6008 in text."""
        status_err = "Program error code 6008"

        code, text = await decoder.decode("txsig123", status_err, mock_rpc_client)

        assert code == 6008

    @pytest.mark.asyncio
    async def test_decode_standalone_6004(self, decoder, mock_rpc_client):
        """Decodes standalone 6004 in text."""
        status_err = "Program error code 6004"

        code, text = await decoder.decode("txsig123", status_err, mock_rpc_client)

        assert code == 6004

    @pytest.mark.asyncio
    async def test_decode_standalone_6014(self, decoder, mock_rpc_client):
        """Decodes standalone 6014 in text."""
        status_err = "Error 6014 from program"

        code, text = await decoder.decode("txsig123", status_err, mock_rpc_client)

        assert code == 6014

    # --- Pattern 4: Custom() format ---

    @pytest.mark.asyncio
    async def test_decode_custom_parentheses_format(self, decoder, mock_rpc_client):
        """Decodes Custom(6001) format."""
        status_err = "InstructionError Custom(6001)"

        code, text = await decoder.decode("txsig123", status_err, mock_rpc_client)

        assert code == 6001

    # --- No pattern match ---

    @pytest.mark.asyncio
    async def test_decode_no_match_returns_none(self, decoder, mock_rpc_client):
        """Returns None when no pattern matches."""
        status_err = "Unknown error with no code"

        code, text = await decoder.decode("txsig123", status_err, mock_rpc_client)

        assert code is None
        assert text == status_err

    # --- Log message fallback ---

    @pytest.mark.asyncio
    async def test_decode_from_logs_slippage_string(self, decoder):
        """Decodes SlippageToleranceExceeded from logs."""

        mock_meta = MagicMock()
        mock_meta.meta.log_messages = [
            "Program invoked",
            "SlippageToleranceExceeded",
            "Program failed",
        ]
        mock_value = MagicMock(value=mock_meta)

        mock_rpc = MagicMock()
        mock_rpc.get_transaction = AsyncMock(return_value=mock_value)

        status_err = "Unknown error"
        code, text = await decoder.decode("txsig123", status_err, mock_rpc)

        assert code == 6001
        assert text == "SlippageToleranceExceeded"

    @pytest.mark.asyncio
    async def test_decode_from_logs_exact_out_amount(self, decoder):
        """Decodes ExactOutAmountNotMatched from logs."""
        mock_meta = MagicMock()
        mock_meta.meta.log_messages = [
            "Program invoked",
            "ExactOutAmountNotMatched",
        ]
        mock_value = MagicMock(value=mock_meta)

        mock_rpc = MagicMock()
        mock_rpc.get_transaction = AsyncMock(return_value=mock_value)

        status_err = "Unknown error"
        code, text = await decoder.decode("txsig123", status_err, mock_rpc)

        assert code == 6017
        assert text == "ExactOutAmountNotMatched"

    @pytest.mark.asyncio
    async def test_decode_from_logs_exceeded_slippage(self, decoder):
        """Decodes PumpSwap ExceededSlippage from logs."""
        mock_meta = MagicMock()
        mock_meta.meta.log_messages = [
            "Program invoked",
            "Program log: Error Code: ExceededSlippage",
            "Program failed",
        ]
        mock_value = MagicMock(value=mock_meta)

        mock_rpc = MagicMock()
        mock_rpc.get_transaction = AsyncMock(return_value=mock_value)

        status_err = "Unknown error"
        code, text = await decoder.decode("txsig123", status_err, mock_rpc)

        assert code == 6004
        assert text == "ExceededSlippage"

    # --- Internal _try_extract_code tests ---

    def test_try_extract_code_instruction_error_custom(self, decoder):
        """_try_extract_code handles InstructionErrorCustom."""
        code = decoder._try_extract_code("InstructionErrorCustom(6001)")
        assert code == 6001

    def test_try_extract_code_hex_known(self, decoder):
        """_try_extract_code handles hex format for known codes."""
        code = decoder._try_extract_code("error 0x1771")  # 6001 in hex
        assert code == 6001

    def test_try_extract_code_hex_unknown(self, decoder):
        """_try_extract_code returns None for unknown hex codes."""
        code = decoder._try_extract_code("error 0x1234")  # 4660, not known
        assert code is None

    def test_try_extract_code_custom_format(self, decoder):
        """_try_extract_code handles Custom() format."""
        # Use an unknown (but valid) Anchor custom code so we don't match the
        # earlier "standalone known code" pattern first.
        code = decoder._try_extract_code("Custom(7001)")
        assert code == 7001


class TestProgramErrorDecoderLogFallback:
    """Tests that specifically exercise the log-based fallback paths."""

    @pytest.mark.asyncio
    async def test_decode_from_logs_hex_known_code_returns_joined_logs(self):
        """Extracts known hex code from joined logs when status text has no code."""
        from helios.trading.executor.error_decoder import ProgramErrorDecoder

        decoder = ProgramErrorDecoder()

        mock_meta = MagicMock()
        mock_meta.meta.log_messages = [
            "Program log: custom program error: 0x1781",
            "Program failed",
        ]
        tx_response = MagicMock(value=mock_meta)

        mock_rpc = MagicMock()
        mock_rpc.get_transaction = AsyncMock(return_value=tx_response)

        code, text = await decoder.decode("txsig123", "No code in status", mock_rpc)

        assert code == 6017
        assert "0x1781" in text

    @pytest.mark.asyncio
    async def test_decode_from_logs_logMessages_field_is_supported(self):
        """Accepts `logMessages` in addition to `log_messages`."""
        from helios.trading.executor.error_decoder import ProgramErrorDecoder

        decoder = ProgramErrorDecoder()

        meta = MagicMock()
        meta_meta = MagicMock()
        meta_meta.log_messages = None
        meta_meta.logMessages = ["Program log: 6008"]
        meta.meta = meta_meta
        tx_response = MagicMock(value=meta)

        mock_rpc = MagicMock()
        mock_rpc.get_transaction = AsyncMock(return_value=tx_response)

        code, text = await decoder.decode("txsig123", "No code in status", mock_rpc)

        assert code == 6008
        assert "6008" in text

    @pytest.mark.asyncio
    async def test_decode_from_logs_rpc_error_returns_original_text(self, caplog):
        """Returns the original text when RPC access fails."""
        from helios.trading.executor.error_decoder import ProgramErrorDecoder

        decoder = ProgramErrorDecoder()

        mock_rpc = MagicMock()
        mock_rpc.get_transaction = AsyncMock(side_effect=RuntimeError("rpc down"))

        with caplog.at_level("DEBUG"):
            code, text = await decoder.decode("txsig123", "No code in status", mock_rpc)

        assert code is None
        assert text == "No code in status"
        assert "_decode_from_logs failed" in caplog.text

    @pytest.mark.asyncio
    async def test_decode_from_logs_debug_logger_failure_returns_original_text(self):
        """Debug logger failure should not replace the fallback decode result."""
        from helios.trading.executor.error_decoder import ProgramErrorDecoder

        decoder = ProgramErrorDecoder()
        decoder._logger = MagicMock(
            debug=MagicMock(side_effect=Exception("log failed"))
        )

        mock_rpc = MagicMock()
        mock_rpc.get_transaction = AsyncMock(side_effect=RuntimeError("rpc down"))

        code, text = await decoder.decode("txsig123", "No code in status", mock_rpc)

        assert code is None
        assert text == "No code in status"
