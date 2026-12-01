import pytest
import json
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from datetime import datetime, timezone
from types import SimpleNamespace
from pathlib import Path

from helios.collectors.volume_collector import VolumeCollector
from helios.config import AppConfig
from helios.schemas.volume import SwapTransaction, InstructionType, SwapDirection
from helios.constants import (
    RAYDIUM_V4_PROGRAM_DEFAULT,
    WSOL_MINT_ADDRESS,
    USDC_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
)
from helios.trading.price_oracle import PriceOracle


def _make_swap(**overrides):
    defaults = {
        "signature": "sig",
        "slot": 100,
        "timestamp": datetime.now(timezone.utc),
        "pool_id": "pool",
        "instruction_type": InstructionType.SWAP_BASE_IN,
        "direction": SwapDirection.BASE_TO_QUOTE,
        "base_mint": "base",
        # Use stable quote by default so USD computation is meaningful
        "quote_mint": USDC_MINT_ADDRESS,
        "base_decimals": 9,
        "quote_decimals": 6,
        "input_amount_raw": 1000,
        "output_amount_raw": 1000,
        "input_amount_ui": Decimal("1"),
        "output_amount_ui": Decimal("1"),
        "input_token": "base",
        "output_token": "quote",
        "pool_coin_after": 1000,
        "pool_pc_after": 1000,
    }
    defaults.update(overrides)
    return SwapTransaction(**defaults)


def _collector_config(**overrides):
    defaults = {"VOLUME_GETTX_CONCURRENCY": 1}
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


@pytest.fixture
def collector():
    config = _collector_config(
        VOLUME_PRICE_FROM_RESERVES=True,
        VOLUME_ALIGN_TO_BLOCKTIME=False,
        VOLUME_BATCH_SIZE=1,
    )
    oracle = MagicMock()
    oracle.get_sol_usd_price = AsyncMock(return_value=Decimal("100"))
    oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("100"))

    c = VolumeCollector(None, None, config, oracle, None)
    return c


@pytest.mark.asyncio
async def test_zero_base_reserve_safe_fallback(collector):
    """Ensure division by zero in reserve price calc falls back to ratio price safely."""
    swap = _make_swap(
        pool_coin_after=0,  # Zero base reserve -> Infinite price
        pool_pc_after=1000,
        input_amount_ui=Decimal("1"),
        output_amount_ui=Decimal("5"),  # Ratio price = 5
        input_amount_raw=1_000_000_000,
        output_amount_raw=5_000_000,
    )

    await collector._calculate_usd_value(swap)

    # Should use ratio price (5)
    assert swap.price_per_token == Decimal("5")
    assert swap.volume_usd == Decimal("5")


@pytest.mark.asyncio
async def test_oracle_failure_wsol(collector):
    """Ensure oracle failure for WSOL quote marks the swap unpriced without crashing."""
    collector.price_oracle.get_best_effort_sol_usd.side_effect = Exception(
        "Oracle Down"
    )

    swap = _make_swap(
        quote_mint=WSOL_MINT_ADDRESS,
        pool_coin_after=1000,
        pool_pc_after=2000,  # Price in SOL = 2
    )

    # Should not raise
    await collector._calculate_usd_value(swap)

    assert swap.volume_usd is None
    assert swap.is_valid is False
    assert "pricing_exception" in swap.validation_errors


@pytest.mark.asyncio
async def test_dual_base_wsol_usdc_uses_stable_quote_without_oracle(collector):
    """WSOL/USDC pools should value volume from the stable leg."""
    swap = _make_swap(
        base_mint=WSOL_MINT_ADDRESS,
        quote_mint=USDC_MINT_ADDRESS,
        base_decimals=9,
        quote_decimals=6,
        direction=SwapDirection.BASE_TO_QUOTE,
        input_token="base",
        output_token="quote",
        input_amount_raw=1_000_000_000,
        output_amount_raw=2_500_000,
        input_amount_ui=Decimal("1"),
        output_amount_ui=Decimal("2.5"),
    )

    await collector._calculate_usd_value(swap)

    assert swap.volume_usd == Decimal("2.5")
    assert swap.is_valid is True
    collector.price_oracle.get_best_effort_sol_usd.assert_not_awaited()


@pytest.mark.asyncio
async def test_negative_reserves_fallback(collector):
    """Ensure negative reserves (corrupt data) fall back to ratio."""
    swap = _make_swap(
        pool_coin_after=-1000,
        pool_pc_after=1000,
        output_amount_ui=Decimal("10"),
        input_amount_raw=1_000_000_000,
        output_amount_raw=10_000_000,
    )

    await collector._calculate_usd_value(swap)

    assert swap.price_per_token == Decimal("10")
    assert swap.volume_usd == Decimal("10")


@pytest.mark.asyncio
async def test_parse_swap_transaction_prefers_posttokenbalances_reserves():
    cfg = _collector_config(
        VOLUME_RESERVES_FROM_POSTTOKENBALANCES=True,
        VOLUME_BATCH_SIZE=1,
    )
    oracle = MagicMock(get_best_effort_sol_usd=AsyncMock(return_value=Decimal("0")))
    vc = VolumeCollector(SimpleNamespace(), SimpleNamespace(), cfg, oracle)

    vc.instruction_parser = SimpleNamespace(
        parse_base64=lambda _d: SimpleNamespace(
            instruction_type=InstructionType.SWAP_BASE_IN
        ),
        is_swap=lambda _i: True,
    )
    vc.log_parser = SimpleNamespace(
        extract_from_logs=lambda _l: [
            SimpleNamespace(
                direction=SwapDirection.BASE_TO_QUOTE,
                pool_coin_after=111,
                pool_pc_after=222,
            )
        ],
        get_actual_amounts=lambda _e: (1_000_000_000, 2_000_000),
        get_direction_tokens=lambda _d: ("base", "quote"),
    )
    vc._get_decimals = AsyncMock(side_effect=[9, 6])  # type: ignore[method-assign]

    pool_id = "POOLX"
    base_vault = "BASE_VAULT"
    quote_vault = "QUOTE_VAULT"
    tx = {
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "instructions": [
                    {
                        "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                        "accounts": [pool_id],
                        "data": "BASE64",
                    }
                ],
                "accountKeys": ["TRADER", base_vault, quote_vault],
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
                    "mint": USDC_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "500"},
                },
            ],
            "postTokenBalances": [
                {
                    "accountIndex": 1,
                    "mint": "BASE",
                    "uiTokenAmount": {"amount": "333"},
                },
                {
                    "accountIndex": 2,
                    "mint": USDC_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "444"},
                },
            ],
        },
        "blockTime": 1700000000,
    }

    swap = await vc._parse_swap_transaction(
        tx, ["ray_log"], pool_id, "BASE", USDC_MINT_ADDRESS, base_vault, quote_vault, 1
    )
    assert swap is not None
    assert swap.pool_coin_after == 333
    assert swap.pool_pc_after == 444
    assert swap.vault_source == "postTokenBalances"


@pytest.mark.asyncio
async def test_parse_swap_transaction_prefers_vault_deltas_over_multi_raylog_amounts():
    cfg = _collector_config(
        VOLUME_RESERVES_FROM_POSTTOKENBALANCES=True,
        VOLUME_BATCH_SIZE=1,
    )
    oracle = MagicMock(get_best_effort_sol_usd=AsyncMock(return_value=Decimal("0")))
    vc = VolumeCollector(SimpleNamespace(), SimpleNamespace(), cfg, oracle)

    vc.instruction_parser = SimpleNamespace(
        parse_base64=lambda _d: SimpleNamespace(
            instruction_type=InstructionType.SWAP_BASE_IN
        ),
        is_swap=lambda _i: True,
    )
    vc.log_parser = SimpleNamespace(
        extract_from_logs=lambda _l: (_ for _ in ()).throw(
            AssertionError("ray_log should not be used")
        ),
        get_actual_amounts=lambda _e: (_ for _ in ()).throw(
            AssertionError("ray_log should not be used")
        ),
        get_direction_tokens=lambda _d: (_ for _ in ()).throw(
            AssertionError("ray_log should not be used")
        ),
    )
    vc._get_decimals = AsyncMock(side_effect=[9, 6])  # type: ignore[method-assign]

    pool_id = "POOLX"
    base_vault = "BASE_VAULT"
    quote_vault = "QUOTE_VAULT"
    tx = {
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "instructions": [
                    {
                        "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                        "accounts": [pool_id],
                        "data": "BASE64",
                    }
                ],
                "accountKeys": ["TRADER", base_vault, quote_vault],
            },
        },
        "meta": {
            "preTokenBalances": [
                {
                    "accountIndex": 1,
                    "mint": "BASE",
                    "uiTokenAmount": {"amount": "1000000000"},
                },
                {
                    "accountIndex": 2,
                    "mint": USDC_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "500000000"},
                },
            ],
            "postTokenBalances": [
                {
                    "accountIndex": 1,
                    "mint": "BASE",
                    "uiTokenAmount": {"amount": str(1_515_108_987)},
                },
                {
                    "accountIndex": 2,
                    "mint": USDC_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": str(383_982_075)},
                },
            ],
        },
        "blockTime": 1700000000,
    }

    swap = await vc._parse_swap_transaction(
        tx,
        ["ray_log: one", "ray_log: two"],
        pool_id,
        "BASE",
        USDC_MINT_ADDRESS,
        base_vault,
        quote_vault,
        1,
    )
    assert swap is not None
    assert swap.direction == SwapDirection.BASE_TO_QUOTE
    assert swap.input_token == "base"
    assert swap.output_token == "quote"
    assert swap.input_amount_raw == 515_108_987
    assert swap.output_amount_raw == 116_017_925


@pytest.mark.asyncio
async def test_parse_swap_transaction_returns_none_when_meta_err_set():
    cfg = _collector_config(
        VOLUME_RESERVES_FROM_POSTTOKENBALANCES=True,
        VOLUME_BATCH_SIZE=1,
    )
    oracle = MagicMock(get_best_effort_sol_usd=AsyncMock(return_value=Decimal("0")))
    vc = VolumeCollector(SimpleNamespace(), SimpleNamespace(), cfg, oracle)

    pool_id = "POOLX"
    tx = {
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "instructions": [
                    {
                        "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                        "accounts": [pool_id],
                        "data": "BASE64",
                    }
                ],
                "accountKeys": ["TRADER"],
            },
        },
        "meta": {"err": {"InstructionError": [0, "Custom"]}},
        "blockTime": 1700000000,
    }

    assert (
        await vc._parse_swap_transaction(
            tx, ["ray_log"], pool_id, "BASE", USDC_MINT_ADDRESS, None, None, 1
        )
        is None
    )


@pytest.mark.asyncio
async def test_parse_swap_transaction_returns_none_when_one_leg_has_zero_delta():
    cfg = _collector_config(
        VOLUME_RESERVES_FROM_POSTTOKENBALANCES=True,
        VOLUME_BATCH_SIZE=1,
    )
    oracle = MagicMock(get_best_effort_sol_usd=AsyncMock(return_value=Decimal("0")))
    vc = VolumeCollector(SimpleNamespace(), SimpleNamespace(), cfg, oracle)

    pool_id = "POOLX"
    base_vault = "BASE_VAULT"
    quote_vault = "QUOTE_VAULT"
    tx = {
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "instructions": [
                    {
                        "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                        "accounts": [pool_id],
                        "data": "BASE64",
                    }
                ],
                "accountKeys": ["TRADER", base_vault, quote_vault],
            },
        },
        "meta": {
            "preTokenBalances": [
                {"accountIndex": 1, "mint": "BASE", "uiTokenAmount": {"amount": "100"}},
                {
                    "accountIndex": 2,
                    "mint": USDC_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "500"},
                },
            ],
            "postTokenBalances": [
                {"accountIndex": 1, "mint": "BASE", "uiTokenAmount": {"amount": "150"}},
                {
                    "accountIndex": 2,
                    "mint": USDC_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "500"},
                },
            ],
        },
        "blockTime": 1700000000,
    }

    # Degenerate deltas should be rejected (and should not require ray_log parsing).
    assert (
        await vc._parse_swap_transaction(
            tx,
            [],
            pool_id,
            "BASE",
            USDC_MINT_ADDRESS,
            base_vault,
            quote_vault,
            1,
        )
        is None
    )


@pytest.mark.asyncio
async def test_parse_swap_transaction_supports_cpi_inner_instructions_real_fixture():
    cfg = _collector_config(
        VOLUME_RESERVES_FROM_POSTTOKENBALANCES=True,
        VOLUME_BATCH_SIZE=1,
    )
    oracle = MagicMock(get_best_effort_sol_usd=AsyncMock(return_value=Decimal("0")))
    vc = VolumeCollector(SimpleNamespace(), SimpleNamespace(), cfg, oracle)
    vc._get_decimals = AsyncMock(side_effect=[9, 6])  # type: ignore[method-assign]

    pool_id = "FaDoeere161VKUFqcrQEM8it6kSCHKrLyq7wWyPvBkPq"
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

    # Raydium V4 ix for this pool is under meta.innerInstructions in this fixture.
    ray_ix = None
    for group in (tx.get("meta") or {}).get("innerInstructions") or []:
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
    assert wsol_candidates and usd1_candidates

    base_vault = max(
        wsol_candidates, key=lambda a: pubkey_by_mint_amount[WSOL_MINT_ADDRESS][a]
    )
    quote_vault = max(
        usd1_candidates, key=lambda a: pubkey_by_mint_amount[USD1_MINT_ADDRESS][a]
    )

    swap = await vc._parse_swap_transaction(
        tx,
        (tx.get("meta") or {}).get("logMessages") or [],
        pool_id,
        WSOL_MINT_ADDRESS,
        USD1_MINT_ADDRESS,
        base_vault,
        quote_vault,
        int(tx.get("slot") or 0),
    )
    assert swap is not None
    assert swap.input_amount_raw == 515_108_987
    assert swap.output_amount_raw == 116_017_925


@pytest.mark.asyncio
async def test_parse_swap_transaction_supports_index_based_inner_instruction_shapes():
    cfg = _collector_config(
        VOLUME_RESERVES_FROM_POSTTOKENBALANCES=True,
        VOLUME_BATCH_SIZE=1,
    )
    oracle = MagicMock(get_best_effort_sol_usd=AsyncMock(return_value=Decimal("0")))
    vc = VolumeCollector(SimpleNamespace(), SimpleNamespace(), cfg, oracle)
    vc._get_decimals = AsyncMock(side_effect=[9, 6])  # type: ignore[method-assign]

    pool_id = "POOLX"
    base_vault = "BASE_VAULT"
    quote_vault = "QUOTE_VAULT"
    keys = ["FEE", RAYDIUM_V4_PROGRAM_DEFAULT, pool_id, base_vault, quote_vault]
    tx = {
        "slot": 1,
        "transaction": {"signatures": ["sig"], "message": {"accountKeys": keys}},
        "meta": {
            "preBalances": [0] * len(keys),
            "postBalances": [0] * len(keys),
            "innerInstructions": [
                {
                    "index": 0,
                    "instructions": [
                        {
                            "programIdIndex": 1,
                            "accounts": [2],
                            "data": "not-base64",
                        }
                    ],
                }
            ],
            "preTokenBalances": [
                {"accountIndex": 3, "mint": "BASE", "uiTokenAmount": {"amount": "100"}},
                {
                    "accountIndex": 4,
                    "mint": USDC_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "500"},
                },
            ],
            "postTokenBalances": [
                {"accountIndex": 3, "mint": "BASE", "uiTokenAmount": {"amount": "150"}},
                {
                    "accountIndex": 4,
                    "mint": USDC_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "400"},
                },
            ],
        },
        "blockTime": 1700000000,
    }

    swap = await vc._parse_swap_transaction(
        tx,
        [],
        pool_id,
        "BASE",
        USDC_MINT_ADDRESS,
        base_vault,
        quote_vault,
        1,
    )
    assert swap is not None
    assert swap.input_amount_raw == 50
    assert swap.output_amount_raw == 100


@pytest.mark.asyncio
async def test_parse_swap_transaction_skips_multi_raylog_when_deltas_missing():
    cfg = _collector_config(
        VOLUME_RESERVES_FROM_POSTTOKENBALANCES=True,
        VOLUME_BATCH_SIZE=1,
    )
    oracle = MagicMock(get_best_effort_sol_usd=AsyncMock(return_value=Decimal("0")))
    vc = VolumeCollector(SimpleNamespace(), SimpleNamespace(), cfg, oracle)

    vc.instruction_parser = SimpleNamespace(
        parse_base64=lambda _d: SimpleNamespace(
            instruction_type=InstructionType.SWAP_BASE_IN
        ),
        is_swap=lambda _i: True,
    )
    vc.log_parser = SimpleNamespace(
        extract_from_logs=lambda _l: [
            SimpleNamespace(direction=SwapDirection.BASE_TO_QUOTE),
            SimpleNamespace(direction=SwapDirection.QUOTE_TO_BASE),
        ],
        get_actual_amounts=lambda _e: (1, 2),
        get_direction_tokens=lambda _d: ("base", "quote"),
    )
    vc._get_decimals = AsyncMock(side_effect=[9, 6])  # type: ignore[method-assign]

    pool_id = "POOLX"
    tx = {
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "instructions": [
                    {
                        "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                        "accounts": [pool_id],
                        "data": "BASE64",
                    }
                ],
                "accountKeys": ["TRADER"],
            },
        },
        "meta": {"logMessages": ["ray_log"]},
        "blockTime": 1700000000,
    }

    swap = await vc._parse_swap_transaction(
        tx,
        ["ray_log: one", "ray_log: two"],
        pool_id,
        "BASE",
        USDC_MINT_ADDRESS,
        None,
        None,
        1,
    )
    assert swap is None


@pytest.mark.asyncio
async def test_parse_swap_transaction_falls_back_to_ray_log_reserves_when_posttokenbalances_missing():
    cfg = _collector_config(
        VOLUME_RESERVES_FROM_POSTTOKENBALANCES=True,
        VOLUME_BATCH_SIZE=1,
    )
    oracle = MagicMock(get_best_effort_sol_usd=AsyncMock(return_value=Decimal("0")))
    vc = VolumeCollector(SimpleNamespace(), SimpleNamespace(), cfg, oracle)

    vc.instruction_parser = SimpleNamespace(
        parse_base64=lambda _d: SimpleNamespace(
            instruction_type=InstructionType.SWAP_BASE_IN
        ),
        is_swap=lambda _i: True,
    )
    vc.log_parser = SimpleNamespace(
        extract_from_logs=lambda _l: [
            SimpleNamespace(
                direction=SwapDirection.BASE_TO_QUOTE,
                pool_coin_after=111,
                pool_pc_after=222,
            )
        ],
        get_actual_amounts=lambda _e: (1_000_000_000, 2_000_000),
        get_direction_tokens=lambda _d: ("base", "quote"),
    )
    vc._get_decimals = AsyncMock(side_effect=[9, 6])  # type: ignore[method-assign]

    pool_id = "POOLX"
    base_vault = "BASE_VAULT"
    quote_vault = "QUOTE_VAULT"
    tx = {
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "instructions": [
                    {
                        "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                        "accounts": [pool_id],
                        "data": "BASE64",
                    }
                ],
                "accountKeys": ["TRADER", base_vault, quote_vault],
            },
        },
        "meta": {"logMessages": ["ray_log"]},
        "blockTime": 1700000000,
    }

    swap = await vc._parse_swap_transaction(
        tx, ["ray_log"], pool_id, "BASE", USDC_MINT_ADDRESS, base_vault, quote_vault, 1
    )
    assert swap is not None
    assert swap.pool_coin_after == 111
    assert swap.pool_pc_after == 222
    assert swap.vault_source == "ray_log"


@pytest.mark.asyncio
async def test_dust_swap_with_missing_reserves_produces_none_price():
    cfg = _collector_config(
        VOLUME_PRICE_FROM_RESERVES=False,
        VOLUME_RATIO_PRICE_MIN_USD=Decimal("1"),
        VOLUME_RATIO_PRICE_MIN_SOL=Decimal("0.01"),
    )
    oracle = MagicMock(get_best_effort_sol_usd=AsyncMock(return_value=Decimal("0")))
    vc = VolumeCollector(SimpleNamespace(), SimpleNamespace(), cfg, oracle)

    swap = _make_swap(
        base_mint="ALT",
        quote_mint=USDC_MINT_ADDRESS,
        base_decimals=9,
        quote_decimals=6,
        input_amount_raw=1_000_000_000,
        output_amount_raw=500_000,  # 0.5 USDC (dust)
        pool_coin_after=None,
        pool_pc_after=None,
    )

    await vc._calculate_usd_value(swap)
    assert swap.price_per_token is None
    assert swap.volume_usd == Decimal("0.5")


@pytest.mark.asyncio
async def test_dust_swap_falls_back_to_reserves_when_available():
    cfg = _collector_config(
        VOLUME_PRICE_FROM_RESERVES=False,
        VOLUME_RATIO_PRICE_MIN_USD=Decimal("1"),
        VOLUME_RATIO_PRICE_MIN_SOL=Decimal("0.01"),
    )
    oracle = MagicMock(get_best_effort_sol_usd=AsyncMock(return_value=Decimal("0")))
    vc = VolumeCollector(SimpleNamespace(), SimpleNamespace(), cfg, oracle)

    swap = _make_swap(
        base_mint="ALT",
        quote_mint=USDC_MINT_ADDRESS,
        base_decimals=9,
        quote_decimals=6,
        input_amount_raw=1_000_000_000,
        output_amount_raw=500_000,  # 0.5 USDC (dust)
        pool_coin_after=1_000_000_000,
        pool_pc_after=1_000_000,  # reserves price = 1
    )

    await vc._calculate_usd_value(swap)
    assert swap.price_per_token == Decimal("1")
    assert swap.volume_usd == Decimal("0.5")


def _pipeline_oracle_without_canary() -> PriceOracle:
    """Pipeline-style PriceOracle (no committee reader) with no SOL/USD canary."""
    config = AppConfig()
    config.SOL_USD_CANARY_TTL_SECONDS = 300
    config.SOL_USD_FALLBACK_DISPLAY = 200.0
    # Set explicitly: another test can leave VALIDATION_HARNESS_MODE=true in the env.
    config.VALIDATION_HARNESS_MODE = False
    return PriceOracle(config)


def _wsol_sell_of_one_sol() -> SwapTransaction:
    return _make_swap(
        quote_mint=WSOL_MINT_ADDRESS,
        base_decimals=6,
        quote_decimals=9,
        direction=SwapDirection.BASE_TO_QUOTE,
        input_amount_raw=1_000_000,
        output_amount_raw=1_000_000_000,  # 1 SOL to the seller
        input_amount_ui=Decimal("1"),
        output_amount_ui=Decimal("1"),
        pool_coin_after=1_000_000,
        pool_pc_after=1_000_000_000,
    )


@pytest.mark.asyncio
async def test_wsol_leg_is_unpriced_without_live_sol_price():
    """Without a live SOL/USD price a WSOL leg stays unpriced, as in backfill."""
    oracle = _pipeline_oracle_without_canary()
    vc = VolumeCollector(None, None, _collector_config(), oracle, None)
    swap = _wsol_sell_of_one_sol()

    await vc._calculate_usd_value(swap)

    assert swap.volume_usd is None
    assert swap.is_valid is False
    assert "base_currency_leg_unpriced" in swap.validation_errors


@pytest.mark.asyncio
async def test_wsol_leg_uses_live_sol_price():
    """With a fresh canary the WSOL leg is valued at the canary price."""
    oracle = _pipeline_oracle_without_canary()
    oracle.update_canary(Decimal("150"), datetime.now(timezone.utc))
    vc = VolumeCollector(None, None, _collector_config(), oracle, None)
    swap = _wsol_sell_of_one_sol()

    await vc._calculate_usd_value(swap)

    assert swap.volume_usd == Decimal("150")
    assert swap.is_valid is True
