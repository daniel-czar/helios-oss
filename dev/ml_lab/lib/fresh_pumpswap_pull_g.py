"""Fresh PumpSwap Pull G standalone continuation config."""

from __future__ import annotations

from datetime import datetime, timezone

from dev.ml_lab.lib.dense_pull import DensePullChunk
from helios.constants import PUMPSWAP_AMM_PROGRAM_DEFAULT

DATASET_ID = "fresh_pumpswap_pull_g_v1"
POPULATION_VIEW_ID = "fresh_pumpswap_pull_g_population_v1"
POPULATION_WINDOW_ID = "full_may_11_to_15_utc"
PROGRAM_ID = PUMPSWAP_AMM_PROGRAM_DEFAULT
PULL_G_START = datetime(2026, 5, 11, 0, 0, 0, tzinfo=timezone.utc)
PULL_G_END = datetime(2026, 5, 16, 0, 0, 0, tzinfo=timezone.utc)
CUTOFF_NOTE = "Full UTC days Monday 2026-05-11 through Friday 2026-05-15"

EXPECTED_POOL_COUNTS_BY_EXPORT_ID: dict[str, int] = {
    "pull_g_20260511": 1427,
    "pull_g_20260512": 1453,
    "pull_g_20260513": 1458,
    "pull_g_20260514": 1501,
    "pull_g_20260515": 1397,
}

CHUNKS: tuple[DensePullChunk, ...] = (
    DensePullChunk(
        export_id="pull_g_20260511",
        population_start_ts=PULL_G_START,
        population_end_ts=datetime(2026, 5, 12, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_g_20260512",
        population_start_ts=datetime(2026, 5, 12, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 13, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_g_20260513",
        population_start_ts=datetime(2026, 5, 13, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 14, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_g_20260514",
        population_start_ts=datetime(2026, 5, 14, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 15, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_g_20260515",
        population_start_ts=datetime(2026, 5, 15, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=PULL_G_END,
    ),
)
