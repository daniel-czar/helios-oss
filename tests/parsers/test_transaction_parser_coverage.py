import base64
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from helios.parsers.transaction_parser import PoolInitializationParser


def _cfg(program_id="RAY", fee_recipient="FEE"):
    return SimpleNamespace()


def _mk_init_bytes(disc=0x01, nonce=5, open_time=1700000000, pc=1000, coin=2000):
    b = bytearray(26)
    b[0] = disc
    b[1] = nonce
    b[2:10] = int(open_time).to_bytes(8, "little")
    b[10:18] = int(pc).to_bytes(8, "little")
    b[18:26] = int(coin).to_bytes(8, "little")
    return bytes(b)


@pytest.mark.asyncio
async def test_parse_transaction_via_log_and_discriminator_paths():
    rpc = SimpleNamespace(call=AsyncMock())
    parser = PoolInitializationParser(rpc, program_id="RAY", fee_recipient="FEE")

    # Common transaction shell
    def _tx(with_log=True, with_data=True, accounts=21, fee_dest="FEE"):
        data = base64.b64encode(_mk_init_bytes()).decode() if with_data else ""
        instr = {
            "programId": "RAY",
            "data": data,
            "accounts": [f"A{i}" for i in range(accounts)],
        }
        logs = ["initialize2: InitializeInstruction2"] if with_log else []
        return {
            "transaction": {"message": {"instructions": [instr]}},
            "meta": {
                "logMessages": logs,
                "innerInstructions": [
                    {
                        "instructions": [
                            {
                                "parsed": {
                                    "type": "transfer",
                                    "info": {
                                        "destination": fee_dest,
                                        "lamports": 5000000,
                                    },
                                }
                            }
                        ]
                    }
                ],
            },
        }

    # Path 1: log indicates initialize2
    rpc.call.return_value = _tx(with_log=True)
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert res.success and res.pool is not None
    assert res.pool.creation_fee == Decimal(5_000_000) / Decimal(1_000_000_000)

    # Path 2: no log, discriminator/size match
    rpc.call.return_value = _tx(with_log=False)
    res2 = await parser.parse_transaction("sig2", 2, datetime.now(timezone.utc))
    assert res2.success and res2.pool is not None

    # Missing accounts (not 21)
    rpc.call.return_value = _tx(with_log=True, accounts=20)
    res3 = await parser.parse_transaction("sig3", 3, datetime.now(timezone.utc))
    assert res3.success is False and "Expected 21 accounts" in (res3.error or "")

    # Failed fetch
    rpc.call.return_value = {"error": {"code": -1}}
    res4 = await parser.parse_transaction("sig4", 4, datetime.now(timezone.utc))
    assert res4.success is False


@pytest.mark.asyncio
async def test_parse_transaction_errors_when_no_initialize2_found():
    rpc = SimpleNamespace(call=AsyncMock())
    parser = PoolInitializationParser(rpc, program_id="RAY", fee_recipient="FEE")

    rpc.call.return_value = {
        "transaction": {
            "message": {
                "instructions": [{"programId": "OTHER", "data": "", "accounts": []}]
            }
        },
        "meta": {"logMessages": []},
    }

    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert res.success is False
    assert "No Initialize2 instruction found" in (res.error or "")


@pytest.mark.asyncio
async def test_parse_transaction_errors_when_initialize2_data_cannot_be_parsed(mocker):
    rpc = SimpleNamespace(call=AsyncMock())
    parser = PoolInitializationParser(rpc, program_id="RAY", fee_recipient="FEE")

    rpc.call.return_value = {
        "transaction": {
            "message": {
                "instructions": [
                    {
                        "programId": "RAY",
                        "data": "!!!",
                        "accounts": [f"A{i}" for i in range(21)],
                    }
                ]
            }
        },
        "meta": {
            "logMessages": ["initialize2: InitializeInstruction2"],
            "innerInstructions": [],
        },
    }

    mocker.patch.object(parser.init_parser, "parse_base64", return_value=None)
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert res.success is False
    assert "Failed to parse Initialize2 data" in (res.error or "")


@pytest.mark.asyncio
async def test_fetch_transaction_returns_none_on_rpc_exception():
    async def _boom(method, params):  # noqa: ANN001
        raise RuntimeError("rpc down")

    parser = PoolInitializationParser(
        SimpleNamespace(call=_boom), program_id="RAY", fee_recipient="FEE"
    )
    assert await parser._fetch_transaction("sig") is None


def test_find_initialize2_skips_invalid_base64_when_no_log():
    parser = PoolInitializationParser(
        SimpleNamespace(call=AsyncMock()), program_id="RAY", fee_recipient="FEE"
    )
    tx_data = {
        "transaction": {
            "message": {
                "instructions": [{"programId": "RAY", "data": "a", "accounts": []}]
            }
        },
        "meta": {"logMessages": []},
    }
    ix, idx = parser._find_initialize2(tx_data)
    assert ix is None and idx is None


def test_find_initialize2_returns_none_on_unexpected_shapes():
    parser = PoolInitializationParser(
        SimpleNamespace(call=AsyncMock()), program_id="RAY", fee_recipient="FEE"
    )
    ix, idx = parser._find_initialize2({"transaction": None})
    assert ix is None and idx is None


def test_extract_accounts_returns_none_when_getitem_raises():
    class _BadAccounts:
        def __len__(self) -> int:
            return 21

        def __getitem__(self, idx: int) -> str:
            raise RuntimeError("boom")

    parser = PoolInitializationParser(
        SimpleNamespace(call=AsyncMock()), program_id="RAY", fee_recipient="FEE"
    )
    assert parser._extract_accounts({"accounts": _BadAccounts()}) is None


def test_calculate_creation_fee_ignores_unparsed_and_returns_zero_on_exception():
    parser = PoolInitializationParser(
        SimpleNamespace(call=AsyncMock()), program_id="RAY", fee_recipient="FEE"
    )

    tx_missing_parsed = {
        "meta": {"innerInstructions": [{"instructions": [{"parsed": None}]}]}
    }
    assert parser._calculate_creation_fee(tx_missing_parsed) == Decimal(0)

    tx_explodes = {"meta": {"innerInstructions": [None]}}
    assert parser._calculate_creation_fee(tx_explodes) == Decimal(0)


@pytest.mark.asyncio
async def test_parse_transaction_returns_parse_error_on_unexpected_exception(mocker):
    rpc = SimpleNamespace(call=AsyncMock())
    parser = PoolInitializationParser(rpc, program_id="RAY", fee_recipient="FEE")

    rpc.call.return_value = {
        "transaction": {
            "message": {
                "instructions": [
                    {
                        "programId": "RAY",
                        "data": base64.b64encode(_mk_init_bytes()).decode(),
                        "accounts": [f"A{i}" for i in range(21)],
                    }
                ]
            }
        },
        "meta": {
            "logMessages": ["initialize2: InitializeInstruction2"],
            "innerInstructions": [],
        },
    }

    mocker.patch.object(
        parser.init_parser, "parse_base64", side_effect=RuntimeError("boom")
    )
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert res.success is False
    assert (res.error or "").startswith("Parse error:")
