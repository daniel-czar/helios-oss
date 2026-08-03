"""
Unit tests for `helios.schemas.pipeline_types`.

`TypedDict` types are primarily for static checking, but we still validate
runtime-visible contracts to prevent drift in persisted row shapes.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import get_type_hints

from helios.schemas.pipeline_types import TimeseriesSnapshotRow


class TestTimeseriesSnapshotRow:
    def test_typed_dict_is_total_false(self) -> None:
        """Row type is `total=False` (runtime: no required keys)."""
        assert TimeseriesSnapshotRow.__total__ is False  # type: ignore[attr-defined]
        assert TimeseriesSnapshotRow.__required_keys__ == frozenset()  # type: ignore[attr-defined]

    def test_annotations_include_critical_fields(self) -> None:
        """Includes key fields required by persistence and enrichment stages."""
        hints = get_type_hints(TimeseriesSnapshotRow, include_extras=False)
        assert hints["pool_address"] is str
        assert hints["timestamp"] is datetime
        assert hints["slot"] is int
        assert "liquidity_usd" in hints
        assert "volume_15s_usd" in hints
        assert "unique_traders_24h" in hints

    def test_can_construct_row_dict_with_expected_types(self) -> None:
        """TypedDict is compatible with normal dict construction at runtime."""
        row: TimeseriesSnapshotRow = {
            "pool_address": "pool",
            "timestamp": datetime.utcnow(),
            "slot": 1,
            "liquidity_usd": Decimal("123.45"),
            "tx_count_15s": 10,
            "collection_method": "rpc",
        }
        assert row["pool_address"] == "pool"
