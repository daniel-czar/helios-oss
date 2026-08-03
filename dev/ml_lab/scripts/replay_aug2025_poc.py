#!/usr/bin/env python3
"""Replay the August 2025 POC through the ML-lab baseline adapter."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from dev.ml_lab.lib.baseline_replay import (
    build_aug2025_baseline_replay,
    render_aug2025_baseline_markdown,
)
from dev.ml_lab.lib.paths import ML_LAB_ROOT, REPO_ROOT


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the replay POC argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML-lab root for tests or smoke runs.",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Override the repository root when replaying from a forked workspace.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the bounded replay adapter and print the structured report."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)
    result = build_aug2025_baseline_replay(
        ml_lab_root=args.ml_lab_root,
        repo_root=args.repo_root,
    )
    print(render_aug2025_baseline_markdown(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
