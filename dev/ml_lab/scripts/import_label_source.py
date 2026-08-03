#!/usr/bin/env python3
"""Import one external label source into a canonical ML-lab artifact."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from dev.ml_lab.lib.label_sources import (
    LabelSourceImportError,
    import_label_source_from_spec_file,
)
from dev.ml_lab.lib.paths import ML_LAB_ROOT


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the label-source import argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--label-source",
        type=Path,
        required=True,
        help="Path to a label-source spec under dev/ml_lab/spec_sources/label_sources/.",
    )
    parser.add_argument(
        "--export-id",
        type=str,
        default=None,
        help="Optional export_id override for reusing one label-source spec across chunked exports.",
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for tests or smoke runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the label-source import CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        manifest = import_label_source_from_spec_file(
            args.label_source,
            export_id=args.export_id,
            ml_lab_root=args.ml_lab_root,
        )
    except (
        FileExistsError,
        FileNotFoundError,
        LabelSourceImportError,
    ) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Imported label source "
        f"{manifest.dataset_id}/{manifest.export_id}/{manifest.label_source_id} "
        f"with fingerprint {manifest.artifact_fingerprint}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
