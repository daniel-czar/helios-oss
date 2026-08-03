"""Tests for strict T3 sequence-tensor materialization."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from dev.ml_lab.lib.bootstrap_common import write_json_file, write_parquet_dataframe
from dev.ml_lab.lib.paths import (
    dataset_export_table_file_path,
    representation_pool_data_path,
)
from dev.ml_lab.lib.sequence_tensors import (
    DEFAULT_SEQUENCE_FEATURES,
    SequenceFeatureSpec,
    SequenceTensorMaterializationError,
    build_pool_sequence_tensor,
    materialize_sequence_tensor,
)
from dev.ml_lab.scripts.materialize_sequence_tensor import (
    main as materialize_sequence_tensor_main,
)


def _pool_frame(*, pool_address: str = "pool-a", rows: int = 12) -> pd.DataFrame:
    """Return one synthetic dense 15s per-pool frame."""

    created_time = pd.Timestamp("2026-05-20T00:00:00Z")
    records: list[dict[str, object]] = []
    for index in range(rows):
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
                "swap_count": index + 1,
                "unique_traders": index + 2,
                "volume_usd": float(index + 3),
                "buy_volume_usd": float(index + 4),
                "sell_volume_usd": float(index + 1),
                "closing_price": 1.0 + (index * 0.1),
                "liquidity_usd": 1000.0 + index,
                "liquidity_usd_locf": 2000.0 + index,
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
    """Write minimal export and representation inputs for tensor tests."""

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


def test_pool_sequence_tensor_excludes_post_t3_windows() -> None:
    """A post-T3 row must not enter the emitted 12-window tensor."""

    frame = _pool_frame(rows=13)
    tensor = build_pool_sequence_tensor(frame, pool_address="pool-a")

    assert tensor.tensor.shape == (12, len(DEFAULT_SEQUENCE_FEATURES))
    assert tensor.window_observed_mask.tolist() == [True] * 12
    assert tensor.post_cutoff_row_count == 1
    assert tensor.window_end_values[-1] == "2026-05-20T00:03:00+00:00"


def test_pool_sequence_tensor_rejects_incomplete_windows_by_default() -> None:
    """Incomplete T3 windows are rejected unless explicitly allowed."""

    frame = _pool_frame(rows=11)

    with pytest.raises(SequenceTensorMaterializationError, match="expected 12"):
        build_pool_sequence_tensor(frame, pool_address="pool-a")


def test_pool_sequence_tensor_rejects_irregular_t3_cadence() -> None:
    """T3 rows must keep 15s cadence, not merely have count 12."""

    frame = _pool_frame(rows=12)
    created_time = pd.Timestamp("2026-05-20T00:00:00Z")
    frame.loc[4, "window_end"] = (created_time + pd.Timedelta(seconds=80)).isoformat()

    with pytest.raises(SequenceTensorMaterializationError, match="non-15s"):
        build_pool_sequence_tensor(frame, pool_address="pool-a")


def test_pool_sequence_tensor_preserves_missing_masks_when_allowed() -> None:
    """Allowed incomplete windows should be padded with masks, not coerced."""

    frame = _pool_frame(rows=11)
    tensor = build_pool_sequence_tensor(
        frame,
        pool_address="pool-a",
        allow_incomplete_windows=True,
    )

    assert tensor.tensor.shape == (12, len(DEFAULT_SEQUENCE_FEATURES))
    assert tensor.window_observed_mask.tolist() == ([True] * 11) + [False]
    assert np.isnan(tensor.tensor[-1]).all()


def test_pool_sequence_tensor_prefers_liquidity_locf_source() -> None:
    """Default liquidity should use LOCF state when present."""

    frame = _pool_frame(rows=12)
    tensor = build_pool_sequence_tensor(frame, pool_address="pool-a")

    assert tensor.source_columns_by_feature[6] == "liquidity_usd_locf"
    assert tensor.tensor[0, 6] == pytest.approx(np.log1p(2000.0))


def test_pool_sequence_tensor_requires_closed_window_source_columns() -> None:
    """Default activity features must not silently fall back to snapshot aliases."""

    frame = _pool_frame(rows=12).rename(
        columns={"unique_traders": "unique_traders_15s"}
    )

    with pytest.raises(SequenceTensorMaterializationError, match="unique_traders"):
        build_pool_sequence_tensor(frame, pool_address="pool-a")


def test_materialize_sequence_tensor_records_manifest_and_feature_order(
    tmp_path: Path,
) -> None:
    """Materialization should write tensor payloads and stable feature order."""

    dataset_id = "dataset_v1"
    export_id = "export_v1"
    representation_id = "dense_grid_15s_v1"
    output_id = "nn0_sequence_tensor_test"
    _write_minimal_export(
        tmp_path,
        dataset_id=dataset_id,
        export_id=export_id,
        representation_id=representation_id,
        pool_addresses=["pool-a", "pool-b"],
    )

    result = materialize_sequence_tensor(
        dataset_id=dataset_id,
        export_id=export_id,
        representation_id=representation_id,
        output_id=output_id,
        ml_lab_root=tmp_path,
    )

    output_root = result.output_root
    assert result.manifest.tensor_shape == (2, 12, len(DEFAULT_SEQUENCE_FEATURES))
    assert result.manifest.feature_names == tuple(
        feature.name for feature in DEFAULT_SEQUENCE_FEATURES
    )
    assert (output_root / "tensor.npz").exists()
    payload = np.load(output_root / "tensor.npz")
    assert payload["X"].shape == (2, 12, len(DEFAULT_SEQUENCE_FEATURES))
    feature_index = json.loads((output_root / "feature_index.json").read_text())
    assert feature_index["features"][0]["name"] == "swap_count_log1p"
    run_manifest = json.loads(
        (tmp_path / "runs" / output_id / "manifest.json").read_text()
    )
    assert run_manifest["artifact_kind"] == "run"
    assert run_manifest["produced_artifacts"][0]["canonical_path"].endswith(
        "sequence_tensor/manifest.json"
    )
    assert run_manifest["consumed_artifacts"][1]["artifact_fingerprint"] == (
        "representation-fingerprint"
    )
    assert result.manifest.payload_file_fingerprints["tensor_npz"]
    assert result.manifest.source_representation_fingerprint == (
        "representation-fingerprint"
    )


def test_materialize_sequence_tensor_cli_smoke(tmp_path: Path) -> None:
    """The CLI should materialize the same run artifact shape."""

    dataset_id = "dataset_v1"
    export_id = "export_v1"
    representation_id = "dense_grid_15s_v1"
    output_id = "nn0_sequence_tensor_cli_test"
    _write_minimal_export(
        tmp_path,
        dataset_id=dataset_id,
        export_id=export_id,
        representation_id=representation_id,
        pool_addresses=["pool-a"],
    )

    assert (
        materialize_sequence_tensor_main(
            [
                "--dataset",
                dataset_id,
                "--export",
                export_id,
                "--representation-id",
                representation_id,
                "--output-id",
                output_id,
                "--ml-lab-root",
                str(tmp_path),
            ]
        )
        == 0
    )
    manifest = json.loads(
        (
            tmp_path / "runs" / output_id / "sequence_tensor" / "manifest.json"
        ).read_text()
    )
    assert manifest["tensor_shape"] == [1, 12, len(DEFAULT_SEQUENCE_FEATURES)]
    assert manifest["payload_file_fingerprints"]["tensor_npz"]


def test_materialize_sequence_tensor_loads_feature_config(tmp_path: Path) -> None:
    """A JSON feature config should control emitted feature order."""

    dataset_id = "dataset_v1"
    export_id = "export_v1"
    representation_id = "dense_grid_15s_v1"
    output_id = "nn0_sequence_tensor_feature_config_test"
    feature_config = tmp_path / "feature_config.json"
    feature_config.write_text(
        json.dumps(
            [
                SequenceFeatureSpec(
                    name="price_only",
                    source_columns=("closing_price",),
                ).model_dump(mode="json")
            ]
        ),
        encoding="utf-8",
    )
    _write_minimal_export(
        tmp_path,
        dataset_id=dataset_id,
        export_id=export_id,
        representation_id=representation_id,
        pool_addresses=["pool-a"],
    )

    assert (
        materialize_sequence_tensor_main(
            [
                "--dataset",
                dataset_id,
                "--export",
                export_id,
                "--representation-id",
                representation_id,
                "--output-id",
                output_id,
                "--feature-config",
                str(feature_config),
                "--ml-lab-root",
                str(tmp_path),
            ]
        )
        == 0
    )
    payload = np.load(tmp_path / "runs" / output_id / "sequence_tensor" / "tensor.npz")
    assert payload["X"].shape == (1, 12, 1)


def test_materialize_sequence_tensor_fails_closed_on_skipped_pools(
    tmp_path: Path,
) -> None:
    """Skipped pools should fail closed unless explicitly allowed."""

    dataset_id = "dataset_v1"
    export_id = "export_v1"
    representation_id = "dense_grid_15s_v1"
    _write_minimal_export(
        tmp_path,
        dataset_id=dataset_id,
        export_id=export_id,
        representation_id=representation_id,
        pool_addresses=["pool-a", "pool-b"],
    )
    representation_pool_data_path(
        dataset_id,
        export_id,
        representation_id,
        "pool-b",
        ml_lab_root=tmp_path,
    ).unlink()

    with pytest.raises(SequenceTensorMaterializationError, match="denominator"):
        materialize_sequence_tensor(
            dataset_id=dataset_id,
            export_id=export_id,
            representation_id=representation_id,
            output_id="nn0_sequence_tensor_skip_fail_test",
            ml_lab_root=tmp_path,
        )


def test_materialize_sequence_tensor_allows_explicit_skipped_pools(
    tmp_path: Path,
) -> None:
    """Exploratory runs can explicitly allow skipped pools."""

    dataset_id = "dataset_v1"
    export_id = "export_v1"
    representation_id = "dense_grid_15s_v1"
    _write_minimal_export(
        tmp_path,
        dataset_id=dataset_id,
        export_id=export_id,
        representation_id=representation_id,
        pool_addresses=["pool-a", "pool-b"],
    )
    representation_pool_data_path(
        dataset_id,
        export_id,
        representation_id,
        "pool-b",
        ml_lab_root=tmp_path,
    ).unlink()

    result = materialize_sequence_tensor(
        dataset_id=dataset_id,
        export_id=export_id,
        representation_id=representation_id,
        output_id="nn0_sequence_tensor_skip_allowed_test",
        allow_skipped_pools=True,
        ml_lab_root=tmp_path,
    )

    assert result.manifest.tensor_shape == (1, 12, len(DEFAULT_SEQUENCE_FEATURES))
    summary = json.loads((result.output_root / "summary.json").read_text())
    assert summary["skipped_missing_representation_count"] == 1


def test_materialize_sequence_tensor_rejects_cutoff_window_mismatch(
    tmp_path: Path,
) -> None:
    """Expected windows must match cutoff minutes and representation cadence."""

    dataset_id = "dataset_v1"
    export_id = "export_v1"
    representation_id = "dense_grid_15s_v1"
    _write_minimal_export(
        tmp_path,
        dataset_id=dataset_id,
        export_id=export_id,
        representation_id=representation_id,
        pool_addresses=["pool-a"],
    )

    with pytest.raises(SequenceTensorMaterializationError, match="expected_windows"):
        materialize_sequence_tensor(
            dataset_id=dataset_id,
            export_id=export_id,
            representation_id=representation_id,
            output_id="nn0_sequence_tensor_bad_window_contract_test",
            expected_windows=11,
            ml_lab_root=tmp_path,
        )


def test_materialize_sequence_tensor_cli_reports_bad_feature_config(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Bad feature config errors should return argparse-style code 2."""

    feature_config = tmp_path / "bad_feature_config.json"
    feature_config.write_text("{not-json", encoding="utf-8")

    with pytest.raises(SystemExit) as exc_info:
        materialize_sequence_tensor_main(
            [
                "--dataset",
                "dataset_v1",
                "--export",
                "export_v1",
                "--output-id",
                "nn0_bad_config",
                "--feature-config",
                str(feature_config),
                "--ml-lab-root",
                str(tmp_path),
            ]
        )

    assert exc_info.value.code == 2
    assert "invalid JSON feature config" in capsys.readouterr().err
