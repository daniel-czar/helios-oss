from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from helios.database.dense_15s_frame import (
    DENSE_15S_BASE_FRAME_SQL,
    align_to_15s_boundary,
)
from helios.prediction.dense_frame_fetcher import Dense15sFrameFetcher


# ---------------------------------------------------------------------------
# Existing tests — align_to_15s_boundary & SQL constant
# ---------------------------------------------------------------------------


def test_align_to_15s_boundary_floors_to_last_boundary() -> None:
    assert align_to_15s_boundary(
        datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    ) == datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    assert align_to_15s_boundary(
        datetime(2026, 1, 1, 0, 0, 14, tzinfo=timezone.utc)
    ) == datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    assert align_to_15s_boundary(
        datetime(2026, 1, 1, 0, 0, 15, tzinfo=timezone.utc)
    ) == datetime(2026, 1, 1, 0, 0, 15, tzinfo=timezone.utc)
    assert align_to_15s_boundary(
        datetime(2026, 1, 1, 0, 0, 29, tzinfo=timezone.utc)
    ) == datetime(2026, 1, 1, 0, 0, 15, tzinfo=timezone.utc)


def test_align_to_15s_boundary_assumes_utc_when_naive() -> None:
    out = align_to_15s_boundary(datetime(2026, 1, 1, 0, 0, 29))
    assert out.tzinfo == timezone.utc
    assert out == datetime(2026, 1, 1, 0, 0, 15, tzinfo=timezone.utc)


def test_dense_15s_sql_uses_base_tables_only() -> None:
    sql = DENSE_15S_BASE_FRAME_SQL.lower()
    assert "generate_series" in sql
    assert "pool_timeseries" in sql
    assert "volume_windows_15s" in sql
    assert "swap_transactions" not in sql


def test_dense_15s_sql_exposes_priced_volume_quality_flag() -> None:
    sql = DENSE_15S_BASE_FRAME_SQL.lower()
    assert "priced_volume_available" in sql
    assert "coalesce(v.swap_count, ptx.tx_count_15s, 0) = 0" in sql
    assert "coalesce(v.volume_usd, ptx.volume_15s_usd, 0) > 0" in sql


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

POOL = "So11111111111111111111111111111111111111112"
TS_A = datetime(2026, 3, 1, 12, 0, 0, tzinfo=timezone.utc)
TS_B = datetime(2026, 3, 1, 12, 0, 15, tzinfo=timezone.utc)
TS_C = datetime(2026, 3, 1, 12, 0, 30, tzinfo=timezone.utc)


def _make_fetcher(
    return_value: list[dict[str, object]] | None = None,
    side_effect: Exception | None = None,
) -> Dense15sFrameFetcher:
    dal = MagicMock()
    if side_effect:
        dal.get_dense_15s_base_frame = AsyncMock(side_effect=side_effect)
    else:
        dal.get_dense_15s_base_frame = AsyncMock(
            return_value=return_value if return_value is not None else []
        )
    return Dense15sFrameFetcher(dal=dal)


# ---------------------------------------------------------------------------
# Dense15sFrameFetcher — line-coverage tests
# ---------------------------------------------------------------------------


class TestFetchDenseWindowDf:
    """Tests for fetch_dense_window_df (DataFrame path)."""

    @pytest.mark.asyncio
    async def test_happy_path_returns_sorted_utc_dataframe(self) -> None:
        rows = [
            {"grid_ts": TS_C.isoformat(), "price": 1.0},
            {"grid_ts": TS_A.isoformat(), "price": 3.0},
            {"grid_ts": TS_B.isoformat(), "price": 2.0},
        ]
        fetcher = _make_fetcher(rows)
        df = await fetcher.fetch_dense_window_df(pool_id=POOL, grid_ts_end=TS_C)

        assert len(df) == 3
        assert list(df["price"]) == [3.0, 2.0, 1.0]  # sorted by grid_ts asc
        assert df["grid_ts"].dt.tz is not None  # UTC-aware

    @pytest.mark.asyncio
    async def test_defaults_to_utc_now_when_grid_ts_end_omitted(self) -> None:
        fetcher = _make_fetcher([])
        fake_now = datetime(2026, 6, 15, 8, 0, 0, tzinfo=timezone.utc)
        with patch("helios.prediction.dense_frame_fetcher.datetime") as mock_dt:
            mock_dt.now.return_value = fake_now
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            await fetcher.fetch_dense_window_df(pool_id=POOL)

        fetcher.dal.get_dense_15s_base_frame.assert_called_once_with(
            pool_id=POOL, grid_ts_end=fake_now, rows=None
        )

    @pytest.mark.asyncio
    async def test_passes_explicit_grid_ts_end_and_rows(self) -> None:
        fetcher = _make_fetcher([])
        await fetcher.fetch_dense_window_df(pool_id=POOL, grid_ts_end=TS_A, rows=120)
        fetcher.dal.get_dense_15s_base_frame.assert_called_once_with(
            pool_id=POOL, grid_ts_end=TS_A, rows=120
        )

    @pytest.mark.asyncio
    async def test_empty_dal_result_returns_empty_dataframe(self) -> None:
        fetcher = _make_fetcher([])
        df = await fetcher.fetch_dense_window_df(pool_id=POOL, grid_ts_end=TS_A)
        assert df.empty

    @pytest.mark.asyncio
    async def test_no_grid_ts_column_skips_sort(self) -> None:
        """Rows without a grid_ts key → no sort, no datetime conversion."""
        rows: list[dict[str, object]] = [{"price": 2.0}, {"price": 1.0}]
        fetcher = _make_fetcher(rows)
        df = await fetcher.fetch_dense_window_df(pool_id=POOL, grid_ts_end=TS_A)
        assert list(df["price"]) == [2.0, 1.0]  # original order preserved

    @pytest.mark.asyncio
    async def test_unparseable_grid_ts_hits_except_branch(self) -> None:
        """Non-datetime grid_ts triggers the bare except and returns df as-is."""
        rows = [
            {"grid_ts": "not-a-date", "v": 1},
            {"grid_ts": "also-bad", "v": 2},
        ]
        fetcher = _make_fetcher(rows)
        df = await fetcher.fetch_dense_window_df(pool_id=POOL, grid_ts_end=TS_A)
        # Should still return a DataFrame (exception swallowed)
        assert len(df) == 2
        assert "grid_ts" in df.columns


class TestFetchDenseWindowRows:
    """Tests for fetch_dense_window_rows (raw-rows path)."""

    @pytest.mark.asyncio
    async def test_happy_path_returns_dal_rows_verbatim(self) -> None:
        rows = [{"grid_ts": TS_A.isoformat(), "price": 5.0}]
        fetcher = _make_fetcher(rows)
        out = await fetcher.fetch_dense_window_rows(pool_id=POOL, grid_ts_end=TS_A)
        assert out == rows

    @pytest.mark.asyncio
    async def test_defaults_to_utc_now_when_grid_ts_end_omitted(self) -> None:
        fetcher = _make_fetcher([])
        fake_now = datetime(2026, 6, 15, 8, 0, 0, tzinfo=timezone.utc)
        with patch("helios.prediction.dense_frame_fetcher.datetime") as mock_dt:
            mock_dt.now.return_value = fake_now
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            await fetcher.fetch_dense_window_rows(pool_id=POOL)

        fetcher.dal.get_dense_15s_base_frame.assert_called_once_with(
            pool_id=POOL, grid_ts_end=fake_now, rows=None
        )

    @pytest.mark.asyncio
    async def test_passes_explicit_end_and_rows(self) -> None:
        fetcher = _make_fetcher([])
        await fetcher.fetch_dense_window_rows(pool_id=POOL, grid_ts_end=TS_B, rows=60)
        fetcher.dal.get_dense_15s_base_frame.assert_called_once_with(
            pool_id=POOL, grid_ts_end=TS_B, rows=60
        )


# ---------------------------------------------------------------------------
# Boring edge cases
# ---------------------------------------------------------------------------


class TestBoringEdgeCases:
    @pytest.mark.asyncio
    async def test_single_row_df(self) -> None:
        fetcher = _make_fetcher([{"grid_ts": TS_A.isoformat(), "x": 1}])
        df = await fetcher.fetch_dense_window_df(pool_id=POOL, grid_ts_end=TS_A)
        assert len(df) == 1
        assert df["grid_ts"].iloc[0] == pd.Timestamp(TS_A)

    @pytest.mark.asyncio
    async def test_already_sorted_input_unchanged(self) -> None:
        rows = [
            {"grid_ts": TS_A.isoformat(), "v": 1},
            {"grid_ts": TS_B.isoformat(), "v": 2},
            {"grid_ts": TS_C.isoformat(), "v": 3},
        ]
        fetcher = _make_fetcher(rows)
        df = await fetcher.fetch_dense_window_df(pool_id=POOL, grid_ts_end=TS_C)
        assert list(df["v"]) == [1, 2, 3]

    @pytest.mark.asyncio
    async def test_reverse_sorted_input_gets_reordered(self) -> None:
        rows = [
            {"grid_ts": TS_C.isoformat(), "v": 3},
            {"grid_ts": TS_B.isoformat(), "v": 2},
            {"grid_ts": TS_A.isoformat(), "v": 1},
        ]
        fetcher = _make_fetcher(rows)
        df = await fetcher.fetch_dense_window_df(pool_id=POOL, grid_ts_end=TS_C)
        assert list(df["v"]) == [1, 2, 3]

    @pytest.mark.asyncio
    async def test_rows_none_forwarded_to_dal(self) -> None:
        fetcher = _make_fetcher([])
        await fetcher.fetch_dense_window_df(pool_id=POOL, grid_ts_end=TS_A, rows=None)
        fetcher.dal.get_dense_15s_base_frame.assert_called_once_with(
            pool_id=POOL, grid_ts_end=TS_A, rows=None
        )

    def test_frozen_dataclass_rejects_mutation(self) -> None:
        fetcher = _make_fetcher([])
        with pytest.raises(AttributeError):
            fetcher.dal = MagicMock()  # type: ignore[misc,unused-ignore]


# ---------------------------------------------------------------------------
# Poison-pill edge cases
# ---------------------------------------------------------------------------


class TestPoisonPillEdgeCases:
    @pytest.mark.asyncio
    async def test_grid_ts_with_none_values(self) -> None:
        """None in grid_ts column — pd.to_datetime converts to NaT, sort still works."""
        rows: list[dict[str, object]] = [
            {"grid_ts": TS_B.isoformat(), "v": 2},
            {"grid_ts": None, "v": 0},
            {"grid_ts": TS_A.isoformat(), "v": 1},
        ]
        fetcher = _make_fetcher(rows)
        df = await fetcher.fetch_dense_window_df(pool_id=POOL, grid_ts_end=TS_C)
        # NaT sorts to end by default
        assert len(df) == 3

    @pytest.mark.asyncio
    async def test_grid_ts_with_unix_int_timestamps(self) -> None:
        """Integer timestamps — pd.to_datetime interprets as nanoseconds, still works."""
        rows: list[dict[str, object]] = [
            {"grid_ts": 1_709_294_430, "v": 2},
            {"grid_ts": 1_709_294_400, "v": 1},
        ]
        fetcher = _make_fetcher(rows)
        df = await fetcher.fetch_dense_window_df(pool_id=POOL, grid_ts_end=TS_C)
        assert len(df) == 2
        # Should not raise — either parses or hits except

    @pytest.mark.asyncio
    async def test_dal_returns_empty_dicts(self) -> None:
        """DAL returns rows with no keys — DataFrame has no columns, grid_ts absent."""
        fetcher = _make_fetcher([{}, {}])
        df = await fetcher.fetch_dense_window_df(pool_id=POOL, grid_ts_end=TS_A)
        assert len(df) == 2
        assert "grid_ts" not in df.columns

    @pytest.mark.asyncio
    async def test_rows_passthrough_preserves_weird_dal_output(self) -> None:
        """fetch_dense_window_rows returns DAL output verbatim, even if odd."""
        weird: list[dict[str, object]] = [{"grid_ts": None, "extra": [1, 2, 3]}]
        fetcher = _make_fetcher(weird)
        out = await fetcher.fetch_dense_window_rows(pool_id=POOL, grid_ts_end=TS_A)
        assert out is weird  # same object, not copied

    @pytest.mark.asyncio
    async def test_grid_ts_mixed_parseable_and_garbage(self) -> None:
        """Mix of valid ISO strings and garbage — except branch catches."""
        rows = [
            {"grid_ts": TS_A.isoformat(), "v": 1},
            {"grid_ts": "garbage", "v": 2},
        ]
        fetcher = _make_fetcher(rows)
        df = await fetcher.fetch_dense_window_df(pool_id=POOL, grid_ts_end=TS_C)
        assert len(df) == 2

    @pytest.mark.asyncio
    async def test_duplicate_grid_ts_values(self) -> None:
        """Duplicate timestamps — sort is stable, no crash."""
        rows = [
            {"grid_ts": TS_A.isoformat(), "v": 1},
            {"grid_ts": TS_A.isoformat(), "v": 2},
            {"grid_ts": TS_A.isoformat(), "v": 3},
        ]
        fetcher = _make_fetcher(rows)
        df = await fetcher.fetch_dense_window_df(pool_id=POOL, grid_ts_end=TS_A)
        assert len(df) == 3
        assert list(df["v"]) == [1, 2, 3]  # stable sort preserves insertion order
