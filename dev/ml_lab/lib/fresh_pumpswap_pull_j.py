"""Fresh PumpSwap Pull J standalone continuation config."""

from __future__ import annotations

from datetime import datetime, timezone

from dev.ml_lab.lib.dense_pull import DensePullChunk
from helios.constants import PUMPSWAP_AMM_PROGRAM_DEFAULT

DATASET_ID = "fresh_pumpswap_pull_j_v1"
POPULATION_VIEW_ID = "fresh_pumpswap_pull_j_population_v1"
POPULATION_WINDOW_ID = "full_may_26_to_31_utc"
PROGRAM_ID = PUMPSWAP_AMM_PROGRAM_DEFAULT
PULL_J_START = datetime(2026, 5, 26, 0, 0, 0, tzinfo=timezone.utc)
PULL_J_END = datetime(2026, 6, 1, 0, 0, 0, tzinfo=timezone.utc)
CUTOFF_NOTE = "Full UTC days Tuesday 2026-05-26 through Sunday 2026-05-31"

EXPECTED_POOL_COUNTS_BY_EXPORT_ID: dict[str, int] = {
    "pull_j_20260526": 2558,
    "pull_j_20260527": 1688,
    "pull_j_20260528": 2484,
    "pull_j_20260529": 2375,
    "pull_j_20260530": 2596,
    "pull_j_20260531": 2388,
}

CHUNKS: tuple[DensePullChunk, ...] = (
    DensePullChunk(
        export_id="pull_j_20260526",
        population_start_ts=PULL_J_START,
        population_end_ts=datetime(2026, 5, 27, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_j_20260527",
        population_start_ts=datetime(2026, 5, 27, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 28, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_j_20260528",
        population_start_ts=datetime(2026, 5, 28, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 29, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_j_20260529",
        population_start_ts=datetime(2026, 5, 29, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 30, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_j_20260530",
        population_start_ts=datetime(2026, 5, 30, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 31, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_j_20260531",
        population_start_ts=datetime(2026, 5, 31, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=PULL_J_END,
    ),
)
