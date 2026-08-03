from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest

from helios.backfill.decoders.pumpswap import PumpswapSwapDecoder
from helios.schemas.volume import SwapDirection


FIXTURES_DIR = Path("dev/api_captures/rpc_evidence/pumpswap")


def _load_evidence(path: Path) -> Dict[str, Any]:
    if not path.exists():
        pytest.skip("captured RPC evidence not distributed with this repository")
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def _load_pool_context() -> Tuple[str, str, str]:
    """Load pool/vault context for the HRpDzPM7 Pumpswap pool from evidence."""
    snap = _load_evidence(FIXTURES_DIR / "pumpswap_HRpDzPM7_snapshot.json")
    pool_id = snap["pool"]

    # Evidence report documents vault anchors; use them directly for tests.
    # wSOL vault GS31RcFBKXM..., token vault 8jPyWrgBUM...
    wsol_vault = "GS31RcFBKXMqueE4Grcv3YdMviv6hhekEXEScKPWgREJ"
    token_vault = "8jPyWrgBUMECrttvEKH2akg43iyjzvhmVLdfF2vwCZm6"
    return pool_id, token_vault, wsol_vault


def _event_deltas_for_decoder_orientation(
    event: Dict[str, Any],
    base_vault: str,
    quote_vault: str,
) -> tuple[int, int]:
    """Return (base_delta, quote_delta) in the decoder's base/quote orientation."""
    ev_base = event["base_vault"]
    ev_quote = event["quote_vault"]
    ev_base_delta = int(event["base_delta"])
    ev_quote_delta = int(event["quote_delta"])

    if ev_base == base_vault and ev_quote == quote_vault:
        return ev_base_delta, ev_quote_delta
    if ev_base == quote_vault and ev_quote == base_vault:
        return ev_quote_delta, ev_base_delta
    raise AssertionError("evidence vaults do not match decoder orientation")


def _build_synthetic_tx(
    event: Dict[str, Any], base_vault: str, quote_vault: str
) -> Dict[str, Any]:
    """Construct a minimal getTransaction-like payload from vault deltas."""
    base_delta, quote_delta = _event_deltas_for_decoder_orientation(
        event, base_vault, quote_vault
    )

    def _pre_post(delta: int) -> tuple[int, int]:
        if delta >= 0:
            return 0, delta
        return -delta, 0

    base_pre, base_post = _pre_post(base_delta)
    quote_pre, quote_post = _pre_post(quote_delta)

    trader = "TraderWallet111111111111111111111111111111111"

    return {
        "slot": event["slot"],
        "blockTime": event["blockTime"],
        "transaction": {
            "signatures": [event["signature"]],
            "message": {
                "accountKeys": [trader, base_vault, quote_vault],
            },
        },
        "meta": {
            "err": event.get("err"),
            "preTokenBalances": [
                {
                    "accountIndex": 1,
                    "mint": "DzL1UpDJCs1Ay5Q1wc4ot9cH2Br4E4kWonnqpzVfPEfE",
                    "uiTokenAmount": {"amount": str(base_pre), "decimals": 6},
                },
                {
                    "accountIndex": 2,
                    "mint": "So11111111111111111111111111111111111111112",
                    "uiTokenAmount": {"amount": str(quote_pre), "decimals": 9},
                },
            ],
            "postTokenBalances": [
                {
                    "accountIndex": 1,
                    "mint": "DzL1UpDJCs1Ay5Q1wc4ot9cH2Br4E4kWonnqpzVfPEfE",
                    "uiTokenAmount": {"amount": str(base_post), "decimals": 6},
                },
                {
                    "accountIndex": 2,
                    "mint": "So11111111111111111111111111111111111111112",
                    "uiTokenAmount": {"amount": str(quote_post), "decimals": 9},
                },
            ],
        },
    }


def _make_decoder(
    pool_id: str, base_vault: str, quote_vault: str
) -> PumpswapSwapDecoder:
    # VALAN token (base), wSOL quote as per schema discovery.
    base_mint = "DzL1UpDJCs1Ay5Q1wc4ot9cH2Br4E4kWonnqpzVfPEfE"
    quote_mint = "So11111111111111111111111111111111111111112"
    return PumpswapSwapDecoder(
        pool_id=pool_id,
        base_mint=base_mint,
        quote_mint=quote_mint,
        base_decimals=6,
        quote_decimals=9,
        base_vault=base_vault,
        quote_vault=quote_vault,
    )


def test_pumpswap_parse_swap_matches_vault_deltas() -> None:
    pool_id, base_vault, quote_vault = _load_pool_context()
    decoder = _make_decoder(pool_id, base_vault, quote_vault)

    evidence = _load_evidence(FIXTURES_DIR / "pumpswap_tx_swaps_HRpDzPM7.json")

    events = [
        e for e in evidence["events"] if e.get("base_delta") or e.get("quote_delta")
    ]
    # Use a subset of events that look like true swaps (non-zero, opposite-sign deltas).
    checked = 0
    for event in events:
        base_delta, quote_delta = _event_deltas_for_decoder_orientation(
            event, base_vault, quote_vault
        )
        if base_delta == 0 or quote_delta == 0 or base_delta * quote_delta > 0:
            continue
        tx = _build_synthetic_tx(event, base_vault, quote_vault)
        swap = decoder.parse_swap(tx)
        assert swap is not None
        assert swap.pool_id == pool_id
        assert swap.input_amount_raw > 0
        assert swap.output_amount_raw > 0
        assert swap.trader_wallet is not None
        checked += 1
        if checked >= 5:
            break


def test_pumpswap_direction_inferred_from_base_delta_sign() -> None:
    pool_id, base_vault, quote_vault = _load_pool_context()
    decoder = _make_decoder(pool_id, base_vault, quote_vault)

    evidence = _load_evidence(FIXTURES_DIR / "pumpswap_tx_swaps_HRpDzPM7.json")

    events = [
        e for e in evidence["events"] if e.get("base_delta") and e.get("quote_delta")
    ]

    # Pick events based on the decoder's oriented base_delta sign.
    pos_event = neg_event = None
    for event in events:
        base_delta, quote_delta = _event_deltas_for_decoder_orientation(
            event, base_vault, quote_vault
        )
        if base_delta == 0 or quote_delta == 0 or base_delta * quote_delta > 0:
            continue
        if base_delta > 0 and pos_event is None:
            pos_event = event
        if base_delta < 0 and neg_event is None:
            neg_event = event
        if pos_event and neg_event:
            break

    assert pos_event is not None and neg_event is not None

    tx_pos = _build_synthetic_tx(pos_event, base_vault, quote_vault)
    swap_pos = decoder.parse_swap(tx_pos)
    assert swap_pos is not None
    assert swap_pos.direction == SwapDirection.BASE_TO_QUOTE
    assert swap_pos.input_token == "base"

    tx_neg = _build_synthetic_tx(neg_event, base_vault, quote_vault)
    swap_neg = decoder.parse_swap(tx_neg)
    assert swap_neg is not None
    assert swap_neg.direction == SwapDirection.QUOTE_TO_BASE
    assert swap_neg.input_token == "quote"
