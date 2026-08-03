# helios/prediction/dense_frame_fetcher.py
"""Dense 15s base-table frame fetcher (Option B).

This module provides a thin wrapper around `PredictionDataAccess` to fetch the
canonical dense 15-second frame assembled from base tables.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

import pandas as pd

from helios.database.prediction import PredictionDataAccess


@dataclass(frozen=True, slots=True)
class Dense15sFrameFetcher:
    """Fetches dense 15s frames for a pool from base tables."""

    dal: PredictionDataAccess

    async def fetch_dense_window_df(
        self,
        *,
        pool_id: str,
        grid_ts_end: Optional[datetime] = None,
        rows: Optional[int] = None,
    ) -> pd.DataFrame:
        """Fetch the dense 15s frame as a pandas DataFrame.

        Args:
            pool_id: Pool address (shared key for base tables).
            grid_ts_end: End timestamp for the dense window. Defaults to now (UTC).
            rows: Number of rows (15s buckets) to return. Defaults to config.

        Returns:
            pd.DataFrame: Rows sorted by `grid_ts` ascending.
        """
        effective_end = grid_ts_end or datetime.now(timezone.utc)
        rows_out = await self.dal.get_dense_15s_base_frame(
            pool_id=pool_id,
            grid_ts_end=effective_end,
            rows=rows,
        )
        df = pd.DataFrame(rows_out)
        if not df.empty and "grid_ts" in df.columns:
            try:
                df["grid_ts"] = pd.to_datetime(df["grid_ts"], utc=True)
                df = df.sort_values("grid_ts", ascending=True)
            except Exception:
                pass
        return df

    async def fetch_dense_window_rows(
        self,
        *,
        pool_id: str,
        grid_ts_end: Optional[datetime] = None,
        rows: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        """Fetch the dense 15s frame as raw rows.

        Args:
            pool_id: Pool address (shared key for base tables).
            grid_ts_end: End timestamp for the dense window. Defaults to now (UTC).
            rows: Number of rows (15s buckets) to return. Defaults to config.

        Returns:
            list[dict[str, Any]]: Rows ordered by `grid_ts` ascending.
        """
        effective_end = grid_ts_end or datetime.now(timezone.utc)
        return await self.dal.get_dense_15s_base_frame(
            pool_id=pool_id,
            grid_ts_end=effective_end,
            rows=rows,
        )
