#!/usr/bin/env python3
"""Run one validated ML lab sweep through the shared pipeline executor."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from dev.ml_lab.lib.paths import ML_LAB_ROOT
from dev.ml_lab.lib.sweeps import SweepExecutionError, execute_sweep_spec


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the sweep-runner argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sweep-spec",
        type=Path,
        required=True,
        help="Path to a sweep spec under dev/ml_lab/specs/sweeps/.",
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for test or smoke-run scenarios.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the Phase 6 sweep executor CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)
    spec_root = args.ml_lab_root / "specs"
    try:
        result = execute_sweep_spec(
            args.sweep_spec,
            spec_root=spec_root,
            ml_lab_root=args.ml_lab_root,
            repo_root=args.ml_lab_root.parent.parent,
        )
    except SweepExecutionError as exc:
        parser.error(str(exc))
        return 2

    print(
        "Executed sweep "
        f"{result.run_manifest.sweep_id} as run {result.sweep_run_id}. "
        f"Summary: {result.summary_path}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
