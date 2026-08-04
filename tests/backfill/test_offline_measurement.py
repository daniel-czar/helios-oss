"""Tests for the public-safe offline measurement presentation adapter."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from helios.backfill.offline_measurement import (
    OfflineMeasurementError,
    prepare_direct_usd_swap,
    serialize_observed_15s_window,
)
from helios.calculators.volume_calculator import VolumeCalculator
from helios.constants import USD1_MINT_ADDRESS, WSOL_MINT_ADDRESS
from helios.schemas.volume import (
    InstructionType,
    SwapDirection,
    SwapTransaction,
)


def _direct_usd_swap() -> SwapTransaction:
    """Build one deterministic direct-USD swap with post-swap reserve state."""

    return SwapTransaction(
        signature="public-fixture-signature",
        slot=366_111_249,
        timestamp=datetime(2025, 9, 11, 12, 32, 28, tzinfo=timezone.utc),
        pool_id="public-pool",
        instruction_type=InstructionType.SWAP_BASE_IN,
        base_mint=WSOL_MINT_ADDRESS,
        quote_mint=USD1_MINT_ADDRESS,
        base_decimals=9,
        quote_decimals=6,
        input_amount_raw=515_108_987,
        output_amount_raw=116_017_925,
        input_amount_ui=Decimal("0.515108987"),
        output_amount_ui=Decimal("116.017925"),
        direction=SwapDirection.BASE_TO_QUOTE,
        input_token="base",
        output_token="quote",
        trader_wallet="public-fee-payer",
        pool_coin_after=229_678_384_631,
        pool_pc_after=51_743_772_377,
    )


def test_prepare_direct_usd_swap_attaches_volume_price_and_provenance() -> None:
    swap = _direct_usd_swap()

    pricing = prepare_direct_usd_swap(swap)

    assert swap.volume_usd == Decimal("116.017925")
    assert swap.price_per_token == pricing.price
    assert swap.vault_source == "postTokenBalances"
    assert pricing.source == "reserves"
    assert pricing.status == "ok"


def test_prepare_direct_usd_swap_rejects_oracle_dependent_pair() -> None:
    swap = _direct_usd_swap()
    swap.base_mint = "NON_CANONICAL_BASE"
    swap.quote_mint = WSOL_MINT_ADDRESS

    with pytest.raises(OfflineMeasurementError, match="direct-USD"):
        prepare_direct_usd_swap(swap)


def test_observed_window_serializes_only_included_fixture_measurement() -> None:
    swap = _direct_usd_swap()
    prepare_direct_usd_swap(swap)
    calculator = VolumeCalculator(SimpleNamespace())
    calculator.process_swap(swap, swap.timestamp)
    window = calculator.pool_states[swap.pool_id].current_15s_window
    assert window is not None

    row = serialize_observed_15s_window(window)

    assert row["included_swap_count"] == 1
    assert row["included_unique_fee_payers"] == 1
    assert row["volume_usd"] == "116.017925"
    assert row["sell_volume_usd"] == "116.017925"
    assert row["buy_volume_usd"] == "0"
    assert row["state_observed_at"] == swap.timestamp.isoformat()
    assert row["seconds_from_state_observation_to_window_end"] == 2
    assert row["base_reserve_after_raw"] == swap.pool_coin_after


def test_observed_window_requires_aligned_start() -> None:
    swap = _direct_usd_swap()
    prepare_direct_usd_swap(swap)
    calculator = VolumeCalculator(SimpleNamespace())
    calculator.process_swap(swap, swap.timestamp)
    window = calculator.pool_states[swap.pool_id].current_15s_window
    assert window is not None

    window.window_start += timedelta(seconds=1)
    window.window_end += timedelta(seconds=1)

    with pytest.raises(OfflineMeasurementError, match="align"):
        serialize_observed_15s_window(window)


@pytest.mark.parametrize(
    "state_timestamp",
    [
        datetime(2025, 9, 11, 12, 32, 14, tzinfo=timezone.utc),
        datetime(2025, 9, 11, 12, 32, 30, tzinfo=timezone.utc),
    ],
)
def test_observed_window_rejects_reserve_timestamp_outside_half_open_window(
    state_timestamp: datetime,
) -> None:
    swap = _direct_usd_swap()
    prepare_direct_usd_swap(swap)
    calculator = VolumeCalculator(SimpleNamespace())
    calculator.process_swap(swap, swap.timestamp)
    window = calculator.pool_states[swap.pool_id].current_15s_window
    assert window is not None
    assert window.last_swap_in_window is not None
    window.last_swap_in_window["timestamp"] = state_timestamp

    with pytest.raises(OfflineMeasurementError, match="half-open"):
        serialize_observed_15s_window(window)
