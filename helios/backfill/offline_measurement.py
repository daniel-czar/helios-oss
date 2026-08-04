"""Pure offline helpers for demonstrating one Helios measurement observation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import TypedDict

from helios.constants import (
    USDC_MINT_ADDRESS,
    USDT_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
)
from helios.schemas.volume import SwapTransaction, VolumeWindow
from helios.utils.pricing_leg import select_base_currency_leg
from helios.utils.swap_pricing import PricingResult, VaultSource, calculate_swap_price


DIRECT_USD_MINTS = frozenset((USDC_MINT_ADDRESS, USDT_MINT_ADDRESS, USD1_MINT_ADDRESS))
WINDOW_SECONDS = 15


class OfflineMeasurementError(ValueError):
    """Raised when evidence cannot satisfy the offline measurement contract."""


class ObservedMeasurementRow(TypedDict):
    """JSON-ready representation derived from the included fixture events."""

    pool_id: str
    window_start: str
    window_end: str
    included_swap_count: int
    included_unique_fee_payers: int
    volume_base_raw: int
    volume_quote_raw: int
    volume_usd: str
    buy_volume_usd: str
    sell_volume_usd: str
    post_swap_reserve_price_usd_per_base: str | None
    activity_source: str
    state_observed_at: str | None
    seconds_from_state_observation_to_window_end: int | None
    base_reserve_after_raw: int | None
    quote_reserve_after_raw: int | None
    reserve_state_source: str | None


def _require_utc(value: datetime, *, field_name: str) -> datetime:
    """Return a UTC timestamp or fail when the input is not timezone-aware."""

    if value.tzinfo is None or value.utcoffset() is None:
        raise OfflineMeasurementError(f"{field_name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _decimal_text(value: Decimal) -> str:
    """Serialize a decimal without scientific notation."""

    return format(value, "f")


def prepare_direct_usd_swap(
    swap: SwapTransaction,
    *,
    ratio_min_usd: Decimal = Decimal("1"),
    ratio_min_sol: Decimal = Decimal("0.01"),
) -> PricingResult:
    """Attach direct-USD volume and shared Helios pricing to a decoded swap.

    This helper deliberately supports only swaps with an unambiguous stablecoin
    leg. It does not call an oracle and therefore rejects WSOL-only pricing.

    Args:
        swap: Decoded swap with token metadata and optional post-swap reserves.
        ratio_min_usd: Dust floor passed to the shared pricing helper.
        ratio_min_sol: SOL dust floor passed to the shared pricing helper.

    Returns:
        PricingResult: The shared Helios pricing result attached to ``swap``.

    Raises:
        OfflineMeasurementError: If the swap lacks an unambiguous direct-USD
            leg or cannot produce a price.
    """

    leg = select_base_currency_leg(
        base_mint=swap.base_mint,
        quote_mint=swap.quote_mint,
        direction=swap.direction,
        input_amount_raw=swap.input_amount_raw,
        output_amount_raw=swap.output_amount_raw,
    )
    if leg is None or leg.mint not in DIRECT_USD_MINTS:
        raise OfflineMeasurementError(
            "offline walkthrough requires one unambiguous direct-USD stablecoin leg"
        )

    volume_usd = Decimal(leg.amount_raw) / (Decimal(10) ** leg.decimals)
    vault_source: VaultSource = (
        "postTokenBalances"
        if swap.pool_coin_after is not None and swap.pool_pc_after is not None
        else "none"
    )
    pricing = calculate_swap_price(
        base_mint=swap.base_mint,
        quote_mint=swap.quote_mint,
        base_decimals=swap.base_decimals,
        quote_decimals=swap.quote_decimals,
        direction=swap.direction,
        input_amount_raw=swap.input_amount_raw,
        output_amount_raw=swap.output_amount_raw,
        pool_coin_after=swap.pool_coin_after,
        pool_pc_after=swap.pool_pc_after,
        prefer_reserves=True,
        ratio_min_usd=ratio_min_usd,
        ratio_min_sol=ratio_min_sol,
        vault_source=vault_source,
    )
    if pricing.price is None:
        raise OfflineMeasurementError(
            f"decoded swap did not produce a usable price: {pricing.status}"
        )

    swap.volume_usd = volume_usd
    swap.price_per_token = pricing.price
    swap.vault_source = vault_source
    return pricing


def serialize_observed_15s_window(window: VolumeWindow) -> ObservedMeasurementRow:
    """Serialize one aligned window produced from the included fixture events.

    The returned counts and volumes describe only events supplied to
    ``VolumeCalculator``. This helper neither infers zero activity nor claims
    complete historical coverage of the surrounding chain interval.

    Args:
        window: Current 15-second window produced by ``VolumeCalculator``.

    Returns:
        ObservedMeasurementRow: JSON-ready fixture-derived measurement.

    Raises:
        OfflineMeasurementError: If the window or reserve observation violates
            the walkthrough's UTC-alignment and half-open interval contract.
    """

    window_start = _require_utc(
        window.window_start,
        field_name="window.window_start",
    )
    window_end = _require_utc(
        window.window_end,
        field_name="window.window_end",
    )
    if window_end - window_start != timedelta(seconds=WINDOW_SECONDS):
        raise OfflineMeasurementError("measured window must be exactly 15 seconds")
    if window_start.second % WINDOW_SECONDS != 0 or window_start.microsecond != 0:
        raise OfflineMeasurementError(
            "measured window must align to a 15-second boundary"
        )

    state_observed_at: datetime | None = None
    base_reserve_after_raw: int | None = None
    quote_reserve_after_raw: int | None = None
    reserve_state_source: str | None = None
    if window.last_swap_in_window is not None:
        state_payload = window.last_swap_in_window
        candidate_timestamp = state_payload.get("timestamp")
        candidate_base = state_payload.get("pool_coin_after")
        candidate_quote = state_payload.get("pool_pc_after")
        if (
            isinstance(candidate_timestamp, datetime)
            and isinstance(candidate_base, int)
            and isinstance(candidate_quote, int)
        ):
            observed_at = _require_utc(
                candidate_timestamp,
                field_name="reserve_state.timestamp",
            )
            if not window_start <= observed_at < window_end:
                raise OfflineMeasurementError(
                    "reserve state timestamp must fall inside its half-open window"
                )
            state_observed_at = observed_at
            base_reserve_after_raw = candidate_base
            quote_reserve_after_raw = candidate_quote
            reserve_state_source = "postTokenBalances"

    seconds_to_window_end = (
        int((window_end - state_observed_at).total_seconds())
        if state_observed_at is not None
        else None
    )
    return {
        "pool_id": window.pool_id,
        "window_start": window_start.isoformat(),
        "window_end": window_end.isoformat(),
        "included_swap_count": window.swap_count,
        "included_unique_fee_payers": window.unique_traders,
        "volume_base_raw": window.volume_base_raw,
        "volume_quote_raw": window.volume_quote_raw,
        "volume_usd": _decimal_text(window.volume_usd),
        "buy_volume_usd": _decimal_text(window.buy_volume_usd),
        "sell_volume_usd": _decimal_text(window.sell_volume_usd),
        "post_swap_reserve_price_usd_per_base": (
            _decimal_text(window.closing_price)
            if window.closing_price is not None
            else None
        ),
        "activity_source": "volume_calculator_from_included_fixture_events",
        "state_observed_at": (
            state_observed_at.isoformat() if state_observed_at is not None else None
        ),
        "seconds_from_state_observation_to_window_end": seconds_to_window_end,
        "base_reserve_after_raw": base_reserve_after_raw,
        "quote_reserve_after_raw": quote_reserve_after_raw,
        "reserve_state_source": reserve_state_source,
    }


__all__ = [
    "ObservedMeasurementRow",
    "OfflineMeasurementError",
    "prepare_direct_usd_swap",
    "serialize_observed_15s_window",
]
