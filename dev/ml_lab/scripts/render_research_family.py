#!/usr/bin/env python3
"""Render a non-loaded research-family source into concrete ML lab specs."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from pydantic import ValidationError

from dev.ml_lab.lib.bootstrap_common import load_research_family_source_file
from dev.ml_lab.lib.paths import SPECS_ROOT
from dev.ml_lab.lib.research_family_renderer import (
    ResearchFamilyRenderError,
    render_research_family,
)


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the research-family renderer argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--family-source",
        type=Path,
        required=True,
        help="Path to a non-loaded research-family source YAML file.",
    )
    parser.add_argument(
        "--specs-root",
        type=Path,
        default=SPECS_ROOT,
        help="Path to the ordinary ML lab specs root.",
    )
    parser.add_argument(
        "--stale-policy",
        choices=("fail", "prune"),
        default="fail",
        help="Fail on or prune previously owned stale generated outputs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the renderer CLI.

    Args:
        argv: Optional explicit CLI arguments.

    Returns:
        int: Process exit code.
    """

    parser = build_argument_parser()
    args = parser.parse_args(argv)
    try:
        source = load_research_family_source_file(args.family_source)
        result = render_research_family(
            source,
            specs_root=args.specs_root,
            stale_policy=args.stale_policy,
        )
    except (ResearchFamilyRenderError, ValidationError, ValueError) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Rendered research family "
        f"{result.family_id}: {len(result.written_paths)} specs written, "
        f"{len(result.pruned_paths)} stale specs pruned. "
        f"Ownership: {result.ownership_manifest_path}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
