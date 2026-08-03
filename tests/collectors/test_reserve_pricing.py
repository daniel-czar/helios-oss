from __future__ import annotations

import logging
from types import SimpleNamespace
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from helios.collectors.volume_collector import VolumeCollector
from helios.schemas.volume import SwapTransaction, InstructionType, SwapDirection
from helios.constants import USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS


class DummyOracle:
    async def lamports_to_usd(self, lamports: int) -> Decimal:
        # 1 SOL = 100 USD for tests
        return Decimal(lamports) / Decimal(10**9) * Decimal(100)

    async def get_sol_usd_price(self) -> Decimal:
        return Decimal(100)


def _make_collector(
    enable_reserve_pricing: bool, logger: logging.Logger | None = None
) -> VolumeCollector:
    cfg = SimpleNamespace(
        VOLUME_PRICE_FROM_RESERVES=enable_reserve_pricing,
        # Minimal init-time config surface used by VolumeCollector in this helper.
        VOLUME_ALIGN_TO_BLOCKTIME=False,
        VOLUME_GETTX_CONCURRENCY=5,
        VOLUME_BATCH_SIZE=10,
    )
    return VolumeCollector(
        ws_client=None,
        rpc_client=None,
        config=cfg,
        price_oracle=DummyOracle(),
        logger=logger,
        pipeline=None,
    )


def _swap_template(**overrides):
    base = dict(
        signature="sig",
        slot=0,
        timestamp=datetime.now(timezone.utc),
        pool_id="pool1",
        instruction_type=InstructionType.SWAP_BASE_IN,
        base_mint="BASE1111111111111111111111111111111111111",
        quote_mint=USDC_MINT_ADDRESS,
        base_decimals=9,
        quote_decimals=6,
        input_amount_raw=0,
        output_amount_raw=0,
        input_amount_ui=Decimal("0"),
        output_amount_ui=Decimal("0"),
        direction=SwapDirection.BASE_TO_QUOTE,
        input_token="base",
        output_token="quote",
        pool_coin_after=0,
        pool_pc_after=0,
    )
    base.update(overrides)
    return SwapTransaction(**base)


@pytest.mark.asyncio
async def test_reserve_pricing_calculation():
    """
    Test reserve-based pricing formula:
    price = (quote_reserve / 10^quote_decimals) / (base_reserve / 10^base_decimals)

    With 1 SOL base reserve and 30 USDC quote reserve:
    price = (30M / 10^6) / (1B / 10^9) = 30 / 1 = 30 USDC per SOL
    """
    logger = logging.getLogger("test.reserve.ok")
    c = _make_collector(True, logger)

    swap = _swap_template(
        # 1 SOL reserve (9 dec), 30 USDC reserve (6 dec)
        pool_coin_after=1_000_000_000,
        pool_pc_after=30_000_000,
        input_token="base",
        output_token="quote",
        input_amount_ui=Decimal("0.5"),
        output_amount_ui=Decimal("15"),  # consistent with 30 USDC/SOL
        input_amount_raw=500_000_000,
        output_amount_raw=15_000_000,
    )

    await c._calculate_usd_value(swap)

    assert swap.price_per_token == Decimal("30")
    assert swap.volume_usd == Decimal("15")


@pytest.mark.asyncio
async def test_zero_or_missing_reserves_falls_back_to_ratio():
    c = _make_collector(True)

    # Reserves absent -> 0; ratio = 20 (10/0.5)
    swap = _swap_template(
        pool_coin_after=0,
        pool_pc_after=0,
        input_token="base",
        output_token="quote",
        input_amount_ui=Decimal("0.5"),
        output_amount_ui=Decimal("10"),
        input_amount_raw=500_000_000,
        output_amount_raw=10_000_000,
    )

    await c._calculate_usd_value(swap)

    assert swap.price_per_token == Decimal("20")
    assert swap.volume_usd == Decimal("10")


@pytest.mark.asyncio
async def test_config_disabled_uses_ratio_only():
    c = _make_collector(False)

    # Reserves would imply 30, but ratio implies 20 -> expect 20 when flag disabled
    swap = _swap_template(
        pool_coin_after=1_000_000_000,
        pool_pc_after=30_000_000,
        input_token="base",
        output_token="quote",
        input_amount_ui=Decimal("0.5"),
        output_amount_ui=Decimal("10"),
        input_amount_raw=500_000_000,
        output_amount_raw=10_000_000,
    )

    await c._calculate_usd_value(swap)

    assert swap.price_per_token == Decimal("20")
    assert swap.volume_usd == Decimal("10")


@pytest.mark.asyncio
async def test_large_divergence_prefers_reserves():
    c = _make_collector(True)

    # Reserves -> 30; ratio -> 20
    swap = _swap_template(
        pool_coin_after=1_000_000_000,
        pool_pc_after=30_000_000,
        input_token="base",
        output_token="quote",
        input_amount_ui=Decimal("0.5"),
        output_amount_ui=Decimal("10"),
        input_amount_raw=500_000_000,
        output_amount_raw=10_000_000,
    )

    await c._calculate_usd_value(swap)

    # Price still prefers reserves (30); USD volume is driven by the
    # base-currency leg (USDC) and remains equal to the USDC amount (10).
    assert swap.price_per_token == Decimal("30")
    assert swap.volume_usd == Decimal("10")


@pytest.mark.asyncio
async def test_wsol_quote_with_reserves():
    c = _make_collector(True)

    swap = _swap_template(
        quote_mint=WSOL_MINT_ADDRESS,
        # Reserves: 1 BASE (9 dec), 2 SOL (9 dec)
        pool_coin_after=1_000_000_000,
        pool_pc_after=2_000_000_000,
        base_decimals=9,
        quote_decimals=9,
        input_token="base",
        output_token="quote",
        input_amount_ui=Decimal("0.5"),
        output_amount_ui=Decimal("1"),
        input_amount_raw=500_000_000,
        output_amount_raw=1_000_000_000,
    )

    await c._calculate_usd_value(swap)

    # Price in SOL: 2 SOL per BASE; USD = 0.5 * 2 * 100 = 100
    assert swap.price_per_token == Decimal("2")
    assert swap.volume_usd == Decimal("100")


@pytest.mark.asyncio
async def test_extreme_decimals():
    """
    Extreme decimals scaling check:
    db=1, dq=18, B=1000, Q=5e21
    price = (Q / 10^18) / (B / 10^1) = 5_000 / 100 = 50
    """
    c = _make_collector(True)

    # Base has 1 decimal; quote has 18 decimals.
    # B = 1000, Q = 5e21 (which is 5000 with 18 decimals)
    swap = _swap_template(
        quote_mint="ExtremesQuoteMint",
        base_decimals=1,
        quote_decimals=18,
        pool_coin_after=1000,
        pool_pc_after=5_000_000_000_000_000_000_000,
        input_token="base",
        output_token="quote",
        input_amount_ui=Decimal("1"),
        output_amount_ui=Decimal("5"),
    )

    await c._calculate_usd_value(swap)

    # price = Q * 10^(db - dq) / B = 5e21 * 10^-17 / 1000 = 50000 / 1000 = 50
    assert swap.price_per_token == Decimal("50")


@pytest.mark.asyncio
async def test_no_warning_when_prices_close(caplog):
    caplog.set_level(logging.WARNING)
    logger = logging.getLogger("test.reserve.tolerance")
    c = _make_collector(True, logger)

    # Reserves -> 30; Ratio -> 29 (within 10%)
    swap = _swap_template(
        pool_coin_after=1_000_000_000,
        pool_pc_after=30_000_000,
        input_token="base",
        output_token="quote",
        input_amount_ui=Decimal("0.5"),
        output_amount_ui=Decimal("14.5"),
    )

    await c._calculate_usd_value(swap)

    assert not any(
        "Large price difference" in rec.getMessage() for rec in caplog.records
    )
