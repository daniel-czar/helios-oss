# helios/utils/time_windows.py
"""
Time window utilities shared across orchestrator and collectors.

Google-style docstrings; timezone-aware datetimes are preferred. These helpers
avoid duplicate, slightly diverging implementations of 15s window math.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Tuple


def _ensure_aware(ts: datetime) -> datetime:
    """Return a timezone-aware datetime (UTC) from potentially naive input.

    Args:
        ts: Input datetime. If naive, it is treated as UTC.

    Returns:
        A timezone-aware datetime.
    """
    if ts.tzinfo is None or ts.tzinfo.utcoffset(ts) is None:  # naive
        return ts.replace(tzinfo=timezone.utc)
    return ts


def window_15s_anchor(ts: datetime) -> datetime:
    """Floor a timestamp to the previous 15-second boundary.

    Args:
        ts: Timestamp to align. Prefer timezone-aware (UTC) datetimes.

    Returns:
        Datetime floored to 15s boundaries (HH:MM:00, :15, :30, :45).
    """
    ts = _ensure_aware(ts)
    sec = (ts.second // 15) * 15
    return ts.replace(second=0, microsecond=0) + timedelta(seconds=sec)


def seconds_until_next_boundary(ts: datetime, interval: int = 15) -> float:
    """Compute seconds until the next aligned boundary.

    Args:
        ts: Current time. Prefer timezone-aware (UTC) datetimes.
        interval: Window size in seconds. Defaults to 15.

    Returns:
        Seconds (float) until the next boundary (>= 0.0).
    """
    ts = _ensure_aware(ts)
    interval = max(1, int(interval))
    sec = (ts.second // interval) * interval
    current_boundary = ts.replace(second=0, microsecond=0) + timedelta(seconds=sec)
    next_boundary = current_boundary + timedelta(seconds=interval)
    if next_boundary <= ts:
        next_boundary += timedelta(seconds=interval)
    return max(0.0, (next_boundary - ts).total_seconds())


def next_boundary(ts: datetime, interval: int = 15) -> datetime:
    """Return the next boundary datetime strictly after ts.

    Args:
        ts: Current time. Prefer timezone-aware (UTC) datetimes.
        interval: Window size in seconds. Defaults to 15.

    Returns:
        Datetime at the next boundary.
    """
    ts = _ensure_aware(ts)
    delta = seconds_until_next_boundary(ts, interval=interval)
    return ts + timedelta(seconds=delta)


def sort_key_event(
    slot_time: datetime | None, slot: int | None, sig_index: int | None
) -> Tuple[int, int, int]:
    """Deterministic sort key for per-pool events.

    Orders by anchored event time, then slot, then signature index. Missing values
    are treated as zero to keep ordering stable and total.

    Args:
        slot_time: Event timestamp; if provided, is floored to 15s boundary.
        slot: Chain slot number (monotonic per leader schedule).
        sig_index: Stable tie-breaker within the same slot.

    Returns:
        A tuple suitable for sorting.
    """
    if slot_time is not None:
        try:
            anchored = window_15s_anchor(slot_time)
            # Convert to epoch seconds for tuple ordering (int)
            t = int(anchored.timestamp())
        except Exception:
            t = 0
    else:
        t = 0
    s = int(slot) if isinstance(slot, int) else 0
    i = int(sig_index) if isinstance(sig_index, int) else 0
    return (t, s, i)
