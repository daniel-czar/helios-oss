"""Focused tests for the Run 3 relational runtime contract."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from dev.ml_lab.lib.preprocessing import resolved_preprocessing_contract
from dev.ml_lab.lib.relational_runtime import (
    RelationalRuntimeError,
    apply_fitted_relational_runtime_features,
    fit_and_apply_relational_runtime_features,
    fitted_relational_states_payload,
    load_fitted_relational_states,
)
from dev.ml_lab.lib.specs.common import PredictionHeadSpec, TrainingPolicySpec
from dev.ml_lab.lib.specs.features import PreprocessingPolicySpec
from dev.ml_lab.lib.specs.models import ModelSpec
from dev.ml_lab.lib.specs.relational import (
    RelationalOutputColumnSpec,
    RelationalRuntimeFeatureSpec,
)
from dev.ml_lab.lib.specs.tasks import TaskSpec
from dev.ml_lab.lib.training import execute_training_policy


def _stage_frame() -> pd.DataFrame:
    """Return a simple frame with separated K-means structure."""

    return pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "split": "train",
                "feature_a": 1.0,
                "feature_b": 1.0,
                "outcome": 0.0,
            },
            {
                "pool_address": "pool_b",
                "split": "train",
                "feature_a": 1.4,
                "feature_b": 0.9,
                "outcome": 0.0,
            },
            {
                "pool_address": "pool_c",
                "split": "train",
                "feature_a": 9.5,
                "feature_b": 10.0,
                "outcome": 1.0,
            },
            {
                "pool_address": "pool_d",
                "split": "train",
                "feature_a": 10.3,
                "feature_b": 9.7,
                "outcome": 1.0,
            },
            {
                "pool_address": "pool_e",
                "split": "validation",
                "feature_a": 1.2,
                "feature_b": 1.1,
                "outcome": 0.0,
            },
            {
                "pool_address": "pool_f",
                "split": "test",
                "feature_a": 9.8,
                "feature_b": 9.9,
                "outcome": 1.0,
            },
        ]
    )


def _kmeans_transform(
    *,
    n_clusters: int = 2,
    input_scaling: str = "zscore_train_only",
) -> RelationalRuntimeFeatureSpec:
    """Return one valid K-means relational declaration."""

    return RelationalRuntimeFeatureSpec.model_validate(
        {
            "transform_id": "trader_kmeans_v1",
            "method": "kmeans_centroid_features",
            "input_columns": ["feature_a", "feature_b"],
            "params": {
                "n_clusters": n_clusters,
                "random_state": 42,
                "input_scaling": input_scaling,
            },
            "output_columns": [
                {
                    "name": "kmeans_nearest_distance",
                    "kind": "nearest_centroid_distance",
                },
                {
                    "name": "kmeans_margin",
                    "kind": "centroid_margin",
                },
                {
                    "name_prefix": "kmeans_centroid_dist",
                    "kind": "centroid_distance_vector",
                },
                {
                    "name": "kmeans_cluster_id",
                    "kind": "cluster_label",
                    "output_mode": "audit_only",
                },
            ],
        }
    )


def _faiss_stage_frame() -> pd.DataFrame:
    """Return a simple frame with non-degenerate FAISS neighbor structure."""

    return pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "split": "train",
                "feature_a": 0.0,
                "feature_b": 0.0,
            },
            {
                "pool_address": "pool_b",
                "split": "train",
                "feature_a": 1.0,
                "feature_b": 0.0,
            },
            {
                "pool_address": "pool_c",
                "split": "train",
                "feature_a": 3.0,
                "feature_b": 0.0,
            },
            {
                "pool_address": "pool_d",
                "split": "validation",
                "feature_a": 0.2,
                "feature_b": 0.0,
            },
            {
                "pool_address": "pool_e",
                "split": "test",
                "feature_a": 2.8,
                "feature_b": 0.0,
            },
        ]
    )


def _faiss_transform(*, k: int = 2) -> RelationalRuntimeFeatureSpec:
    """Return one valid FAISS relational declaration for shared-contract tests."""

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
        }
    )


def test_kmeans_transform_requires_random_state_for_run3_determinism() -> None:
    """Run 3 K-means declarations should fail closed when random_state is absent."""

    with pytest.raises(ValueError, match="random_state"):
        RelationalRuntimeFeatureSpec.model_validate(
            {
                "transform_id": "trader_kmeans_v1",
                "method": "kmeans_centroid_features",
                "input_columns": ["feature_a", "feature_b"],
                "params": {
                    "n_clusters": 2,
                    "input_scaling": "zscore_train_only",
                },
                "output_columns": [
                    {
                        "name": "kmeans_nearest_distance",
                        "kind": "nearest_centroid_distance",
                    },
                    {
                        "name": "kmeans_cluster_id",
                        "kind": "cluster_label",
                        "output_mode": "audit_only",
                    },
                ],
            }
        )


def test_cluster_label_schema_marks_output_mode_audit_only() -> None:
    """The declarative schema should advertise cluster_label as audit-only."""

    schema = RelationalOutputColumnSpec.model_json_schema()
    all_of_entries = schema.get("allOf")

    assert isinstance(all_of_entries, list)
    assert any(
        entry.get("if", {}).get("properties", {}).get("kind", {}).get("const")
        == "cluster_label"
        and entry.get("then", {})
        .get("properties", {})
        .get("output_mode", {})
        .get("const")
        == "audit_only"
        for entry in all_of_entries
        if isinstance(entry, dict)
    )


def test_relational_runtime_materializes_kmeans_features_and_replays_saved_state() -> (
    None
):
    """K-means should materialize stage features and replay cleanly from persisted state."""

    stage_frame = _stage_frame()
    prepared_runtime = fit_and_apply_relational_runtime_features(
        stage_frame,
        fit_frame=stage_frame.loc[stage_frame["split"] == "train"].copy(),
        feature_columns=["feature_a", "feature_b"],
        transform_specs=[_kmeans_transform()],
        fit_population_label="train",
        producer_code_fingerprint="producer_fp_v1",
    )

    assert prepared_runtime.relational_state_fingerprint is not None
    assert prepared_runtime.stage_feature_columns == (
        "feature_a",
        "feature_b",
        "kmeans_nearest_distance",
        "kmeans_margin",
        "kmeans_centroid_dist_0",
        "kmeans_centroid_dist_1",
    )
    assert prepared_runtime.audit_only_columns == ("kmeans_cluster_id",)
    assert "kmeans_cluster_id" in prepared_runtime.transformed_stage_frame.columns
    assert "kmeans_cluster_id" not in prepared_runtime.stage_feature_columns

    fitted_state = prepared_runtime.fitted_states[0]
    assert fitted_state.scaling_state is not None
    assert fitted_state.scaling_state["input_scaling"] == "zscore_train_only"
    assert fitted_state.backend_payload is not None
    assert len(fitted_state.backend_payload["centroids"]) == 2

    replay_runtime = apply_fitted_relational_runtime_features(
        stage_frame,
        fitted_states=load_fitted_relational_states(
            fitted_relational_states_payload(prepared_runtime.fitted_states)
        ),
        feature_columns=["feature_a", "feature_b"],
        producer_code_fingerprint="producer_fp_v1",
    )

    output_columns = [
        "kmeans_nearest_distance",
        "kmeans_margin",
        "kmeans_centroid_dist_0",
        "kmeans_centroid_dist_1",
        "kmeans_cluster_id",
    ]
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


@pytest.mark.parametrize("backend", ["kmeans", "faiss"], ids=["kmeans", "faiss"])
def test_shared_relational_runtime_round_trip_contract_across_backends(
    backend: str,
) -> None:
    """Both relational backends should honor the same fitted-state replay contract."""

    feature_columns: list[str]
    expected_stage_feature_columns: tuple[str, ...]
    expected_audit_only_columns: tuple[str, ...]
    output_columns: list[str]
    if backend == "kmeans":
        stage_frame = _stage_frame()
        transform = _kmeans_transform()
        feature_columns = ["feature_a", "feature_b"]
        expected_stage_feature_columns = (
            "feature_a",
            "feature_b",
            "kmeans_nearest_distance",
            "kmeans_margin",
            "kmeans_centroid_dist_0",
            "kmeans_centroid_dist_1",
        )
        expected_audit_only_columns = ("kmeans_cluster_id",)
        output_columns = [
            "kmeans_nearest_distance",
            "kmeans_margin",
            "kmeans_centroid_dist_0",
            "kmeans_centroid_dist_1",
            "kmeans_cluster_id",
        ]
    else:
        stage_frame = _faiss_stage_frame()
        transform = _faiss_transform()
        feature_columns = ["feature_a", "feature_b"]
        expected_stage_feature_columns = (
            "feature_a",
            "feature_b",
            "mean_neighbor_distance",
            "local_density",
        )
        expected_audit_only_columns = tuple()
        output_columns = ["mean_neighbor_distance", "local_density"]

    prepared_runtime = fit_and_apply_relational_runtime_features(
        stage_frame,
        fit_frame=stage_frame.loc[stage_frame["split"] == "train"].copy(),
        feature_columns=feature_columns,
        transform_specs=[transform],
        fit_population_label="train",
        producer_code_fingerprint="producer_fp_v1",
    )
    replay_runtime = apply_fitted_relational_runtime_features(
        stage_frame,
        fitted_states=load_fitted_relational_states(
            fitted_relational_states_payload(prepared_runtime.fitted_states)
        ),
        feature_columns=feature_columns,
        producer_code_fingerprint="producer_fp_v1",
    )

    assert prepared_runtime.relational_state_fingerprint is not None
    assert prepared_runtime.stage_feature_columns == expected_stage_feature_columns
    assert prepared_runtime.audit_only_columns == expected_audit_only_columns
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


def test_relational_runtime_rejects_fit_row_count_degenerate_kmeans_requests() -> None:
    """K-means should still fail closed when n_clusters reaches the fit row count."""

    stage_frame = pd.DataFrame(
        [
            {"pool_address": "pool_a", "split": "train", "feature_a": 1.0},
            {"pool_address": "pool_b", "split": "validation", "feature_a": 2.0},
        ]
    )
    transform = RelationalRuntimeFeatureSpec.model_validate(
        {
            "transform_id": "runtime_transform_v1",
            "method": "kmeans_centroid_features",
            "input_columns": ["feature_a"],
            "params": {"n_clusters": 1, "random_state": 42},
            "output_columns": [
                {
                    "name": "distance_value",
                    "kind": "nearest_centroid_distance",
                },
                {
                    "name": "cluster_id",
                    "kind": "cluster_label",
                    "output_mode": "audit_only",
                },
            ],
        }
    )

    with pytest.raises(RelationalRuntimeError, match="fit_row_count"):
        fit_and_apply_relational_runtime_features(
            stage_frame,
            fit_frame=stage_frame.loc[stage_frame["split"] == "train"].copy(),
            feature_columns=["feature_a"],
            transform_specs=[transform],
            fit_population_label="train",
            producer_code_fingerprint="producer_fp_v1",
        )


def test_full_fit_training_keeps_cluster_labels_audit_only() -> None:
    """Full-fit execution should exclude cluster labels from model features while keeping audit rows."""

    preprocessing_contract = resolved_preprocessing_contract(
        PreprocessingPolicySpec(imputation="none", fit_on_train_only=True)
    ).contract
    model_spec = ModelSpec(
        model_id="dummy_model_v1",
        title="Dummy Model",
        family="dummy",
    )
    task = TaskSpec(
        task_id="buy_binary_v1",
        title="Buy Binary",
        framing="discriminator",
        supervision_mode="supervised",
        label_role="target",
        target_kind="binary",
        label_view_id="labels_v1",
        label_fields=["outcome"],
        target_field="outcome",
        target_definition="outcome >= 1",
        default_output_kind="binary_score",
        primary_metric="roc_auc",
        evaluation_metrics=["roc_auc"],
    )
    output_head = PredictionHeadSpec(
        head_id="buy_binary",
        task_id=task.task_id,
        output_kind="binary_score",
    )

    training_artifacts = execute_training_policy(
        model_spec=model_spec,
        tasks_by_head={output_head.head_id: task},
        stage_frame=_stage_frame(),
        feature_columns=["feature_a", "feature_b"],
        output_heads=[output_head],
        training_policy=TrainingPolicySpec(mode="full_fit", final_refit=True),
        preprocessing_contract=preprocessing_contract,
        producer_code_fingerprint="producer_fp_v1",
        relational_runtime_features=[_kmeans_transform()],
        declared_split_order=["train", "validation", "test"],
    )

    assert training_artifacts.model_bundle["feature_columns"] == [
        "feature_a",
        "feature_b",
        "kmeans_nearest_distance",
        "kmeans_margin",
        "kmeans_centroid_dist_0",
        "kmeans_centroid_dist_1",
    ]
    assert (
        training_artifacts.model_relational_provenance["fit_population_label"]
        == "train"
    )
    assert training_artifacts.prediction_relational_provenance["produced_splits"] == [
        "validation",
        "test",
    ]
    assert training_artifacts.relational_audit_frame is not None
    assert set(
        training_artifacts.relational_audit_frame["prediction_role"].astype(str)
    ) == {
        "train_full_fit",
        "validation_heldout",
        "test_heldout",
    }
    assert "kmeans_cluster_id" in training_artifacts.relational_audit_frame.columns
