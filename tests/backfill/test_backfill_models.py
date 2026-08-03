"""
Unit tests for `helios.backfill.models`.

This module is mostly TypedDict declarations; tests ensure the module imports and
the expected schema keys exist at runtime.
"""

from __future__ import annotations

from datetime import datetime, timezone

from helios.backfill.models import VolumeWindowRow


def test_volume_window_row_has_expected_annotations() -> None:
    assert "pool_id" in VolumeWindowRow.__annotations__
    assert "window_start" in VolumeWindowRow.__annotations__
    assert "window_end" in VolumeWindowRow.__annotations__
    assert "volume_usd" in VolumeWindowRow.__annotations__
    assert "closing_price" in VolumeWindowRow.__annotations__


def test_volume_window_row_is_dict_at_runtime() -> None:
    row: VolumeWindowRow = {
        "pool_id": "POOL",
        "window_start": datetime(2025, 1, 1, tzinfo=timezone.utc),
        "window_end": datetime(2025, 1, 1, 0, 0, 15, tzinfo=timezone.utc),
        "swap_count": 1,
        "volume_usd": "123.45",
    }
    assert isinstance(row, dict)
