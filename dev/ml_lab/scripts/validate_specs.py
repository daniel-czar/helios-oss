#!/usr/bin/env python3
"""Validate the ML lab spec tree and export reference schemas."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from dev.ml_lab.lib.specs.loaders import SpecLoaderError
from dev.ml_lab.lib.specs.validation import SpecValidationError, validate_spec_tree


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the spec validator."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--path",
        type=Path,
        default=Path("dev/ml_lab/specs"),
        help="Path to the ML lab spec tree",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the validator CLI.

    Args:
        argv: Optional explicit CLI argument list.

    Returns:
        int: Process exit code.
    """

    args = parse_args(argv)
    try:
        loaded_specs = validate_spec_tree(args.path)
    except (SpecLoaderError, SpecValidationError) as exc:
        print(f"spec validation failed: {exc}", file=sys.stderr)
        return 1

    print(
        "validated specs: "
        f"{len(loaded_specs.datasets)} datasets, "
        f"{len(loaded_specs.labels)} labels, "
        f"{len(loaded_specs.review_queues)} review queues, "
        f"{len(loaded_specs.splits)} splits, "
        f"{len(loaded_specs.features)} feature frames, "
        f"{len(loaded_specs.filtered_universes)} filtered universes, "
        f"{len(loaded_specs.tasks)} tasks, "
        f"{len(loaded_specs.models)} models, "
        f"{len(loaded_specs.pipelines)} pipelines, "
        f"{len(loaded_specs.replay_contracts)} replay contracts, "
        f"{len(loaded_specs.sweeps)} sweeps, "
        f"{len(loaded_specs.sidecar_recipes)} sidecar recipes, "
        f"{len(loaded_specs.semantic_contracts)} semantic contracts, "
        f"{len(loaded_specs.decision_stacks)} decision stacks, "
        f"{len(loaded_specs.hard_gate_rule_sets)} hard-gate rule sets, "
        f"{len(loaded_specs.policy_validation_contracts)} policy-validation contracts"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
