#!/usr/bin/env python3
"""Materialize one deterministic review queue from frozen artifacts only."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from dev.ml_lab.lib.paths import ML_LAB_ROOT
from dev.ml_lab.lib.review_queues import (
    ReviewQueueMaterializationError,
    build_review_queue_from_spec_file,
)


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the review-queue materialization argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--review-queue-spec",
        type=Path,
        required=True,
        help="Path to a review-queue spec under dev/ml_lab/specs/review_queues/.",
    )
    parser.add_argument(
        "--label-view",
        type=str,
        required=True,
        help="Materialized label-view ID to consume.",
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for tests or smoke runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the review-queue materialization CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        manifest = build_review_queue_from_spec_file(
            args.review_queue_spec,
            label_view_id=args.label_view,
            ml_lab_root=args.ml_lab_root,
        )
    except (
        FileExistsError,
        FileNotFoundError,
        ReviewQueueMaterializationError,
    ) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Materialized review queue "
        f"{manifest.dataset_id}/{manifest.review_queue_id} "
        f"with fingerprint {manifest.artifact_fingerprint}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
