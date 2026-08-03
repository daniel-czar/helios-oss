#!/usr/bin/env python3
"""Materialize deterministic pool-level splits from frozen artifacts only."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from dev.ml_lab.lib.paths import ML_LAB_ROOT
from dev.ml_lab.lib.splits import (
    SplitMaterializationError,
    make_pool_splits_from_spec_file,
)


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the split materialization argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--split-spec",
        type=Path,
        required=True,
        help="Path to a split spec under dev/ml_lab/specs/splits/.",
    )
    parser.add_argument(
        "--dataset", type=str, required=True, help="Dataset ID to materialize."
    )
    parser.add_argument(
        "--export", type=str, required=True, help="Frozen export ID to consume."
    )
    parser.add_argument(
        "--label-view",
        type=str,
        default=None,
        help="Optional label-view ID for stratified or audit-aware split logic.",
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for tests or smoke runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the split materialization CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        manifest = make_pool_splits_from_spec_file(
            args.split_spec,
            dataset_id=args.dataset,
            export_id=args.export,
            label_view_id=args.label_view,
            ml_lab_root=args.ml_lab_root,
        )
    except (
        FileExistsError,
        FileNotFoundError,
        SplitMaterializationError,
    ) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Materialized pool splits "
        f"{manifest.dataset_id}/{manifest.split_id} "
        f"with fingerprint {manifest.artifact_fingerprint}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
