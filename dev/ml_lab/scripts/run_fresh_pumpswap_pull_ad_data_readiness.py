#!/usr/bin/env python3
"""Run the exact Pull A-D PumpSwap data-readiness ladder and stop before training."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from dev.ml_lab.lib.fresh_pumpswap_pull_ad import (
    FreshPumpSwapPullAdError,
    run_pull_ad_data_readiness,
)
from dev.ml_lab.lib.paths import ML_LAB_ROOT
from dev.ml_lab.lib.prod_dense_15s_export import (
    DEFAULT_STATE_LOOKBACK_HOURS,
    DEFAULT_STATEMENT_TIMEOUT,
)

DEFAULT_DATASET_SPEC = (
    Path("dev") / "ml_lab" / "specs" / "datasets" / "fresh_pumpswap_pull_ad_v1.yaml"
)
DEFAULT_LABEL_SOURCE_SPEC = (
    Path("dev")
    / "ml_lab"
    / "spec_sources"
    / "label_sources"
    / "fresh_pumpswap_organic_manipulated_stripped_v1.yaml"
)
DEFAULT_TARGET_RECIPE = (
    Path("dev")
    / "ml_lab"
    / "spec_sources"
    / "target_recipes"
    / "r_realizable_60s_v1.yaml"
)


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the data-readiness ladder parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset-spec",
        type=Path,
        default=DEFAULT_DATASET_SPEC,
        help="Prod dense Pull A-D dataset spec.",
    )
    parser.add_argument(
        "--label-source",
        type=Path,
        default=DEFAULT_LABEL_SOURCE_SPEC,
        help="Stripped organic/manipulated label-source spec.",
    )
    parser.add_argument(
        "--target-recipe",
        type=Path,
        default=DEFAULT_TARGET_RECIPE,
        help="Canonical r_realizable_60s_v1 target recipe.",
    )
    parser.add_argument(
        "--statement-timeout",
        type=str,
        default=DEFAULT_STATEMENT_TIMEOUT,
        help="Postgres statement timeout for read-only prod DB queries.",
    )
    parser.add_argument(
        "--state-lookback-hours",
        type=int,
        default=DEFAULT_STATE_LOOKBACK_HOURS,
        help="Pool-timeseries state lookback for prod dense exports.",
    )
    parser.add_argument(
        "--reuse-existing-pool-lists",
        action="store_true",
        help="Reuse an existing Pull A-D chunk manifest and pool-list files.",
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for tests or smoke runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the full data-readiness ladder."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)
    try:
        result = run_pull_ad_data_readiness(
            dataset_spec_path=args.dataset_spec,
            label_source_spec_path=args.label_source,
            target_recipe_path=args.target_recipe,
            statement_timeout=args.statement_timeout,
            state_lookback_hours=args.state_lookback_hours,
            reuse_existing_pool_lists=args.reuse_existing_pool_lists,
            ml_lab_root=args.ml_lab_root,
        )
    except (
        FileExistsError,
        FileNotFoundError,
        FreshPumpSwapPullAdError,
        ValueError,
    ) as exc:
        parser.error(str(exc))
        return 2

    population_manifest = result["population_manifest"]
    print(
        "Completed Pull A-D data-readiness ladder. "
        f"population_rows={population_manifest['row_count']}"
    )
    print(f"label_counts={population_manifest['label_counts']}")
    print(f"bucket_counts={population_manifest['bucket_counts']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
