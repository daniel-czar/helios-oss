"""Real-world swap validation fixtures from operator-supplied CSV samples.

This module provides test fixtures derived from private mainnet transaction
data when an operator supplies the corresponding CSV path through the declared
environment variable.

Each fixture represents a known swap with expected direction and amounts.
These fixtures are used to validate decoder behavior against real-world data.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
import os
from pathlib import Path
from typing import Any, Dict, List, Optional
import csv

from helios.constants import RAYDIUM_V4_PROGRAM_DEFAULT


class ExpectedDirection(Enum):
    """Expected swap direction from CSV comment analysis."""

    BUY_MEMECOIN = "buy"  # User buys memecoin with WSOL/stablecoin
    SELL_MEMECOIN = "sell"  # User sells memecoin for WSOL/stablecoin
    ROUTE_FIRST_LEG = "route"  # Multi-hop route (first leg only)


@dataclass
class SwapSample:
    """Curated swap sample from CSV with expected behavior."""

    signature: str
    pool_address: str
    dex_type: str
    comment: str
    expected_direction: ExpectedDirection
    # Amounts parsed from comment where available
    input_amount: Optional[Decimal] = None
    output_amount: Optional[Decimal] = None
    input_token_symbol: Optional[str] = None
    output_token_symbol: Optional[str] = None


# Known pool configurations from the CSV and documentation
POOL_CONFIGS: Dict[str, Dict[str, Any]] = {
    # Pumpswap pools
    "81EQKYLrW3ZYbQ2SjgaTUuvT3ALiHH6MHYs3MeuJ3mnz": {
        "dex_type": "pumpswap",
        "name": "FREDWICK7-WSOL",
        "base_mint": "FakeMint111111111111111111111111111111111111",  # FREDWICK7
        "quote_mint": "So11111111111111111111111111111111111111112",  # WSOL
        "base_decimals": 6,
        "quote_decimals": 9,
        "base_vault": "BaseVault111111111111111111111111111111111",
        "quote_vault": "QuoteVault11111111111111111111111111111111",
    },
    "GvmPwUq5UUARjUPTCf5zL8ntdTtt2TJ3qtxJqJaBVN2D": {
        "dex_type": "pumpswap",
        "name": "WSOL-NOTHING",
        "base_mint": "So11111111111111111111111111111111111111112",  # WSOL
        "quote_mint": "FakeMint222222222222222222222222222222222222",  # NOTHING
        "base_decimals": 9,
        "quote_decimals": 6,
        "base_vault": "BaseVault222222222222222222222222222222222",
        "quote_vault": "QuoteVault22222222222222222222222222222222",
    },
    # Raydium CPMM pools
    "9sgedeipPTTrZvZpsz3q13iaicU33GcDFrLyETtXhXBg": {
        "dex_type": "raydium_cpmm",
        "name": "WSOL-ORE3",
        "base_mint": "So11111111111111111111111111111111111111112",  # WSOL
        "quote_mint": "FakeMint333333333333333333333333333333333333",  # ORE3
        "base_decimals": 9,
        "quote_decimals": 11,  # 11 decimals for ORE3
        "base_vault": "BaseVault333333333333333333333333333333333",
        "quote_vault": "QuoteVault33333333333333333333333333333333",
    },
    "apt9FyhX6CStsvuiCm9H9ZKC3YXfQkV9QM4sCixTFSR": {
        "dex_type": "raydium_cpmm",
        "name": "USD1-PATRIOT",
        "base_mint": "FakeMint444444444444444444444444444444444444",  # USD1
        "quote_mint": "FakeMint555555555555555555555555555555555555",  # PATRIOT
        "base_decimals": 6,
        "quote_decimals": 6,
        "base_vault": "BaseVault444444444444444444444444444444444",
        "quote_vault": "QuoteVault44444444444444444444444444444444",
    },
    # Raydium V4 pools
    "FGMPMk6yzTrtMbdhfq3NLLcu9ZuKghMnTRW7qS5JTe2R": {
        "dex_type": "raydium_v4",
        "name": "FIGHT-WSOL",
        "base_mint": "FakeMint666666666666666666666666666666666666",  # FIGHT
        "quote_mint": "So11111111111111111111111111111111111111112",  # WSOL
        "base_decimals": 6,
        "quote_decimals": 9,
        "base_vault": "BaseVault555555555555555555555555555555555",
        "quote_vault": "QuoteVault55555555555555555555555555555555",
    },
    "3yDUPAFgJht8bfKbGGnsHVy38whu32DUNePf9soNfeWb": {
        "dex_type": "raydium_v4",
        "name": "PRIX-WSOL",
        "base_mint": "FakeMint777777777777777777777777777777777777",  # PRIX
        "quote_mint": "So11111111111111111111111111111111111111112",  # WSOL
        "base_decimals": 9,
        "quote_decimals": 9,
        "base_vault": "BaseVault666666666666666666666666666666666",
        "quote_vault": "QuoteVault66666666666666666666666666666666",
    },
    "58fzJMbX5PatnfJPqWWsqkVFPRKptkbb5r2vCw4Qq3z9": {
        "dex_type": "raydium_v4",
        "name": "WSOL-VINE",
        "base_mint": "So11111111111111111111111111111111111111112",  # WSOL
        "quote_mint": "FakeMint888888888888888888888888888888888888",  # VINE
        "base_decimals": 9,
        "quote_decimals": 6,
        "base_vault": "BaseVault777777777777777777777777777777777",
        "quote_vault": "QuoteVault77777777777777777777777777777777",
    },
    # Meteora DAMM v2 pools
    "8XWnh8VFALoww6RxBATc9VGmtDT6YYdP9KFxv5KY5Cqi": {
        "dex_type": "meteora",
        "name": "ALLO-WSOL",
        "base_mint": "FakeMint999999999999999999999999999999999999",  # ALLO
        "quote_mint": "So11111111111111111111111111111111111111112",  # WSOL
        "base_decimals": 6,
        "quote_decimals": 9,
        "base_vault": "BaseVault888888888888888888888888888888888",
        "quote_vault": "QuoteVault88888888888888888888888888888888",
    },
    # Raydium CLMM pools
    "AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS": {
        "dex_type": "raydium_clmm",
        "name": "WSOL-USD1",
        "base_mint": "So11111111111111111111111111111111111111112",  # WSOL
        "quote_mint": "FakeMintAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",  # USD1
        "base_decimals": 9,
        "quote_decimals": 6,
        "base_vault": "BaseVault999999999999999999999999999999999",
        "quote_vault": "QuoteVault99999999999999999999999999999999",
    },
    "3snF4hxh3BHw92B8sw24S7TUJZBfjgjYqnUnHVJYfobD": {
        "dex_type": "raydium_clmm",
        "name": "WSOL-DIMO",
        "base_mint": "So11111111111111111111111111111111111111112",  # WSOL
        "quote_mint": "FakeMintBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB",  # DIMO
        "base_decimals": 9,
        "quote_decimals": 6,
        "base_vault": "BaseVaultAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
        "quote_vault": "QuoteVaultAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    },
}


def _parse_direction_from_comment(comment: str) -> ExpectedDirection:
    """Infer expected direction from CSV comment text."""
    comment_lower = comment.lower()
    if "buys memecoin" in comment_lower or "user buys" in comment_lower:
        return ExpectedDirection.BUY_MEMECOIN
    if "sells memecoin" in comment_lower or "user sells" in comment_lower:
        return ExpectedDirection.SELL_MEMECOIN
    if "route" in comment_lower or "routed" in comment_lower:
        return ExpectedDirection.ROUTE_FIRST_LEG
    # Default to buy if unclear
    return ExpectedDirection.BUY_MEMECOIN


def _load_private_swap_samples(env_var: str) -> List[SwapSample]:
    """Load private swap samples from an operator-supplied CSV path."""

    configured_path = os.environ.get(env_var)
    if not configured_path:
        return []
    csv_path = Path(configured_path)
    if not csv_path.is_file():
        raise FileNotFoundError(
            f"{env_var} points to a missing private sample CSV: {csv_path}"
        )

    samples = []
    with csv_path.open(encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            direction = _parse_direction_from_comment(row["comment"])
            sample = SwapSample(
                signature=row["signature"],
                pool_address=row["pool_address"],
                dex_type=row["dex_type"],
                comment=row["comment"],
                expected_direction=direction,
            )
            samples.append(sample)
    if not samples:
        raise ValueError(f"{env_var} private sample CSV contains no rows: {csv_path}")
    return samples


def load_swap_validation_samples() -> List[SwapSample]:
    """Load the primary private swap sample set when explicitly configured."""

    return _load_private_swap_samples("HELIOS_PRIVATE_SWAP_VALIDATION_CSV")


def load_swap_field_validation_samples() -> List[SwapSample]:
    """Load the extended private sample set when explicitly configured."""

    return _load_private_swap_samples("HELIOS_PRIVATE_SWAP_FIELD_VALIDATION_CSV")


def get_pool_config(pool_address: str) -> Optional[Dict[str, Any]]:
    """Get pool configuration by address."""
    return POOL_CONFIGS.get(pool_address)


def get_samples_by_dex_type(dex_type: str) -> List[SwapSample]:
    """Get all samples for a specific DEX type."""
    all_samples = load_swap_validation_samples() + load_swap_field_validation_samples()
    return [s for s in all_samples if s.dex_type == dex_type]


def get_samples_by_pool(pool_address: str) -> List[SwapSample]:
    """Get all samples for a specific pool."""
    all_samples = load_swap_validation_samples() + load_swap_field_validation_samples()
    return [s for s in all_samples if s.pool_address == pool_address]


def build_synthetic_transaction(
    signature: str,
    pool_config: Dict[str, Any],
    direction: ExpectedDirection,
    input_amount_raw: int = 1_000_000_000,
    output_amount_raw: int = 100_000_000,
    slot: int = 200000000,
    block_time: int = 1700000000,
    pool_id: str | None = None,
) -> Dict[str, Any]:
    """Build a synthetic getTransaction-like payload for testing.

    Args:
        signature: Transaction signature
        pool_config: Pool configuration from POOL_CONFIGS
        direction: Expected swap direction
        input_amount_raw: Raw input amount in base units
        output_amount_raw: Raw output amount in base units
        slot: Block slot number
        block_time: Unix timestamp
        pool_id: Pool address (required for some decoders like Raydium V4).

    Returns:
        Dictionary matching getTransaction RPC response structure
    """
    base_mint = pool_config["base_mint"]
    quote_mint = pool_config["quote_mint"]
    base_decimals = pool_config["base_decimals"]
    quote_decimals = pool_config["quote_decimals"]
    base_vault = pool_config["base_vault"]
    quote_vault = pool_config["quote_vault"]

    trader = "TraderWallet111111111111111111111111111111111"

    # Determine pre/post balances based on direction
    if direction == ExpectedDirection.SELL_MEMECOIN:
        # User sells base (memecoin) for quote (WSOL/stable)
        # Base vault increases, quote vault decreases
        base_pre = 1_000_000_000_000  # Large starting balance
        base_post = base_pre + input_amount_raw
        quote_pre = 500_000_000_000
        quote_post = quote_pre - output_amount_raw
    else:  # BUY_MEMECOIN or ROUTE
        # User buys base (memecoin) with quote (WSOL/stable)
        # Base vault decreases, quote vault increases
        base_pre = 1_000_000_000_000
        base_post = base_pre - output_amount_raw
        quote_pre = 500_000_000_000
        quote_post = quote_pre + input_amount_raw

    message: Dict[str, Any] = {
        "accountKeys": [trader, base_vault, quote_vault],
    }
    if pool_config.get("dex_type") == "raydium_v4" and pool_id:
        message["instructions"] = [
            {
                "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                "accounts": [pool_id],
                "data": None,
            }
        ]

    return {
        "slot": slot,
        "blockTime": block_time,
        "transaction": {
            "signatures": [signature],
            "message": message,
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


# Pre-loaded samples for quick access in tests
PUMPSWAP_SAMPLES = [
    SwapSample(
        signature="2vcFgih71CX2jHJJf31jzVf31xf72TvMij6KH44QC68echrbJKiNXzJDhqJsYwZhzmqqXRHREgoCpRwaPLxu4PTu",
        pool_address="81EQKYLrW3ZYbQ2SjgaTUuvT3ALiHH6MHYs3MeuJ3mnz",
        dex_type="pumpswap",
        comment="User SELLS memecoin; 35,904,935.339023 FREDWICK7 for 3.471860938 WSOL",
        expected_direction=ExpectedDirection.SELL_MEMECOIN,
        input_amount=Decimal("35904935.339023"),
        output_amount=Decimal("3.471860938"),
        input_token_symbol="FREDWICK7",
        output_token_symbol="WSOL",
    ),
    SwapSample(
        signature="24cfahxfctukZBip1uNsjWR9gTnnF167ovpc9zUMXNY8oBaCkyHNa2YsVaZRFFHzkP6txDuF4WEHrP8hNJyykSaR",
        pool_address="81EQKYLrW3ZYbQ2SjgaTUuvT3ALiHH6MHYs3MeuJ3mnz",
        dex_type="pumpswap",
        comment="User BUYS memecoin; 0.99 WSOL for 10,615,663.355408 FREDWICK7",
        expected_direction=ExpectedDirection.BUY_MEMECOIN,
        input_amount=Decimal("0.99"),
        output_amount=Decimal("10615663.355408"),
        input_token_symbol="WSOL",
        output_token_symbol="FREDWICK7",
    ),
]

RAYDIUM_V4_SAMPLES = [
    SwapSample(
        signature="3SFMk65ntUVKBSyGqEyogLCVj6PNQ7EcBYB26d4X7N3HUpwYfRwzHHV9sqtVTJY5qyiUhcy4suuYKNA7pthWrPn2",
        pool_address="FGMPMk6yzTrtMbdhfq3NLLcu9ZuKghMnTRW7qS5JTe2R",
        dex_type="raydium_v4",
        comment="User BUYS memecoin; 120 WSOL for 2,806,430.576943 FIGHT",
        expected_direction=ExpectedDirection.BUY_MEMECOIN,
        input_amount=Decimal("120"),
        output_amount=Decimal("2806430.576943"),
        input_token_symbol="WSOL",
        output_token_symbol="FIGHT",
    ),
    SwapSample(
        signature="5phrPALPGyV2yPUE7CT2MXKcwXJod8uB4s624i3P5AaoQ1Z8YSjj8Sa8SZqgHTRHkD7iE1SqsAasnFvg4ssPQEcG",
        pool_address="FGMPMk6yzTrtMbdhfq3NLLcu9ZuKghMnTRW7qS5JTe2R",
        dex_type="raydium_v4",
        comment="User SELLS memecoin; 14,048,853,246.584176 FIGHT for 0.080972924 WSOL",
        expected_direction=ExpectedDirection.SELL_MEMECOIN,
        input_amount=Decimal("14048853246.584176"),
        output_amount=Decimal("0.080972924"),
        input_token_symbol="FIGHT",
        output_token_symbol="WSOL",
    ),
]

RAYDIUM_CPMM_SAMPLES = [
    SwapSample(
        signature="3bRTDsE9AcAK7kj7SUMTiqjGpDxTCPmz1YSeGTKGuYuA2rDTgangE1GYMrD4CZSg7eFzN8PwhmH3isxCMPctXRVK",
        pool_address="9sgedeipPTTrZvZpsz3q13iaicU33GcDFrLyETtXhXBg",
        dex_type="raydium_cpmm",
        comment="User SELLS memecoin; 15,165,491.91840636 ORE3 for 0.140029894 WSOL",
        expected_direction=ExpectedDirection.SELL_MEMECOIN,
        input_amount=Decimal("15165491.91840636"),
        output_amount=Decimal("0.140029894"),
        input_token_symbol="ORE3",
        output_token_symbol="WSOL",
    ),
    SwapSample(
        signature="A1xdjehQgiV6b4Dr3FFvDNLgKD52SLMdjUxV3iVMA9EYYTNrhsheSTqdkFK77J2bUkqg6sfiftv4wEowLhnSiWs",
        pool_address="9sgedeipPTTrZvZpsz3q13iaicU33GcDFrLyETtXhXBg",
        dex_type="raydium_cpmm",
        comment="User BUYS memecoin; 0.02475 WSOL for 2,426,892.773283521 ORE3",
        expected_direction=ExpectedDirection.BUY_MEMECOIN,
        input_amount=Decimal("0.02475"),
        output_amount=Decimal("2426892.773283521"),
        input_token_symbol="WSOL",
        output_token_symbol="ORE3",
    ),
]

METEORA_SAMPLES = [
    SwapSample(
        signature="3bsMLGnrhHWxFbnteHseS3eDd2iP1VfpWaBZZqbCocK3U6qExTkM4UxcWmCTq8SuH64PPcvghBaawxdCWUd1VBRM",
        pool_address="8XWnh8VFALoww6RxBATc9VGmtDT6YYdP9KFxv5KY5Cqi",
        dex_type="meteora",
        comment="Simple BUY; 0.060186619 WSOL for 754.291973 ALLO",
        expected_direction=ExpectedDirection.BUY_MEMECOIN,
        input_amount=Decimal("0.060186619"),
        output_amount=Decimal("754.291973"),
        input_token_symbol="WSOL",
        output_token_symbol="ALLO",
    ),
]
