#!/usr/bin/env python3
"""Prepare generic prod-dense Pull pool-list chunks from prod DB."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

if __package__ is None or __package__ == "":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from dev.ml_lab.lib.dense_pull import (
    DensePullError,
    build_dense_pull_plan,
    load_dense_pull_config,
    prepare_dense_pull_pool_lists,
)
from dev.ml_lab.lib.paths import ML_LAB_ROOT
from dev.ml_lab.lib.prod_dense_15s_export import DEFAULT_STATEMENT_TIMEOUT


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the dense Pull pool-list preparation parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--chunks-module",
        type=str,
        required=True,
        help="Import path for the per-Pull config module.",
    )
    parser.add_argument(
        "--dataset-id",
        type=str,
        default=None,
        help="Optional dataset_id override; defaults to the config module.",
    )
    parser.add_argument(
        "--population-view-id",
        type=str,
        default=None,
        help="Optional population_view_id override; defaults to the config module.",
    )
    parser.add_argument(
        "--only-export-id",
        type=str,
        default=None,
        help="Optionally prepare a single chunk export id.",
    )
    parser.add_argument(
        "--statement-timeout",
        type=str,
        default=DEFAULT_STATEMENT_TIMEOUT,
        help="Postgres statement timeout for read-only membership queries.",
    )
    parser.add_argument(
        "--plan-only",
        action="store_true",
        help="Print the planned chunks without querying prod DB or writing files.",
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for tests or smoke runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the dense Pull pool-list preparation CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)
    try:
        config = load_dense_pull_config(
            args.chunks_module,
            dataset_id=args.dataset_id,
            population_view_id=args.population_view_id,
        )
        if args.plan_only:
            print(
                json.dumps(
                    build_dense_pull_plan(config, only_export_id=args.only_export_id),
                    indent=2,
                    sort_keys=True,
                )
            )
            return 0
        manifest = prepare_dense_pull_pool_lists(
            config,
            statement_timeout=args.statement_timeout,
            only_export_id=args.only_export_id,
            ml_lab_root=args.ml_lab_root,
        )
    except (
        FileExistsError,
        DensePullError,
        ValueError,
    ) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Prepared dense Pull pool lists "
        f"for {manifest['pool_count']} pools across {manifest['chunk_count']} chunks."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
