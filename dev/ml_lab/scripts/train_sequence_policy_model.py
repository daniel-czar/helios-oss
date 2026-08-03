#!/usr/bin/env python3
"""Train NN-B tiny TCN policy model and export score sidecars."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from dev.ml_lab.lib.paths import ML_LAB_ROOT
from dev.ml_lab.lib.sequence_policy_models import (
    SequencePolicyConfig,
    SequencePolicyTrainingError,
    train_sequence_policy_model,
)


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the NN-B sequence policy training argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--train-tensor-run-id",
        type=str,
        action="append",
        required=True,
        help="Sequence tensor run ID used to fit preprocessing and train NN-B.",
    )
    parser.add_argument(
        "--score-tensor-run-id",
        type=str,
        action="append",
        default=[],
        help=(
            "Sequence tensor run ID to score. May be repeated. "
            "Defaults to all train tensors when omitted."
        ),
    )
    parser.add_argument(
        "--label-surface",
        type=Path,
        required=True,
        help="Pool-grained supervised training label surface parquet or CSV.",
    )
    parser.add_argument(
        "--eval-label-surface",
        type=Path,
        action="append",
        default=[],
        help="Optional pool-grained evaluation label surface. May be repeated.",
    )
    parser.add_argument(
        "--output-id",
        type=str,
        required=True,
        help="Run output ID under dev/ml_lab/runs.",
    )
    parser.add_argument(
        "--model-family",
        type=str,
        choices=("tiny_tcn_policy_v1", "tiny_transformer_policy_v1"),
        default="tiny_tcn_policy_v1",
        help="Supervised temporal model family to train.",
    )
    parser.add_argument(
        "--embedding-dim",
        type=int,
        default=32,
        help="Policy embedding width.",
    )
    parser.add_argument(
        "--channels",
        type=int,
        default=32,
        help="TCN channel width.",
    )
    parser.add_argument(
        "--block-count",
        type=int,
        default=3,
        help="Number of residual dilated Conv1d blocks.",
    )
    parser.add_argument(
        "--kernel-size",
        type=int,
        default=3,
        help="Temporal convolution kernel size.",
    )
    parser.add_argument(
        "--attention-heads",
        type=int,
        default=2,
        help="Attention heads for tiny_transformer_policy_v1.",
    )
    parser.add_argument(
        "--dropout",
        type=float,
        default=0.2,
        help="Dropout probability inside residual blocks.",
    )
    parser.add_argument(
        "--epochs",
        type=int,
        default=20,
        help="Training epochs.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=256,
        help="Batch size.",
    )
    parser.add_argument(
        "--learning-rate",
        type=float,
        default=1e-3,
        help="AdamW learning rate.",
    )
    parser.add_argument(
        "--validation-fraction",
        type=float,
        default=0.0,
        help="Random validation fraction inside eligible training rows.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Deterministic random seed.",
    )
    parser.add_argument(
        "--device",
        type=str,
        default="cpu",
        help="Torch device, or 'auto'. Defaults to CPU for deterministic R&D runs.",
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for tests or smoke runs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the NN-B sequence policy training CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)
    score_tensor_run_ids = tuple(args.score_tensor_run_id or args.train_tensor_run_id)
    try:
        config = SequencePolicyConfig(
            model_family=args.model_family,
            embedding_dim=args.embedding_dim,
            channels=args.channels,
            block_count=args.block_count,
            kernel_size=args.kernel_size,
            attention_heads=args.attention_heads,
            dropout=args.dropout,
            epochs=args.epochs,
            batch_size=args.batch_size,
            learning_rate=args.learning_rate,
            validation_fraction=args.validation_fraction,
            seed=args.seed,
            device=args.device,
        )
        result = train_sequence_policy_model(
            train_tensor_run_ids=tuple(args.train_tensor_run_id),
            score_tensor_run_ids=score_tensor_run_ids,
            label_surface_path=args.label_surface,
            eval_label_surface_paths=tuple(args.eval_label_surface),
            output_id=args.output_id,
            config=config,
            ml_lab_root=args.ml_lab_root,
        )
    except (
        FileExistsError,
        FileNotFoundError,
        SequencePolicyTrainingError,
        ValueError,
    ) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Trained sequence policy model "
        f"{result.manifest.output_id} "
        f"family={result.manifest.config.model_family} "
        f"embedding_dim={result.manifest.config.embedding_dim} "
        f"fingerprint={result.manifest.artifact_fingerprint}."
    )
    for output in result.manifest.score_outputs:
        print(
            f"  scored {output.tensor_run_id}: rows={output.row_count} "
            f"path={output.score_path}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
