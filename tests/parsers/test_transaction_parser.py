import base64
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from helios.parsers.transaction_parser import PoolInitializationParser
from helios.parsers.initialize2 import Initialize2Parser


def _make_init2_b64(open_time: int, init_pc: int, init_coin: int) -> str:
    buf = bytearray(Initialize2Parser.INSTRUCTION_SIZE)
    buf[0] = Initialize2Parser.DISCRIMINATOR
    buf[1] = 254
    buf[2:10] = int(open_time).to_bytes(8, "little")
    buf[10:18] = int(init_pc).to_bytes(8, "little")
    buf[18:26] = int(init_coin).to_bytes(8, "little")
    return base64.b64encode(bytes(buf)).decode()


@pytest.mark.asyncio
async def test_pool_initialization_parser_success_path():
    program_id = "RAY"
    fee_recipient = "FEE111"
    sig = "txsig"
    slot = 123
    ts = datetime(2024, 1, 1, tzinfo=timezone.utc)
    open_time = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp())

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            if method == "getTransaction":
                return {
                    "transaction": {
                        "message": {
                            "instructions": [
                                {
                                    "programId": program_id,
                                    "data": _make_init2_b64(open_time, 2, 1),
                                    "accounts": [f"acc{i}" for i in range(21)],
                                }
                            ]
                        }
                    },
                    "meta": {
                        "logMessages": ["initialize2: InitializeInstruction2"],
                        "innerInstructions": [
                            {
                                "instructions": [
                                    {
                                        "parsed": {
                                            "type": "transfer",
                                            "info": {
                                                "destination": fee_recipient,
                                                "lamports": 2_000_000_000,
                                            },
                                        }
                                    }
                                ]
                            }
                        ],
                    },
                }
            return None

    p = PoolInitializationParser(
        _RPC(), program_id=program_id, fee_recipient=fee_recipient
    )
    res = await p.parse_transaction(sig, slot, ts)
    assert res.success and res.pool is not None
    pool = res.pool
    assert pool.program_id == program_id
    assert pool.open_slot == slot
    assert pool.creation_fee == Decimal(2)


@pytest.mark.asyncio
async def test_pool_initialization_parser_error_cases():
    program_id = "RAY"
    fee_recipient = "FEE111"

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            if method == "getTransaction":
                return {"error": {"code": -1}}
            return None

    p = PoolInitializationParser(
        _RPC(), program_id=program_id, fee_recipient=fee_recipient
    )
    res = await p.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
