# helios/database/dense_15s_frame.py
"""Dense 15s frame assembler SQL (Option B).

This module defines the canonical *assemble-on-read* SQL used to build a dense
15-second frame from base tables (`pool_timeseries`, `volume_windows_15s`) with
explicit as-of semantics and quality flags.
"""

from __future__ import annotations

from datetime import datetime, timezone


def align_to_15s_boundary(dt: datetime) -> datetime:
    """Floor a timestamp to the most recent 15-second boundary (UTC).

    Args:
        dt: Timestamp to align. If naive, it is treated as UTC.

    Returns:
        datetime: `dt` floored to the most recent 15-second boundary, timezone-aware (UTC).
    """
    # Avoid float-epoch rounding edge cases by flooring on the wall-clock second.
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt_utc = dt.astimezone(timezone.utc)
    sec = (dt_utc.second // 15) * 15
    return dt_utc.replace(second=sec, microsecond=0)


DENSE_15S_BASE_FRAME_SQL = """
WITH args AS (
  SELECT
    %s::text AS pool_id,
    %s::timestamptz AS grid_ts_end,
    %s::int AS rows,
    %s::int AS pt_lookback_hours
),
grid AS (
  SELECT
    gs AS grid_ts,
    (gs - INTERVAL '15 seconds') AS window_start
  FROM args,
  generate_series(
    args.grid_ts_end - ((args.rows - 1) * INTERVAL '15 seconds'),
    args.grid_ts_end,
    INTERVAL '15 seconds'
  ) gs
),
vw AS (
  SELECT
    w.pool_id,
    w.window_start,
    w.window_end,
    w.swap_count,
    w.unique_traders,
    w.volume_usd,
    w.buy_volume_usd,
    w.sell_volume_usd,
    w.closing_price
  FROM volume_windows_15s w, args
  WHERE w.pool_id = args.pool_id
    AND w.window_start >= (args.grid_ts_end - ((args.rows - 1) * INTERVAL '15 seconds')) - INTERVAL '15 seconds'
    AND w.window_start <= (args.grid_ts_end - INTERVAL '15 seconds')
),
pt AS (
  SELECT
    pt.pool_address,
    pt.timestamp,
    pt.token1_price_vs_token2,
    pt.token2_price_vs_token1,
    pt.liquidity_usd,
    pt.lifecycle_stage,
    pt.slot,
    pt.tx_count_15s,
    pt.unique_traders_15s,
    pt.unique_traders_24h,
    pt.volume_15s_usd,
    pt.buy_volume_15s_usd,
    pt.sell_volume_15s_usd,
    pt.collection_method
  FROM pool_timeseries pt, args
  WHERE pt.pool_address = args.pool_id
    AND pt.timestamp <= args.grid_ts_end
    AND pt.timestamp >= (args.grid_ts_end - (args.pt_lookback_hours * INTERVAL '1 hour'))
)
SELECT
  args.pool_id AS pool_id,
  g.grid_ts,
  g.window_start,
  ptx.timestamp AS state_ts,
  CASE
    WHEN ptx.timestamp IS NULL THEN NULL
    WHEN ptx.timestamp > g.grid_ts THEN NULL
    ELSE CAST(EXTRACT(EPOCH FROM (g.grid_ts - ptx.timestamp)) AS INTEGER)
  END AS seconds_since_last_state_update,
  ptx.token1_price_vs_token2 AS price_state,
  ptx.token2_price_vs_token1 AS price_state_inverse,
  ptx.liquidity_usd,
  ptx.lifecycle_stage,
  ptx.collection_method,
  ptx.slot,
  ptx.unique_traders_24h,
  COALESCE(ptx.unique_traders_15s, v.unique_traders, 0) AS unique_traders_15s,
  v.closing_price AS price_last_swap,
  COALESCE(v.swap_count, ptx.tx_count_15s, 0) AS swap_count_15s,
  (COALESCE(v.swap_count, ptx.tx_count_15s, 0) > 0) AS has_swap,
  -- Contract note: `is_imputed_no_swap` is defined against the chosen swap-count proxy
  -- (volume_windows.swap_count when present, else pool_timeseries.tx_count_15s, else 0).
  -- This intentionally treats "missing volume window row but tx_count_15s>0" as `has_swap=true`.
  (COALESCE(v.swap_count, ptx.tx_count_15s, 0) = 0) AS is_imputed_no_swap,
  COALESCE(v.volume_usd, ptx.volume_15s_usd, 0) AS volume_15s_usd,
  COALESCE(v.buy_volume_usd, ptx.buy_volume_15s_usd, 0) AS buy_volume_15s_usd,
  COALESCE(v.sell_volume_usd, ptx.sell_volume_15s_usd, 0) AS sell_volume_15s_usd,
  jsonb_build_object(
    'has_state', (ptx.timestamp IS NOT NULL),
    'volume_window_present', (v.window_start IS NOT NULL),
    'priced_volume_available', (
      COALESCE(v.swap_count, ptx.tx_count_15s, 0) = 0
      OR COALESCE(v.volume_usd, ptx.volume_15s_usd, 0) > 0
    ),
    'swap_count_source', CASE
      WHEN v.swap_count IS NOT NULL THEN 'volume_windows_15s'
      WHEN ptx.tx_count_15s IS NOT NULL THEN 'pool_timeseries.tx_count_15s'
      ELSE 'default_zero'
    END,
    'volume_usd_source', CASE
      WHEN v.volume_usd IS NOT NULL THEN 'volume_windows_15s'
      WHEN ptx.volume_15s_usd IS NOT NULL THEN 'pool_timeseries.volume_15s_usd'
      ELSE 'default_zero'
    END,
    'buy_volume_usd_source', CASE
      WHEN v.buy_volume_usd IS NOT NULL THEN 'volume_windows_15s'
      WHEN ptx.buy_volume_15s_usd IS NOT NULL THEN 'pool_timeseries.buy_volume_15s_usd'
      ELSE 'default_zero'
    END,
    'sell_volume_usd_source', CASE
      WHEN v.sell_volume_usd IS NOT NULL THEN 'volume_windows_15s'
      WHEN ptx.sell_volume_15s_usd IS NOT NULL THEN 'pool_timeseries.sell_volume_15s_usd'
      ELSE 'default_zero'
    END,
    'unique_traders_15s_source', CASE
      WHEN ptx.unique_traders_15s IS NOT NULL THEN 'pool_timeseries.unique_traders_15s'
      WHEN v.unique_traders IS NOT NULL THEN 'volume_windows_15s.unique_traders'
      ELSE 'default_zero'
    END
  ) AS quality_flags
FROM args
JOIN grid g ON TRUE
LEFT JOIN vw v
  ON v.window_start = g.window_start
LEFT JOIN LATERAL (
  SELECT *
  FROM pt
  WHERE pt.timestamp <= g.grid_ts
  ORDER BY pt.timestamp DESC
  LIMIT 1
) ptx ON TRUE
ORDER BY g.grid_ts ASC;
"""
