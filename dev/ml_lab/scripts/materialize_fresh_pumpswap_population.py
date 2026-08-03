#!/usr/bin/env python3
"""Materialize the unioned exact Pull A-D PumpSwap research population view."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from dev.ml_lab.lib.fresh_pumpswap_pull_ad import (
    FreshPumpSwapPullAdError,
    materialize_fresh_pumpswap_population_view,
)
from dev.ml_lab.lib.paths import ML_LAB_ROOT


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the population-view materialization parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for tests or smoke runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the population-view materialization CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)
    try:
        manifest = materialize_fresh_pumpswap_population_view(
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

    print(
        "Materialized Pull A-D population view "
        f"{manifest['dataset_id']}/{manifest['population_view_id']} "
        f"with {manifest['row_count']} rows."
    )
    print(f"label_counts={manifest['label_counts']}")
    print(f"bucket_counts={manifest['bucket_counts']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
