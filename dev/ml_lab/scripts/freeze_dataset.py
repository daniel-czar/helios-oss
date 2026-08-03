#!/usr/bin/env python3
"""Freeze one immutable ML-lab dataset export from the accepted source bundle."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from dev.ml_lab.lib.dataset_freeze import (
    DatasetFreezeError,
    freeze_dataset_from_spec_file,
)
from dev.ml_lab.lib.paths import ML_LAB_ROOT


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the freeze-dataset argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset-spec",
        type=Path,
        required=True,
        help="Path to a dataset spec under dev/ml_lab/specs/datasets/.",
    )
    parser.add_argument(
        "--export-id",
        type=str,
        default=None,
        help="Optional explicit export_id override. Defaults to the dataset spec default_export_id.",
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for tests or smoke runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the dataset freeze CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        manifest = freeze_dataset_from_spec_file(
            args.dataset_spec,
            export_id=args.export_id,
            ml_lab_root=args.ml_lab_root,
        )
    except (DatasetFreezeError, FileExistsError, FileNotFoundError) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Frozen dataset export "
        f"{manifest.dataset_id}/{manifest.export_id} "
        f"with fingerprint {manifest.artifact_fingerprint}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
