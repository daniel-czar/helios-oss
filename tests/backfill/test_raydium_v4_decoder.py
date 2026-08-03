"""
Unit tests for `helios.backfill.decoders.raydium_v4`.

Focus: vault-delta amount derivation (preferred), safe ray_log fallback, and
post-swap reserve extraction.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from helios.schemas.volume import InstructionType, SwapDirection
from helios.backfill.decoders.raydium_v4 import RaydiumV4SwapDecoder
from helios.constants import (
    RAYDIUM_V4_PROGRAM_DEFAULT,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)


@dataclass(frozen=True)
class _FakeInstruction:
    instruction_type: InstructionType


@dataclass(frozen=True)
class _FakeLogEntry:
    direction: SwapDirection


@pytest.fixture
def decoder() -> RaydiumV4SwapDecoder:
    return RaydiumV4SwapDecoder(
        pool_id="POOL",
        base_mint="BASE",
        quote_mint="QUOTE",
        base_decimals=9,
        quote_decimals=6,
        base_vault="BASE_VAULT",
        quote_vault="QUOTE_VAULT",
    )


class TestParseSwap:
    def test_parse_swap_returns_none_when_no_ray_log_entries(
        self, decoder: RaydiumV4SwapDecoder
    ) -> None:
        """Returns None when ray_log parsing produces no swap entries."""
        tx = {
            "slot": 1,
            "blockTime": 1704067200,
            "transaction": {
                "signatures": ["SIG"],
                "message": {
                    "accountKeys": [{"pubkey": "TRADER"}, "BASE_VAULT", "QUOTE_VAULT"],
                    "instructions": [
                        {
                            "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                            "accounts": ["POOL"],
                            "data": "BASE64",
                        }
                    ],
                },
            },
            "meta": {"logMessages": ["ray_log"]},
        }

        with (
            patch.object(
                decoder._instr,
                "parse_base64",
                return_value=_FakeInstruction(InstructionType.SWAP_BASE_IN),
            ),
            patch.object(decoder._ray, "extract_from_logs", return_value=[]),
        ):
            assert decoder.parse_swap(tx) is None

    def test_parse_swap_skips_when_blocktime_missing(
        self, decoder: RaydiumV4SwapDecoder
    ) -> None:
        """Backfill requires deterministic timestamps; skip swaps with missing blockTime."""
        entry = _FakeLogEntry(direction=SwapDirection.BASE_TO_QUOTE)
        tx = {
            "slot": 1,
            "blockTime": None,
            "transaction": {
                "signatures": ["SIG"],
                "message": {
                    "accountKeys": [{"pubkey": "TRADER"}],
                    "instructions": [{"data": "BASE64"}],
                },
            },
            "meta": {"logMessages": ["ray_log"]},
        }

        with (
            patch.object(decoder._ray, "extract_from_logs", return_value=[entry]),
            patch.object(decoder._ray, "get_actual_amounts", return_value=(1, 2)),
            patch.object(
                decoder._ray, "get_direction_tokens", return_value=("base", "quote")
            ),
            patch.object(
                decoder._instr,
                "parse_base64",
                return_value=_FakeInstruction(InstructionType.SWAP_BASE_IN),
            ),
        ):
            assert decoder.parse_swap(tx) is None

    def test_parse_swap_returns_none_when_meta_err_set(
        self, decoder: RaydiumV4SwapDecoder
    ) -> None:
        tx = {
            "slot": 1,
            "blockTime": 1704067200,
            "transaction": {
                "signatures": ["SIG"],
                "message": {
                    "accountKeys": ["TRADER", "BASE_VAULT", "QUOTE_VAULT"],
                    "instructions": [
                        {
                            "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                            "accounts": ["POOL"],
                            "data": "BASE64",
                        }
                    ],
                },
            },
            "meta": {
                "err": {"InstructionError": [0, "Custom"]},
                "preTokenBalances": [
                    {
                        "accountIndex": 1,
                        "mint": "BASE",
                        "uiTokenAmount": {"amount": "1"},
                    },
                    {
                        "accountIndex": 2,
                        "mint": "QUOTE",
                        "uiTokenAmount": {"amount": "1"},
                    },
                ],
                "postTokenBalances": [
                    {
                        "accountIndex": 1,
                        "mint": "BASE",
                        "uiTokenAmount": {"amount": "2"},
                    },
                    {
                        "accountIndex": 2,
                        "mint": "QUOTE",
                        "uiTokenAmount": {"amount": "0"},
                    },
                ],
            },
        }

        assert decoder.parse_swap(tx) is None

    def test_parse_swap_returns_none_when_one_leg_has_zero_delta(
        self, decoder: RaydiumV4SwapDecoder
    ) -> None:
        tx = {
            "slot": 1,
            "blockTime": 1704067200,
            "transaction": {
                "signatures": ["SIG"],
                "message": {
                    "accountKeys": ["TRADER", "BASE_VAULT", "QUOTE_VAULT"],
                    "instructions": [
                        {
                            "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                            "accounts": ["POOL"],
                            "data": "BASE64",
                        }
                    ],
                },
            },
            "meta": {
                "preTokenBalances": [
                    {
                        "accountIndex": 1,
                        "mint": "BASE",
                        "uiTokenAmount": {"amount": "100"},
                    },
                    {
                        "accountIndex": 2,
                        "mint": "QUOTE",
                        "uiTokenAmount": {"amount": "500"},
                    },
                ],
                "postTokenBalances": [
                    {
                        "accountIndex": 1,
                        "mint": "BASE",
                        "uiTokenAmount": {"amount": "150"},
                    },
                    {
                        "accountIndex": 2,
                        "mint": "QUOTE",
                        "uiTokenAmount": {"amount": "500"},
                    },
                ],
            },
        }

        with patch.object(
            decoder._ray,
            "extract_from_logs",
            side_effect=AssertionError("ray_log should not be used"),
        ):
            assert decoder.parse_swap(tx) is None

    def test_parse_swap_supports_index_based_inner_instruction_shapes(
        self, decoder: RaydiumV4SwapDecoder
    ) -> None:
        tx = {
            "slot": 1,
            "blockTime": 1704067200,
            "transaction": {
                "signatures": ["SIG"],
                "message": {
                    "accountKeys": [
                        "FEE",
                        RAYDIUM_V4_PROGRAM_DEFAULT,
                        "POOL",
                        "BASE_VAULT",
                        "QUOTE_VAULT",
                    ],
                    "instructions": [],
                },
            },
            "meta": {
                "innerInstructions": [
                    {
                        "index": 0,
                        "instructions": [
                            {"programIdIndex": 1, "accounts": [2], "data": "not-base64"}
                        ],
                    }
                ],
                "preTokenBalances": [
                    {
                        "accountIndex": 3,
                        "mint": "BASE",
                        "uiTokenAmount": {"amount": "100"},
                    },
                    {
                        "accountIndex": 4,
                        "mint": "QUOTE",
                        "uiTokenAmount": {"amount": "500"},
                    },
                ],
                "postTokenBalances": [
                    {
                        "accountIndex": 3,
                        "mint": "BASE",
                        "uiTokenAmount": {"amount": "150"},
                    },
                    {
                        "accountIndex": 4,
                        "mint": "QUOTE",
                        "uiTokenAmount": {"amount": "400"},
                    },
                ],
            },
        }

        swap = decoder.parse_swap(tx)
        assert swap is not None
        assert swap.input_amount_raw == 50
        assert swap.output_amount_raw == 100

    def test_parse_swap_happy_path_computes_amounts_and_uses_instruction_type(
        self, decoder: RaydiumV4SwapDecoder
    ) -> None:
        """Builds SwapTransaction with vault-delta amounts (preferred) and correct instruction type."""
        tx = {
            "slot": 123,
            "blockTime": 1704067200,
            "transaction": {
                "signatures": ["SIG"],
                "message": {
                    "accountKeys": [{"pubkey": "TRADER"}, "BASE_VAULT", "QUOTE_VAULT"],
                    "instructions": [
                        {
                            "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                            "accounts": ["POOL"],
                            "data": "BASE64",
                        }
                    ],
                },
            },
            "meta": {
                "logMessages": ["ray_log", "ray_log: extra"],
                "preTokenBalances": [
                    {
                        "accountIndex": 1,
                        "mint": "BASE",
                        "uiTokenAmount": {"amount": "10000000000"},
                    },
                    {
                        "accountIndex": 2,
                        "mint": "QUOTE",
                        "uiTokenAmount": {"amount": "1000000"},
                    },
                ],
                "postTokenBalances": [
                    {
                        "accountIndex": 1,
                        "mint": "BASE",
                        "uiTokenAmount": {"amount": "12000000000"},
                    },
                    {
                        "accountIndex": 2,
                        "mint": "QUOTE",
                        "uiTokenAmount": {"amount": "500000"},
                    },
                ],
            },
        }

        with (
            patch.object(
                decoder._ray,
                "extract_from_logs",
                side_effect=AssertionError("ray_log should not be used"),
            ),
            patch.object(
                decoder._instr,
                "parse_base64",
                return_value=_FakeInstruction(InstructionType.SWAP_BASE_OUT),
            ),
        ):
            swap = decoder.parse_swap(tx)

        assert swap is not None
        assert swap.signature == "SIG"
        assert swap.slot == 123
        assert swap.timestamp == datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
        assert swap.pool_id == "POOL"
        assert swap.instruction_type == InstructionType.SWAP_BASE_OUT

        assert swap.direction == SwapDirection.BASE_TO_QUOTE
        assert swap.input_token == "base"
        assert swap.output_token == "quote"

        assert swap.input_amount_raw == 2_000_000_000
        assert swap.output_amount_raw == 500_000
        assert swap.input_amount_ui == Decimal("2")
        assert swap.output_amount_ui == Decimal("0.5")

        assert swap.trader_wallet == "TRADER"
        assert swap.pool_coin_after == 12_000_000_000
        assert swap.pool_pc_after == 500_000

    def test_parse_swap_defaults_instruction_type_when_instruction_unavailable(
        self, decoder: RaydiumV4SwapDecoder
    ) -> None:
        """Defaults instruction_type to SWAP_BASE_IN when instruction parsing is absent/invalid."""
        entry = _FakeLogEntry(direction=SwapDirection.QUOTE_TO_BASE)
        tx = {
            "slot": 1,
            "blockTime": 1704067200,
            "transaction": {
                "signatures": ["SIG"],
                "message": {
                    "accountKeys": ["TRADER"],
                    "instructions": [
                        {
                            "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                            "accounts": ["POOL"],
                            "data": None,
                        }
                    ],
                },
            },
            "meta": {"logMessages": ["ray_log"]},
        }

        with (
            patch.object(decoder._ray, "extract_from_logs", return_value=[entry]),
            patch.object(
                decoder._ray,
                "get_actual_amounts",
                return_value=(10_000_000, 2_000_000_000),
            ),
            patch.object(
                decoder._ray, "get_direction_tokens", return_value=("quote", "base")
            ),
        ):
            swap = decoder.parse_swap(tx)

        assert swap is not None
        assert swap.instruction_type == InstructionType.SWAP_BASE_IN
        assert swap.input_token == "quote"
        assert swap.output_token == "base"
        assert swap.input_amount_ui == Decimal("10")  # 10_000_000 / 1e6
        assert swap.output_amount_ui == Decimal("2")  # 2_000_000_000 / 1e9

    def test_parse_swap_handles_instruction_extraction_errors(
        self, decoder: RaydiumV4SwapDecoder
    ) -> None:
        """Selects the Raydium instruction even when insts[0] is unrelated."""
        entry = _FakeLogEntry(direction=SwapDirection.BASE_TO_QUOTE)
        tx = {
            "slot": 1,
            "blockTime": 1704067200,
            "transaction": {
                "signatures": ["SIG"],
                "message": {
                    "accountKeys": ["TRADER"],
                    "instructions": [
                        {
                            "programId": "SOME_OTHER_PROGRAM",
                            "accounts": ["X"],
                            "data": "NOT_RAYDIUM",
                        },
                        {
                            "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                            "accounts": ["POOL"],
                            "data": "BASE64",
                        },
                    ],
                },
            },
            "meta": {"logMessages": ["ray_log"]},
        }

        with (
            patch.object(decoder._ray, "extract_from_logs", return_value=[entry]),
            patch.object(decoder._ray, "get_actual_amounts", return_value=(1, 2)),
            patch.object(
                decoder._ray, "get_direction_tokens", return_value=("base", "quote")
            ),
            patch.object(
                decoder._instr,
                "parse_base64",
                side_effect=lambda data: (
                    _FakeInstruction(InstructionType.SWAP_BASE_IN)
                    if data == "BASE64"
                    else (_ for _ in ()).throw(
                        AssertionError(f"unexpected instr data: {data}")
                    )
                ),
            ),
        ):
            swap = decoder.parse_swap(tx)

        assert swap is not None
        assert swap.instruction_type == InstructionType.SWAP_BASE_IN

    def test_parse_swap_handles_trader_wallet_extraction_errors(
        self, decoder: RaydiumV4SwapDecoder
    ) -> None:
        """Leaves trader_wallet as None when accountKeys[0] is malformed."""
        entry = _FakeLogEntry(direction=SwapDirection.BASE_TO_QUOTE)
        tx = {
            "slot": 1,
            "blockTime": 1704067200,
            "transaction": {
                "signatures": ["SIG"],
                "message": {
                    "accountKeys": [object()],
                    "instructions": [
                        {
                            "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                            "accounts": ["POOL"],
                            "data": None,
                        }
                    ],
                },
            },
            "meta": {"logMessages": ["ray_log"]},
        }

        with (
            patch.object(decoder._ray, "extract_from_logs", return_value=[entry]),
            patch.object(decoder._ray, "get_actual_amounts", return_value=(1, 2)),
            patch.object(
                decoder._ray, "get_direction_tokens", return_value=("base", "quote")
            ),
        ):
            swap = decoder.parse_swap(tx)

        assert swap is not None
        assert swap.trader_wallet is None

    def test_parse_swap_ignores_post_reserves_when_extraction_raises(
        self, decoder: RaydiumV4SwapDecoder
    ) -> None:
        """Still returns swap if post-reserve extraction fails (best-effort)."""
        entry = _FakeLogEntry(direction=SwapDirection.BASE_TO_QUOTE)
        tx = {
            "slot": 1,
            "blockTime": 1704067200,
            "transaction": {
                "signatures": ["SIG"],
                "message": {
                    "accountKeys": ["TRADER"],
                    "instructions": [
                        {
                            "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                            "accounts": ["POOL"],
                            "data": None,
                        }
                    ],
                },
            },
            "meta": {"logMessages": ["ray_log"]},
        }

        with (
            patch.object(decoder._ray, "extract_from_logs", return_value=[entry]),
            patch.object(decoder._ray, "get_actual_amounts", return_value=(1, 2)),
            patch.object(
                decoder._ray, "get_direction_tokens", return_value=("base", "quote")
            ),
            patch.object(
                decoder, "get_post_swap_reserves", side_effect=RuntimeError("boom")
            ),
        ):
            swap = decoder.parse_swap(tx)

        assert swap is not None
        assert swap.pool_coin_after is None
        assert swap.pool_pc_after is None

    def test_parse_swap_returns_none_on_unexpected_exceptions(
        self, decoder: RaydiumV4SwapDecoder
    ) -> None:
        """Defensively returns None if ray_log parsing raises unexpectedly."""
        tx = {
            "slot": 1,
            "blockTime": 1704067200,
            "transaction": {
                "signatures": ["SIG"],
                "message": {
                    "accountKeys": ["TRADER"],
                    "instructions": [
                        {
                            "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                            "accounts": ["POOL"],
                            "data": None,
                        }
                    ],
                },
            },
            "meta": {"logMessages": ["ray_log"]},
        }

        with patch.object(
            decoder._ray, "extract_from_logs", side_effect=RuntimeError("boom")
        ):
            assert decoder.parse_swap(tx) is None

    def test_parse_swap_returns_none_when_deltas_missing_and_multi_raylog_entries(
        self, decoder: RaydiumV4SwapDecoder
    ) -> None:
        tx = {
            "slot": 1,
            "blockTime": 1704067200,
            "transaction": {
                "signatures": ["SIG"],
                "message": {
                    "accountKeys": ["TRADER"],
                    "instructions": [
                        {
                            "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                            "accounts": ["POOL"],
                            "data": None,
                        }
                    ],
                },
            },
            "meta": {"logMessages": ["ray_log"]},
        }
        entries = [
            _FakeLogEntry(direction=SwapDirection.BASE_TO_QUOTE),
            _FakeLogEntry(direction=SwapDirection.QUOTE_TO_BASE),
        ]
        with patch.object(decoder._ray, "extract_from_logs", return_value=entries):
            assert decoder.parse_swap(tx) is None


def test_parse_swap_multi_raylog_real_fixture() -> None:
    """Regression: ensure multi-ray_log tx derives amounts from this pool's vault deltas."""
    pool_id = "FaDoeere161VKUFqcrQEM8it6kSCHKrLyq7wWyPvBkPq"
    sig = "56cgNmJ2SZjRRgM5u9yndEyJhfEK9mfqJrJSivMovZRd23mPjsnePA9SP5HHKEqgqM5MziDca258Y3kSpNU7z3gA"
    path = (
        Path(__file__).resolve().parents[1]
        / "fixtures"
        / "raydium_v4_multi_raylog_56cgNmJ2.json"
    )
    tx = json.loads(path.read_text())

    msg = (tx.get("transaction") or {}).get("message") or {}
    keys = msg.get("accountKeys") or []
    account_keys: list[str] = []
    for k in keys:
        if isinstance(k, str):
            account_keys.append(k)
        elif isinstance(k, dict):
            account_keys.append(str(k.get("pubkey") or ""))
        else:
            account_keys.append("")

    insts = msg.get("instructions") or []
    ray_ix = None
    for ix in insts:
        if not isinstance(ix, dict):
            continue
        if ix.get("programId") == RAYDIUM_V4_PROGRAM_DEFAULT and pool_id in (
            ix.get("accounts") or []
        ):
            ray_ix = ix
            break
    if ray_ix is None:
        inner = (tx.get("meta") or {}).get("innerInstructions") or []
        for group in inner:
            if not isinstance(group, dict):
                continue
            for ix in group.get("instructions") or []:
                if not isinstance(ix, dict):
                    continue
                if ix.get("programId") == RAYDIUM_V4_PROGRAM_DEFAULT and pool_id in (
                    ix.get("accounts") or []
                ):
                    ray_ix = ix
                    break
            if ray_ix is not None:
                break
    assert isinstance(ray_ix, dict)

    post_balances = (tx.get("meta") or {}).get("postTokenBalances") or []
    pubkey_by_mint_amount: dict[str, dict[str, int]] = {
        WSOL_MINT_ADDRESS: {},
        USD1_MINT_ADDRESS: {},
    }
    for bal in post_balances:
        if not isinstance(bal, dict):
            continue
        idx = bal.get("accountIndex")
        if not isinstance(idx, int) or idx < 0 or idx >= len(account_keys):
            continue
        mint = str(bal.get("mint") or "")
        if mint not in pubkey_by_mint_amount:
            continue
        try:
            amount = int(((bal.get("uiTokenAmount") or {}).get("amount")) or "0")
        except Exception:
            continue
        pubkey_by_mint_amount[mint][account_keys[idx]] = amount

    ray_accounts = ray_ix.get("accounts") or []
    assert isinstance(ray_accounts, list)
    wsol_candidates = [
        a for a in ray_accounts if a in pubkey_by_mint_amount[WSOL_MINT_ADDRESS]
    ]
    usd1_candidates = [
        a for a in ray_accounts if a in pubkey_by_mint_amount[USD1_MINT_ADDRESS]
    ]
    assert wsol_candidates
    assert usd1_candidates

    # Select the pool vaults by choosing the largest post-swap balances among accounts
    # referenced by the pool's Raydium instruction.
    base_vault = max(
        wsol_candidates, key=lambda a: pubkey_by_mint_amount[WSOL_MINT_ADDRESS][a]
    )
    quote_vault = max(
        usd1_candidates, key=lambda a: pubkey_by_mint_amount[USD1_MINT_ADDRESS][a]
    )

    decoder = RaydiumV4SwapDecoder(
        pool_id=pool_id,
        base_mint=WSOL_MINT_ADDRESS,
        quote_mint=USD1_MINT_ADDRESS,
        base_decimals=9,
        quote_decimals=6,
        base_vault=base_vault,
        quote_vault=quote_vault,
    )

    swap = decoder.parse_swap(tx)
    assert swap is not None
    assert swap.signature == sig
    assert swap.input_amount_raw == 515_108_987
    assert swap.output_amount_raw == 116_017_925
    assert swap.input_amount_raw != 400_000_000_000


class TestGetPostSwapReserves:
    def test_get_post_swap_reserves_matches_vault_pubkeys(
        self, decoder: RaydiumV4SwapDecoder
    ) -> None:
        """Reads postTokenBalances by accountIndex and matches base/quote vault pubkeys."""
        tx = {
            "transaction": {
                "message": {
                    "accountKeys": ["X", "BASE_VAULT", {"pubkey": "QUOTE_VAULT"}]
                }
            },
            "meta": {
                "postTokenBalances": [
                    {"accountIndex": 1, "uiTokenAmount": {"amount": "123"}},
                    {"accountIndex": 2, "uiTokenAmount": {"amount": "456"}},
                ]
            },
        }

        reserves = decoder.get_post_swap_reserves(tx)

        assert reserves == (123, 456)

    def test_get_post_swap_reserves_returns_none_on_missing_data(
        self, decoder: RaydiumV4SwapDecoder
    ) -> None:
        """Returns None when postTokenBalances are absent or missing either vault entry."""
        assert decoder.get_post_swap_reserves({"meta": {}}) is None

        tx_missing_quote = {
            "transaction": {"message": {"accountKeys": ["BASE_VAULT"]}},
            "meta": {
                "postTokenBalances": [
                    {"accountIndex": 0, "uiTokenAmount": {"amount": "1"}}
                ]
            },
        }
        assert decoder.get_post_swap_reserves(tx_missing_quote) is None

    def test_get_post_swap_reserves_returns_none_when_vault_config_missing(
        self,
    ) -> None:
        """Returns None when the decoder lacks vault pubkeys, even if balances are present."""
        decoder = RaydiumV4SwapDecoder(
            pool_id="POOL",
            base_mint="BASE",
            quote_mint="QUOTE",
            base_decimals=9,
            quote_decimals=6,
            base_vault="",
            quote_vault="QUOTE_VAULT",
        )
        tx = {
            "transaction": {"message": {"accountKeys": ["QUOTE_VAULT"]}},
            "meta": {
                "postTokenBalances": [
                    {"accountIndex": 0, "uiTokenAmount": {"amount": "1"}}
                ]
            },
        }
        assert decoder.get_post_swap_reserves(tx) is None

    def test_get_post_swap_reserves_skips_invalid_account_indices(
        self, decoder: RaydiumV4SwapDecoder
    ) -> None:
        """Skips invalid accountIndex entries and still returns when both vaults are found."""
        tx = {
            "transaction": {"message": {"accountKeys": ["BASE_VAULT", "QUOTE_VAULT"]}},
            "meta": {
                "postTokenBalances": [
                    {"accountIndex": -1, "uiTokenAmount": {"amount": "999"}},
                    {"accountIndex": 0, "uiTokenAmount": {"amount": "10"}},
                    {"accountIndex": 1, "uiTokenAmount": {"amount": "20"}},
                ]
            },
        }
        assert decoder.get_post_swap_reserves(tx) == (10, 20)

    def test_get_post_swap_reserves_returns_none_on_malformed_meta(
        self, decoder: RaydiumV4SwapDecoder
    ) -> None:
        """Returns None (and does not raise) on malformed meta shapes."""
        assert decoder.get_post_swap_reserves({"meta": object()}) is None


class TestAccountKeyNormalization:
    def test_get_account_keys_normalizes_string_and_dict(
        self, decoder: RaydiumV4SwapDecoder
    ) -> None:
        tx = {"transaction": {"message": {"accountKeys": ["A", {"pubkey": "B"}, 123]}}}
        assert decoder._get_account_keys(tx) == ["A", "B", ""]

    def test_get_account_keys_returns_empty_list_on_exception(
        self, decoder: RaydiumV4SwapDecoder
    ) -> None:
        assert decoder._get_account_keys(None) == []  # type: ignore[arg-type]
