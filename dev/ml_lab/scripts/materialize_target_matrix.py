#!/usr/bin/env python3
"""Materialize one export-scoped target matrix from frozen artifacts only."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from dev.ml_lab.lib.paths import ML_LAB_ROOT
from dev.ml_lab.lib.targets import (
    TargetMatrixMaterializationError,
    materialize_target_matrix_from_recipe_file,
)


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the target-matrix materialization argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--target-recipe",
        type=Path,
        required=True,
        help="Path to a target recipe source under dev/ml_lab/spec_sources/target_recipes/.",
    )
    parser.add_argument(
        "--dataset", type=str, required=True, help="Dataset ID to materialize."
    )
    parser.add_argument(
        "--export", type=str, required=True, help="Frozen export ID to consume."
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for tests or smoke runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the target-matrix materialization CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        manifest = materialize_target_matrix_from_recipe_file(
            args.target_recipe,
            dataset_id=args.dataset,
            export_id=args.export,
            ml_lab_root=args.ml_lab_root,
        )
    except (
        FileExistsError,
        FileNotFoundError,
        TargetMatrixMaterializationError,
        ValueError,
    ) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Materialized target matrix "
        f"{manifest.dataset_id}/{manifest.export_id}/{manifest.target_matrix_id} "
        f"with fingerprint {manifest.artifact_fingerprint}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
