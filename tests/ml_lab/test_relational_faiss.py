"""Focused tests for the Run 4B FAISS backend."""

from __future__ import annotations

import importlib

import numpy as np
import pandas as pd
import pytest

import dev.ml_lab.lib.relational_faiss as relational_faiss_lib
from dev.ml_lab.lib.relational_runtime import (
    RelationalRuntimeError,
    apply_fitted_relational_runtime_features,
    fit_and_apply_relational_runtime_features,
    fitted_relational_states_payload,
    load_fitted_relational_states,
)
from dev.ml_lab.lib.specs.relational import RelationalRuntimeFeatureSpec
from dev.ml_lab.lib.specs.tasks import TaskSpec


def _stage_frame() -> pd.DataFrame:
    """Return a simple frame with non-degenerate neighbor structure."""

    return pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "split": "train",
                "feature_a": 0.0,
                "feature_b": 0.0,
                "scam_flag": 0.0,
            },
            {
                "pool_address": "pool_b",
                "split": "train",
                "feature_a": 1.0,
                "feature_b": 0.0,
                "scam_flag": 0.0,
            },
            {
                "pool_address": "pool_c",
                "split": "train",
                "feature_a": 3.0,
                "feature_b": 0.0,
                "scam_flag": 1.0,
            },
            {
                "pool_address": "pool_d",
                "split": "validation",
                "feature_a": 0.2,
                "feature_b": 0.0,
                "scam_flag": 0.0,
            },
            {
                "pool_address": "pool_e",
                "split": "test",
                "feature_a": 2.8,
                "feature_b": 0.0,
                "scam_flag": 1.0,
            },
        ]
    )


def _faiss_transform(*, k: int = 2) -> RelationalRuntimeFeatureSpec:
    """Return one valid FAISS relational declaration."""

    return RelationalRuntimeFeatureSpec.model_validate(
        {
            "transform_id": "trader_faiss_v1",
            "method": "faiss_neighbor_features",
            "input_columns": ["feature_a", "feature_b"],
            "params": {
                "backend": "flat",
                "distance_metric": "l2",
                "input_scaling": "zscore_train_only",
                "k": k,
                "self_exclusion": True,
            },
            "output_columns": [
                {
                    "name": "mean_neighbor_distance",
                    "kind": "mean_neighbor_distance",
                },
                {
                    "name": "local_density",
                    "kind": "local_density",
                },
            ],
            "sidecar": {
                "kind": "retrieval_rows",
                "sink": "run_local",
                "label_field": "scam_flag",
            },
        }
    )


def _buy_binary_task() -> TaskSpec:
    """Return a buy-binary task that reuses the canonical winner threshold."""

    return TaskSpec(
        task_id="buy_binary",
        title="Buy Binary",
        framing="discriminator",
        supervision_mode="supervised",
        label_role="target",
        target_kind="binary",
        label_view_id="labels_v1",
        label_fields=["r_realizable"],
        target_field="r_realizable",
        target_definition="r_realizable >= 2.0",
        default_output_kind="binary_score",
        primary_metric="roc_auc",
        evaluation_metrics=["roc_auc"],
    )


def _faiss_neighbor_ratio_transform(
    *,
    label_field: str | None = None,
    target_task_id: str | None = None,
    k: int = 1,
) -> RelationalRuntimeFeatureSpec:
    """Return one FAISS transform that emits a label-conditioned neighbor ratio."""

    output_column: dict[str, object] = {
        "name": "neighbor_signal",
        "kind": "neighbor_label_ratio",
    }
    sidecar: dict[str, object] = {
        "kind": "retrieval_rows",
        "sink": "run_local",
    }
    if label_field is not None:
        output_column["label_field"] = label_field
        sidecar["label_field"] = label_field
    if target_task_id is not None:
        output_column["target_task_id"] = target_task_id
        sidecar["target_task_id"] = target_task_id

    return RelationalRuntimeFeatureSpec.model_validate(
        {
            "transform_id": "winner_faiss_v1",
            "method": "faiss_neighbor_features",
            "input_columns": ["feature_a", "feature_b"],
            "params": {
                "backend": "flat",
                "distance_metric": "l2",
                "input_scaling": "zscore_train_only",
                "k": k,
                "self_exclusion": True,
            },
            "output_columns": [output_column],
            "sidecar": sidecar,
        }
    )


def test_relational_runtime_materializes_faiss_features_and_replays_saved_state() -> (
    None
):
    """FAISS should materialize distance features and replay cleanly from saved state."""

    stage_frame = _stage_frame()
    prepared_runtime = fit_and_apply_relational_runtime_features(
        stage_frame,
        fit_frame=stage_frame.loc[stage_frame["split"] == "train"].copy(),
        feature_columns=["feature_a", "feature_b"],
        transform_specs=[_faiss_transform()],
        fit_population_label="train",
        producer_code_fingerprint="producer_fp_v1",
    )

    assert prepared_runtime.relational_state_fingerprint is not None
    assert prepared_runtime.stage_feature_columns == (
        "feature_a",
        "feature_b",
        "mean_neighbor_distance",
        "local_density",
    )
    assert prepared_runtime.audit_only_columns == tuple()
    assert len(prepared_runtime.sidecar_frames) == 1
    sidecar_frame = prepared_runtime.sidecar_frames[0].frame
    assert not sidecar_frame.empty
    assert (
        prepared_runtime.fitted_states[0].backend_payload["index_kind"] == "IndexFlatL2"
    )
    assert {
        "neighbor_pool_address",
        "neighbor_distance",
        "neighbor_rank",
        "scam_flag",
        "neighbor_scam_flag",
    }.issubset(sidecar_frame.columns)

    replay_runtime = apply_fitted_relational_runtime_features(
        stage_frame,
        fitted_states=load_fitted_relational_states(
            fitted_relational_states_payload(prepared_runtime.fitted_states)
        ),
        feature_columns=["feature_a", "feature_b"],
        producer_code_fingerprint="producer_fp_v1",
    )

    output_columns = ["mean_neighbor_distance", "local_density"]
    assert replay_runtime.relational_state_fingerprint == (
        prepared_runtime.relational_state_fingerprint
    )
    assert np.allclose(
        prepared_runtime.transformed_stage_frame.loc[:, output_columns].to_numpy(
            dtype=float
        ),
        replay_runtime.transformed_stage_frame.loc[:, output_columns].to_numpy(
            dtype=float
        ),
    )


def test_faiss_sidecar_self_excludes_query_pool() -> None:
    """FAISS retrieval rows should never include the query row as its own neighbor."""

    stage_frame = _stage_frame()
    prepared_runtime = fit_and_apply_relational_runtime_features(
        stage_frame,
        fit_frame=stage_frame.loc[stage_frame["split"] == "train"].copy(),
        feature_columns=["feature_a", "feature_b"],
        transform_specs=[_faiss_transform()],
        fit_population_label="train",
        producer_code_fingerprint="producer_fp_v1",
    )

    sidecar_frame = prepared_runtime.sidecar_frames[0].frame
    assert not (
        sidecar_frame["pool_address"].astype(str)
        == sidecar_frame["neighbor_pool_address"].astype(str)
    ).any()


def test_relational_runtime_requires_faiss_on_the_live_execution_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FAISS runtime should fail closed if the live backend is unavailable."""

    stage_frame = _stage_frame()
    monkeypatch.setattr(relational_faiss_lib, "_faiss_module", None)
    monkeypatch.setattr(
        relational_faiss_lib.importlib,
        "import_module",
        lambda name: (_ for _ in ()).throw(ImportError(name)),
    )

    with pytest.raises(RelationalRuntimeError, match="faiss-cpu is not available"):
        fit_and_apply_relational_runtime_features(
            stage_frame,
            fit_frame=stage_frame.loc[stage_frame["split"] == "train"].copy(),
            feature_columns=["feature_a", "feature_b"],
            transform_specs=[_faiss_transform()],
            fit_population_label="train",
            producer_code_fingerprint="producer_fp_v1",
        )


def test_relational_faiss_module_stays_lazy_until_backend_execution() -> None:
    """Importing the helper module alone should not eagerly bind the FAISS module."""

    reloaded_module = importlib.reload(relational_faiss_lib)

    assert reloaded_module._faiss_module is None


def test_faiss_local_density_is_reciprocal_of_mean_neighbor_distance() -> None:
    """Local density should stay the reciprocal of mean neighbor distance."""

    stage_frame = _stage_frame()
    prepared_runtime = fit_and_apply_relational_runtime_features(
        stage_frame,
        fit_frame=stage_frame.loc[stage_frame["split"] == "train"].copy(),
        feature_columns=["feature_a", "feature_b"],
        transform_specs=[_faiss_transform()],
        fit_population_label="train",
        producer_code_fingerprint="producer_fp_v1",
    )

    transformed_frame = prepared_runtime.transformed_stage_frame
    expected_density = 1.0 / np.maximum(
        transformed_frame["mean_neighbor_distance"].to_numpy(dtype=float),
        1e-12,
    )
    assert np.allclose(
        transformed_frame["local_density"].to_numpy(dtype=float),
        expected_density,
    )


def test_relational_runtime_rejects_fit_row_count_degenerate_faiss_requests() -> None:
    """FAISS should fail closed when k reaches the fit row count."""

    stage_frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "split": "train",
                "feature_a": 1.0,
                "feature_b": 0.0,
                "scam_flag": 0.0,
            },
            {
                "pool_address": "pool_b",
                "split": "validation",
                "feature_a": 2.0,
                "feature_b": 0.0,
                "scam_flag": 1.0,
            },
        ]
    )

    with pytest.raises(RelationalRuntimeError, match="fit_row_count"):
        fit_and_apply_relational_runtime_features(
            stage_frame,
            fit_frame=stage_frame.loc[stage_frame["split"] == "train"].copy(),
            feature_columns=["feature_a"],
            transform_specs=[_faiss_transform(k=1)],
            fit_population_label="train",
            producer_code_fingerprint="producer_fp_v1",
        )


def test_relational_runtime_filters_null_label_field_fit_rows_for_faiss_ratio() -> None:
    """FAISS should build label-conditioned archives from the labeled subset only."""

    stage_frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "split": "train",
                "feature_a": 0.0,
                "feature_b": 0.0,
                "scam_flag": 0.0,
            },
            {
                "pool_address": "pool_b",
                "split": "train",
                "feature_a": 1.0,
                "feature_b": 0.0,
                "scam_flag": pd.NA,
            },
            {
                "pool_address": "pool_c",
                "split": "train",
                "feature_a": 3.0,
                "feature_b": 0.0,
                "scam_flag": 1.0,
            },
            {
                "pool_address": "pool_d",
                "split": "validation",
                "feature_a": 0.2,
                "feature_b": 0.0,
                "scam_flag": 0.0,
            },
            {
                "pool_address": "pool_e",
                "split": "test",
                "feature_a": 2.8,
                "feature_b": 0.0,
                "scam_flag": 1.0,
            },
        ]
    )
    transform = RelationalRuntimeFeatureSpec.model_validate(
        {
            "transform_id": "trader_faiss_ratio_v1",
            "method": "faiss_neighbor_features",
            "input_columns": ["feature_a", "feature_b"],
            "params": {
                "backend": "flat",
                "distance_metric": "l2",
                "input_scaling": "zscore_train_only",
                "k": 1,
                "self_exclusion": True,
            },
            "output_columns": [
                {
                    "name": "neighbor_scam_ratio",
                    "kind": "neighbor_label_ratio",
                    "label_field": "scam_flag",
                }
            ],
            "sidecar": {
                "kind": "retrieval_rows",
                "sink": "run_local",
                "label_field": "scam_flag",
            },
        }
    )

    prepared_runtime = fit_and_apply_relational_runtime_features(
        stage_frame,
        fit_frame=stage_frame.loc[stage_frame["split"] == "train"].copy(),
        feature_columns=["feature_a", "feature_b"],
        transform_specs=[transform],
        fit_population_label="train",
        producer_code_fingerprint="producer_fp_v1",
    )

    transformed_frame = prepared_runtime.transformed_stage_frame.set_index(
        "pool_address",
        drop=False,
    )
    assert transformed_frame.loc["pool_d", "neighbor_scam_ratio"] == pytest.approx(0.0)
    assert transformed_frame.loc["pool_e", "neighbor_scam_ratio"] == pytest.approx(1.0)

    fitted_state = prepared_runtime.fitted_states[0]
    assert fitted_state.params_summary["requested_fit_row_count"] == 3
    assert fitted_state.params_summary["eligible_fit_row_count"] == 2
    assert fitted_state.params_summary["excluded_fit_row_count"] == 1
    assert fitted_state.params_summary["archive_row_count"] == 2
    assert fitted_state.params_summary["label_source_kind"] == "label_field"

    sidecar_frame = prepared_runtime.sidecar_frames[0].frame
    assert "pool_b" not in set(sidecar_frame["neighbor_pool_address"].astype(str))
    assert sidecar_frame["relational_fit_requested_row_count"].eq(3).all()
    assert sidecar_frame["relational_fit_eligible_row_count"].eq(2).all()
    assert sidecar_frame["relational_fit_excluded_row_count"].eq(1).all()
    assert sidecar_frame["relational_archive_row_count"].eq(2).all()
    assert sidecar_frame["label_source_kind"].dropna().eq("label_field").all()


def test_relational_runtime_handles_missing_faiss_inputs_with_fit_local_fill_state() -> (
    None
):
    """FAISS should learn fill values on the fit population before scaling/indexing."""

    stage_frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "split": "train",
                "feature_a": np.nan,
                "feature_b": np.nan,
                "scam_flag": 0.0,
            },
            {
                "pool_address": "pool_b",
                "split": "train",
                "feature_a": 1.0,
                "feature_b": np.nan,
                "scam_flag": 0.0,
            },
            {
                "pool_address": "pool_c",
                "split": "train",
                "feature_a": 3.0,
                "feature_b": np.nan,
                "scam_flag": 1.0,
            },
            {
                "pool_address": "pool_d",
                "split": "validation",
                "feature_a": np.nan,
                "feature_b": np.nan,
                "scam_flag": 1.0,
            },
        ]
    )

    prepared_runtime = fit_and_apply_relational_runtime_features(
        stage_frame,
        fit_frame=stage_frame.loc[stage_frame["split"] == "train"].copy(),
        feature_columns=["feature_a", "feature_b"],
        transform_specs=[_faiss_transform()],
        fit_population_label="train",
        producer_code_fingerprint="producer_fp_v1",
    )

    transformed_frame = prepared_runtime.transformed_stage_frame
    assert not transformed_frame["mean_neighbor_distance"].isna().any()
    assert not transformed_frame["local_density"].isna().any()

    fitted_state = prepared_runtime.fitted_states[0]
    assert fitted_state.scaling_state is not None
    assert fitted_state.scaling_state["all_null_columns"] == ["feature_b"]
    fill_values = fitted_state.scaling_state["fill_values"]
    assert fill_values["feature_a"] == 2.0
    assert fill_values["feature_b"] == 0.0


def test_relational_runtime_filters_null_fit_rows_for_raw_label_faiss_sources() -> None:
    """Raw-label FAISS sources should build the archive from labeled fit rows only."""

    stage_frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "split": "train",
                "feature_a": 0.0,
                "feature_b": 0.0,
                "scam_flag": 1.0,
            },
            {
                "pool_address": "pool_b",
                "split": "train",
                "feature_a": 0.4,
                "feature_b": 0.0,
                "scam_flag": 0.0,
            },
            {
                "pool_address": "pool_c",
                "split": "train",
                "feature_a": 5.0,
                "feature_b": 0.0,
                "scam_flag": np.nan,
            },
            {
                "pool_address": "pool_d",
                "split": "validation",
                "feature_a": 0.1,
                "feature_b": 0.0,
                "scam_flag": 1.0,
            },
        ]
    )

    prepared_runtime = fit_and_apply_relational_runtime_features(
        stage_frame,
        fit_frame=stage_frame.loc[stage_frame["split"] == "train"].copy(),
        feature_columns=["feature_a", "feature_b"],
        transform_specs=[_faiss_neighbor_ratio_transform(label_field="scam_flag")],
        fit_population_label="train",
        producer_code_fingerprint="producer_fp_v1",
    )

    fitted_state = prepared_runtime.fitted_states[0]
    sidecar_frame = prepared_runtime.sidecar_frames[0].frame

    assert not prepared_runtime.transformed_stage_frame["neighbor_signal"].isna().any()
    assert fitted_state.label_field == "scam_flag"
    assert fitted_state.target_task_id is None
    assert fitted_state.fit_row_count == 3
    assert fitted_state.params_summary["requested_fit_row_count"] == 3
    assert fitted_state.params_summary["eligible_fit_row_count"] == 2
    assert fitted_state.params_summary["excluded_fit_row_count"] == 1
    assert fitted_state.params_summary["archive_row_count"] == 2
    assert fitted_state.params_summary["label_source_kind"] == "label_field"
    assert sidecar_frame[
        "relational_fit_requested_row_count"
    ].dropna().unique().tolist() == [3]
    assert sidecar_frame[
        "relational_fit_eligible_row_count"
    ].dropna().unique().tolist() == [2]
    assert sidecar_frame[
        "relational_fit_excluded_row_count"
    ].dropna().unique().tolist() == [1]
    assert sidecar_frame["relational_archive_row_count"].dropna().unique().tolist() == [
        2
    ]
    assert sidecar_frame["label_source_kind"].dropna().unique().tolist() == [
        "label_field"
    ]


def test_relational_runtime_supports_task_target_faiss_sources_and_replay() -> None:
    """Task-derived FAISS sources should preserve nulls and replay from saved state."""

    task = _buy_binary_task()
    tasks_by_head = {"buy_binary": task}
    stage_frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "split": "train",
                "feature_a": 0.0,
                "feature_b": 0.0,
                "r_realizable": 3.0,
            },
            {
                "pool_address": "pool_b",
                "split": "train",
                "feature_a": 0.4,
                "feature_b": 0.0,
                "r_realizable": 1.0,
            },
            {
                "pool_address": "pool_c",
                "split": "train",
                "feature_a": 5.0,
                "feature_b": 0.0,
                "r_realizable": np.nan,
            },
            {
                "pool_address": "pool_d",
                "split": "validation",
                "feature_a": 0.1,
                "feature_b": 0.0,
                "r_realizable": 4.0,
            },
            {
                "pool_address": "pool_e",
                "split": "test",
                "feature_a": 0.3,
                "feature_b": 0.0,
                "r_realizable": np.nan,
            },
        ]
    )

    prepared_runtime = fit_and_apply_relational_runtime_features(
        stage_frame,
        fit_frame=stage_frame.loc[stage_frame["split"] == "train"].copy(),
        feature_columns=["feature_a", "feature_b"],
        transform_specs=[
            _faiss_neighbor_ratio_transform(target_task_id=task.task_id, k=1)
        ],
        fit_population_label="train",
        producer_code_fingerprint="producer_fp_v1",
        tasks_by_head=tasks_by_head,
    )

    fitted_state = prepared_runtime.fitted_states[0]
    sidecar_frame = prepared_runtime.sidecar_frames[0].frame.set_index("pool_address")
    transformed_frame = prepared_runtime.transformed_stage_frame.set_index(
        "pool_address"
    )

    assert fitted_state.label_field is None
    assert fitted_state.target_task_id == task.task_id
    assert fitted_state.fit_row_count == 3
    assert fitted_state.params_summary["requested_fit_row_count"] == 3
    assert fitted_state.params_summary["eligible_fit_row_count"] == 2
    assert fitted_state.params_summary["excluded_fit_row_count"] == 1
    assert fitted_state.params_summary["archive_row_count"] == 2
    assert fitted_state.params_summary["label_source_kind"] == "task_target"
    assert transformed_frame.loc["pool_d", "neighbor_signal"] == pytest.approx(1.0)
    assert transformed_frame.loc["pool_e", "neighbor_signal"] == pytest.approx(0.0)
    assert sidecar_frame.loc["pool_a", "query_target_value"] == pytest.approx(1.0)
    assert sidecar_frame.loc["pool_b", "query_target_value"] == pytest.approx(0.0)
    assert pd.isna(sidecar_frame.loc["pool_c", "query_target_value"])
    assert sidecar_frame.loc["pool_d", "neighbor_target_value"] == pytest.approx(1.0)
    assert sidecar_frame.loc["pool_e", "neighbor_target_value"] == pytest.approx(0.0)

    replay_runtime = apply_fitted_relational_runtime_features(
        stage_frame,
        fitted_states=load_fitted_relational_states(
            fitted_relational_states_payload(prepared_runtime.fitted_states)
        ),
        feature_columns=["feature_a", "feature_b"],
        producer_code_fingerprint="producer_fp_v1",
        tasks_by_head=tasks_by_head,
    )

    assert np.allclose(
        prepared_runtime.transformed_stage_frame[["neighbor_signal"]].to_numpy(
            dtype=float
        ),
        replay_runtime.transformed_stage_frame[["neighbor_signal"]].to_numpy(
            dtype=float
        ),
    )
