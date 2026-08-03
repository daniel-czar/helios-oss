#!/usr/bin/env python3
"""Materialize one immutable feature frame from frozen artifacts only."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from dev.ml_lab.lib.features import (
    FeatureFrameMaterializationError,
    build_feature_frame_from_spec_file,
)
from dev.ml_lab.lib.paths import ML_LAB_ROOT
from dev.ml_lab.lib.preprocessing import PreprocessingContractError


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the feature-frame materialization argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--feature-spec",
        type=Path,
        required=True,
        help="Path to a feature spec under dev/ml_lab/specs/features/.",
    )
    parser.add_argument(
        "--dataset", type=str, required=True, help="Dataset ID to materialize."
    )
    parser.add_argument(
        "--export", type=str, required=True, help="Frozen export ID to consume."
    )
    parser.add_argument(
        "--split",
        type=str,
        required=True,
        help="Materialized split artifact ID to consume.",
    )
    parser.add_argument(
        "--task-spec",
        type=Path,
        default=None,
        help="Optional task spec to enforce cutoff-coupling guards where applicable.",
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for tests or smoke runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the feature-frame materialization CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        manifest = build_feature_frame_from_spec_file(
            args.feature_spec,
            dataset_id=args.dataset,
            export_id=args.export,
            split_id=args.split,
            task_spec_path=args.task_spec,
            ml_lab_root=args.ml_lab_root,
        )
    except (
        FileExistsError,
        FileNotFoundError,
        FeatureFrameMaterializationError,
        PreprocessingContractError,
    ) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Materialized feature frame "
        f"{manifest.dataset_id}/{manifest.feature_frame_id} "
        f"with fingerprint {manifest.artifact_fingerprint}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
