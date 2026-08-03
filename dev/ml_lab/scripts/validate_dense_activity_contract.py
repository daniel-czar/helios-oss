#!/usr/bin/env python3
"""Validate prod dense 15s ML Lab artifacts for source-mixing hazards."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from dev.ml_lab.lib.dense_activity_contract import (
    DenseActivityContractError,
    check_dense_activity_contract_from_spec_file,
)
from dev.ml_lab.lib.paths import ML_LAB_ROOT


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the dense activity contract validator argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset-spec",
        type=Path,
        required=True,
        help="Path to a prod dense 15s dataset spec.",
    )
    parser.add_argument(
        "--dataset",
        type=str,
        required=True,
        help="Dataset ID to validate.",
    )
    parser.add_argument(
        "--export",
        type=str,
        required=True,
        help="Frozen export ID to validate.",
    )
    parser.add_argument(
        "--representation-id",
        type=str,
        default=None,
        help="Optional dense-grid representation ID to validate after materialization.",
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for tests or smoke runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the dense activity contract validator CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        summary = check_dense_activity_contract_from_spec_file(
            args.dataset_spec,
            dataset_id=args.dataset,
            export_id=args.export,
            representation_id=args.representation_id,
            ml_lab_root=args.ml_lab_root,
        )
    except (
        DenseActivityContractError,
        FileNotFoundError,
        TypeError,
        ValueError,
    ) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Dense activity contract OK for "
        f"{summary.dataset_id}/{summary.export_id}: "
        f"windows={summary.checked_window_partitions}, "
        f"pool_timeseries={summary.checked_timeseries_partitions}, "
        f"representations={summary.checked_representation_partitions}."
    )
    for warning in summary.warnings:
        print(f"warning: {warning}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
