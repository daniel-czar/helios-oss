#!/usr/bin/env python3
"""Train NN-A masked sequence encoder and export embedding sidecars."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from dev.ml_lab.lib.paths import ML_LAB_ROOT
from dev.ml_lab.lib.sequence_autoencoders import (
    SequenceEncoderConfig,
    SequenceEncoderTrainingError,
    train_sequence_encoder,
)


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the NN-A sequence encoder training argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--train-tensor-run-id",
        type=str,
        required=True,
        help="Sequence tensor run ID used to fit preprocessing and train NN-A.",
    )
    parser.add_argument(
        "--score-tensor-run-id",
        type=str,
        action="append",
        default=[],
        help=(
            "Sequence tensor run ID to encode. May be repeated. "
            "Defaults to the train tensor when omitted."
        ),
    )
    parser.add_argument(
        "--output-id",
        type=str,
        required=True,
        help="Run output ID under dev/ml_lab/runs.",
    )
    parser.add_argument(
        "--embedding-dim",
        type=int,
        default=32,
        help="Latent embedding width.",
    )
    parser.add_argument(
        "--hidden-dim",
        type=int,
        default=64,
        help="GRU/decoder hidden width.",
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
        "--mask-probability",
        type=float,
        default=0.25,
        help="Observed-entry masking probability for reconstruction training.",
    )
    parser.add_argument(
        "--validation-fraction",
        type=float,
        default=0.2,
        help="Random validation fraction inside the train tensor.",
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
    """Run the NN-A sequence encoder training CLI."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)
    try:
        config = SequenceEncoderConfig(
            embedding_dim=args.embedding_dim,
            hidden_dim=args.hidden_dim,
            epochs=args.epochs,
            batch_size=args.batch_size,
            learning_rate=args.learning_rate,
            mask_probability=args.mask_probability,
            validation_fraction=args.validation_fraction,
            seed=args.seed,
            device=args.device,
        )
        result = train_sequence_encoder(
            train_tensor_run_id=args.train_tensor_run_id,
            output_id=args.output_id,
            score_tensor_run_ids=tuple(args.score_tensor_run_id),
            config=config,
            ml_lab_root=args.ml_lab_root,
        )
    except (
        FileExistsError,
        FileNotFoundError,
        SequenceEncoderTrainingError,
        ValueError,
    ) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Trained NN-A sequence encoder "
        f"{result.manifest.output_id} "
        f"embedding_dim={result.manifest.config.embedding_dim} "
        f"fingerprint={result.manifest.artifact_fingerprint}."
    )
    for output in result.manifest.embedding_outputs:
        print(
            f"  encoded {output.tensor_run_id}: rows={output.row_count} "
            f"path={output.embedding_path}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
