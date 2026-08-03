#!/usr/bin/env python3
"""Validate a label SOT CSV or Parquet payload."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

if __package__ is None or __package__ == "":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from dev.ml_lab.lib.label_sot_validation import (  # noqa: E402
    LabelSotSummary,
    LabelSotValidationError,
    validate_label_sot_file,
)


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the label-SOT validator argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="CSV or Parquet label payload.")
    parser.add_argument(
        "--profile",
        choices=("full_sot", "working", "rider", "reviewed_entrypoint"),
        required=True,
        help="Validation profile to apply.",
    )
    parser.add_argument(
        "--expected-n",
        type=int,
        default=None,
        help="Optional expected row count.",
    )
    parser.add_argument(
        "--expected-unique-pools",
        type=int,
        default=None,
        help="Optional expected unique pool count.",
    )
    parser.add_argument(
        "--summary-json",
        type=Path,
        default=None,
        help="Optional path for the machine-readable validation summary.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the validation summary as JSON instead of text.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the label-SOT validator CLI.

    Args:
        argv: Optional explicit CLI argument list.

    Returns:
        int: Exit code. `0` means pass, `1` means lint failures, and `2` means
            input/runtime failure.
    """

    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        summary = validate_label_sot_file(
            args.path,
            profile=args.profile,
            expected_n=args.expected_n,
            expected_unique_pools=args.expected_unique_pools,
        )
    except (FileNotFoundError, LabelSotValidationError, OSError, ValueError) as exc:
        print(f"label SOT validation error: {exc}", file=sys.stderr)
        return 2

    payload = summary.as_dict()
    try:
        if args.summary_json is not None:
            args.summary_json.parent.mkdir(parents=True, exist_ok=True)
            args.summary_json.write_text(
                json.dumps(payload, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )

        if args.json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            print(_format_text_summary(summary))
    except OSError as exc:
        print(f"label SOT validation output error: {exc}", file=sys.stderr)
        return 2

    return 0 if summary.status == "pass" else 1


def _format_text_summary(summary: LabelSotSummary) -> str:
    """Return a compact human-readable validation summary."""

    payload = summary.as_dict()
    lines = [
        f"label SOT validation {payload['status']}: {payload['path']}",
        f"profile: {payload['profile']}",
        f"rows: {payload['n_rows']}",
        f"unique_pools: {payload['n_unique_pools']}",
        f"target_valid_count: {payload['target_valid_count']}",
        f"canonical_row_fingerprint: {payload['canonical_row_fingerprint']}",
        "label_counts:",
    ]
    label_counts = payload["label_counts"]
    if isinstance(label_counts, dict):
        label_rates = payload["label_rates"]
        for label, count in label_counts.items():
            rate = 0.0
            if isinstance(label_rates, dict):
                raw_rate = label_rates.get(label, 0.0)
                rate = float(raw_rate) if isinstance(raw_rate, (int, float)) else 0.0
            lines.append(f"  {label}: {count} ({rate:.6f})")
    lines.append("source_pull_counts:")
    source_pull_counts = payload["source_pull_counts"]
    if isinstance(source_pull_counts, dict):
        for source_pull, count in source_pull_counts.items():
            lines.append(f"  {source_pull}: {count}")
    issues = payload["issues"]
    if isinstance(issues, list) and issues:
        lines.append("issues:")
        for issue in issues:
            if not isinstance(issue, dict):
                continue
            column = issue.get("column")
            column_suffix = f" [{column}]" if column else ""
            lines.append(
                f"  {issue.get('severity')} {issue.get('code')}{column_suffix}: "
                f"{issue.get('message')}"
            )
    return "\n".join(lines)


if __name__ == "__main__":
    raise SystemExit(main())
