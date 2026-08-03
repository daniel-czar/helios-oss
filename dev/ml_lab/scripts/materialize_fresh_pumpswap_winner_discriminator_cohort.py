#!/usr/bin/env python3
"""Materialize the Pull A-D winner-only organic-vs-manipulated cohort."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

import pandas as pd

from dev.ml_lab.lib.fresh_pumpswap_pull_ad import (
    FreshPumpSwapPullAdError,
    materialize_fresh_pumpswap_winner_discriminator_cohort,
)
from dev.ml_lab.lib.paths import ML_LAB_ROOT


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the winner-discriminator cohort materialization parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for tests or smoke runs.",
    )
    return parser


def _print_diagnostic_csv(path: Path, *, title: str) -> None:
    """Print one small diagnostic CSV as a readable table."""

    print(title)
    frame = pd.read_csv(path)
    if frame.empty:
        print("<none>")
        return
    print(frame.to_string(index=False))


def main(argv: Sequence[str] | None = None) -> int:
    """Run winner-discriminator cohort materialization."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)
    try:
        manifest = materialize_fresh_pumpswap_winner_discriminator_cohort(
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

    summary = manifest["summary"]
    print(
        "Materialized Pull A-D winner discriminator cohort "
        f"{manifest['dataset_id']}/{manifest['cohort_view_id']}."
    )
    print(f"included_row_count={summary['included_row_count']}")
    print(f"included_label_counts={summary['included_label_counts']}")
    print(f"included_null_target_count={summary['included_null_target_count']}")
    print(f"included_unlabeled_count={summary['included_unlabeled_count']}")
    print(f"included_unclear_count={summary['included_unclear_count']}")
    print(
        "class_definition_uses_population_bucket="
        f"{not manifest['class_definition']['does_not_use_population_bucket_as_class_definition']}"
    )
    print(
        "explicitly_excluded_pool_addresses="
        f"{manifest['exclusion_policy']['explicitly_excluded_pool_addresses']}"
    )

    diagnostics = manifest["diagnostics"]
    _print_diagnostic_csv(
        Path(str(diagnostics["included_labeled_below_original_cutoff_path"])),
        title="included_labeled_below_original_cutoff",
    )
    _print_diagnostic_csv(
        Path(str(diagnostics["excluded_labeled_below_original_cutoff_path"])),
        title="excluded_labeled_below_original_cutoff",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
