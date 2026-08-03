#!/usr/bin/env python3
"""Prepare exact Pull A-D PumpSwap pool-list chunks from prod DB."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from dev.ml_lab.lib.fresh_pumpswap_pull_ad import (
    FreshPumpSwapPullAdError,
    prepare_pull_ad_pool_lists,
)
from dev.ml_lab.lib.paths import ML_LAB_ROOT
from dev.ml_lab.lib.prod_dense_15s_export import DEFAULT_STATEMENT_TIMEOUT


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the Pull A-D pool-list preparation parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--statement-timeout",
        type=str,
        default=DEFAULT_STATEMENT_TIMEOUT,
        help="Postgres statement timeout for read-only membership queries.",
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for tests or smoke runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the Pull A-D pool-list preparation CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)
    try:
        manifest = prepare_pull_ad_pool_lists(
            statement_timeout=args.statement_timeout,
            ml_lab_root=args.ml_lab_root,
        )
    except (
        FileExistsError,
        FreshPumpSwapPullAdError,
        ValueError,
    ) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Prepared Pull A-D pool lists "
        f"for {manifest['pool_count']} pools across {manifest['chunk_count']} chunks."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
