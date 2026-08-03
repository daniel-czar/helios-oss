"""Fresh PumpSwap Pull F standalone continuation config."""

from __future__ import annotations

from datetime import datetime, timezone

from dev.ml_lab.lib.dense_pull import DensePullChunk
from helios.constants import PUMPSWAP_AMM_PROGRAM_DEFAULT

DATASET_ID = "fresh_pumpswap_pull_f_v1"
POPULATION_VIEW_ID = "fresh_pumpswap_pull_f_population_v1"
POPULATION_WINDOW_ID = "surgical_pull_f_may_5_6_9_10"
PROGRAM_ID = PUMPSWAP_AMM_PROGRAM_DEFAULT

CHUNKS: tuple[DensePullChunk, ...] = (
    DensePullChunk(
        export_id="pull_f_20260505",
        population_start_ts=datetime(2026, 5, 5, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 6, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_f_20260506",
        population_start_ts=datetime(2026, 5, 6, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 7, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_f_20260509_post_0300",
        population_start_ts=datetime(2026, 5, 9, 3, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 10, 0, 0, 0, tzinfo=timezone.utc),
    ),
    DensePullChunk(
        export_id="pull_f_20260510",
        population_start_ts=datetime(2026, 5, 10, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 11, 0, 0, 0, tzinfo=timezone.utc),
    ),
)
