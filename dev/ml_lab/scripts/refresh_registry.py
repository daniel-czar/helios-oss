#!/usr/bin/env python3
"""Refresh the ML lab file-native artifact and run registry."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from dev.ml_lab.lib.paths import ML_LAB_ROOT
from dev.ml_lab.lib.registry import RegistryRefreshError, refresh_registry


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the refresh-registry argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for test or smoke-refresh scenarios.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the registry refresh CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        result = refresh_registry(ml_lab_root=args.ml_lab_root)
    except RegistryRefreshError as exc:
        parser.error(str(exc))
        return 2

    print(
        "Refreshed registry: "
        f"{len(result.artifact_entries)} artifact entries, "
        f"{len(result.run_entries)} run entries, "
        f"{len(result.benchmark_registry.benchmarks)} named benchmarks."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
