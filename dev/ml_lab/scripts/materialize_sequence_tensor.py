#!/usr/bin/env python3
"""Materialize strict T3 sequence tensors for neural sidecar lanes."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from dev.ml_lab.lib.paths import ML_LAB_ROOT
from dev.ml_lab.lib.sequence_tensors import (
    SequenceTensorMaterializationError,
    load_sequence_feature_specs,
    materialize_sequence_tensor,
)


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the sequence-tensor materialization argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=str, required=True, help="Dataset ID.")
    parser.add_argument("--export", type=str, required=True, help="Frozen export ID.")
    parser.add_argument(
        "--representation-id",
        type=str,
        default="dense_grid_15s_v1",
        help="Dense representation ID to consume.",
    )
    parser.add_argument(
        "--output-id",
        type=str,
        required=True,
        help="Run output ID under dev/ml_lab/runs.",
    )
    parser.add_argument(
        "--feature-config",
        type=Path,
        default=None,
        help="Optional JSON list of sequence feature specs. Defaults to the NN-0 starter set.",
    )
    parser.add_argument(
        "--cutoff-minutes",
        type=int,
        default=3,
        help="Decision cutoff in minutes after pool creation.",
    )
    parser.add_argument(
        "--expected-windows",
        type=int,
        default=12,
        help="Expected 15s windows at the cutoff.",
    )
    parser.add_argument(
        "--allow-incomplete-windows",
        action="store_true",
        help="Emit padded tensors for pools with fewer than expected windows.",
    )
    parser.add_argument(
        "--allow-skipped-pools",
        action="store_true",
        help=(
            "Allow missing representations or incomplete windows to shrink the emitted "
            "denominator. Intended only for explicit exploratory runs."
        ),
    )
    parser.add_argument(
        "--pool-limit",
        type=int,
        default=None,
        help="Optional deterministic pool-address limit for smoke runs.",
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for tests or smoke runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the sequence-tensor materialization CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        feature_specs = load_sequence_feature_specs(args.feature_config)
        result = materialize_sequence_tensor(
            dataset_id=args.dataset,
            export_id=args.export,
            representation_id=args.representation_id,
            output_id=args.output_id,
            feature_specs=feature_specs,
            cutoff_minutes=args.cutoff_minutes,
            expected_windows=args.expected_windows,
            allow_incomplete_windows=args.allow_incomplete_windows,
            allow_skipped_pools=args.allow_skipped_pools,
            pool_limit=args.pool_limit,
            ml_lab_root=args.ml_lab_root,
        )
    except (
        FileExistsError,
        FileNotFoundError,
        SequenceTensorMaterializationError,
    ) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Materialized sequence tensor "
        f"{result.manifest.dataset_id}/{result.manifest.export_id}/{result.manifest.output_id} "
        f"shape={result.manifest.tensor_shape} "
        f"fingerprint={result.manifest.artifact_fingerprint}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
