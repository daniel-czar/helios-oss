# helios/backfill/models.py
"""Backfill models and types.

Reuses core SwapTransaction for aggregation. Defines a WriteContext for
provenance side-meta and a simple row type for 15s windows upserts.
"""
from __future__ import annotations

from datetime import datetime
from typing import TypedDict


class VolumeWindowRow(TypedDict, total=False):
    pool_id: str
    window_start: datetime
    window_end: datetime
    swap_count: int
    unique_traders: int
    volume_base_raw: int
    volume_quote_raw: int
    volume_usd: str
    buy_volume_usd: str
    sell_volume_usd: str
    closing_price: str
