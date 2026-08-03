#!/usr/bin/env python3
"""Run standalone prod-dense Pull export, representation, and target materialization."""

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
    run_dense_pull_data_readiness,
    write_dense_pull_standalone_summary,
)
from dev.ml_lab.lib.paths import ML_LAB_ROOT
from dev.ml_lab.lib.prod_dense_15s_export import (
    DEFAULT_STATE_LOOKBACK_HOURS,
    DEFAULT_STATEMENT_TIMEOUT,
)

DEFAULT_TARGET_RECIPE = (
    Path("dev")
    / "ml_lab"
    / "spec_sources"
    / "target_recipes"
    / "r_realizable_60s_v2.yaml"
)


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the standalone dense Pull readiness parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--chunks-module",
        type=str,
        required=True,
        help="Import path for the per-Pull config module.",
    )
    parser.add_argument(
        "--dataset-spec",
        type=Path,
        required=True,
        help="Dataset spec path with source_bundle.kind='prod_db_dense_15s_v1'.",
    )
    parser.add_argument(
        "--target-recipe",
        type=Path,
        default=DEFAULT_TARGET_RECIPE,
        help="Target recipe YAML to materialize for each export.",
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
        help="Optionally run a single chunk export id.",
    )
    parser.add_argument(
        "--statement-timeout",
        type=str,
        default=DEFAULT_STATEMENT_TIMEOUT,
        help="Postgres statement timeout for read-only prod DB queries.",
    )
    parser.add_argument(
        "--state-lookback-hours",
        type=int,
        default=DEFAULT_STATE_LOOKBACK_HOURS,
        help="Pool-timeseries state lookback for prod dense exports.",
    )
    parser.add_argument(
        "--reuse-existing-pool-lists",
        action="store_true",
        help="Reuse an existing chunk manifest and pool-list files.",
    )
    parser.add_argument(
        "--skip-targets",
        action="store_true",
        help="Skip target-matrix materialization.",
    )
    parser.add_argument(
        "--skip-summary",
        action="store_true",
        help="Do not write the optional standalone_readiness_summary.json file.",
    )
    parser.add_argument(
        "--summary-only",
        action="store_true",
        help="Write standalone_readiness_summary.json from existing artifacts only.",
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
    """Run the standalone dense Pull readiness CLI."""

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
        if args.summary_only:
            if args.skip_summary:
                parser.error("--summary-only cannot be combined with --skip-summary")
            summary = write_dense_pull_standalone_summary(
                config,
                target_recipe_path=args.target_recipe,
                only_export_id=args.only_export_id,
                skip_targets=args.skip_targets,
                ml_lab_root=args.ml_lab_root,
            )
        else:
            summary = run_dense_pull_data_readiness(
                config,
                dataset_spec_path=args.dataset_spec,
                target_recipe_path=args.target_recipe,
                statement_timeout=args.statement_timeout,
                state_lookback_hours=args.state_lookback_hours,
                only_export_id=args.only_export_id,
                reuse_existing_pool_lists=args.reuse_existing_pool_lists,
                skip_targets=args.skip_targets,
                write_summary=not args.skip_summary,
                ml_lab_root=args.ml_lab_root,
            )
    except (
        FileExistsError,
        FileNotFoundError,
        DensePullError,
        ValueError,
    ) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Completed standalone dense Pull readiness for "
        f"{summary['dataset_id']} with {len(summary['validation_outputs'])} chunks."
    )
    print(json.dumps(summary["validation_outputs"], indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
