"""Fresh PumpSwap Pull I standalone continuation config."""

from __future__ import annotations

from datetime import datetime, timezone

from dev.ml_lab.lib.dense_pull import DensePullChunk
from helios.constants import PUMPSWAP_AMM_PROGRAM_DEFAULT

DATASET_ID = "fresh_pumpswap_pull_i_v1"
POPULATION_VIEW_ID = "fresh_pumpswap_pull_i_population_v1"
POPULATION_WINDOW_ID = "full_may_21_to_25_utc"
PROGRAM_ID = PUMPSWAP_AMM_PROGRAM_DEFAULT
PULL_I_START = datetime(2026, 5, 21, 0, 0, 0, tzinfo=timezone.utc)
PULL_I_END = datetime(2026, 5, 26, 0, 0, 0, tzinfo=timezone.utc)
CUTOFF_NOTE = "Full UTC days Thursday 2026-05-21 through Monday 2026-05-25"

EXPECTED_POOL_COUNTS_BY_EXPORT_ID: dict[str, int] = {
    "pull_i_20260521": 1506,
    "pull_i_20260522": 1952,
    "pull_i_20260523": 2278,
    "pull_i_20260524": 2263,
    "pull_i_20260525": 2451,
}

CHUNKS: tuple[DensePullChunk, ...] = (
    DensePullChunk(
        export_id="pull_i_20260521",
        population_start_ts=PULL_I_START,
        population_end_ts=datetime(2026, 5, 22, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_i_20260522",
        population_start_ts=datetime(2026, 5, 22, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 23, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_i_20260523",
        population_start_ts=datetime(2026, 5, 23, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 24, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_i_20260524",
        population_start_ts=datetime(2026, 5, 24, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 25, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_i_20260525",
        population_start_ts=datetime(2026, 5, 25, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=PULL_I_END,
    ),
)
