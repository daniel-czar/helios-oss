#!/usr/bin/env python3
"""Validate a sidecar package candidate and write its package manifest."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence, cast

from dev.ml_lab.lib.constants import REQUIRED_PACKAGE_KINDS, VALIDATION_EVIDENCE_KINDS
from dev.ml_lab.lib.paths import ML_LAB_ROOT
from dev.ml_lab.lib.sidecar_packages import (
    SidecarPackageValidationError,
    build_sidecar_package_validation_request,
    validate_sidecar_package,
    validate_sidecar_package_input,
)
from dev.ml_lab.lib.types import RequiredPackageKind, ValidationEvidenceKind


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the package-validation argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--package",
        type=Path,
        default=None,
        help="Path to a package request or sidecar-package manifest.",
    )
    parser.add_argument(
        "--build-package-id",
        type=str,
        default=None,
        help="Build a package request from canonical sidecar-frame manifests.",
    )
    parser.add_argument(
        "--frame",
        action="append",
        default=[],
        metavar="DATASET_ID:SIDECAR_FRAME_ID",
        help="Dataset-scoped sidecar frame to include when building a request.",
    )
    parser.add_argument(
        "--required-package-kind",
        choices=REQUIRED_PACKAGE_KINDS,
        default=None,
        help="Required package kind for a built request.",
    )
    parser.add_argument(
        "--semantic-contract-ref",
        action="append",
        default=[],
        help="Semantic contract ref for a built request.",
    )
    parser.add_argument("--decision-stack-contract-ref", type=str, default=None)
    parser.add_argument("--denominator-accounting-report-ref", type=str, default=None)
    parser.add_argument(
        "--validation-evidence-kind",
        choices=VALIDATION_EVIDENCE_KINDS,
        default="seeded_holdout",
    )
    parser.add_argument(
        "--write-request",
        type=Path,
        default=None,
        help="Optional path to write the built request before validation.",
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for fixture or smoke runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the P4 sidecar package gate."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        if args.package is not None and args.build_package_id is not None:
            parser.error("--package and --build-package-id are mutually exclusive")
        if args.package is None and args.build_package_id is None:
            parser.error("provide --package or --build-package-id")
        if args.build_package_id is None:
            assert args.package is not None
            result = validate_sidecar_package_input(
                args.package,
                ml_lab_root=args.ml_lab_root,
            )
        else:
            if args.required_package_kind is None:
                parser.error("--build-package-id requires --required-package-kind")
            if not args.frame:
                parser.error("--build-package-id requires at least one --frame")
            if not args.semantic_contract_ref:
                parser.error("--build-package-id requires --semantic-contract-ref")
            request = build_sidecar_package_validation_request(
                sidecar_package_id=args.build_package_id,
                frame_refs=tuple(_parse_frame_ref(frame) for frame in args.frame),
                required_package_kind=cast(
                    RequiredPackageKind,
                    args.required_package_kind,
                ),
                semantic_contract_refs=tuple(args.semantic_contract_ref),
                decision_stack_contract_ref=args.decision_stack_contract_ref,
                denominator_accounting_report_ref=args.denominator_accounting_report_ref,
                validation_evidence_kind=cast(
                    ValidationEvidenceKind,
                    args.validation_evidence_kind,
                ),
                ml_lab_root=args.ml_lab_root,
            )
            if args.write_request is not None:
                args.write_request.parent.mkdir(parents=True, exist_ok=True)
                args.write_request.write_text(
                    json.dumps(
                        request.model_dump(mode="json"), indent=2, sort_keys=True
                    )
                    + "\n",
                    encoding="utf-8",
                )
            result = validate_sidecar_package(request, ml_lab_root=args.ml_lab_root)
    except (
        FileNotFoundError,
        SidecarPackageValidationError,
        ValueError,
    ) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Sidecar package "
        f"{result.package_manifest.sidecar_package_id}: "
        f"{result.package_validation_status} "
        f"({result.manifest_path})"
    )
    for blocker in result.blockers:
        print(f"- {blocker.code}: {blocker.reason}")
    return 0 if result.passed else 1


def _parse_frame_ref(value: str) -> tuple[str, str]:
    """Parse one DATASET_ID:SIDECAR_FRAME_ID CLI frame ref."""

    parts = value.split(":", maxsplit=1)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValueError("--frame must use DATASET_ID:SIDECAR_FRAME_ID")
    return parts[0], parts[1]


if __name__ == "__main__":
    sys.exit(main())
