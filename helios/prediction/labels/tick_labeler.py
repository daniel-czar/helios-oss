"""Tick-based label computation for Stage 2 targets.

Computes path-dependent outcomes by scanning per-swap ticks ordered by
`(timestamp, slot, signature)`. This avoids intra-bin path errors from grid
sampling.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Iterable, Optional, TypedDict


class SwapTick(TypedDict):
    """Minimal tick required for Stage 2 labeling."""

    signature: str
    timestamp: datetime
    slot: int
    price: Decimal


@dataclass(frozen=True)
class TickLabelConfig:
    """Configuration for tick-based label computation."""

    stop_loss_pct: Decimal


@dataclass(frozen=True)
class TickLabelResult:
    """Computed Stage 2 label outputs."""

    label: str
    label_meta: dict[str, Any]

    max_multiple: Optional[Decimal]
    max_multiple_ts: Optional[datetime]
    max_multiple_signature: Optional[str]

    stop_loss_hit: bool
    stop_loss_hit_ts: Optional[datetime]
    stop_loss_hit_signature: Optional[str]


def classify_max_multiple(
    *, max_multiple: Optional[Decimal], has_baseline: bool, has_post_entry_ticks: bool
) -> str:
    """Classify a pool based on max multiple after entry.

    Args:
        max_multiple: Max observed price multiple (tick_price / baseline_price).
        has_baseline: Whether a baseline price was available at t_entry.
        has_post_entry_ticks: Whether any ticks existed after entry.

    Returns:
        A label string compatible with existing backfill summarizer categories.
    """

    if not has_baseline:
        return "NO_BASELINE"
    if not has_post_entry_ticks or max_multiple is None:
        return "NO_DATA"
    if max_multiple >= Decimal(10):
        return "10X_WINNER"
    if max_multiple >= Decimal(5):
        return "5X_WINNER"
    if max_multiple >= Decimal(2):
        return "2X_NEAR_WINNER"
    return "LOSER"


def compute_stage2_label_from_ticks(
    *,
    baseline_price: Optional[Decimal],
    ticks: Iterable[SwapTick],
    cfg: TickLabelConfig,
) -> TickLabelResult:
    """Compute Stage 2 label by replaying ticks after entry.

    Args:
        baseline_price: Baseline price at t_entry (quote per base). If None or <= 0, label is NO_BASELINE.
        ticks: Swap ticks in any order (will be deterministically sorted).
        cfg: Label configuration (stop loss percentage).

    Returns:
        TickLabelResult: label, audit signatures, and derived stats.
    """

    has_baseline = bool(baseline_price is not None and baseline_price > 0)
    stop_loss_threshold = Decimal(1) - cfg.stop_loss_pct

    ticks_list: list[SwapTick] = list(ticks)
    ticks_list.sort(
        key=lambda t: (
            t["timestamp"],
            int(t.get("slot", 0) or 0),
            t.get("signature", ""),
        )
    )

    meta: dict[str, Any] = {
        "ticks_total": len(ticks_list),
        "stop_loss_pct": str(cfg.stop_loss_pct),
    }

    if not has_baseline:
        return TickLabelResult(
            label="NO_BASELINE",
            label_meta=meta,
            max_multiple=None,
            max_multiple_ts=None,
            max_multiple_signature=None,
            stop_loss_hit=False,
            stop_loss_hit_ts=None,
            stop_loss_hit_signature=None,
        )

    baseline = baseline_price or Decimal(0)
    ticks_used = 0

    max_multiple: Optional[Decimal] = None
    max_multiple_ts: Optional[datetime] = None
    max_multiple_signature: Optional[str] = None

    stop_loss_hit = False
    stop_loss_hit_ts: Optional[datetime] = None
    stop_loss_hit_signature: Optional[str] = None

    for tick in ticks_list:
        price = tick.get("price")
        if price is None or price <= 0:
            continue
        multiple = price / baseline
        ticks_used += 1

        if max_multiple is None or multiple > max_multiple:
            max_multiple = multiple
            max_multiple_ts = tick["timestamp"]
            max_multiple_signature = tick.get("signature") or None

        if not stop_loss_hit and multiple <= stop_loss_threshold:
            stop_loss_hit = True
            stop_loss_hit_ts = tick["timestamp"]
            stop_loss_hit_signature = tick.get("signature") or None

    meta["ticks_used"] = ticks_used

    label = classify_max_multiple(
        max_multiple=max_multiple,
        has_baseline=has_baseline,
        has_post_entry_ticks=(ticks_used > 0),
    )

    return TickLabelResult(
        label=label,
        label_meta=meta,
        max_multiple=max_multiple,
        max_multiple_ts=max_multiple_ts,
        max_multiple_signature=max_multiple_signature,
        stop_loss_hit=stop_loss_hit,
        stop_loss_hit_ts=stop_loss_hit_ts,
        stop_loss_hit_signature=stop_loss_hit_signature,
    )
