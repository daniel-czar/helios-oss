#!/usr/bin/env python3
"""Generate standardized label SOT breakdown markdown and CSV outputs."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Sequence

if __package__ is None or __package__ == "":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from dev.ml_lab.lib.label_sot_breakdown import (  # noqa: E402
    DEFAULT_LABEL_CLASSES,
    build_label_breakdown_rows,
    write_label_breakdown_outputs,
)
from dev.ml_lab.lib.label_sot_validation import read_label_sot_frame  # noqa: E402


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the breakdown CLI argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="CSV or Parquet label SOT payload.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="Directory for markdown and CSV outputs.",
    )
    parser.add_argument(
        "--output-stem",
        required=True,
        help="Filename stem for generated markdown and CSV outputs.",
    )
    parser.add_argument(
        "--doc-id",
        required=True,
        help="16-character markdown frontmatter id from `ma generate`.",
    )
    parser.add_argument(
        "--doc-alias",
        required=True,
        help="Markdown frontmatter alias from `ma generate`.",
    )
    parser.add_argument(
        "--title",
        default="Stage 2 Buyside Label Breakdown Overview",
        help="Markdown document title.",
    )
    parser.add_argument(
        "--label-view-id",
        default="stage2_buyside_modelling_label_sot_v1",
        help="Label view id to write into the markdown source section.",
    )
    parser.add_argument(
        "--artifact-id",
        required=True,
        help="Artifact id to write into the markdown source section.",
    )
    parser.add_argument(
        "--labels",
        nargs="+",
        default=list(DEFAULT_LABEL_CLASSES),
        help="Label classes to include.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print generated output paths as JSON.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the label breakdown CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)
    try:
        frame = read_label_sot_frame(args.path)
        rows = build_label_breakdown_rows(frame, label_classes=args.labels)
        today = datetime.now(UTC).date().isoformat()
        markdown_path, csv_path = write_label_breakdown_outputs(
            rows=rows,
            output_dir=args.output_dir,
            output_stem=args.output_stem,
            doc_id=args.doc_id,
            doc_alias=args.doc_alias,
            title=args.title,
            source_path=args.path,
            label_view_id=args.label_view_id,
            artifact_id=args.artifact_id,
            created=today,
            updated=today,
        )
    except (FileNotFoundError, OSError, ValueError) as exc:
        print(f"label SOT breakdown error: {exc}", file=sys.stderr)
        return 2

    payload = {
        "markdown_path": str(markdown_path),
        "csv_path": str(csv_path),
        "row_count": len(rows),
    }
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(f"wrote label SOT breakdown markdown: {markdown_path}")
        print(f"wrote label SOT breakdown csv: {csv_path}")
        print(f"breakdown rows: {len(rows)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
