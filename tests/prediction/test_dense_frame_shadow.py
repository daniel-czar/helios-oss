from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

import helios.prediction.dense_frame_shadow as dense_frame_shadow_module
from helios.prediction.dense_frame_shadow import shadow_fetch_dense_15s_base_frame


@pytest.mark.asyncio
async def test_shadow_fetch_returns_rows_on_success() -> None:
    dal = MagicMock()
    dal.get_dense_15s_base_frame = AsyncMock(return_value=[{"grid_ts": "x"}])
    out = await shadow_fetch_dense_15s_base_frame(
        dal=dal,
        pool_id="pool",
        creation_time=datetime(2026, 1, 1, tzinfo=timezone.utc),
        frontier_window_minutes=15,
        rows=60,
    )
    assert out == [{"grid_ts": "x"}]


@pytest.mark.asyncio
async def test_shadow_fetch_computes_grid_ts_end_correctly() -> None:
    dal = MagicMock()
    dal.get_dense_15s_base_frame = AsyncMock(return_value=[])

    creation = datetime(2026, 1, 20, 12, 0, 0, tzinfo=timezone.utc)
    await shadow_fetch_dense_15s_base_frame(
        dal=dal,
        pool_id="pool",
        creation_time=creation,
        frontier_window_minutes=15,
    )

    dal.get_dense_15s_base_frame.assert_called_once()
    call_kwargs = dal.get_dense_15s_base_frame.call_args.kwargs
    assert call_kwargs["grid_ts_end"] == datetime(
        2026, 1, 20, 12, 15, 0, tzinfo=timezone.utc
    )


@pytest.mark.asyncio
async def test_shadow_fetch_returns_none_on_exception(caplog: Any) -> None:
    dal = MagicMock()
    dal.get_dense_15s_base_frame = AsyncMock(side_effect=RuntimeError("boom"))
    with caplog.at_level("WARNING"):
        out = await shadow_fetch_dense_15s_base_frame(
            dal=dal,
            pool_id="pool",
            creation_time=datetime(2026, 1, 1, tzinfo=timezone.utc),
            frontier_window_minutes=15,
        )
    assert out is None
    assert "shadow fetch failed" in caplog.text.lower()


@pytest.mark.asyncio
async def test_shadow_fetch_logger_failure_still_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dal = MagicMock()
    dal.get_dense_15s_base_frame = AsyncMock(side_effect=RuntimeError("boom"))
    monkeypatch.setattr(
        dense_frame_shadow_module,
        "logger",
        MagicMock(warning=MagicMock(side_effect=Exception("log failed"))),
    )

    out = await shadow_fetch_dense_15s_base_frame(
        dal=dal,
        pool_id="pool",
        creation_time=datetime(2026, 1, 1, tzinfo=timezone.utc),
        frontier_window_minutes=15,
    )

    assert out is None


@pytest.mark.asyncio
async def test_shadow_fetch_accepts_naive_creation_time() -> None:
    dal = MagicMock()
    dal.get_dense_15s_base_frame = AsyncMock(return_value=[])
    creation = datetime(2026, 1, 20, 12, 0, 0)  # naive
    out = await shadow_fetch_dense_15s_base_frame(
        dal=dal,
        pool_id="pool",
        creation_time=creation,
        frontier_window_minutes=15,
    )
    assert out == []
    call_kwargs = dal.get_dense_15s_base_frame.call_args.kwargs
    assert call_kwargs["grid_ts_end"] == datetime(2026, 1, 20, 12, 15, 0)
