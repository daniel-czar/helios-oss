from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from helios.parsers.raydium_cpmm_initialization import RaydiumCpmmInitializationParser


def _tx_shell(*, program_id: str) -> dict:
    return {
        "slot": 1,
        "blockTime": None,
        "transaction": {
            "signatures": ["sig"],
            "message": {"accountKeys": [], "instructions": []},
        },
        "meta": {"logMessages": [f"Program {program_id} invoke", "liquidity: 123"]},
    }


@pytest.mark.asyncio
async def test_fetch_transaction_shapes_and_error_handling() -> None:
    tx = {"ok": True}

    class _RPC:
        def __init__(self) -> None:
            self.call = AsyncMock()

    rpc = _RPC()
    parser = RaydiumCpmmInitializationParser(rpc, program_id="CPMM")

    rpc.call.return_value = {"error": {"code": -1}}
    assert await parser._fetch_transaction("sig") is None

    rpc.call.return_value = {"result": tx}
    assert await parser._fetch_transaction("sig") == tx

    rpc.call.return_value = tx
    assert await parser._fetch_transaction("sig") == tx

    rpc.call.side_effect = RuntimeError("rpc down")
    assert await parser._fetch_transaction("sig") is None


@pytest.mark.asyncio
async def test_parse_transaction_returns_failed_fetch_error() -> None:
    class _RPC:
        async def call(self, method, params):  # noqa: ANN001,D401
            raise RuntimeError("rpc down")

    parser = RaydiumCpmmInitializationParser(_RPC(), program_id="CPMM")
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert res.success is False
    assert "Failed to fetch transaction" in (res.error or "")


@pytest.mark.asyncio
async def test_parse_transaction_requires_initialize_log_marker() -> None:
    program_id = "CPMM"
    tx = {
        "slot": 1,
        "blockTime": 1,
        "transaction": {
            "signatures": ["sig"],
            "message": {"accountKeys": [], "instructions": []},
        },
        "meta": {"logMessages": [f"Program {program_id} invoke"]},
    }

    class _RPC:
        async def call(self, method, params):  # noqa: ANN001,D401
            assert method == "getTransaction"
            return tx

    parser = RaydiumCpmmInitializationParser(_RPC(), program_id=program_id)
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert res.success is False
    assert "Initialize log marker" in (res.error or "")


@pytest.mark.asyncio
async def test_parse_transaction_fails_when_no_initialize_instruction() -> None:
    program_id = "CPMM"

    class _RPC:
        async def call(self, method, params):  # noqa: ANN001,D401
            assert method == "getTransaction"
            return _tx_shell(program_id=program_id)

    parser = RaydiumCpmmInitializationParser(_RPC(), program_id=program_id)
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert res.success is False
    assert "initialize instruction" in (res.error or "")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "accounts",
    [
        ["a", "b", "c"],  # too short
        ["a", "b", "c", 123],  # pool_state not str
    ],
)
async def test_parse_transaction_fails_when_pool_state_cannot_be_inferred(
    accounts: list[object],
) -> None:
    program_id = "CPMM"
    tx = _tx_shell(program_id=program_id)
    tx["transaction"]["message"]["instructions"] = [  # type: ignore[index]
        {"programId": program_id, "accounts": accounts}
    ]

    class _RPC:
        async def call(self, method, params):  # noqa: ANN001,D401
            assert method == "getTransaction"
            return tx

    parser = RaydiumCpmmInitializationParser(_RPC(), program_id=program_id)
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert res.success is False
    assert "pool state account" in (res.error or "")


@pytest.mark.asyncio
async def test_parse_transaction_fails_when_rpc_cannot_decode_pool_state() -> None:
    program_id = "CPMM"
    tx = _tx_shell(program_id=program_id)
    tx["transaction"]["message"]["instructions"] = [  # type: ignore[index]
        {"programId": program_id, "accounts": ["a", "b", "c", "POOL_STATE"]}
    ]

    class _RPC:
        async def call(self, method, params):  # noqa: ANN001,D401
            assert method == "getTransaction"
            return tx

        # No get_multiple_accounts attribute -> _decode_pool_state returns None

    parser = RaydiumCpmmInitializationParser(_RPC(), program_id=program_id)
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert res.success is False
    assert "decode Raydium CPMM pool state" in (res.error or "")


@pytest.mark.asyncio
async def test_parse_transaction_fails_when_creator_wallet_missing() -> None:
    program_id = "CPMM"
    tx = _tx_shell(program_id=program_id)
    tx["blockTime"] = 0
    tx["transaction"]["message"]["instructions"] = [  # type: ignore[index]
        {"programId": program_id, "accounts": ["a", "b", "c", "POOL_STATE"]}
    ]

    class _RPC:
        async def call(self, method, params):  # noqa: ANN001,D401
            assert method == "getTransaction"
            return tx

        async def get_multiple_accounts(self, pubkeys, **kwargs):  # noqa: ANN001,D401
            return {"value": [{"data": ["ZGF0YQ==", "base64"]}]}

    parser = RaydiumCpmmInitializationParser(_RPC(), program_id=program_id)
    parser._decode_pool_state = AsyncMock(  # type: ignore[method-assign]
        return_value=SimpleNamespace(
            base_vault="BASE_VAULT",
            quote_vault="QUOTE_VAULT",
            base_mint="BASE_MINT",
            quote_mint="QUOTE_MINT",
            lp_mint="LP_MINT",
        )
    )

    res = await parser.parse_transaction(
        "sig",
        1,
        datetime(2024, 1, 1, tzinfo=timezone.utc),
    )
    assert res.success is False
    assert "creator wallet" in (res.error or "")


@pytest.mark.asyncio
async def test_parse_transaction_uses_pipeline_timestamp_when_block_time_missing() -> (
    None
):
    program_id = "CPMM"
    ts = datetime(2024, 1, 2, tzinfo=timezone.utc)

    tx = _tx_shell(program_id=program_id)
    tx["blockTime"] = None
    tx["transaction"]["message"]["accountKeys"] = [{"pubkey": "CREATOR", "signer": True}]  # type: ignore[index]
    tx["transaction"]["message"]["instructions"] = [  # type: ignore[index]
        {"programId": program_id, "accounts": ["a", "b", "c", "POOL_STATE"]}
    ]

    class _RPC:
        async def call(self, method, params):  # noqa: ANN001,D401
            assert method == "getTransaction"
            return tx

    parser = RaydiumCpmmInitializationParser(_RPC(), program_id=program_id)
    parser._decode_pool_state = AsyncMock(  # type: ignore[method-assign]
        return_value=SimpleNamespace(
            base_vault="BASE_VAULT",
            quote_vault="QUOTE_VAULT",
            base_mint="BASE_MINT",
            quote_mint="QUOTE_MINT",
            lp_mint="LP_MINT",
        )
    )

    res = await parser.parse_transaction("sig", 1, ts)
    assert res.success and res.pool is not None
    assert res.pool.open_time == ts
    assert res.pool.creation_fee == Decimal(0)
    assert res.pool.market_id == ""


@pytest.mark.asyncio
async def test_parse_transaction_uses_block_time_when_present() -> None:
    program_id = "CPMM"
    ts = datetime(2024, 1, 2, tzinfo=timezone.utc)
    block_time = int(datetime(2024, 1, 3, tzinfo=timezone.utc).timestamp())

    tx = _tx_shell(program_id=program_id)
    tx["blockTime"] = block_time
    tx["transaction"]["message"]["accountKeys"] = [{"pubkey": "CREATOR", "signer": True}]  # type: ignore[index]
    tx["transaction"]["message"]["instructions"] = [  # type: ignore[index]
        {"programId": program_id, "accounts": ["a", "b", "c", "POOL_STATE"]}
    ]

    class _RPC:
        async def call(self, method, params):  # noqa: ANN001,D401
            assert method == "getTransaction"
            return tx

    parser = RaydiumCpmmInitializationParser(_RPC(), program_id=program_id)
    parser._decode_pool_state = AsyncMock(  # type: ignore[method-assign]
        return_value=SimpleNamespace(
            base_vault="BASE_VAULT",
            quote_vault="QUOTE_VAULT",
            base_mint="BASE_MINT",
            quote_mint="QUOTE_MINT",
            lp_mint="LP_MINT",
        )
    )

    res = await parser.parse_transaction("sig", 1, ts)
    assert res.success and res.pool is not None
    assert int(res.pool.open_time.timestamp()) == block_time


def test_infer_initial_liquidity_handles_bad_indices_and_amounts() -> None:
    parser = RaydiumCpmmInitializationParser(object(), program_id="CPMM")
    tx = {
        "transaction": {
            "message": {
                "accountKeys": [
                    {"pubkey": "BASE_VAULT"},
                    "QUOTE_VAULT",
                    123,
                ]
            }
        },
        "meta": {
            "postTokenBalances": [
                {"accountIndex": 99, "uiTokenAmount": {"amount": "1"}},  # OOB index
                {"accountIndex": 0, "uiTokenAmount": {}},  # missing amount
                {"accountIndex": 0, "uiTokenAmount": {"amount": "nope"}},  # non-int
                {"accountIndex": 0, "uiTokenAmount": {"amount": "10"}},
                {"accountIndex": 1, "uiTokenAmount": {"amount": "5"}},
                {
                    "accountIndex": 2,
                    "uiTokenAmount": {"amount": "7"},
                },  # unsupported key entry
            ]
        },
    }
    base, quote = parser._infer_initial_liquidity(tx, "BASE_VAULT", "QUOTE_VAULT")
    assert base == 10
    assert quote == 5


def test_extract_creator_wallet_prefers_signer_then_falls_back() -> None:
    parser = RaydiumCpmmInitializationParser(object(), program_id="CPMM")

    tx_signer = {
        "transaction": {"message": {"accountKeys": [{"pubkey": "S", "signer": True}]}}
    }
    assert parser._extract_creator_wallet(tx_signer) == "S"

    tx_first_dict = {"transaction": {"message": {"accountKeys": [{"pubkey": "D"}]}}}
    assert parser._extract_creator_wallet(tx_first_dict) == "D"

    tx_first_str = {"transaction": {"message": {"accountKeys": ["X"]}}}
    assert parser._extract_creator_wallet(tx_first_str) == "X"

    tx_empty = {"transaction": {"message": {"accountKeys": []}}}
    assert parser._extract_creator_wallet(tx_empty) is None


def test_has_initialize_log_returns_false_when_logs_missing() -> None:
    parser = RaydiumCpmmInitializationParser(object(), program_id="CPMM")
    assert parser._has_initialize_log({"meta": {"logMessages": []}}) is False


@pytest.mark.asyncio
async def test_find_initialize_instruction_falls_back_to_first_candidate_shape() -> (
    None
):
    program_id = "CPMM"
    tx = _tx_shell(program_id=program_id)
    tx["transaction"]["message"]["instructions"] = [  # type: ignore[index]
        {"programId": program_id, "accounts": None}
    ]
    parser = RaydiumCpmmInitializationParser(object(), program_id=program_id)
    ix = parser._find_initialize_instruction(tx)
    assert ix is not None
    assert ix.get("programId") == program_id


def test_find_initialize_instruction_discovers_inner_instructions() -> None:
    program_id = "CPMM"
    tx = {
        "transaction": {"message": {"instructions": []}},
        "meta": {
            "innerInstructions": [
                {
                    "index": 7,
                    "instructions": [
                        {
                            "programId": program_id,
                            "accounts": ["a", "b", "c", "POOL_STATE"],
                        }
                    ],
                }
            ]
        },
    }
    parser = RaydiumCpmmInitializationParser(object(), program_id=program_id)
    ix = parser._find_initialize_instruction(tx)
    assert ix is not None
    assert ix.get("programId") == program_id


@pytest.mark.asyncio
async def test_decode_pool_state_failure_modes_are_isolated() -> None:
    program_id = "CPMM"

    class _RPCNoInfo:
        async def get_multiple_accounts(self, pubkeys, **kwargs):  # noqa: ANN001,D401
            return {"value": [None]}

    parser_no_info = RaydiumCpmmInitializationParser(
        _RPCNoInfo(), program_id=program_id
    )
    assert await parser_no_info._decode_pool_state("POOL") is None

    class _RPCBadData:
        async def get_multiple_accounts(self, pubkeys, **kwargs):  # noqa: ANN001,D401
            return {"value": [{"data": [123]}]}

    parser_bad_data = RaydiumCpmmInitializationParser(
        _RPCBadData(), program_id=program_id
    )
    assert await parser_bad_data._decode_pool_state("POOL") is None

    class _RPCExplodes:
        async def get_multiple_accounts(self, pubkeys, **kwargs):  # noqa: ANN001,D401
            raise RuntimeError("boom")

    parser_explodes = RaydiumCpmmInitializationParser(
        _RPCExplodes(), program_id=program_id
    )
    assert await parser_explodes._decode_pool_state("POOL") is None


@pytest.mark.asyncio
async def test_decode_pool_state_success_invokes_decoder(mocker):
    program_id = "CPMM"
    sentinel = object()

    class _RPC:
        async def get_multiple_accounts(self, pubkeys, **kwargs):  # noqa: ANN001,D401
            return {"value": [{"data": ["ZGF0YQ==", "base64"]}]}

    mocker.patch(
        "helios.parsers.raydium_cpmm_initialization.parse_raydium_cpmm_pool_state_b64",
        return_value=sentinel,
    )

    parser = RaydiumCpmmInitializationParser(_RPC(), program_id=program_id)
    out = await parser._decode_pool_state("POOL_STATE")
    assert out is sentinel
