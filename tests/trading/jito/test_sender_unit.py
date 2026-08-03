"""
Unit tests for `helios.trading.jito.sender`.

Focuses on transaction manipulation helpers and Sender submission boundary behavior.
All network calls are mocked (no external HTTP).
"""

from __future__ import annotations

import base64
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from solders.address_lookup_table_account import AddressLookupTableAccount
from solders.keypair import Keypair
from solders.pubkey import Pubkey

from helios.trading.jito.constants import (
    ALT_HEADER_SIZE_BYTES,
    PUBKEY_SIZE_BYTES,
    TIP_ACCOUNTS,
)
from helios.trading.jito.sender import (
    HeliusSender,
    SenderError,
    TransactionTooLargeError,
)


@pytest.fixture
def sender() -> HeliusSender:
    """HeliusSender with dummy endpoints (HTTP mocked in tests)."""
    return HeliusSender(
        rpc_url="https://rpc.example.invalid",
        sender_endpoint="https://sender.example.invalid/fast",
        timeout_seconds=1.0,
    )


class _DummyResponse:
    def __init__(self, payload: dict[str, Any]):
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._payload


class _DummyAsyncClient:
    def __init__(self, *, post: Optional[AsyncMock] = None):
        self.post = post or AsyncMock()

    async def __aenter__(self) -> "_DummyAsyncClient":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None


class TestAltParsing:
    def test_parse_alt_addresses_parses_pubkeys_and_ignores_partial(
        self, sender: HeliusSender
    ):
        """Parses 32-byte pubkeys after the 56-byte header and ignores trailing partial bytes."""
        header = b"\x00" * ALT_HEADER_SIZE_BYTES
        pubkey1_bytes = b"\x01" * PUBKEY_SIZE_BYTES
        pubkey2_bytes = b"\x02" * PUBKEY_SIZE_BYTES
        raw = header + pubkey1_bytes + pubkey2_bytes + b"\x03" * 10  # partial ignored

        addresses = sender._parse_alt_addresses(raw)

        assert len(addresses) == 2
        assert addresses[0] == Pubkey.from_bytes(pubkey1_bytes)
        assert addresses[1] == Pubkey.from_bytes(pubkey2_bytes)

    def test_deserialize_transaction_uses_solders_from_bytes(
        self, sender: HeliusSender
    ):
        """Deserializes base64 by delegating to `VersionedTransaction.from_bytes`."""
        tx_bytes = b"\x01\x02\x03"
        tx_b64 = base64.b64encode(tx_bytes).decode()

        with patch(
            "helios.trading.jito.sender.VersionedTransaction.from_bytes",
            return_value="tx",
        ) as from_bytes:
            result = sender._deserialize_transaction(tx_b64)

        assert result == "tx"
        from_bytes.assert_called_once_with(tx_bytes)


class TestFetchAlts:
    @pytest.mark.asyncio
    async def test_fetch_alts_returns_empty_when_message_has_no_lookups(
        self, sender: HeliusSender
    ):
        """Returns [] when the transaction message has no address_table_lookups attribute."""
        tx = MagicMock()
        tx.message = object()

        result = await sender._fetch_alts(tx)

        assert result == []

    @pytest.mark.asyncio
    async def test_fetch_alts_skips_missing_alt_values(self, sender: HeliusSender):
        """Skips ALTs with missing RPC value and returns an empty list."""
        alt_key = Pubkey.from_string(TIP_ACCOUNTS[0])
        lookup = MagicMock()
        lookup.account_key = alt_key

        message = MagicMock()
        message.address_table_lookups = [lookup]
        tx = MagicMock()
        tx.message = message

        client = _DummyAsyncClient(
            post=AsyncMock(return_value=_DummyResponse({"result": {"value": None}}))
        )

        with patch("helios.trading.jito.sender.httpx.AsyncClient", return_value=client):
            result = await sender._fetch_alts(tx)

        assert result == []

    @pytest.mark.asyncio
    async def test_fetch_alts_logger_failure_still_skips_missing_values(
        self, sender: HeliusSender, monkeypatch: pytest.MonkeyPatch
    ):
        """Broken warning logging must not replace the missing-ALT fallback."""
        alt_key = Pubkey.from_string(TIP_ACCOUNTS[0])
        lookup = MagicMock()
        lookup.account_key = alt_key

        message = MagicMock()
        message.address_table_lookups = [lookup]
        tx = MagicMock()
        tx.message = message

        client = _DummyAsyncClient(
            post=AsyncMock(return_value=_DummyResponse({"result": {"value": None}}))
        )
        broken_logger = MagicMock()
        broken_logger.warning.side_effect = RuntimeError("logger down")
        monkeypatch.setattr("helios.trading.jito.sender.logger", broken_logger)

        with patch("helios.trading.jito.sender.httpx.AsyncClient", return_value=client):
            result = await sender._fetch_alts(tx)

        assert result == []

    @pytest.mark.asyncio
    async def test_fetch_alts_returns_empty_when_lookups_list_empty(
        self, sender: HeliusSender
    ):
        """Returns [] when address_table_lookups exists but is empty."""
        message = MagicMock()
        message.address_table_lookups = []
        tx = MagicMock()
        tx.message = message

        result = await sender._fetch_alts(tx)

        assert result == []

    @pytest.mark.asyncio
    async def test_fetch_alts_parses_alt_accounts_from_rpc(self, sender: HeliusSender):
        """Fetches ALT account info and parses pubkeys from raw ALT bytes."""
        alt_key = Pubkey.from_string(TIP_ACCOUNTS[0])
        lookup = MagicMock()
        lookup.account_key = alt_key

        message = MagicMock()
        message.address_table_lookups = [lookup]
        tx = MagicMock()
        tx.message = message

        header = b"\x00" * ALT_HEADER_SIZE_BYTES
        pubkey1_bytes = b"\x01" * PUBKEY_SIZE_BYTES
        pubkey2_bytes = b"\x02" * PUBKEY_SIZE_BYTES
        raw_alt = header + pubkey1_bytes + pubkey2_bytes
        raw_alt_b64 = base64.b64encode(raw_alt).decode()

        post = AsyncMock(
            return_value=_DummyResponse(
                {
                    "result": {
                        "value": {
                            "data": [raw_alt_b64],
                        }
                    }
                }
            )
        )
        client = _DummyAsyncClient(post=post)

        with patch("helios.trading.jito.sender.httpx.AsyncClient", return_value=client):
            result = await sender._fetch_alts(tx)

        assert len(result) == 1
        alt = result[0]
        assert str(alt.key) == str(alt_key)
        assert alt.addresses == [
            Pubkey.from_bytes(pubkey1_bytes),
            Pubkey.from_bytes(pubkey2_bytes),
        ]


class TestAppendTipAndRecompile:
    def test_append_tip_and_recompile_resolves_alt_keys_in_order_and_compiles(
        self, sender: HeliusSender
    ):
        """Resolves writable indexes then readonly indexes and passes final instructions to compile."""
        wallet = Keypair()
        static_keys = [wallet.pubkey(), Pubkey.from_string(TIP_ACCOUNTS[1])]

        alt_key = Pubkey.from_string(TIP_ACCOUNTS[0])
        lookup = MagicMock()
        lookup.account_key = alt_key
        lookup.writable_indexes = [1]
        lookup.readonly_indexes = [0]

        message = MagicMock()
        message.account_keys = static_keys
        message.address_table_lookups = [lookup]
        message.recent_blockhash = MagicMock()

        original_tx = MagicMock()
        original_tx.message = message

        alt_addresses = [
            Pubkey.from_string(TIP_ACCOUNTS[2]),
            Pubkey.from_string(TIP_ACCOUNTS[3]),
        ]
        alt_account = AddressLookupTableAccount(key=alt_key, addresses=alt_addresses)

        captured: dict[str, Any] = {}

        def _capture_decompile(*, message, full_keys, static_key_count):
            captured["full_keys"] = full_keys
            captured["static_key_count"] = static_key_count
            return []

        tip_ix = MagicMock(name="tip_ix")
        compiled_message = MagicMock(name="compiled_message")
        new_tx = MagicMock(name="new_tx")

        with (
            patch.object(
                sender, "_decompile_instructions", side_effect=_capture_decompile
            ),
            patch(
                "helios.trading.jito.sender.random.choice", return_value=TIP_ACCOUNTS[0]
            ),
            patch("helios.trading.jito.sender.transfer", return_value=tip_ix),
            patch(
                "helios.trading.jito.sender.MessageV0.try_compile",
                return_value=compiled_message,
            ) as try_compile,
            patch(
                "helios.trading.jito.sender.VersionedTransaction", return_value=new_tx
            ) as vtx,
        ):
            result = sender._append_tip_and_recompile(
                original_tx=original_tx,
                alt_accounts=[alt_account],
                wallet=wallet,
                tip_lamports=123,
            )

        assert result is new_tx
        assert captured["static_key_count"] == len(static_keys)
        assert captured["full_keys"] == static_keys + [
            alt_addresses[1],
            alt_addresses[0],
        ]

        try_compile.assert_called_once()
        _, kwargs = try_compile.call_args
        assert kwargs["payer"] == wallet.pubkey()
        assert kwargs["instructions"] == [tip_ix]
        assert kwargs["address_lookup_table_accounts"] == [alt_account]
        assert kwargs["recent_blockhash"] is message.recent_blockhash
        vtx.assert_called_once_with(compiled_message, [wallet])

    def test_append_tip_and_recompile_skips_when_alt_account_missing(
        self, sender: HeliusSender
    ):
        """Skips ALT lookups that have no matching fetched ALT account."""
        wallet = Keypair()
        static_keys = [wallet.pubkey()]

        alt_key = Pubkey.from_string(TIP_ACCOUNTS[0])
        lookup = MagicMock()
        lookup.account_key = alt_key
        lookup.writable_indexes = [0]
        lookup.readonly_indexes = [0]

        message = MagicMock()
        message.account_keys = static_keys
        message.address_table_lookups = [lookup]
        message.recent_blockhash = MagicMock()

        original_tx = MagicMock()
        original_tx.message = message

        captured: dict[str, Any] = {}

        def _capture_decompile(*, message, full_keys, static_key_count):
            captured["full_keys"] = full_keys
            return []

        with (
            patch.object(
                sender, "_decompile_instructions", side_effect=_capture_decompile
            ),
            patch(
                "helios.trading.jito.sender.random.choice", return_value=TIP_ACCOUNTS[0]
            ),
            patch("helios.trading.jito.sender.transfer", return_value=MagicMock()),
            patch(
                "helios.trading.jito.sender.MessageV0.try_compile",
                return_value=MagicMock(),
            ),
            patch(
                "helios.trading.jito.sender.VersionedTransaction",
                return_value=MagicMock(),
            ),
        ):
            sender._append_tip_and_recompile(
                original_tx=original_tx,
                alt_accounts=[],
                wallet=wallet,
                tip_lamports=1,
            )

        assert captured["full_keys"] == static_keys


class TestDecompileInstructions:
    def test_decompile_instructions_sets_signer_and_writable_flags(
        self, sender: HeliusSender
    ):
        """Correctly sets is_signer and is_writable based on message header boundaries."""
        header = MagicMock()
        header.num_required_signatures = 2
        header.num_readonly_signed_accounts = 1
        header.num_readonly_unsigned_accounts = 1

        class _Cix:
            def __init__(self, program_id_index: int, accounts: list[int], data: bytes):
                self.program_id_index = program_id_index
                self.accounts = accounts
                self.data = data

        full_keys = [
            Pubkey.from_string(TIP_ACCOUNTS[0]),  # 0 signer writable
            Pubkey.from_string(TIP_ACCOUNTS[1]),  # 1 signer readonly
            Pubkey.from_string(TIP_ACCOUNTS[2]),  # 2 unsigned writable
            Pubkey.from_string(TIP_ACCOUNTS[3]),  # 3 unsigned readonly
            Pubkey.from_string(TIP_ACCOUNTS[4]),  # 4 ALT-resolved (writable=True)
            Pubkey.from_string(TIP_ACCOUNTS[5]),  # 5 program id
        ]

        message = MagicMock()
        message.header = header
        message.instructions = [
            _Cix(program_id_index=5, accounts=[0, 1, 2, 3, 4], data=b"\x01\x02")
        ]

        instructions = sender._decompile_instructions(
            message=message, full_keys=full_keys, static_key_count=4
        )

        assert len(instructions) == 1
        ix = instructions[0]
        assert str(ix.program_id) == str(full_keys[5])
        metas = list(ix.accounts)
        assert metas[0].is_signer is True and metas[0].is_writable is True
        assert metas[1].is_signer is True and metas[1].is_writable is False
        assert metas[2].is_signer is False and metas[2].is_writable is True
        assert metas[3].is_signer is False and metas[3].is_writable is False
        assert metas[4].is_signer is False and metas[4].is_writable is True


class TestSubmitToSender:
    @pytest.mark.asyncio
    async def test_submit_to_sender_returns_signature(self, sender: HeliusSender):
        """Returns signature when Sender JSON-RPC result is present."""

        class _Tx:
            def __bytes__(self) -> bytes:
                return b"\x00\x01"

        tx = _Tx()

        post = AsyncMock(return_value=_DummyResponse({"result": "sig123"}))
        client = _DummyAsyncClient(post=post)

        with patch("helios.trading.jito.sender.httpx.AsyncClient", return_value=client):
            sig = await sender._submit_to_sender(tx)

        assert sig == "sig123"

    @pytest.mark.asyncio
    async def test_submit_to_sender_raises_on_error_payload(self, sender: HeliusSender):
        """Raises SenderError when Sender returns an error object."""

        class _Tx:
            def __bytes__(self) -> bytes:
                return b"\x00\x01"

        tx = _Tx()

        post = AsyncMock(return_value=_DummyResponse({"error": {"message": "nope"}}))
        client = _DummyAsyncClient(post=post)

        with patch("helios.trading.jito.sender.httpx.AsyncClient", return_value=client):
            with pytest.raises(SenderError, match="Sender rejected transaction: nope"):
                await sender._submit_to_sender(tx)

    @pytest.mark.asyncio
    async def test_submit_to_sender_logger_failure_still_raises_sender_error(
        self, sender: HeliusSender, monkeypatch: pytest.MonkeyPatch
    ):
        """Broken error logging must not replace SenderError on rejected transactions."""

        class _Tx:
            def __bytes__(self) -> bytes:
                return b"\x00\x01"

        tx = _Tx()

        post = AsyncMock(return_value=_DummyResponse({"error": {"message": "nope"}}))
        client = _DummyAsyncClient(post=post)
        broken_logger = MagicMock()
        broken_logger.error.side_effect = RuntimeError("logger down")
        monkeypatch.setattr("helios.trading.jito.sender.logger", broken_logger)

        with patch("helios.trading.jito.sender.httpx.AsyncClient", return_value=client):
            with pytest.raises(SenderError, match="Sender rejected transaction: nope"):
                await sender._submit_to_sender(tx)

    @pytest.mark.asyncio
    async def test_submit_to_sender_raises_on_missing_signature(
        self, sender: HeliusSender
    ):
        """Raises SenderError when Sender response has no signature result."""

        class _Tx:
            def __bytes__(self) -> bytes:
                return b"\x00\x01"

        tx = _Tx()

        post = AsyncMock(return_value=_DummyResponse({"result": None}))
        client = _DummyAsyncClient(post=post)

        with patch("helios.trading.jito.sender.httpx.AsyncClient", return_value=client):
            with pytest.raises(SenderError, match="No signature in Sender response"):
                await sender._submit_to_sender(tx)

    @pytest.mark.asyncio
    async def test_send_without_tip_delegates_to_submit(self, sender: HeliusSender):
        """send_without_tip delegates to _submit_to_sender."""
        sender._submit_to_sender = AsyncMock(return_value="sig")  # type: ignore[method-assign]
        tx = MagicMock()
        assert await sender.send_without_tip(tx) == "sig"
        sender._submit_to_sender.assert_awaited_once_with(tx)  # type: ignore[attr-defined]


class TestSendWithTip:
    @pytest.mark.asyncio
    async def test_send_with_tip_success_calls_submit(self, sender: HeliusSender):
        """Happy path: wires deserialize->fetch_alts->append->submit."""
        wallet = Keypair()
        sender._deserialize_transaction = MagicMock(return_value=MagicMock())  # type: ignore[method-assign]
        sender._fetch_alts = AsyncMock(return_value=[])  # type: ignore[method-assign]

        class _Tx:
            def __bytes__(self) -> bytes:
                return b"\x00" * 10

        new_tx = _Tx()
        sender._append_tip_and_recompile = MagicMock(return_value=new_tx)  # type: ignore[method-assign]
        sender._submit_to_sender = AsyncMock(return_value="sig")  # type: ignore[method-assign]

        swap_tx_base64 = base64.b64encode(b"\x01").decode()
        sig = await sender.send_with_tip(
            swap_tx_base64, wallet=wallet, tip_lamports=123
        )

        assert sig == "sig"
        sender._submit_to_sender.assert_awaited_once_with(new_tx)  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_send_with_tip_warns_when_tx_may_be_too_large_but_still_submits(
        self, sender: HeliusSender
    ):
        """Large original transactions can log a warning but still proceed to submit."""
        wallet = Keypair()
        sender._deserialize_transaction = MagicMock(return_value=MagicMock())  # type: ignore[method-assign]
        sender._fetch_alts = AsyncMock(return_value=[])  # type: ignore[method-assign]

        class _Tx:
            def __bytes__(self) -> bytes:
                return b"\x00" * 10

        sender._append_tip_and_recompile = MagicMock(return_value=_Tx())  # type: ignore[method-assign]
        sender._submit_to_sender = AsyncMock(return_value="sig")  # type: ignore[method-assign]

        original_bytes = b"\x00" * (
            HeliusSender.MAX_TX_SIZE_BYTES
            - HeliusSender.TIP_INSTRUCTION_SIZE_ESTIMATE
            + 1
        )
        swap_tx_base64 = base64.b64encode(original_bytes).decode()

        sig = await sender.send_with_tip(swap_tx_base64, wallet=wallet, tip_lamports=1)
        assert sig == "sig"

    @pytest.mark.asyncio
    async def test_send_with_tip_raises_transaction_too_large_when_serialized_exceeds_max(
        self, sender: HeliusSender
    ):
        """Raises TransactionTooLargeError when tx size exceeds MAX_TX_SIZE_BYTES after tip."""
        wallet = Keypair()
        sender._deserialize_transaction = MagicMock(return_value=MagicMock())  # type: ignore[method-assign]
        sender._fetch_alts = AsyncMock(return_value=[])  # type: ignore[method-assign]

        class _BigTx:
            def __bytes__(self) -> bytes:
                return b"\x00" * (HeliusSender.MAX_TX_SIZE_BYTES + 1)

        sender._append_tip_and_recompile = MagicMock(return_value=_BigTx())  # type: ignore[method-assign]
        sender._submit_to_sender = AsyncMock(return_value="sig")  # type: ignore[method-assign]

        swap_tx_base64 = base64.b64encode(b"\x01").decode()
        with pytest.raises(TransactionTooLargeError):
            await sender.send_with_tip(swap_tx_base64, wallet=wallet, tip_lamports=123)

        sender._submit_to_sender.assert_not_called()  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_send_with_tip_wraps_unexpected_errors_in_sender_error(
        self, sender: HeliusSender
    ):
        """Wraps unexpected exceptions as SenderError and preserves __cause__."""
        wallet = Keypair()
        sender._deserialize_transaction = MagicMock(side_effect=ValueError("bad tx"))  # type: ignore[method-assign]

        swap_tx_base64 = base64.b64encode(b"\x01").decode()
        with pytest.raises(
            SenderError, match="Transaction send failed: bad tx"
        ) as excinfo:
            await sender.send_with_tip(swap_tx_base64, wallet=wallet, tip_lamports=123)

        assert isinstance(excinfo.value.__cause__, ValueError)

    @pytest.mark.asyncio
    async def test_send_with_tip_logger_failure_still_wraps_unexpected_errors(
        self, sender: HeliusSender, monkeypatch: pytest.MonkeyPatch
    ):
        """Broken error logging must not replace SenderError wrapping."""
        wallet = Keypair()
        sender._deserialize_transaction = MagicMock(side_effect=ValueError("bad tx"))  # type: ignore[method-assign]
        broken_logger = MagicMock()
        broken_logger.error.side_effect = RuntimeError("logger down")
        monkeypatch.setattr("helios.trading.jito.sender.logger", broken_logger)

        swap_tx_base64 = base64.b64encode(b"\x01").decode()
        with pytest.raises(
            SenderError, match="Transaction send failed: bad tx"
        ) as excinfo:
            await sender.send_with_tip(swap_tx_base64, wallet=wallet, tip_lamports=123)

        assert isinstance(excinfo.value.__cause__, ValueError)
