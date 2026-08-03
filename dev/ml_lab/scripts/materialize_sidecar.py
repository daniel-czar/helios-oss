#!/usr/bin/env python3
"""Materialize ML lab sidecar states and frames through the official runner."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence, cast

from dev.ml_lab.lib.paths import ML_LAB_ROOT
from dev.ml_lab.lib.sidecars.materialization import (
    SidecarCorpusMaterializationRequest,
    SidecarMaterializationError,
    SidecarMaterializationRequest,
    TrainEligibilityMaterializationRef,
    materialize_sidecar,
)
from dev.ml_lab.lib.types import ArtifactKind, LabelAvailabilityPolicy


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the sidecar materialization CLI parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sidecar-recipe",
        type=Path,
        default=None,
        help="Path to a sidecar recipe spec YAML.",
    )
    parser.add_argument(
        "--mode",
        choices=[
            "fit",
            "transform",
            "fit-transform",
            "oof-transform",
            "mark-train-eligible",
        ],
        required=True,
        help="Materialization mode to run.",
    )
    parser.add_argument("--ml-lab-root", type=Path, default=ML_LAB_ROOT)
    parser.add_argument("--state-id", type=str, default=None)
    parser.add_argument("--frame-id", type=str, default=None)
    parser.add_argument("--source-state-manifest", type=Path, default=None)
    parser.add_argument(
        "--materialization-mode",
        choices=[
            "train_oof",
            "heldout_safe_transform",
            "fresh_transform",
            "diagnostic_transform",
        ],
        default="heldout_safe_transform",
    )
    parser.add_argument("--knowledge-cutoff", type=str, default="fixture_cutoff")
    parser.add_argument("--state-generation", type=str, default="v1")
    parser.add_argument("--refit-from-state-id", type=str, default=None)
    parser.add_argument(
        "--train-eligibility-export",
        action="append",
        default=[],
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--train-eligibility-ref",
        action="append",
        default=[],
        help="Dataset-scoped train eligibility ref as DATASET_ID:EXPORT_ID.",
    )
    parser.add_argument("--oof-folds", type=int, default=2)

    _add_corpus_arguments(parser, prefix="fit")
    _add_corpus_arguments(parser, prefix="score")

    parser.add_argument("--approved-by", type=str, default=None)
    parser.add_argument("--approval-reason", type=str, default=None)
    parser.add_argument("--approval-evidence-kind", type=str, default=None)
    parser.add_argument("--approval-evidence-id", type=str, default=None)
    parser.add_argument("--approval-evidence-fingerprint", type=str, default=None)
    parser.add_argument(
        "--allow-real-train-eligibility-write",
        action="store_true",
        help="Allow mark-train-eligible writes under the real ML lab root.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the sidecar materialization CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        request = SidecarMaterializationRequest(
            mode=args.mode,
            recipe_spec_path=args.sidecar_recipe,
            fit_corpus=_corpus_request(args, prefix="fit"),
            score_corpus=_corpus_request(args, prefix="score"),
            sidecar_state_id=args.state_id,
            sidecar_frame_id=args.frame_id,
            source_state_manifest_path=args.source_state_manifest,
            materialization_mode=args.materialization_mode,
            knowledge_cutoff=args.knowledge_cutoff,
            state_generation=args.state_generation,
            refit_from_state_id=args.refit_from_state_id,
            train_eligibility_export_ids=tuple(args.train_eligibility_export),
            train_eligibility_refs=tuple(
                _train_eligibility_ref(value) for value in args.train_eligibility_ref
            ),
            oof_n_folds=args.oof_folds,
            approved_by=args.approved_by,
            approval_reason=args.approval_reason,
            approval_evidence_artifact_kind=_artifact_kind(args.approval_evidence_kind),
            approval_evidence_artifact_id=args.approval_evidence_id,
            approval_evidence_artifact_fingerprint=args.approval_evidence_fingerprint,
            allow_real_train_eligibility_write=args.allow_real_train_eligibility_write,
        )
        result = materialize_sidecar(request, ml_lab_root=args.ml_lab_root)
    except (FileExistsError, SidecarMaterializationError, ValueError) as exc:
        parser.error(str(exc))
        return 2

    for state_manifest in result.state_manifests:
        print(f"sidecar_state_id={state_manifest.sidecar_state_id}")
    if result.frame_manifest is not None:
        print(f"sidecar_frame_id={result.frame_manifest.sidecar_frame_id}")
    if result.train_eligibility_manifest is not None:
        print(
            "train_eligibility="
            f"{result.train_eligibility_manifest.dataset_id}/"
            f"{result.train_eligibility_manifest.export_id}"
        )
    for path in result.state_manifest_paths:
        print(f"state_manifest_path={path}")
    if result.frame_manifest_path is not None:
        print(f"frame_manifest_path={result.frame_manifest_path}")
    if result.train_eligibility_manifest_path is not None:
        print(
            f"train_eligibility_manifest_path={result.train_eligibility_manifest_path}"
        )
    return 0


def _add_corpus_arguments(parser: argparse.ArgumentParser, *, prefix: str) -> None:
    """Register fit/score corpus CLI arguments."""

    parser.add_argument(f"--{prefix}-corpus-id", type=str, default=None)
    parser.add_argument(f"--{prefix}-dataset", type=str, default=None)
    parser.add_argument(f"--{prefix}-export", type=str, default=None)
    parser.add_argument(f"--{prefix}-feature-frame", type=str, default=None)
    parser.add_argument(f"--{prefix}-split", type=str, default=None)
    parser.add_argument(f"--{prefix}-included-export", action="append", default=[])
    parser.add_argument(f"--{prefix}-excluded-export", action="append", default=[])
    parser.add_argument(f"--{prefix}-partition", action="append", default=[])
    parser.add_argument(
        f"--{prefix}-label-policy",
        choices=[
            "labels_unavailable",
            "fit_only_labels_allowed",
            "transform_targets_forbidden",
            "post_transform_evaluation_allowed",
        ],
        default=(
            "fit_only_labels_allowed"
            if prefix == "fit"
            else "transform_targets_forbidden"
        ),
    )


def _corpus_request(
    args: argparse.Namespace,
    *,
    prefix: str,
) -> SidecarCorpusMaterializationRequest | None:
    """Build one optional corpus request from parsed CLI args."""

    corpus_id = getattr(args, f"{prefix}_corpus_id")
    dataset_id = getattr(args, f"{prefix}_dataset")
    export_id = getattr(args, f"{prefix}_export")
    feature_frame_id = getattr(args, f"{prefix}_feature_frame")
    if all(
        value is None for value in (corpus_id, dataset_id, export_id, feature_frame_id)
    ):
        return None
    missing = [
        field_name
        for field_name, value in (
            (f"{prefix}_corpus_id", corpus_id),
            (f"{prefix}_dataset", dataset_id),
            (f"{prefix}_export", export_id),
            (f"{prefix}_feature_frame", feature_frame_id),
        )
        if value is None
    ]
    if missing:
        raise SidecarMaterializationError(f"incomplete {prefix} corpus args: {missing}")
    return SidecarCorpusMaterializationRequest(
        corpus_id=corpus_id,
        dataset_id=dataset_id,
        export_id=export_id,
        source_feature_frame_id=feature_frame_id,
        split_id=getattr(args, f"{prefix}_split"),
        included_exports=tuple(getattr(args, f"{prefix}_included_export")),
        excluded_exports=tuple(getattr(args, f"{prefix}_excluded_export")),
        partition_names=tuple(getattr(args, f"{prefix}_partition")),
        label_availability_policy=_label_policy(
            getattr(args, f"{prefix}_label_policy")
        ),
    )


def _label_policy(value: str) -> LabelAvailabilityPolicy:
    """Narrow one CLI string to a label-availability literal."""

    return cast(LabelAvailabilityPolicy, value)


def _train_eligibility_ref(value: str) -> TrainEligibilityMaterializationRef:
    """Parse one dataset-scoped train-eligibility CLI ref."""

    dataset_id, separator, export_id = value.partition(":")
    if separator != ":" or not dataset_id or not export_id:
        raise SidecarMaterializationError(
            "train eligibility refs must use DATASET_ID:EXPORT_ID"
        )
    return TrainEligibilityMaterializationRef(
        dataset_id=dataset_id,
        export_id=export_id,
    )


def _artifact_kind(value: str | None) -> ArtifactKind | None:
    """Narrow one optional CLI string to an artifact-kind literal."""

    if value is None:
        return None
    return cast(ArtifactKind, value)


if __name__ == "__main__":
    sys.exit(main())
