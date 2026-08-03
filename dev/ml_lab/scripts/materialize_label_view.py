#!/usr/bin/env python3
"""Materialize one export-scoped label view from frozen artifacts only."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from dev.ml_lab.lib.bootstrap_common import (
    load_dataset_spec_by_id,
    load_label_spec_file,
)
from dev.ml_lab.lib.labeling import (
    LabelMaterializationError,
    materialize_label_view,
)
from dev.ml_lab.lib.paths import ML_LAB_ROOT


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the label-view materialization argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--label-spec",
        type=Path,
        required=True,
        help="Path to a label spec under dev/ml_lab/specs/labels/.",
    )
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
    """Run the label-view materialization CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        label_spec = load_label_spec_file(args.label_spec)
        dataset_spec = load_dataset_spec_by_id(
            args.dataset,
            specs_root=args.ml_lab_root / "specs",
        )
        representation_id = (
            args.representation_id or dataset_spec.default_representation_id
        )
        if representation_id is None:
            raise LabelMaterializationError(
                f"dataset '{args.dataset}' does not declare a default representation_id"
            )
        manifest = materialize_label_view(
            label_spec,
            dataset_id=args.dataset,
            export_id=args.export,
            representation_id=representation_id,
            ml_lab_root=args.ml_lab_root,
        )
    except (
        FileExistsError,
        FileNotFoundError,
        LabelMaterializationError,
    ) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Materialized label view "
        f"{manifest.dataset_id}/{manifest.export_id}/{manifest.label_view_id} "
        f"with fingerprint {manifest.artifact_fingerprint}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
