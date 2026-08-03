from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from helios.constants import METEORA_DAMM_V2_PROGRAM_DEFAULT
from helios.parsers.meteora_damm_initialization import MeteoraDammInitializationParser


def _load(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        pytest.skip("captured RPC evidence not distributed with this repository")
    return json.loads(p.read_text(encoding="utf-8"))


def _b64_len(n: int) -> str:
    return base64.b64encode(b"\x00" * n).decode("ascii")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path, pool_state, base_mint, quote_mint, base_vault, quote_vault, creator, base_amount, quote_amount",
    [
        (
            "dev/api_captures/rpc_evidence/meteora/init_samples/init_20251127T020003Z_53sLc4v8yK.json",
            "Ggv8EZnq3KRkGo731Qsyu7F64WdTfMs7d8Sy4F9AJZKd",
            "Hthz6nkB37mAMMGmxQ3mstuT54gQ1Knv9dk8iB9fdoge",
            "So11111111111111111111111111111111111111112",
            "9Fs4u4EaZjTw55Be2qt9iJYP2Z6JGR3iq57UXbgCaAmx",
            "5QDZXhSDWYLX72aLrBgv9gnHPhAHyvgWojKkfFEWpCqL",
            "DeQ8dPv6ReZNQ45NfiWwS5CchWpB2BVq1QMyNV8L2uSW",
            190_000_061_477_130_601,
            98_377_113_977,
        ),
        (
            "dev/api_captures/rpc_evidence/meteora/init_samples/init_20251127T020003Z_4rUbUSzxia.json",
            "DQcjB1x8o9tMJBX4YxBaDX3VDoWgHuNszYhgDchHL6cd",
            "FfroP8rQZmaJtZ6sATd9yKvmFWb4dB1DqHWTbBtesoar",
            "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
            "D8VK9JVvKadbeMtZzw6s7rQtpVDDEioKuzr9Vp7kyL3y",
            "GtCEuJ4yrejcwpibQL6vjhsoEZBn8rnqjPSJznR7MaiH",
            "DeQ8dPv6ReZNQ45NfiWwS5CchWpB2BVq1QMyNV8L2uSW",
            2_100_000_004_848,
            21_000_000_000,
        ),
        (
            "dev/api_captures/rpc_evidence/meteora/init_samples/init_20251127T020003Z_3o1ackwxuw.json",
            "D1JFmKWPxUeMkfT91v5mCAaD2VwvxHiiQnDpccTXRbM4",
            "5cL3TVJ7p5ZKqyx16DXwpdcNx5u19vQtWujA9vYindi",
            "So11111111111111111111111111111111111111112",
            "Bm66c9eXdJxYHpACyoxhpzHuiPD14ydnCxAm4XELSo9e",
            "BYNvAPBAzLrNogiPJXtDVQBpqyYoLyQYyoRg4XFuhKK8",
            "HJ2mDmVPkGoXmKtTKDzqGadJ7D5qECP1WDFDQZiWtkHu",
            13_500_000_000_000,
            516_000_000_000,
        ),
    ],
)
async def test_meteora_parser_real_evidence_round_trip(
    path: str,
    pool_state: str,
    base_mint: str,
    quote_mint: str,
    base_vault: str,
    quote_vault: str,
    creator: str,
    base_amount: int,
    quote_amount: int,
) -> None:
    """Integration-style tests using real Meteora DAMM v2 init tx JSON, with stubbed account decoding."""
    tx_data = _load(path)
    sig = tx_data["transaction"]["signatures"][0]
    slot = int(tx_data["slot"])
    block_time = int(tx_data["blockTime"])

    # Stub RPC: avoid live network. Provide a pool-state account blob with the correct
    # owner and expected 1112-byte size so pool-state inference behaves realistically.
    pool_state_b64 = _b64_len(1112)
    pool_info = {
        "owner": METEORA_DAMM_V2_PROGRAM_DEFAULT,
        "data": [pool_state_b64, "base64"],
    }

    rpc = SimpleNamespace()
    rpc.call = AsyncMock(return_value=tx_data)

    async def _get_multiple_accounts(pubkeys, **_kwargs):
        return {
            "context": {"slot": slot},
            "value": [pool_info if pk == pool_state else None for pk in pubkeys],
        }

    rpc.get_multiple_accounts = AsyncMock(side_effect=_get_multiple_accounts)

    # Stub the Meteora state decoder so this test remains deterministic/offline while
    # still validating the parser's orchestration behavior.
    import helios.parsers.meteora_damm_initialization as meteora_module

    def _decode(_pool_state: str, _b64: str):
        return SimpleNamespace(
            base_mint=base_mint,
            quote_mint=quote_mint,
            base_vault=base_vault,
            quote_vault=quote_vault,
        )

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(meteora_module, "parse_meteora_pool_state_b64", _decode)

    parser = MeteoraDammInitializationParser(
        rpc, program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )
    ts = datetime.now(timezone.utc)
    result = await parser.parse_transaction(sig, slot, ts)
    monkeypatch.undo()

    assert result.success and result.pool is not None
    pool = result.pool

    assert pool.pool_id == pool_state
    assert pool.program_id == METEORA_DAMM_V2_PROGRAM_DEFAULT
    assert pool.base_mint == base_mint
    assert pool.quote_mint == quote_mint
    assert pool.base_vault == base_vault
    assert pool.quote_vault == quote_vault
    assert pool.lp_mint == ""
    assert pool.creator_wallet == creator
    assert pool.init_base_amount == base_amount
    assert pool.init_quote_amount == quote_amount
    assert int(pool.open_time.replace(tzinfo=timezone.utc).timestamp()) == block_time
    assert pool.creation_fee == Decimal(0)


@pytest.mark.asyncio
async def test_meteora_parser_requires_initialize_pool_log() -> None:
    """Parser should fail when InitializePool log is absent."""

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            assert method == "getTransaction"
            return {
                "slot": 1,
                "blockTime": 1_700_000_000,
                "transaction": {
                    "signatures": ["sig"],
                    "message": {"accountKeys": [], "instructions": []},
                },
                "meta": {"logMessages": []},
            }

        async def get_multiple_accounts(self, pubkeys, **kwargs):  # noqa: D401
            return {"context": {"slot": 1}, "value": [None for _ in pubkeys]}

    parser = MeteoraDammInitializationParser(
        _RPC(), program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
    assert "InitializePool" in (res.error or "")


@pytest.mark.asyncio
async def test_meteora_parser_fetch_failure_returns_failed_result() -> None:
    """Parser should fail cleanly when RPC transaction fetch fails."""

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            assert method == "getTransaction"
            return None

    parser = MeteoraDammInitializationParser(
        _RPC(), program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
    assert "Failed to fetch" in (res.error or "")


@pytest.mark.asyncio
async def test_meteora_fetch_transaction_returns_none_on_exception() -> None:
    """_fetch_transaction returns None when the RPC call raises."""

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            raise RuntimeError("boom")

    parser = MeteoraDammInitializationParser(
        _RPC(), program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )
    assert await parser._fetch_transaction("sig") is None


@pytest.mark.asyncio
async def test_meteora_parser_infer_pool_state_requires_get_multiple_accounts() -> None:
    """Pool-state inference fails when RPC client lacks get_multiple_accounts()."""

    tx = {
        "transaction": {"message": {"accountKeys": ["A"], "instructions": []}},
        "meta": {
            "logMessages": ["Program log: Instruction: InitializePool"],
            "innerInstructions": [
                {
                    "instructions": [
                        {
                            "programId": METEORA_DAMM_V2_PROGRAM_DEFAULT,
                            "accounts": ["CAND"],
                        }
                    ]
                }
            ],
        },
    }

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            return tx

    parser = MeteoraDammInitializationParser(
        _RPC(), program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
    assert "pool state" in (res.error or "").lower()


def test_meteora_infer_initial_liquidity_parses_amounts_and_ignores_invalid_rows() -> (
    None
):
    """_infer_initial_liquidity extracts raw int amounts for base/quote vaults."""
    parser = MeteoraDammInitializationParser(
        rpc_client=None, program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )
    base_vault = "BASE_VAULT"
    quote_vault = "QUOTE_VAULT"
    tx = {
        "transaction": {"message": {"accountKeys": [base_vault, quote_vault]}},
        "meta": {
            "postTokenBalances": [
                {"accountIndex": 0, "uiTokenAmount": {"amount": "10"}},
                {"accountIndex": 1, "uiTokenAmount": {"amount": "20"}},
                # Invalid rows should be ignored
                {"accountIndex": 0, "uiTokenAmount": {"amount": None}},
                {"accountIndex": 0, "uiTokenAmount": {"amount": "nope"}},
            ]
        },
    }
    base_amt, quote_amt = parser._infer_initial_liquidity(tx, base_vault, quote_vault)
    assert base_amt == 10
    assert quote_amt == 20


@pytest.mark.asyncio
async def test_meteora_parser_missing_creator_wallet_fails(monkeypatch) -> None:
    """Parser should fail when creator wallet cannot be inferred after a successful decode."""
    pool_state = "POOL_STATE"
    tx = {
        "slot": 1,
        "blockTime": 1_700_000_000,
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "accountKeys": [],
                "instructions": [],
            },
        },
        "meta": {
            "logMessages": ["Program log: Instruction: InitializePool"],
            "innerInstructions": [
                {
                    "instructions": [
                        {
                            "programId": METEORA_DAMM_V2_PROGRAM_DEFAULT,
                            "accounts": [pool_state],
                        }
                    ]
                }
            ],
            "postTokenBalances": [],
        },
    }

    rpc = SimpleNamespace()
    rpc.call = AsyncMock(return_value=tx)

    pool_info = {
        "owner": METEORA_DAMM_V2_PROGRAM_DEFAULT,
        "data": [_b64_len(1112), "base64"],
    }
    rpc.get_multiple_accounts = AsyncMock(
        side_effect=lambda pubkeys, **_kwargs: {
            "context": {"slot": 1},
            "value": [pool_info if pk == pool_state else None for pk in pubkeys],
        }
    )

    import helios.parsers.meteora_damm_initialization as meteora_module

    monkeypatch.setattr(
        meteora_module,
        "parse_meteora_pool_state_b64",
        lambda _pool, _b64: SimpleNamespace(
            base_mint="B", quote_mint="Q", base_vault="BV", quote_vault="QV"
        ),
    )

    parser = MeteoraDammInitializationParser(
        rpc, program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
    assert "creator" in (res.error or "").lower()


@pytest.mark.asyncio
async def test_meteora_infer_pool_state_handles_rpc_errors_and_invalid_candidates() -> (
    None
):
    """_infer_pool_state_account returns None when candidates are invalid or RPC fails."""
    parser = MeteoraDammInitializationParser(
        rpc_client=None, program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )

    # No candidates => None
    assert (
        await parser._infer_pool_state_account(
            {
                "transaction": {"message": {"accountKeys": []}},
                "meta": {"innerInstructions": []},
            }
        )
        is None
    )

    # RPC client missing get_multiple_accounts => None
    rpc_no_gma = SimpleNamespace(call=AsyncMock())
    parser2 = MeteoraDammInitializationParser(
        rpc_no_gma, program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )
    tx = {
        "transaction": {"message": {"accountKeys": ["A"]}},
        "meta": {
            "innerInstructions": [
                {
                    "instructions": [
                        {
                            "programId": METEORA_DAMM_V2_PROGRAM_DEFAULT,
                            "accounts": ["CAND"],
                        }
                    ]
                }
            ]
        },
    }
    assert await parser2._infer_pool_state_account(tx) is None

    # get_multiple_accounts raises => None
    rpc_boom = SimpleNamespace(
        get_multiple_accounts=AsyncMock(side_effect=RuntimeError("boom"))
    )
    parser3 = MeteoraDammInitializationParser(
        rpc_boom, program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )
    assert await parser3._infer_pool_state_account(tx) is None

    # Wrong owner / wrong length / invalid base64 => None
    bad_info = {"owner": "OTHER", "data": [_b64_len(1112), "base64"]}
    wrong_len = {
        "owner": METEORA_DAMM_V2_PROGRAM_DEFAULT,
        "data": [_b64_len(10), "base64"],
    }
    invalid_b64 = {
        "owner": METEORA_DAMM_V2_PROGRAM_DEFAULT,
        "data": ["%%%bad%%%", "base64"],
    }
    rpc = SimpleNamespace(
        get_multiple_accounts=AsyncMock(
            return_value={
                "context": {"slot": 1},
                "value": [bad_info, wrong_len, invalid_b64],
            }
        )
    )
    parser4 = MeteoraDammInitializationParser(
        rpc, program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )
    tx2 = {
        "transaction": {"message": {"accountKeys": [123, "C1", "C2", "C3"]}},
        "meta": {
            "innerInstructions": [
                {
                    "instructions": [
                        {
                            "programId": METEORA_DAMM_V2_PROGRAM_DEFAULT,
                            "accounts": ["C1", "C2", "C3"],
                        }
                    ]
                }
            ]
        },
    }
    assert await parser4._infer_pool_state_account(tx2) is None


@pytest.mark.asyncio
async def test_meteora_decode_pool_state_returns_none_on_invalid_shapes(
    monkeypatch,
) -> None:
    """_decode_pool_state returns None on missing data or decoder exceptions."""
    pool_state = "POOL_STATE"

    # missing get_multiple_accounts attribute
    parser = MeteoraDammInitializationParser(
        rpc_client=SimpleNamespace(), program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )
    assert await parser._decode_pool_state(pool_state) is None

    # value[0] is None
    rpc = SimpleNamespace(
        get_multiple_accounts=AsyncMock(
            return_value={"context": {"slot": 1}, "value": [None]}
        )
    )
    parser2 = MeteoraDammInitializationParser(
        rpc, program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )
    assert await parser2._decode_pool_state(pool_state) is None

    # data_b64 not str
    rpc2 = SimpleNamespace(
        get_multiple_accounts=AsyncMock(
            return_value={"context": {"slot": 1}, "value": [{"data": [123]}]}
        )
    )
    parser3 = MeteoraDammInitializationParser(
        rpc2, program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )
    assert await parser3._decode_pool_state(pool_state) is None

    # decoder raises => None
    import helios.parsers.meteora_damm_initialization as meteora_module

    monkeypatch.setattr(
        meteora_module,
        "parse_meteora_pool_state_b64",
        lambda _pool, _b64: (_ for _ in ()).throw(RuntimeError("bad")),
    )
    rpc3 = SimpleNamespace(
        get_multiple_accounts=AsyncMock(
            return_value={
                "context": {"slot": 1},
                "value": [{"data": [_b64_len(1112), "base64"]}],
            }
        )
    )
    parser4 = MeteoraDammInitializationParser(
        rpc3, program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )
    assert await parser4._decode_pool_state(pool_state) is None


def test_meteora_extract_creator_wallet_fallbacks() -> None:
    """_extract_creator_wallet supports signer preference, legacy string keys, and empty keys."""
    parser = MeteoraDammInitializationParser(
        rpc_client=None, program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )

    assert (
        parser._extract_creator_wallet(
            {"transaction": {"message": {"accountKeys": []}}}
        )
        is None
    )
    assert (
        parser._extract_creator_wallet(
            {"transaction": {"message": {"accountKeys": ["CREATOR_STR"]}}}
        )
        == "CREATOR_STR"
    )
    assert (
        parser._extract_creator_wallet(
            {"transaction": {"message": {"accountKeys": [{"pubkey": "FIRST_DICT"}]}}}
        )
        == "FIRST_DICT"
    )
    assert (
        parser._extract_creator_wallet(
            {
                "transaction": {
                    "message": {
                        "accountKeys": [
                            {"pubkey": "S", "signer": True},
                            {"pubkey": "X"},
                        ]
                    }
                }
            }
        )
        == "S"
    )


@pytest.mark.asyncio
async def test_meteora_parser_open_time_falls_back_to_observed_timestamp(
    monkeypatch,
) -> None:
    """When blockTime is missing/invalid, open_time falls back to pipeline timestamp."""
    now = datetime.now(timezone.utc)
    pool_state = "POOL_STATE"
    tx = {
        "slot": 1,
        "blockTime": None,
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "accountKeys": [{"pubkey": "CREATOR", "signer": True}, pool_state],
                "instructions": [],
            },
        },
        "meta": {
            "logMessages": [
                "Program log: Instruction: InitializePoolWithDynamicConfig"
            ],
            "innerInstructions": [
                {
                    "instructions": [
                        {
                            "programId": METEORA_DAMM_V2_PROGRAM_DEFAULT,
                            "accounts": [pool_state],
                        }
                    ]
                }
            ],
            "postTokenBalances": [],
        },
    }

    pool_info = {
        "owner": METEORA_DAMM_V2_PROGRAM_DEFAULT,
        "data": [_b64_len(1112), "base64"],
    }
    rpc = SimpleNamespace(
        call=AsyncMock(return_value=tx),
        get_multiple_accounts=AsyncMock(
            side_effect=lambda pubkeys, **_kwargs: {
                "context": {"slot": 1},
                "value": [pool_info if pk == pool_state else None for pk in pubkeys],
            }
        ),
    )

    import helios.parsers.meteora_damm_initialization as meteora_module

    monkeypatch.setattr(
        meteora_module,
        "parse_meteora_pool_state_b64",
        lambda _pool, _b64: SimpleNamespace(
            base_mint="B", quote_mint="Q", base_vault="BV", quote_vault="QV"
        ),
    )

    parser = MeteoraDammInitializationParser(
        rpc, program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, now)
    assert res.success and res.pool is not None
    assert res.pool.open_time == now


@pytest.mark.asyncio
async def test_meteora_parser_decode_failure_returns_failed_result(monkeypatch) -> None:
    """Parser returns a decode error when pool state cannot be decoded."""
    pool_state = "POOL_STATE"
    tx = {
        "slot": 1,
        "blockTime": 1_700_000_000,
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "accountKeys": [{"pubkey": "CREATOR", "signer": True}, pool_state],
                "instructions": [],
            },
        },
        "meta": {
            "logMessages": ["Program log: Instruction: InitializePool"],
            "innerInstructions": [
                {
                    "instructions": [
                        {
                            "programId": METEORA_DAMM_V2_PROGRAM_DEFAULT,
                            "accounts": [pool_state],
                        }
                    ]
                }
            ],
            "postTokenBalances": [],
        },
    }

    # infer pool_state succeeds (valid length), but decode fails (data_b64 not str)
    infer_info = {
        "owner": METEORA_DAMM_V2_PROGRAM_DEFAULT,
        "data": [_b64_len(1112), "base64"],
    }
    decode_bad = {"owner": METEORA_DAMM_V2_PROGRAM_DEFAULT, "data": [123, "base64"]}

    async def _gma(pubkeys, **_kwargs):
        if pubkeys == [pool_state]:
            return {"context": {"slot": 1}, "value": [decode_bad]}
        return {
            "context": {"slot": 1},
            "value": [infer_info if pk == pool_state else None for pk in pubkeys],
        }

    rpc = SimpleNamespace(
        call=AsyncMock(return_value=tx),
        get_multiple_accounts=AsyncMock(side_effect=_gma),
    )

    parser = MeteoraDammInitializationParser(
        rpc, program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
    assert "decode" in (res.error or "").lower()


@pytest.mark.asyncio
async def test_meteora_infer_pool_state_skips_when_data_b64_not_str() -> None:
    """_infer_pool_state_account skips candidates where account data is not base64 text."""
    tx = {
        "transaction": {"message": {"accountKeys": ["C1"]}},
        "meta": {
            "innerInstructions": [
                {
                    "instructions": [
                        {
                            "programId": METEORA_DAMM_V2_PROGRAM_DEFAULT,
                            "accounts": ["C1"],
                        }
                    ]
                }
            ]
        },
    }
    bad = {"owner": METEORA_DAMM_V2_PROGRAM_DEFAULT, "data": [123, "base64"]}
    rpc = SimpleNamespace(
        get_multiple_accounts=AsyncMock(
            return_value={"context": {"slot": 1}, "value": [bad]}
        )
    )
    parser = MeteoraDammInitializationParser(
        rpc, program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )
    assert await parser._infer_pool_state_account(tx) is None


def test_meteora_infer_initial_liquidity_handles_bad_indices_and_key_types() -> None:
    """_infer_initial_liquidity ignores balances when account key lookup fails."""
    parser = MeteoraDammInitializationParser(
        rpc_client=None, program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT
    )
    tx = {
        "transaction": {"message": {"accountKeys": [123]}},
        "meta": {
            "postTokenBalances": [
                # invalid index => index_to_pubkey returns None
                {"accountIndex": -1, "uiTokenAmount": {"amount": "10"}},
                # unknown key type at index 0 => index_to_pubkey returns None
                {"accountIndex": 0, "uiTokenAmount": {"amount": "20"}},
            ]
        },
    }
    base_amt, quote_amt = parser._infer_initial_liquidity(
        tx, "BASE_VAULT", "QUOTE_VAULT"
    )
    assert base_amt == 0
    assert quote_amt == 0
