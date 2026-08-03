"""Fresh PumpSwap Pull H standalone continuation config."""

from __future__ import annotations

from datetime import datetime, timezone

from dev.ml_lab.lib.dense_pull import DensePullChunk
from helios.constants import PUMPSWAP_AMM_PROGRAM_DEFAULT

DATASET_ID = "fresh_pumpswap_pull_h_v1"
POPULATION_VIEW_ID = "fresh_pumpswap_pull_h_population_v1"
POPULATION_WINDOW_ID = "full_may_16_to_20_utc"
PROGRAM_ID = PUMPSWAP_AMM_PROGRAM_DEFAULT
PULL_H_START = datetime(2026, 5, 16, 0, 0, 0, tzinfo=timezone.utc)
PULL_H_END = datetime(2026, 5, 21, 0, 0, 0, tzinfo=timezone.utc)
CUTOFF_NOTE = "Full UTC days Saturday 2026-05-16 through Wednesday 2026-05-20"

EXPECTED_POOL_COUNTS_BY_EXPORT_ID: dict[str, int] = {
    "pull_h_20260516": 1677,
    "pull_h_20260517": 1755,
    "pull_h_20260518": 2035,
    "pull_h_20260519": 1697,
    "pull_h_20260520": 1670,
}

CHUNKS: tuple[DensePullChunk, ...] = (
    DensePullChunk(
        export_id="pull_h_20260516",
        population_start_ts=PULL_H_START,
        population_end_ts=datetime(2026, 5, 17, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_h_20260517",
        population_start_ts=datetime(2026, 5, 17, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 18, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_h_20260518",
        population_start_ts=datetime(2026, 5, 18, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 19, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_h_20260519",
        population_start_ts=datetime(2026, 5, 19, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 20, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_h_20260520",
        population_start_ts=datetime(2026, 5, 20, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=PULL_H_END,
    ),
)
