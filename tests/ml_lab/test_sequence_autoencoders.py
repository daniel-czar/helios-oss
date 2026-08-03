"""Tests for NN-A masked sequence autoencoder training."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from dev.ml_lab.lib.artifacts import read_manifest
from dev.ml_lab.lib.bootstrap_common import write_json_file, write_parquet_dataframe
from dev.ml_lab.lib.manifests import FeatureFrameManifest
from dev.ml_lab.lib.paths import (
    dataset_export_table_file_path,
    feature_frame_data_path,
    feature_frame_manifest_path,
    representation_pool_data_path,
)
from dev.ml_lab.lib.sequence_autoencoders import (
    SequenceEncoderConfig,
    SequenceEncoderTrainingError,
    fit_sequence_preprocessing_state,
    load_sequence_tensor_bundle,
    sequence_encoder_run_root,
    train_sequence_encoder,
    transform_sequence_tensor,
)
from dev.ml_lab.lib.sequence_tensors import (
    DEFAULT_SEQUENCE_FEATURES,
    SequenceFeatureSpec,
    materialize_sequence_tensor,
)
from dev.ml_lab.scripts.train_sequence_encoder import (
    main as train_sequence_encoder_main,
)


def _pool_frame(
    *,
    pool_address: str,
    rows: int = 12,
    missing_closing_price: bool = False,
) -> pd.DataFrame:
    """Return one synthetic dense 15s per-pool frame."""

    created_time = pd.Timestamp("2026-05-20T00:00:00Z")
    pool_offset = sum(ord(char) for char in pool_address) % 7
    records: list[dict[str, object]] = []
    for index in range(rows):
        closing_price: float | None = 1.0 + (index * 0.1) + (pool_offset * 0.01)
        if missing_closing_price and index == 0:
            closing_price = None
        records.append(
            {
                "pool_address": pool_address,
                "created_time": created_time.isoformat(),
                "window_start": (
                    created_time + pd.Timedelta(seconds=15 * index)
                ).isoformat(),
                "window_end": (
                    created_time + pd.Timedelta(seconds=15 * (index + 1))
                ).isoformat(),
                "swap_count": index + 1 + pool_offset,
                "unique_traders": index + 2 + pool_offset,
                "volume_usd": float(index + 3 + pool_offset),
                "buy_volume_usd": float(index + 4 + pool_offset),
                "sell_volume_usd": float(index + 1 + pool_offset),
                "closing_price": closing_price,
                "liquidity_usd": 1000.0 + index + pool_offset,
                "liquidity_usd_locf": 2000.0 + index + pool_offset,
            }
        )
    return pd.DataFrame.from_records(records)


def _write_minimal_export(
    ml_lab_root: Path,
    *,
    dataset_id: str,
    export_id: str,
    representation_id: str,
    pool_addresses: list[str],
) -> None:
    """Write minimal export and dense representation inputs."""

    write_parquet_dataframe(
        pd.DataFrame({"pool_address": pool_addresses}),
        dataset_export_table_file_path(
            dataset_id,
            export_id,
            "raw",
            "pool_membership",
            ml_lab_root=ml_lab_root,
        ),
    )
    write_json_file(
        ml_lab_root / "datasets" / dataset_id / "exports" / export_id / "manifest.json",
        {
            "artifact_fingerprint": "export-fingerprint",
            "artifact_kind": "dataset_export",
            "dataset_id": dataset_id,
            "export_id": export_id,
            "membership_oracle_path": "membership_oracle.csv",
            "producer": {
                "entrypoint_path": "dev/ml_lab/scripts/freeze_dataset.py",
                "producer_code_fingerprint": "producer",
                "resolved_file_paths": ["dev/ml_lab/scripts/freeze_dataset.py"],
            },
            "row_counts": {"pool_membership": len(pool_addresses)},
            "schema_version": "v1",
            "upstream_artifacts": [],
        },
    )
    write_json_file(
        (
            ml_lab_root
            / "datasets"
            / dataset_id
            / "exports"
            / export_id
            / "representations"
            / representation_id
            / "manifest.json"
        ),
        {
            "artifact_fingerprint": "representation-fingerprint",
            "artifact_kind": "derived_representation",
            "build_parameters": {
                "cadence_seconds": 15,
                "state_join_policy": "asof_lte_window_end",
            },
            "dataset_id": dataset_id,
            "export_id": export_id,
            "producer": {
                "entrypoint_path": "dev/ml_lab/scripts/materialize_dense_grid.py",
                "producer_code_fingerprint": "producer",
                "resolved_file_paths": ["dev/ml_lab/scripts/materialize_dense_grid.py"],
            },
            "representation_id": representation_id,
            "representation_kind": "dense_grid_15s",
            "schema_version": "v1",
            "source_export_id": export_id,
            "upstream_artifacts": [
                {
                    "artifact_fingerprint": "export-fingerprint",
                    "artifact_id": export_id,
                    "artifact_kind": "dataset_export",
                }
            ],
        },
    )
    for index, pool_address in enumerate(pool_addresses):
        write_parquet_dataframe(
            _pool_frame(
                pool_address=pool_address,
                missing_closing_price=index % 3 == 0,
            ),
            representation_pool_data_path(
                dataset_id,
                export_id,
                representation_id,
                pool_address,
                ml_lab_root=ml_lab_root,
            ),
        )


def _materialize_test_tensor(
    tmp_path: Path,
    *,
    output_id: str,
    feature_specs: tuple[SequenceFeatureSpec, ...] = DEFAULT_SEQUENCE_FEATURES,
) -> None:
    """Materialize a small sequence tensor for NN-A tests."""

    dataset_id = "dataset_v1"
    export_id = "export_v1"
    representation_id = "dense_grid_15s_v1"
    _write_minimal_export(
        tmp_path,
        dataset_id=dataset_id,
        export_id=export_id,
        representation_id=representation_id,
        pool_addresses=[f"pool-{index}" for index in range(8)],
    )
    materialize_sequence_tensor(
        dataset_id=dataset_id,
        export_id=export_id,
        representation_id=representation_id,
        output_id=output_id,
        feature_specs=feature_specs,
        ml_lab_root=tmp_path,
    )


def test_transform_sequence_tensor_uses_observed_mask_for_missing_values(
    tmp_path: Path,
) -> None:
    """NN-A preprocessing should not leak raw NaNs into torch tensors."""

    output_id = "nn0_sequence_tensor_for_encoder_preprocess_test"
    _materialize_test_tensor(tmp_path, output_id=output_id)
    bundle = load_sequence_tensor_bundle(output_id, ml_lab_root=tmp_path)
    preprocessing = fit_sequence_preprocessing_state(bundle)
    values, observed = transform_sequence_tensor(bundle, preprocessing)

    assert np.isfinite(values).all()
    closing_price_index = list(bundle.manifest.feature_names).index("closing_price")
    assert observed[0, 0, closing_price_index] == 0.0
    assert values[0, 0, closing_price_index] == 0.0


def test_load_sequence_tensor_bundle_verifies_payload_fingerprints(
    tmp_path: Path,
) -> None:
    """NN-A should not trust a manifest when a tensor payload changed locally."""

    output_id = "nn0_sequence_tensor_for_encoder_fingerprint_test"
    _materialize_test_tensor(tmp_path, output_id=output_id)
    summary_path = tmp_path / "runs" / output_id / "sequence_tensor" / "summary.json"
    summary_payload = json.loads(summary_path.read_text())
    summary_payload["tampered"] = True
    summary_path.write_text(json.dumps(summary_payload), encoding="utf-8")

    with pytest.raises(SequenceEncoderTrainingError, match="payload fingerprint"):
        load_sequence_tensor_bundle(output_id, ml_lab_root=tmp_path)


def test_train_sequence_encoder_exports_embedding_sidecar(tmp_path: Path) -> None:
    """A small NN-A run should emit model, manifest, and embedding parquet."""

    tensor_run_id = "nn0_sequence_tensor_for_encoder_train_test"
    output_id = "nna_sequence_encoder_train_test"
    _materialize_test_tensor(tmp_path, output_id=tensor_run_id)

    result = train_sequence_encoder(
        train_tensor_run_id=tensor_run_id,
        output_id=output_id,
        config=SequenceEncoderConfig(
            embedding_dim=4,
            hidden_dim=8,
            epochs=2,
            batch_size=4,
            seed=7,
        ),
        ml_lab_root=tmp_path,
    )

    output_root = sequence_encoder_run_root(output_id, ml_lab_root=tmp_path)
    assert result.manifest.config.embedding_dim == 4
    assert (output_root / "model.pt").exists()
    assert (output_root / "preprocessing.json").exists()
    assert result.manifest.payload_file_fingerprints["model_pt"]
    frame = pd.read_parquet(output_root / "embeddings" / f"{tensor_run_id}.parquet")
    assert len(frame) == 8
    assert "pool_address" in frame.columns
    assert "nn_a_reconstruction_mse" in frame.columns
    embed_columns = [
        column for column in frame.columns if column.startswith("nn_a_embed_")
    ]
    assert len(embed_columns) == 4
    assert np.isfinite(frame[embed_columns].to_numpy()).all()
    manifest_payload = json.loads((output_root / "manifest.json").read_text())
    assert manifest_payload["artifact_kind"] == "sequence_encoder"
    assert manifest_payload["preprocessing"]["imputation_policy"] == (
        "scaled_missing_to_zero_with_observed_mask"
    )
    embedding_output = manifest_payload["embedding_outputs"][0]
    feature_manifest = read_manifest(
        feature_frame_manifest_path(
            "dataset_v1",
            embedding_output["feature_frame_id"],
            ml_lab_root=tmp_path,
        )
    )
    assert isinstance(feature_manifest, FeatureFrameManifest)
    feature_frame = pd.read_parquet(
        feature_frame_data_path(
            "dataset_v1",
            embedding_output["feature_frame_id"],
            ml_lab_root=tmp_path,
        )
    )
    assert len(feature_frame) == 8
    assert (
        feature_frame["feature_frame_id"].iat[0] == embedding_output["feature_frame_id"]
    )
    assert "split" in feature_frame.columns
    run_manifest = json.loads(
        (tmp_path / "runs" / output_id / "manifest.json").read_text()
    )
    assert run_manifest["artifact_kind"] == "run"
    assert run_manifest["produced_artifacts"][0]["canonical_path"].endswith(
        "sequence_encoder/manifest.json"
    )
    assert any(
        artifact["artifact_kind"] == "feature_frame"
        for artifact in run_manifest["produced_artifacts"]
    )


def test_train_sequence_encoder_rejects_feature_order_mismatch(tmp_path: Path) -> None:
    """Score tensors must share the train tensor feature contract."""

    train_tensor_run_id = "nn0_sequence_tensor_encoder_train_features_test"
    score_tensor_run_id = "nn0_sequence_tensor_encoder_score_features_test"
    _materialize_test_tensor(tmp_path, output_id=train_tensor_run_id)
    _materialize_test_tensor(
        tmp_path,
        output_id=score_tensor_run_id,
        feature_specs=(
            SequenceFeatureSpec(
                name="price_only",
                source_columns=("closing_price",),
            ),
        ),
    )

    with pytest.raises(SequenceEncoderTrainingError, match="feature order"):
        train_sequence_encoder(
            train_tensor_run_id=train_tensor_run_id,
            score_tensor_run_ids=(score_tensor_run_id,),
            output_id="nna_sequence_encoder_feature_mismatch_test",
            config=SequenceEncoderConfig(embedding_dim=4, hidden_dim=8, epochs=1),
            ml_lab_root=tmp_path,
        )


def test_train_sequence_encoder_cli_smoke(tmp_path: Path) -> None:
    """The CLI should run a minimal NN-A smoke and print output rows."""

    tensor_run_id = "nn0_sequence_tensor_for_encoder_cli_test"
    output_id = "nna_sequence_encoder_cli_test"
    _materialize_test_tensor(tmp_path, output_id=tensor_run_id)

    assert (
        train_sequence_encoder_main(
            [
                "--train-tensor-run-id",
                tensor_run_id,
                "--output-id",
                output_id,
                "--embedding-dim",
                "4",
                "--hidden-dim",
                "8",
                "--epochs",
                "1",
                "--batch-size",
                "4",
                "--ml-lab-root",
                str(tmp_path),
            ]
        )
        == 0
    )
    assert (
        tmp_path
        / "runs"
        / output_id
        / "sequence_encoder"
        / "embeddings"
        / f"{tensor_run_id}.parquet"
    ).exists()
