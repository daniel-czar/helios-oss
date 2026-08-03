#!/usr/bin/env python3
"""Materialize the canonical dense 15-second representation from a frozen export."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from dev.ml_lab.lib.bootstrap_common import load_dataset_spec_by_id
from dev.ml_lab.lib.paths import ML_LAB_ROOT
from dev.ml_lab.lib.representations import (
    RepresentationMaterializationError,
    materialize_dense_grid,
)


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the dense-grid materialization argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset", type=str, required=True, help="Dataset ID to materialize."
    )
    parser.add_argument(
        "--export", type=str, required=True, help="Frozen export ID to consume."
    )
    parser.add_argument(
        "--representation-id",
        type=str,
        default=None,
        help="Optional explicit representation_id override. Defaults to the dataset spec default representation.",
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for tests or smoke runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the dense-grid materialization CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        dataset_spec = load_dataset_spec_by_id(
            args.dataset,
            specs_root=args.ml_lab_root / "specs",
        )
        manifest = materialize_dense_grid(
            dataset_spec,
            dataset_id=args.dataset,
            export_id=args.export,
            representation_id=args.representation_id,
            ml_lab_root=args.ml_lab_root,
        )
    except (
        FileExistsError,
        FileNotFoundError,
        RepresentationMaterializationError,
    ) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Materialized dense-grid representation "
        f"{manifest.dataset_id}/{manifest.export_id}/{manifest.representation_id} "
        f"with fingerprint {manifest.artifact_fingerprint}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
