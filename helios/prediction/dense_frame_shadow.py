# helios/prediction/dense_frame_shadow.py
"""Best-effort shadow fetch for dense 15s base-frame (Option B).

This module is intentionally independent of model artifacts and inference logic.
It exists to validate serving-time data availability/performance ahead of
retraining and switching the prediction feature path.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from typing import Any, Optional

from helios.database.prediction import PredictionDataAccess

logger = logging.getLogger(__name__)


def _log_best_effort(
    method_name: str,
    message: str,
    *args: Any,
) -> None:
    """Emit shadow-fetch logs without changing the helper contract on failure."""
    try:
        getattr(logger, method_name)(message, *args)
    except Exception:
        pass


async def shadow_fetch_dense_15s_base_frame(
    *,
    dal: PredictionDataAccess,
    pool_id: str,
    creation_time: datetime,
    frontier_window_minutes: int,
    rows: Optional[int] = None,
) -> Optional[list[dict[str, Any]]]:
    """Best-effort dense-frame fetch for observability (never raises).

    Args:
        dal: Prediction DAL instance.
        pool_id: Pool address.
        creation_time: Pool creation timestamp.
        frontier_window_minutes: Frontier (T+X) window size in minutes.
        rows: Optional override for dense-frame row count.

    Returns:
        Optional[list[dict[str, Any]]]: Rows on success; None on any error.
    """
    # TODO: When we promote this beyond shadow validation, add a lightweight
    # Prometheus counter/histogram (ok/error + latency) at the worker layer.
    try:
        dense_end = creation_time + timedelta(minutes=int(frontier_window_minutes))
        t0 = time.monotonic()
        out = await dal.get_dense_15s_base_frame(
            pool_id=pool_id,
            grid_ts_end=dense_end,
            rows=rows,
        )
        dur_ms = int((time.monotonic() - t0) * 1000)
        _log_best_effort(
            "info",
            "Dense15sFrame shadow fetch ok pool=%s end=%s rows=%d dur_ms=%d",
            pool_id,
            dense_end.isoformat(),
            len(out),
            dur_ms,
        )
        return out
    except Exception as e:
        _log_best_effort(
            "warning",
            "Dense15sFrame shadow fetch failed pool=%s err=%s",
            pool_id,
            type(e).__name__,
        )
        return None
