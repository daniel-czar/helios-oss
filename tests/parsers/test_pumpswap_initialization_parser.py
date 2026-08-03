from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from helios.constants import PUMPSWAP_AMM_PROGRAM_DEFAULT
from helios.constants import USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS
from helios.parsers.pumpswap_initialization import PumpswapInitializationParser


@pytest.mark.asyncio
async def test_pumpswap_parser_requires_createpool_log() -> None:
    """Parser should fail when CreatePool log is absent."""
    program_id = PUMPSWAP_AMM_PROGRAM_DEFAULT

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

    parser = PumpswapInitializationParser(_RPC(), program_id=program_id)
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
    assert "CreatePool" in (res.error or "")


def _load_evidence(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        pytest.skip("captured RPC evidence not distributed with this repository")
    return json.loads(p.read_text(encoding="utf-8"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path, pool_state, base_mint, quote_mint, base_vault, quote_vault, lp_mint, creator, base_amount, quote_amount",
    [
        (
            "dev/api_captures/rpc_evidence/pumpswap/init_samples/init_20251127T005348Z_348sKcLxDJ.json",
            "4k4CAsxmW7GyWRiPBKZaG1ESqfHz78275BLMdfsMKRUb",
            "HF5RpXL1kgKavw8EYr9w6L7YgzSM3iFuuw3CMabtnjNn",
            "So11111111111111111111111111111111111111112",
            "FPGWGuJthxdDQRybmiWizyoaSaLNEwvFTqQ52Jqf3NBf",
            "DgAZhcQMj4DePCgbHzVP3dtg6nEez2WUZ22TA4hSVe31",
            "4AuYqnt648GtJtBK3GCxFhxDwZKapGGviNv3Pv9jgWFp",
            "yPXTRaMTyEjkpNPq246Zwkz635FrEZHnY3CYjqUxsYq",
            1_000_000_000_000_000,
            900_000_000_000,
        ),
        (
            "dev/api_captures/rpc_evidence/pumpswap/init_samples/init_20251127T005348Z_4A9vsUGpQW.json",
            "Gvtap11QTCLPdABXYQwgRPNJFTkpP6NhhGTxq5xYoXTm",
            "4U3Qe7H2wmkYytWp9QiwLfpuA5nyTfAsbr1gGfg3xnFP",
            "So11111111111111111111111111111111111111112",
            "ASQSWyvR2u4ou3YYiVvzjwd5MXjcaHGwS1AsFut17nXN",
            "5bSsRDGvszcb1HfjN41JU2wN93tuA59aLVWaFVPncaXK",
            "Dy7MEiLfPetmuat4fXbeKccLYCcYMg3h46ZJjkV5rHBi",
            "GMvxGS1Evs7NUqZRy6rfcxBZiuewHpT7vLp4rYxcnyjC",
            50_000_000_000_000,
            22_000_000_000,
        ),
        (
            "dev/api_captures/rpc_evidence/pumpswap/init_samples/init_20251127T005348Z_4BJhoVJ1im.json",
            "DMAFL613XTipuA3jFNYczavWT7XsiYf9cR3qmRMZQhB6",
            "9AvytnUKsLxPxFHFqS6VLxaxt5p6BhYNr53SD2Chpump",
            "So11111111111111111111111111111111111111112",
            "43NenkYcsytVSQJpJ2MhuSw4k5F9ndvjR6yXb2YXhj3a",
            "3oWgKaCQ1mLyjiEQSDVrQnfs3KTEzH1kLpbP7iK8YL1G",
            "CcAPw6LQq6h4Qwvj2M4eVV3UFqRv1XseXPYyDBM2UsRA",
            "BnnNJJgy9w2MLQ9XBKJKG9FQa2r9qdW7u5VpzEkwUcc3",
            206_778_309_968_848,
            85_040_388_260,
        ),
    ],
)
async def test_pumpswap_parser_real_evidence_round_trip(
    path: str,
    pool_state: str,
    base_mint: str,
    quote_mint: str,
    base_vault: str,
    quote_vault: str,
    lp_mint: str,
    creator: str,
    base_amount: int,
    quote_amount: int,
) -> None:
    """Integration-style tests using real Pump.fun init tx JSON."""
    tx_data = _load_evidence(path)
    sig = tx_data["transaction"]["signatures"][0]
    slot = int(tx_data["slot"])
    block_time = int(tx_data["blockTime"])

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            assert method == "getTransaction"
            return tx_data

    parser = PumpswapInitializationParser(
        _RPC(), program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT
    )
    ts = datetime.now(timezone.utc)
    result = await parser.parse_transaction(sig, slot, ts)

    assert result.success and result.pool is not None
    pool = result.pool

    assert pool.pool_id == pool_state
    assert pool.program_id == PUMPSWAP_AMM_PROGRAM_DEFAULT
    assert pool.base_mint == base_mint
    assert pool.quote_mint == quote_mint
    assert pool.base_vault == base_vault
    assert pool.quote_vault == quote_vault
    assert pool.lp_mint == lp_mint
    assert pool.creator_wallet == creator
    assert pool.init_base_amount == base_amount
    assert pool.init_quote_amount == quote_amount
    assert int(pool.open_time.replace(tzinfo=timezone.utc).timestamp()) == block_time
    assert pool.creation_fee == Decimal(0)


@pytest.mark.asyncio
async def test_pumpswap_parser_fetch_failure_returns_failed_result() -> None:
    """Parser should fail cleanly when RPC transaction fetch fails."""

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            assert method == "getTransaction"
            return None

    parser = PumpswapInitializationParser(
        _RPC(), program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
    assert "Failed to fetch" in (res.error or "")


@pytest.mark.asyncio
async def test_pumpswap_parser_requires_createpool_instruction() -> None:
    """Parser should fail when logs exist but no create-pool instruction is found."""
    tx = {
        "slot": 1,
        "blockTime": 1_700_000_000,
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "accountKeys": [],
                "instructions": [
                    {"programId": "OTHER", "accounts": ["a"]},
                    {"programId": "ANOTHER", "accounts": ["b"]},
                ],
            },
        },
        "meta": {"logMessages": ["Program log: Instruction: CreatePool"]},
    }

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            return tx

    parser = PumpswapInitializationParser(
        _RPC(), program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
    assert "instruction" in (res.error or "").lower()


@pytest.mark.asyncio
async def test_pumpswap_parser_requires_pool_owned_vaults() -> None:
    """Parser should fail when it cannot infer base/quote vaults from postTokenBalances."""
    pool_state = "POOL_STATE"
    tx = {
        "slot": 1,
        "blockTime": 1_700_000_000,
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "accountKeys": [pool_state],
                "instructions": [
                    {
                        "programId": PUMPSWAP_AMM_PROGRAM_DEFAULT,
                        "accounts": [pool_state],
                    }
                ],
            },
        },
        "meta": {
            "logMessages": ["Program log: Instruction: CreatePool"],
            "postTokenBalances": [],
        },
    }

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            return tx

    parser = PumpswapInitializationParser(
        _RPC(), program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
    assert "base/quote" in (res.error or "")


@pytest.mark.asyncio
async def test_pumpswap_parser_rejects_when_both_mints_are_quote_tokens() -> None:
    """If both pool-owned mints are quote tokens, base cannot be inferred and parsing fails."""
    pool_state = "POOL_STATE"
    tx = {
        "slot": 1,
        "blockTime": 1_700_000_000,
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "accountKeys": ["CREATOR", "VAULT1", "VAULT2"],
                "instructions": [
                    {
                        "programId": PUMPSWAP_AMM_PROGRAM_DEFAULT,
                        "accounts": [pool_state],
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

    parser = PumpswapInitializationParser(
        _RPC(), program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
    assert "base/quote" in (res.error or "")


@pytest.mark.asyncio
async def test_pumpswap_parser_requires_lp_mint_unique() -> None:
    """Parser should fail when LP mint inference is ambiguous."""
    now = datetime.now(timezone.utc)
    pool_state = "POOL_STATE"
    tx = {
        "slot": 1,
        "blockTime": 1_700_000_000,
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "accountKeys": ["CREATOR", "BASE_VAULT", "QUOTE_VAULT"],
                "instructions": [
                    {
                        "programId": PUMPSWAP_AMM_PROGRAM_DEFAULT,
                        "accounts": [pool_state],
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
            "innerInstructions": [
                {
                    "instructions": [
                        {
                            "parsed": {
                                "type": "initializeMint2",
                                "info": {"mint": "LP1"},
                            }
                        },
                        {
                            "parsed": {
                                "type": "initializeMint2",
                                "info": {"mint": "LP2"},
                            }
                        },
                    ]
                }
            ],
        },
    }

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            return tx

    parser = PumpswapInitializationParser(
        _RPC(), program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, now)
    assert not res.success
    assert "LP mint" in (res.error or "")


@pytest.mark.asyncio
async def test_pumpswap_parser_creator_wallet_falls_back_to_first_key() -> None:
    """Creator wallet falls back to the first message key when no signer is flagged."""
    now = datetime.now(timezone.utc)
    pool_state = "POOL_STATE"
    tx = {
        "slot": 1,
        "blockTime": None,
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "accountKeys": [
                    {"pubkey": "CREATOR_FALLBACK"},
                    "BASE_VAULT",
                    "QUOTE_VAULT",
                ],
                "instructions": [
                    {
                        "programId": PUMPSWAP_AMM_PROGRAM_DEFAULT,
                        "accounts": [pool_state],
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
            "innerInstructions": [
                {
                    "instructions": [
                        {"parsed": {"type": "initializeMint2", "info": {"mint": "LP"}}}
                    ]
                }
            ],
        },
    }

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            return tx

    parser = PumpswapInitializationParser(
        _RPC(), program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, now)
    assert res.success and res.pool is not None
    assert res.pool.creator_wallet == "CREATOR_FALLBACK"
    assert res.pool.open_time == now


def test_pumpswap_extract_lp_mint_requires_exactly_one() -> None:
    """_extract_lp_mint returns None unless exactly one initializeMint2 mint is observed."""
    parser = PumpswapInitializationParser(
        rpc_client=None, program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT
    )

    assert parser._extract_lp_mint({"meta": {"innerInstructions": []}}) is None
    assert (
        parser._extract_lp_mint(
            {
                "meta": {
                    "innerInstructions": [
                        {
                            "instructions": [
                                {
                                    "parsed": {
                                        "type": "initializeMint2",
                                        "info": {"mint": "LP1"},
                                    }
                                },
                                {
                                    "parsed": {
                                        "type": "initializeMint2",
                                        "info": {"mint": "LP2"},
                                    }
                                },
                            ]
                        }
                    ]
                }
            }
        )
        is None
    )
    assert (
        parser._extract_lp_mint(
            {
                "meta": {
                    "innerInstructions": [
                        {
                            "instructions": [
                                {
                                    "parsed": {
                                        "type": "initializeMint2",
                                        "info": {"mint": "LP"},
                                    }
                                }
                            ]
                        }
                    ]
                }
            }
        )
        == "LP"
    )


@pytest.mark.asyncio
async def test_pumpswap_parser_falls_back_to_creator_balance_for_lp_mint_on_cached_history_shape() -> (
    None
):
    """Cached Helius history payloads use compiled instructions and omit parsed initializeMint2 rows."""
    tx = {
        "slot": 416330018,
        "blockTime": 1777423222,
        "transaction": {
            "signatures": [
                "5FPz7nbvF6MUV7duFgbKzqfWNPevHn41hYLxH5dwWgpDmeAHdVsHFbXQiXuziJsFVLobg1yGc71gtFsvnnPfCST8"
            ],
            "message": {
                "accountKeys": [
                    "69qRYHDTTHSZWiVi7yegnTq3WBh4YcwgFQi2fQ6DMg4o",
                    "12VDtpMGpsHXyEyFAm1do6xf2YzDNiUX6YVF7qSzbVVY",
                    "6sFMm5NJ2VjF9MBKJMF7KYNPbgpgByQMeQ6j2pBZ2oQk",
                    "7y2pRXF4VY1z4ToEGyRRBLCCqLTsxMBBBgMi1vJb35bA",
                    "d3EmvGJ9tWJSTjT1nqM4xKqKkduN2Qmc4FkuwA3zFp9",
                    "Ee7RPS4CGPXRgJeQMMH9oDbrFxDF5W3CC2jSkKLs6nHy",
                    "EuS8M7323yi41buKo64SzJeBbxXexS7a1z8ZMwpRAxma",
                    "GXDuQnekcHJtsUCrsYtyEw1yByavhPbk3GQHGvPxrAUg",
                    "11111111111111111111111111111111",
                    "ADyA8hdefvWN2dbGGWFotbzWxrAvLW83WG6QCVXvJKqw",
                    "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL",
                    "ComputeBudget111111111111111111111111111111",
                    "E42M49o99b4JpysyPXng7S6MBfhbC2DYsK4tvjoipump",
                    "GS4CU59F31iL7aR2Q8zVS8DRrcRnXX1yjQ66TqNVQnaR",
                    "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA",
                    "So11111111111111111111111111111111111111112",
                    "SysvarRent111111111111111111111111111111111",
                    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
                ],
                "instructions": [
                    {
                        "programIdIndex": 14,
                        "accounts": [
                            6,
                            9,
                            0,
                            15,
                            12,
                            4,
                            7,
                            5,
                            1,
                            3,
                            2,
                            8,
                            18,
                            17,
                            18,
                            10,
                            13,
                            14,
                        ],
                    }
                ],
            },
        },
        "meta": {
            "logMessages": [
                "Program pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA invoke [1]",
                "Program log: Instruction: CreatePool",
            ],
            "postTokenBalances": [
                {
                    "accountIndex": 1,
                    "mint": "d3EmvGJ9tWJSTjT1nqM4xKqKkduN2Qmc4FkuwA3zFp9",
                    "owner": "69qRYHDTTHSZWiVi7yegnTq3WBh4YcwgFQi2fQ6DMg4o",
                    "uiTokenAmount": {"amount": "160858101719"},
                },
                {
                    "accountIndex": 2,
                    "mint": "E42M49o99b4JpysyPXng7S6MBfhbC2DYsK4tvjoipump",
                    "owner": "EuS8M7323yi41buKo64SzJeBbxXexS7a1z8ZMwpRAxma",
                    "uiTokenAmount": {"amount": "500000000000"},
                },
                {
                    "accountIndex": 3,
                    "mint": WSOL_MINT_ADDRESS,
                    "owner": "EuS8M7323yi41buKo64SzJeBbxXexS7a1z8ZMwpRAxma",
                    "uiTokenAmount": {"amount": "51750657842"},
                },
            ],
            "innerInstructions": [
                {
                    "instructions": [
                        {
                            "programIdIndex": 17,
                            "accounts": [15],
                            "data": "84eT",
                            "stackHeight": 2,
                        }
                    ]
                }
            ],
        },
    }

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            assert method == "getTransaction"
            return tx

    parser = PumpswapInitializationParser(
        _RPC(), program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT
    )
    signature = "5FPz7nbvF6MUV7duFgbKzqfWNPevHn41hYLxH5dwWgpDmeAHdVsHFbXQiXuziJsFVLobg1yGc71gtFsvnnPfCST8"
    slot = 416330018
    res = await parser.parse_transaction(
        signature,
        slot,
        datetime.now(timezone.utc),
    )

    assert res.success and res.pool is not None
    assert res.pool.pool_id == "EuS8M7323yi41buKo64SzJeBbxXexS7a1z8ZMwpRAxma"
    assert res.pool.creator_wallet == "69qRYHDTTHSZWiVi7yegnTq3WBh4YcwgFQi2fQ6DMg4o"
    assert res.pool.lp_mint == "d3EmvGJ9tWJSTjT1nqM4xKqKkduN2Qmc4FkuwA3zFp9"


@pytest.mark.asyncio
async def test_pumpswap_fetch_transaction_returns_none_on_error_or_exception() -> None:
    """_fetch_transaction returns None on RPC 'error' or raised exceptions."""

    class _RPCError:
        async def call(self, method, params):  # noqa: D401
            return {"error": {"code": -1}}

    class _RPCBoom:
        async def call(self, method, params):  # noqa: D401
            raise RuntimeError("boom")

    parser = PumpswapInitializationParser(
        _RPCError(), program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT
    )
    assert await parser._fetch_transaction("sig") is None

    parser2 = PumpswapInitializationParser(
        _RPCBoom(), program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT
    )
    assert await parser2._fetch_transaction("sig") is None


@pytest.mark.asyncio
async def test_pumpswap_parser_missing_creator_wallet_fails() -> None:
    """Parser should fail when creator wallet cannot be inferred."""
    now = datetime.now(timezone.utc)
    pool_state = "POOL_STATE"
    tx = {
        "slot": 1,
        "blockTime": 1_700_000_000,
        "transaction": {
            "signatures": ["sig"],
            "message": {
                # First key is an unknown type, so creator wallet inference returns None,
                # but token vault inference can still resolve indices 1 and 2.
                "accountKeys": [123, "BASE_VAULT", "QUOTE_VAULT"],
                "instructions": [
                    {
                        "programId": PUMPSWAP_AMM_PROGRAM_DEFAULT,
                        "accounts": [pool_state],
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
            "innerInstructions": [
                {
                    "instructions": [
                        {"parsed": {"type": "initializeMint2", "info": {"mint": "LP"}}}
                    ]
                }
            ],
        },
    }

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            return tx

    parser = PumpswapInitializationParser(
        _RPC(), program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, now)
    assert not res.success
    assert "creator" in (res.error or "").lower()


def test_pumpswap_extract_creator_wallet_falls_back_to_first_key_str() -> None:
    """_extract_creator_wallet supports legacy message keys as strings."""
    parser = PumpswapInitializationParser(
        rpc_client=None, program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT
    )
    tx = {"transaction": {"message": {"accountKeys": ["CREATOR_STR"]}}}
    assert parser._extract_creator_wallet(tx) == "CREATOR_STR"


def test_pumpswap_extract_pool_tokens_handles_invalid_rows_and_debug_exceptions(
    monkeypatch,
) -> None:
    """_extract_pool_tokens skips malformed rows and swallows logger.debug failures."""
    parser = PumpswapInitializationParser(
        rpc_client=None, program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT
    )
    pool_state = "POOL_STATE"

    import helios.parsers.pumpswap_initialization as pumpswap_module

    def _boom(*_args, **_kwargs):
        raise RuntimeError("log failed")

    monkeypatch.setattr(pumpswap_module.logger, "debug", _boom)

    tx = {
        "transaction": {"message": {"accountKeys": [123, "V1", "V2"]}},
        "meta": {
            "postTokenBalances": [
                # invalid accountKey entry type -> index_to_pubkey returns None
                {
                    "owner": pool_state,
                    "accountIndex": 0,
                    "mint": WSOL_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "1"},
                },
                # both quote mints -> base=None, triggers debug try/except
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
                # missing fields ignored
                {
                    "owner": pool_state,
                    "accountIndex": 1,
                    "mint": None,
                    "uiTokenAmount": {"amount": "1"},
                },
            ]
        },
    }
    base, quote = parser._extract_pool_tokens(tx, pool_state)
    assert base is None
    assert quote is not None


def test_pumpswap_extract_pool_tokens_skips_invalid_indices_and_amounts() -> None:
    """_extract_pool_tokens skips invalid accountIndex values and non-int amounts."""
    parser = PumpswapInitializationParser(
        rpc_client=None, program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT
    )
    pool_state = "POOL_STATE"
    tx = {
        "transaction": {"message": {"accountKeys": ["V1", "V2"]}},
        "meta": {
            "postTokenBalances": [
                # invalid index => skipped
                {
                    "owner": pool_state,
                    "accountIndex": -1,
                    "mint": WSOL_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "1"},
                },
                # invalid amount => skipped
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
async def test_pumpswap_parser_infers_pool_state_when_not_first_instruction_account() -> (
    None
):
    """Parser can recover indirect PumpSwap creation shapes from pool-owned balances."""
    now = datetime.now(timezone.utc)
    pool_state = "POOL_STATE"
    tx = {
        "slot": 1,
        "blockTime": 1_700_000_000,
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "accountKeys": [
                    {"pubkey": "CREATOR", "signer": True},
                    "UNUSED_1",
                    "UNUSED_2",
                    "UNUSED_3",
                    "UNUSED_4",
                    "UNUSED_5",
                    "UNUSED_6",
                    "UNUSED_7",
                    "UNUSED_8",
                    "UNUSED_9",
                    "UNUSED_10",
                    "UNUSED_11",
                    "UNUSED_12",
                    "UNUSED_13",
                    "UNUSED_14",
                    "BASE_VAULT",
                    "QUOTE_VAULT",
                ],
                "instructions": [
                    {"programId": "OTHER", "accounts": ["x"]},
                    {
                        "programId": "PUMP_FUN_LAUNCH_PROGRAM",
                        "accounts": [
                            "NOT_POOL",
                            "OTHER_ACCOUNT",
                            PUMPSWAP_AMM_PROGRAM_DEFAULT,
                            pool_state,
                        ],
                    },
                ],
            },
        },
        "meta": {
            "logMessages": ["Program log: Instruction: CreatePool"],
            "postTokenBalances": [
                {
                    "owner": "SOMEONE_ELSE",
                    "accountIndex": 1,
                    "mint": "BASE_MINT",
                    "uiTokenAmount": {"amount": "10"},
                },
                {
                    "owner": pool_state,
                    "accountIndex": 15,
                    "mint": "BASE_MINT",
                    "uiTokenAmount": {"amount": "1"},
                },
                {
                    "owner": pool_state,
                    "accountIndex": 16,
                    "mint": WSOL_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "2"},
                },
            ],
            "innerInstructions": [
                {
                    "instructions": [
                        {"parsed": {"type": "initializeMint2", "info": {"mint": "LP"}}}
                    ]
                }
            ],
        },
    }

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            return tx

    parser = PumpswapInitializationParser(
        _RPC(), program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, now)

    assert res.success and res.pool is not None
    assert res.pool.pool_id == pool_state
    assert res.pool.base_vault == "BASE_VAULT"
    assert res.pool.quote_vault == "QUOTE_VAULT"
    assert res.pool.creator_wallet == "CREATOR"
