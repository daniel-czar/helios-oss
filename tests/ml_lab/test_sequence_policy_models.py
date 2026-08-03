"""Tests for NN-B/NN-C sequence policy training."""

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
from dev.ml_lab.lib.sequence_policy_models import (
    SequencePolicyConfig,
    SequencePolicyTrainingError,
    sequence_policy_run_root,
    train_sequence_policy_model,
)
from dev.ml_lab.lib.sequence_tensors import materialize_sequence_tensor
from dev.ml_lab.scripts.train_sequence_policy_model import (
    main as train_sequence_policy_model_main,
)


def _pool_frame(*, pool_address: str, rows: int = 12) -> pd.DataFrame:
    """Return one synthetic dense 15s per-pool frame."""

    created_time = pd.Timestamp("2026-05-20T00:00:00Z")
    pool_offset = sum(ord(char) for char in pool_address) % 11
    records: list[dict[str, object]] = []
    for index in range(rows):
        buy_volume = float(5 + pool_offset + index)
        sell_volume = float(2 + (index % 3))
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
                "volume_usd": buy_volume + sell_volume,
                "buy_volume_usd": buy_volume,
                "sell_volume_usd": sell_volume,
                "closing_price": 1.0 + (index * 0.05) + (pool_offset * 0.01),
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
    for pool_address in pool_addresses:
        write_parquet_dataframe(
            _pool_frame(pool_address=pool_address),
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
    pool_addresses: list[str],
) -> None:
    """Materialize a small sequence tensor for policy-model tests."""

    _write_minimal_export(
        tmp_path,
        dataset_id="dataset_v1",
        export_id="export_v1",
        representation_id="dense_grid_15s_v1",
        pool_addresses=pool_addresses,
    )
    materialize_sequence_tensor(
        dataset_id="dataset_v1",
        export_id="export_v1",
        representation_id="dense_grid_15s_v1",
        output_id=output_id,
        ml_lab_root=tmp_path,
    )


def _label_surface(pool_addresses: list[str]) -> pd.DataFrame:
    """Return a train/eval label surface with both broad and desirable classes."""

    records: list[dict[str, object]] = []
    for index, pool_address in enumerate(pool_addresses):
        broad_target = int(index % 2 == 0)
        desirable_target = int(index % 4 == 0)
        records.append(
            {
                "pool_address": pool_address,
                "label_state": "organic" if broad_target else "ignored",
                "r_realizable_60s_at_3min": 2.5 if broad_target else 1.2,
                "primary_binary_train": True,
                "primary_binary_target": desirable_target,
                "primary_binary_eval_known": True,
                "vanilla_t3_train": True,
                "vanilla_t3_target": broad_target,
            }
        )
    return pd.DataFrame.from_records(records)


def test_train_sequence_policy_model_exports_score_sidecars(tmp_path: Path) -> None:
    """A small NN-B run should emit model, manifest, scores, and feature frames."""

    pool_addresses = [f"pool-{index}" for index in range(8)]
    tensor_run_id = "nn0_sequence_tensor_for_policy_train_test"
    output_id = "nnb_sequence_policy_train_test"
    _materialize_test_tensor(
        tmp_path,
        output_id=tensor_run_id,
        pool_addresses=pool_addresses,
    )
    label_path = tmp_path / "labels.parquet"
    write_parquet_dataframe(_label_surface(pool_addresses), label_path)

    result = train_sequence_policy_model(
        train_tensor_run_ids=(tensor_run_id,),
        score_tensor_run_ids=(tensor_run_id,),
        label_surface_path=label_path,
        eval_label_surface_paths=(label_path,),
        output_id=output_id,
        config=SequencePolicyConfig(
            embedding_dim=4,
            channels=8,
            block_count=1,
            epochs=2,
            batch_size=4,
            seed=7,
        ),
        ml_lab_root=tmp_path,
    )

    output_root = sequence_policy_run_root(output_id, ml_lab_root=tmp_path)
    assert result.manifest.config.embedding_dim == 4
    assert result.manifest.label_counts["broad"]["positive"] == 4
    assert result.manifest.label_counts["desirable"]["positive"] == 2
    assert (output_root / "model.pt").exists()
    assert (output_root / "preprocessing.json").exists()
    assert result.manifest.payload_file_fingerprints["model_pt"]
    frame = pd.read_parquet(output_root / "scores" / f"{tensor_run_id}.parquet")
    assert len(frame) == 8
    assert {"nn_b_broad_score", "nn_b_desirable_score"}.issubset(frame.columns)
    assert frame["nn_b_broad_score"].between(0, 1).all()
    embed_columns = [
        column for column in frame.columns if column.startswith("nn_b_embed_")
    ]
    assert len(embed_columns) == 4
    assert np.isfinite(frame[embed_columns].to_numpy()).all()
    manifest_payload = json.loads((output_root / "manifest.json").read_text())
    assert manifest_payload["artifact_kind"] == "sequence_policy_model"
    assert manifest_payload["preprocessing"]["imputation_policy"] == (
        "scaled_missing_to_zero_with_observed_mask"
    )
    score_output = manifest_payload["score_outputs"][0]
    feature_manifest = read_manifest(
        feature_frame_manifest_path(
            "dataset_v1",
            score_output["feature_frame_id"],
            ml_lab_root=tmp_path,
        )
    )
    assert isinstance(feature_manifest, FeatureFrameManifest)
    feature_frame = pd.read_parquet(
        feature_frame_data_path(
            "dataset_v1",
            score_output["feature_frame_id"],
            ml_lab_root=tmp_path,
        )
    )
    assert len(feature_frame) == 8
    assert feature_frame["feature_frame_id"].iat[0] == score_output["feature_frame_id"]
    assert "nn_b_broad_score" in feature_frame.columns
    run_manifest = json.loads(
        (tmp_path / "runs" / output_id / "manifest.json").read_text()
    )
    assert run_manifest["artifact_kind"] == "run"
    assert any(
        artifact["artifact_kind"] == "feature_frame"
        for artifact in run_manifest["produced_artifacts"]
    )


def test_train_sequence_policy_model_exports_transformer_sidecars(
    tmp_path: Path,
) -> None:
    """A small NN-C transformer run should emit prefixed scores and diagnostics."""

    pool_addresses = [f"pool-{index}" for index in range(8)]
    tensor_run_id = "nn0_sequence_tensor_for_transformer_policy_test"
    output_id = "nnc_sequence_policy_train_test"
    _materialize_test_tensor(
        tmp_path,
        output_id=tensor_run_id,
        pool_addresses=pool_addresses,
    )
    label_path = tmp_path / "labels.parquet"
    write_parquet_dataframe(_label_surface(pool_addresses), label_path)

    result = train_sequence_policy_model(
        train_tensor_run_ids=(tensor_run_id,),
        score_tensor_run_ids=(tensor_run_id,),
        label_surface_path=label_path,
        eval_label_surface_paths=(label_path,),
        output_id=output_id,
        config=SequencePolicyConfig(
            model_family="tiny_transformer_policy_v1",
            embedding_dim=4,
            channels=8,
            block_count=1,
            attention_heads=2,
            dropout=0.1,
            epochs=2,
            batch_size=4,
            seed=11,
        ),
        ml_lab_root=tmp_path,
    )

    output_root = sequence_policy_run_root(output_id, ml_lab_root=tmp_path)
    assert result.manifest.config.model_family == "tiny_transformer_policy_v1"
    frame = pd.read_parquet(output_root / "scores" / f"{tensor_run_id}.parquet")
    assert {"nn_c_broad_score", "nn_c_desirable_score"}.issubset(frame.columns)
    assert not {"nn_b_broad_score", "nn_b_desirable_score"}.intersection(frame.columns)
    assert frame["nn_c_desirable_score"].between(0, 1).all()
    embed_columns = [
        column for column in frame.columns if column.startswith("nn_c_embed_")
    ]
    attention_columns = [
        column for column in frame.columns if column.startswith("nn_c_pool_attn_")
    ]
    assert len(embed_columns) == 4
    assert len(attention_columns) == 12
    np.testing.assert_allclose(
        frame[attention_columns].sum(axis=1).to_numpy(),
        np.ones(len(frame)),
        rtol=1e-5,
    )
    assert np.isfinite(frame[embed_columns + attention_columns].to_numpy()).all()
    manifest_payload = json.loads((output_root / "manifest.json").read_text())
    assert manifest_payload["score_prefix"] == "nn_c"
    score_output = manifest_payload["score_outputs"][0]
    feature_frame = pd.read_parquet(
        feature_frame_data_path(
            "dataset_v1",
            score_output["feature_frame_id"],
            ml_lab_root=tmp_path,
        )
    )
    assert "nn_c_broad_score" in feature_frame.columns
    assert feature_frame["split_id"].iat[0] == "nn_c_unsplit_score"


def test_train_sequence_policy_model_rejects_duplicate_label_rows(
    tmp_path: Path,
) -> None:
    """The label surface must be pool-grained, not many rows per pool."""

    pool_addresses = [f"pool-{index}" for index in range(8)]
    tensor_run_id = "nn0_sequence_tensor_for_policy_duplicate_label_test"
    _materialize_test_tensor(
        tmp_path,
        output_id=tensor_run_id,
        pool_addresses=pool_addresses,
    )
    labels = pd.concat(
        [_label_surface(pool_addresses), _label_surface(pool_addresses[:1])],
        ignore_index=True,
    )
    label_path = tmp_path / "duplicate_labels.parquet"
    write_parquet_dataframe(labels, label_path)

    with pytest.raises(SequencePolicyTrainingError, match="duplicate pool_address"):
        train_sequence_policy_model(
            train_tensor_run_ids=(tensor_run_id,),
            score_tensor_run_ids=(tensor_run_id,),
            label_surface_path=label_path,
            output_id="nnb_sequence_policy_duplicate_label_test",
            config=SequencePolicyConfig(
                embedding_dim=4,
                channels=8,
                block_count=1,
                epochs=1,
            ),
            ml_lab_root=tmp_path,
        )


def test_train_sequence_policy_model_cli_smoke(tmp_path: Path) -> None:
    """The CLI should run a minimal NN-B smoke and print output rows."""

    pool_addresses = [f"pool-{index}" for index in range(8)]
    tensor_run_id = "nn0_sequence_tensor_for_policy_cli_test"
    output_id = "nnb_sequence_policy_cli_test"
    _materialize_test_tensor(
        tmp_path,
        output_id=tensor_run_id,
        pool_addresses=pool_addresses,
    )
    label_path = tmp_path / "labels.parquet"
    write_parquet_dataframe(_label_surface(pool_addresses), label_path)

    assert (
        train_sequence_policy_model_main(
            [
                "--train-tensor-run-id",
                tensor_run_id,
                "--label-surface",
                str(label_path),
                "--output-id",
                output_id,
                "--embedding-dim",
                "4",
                "--channels",
                "8",
                "--block-count",
                "1",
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
        / "sequence_policy_model"
        / "scores"
        / f"{tensor_run_id}.parquet"
    ).exists()
