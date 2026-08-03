#!/usr/bin/env python3
"""Materialize Fresh PumpSwap minute-only T+n readiness artifacts."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from dev.ml_lab.lib.fresh_pumpswap_tn_readiness import (
    FreshPumpSwapTnReadinessError,
    materialize_fresh_pumpswap_tn_readiness,
)
from dev.ml_lab.lib.paths import ML_LAB_ROOT


DEFAULT_TIMING_PROFILE_SOURCE = Path(
    "dev/ml_lab/spec_sources/timing_profiles/fresh_pumpswap_tn_v1.yaml"
)
DEFAULT_TARGET_RECIPE = Path(
    "dev/ml_lab/spec_sources/target_recipes/r_realizable_60s_v2.yaml"
)
DEFAULT_LABEL_SPEC = Path(
    "dev/ml_lab/specs/labels/fresh_pumpswap_tn_label_matrix_v1.yaml"
)


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the Fresh PumpSwap T+n readiness materialization parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--timing-profile-source",
        type=Path,
        default=DEFAULT_TIMING_PROFILE_SOURCE,
        help="Timing-profile source YAML to materialize.",
    )
    parser.add_argument(
        "--target-recipe",
        type=Path,
        default=DEFAULT_TARGET_RECIPE,
        help="Target recipe YAML to materialize for the logical union export.",
    )
    parser.add_argument(
        "--label-spec",
        type=Path,
        default=DEFAULT_LABEL_SPEC,
        help="Label-view spec YAML to materialize for the logical union export.",
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for tests or smoke runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the Fresh PumpSwap T+n readiness materialization CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        summary = materialize_fresh_pumpswap_tn_readiness(
            timing_profile_source_path=args.timing_profile_source,
            target_recipe_path=args.target_recipe,
            label_spec_path=args.label_spec,
            ml_lab_root=args.ml_lab_root,
        )
    except (
        FileExistsError,
        FileNotFoundError,
        FreshPumpSwapTnReadinessError,
        ValueError,
    ) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Materialized Fresh PumpSwap T+n readiness bundle "
        f"for {summary['union_export']['dataset_id']}/"
        f"{summary['union_export']['export_id']}."
    )
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
