#!/usr/bin/env python3
"""Export a read-only prod DB dense 15s dataset for ML Lab."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from dev.ml_lab.lib.paths import ML_LAB_ROOT
from dev.ml_lab.lib.prod_dense_15s_export import (
    DEFAULT_STATE_LOOKBACK_HOURS,
    DEFAULT_STATEMENT_TIMEOUT,
    ProdDense15sExportError,
    PsycopgProdDense15sDataSource,
    export_prod_dense_15s_from_spec_file,
    parse_utc_timestamp,
)


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the prod dense 15s export argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset-spec",
        type=Path,
        required=True,
        help="Path to a dataset spec with source_bundle.kind='prod_db_dense_15s_v1'.",
    )
    parser.add_argument(
        "--export-id",
        type=str,
        default=None,
        help="Optional explicit export_id override. Defaults to the dataset spec default_export_id.",
    )
    parser.add_argument(
        "--pool-list",
        type=Path,
        required=True,
        help="CSV or text file containing the pool_address membership list to export.",
    )
    parser.add_argument(
        "--start-ts",
        type=str,
        required=True,
        help="Inclusive UTC start timestamp aligned to a 15s boundary.",
    )
    parser.add_argument(
        "--end-ts",
        type=str,
        required=True,
        help="Exclusive UTC end timestamp aligned to a 15s boundary.",
    )
    parser.add_argument(
        "--state-lookback-hours",
        type=int,
        default=DEFAULT_STATE_LOOKBACK_HOURS,
        help="How far before start-ts to read pool_timeseries state for as-of joins.",
    )
    parser.add_argument(
        "--statement-timeout",
        type=str,
        default=DEFAULT_STATEMENT_TIMEOUT,
        help="Postgres statement timeout for read-only source queries.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Read and fingerprint prod source rows without writing an export.",
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for tests or smoke runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the prod dense 15s export CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)
    source = None
    try:
        start_ts = parse_utc_timestamp(args.start_ts)
        end_ts = parse_utc_timestamp(args.end_ts)
        source = PsycopgProdDense15sDataSource.from_app_config(
            statement_timeout=args.statement_timeout,
        )
        summary = export_prod_dense_15s_from_spec_file(
            args.dataset_spec,
            export_id=args.export_id,
            pool_list_path=args.pool_list,
            start_ts=start_ts,
            end_ts=end_ts,
            source=source,
            dry_run=args.dry_run,
            statement_timeout=args.statement_timeout,
            state_lookback_hours=args.state_lookback_hours,
            ml_lab_root=args.ml_lab_root,
        )
    except (
        FileExistsError,
        FileNotFoundError,
        ProdDense15sExportError,
        ValueError,
    ) as exc:
        parser.error(str(exc))
        return 2
    finally:
        if source is not None:
            source.close()

    action = "Dry-run checked" if summary.dry_run else "Exported"
    print(
        f"{action} prod dense 15s dataset "
        f"{summary.dataset_id}/{summary.export_id} "
        f"with source fingerprint {summary.source_data_fingerprint}."
    )
    print(f"row_counts={summary.row_counts}")
    if summary.artifact_fingerprint is not None:
        print(f"artifact_fingerprint={summary.artifact_fingerprint}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
