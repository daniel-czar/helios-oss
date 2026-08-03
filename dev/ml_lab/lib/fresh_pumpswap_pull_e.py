"""Fresh PumpSwap Pull E standalone continuation config."""

from __future__ import annotations

from datetime import datetime, timezone

from dev.ml_lab.lib.dense_pull import DensePullChunk
from helios.constants import PUMPSWAP_AMM_PROGRAM_DEFAULT

DATASET_ID = "fresh_pumpswap_pull_e_v1"
POPULATION_VIEW_ID = "fresh_pumpswap_pull_e_population_v1"
POPULATION_WINDOW_ID = "exact_pull_e"
PROGRAM_ID = PUMPSWAP_AMM_PROGRAM_DEFAULT
PULL_E_START = datetime(2026, 5, 1, 17, 19, 7, tzinfo=timezone.utc)
PULL_E_END = datetime(2026, 5, 4, 23, 1, 0, tzinfo=timezone.utc)
CUTOFF_NOTE = "2026-05-05 00:01 BST = 2026-05-04 23:01:00 UTC"

CHUNKS: tuple[DensePullChunk, ...] = (
    DensePullChunk(
        export_id="pull_e_20260501_evening",
        population_start_ts=PULL_E_START,
        population_end_ts=datetime(2026, 5, 2, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_e_20260502",
        population_start_ts=datetime(2026, 5, 2, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 3, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_e_20260503",
        population_start_ts=datetime(2026, 5, 3, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 4, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_e_20260504_partial",
        population_start_ts=datetime(2026, 5, 4, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=PULL_E_END,
    ),
)
