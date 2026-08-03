from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest

from helios.backfill.decoders.meteora_damm_v2 import MeteoraDammV2SwapDecoder
from helios.backfill.decoders.raydium_cpmm import RaydiumCPMMSwapDecoder
from helios.backfill.decoders.raydium_clmm import RaydiumCLMMSwapDecoder
from helios.schemas.volume import SwapDirection


CPMM_DIR = Path("dev/api_captures/rpc_evidence/raydium_cpmm")
METEORA_DIR = Path("dev/api_captures/rpc_evidence/meteora")
CLMM_DIR = Path("dev/api_captures/rpc_evidence/raydium_clmm")


def _load_evidence(path: Path) -> Dict[str, Any]:
    if not path.exists():
        pytest.skip("captured RPC evidence not distributed with this repository")
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def _pre_post(delta: int) -> tuple[int, int]:
    if delta >= 0:
        return 0, delta
    return -delta, 0


def _build_tx_for_vaults(
    signature: str,
    slot: int,
    block_time: int,
    base_vault: str,
    quote_vault: str,
    base_delta: int,
    quote_delta: int,
    base_mint: str,
    quote_mint: str,
    base_decimals: int,
    quote_decimals: int,
) -> Dict[str, Any]:
    base_pre, base_post = _pre_post(base_delta)
    quote_pre, quote_post = _pre_post(quote_delta)
    trader = "TraderWallet111111111111111111111111111111111"
    return {
        "slot": slot,
        "blockTime": block_time,
        "transaction": {
            "signatures": [signature],
            "message": {
                "accountKeys": [trader, base_vault, quote_vault],
            },
        },
        "meta": {
            "err": None,
            "preTokenBalances": [
                {
                    "accountIndex": 1,
                    "mint": base_mint,
                    "uiTokenAmount": {
                        "amount": str(base_pre),
                        "decimals": base_decimals,
                    },
                },
                {
                    "accountIndex": 2,
                    "mint": quote_mint,
                    "uiTokenAmount": {
                        "amount": str(quote_pre),
                        "decimals": quote_decimals,
                    },
                },
            ],
            "postTokenBalances": [
                {
                    "accountIndex": 1,
                    "mint": base_mint,
                    "uiTokenAmount": {
                        "amount": str(base_post),
                        "decimals": base_decimals,
                    },
                },
                {
                    "accountIndex": 2,
                    "mint": quote_mint,
                    "uiTokenAmount": {
                        "amount": str(quote_post),
                        "decimals": quote_decimals,
                    },
                },
            ],
        },
    }


def test_cpmm_vault_delta_direction_and_amounts() -> None:
    evidence = _load_evidence(
        CPMM_DIR / "tx_AEZjoUACNSpmYHHRNbfknjL8oiBDw6GhtrMm7tZgBfca.json"
    )

    pool_id = evidence["pool"]
    base_mint = evidence["token0_mint"]
    quote_mint = evidence["token1_mint"]
    base_vault = evidence["token0_vault"]
    quote_vault = evidence["token1_vault"]

    decoder = RaydiumCPMMSwapDecoder(
        pool_id=pool_id,
        base_mint=base_mint,
        quote_mint=quote_mint,
        base_decimals=9,
        quote_decimals=6,
        base_vault=base_vault,
        quote_vault=quote_vault,
    )

    # Use first event with non-zero deltas.
    event = next(
        e
        for e in evidence["events"]
        if e["token0_vault_delta"] != 0 and e["token1_vault_delta"] != 0
    )
    tx = _build_tx_for_vaults(
        signature=event["signature"],
        slot=0,
        block_time=event["blockTime"] or 0,
        base_vault=base_vault,
        quote_vault=quote_vault,
        base_delta=int(event["token0_vault_delta"]),
        quote_delta=int(event["token1_vault_delta"]),
        base_mint=base_mint,
        quote_mint=quote_mint,
        base_decimals=9,
        quote_decimals=6,
    )

    swap = decoder.parse_swap(tx)
    assert swap is not None
    assert swap.pool_id == pool_id
    assert swap.input_amount_raw > 0
    assert swap.output_amount_raw > 0
    assert swap.trader_wallet is not None

    if event["token0_vault_delta"] > 0:
        assert swap.direction == SwapDirection.BASE_TO_QUOTE
        assert swap.input_token == "base"
    else:
        assert swap.direction == SwapDirection.QUOTE_TO_BASE
        assert swap.input_token == "quote"


def test_meteora_vault_delta_parsing() -> None:
    evidence = _load_evidence(METEORA_DIR / "tx_swaps_7LFW.json")

    pool_id = evidence["pool"]
    base_mint = evidence["base_mint"]
    quote_mint = evidence["quote_mint"]
    base_vault = evidence["base_vault"]
    quote_vault = evidence["quote_vault"]

    decoder = MeteoraDammV2SwapDecoder(
        pool_id=pool_id,
        base_mint=base_mint,
        quote_mint=quote_mint,
        base_decimals=6,
        quote_decimals=9,
        base_vault=base_vault,
        quote_vault=quote_vault,
    )

    event = next(
        e
        for e in evidence["events"]
        if e["base_vault_delta"] != 0 and e["quote_vault_delta"] != 0
    )
    tx = _build_tx_for_vaults(
        signature=event["signature"],
        slot=0,
        block_time=event["blockTime"],
        base_vault=base_vault,
        quote_vault=quote_vault,
        base_delta=int(event["base_vault_delta"]),
        quote_delta=int(event["quote_vault_delta"]),
        base_mint=base_mint,
        quote_mint=quote_mint,
        base_decimals=6,
        quote_decimals=9,
    )
    swap = decoder.parse_swap(tx)
    assert swap is not None
    assert swap.pool_id == pool_id
    assert swap.input_amount_raw > 0
    assert swap.output_amount_raw > 0
    assert swap.trader_wallet is not None


def test_clmm_vault_delta_parsing() -> None:
    evidence = _load_evidence(
        CLMM_DIR / "txd_6arj5EDxMyrCrKxJ6PKixezoxWKX62FRqtnW44912hJU.json"
    )

    pool_id = evidence["pool"]
    vault0, vault1 = evidence["vaults"]

    # For CLMM evidence, vault0 is token0 vault; treat as base.
    base_vault = vault0
    quote_vault = vault1
    base_mint = "So11111111111111111111111111111111111111112"
    quote_mint = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"

    decoder = RaydiumCLMMSwapDecoder(
        pool_id=pool_id,
        base_mint=base_mint,
        quote_mint=quote_mint,
        base_decimals=9,
        quote_decimals=6,
        base_vault=base_vault,
        quote_vault=quote_vault,
    )

    event = next(e for e in evidence["events"] if e["delta0"] != 0 and e["delta1"] != 0)
    tx = _build_tx_for_vaults(
        signature=event["signature"],
        slot=0,
        block_time=event["blockTime"],
        base_vault=base_vault,
        quote_vault=quote_vault,
        base_delta=int(event["delta0"]),
        quote_delta=int(event["delta1"]),
        base_mint=base_mint,
        quote_mint=quote_mint,
        base_decimals=9,
        quote_decimals=6,
    )
    swap = decoder.parse_swap(tx)
    assert swap is not None
    assert swap.pool_id == pool_id
    assert swap.input_amount_raw > 0
    assert swap.output_amount_raw > 0
    assert swap.trader_wallet is not None
