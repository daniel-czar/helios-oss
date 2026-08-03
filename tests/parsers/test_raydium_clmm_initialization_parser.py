from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from helios.constants import RAYDIUM_CLMM_PROGRAM_DEFAULT
from helios.constants import USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS
from helios.parsers.raydium_clmm_initialization import RaydiumClmmInitializationParser


def _load(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        pytest.skip("captured RPC evidence not distributed with this repository")
    return json.loads(p.read_text(encoding="utf-8"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path, pool_state, base_mint, quote_mint, base_vault, quote_vault, creator, base_amount, quote_amount",
    [
        (
            "dev/api_captures/rpc_evidence/raydium_clmm/init_samples/init_20251127T013734Z_wxzhBCyr1D.json",
            "HojkQoh7C91uL3CyczZHA15Tvgpb8sQJe1hKNZBtW3Mo",
            "7tBraAViYTtYpXJY5kEENJBgCuHPfsoXFbL5tLv7GKgk",
            "So11111111111111111111111111111111111111112",
            "DknXSMqA4brtZ5iSCz5SA6ANv89PAhbxgJrjr543XGQi",
            "5QRYEbi6NTjohyAvPipNsKSRtaZpoLiVq2Moirxmq3o4",
            "21E1nH433MAwGb96oZ8r2wt6nezLrmfNYngP8fdXZP9x",
            118_706_211_999_976,
            192_999_998_888,
        ),
        (
            "dev/api_captures/rpc_evidence/raydium_clmm/init_samples/init_20251127T013734Z_21PxTk5Yv8.json",
            "61jojhLoBxnnQVqw45hhzo1uith4rkZqTfAFkLVZvsHX",
            "H13PUY1GZuB3jS3f2hycRMeBB5NuGHEPnPYmx9MdAzt3",
            "So11111111111111111111111111111111111111112",
            "BD5jm7oAiYyqEMXjRxnaZqdc1BhTMiQwbxmSTFvgTdcg",
            "D8rJM7VU1nDvGiK5dVcHqcQ74gzpjXb6tZ6MChgXXjXu",
            "GqDGAgaXT1T168Hg7jGFJx3uPSiqit7HGJF2SFvH6hTk",
            99_999_999_999_980,
            189_999_998_987,
        ),
        (
            "dev/api_captures/rpc_evidence/raydium_clmm/init_samples/init_20251127T013734Z_2EFMLhxP72.json",
            "3m4WKhyuRtAMmf6muz7veCWTGfmF9uPn9s5BAGtahmPL",
            "En3cujRgUBt3DfrNKdbSQDXodgTRoU8RjeU1up69fybo",
            "So11111111111111111111111111111111111111112",
            "vbakqk949nvgh2FuyarGBG2caUNS4wZEer7zkGZM8Jd",
            "GxPc3yKenoPqn91EYVP2BcbjN2na8qHbJWVkiNhZNCLj",
            "12WDHC7x97J7LBGHzwojiTYFoAeMQ6QSgbVCuVxfvqg4",
            158_781_386_999_997,
            192_999_998_713,
        ),
    ],
)
async def test_clmm_parser_real_evidence_round_trip(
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
    """Integration-style tests using real Raydium CLMM CreatePool transactions."""
    tx_data = _load(path)
    sig = tx_data["transaction"]["signatures"][0]
    slot = int(tx_data["slot"])
    block_time = int(tx_data["blockTime"])

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            assert method == "getTransaction"
            return tx_data

    parser = RaydiumClmmInitializationParser(
        _RPC(), program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT
    )
    ts = datetime.now(timezone.utc)
    result = await parser.parse_transaction(sig, slot, ts)

    assert result.success and result.pool is not None
    pool = result.pool

    assert pool.pool_id == pool_state
    assert pool.program_id == RAYDIUM_CLMM_PROGRAM_DEFAULT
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
async def test_clmm_parser_requires_createpool_log() -> None:
    """Parser should fail when CreatePool log is absent."""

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

    parser = RaydiumClmmInitializationParser(
        _RPC(), program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
    assert "CreatePool" in (res.error or "")


@pytest.mark.asyncio
async def test_clmm_parser_fetch_failure_returns_failed_result() -> None:
    """Parser should fail cleanly when RPC transaction fetch fails."""

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            assert method == "getTransaction"
            return None

    parser = RaydiumClmmInitializationParser(
        _RPC(), program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
    assert "Failed to fetch" in (res.error or "")


@pytest.mark.asyncio
async def test_clmm_parser_requires_createpool_instruction() -> None:
    """Parser should fail when logs exist but no CreatePool instruction is found."""

    tx = {
        "slot": 1,
        "blockTime": 1_700_000_000,
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "accountKeys": [],
                "instructions": [
                    # Wrong program id
                    {"programId": "OTHER", "accounts": ["a", "b", "c"]},
                    # Correct program, but not enough accounts to infer pool_state
                    {"programId": RAYDIUM_CLMM_PROGRAM_DEFAULT, "accounts": ["a", "b"]},
                ],
            },
        },
        "meta": {"logMessages": ["Program log: Instruction: CreatePool"]},
    }

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            assert method == "getTransaction"
            return tx

    parser = RaydiumClmmInitializationParser(
        _RPC(), program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
    assert "instruction" in (res.error or "").lower()


@pytest.mark.asyncio
async def test_clmm_parser_requires_pool_owned_token_vaults() -> None:
    """Parser should fail if it cannot infer exactly two pool-owned vaults."""
    pool_state = "POOL_STATE"
    tx = {
        "slot": 1,
        "blockTime": 1_700_000_000,
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "accountKeys": [{"pubkey": pool_state, "signer": True}],
                "instructions": [
                    {
                        "programId": RAYDIUM_CLMM_PROGRAM_DEFAULT,
                        "accounts": ["x", "y", pool_state],
                    }
                ],
            },
        },
        "meta": {
            "logMessages": ["Program log: Instruction: CreatePool"],
            # Only one pool-owned vault => extraction returns (None, None)
            "postTokenBalances": [
                {
                    "owner": pool_state,
                    "accountIndex": 0,
                    "mint": WSOL_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "1"},
                }
            ],
        },
    }

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            assert method == "getTransaction"
            return tx

    parser = RaydiumClmmInitializationParser(
        _RPC(), program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
    assert "base/quote" in (res.error or "")


@pytest.mark.asyncio
async def test_clmm_parser_open_time_falls_back_to_observed_timestamp() -> None:
    """When blockTime is missing/invalid, open_time falls back to pipeline timestamp."""
    now = datetime.now(timezone.utc)
    pool_state = "POOL_STATE"
    base_vault = "BASE_VAULT"
    quote_vault = "QUOTE_VAULT"
    tx = {
        "slot": 1,
        "blockTime": None,
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "accountKeys": [
                    {"pubkey": "CREATOR", "signer": False},
                    base_vault,
                    quote_vault,
                ],
                "instructions": [
                    {
                        "programId": RAYDIUM_CLMM_PROGRAM_DEFAULT,
                        "accounts": ["x", "y", pool_state],
                    }
                ],
            },
        },
        "meta": {
            "logMessages": ["Program log: Instruction: CreatePool"],
            "postTokenBalances": [
                {
                    "owner": pool_state,
                    "accountIndex": 1,
                    "mint": "NOT_QUOTE",
                    "uiTokenAmount": {"amount": "10"},
                },
                {
                    "owner": pool_state,
                    "accountIndex": 2,
                    "mint": WSOL_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "20"},
                },
            ],
        },
    }

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            assert method == "getTransaction"
            return tx

    parser = RaydiumClmmInitializationParser(
        _RPC(), program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, now)
    assert res.success and res.pool is not None
    assert res.pool.open_time == now


@pytest.mark.asyncio
async def test_clmm_parser_creator_wallet_falls_back_to_first_key() -> None:
    """Creator wallet falls back to the first message key when no explicit signer is flagged."""
    now = datetime.now(timezone.utc)
    pool_state = "POOL_STATE"
    base_vault = "BASE_VAULT"
    quote_vault = "QUOTE_VAULT"
    tx = {
        "slot": 1,
        "blockTime": 1_700_000_000,
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "accountKeys": [
                    {"pubkey": "CREATOR_FALLBACK"},
                    {"pubkey": base_vault},
                    {"pubkey": quote_vault},
                ],
                "instructions": [
                    {
                        "programId": RAYDIUM_CLMM_PROGRAM_DEFAULT,
                        "accounts": ["x", "y", pool_state],
                    }
                ],
            },
        },
        "meta": {
            "logMessages": ["Program log: Instruction: CreatePool"],
            "postTokenBalances": [
                {
                    "owner": pool_state,
                    "accountIndex": 1,
                    "mint": "BASE_MINT",
                    "uiTokenAmount": {"amount": "10"},
                },
                {
                    "owner": pool_state,
                    "accountIndex": 2,
                    "mint": WSOL_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "20"},
                },
            ],
        },
    }

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            assert method == "getTransaction"
            return tx

    parser = RaydiumClmmInitializationParser(
        _RPC(), program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, now)
    assert res.success and res.pool is not None
    assert res.pool.creator_wallet == "CREATOR_FALLBACK"


@pytest.mark.asyncio
async def test_clmm_fetch_transaction_unwraps_result_field() -> None:
    """_fetch_transaction supports RPC responses that wrap payload in a 'result' key."""
    tx_payload = {"meta": {"logMessages": []}}

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            assert method == "getTransaction"
            return {"result": tx_payload}

    parser = RaydiumClmmInitializationParser(
        _RPC(), program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT
    )
    out = await parser._fetch_transaction("sig")
    assert out == tx_payload


@pytest.mark.asyncio
async def test_clmm_fetch_transaction_returns_none_on_error_or_exception() -> None:
    """_fetch_transaction returns None on RPC 'error' or raised exceptions."""

    class _RPCError:
        async def call(self, method, params):  # noqa: D401
            assert method == "getTransaction"
            return {"error": {"code": -1}}

    class _RPCBoom:
        async def call(self, method, params):  # noqa: D401
            raise RuntimeError("boom")

    parser = RaydiumClmmInitializationParser(
        _RPCError(), program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT
    )
    assert await parser._fetch_transaction("sig") is None

    parser2 = RaydiumClmmInitializationParser(
        _RPCBoom(), program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT
    )
    assert await parser2._fetch_transaction("sig") is None


def test_clmm_extract_pool_state_requires_third_account() -> None:
    """_extract_pool_state returns None when the third account is missing."""
    parser = RaydiumClmmInitializationParser(
        rpc_client=None, program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT
    )
    assert parser._extract_pool_state({"accounts": ["a", "b"]}) is None


def test_clmm_extract_pool_tokens_rejects_invalid_balance_rows() -> None:
    """_extract_pool_tokens ignores malformed token balance rows and returns (None, None) if not exactly two."""
    parser = RaydiumClmmInitializationParser(
        rpc_client=None, program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT
    )
    pool_state = "POOL_STATE"
    tx = {
        "transaction": {"message": {"accountKeys": ["A0", "A1"]}},
        "meta": {
            "postTokenBalances": [
                # owner mismatch
                {
                    "owner": "OTHER",
                    "accountIndex": 0,
                    "mint": WSOL_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "1"},
                },
                # invalid account index out of bounds
                {
                    "owner": pool_state,
                    "accountIndex": 999,
                    "mint": WSOL_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "1"},
                },
                # invalid amount
                {
                    "owner": pool_state,
                    "accountIndex": 0,
                    "mint": WSOL_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "nope"},
                },
            ]
        },
    }
    base, quote = parser._extract_pool_tokens(tx, pool_state)
    assert base is None and quote is None


@pytest.mark.asyncio
async def test_clmm_parser_rejects_when_both_mints_are_quote_tokens() -> None:
    """If both pool-owned mints are quote tokens, base cannot be inferred and parsing fails."""
    pool_state = "POOL_STATE"
    tx = {
        "slot": 1,
        "blockTime": 1_700_000_000,
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "accountKeys": [
                    {"pubkey": "CREATOR", "signer": True},
                    "VAULT1",
                    "VAULT2",
                ],
                "instructions": [
                    {
                        "programId": RAYDIUM_CLMM_PROGRAM_DEFAULT,
                        "accounts": ["x", "y", pool_state],
                    }
                ],
            },
        },
        "meta": {
            "logMessages": ["Program log: Instruction: CreatePool"],
            "postTokenBalances": [
                {
                    "owner": pool_state,
                    "accountIndex": 1,
                    "mint": WSOL_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "1"},
                },
                {
                    "owner": pool_state,
                    "accountIndex": 2,
                    "mint": USDC_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "2"},
                },
            ],
        },
    }

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            return tx

    parser = RaydiumClmmInitializationParser(
        _RPC(), program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
    assert "base/quote" in (res.error or "")


@pytest.mark.asyncio
async def test_clmm_parser_empty_pool_state_account_fails() -> None:
    """Empty string pool_state is treated as missing and parsing fails."""
    tx = {
        "slot": 1,
        "blockTime": 1_700_000_000,
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "accountKeys": [{"pubkey": "CREATOR", "signer": True}],
                "instructions": [
                    {
                        "programId": RAYDIUM_CLMM_PROGRAM_DEFAULT,
                        "accounts": ["x", "y", ""],
                    }
                ],
            },
        },
        "meta": {"logMessages": ["Program log: Instruction: CreatePool"]},
    }

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            return tx

    parser = RaydiumClmmInitializationParser(
        _RPC(), program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
    assert "pool state" in (res.error or "").lower()


@pytest.mark.asyncio
async def test_clmm_parser_missing_creator_wallet_fails() -> None:
    """Parser should fail when creator wallet cannot be inferred."""
    pool_state = "POOL_STATE"
    tx = {
        "slot": 1,
        "blockTime": 1_700_000_000,
        "transaction": {
            "signatures": ["sig"],
            "message": {
                # First key is an unknown type, so creator wallet inference returns None,
                # but token vault inference can still resolve indices 1 and 2.
                "accountKeys": [123, "VAULT1", "VAULT2"],
                "instructions": [
                    {
                        "programId": RAYDIUM_CLMM_PROGRAM_DEFAULT,
                        "accounts": ["x", "y", pool_state],
                    }
                ],
            },
        },
        "meta": {
            "logMessages": ["Program log: Instruction: CreatePool"],
            "postTokenBalances": [
                {
                    "owner": pool_state,
                    "accountIndex": 1,
                    "mint": "BASE_MINT",
                    "uiTokenAmount": {"amount": "1"},
                },
                {
                    "owner": pool_state,
                    "accountIndex": 2,
                    "mint": WSOL_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "2"},
                },
            ],
        },
    }

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            return tx

    parser = RaydiumClmmInitializationParser(
        _RPC(), program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
    assert "creator" in (res.error or "").lower()


def test_clmm_extract_creator_wallet_falls_back_to_first_key_str() -> None:
    """_extract_creator_wallet supports legacy message keys as strings."""
    parser = RaydiumClmmInitializationParser(
        rpc_client=None, program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT
    )
    tx = {"transaction": {"message": {"accountKeys": ["CREATOR_STR"]}}}
    assert parser._extract_creator_wallet(tx) == "CREATOR_STR"


def test_clmm_extract_pool_tokens_skips_missing_fields_and_unknown_key_types() -> None:
    """_extract_pool_tokens skips rows with missing fields and unknown accountKey entry types."""
    parser = RaydiumClmmInitializationParser(
        rpc_client=None, program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT
    )
    pool_state = "POOL_STATE"
    tx = {
        "transaction": {"message": {"accountKeys": [123, "A1"]}},
        "meta": {
            "postTokenBalances": [
                # Missing amount_raw
                {
                    "owner": pool_state,
                    "accountIndex": 1,
                    "mint": WSOL_MINT_ADDRESS,
                    "uiTokenAmount": {},
                },
                # Unknown accountKeys entry type at index 0 => index_to_pubkey(None)
                {
                    "owner": pool_state,
                    "accountIndex": 0,
                    "mint": "BASE_MINT",
                    "uiTokenAmount": {"amount": "1"},
                },
            ]
        },
    }
    base, quote = parser._extract_pool_tokens(tx, pool_state)
    assert base is None and quote is None
