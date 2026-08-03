#!/usr/bin/env python3
"""Compare two ML lab runs or named benchmarks over stable artifacts."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from dev.ml_lab.lib.compare import (
    RunComparisonError,
    compare_runs,
    render_comparison_markdown,
)
from dev.ml_lab.lib.paths import ML_LAB_ROOT


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the run-comparison argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-a", type=str, help="Explicit run ID for side A.")
    parser.add_argument(
        "--benchmark-a", type=str, help="Named benchmark to resolve for side A."
    )
    parser.add_argument("--run-b", type=str, help="Explicit run ID for side B.")
    parser.add_argument(
        "--benchmark-b", type=str, help="Named benchmark to resolve for side B."
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for tests or smoke runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Compare two runs and print a concise markdown summary."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)
    try:
        comparison = compare_runs(
            run_a=args.run_a,
            run_b=args.run_b,
            benchmark_a=args.benchmark_a,
            benchmark_b=args.benchmark_b,
            ml_lab_root=args.ml_lab_root,
        )
    except RunComparisonError as exc:
        parser.error(str(exc))
        return 2

    print(render_comparison_markdown(comparison))
    return 0


if __name__ == "__main__":
    sys.exit(main())
