# tests/prediction/labels/test_tick_labeler.py
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from helios.prediction.labels.tick_labeler import (
    TickLabelConfig,
    compute_stage2_label_from_ticks,
)


def _tick(*, ts: datetime, slot: int, sig: str, price: Decimal) -> dict:
    return {
        "signature": sig,
        "timestamp": ts,
        "slot": slot,
        "price": price,
    }


def test_returns_no_baseline_when_missing() -> None:
    cfg = TickLabelConfig(stop_loss_pct=Decimal("0.20"))
    base = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

    res = compute_stage2_label_from_ticks(
        baseline_price=None,
        ticks=[_tick(ts=base, slot=1, sig="a", price=Decimal("100"))],
        cfg=cfg,
    )

    assert res.label == "NO_BASELINE"
    assert res.stop_loss_hit is False
    assert res.max_multiple is None


def test_returns_no_data_when_no_ticks() -> None:
    cfg = TickLabelConfig(stop_loss_pct=Decimal("0.20"))
    res = compute_stage2_label_from_ticks(
        baseline_price=Decimal("100"),
        ticks=[],
        cfg=cfg,
    )
    assert res.label == "NO_DATA"
    assert res.stop_loss_hit is False
    assert res.max_multiple is None


def test_classifies_by_max_multiple() -> None:
    cfg = TickLabelConfig(stop_loss_pct=Decimal("0.20"))
    base = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

    res = compute_stage2_label_from_ticks(
        baseline_price=Decimal("100"),
        ticks=[
            _tick(
                ts=base + timedelta(seconds=2), slot=2, sig="b", price=Decimal("180")
            ),
            _tick(
                ts=base + timedelta(seconds=1), slot=1, sig="a", price=Decimal("250")
            ),
        ],
        cfg=cfg,
    )

    assert res.label == "2X_NEAR_WINNER"
    assert res.max_multiple is not None
    assert res.max_multiple == Decimal("2.5")
    assert res.max_multiple_signature == "a"


def test_records_first_stop_loss_hit() -> None:
    cfg = TickLabelConfig(stop_loss_pct=Decimal("0.20"))  # threshold 0.80x
    base = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

    res = compute_stage2_label_from_ticks(
        baseline_price=Decimal("100"),
        ticks=[
            _tick(ts=base + timedelta(seconds=1), slot=1, sig="a", price=Decimal("79")),
            _tick(ts=base + timedelta(seconds=2), slot=2, sig="b", price=Decimal("50")),
        ],
        cfg=cfg,
    )

    assert res.stop_loss_hit is True
    assert res.stop_loss_hit_signature == "a"
    assert res.stop_loss_hit_ts == base + timedelta(seconds=1)


def test_sorts_ticks_deterministically() -> None:
    cfg = TickLabelConfig(stop_loss_pct=Decimal("0.10"))
    base = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    ts = base + timedelta(seconds=1)

    res = compute_stage2_label_from_ticks(
        baseline_price=Decimal("100"),
        ticks=[
            _tick(ts=ts, slot=2, sig="b", price=Decimal("101")),
            _tick(ts=ts, slot=1, sig="a", price=Decimal("105")),
        ],
        cfg=cfg,
    )

    assert res.max_multiple_signature == "a"
    assert res.max_multiple == Decimal("1.05")
