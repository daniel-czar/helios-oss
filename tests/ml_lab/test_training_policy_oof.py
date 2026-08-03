"""Focused tests for Phase 5 OOF training-policy execution."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from dev.ml_lab.lib.artifacts import read_manifest
from dev.ml_lab.lib.pipeline_executor import execute_pipeline_spec
from dev.ml_lab.lib.preprocessing import (
    fit_and_apply_preprocessing_state,
    resolved_preprocessing_contract,
)
from dev.ml_lab.lib.manifests import PredictionArtifactManifest
from dev.ml_lab.lib.specs.common import PredictionHeadSpec, TrainingPolicySpec
from dev.ml_lab.lib.specs.features import PreprocessingPolicySpec
from dev.ml_lab.lib.specs.models import ModelSpec
from dev.ml_lab.lib.specs.relational import RelationalRuntimeFeatureSpec
from dev.ml_lab.lib.specs.tasks import TaskSpec
from dev.ml_lab.lib.training import _fold_iterator, execute_training_policy
from tests.ml_lab.pipeline_test_helpers import (
    build_pipeline_fixture,
    materialize_pipeline_inputs,
)


def test_oof_training_fits_fold_local_and_heldout_safe_preprocessing_states() -> None:
    """OOF execution should fit fold-local states separately from the held-out-safe full-train state."""

    stage_frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "split": "train",
                "feature_a": 1.0,
                "outcome": 0.0,
            },
            {
                "pool_address": "pool_b",
                "split": "train",
                "feature_a": 2.0,
                "outcome": 1.0,
            },
            {
                "pool_address": "pool_c",
                "split": "train",
                "feature_a": 100.0,
                "outcome": 0.0,
            },
            {
                "pool_address": "pool_d",
                "split": "train",
                "feature_a": 200.0,
                "outcome": 1.0,
            },
            {
                "pool_address": "pool_e",
                "split": "validation",
                "feature_a": None,
                "outcome": 1.0,
            },
            {
                "pool_address": "pool_f",
                "split": "test",
                "feature_a": None,
                "outcome": 0.0,
            },
        ]
    )
    preprocessing_contract = resolved_preprocessing_contract(
        PreprocessingPolicySpec(imputation="median", fit_on_train_only=True)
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
    training_policy = TrainingPolicySpec(
        mode="oof_kfold",
        n_splits=2,
        group_key="pool_address",
        final_refit=True,
    )

    training_artifacts = execute_training_policy(
        model_spec=model_spec,
        tasks_by_head={output_head.head_id: task},
        stage_frame=stage_frame,
        feature_columns=["feature_a"],
        output_heads=[output_head],
        training_policy=training_policy,
        preprocessing_contract=preprocessing_contract,
        producer_code_fingerprint="producer_fp_v1",
        declared_split_order=["train", "validation", "test"],
    )

    train_frame = stage_frame.loc[stage_frame["split"] == "train"].copy()
    expected_fold_fingerprints: list[str] = []
    for fold_number, (fold_fit_index, fold_holdout_index) in enumerate(
        _fold_iterator(train_frame, policy=training_policy)
    ):
        fold_fit_frame = train_frame.loc[fold_fit_index].copy()
        fold_holdout_frame = train_frame.loc[fold_holdout_index].copy()
        prepared_fold_runtime = fit_and_apply_preprocessing_state(
            pd.concat([fold_fit_frame, fold_holdout_frame], axis=0),
            fit_frame=fold_fit_frame,
            feature_columns=["feature_a"],
            contract=preprocessing_contract,
            fit_population_label=f"fold_{fold_number}_fit",
            producer_code_fingerprint="producer_fp_v1",
        )
        expected_fold_fingerprints.append(
            prepared_fold_runtime.preprocessing_state_fingerprint
        )

    expected_heldout_safe_runtime = fit_and_apply_preprocessing_state(
        stage_frame,
        fit_frame=train_frame,
        feature_columns=["feature_a"],
        contract=preprocessing_contract,
        fit_population_label="full_train_heldout_safe",
        producer_code_fingerprint="producer_fp_v1",
    )

    assert [
        state["preprocessing_state_fingerprint"]
        for state in training_artifacts.oof_fold_preprocessing_states
    ] == expected_fold_fingerprints
    assert training_artifacts.preprocessing_state_fingerprint == (
        expected_heldout_safe_runtime.preprocessing_state_fingerprint
    )
    assert training_artifacts.prediction_preprocessing_state_fingerprint is not None
    assert training_artifacts.prediction_preprocessing_provenance_kind == (
        "oof_unified_v1"
    )
    assert training_artifacts.heldout_safe_preprocessing_state is not None
    assert (
        training_artifacts.heldout_safe_preprocessing_state["fit_population_label"]
        == "full_train_heldout_safe"
    )
    assert expected_fold_fingerprints != [
        expected_heldout_safe_runtime.preprocessing_state_fingerprint
    ] * len(expected_fold_fingerprints)


def test_oof_unified_preprocessing_fingerprint_is_stable_and_changes_with_fit_population() -> (
    None
):
    """Unified OOF preprocessing fingerprints should be deterministic and sensitive to fit-state changes."""

    base_frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "split": "train",
                "feature_a": 1.0,
                "outcome": 0.0,
            },
            {
                "pool_address": "pool_b",
                "split": "train",
                "feature_a": 2.0,
                "outcome": 1.0,
            },
            {
                "pool_address": "pool_c",
                "split": "train",
                "feature_a": 50.0,
                "outcome": 0.0,
            },
            {
                "pool_address": "pool_d",
                "split": "train",
                "feature_a": 200.0,
                "outcome": 1.0,
            },
            {
                "pool_address": "pool_e",
                "split": "validation",
                "feature_a": None,
                "outcome": 1.0,
            },
        ]
    )
    changed_frame = base_frame.copy()
    changed_frame.loc[changed_frame["pool_address"] == "pool_c", "feature_a"] = 500.0
    preprocessing_contract = resolved_preprocessing_contract(
        PreprocessingPolicySpec(imputation="median", fit_on_train_only=True)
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
    training_policy = TrainingPolicySpec(
        mode="oof_kfold",
        n_splits=2,
        group_key="pool_address",
        final_refit=True,
    )

    first_artifacts = execute_training_policy(
        model_spec=model_spec,
        tasks_by_head={output_head.head_id: task},
        stage_frame=base_frame,
        feature_columns=["feature_a"],
        output_heads=[output_head],
        training_policy=training_policy,
        preprocessing_contract=preprocessing_contract,
        producer_code_fingerprint="producer_fp_v1",
        declared_split_order=["train", "validation", "test"],
    )
    second_artifacts = execute_training_policy(
        model_spec=model_spec,
        tasks_by_head={output_head.head_id: task},
        stage_frame=base_frame,
        feature_columns=["feature_a"],
        output_heads=[output_head],
        training_policy=training_policy,
        preprocessing_contract=preprocessing_contract,
        producer_code_fingerprint="producer_fp_v1",
        declared_split_order=["train", "validation", "test"],
    )
    changed_artifacts = execute_training_policy(
        model_spec=model_spec,
        tasks_by_head={output_head.head_id: task},
        stage_frame=changed_frame,
        feature_columns=["feature_a"],
        output_heads=[output_head],
        training_policy=training_policy,
        preprocessing_contract=preprocessing_contract,
        producer_code_fingerprint="producer_fp_v1",
        declared_split_order=["train", "validation", "test"],
    )

    assert first_artifacts.prediction_preprocessing_state_fingerprint == (
        second_artifacts.prediction_preprocessing_state_fingerprint
    )
    assert first_artifacts.prediction_preprocessing_state_fingerprint != (
        changed_artifacts.prediction_preprocessing_state_fingerprint
    )


def test_oof_training_persists_partition_files_and_wrapper_provenance(
    tmp_path: Path,
) -> None:
    """OOF execution should materialize partition-aware prediction artifacts."""

    fixture = build_pipeline_fixture(tmp_path)
    fixture.bootstrap.feature_spec_path.write_text(
        fixture.bootstrap.feature_spec_path.read_text(encoding="utf-8").replace(
            "  imputation: none",
            "  imputation: median",
            1,
        ),
        encoding="utf-8",
    )
    materialize_pipeline_inputs(fixture)

    pipeline_path = fixture.single_stage_pipeline_path
    pipeline_path.write_text(
        pipeline_path.read_text(encoding="utf-8").replace(
            "    training_policy:\n      mode: full_fit",
            "    training_policy:\n      mode: oof_kfold\n      n_splits: 2\n      group_key: pool_address\n      final_refit: true",
        ),
        encoding="utf-8",
    )
    model_path = fixture.ml_lab_root / "specs" / "models" / "lgbm_buy_v1.yaml"
    model_path.write_text(
        model_path.read_text(encoding="utf-8")
        + "calibration:\n  method: platt\nconformal:\n  method: split_conformal\n",
        encoding="utf-8",
    )

    result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    prediction_ref = next(
        ref
        for ref in result.run_manifest.produced_artifacts
        if ref.artifact_kind == "prediction"
    )
    prediction_manifest = read_manifest(
        tmp_path / prediction_ref.canonical_path / "manifest.json"
    )
    assert isinstance(prediction_manifest, PredictionArtifactManifest)
    assert prediction_manifest.partition_row_counts["train_oof"] > 0
    assert any(
        role.endswith("_heldout") for role in prediction_manifest.partition_row_counts
    )
    assert prediction_manifest.preprocessing_provenance_kind == "oof_unified_v1"
    assert prediction_manifest.partition_safety_by_split["train"] == "oof_safe"
    assert prediction_manifest.heldout_safe_preprocessing_state is not None
    assert prediction_manifest.oof_fold_preprocessing_states
    assert prediction_manifest.calibration_provenance is not None

    metrics_payload = json.loads(result.metrics_path.read_text(encoding="utf-8"))
    buy_head = metrics_payload["stage_reports"]["buy_stage"]["heads"]["buy_binary"]
    train_report = buy_head["per_split"]["train"]
    assert train_report["confusion"] == {"tp": 1, "fp": 0, "fn": 0, "tn": 0}
    for split_report in buy_head["per_split"].values():
        conformal = split_report["conformal"]
        assert "mean_prediction_set_size" in conformal
        assert "singleton_rate" in conformal
        assert "empty_rate" in conformal


def test_oof_training_threads_fold_local_and_heldout_safe_relational_states() -> None:
    """OOF execution should thread relational provenance like preprocessing provenance."""

    stage_frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "split": "train",
                "feature_a": 1.0,
                "outcome": 0.0,
            },
            {
                "pool_address": "pool_b",
                "split": "train",
                "feature_a": 2.0,
                "outcome": 1.0,
            },
            {
                "pool_address": "pool_c",
                "split": "train",
                "feature_a": 50.0,
                "outcome": 0.0,
            },
            {
                "pool_address": "pool_d",
                "split": "train",
                "feature_a": 200.0,
                "outcome": 1.0,
            },
            {
                "pool_address": "pool_e",
                "split": "validation",
                "feature_a": 5.0,
                "outcome": 1.0,
            },
            {
                "pool_address": "pool_f",
                "split": "test",
                "feature_a": 7.0,
                "outcome": 0.0,
            },
        ]
    )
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
    training_policy = TrainingPolicySpec(
        mode="oof_kfold",
        n_splits=2,
        group_key="pool_address",
        final_refit=True,
    )
    relational_transform = RelationalRuntimeFeatureSpec.model_validate(
        {
            "transform_id": "trader_kmeans_v1",
            "method": "kmeans_centroid_features",
            "input_columns": ["feature_a"],
            "params": {"n_clusters": 1, "random_state": 42},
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

    training_artifacts = execute_training_policy(
        model_spec=model_spec,
        tasks_by_head={output_head.head_id: task},
        stage_frame=stage_frame,
        feature_columns=["feature_a"],
        output_heads=[output_head],
        training_policy=training_policy,
        preprocessing_contract=preprocessing_contract,
        producer_code_fingerprint="producer_fp_v1",
        relational_runtime_features=[relational_transform],
        declared_split_order=["train", "validation", "test"],
    )

    assert training_artifacts.relational_state_fingerprint is not None
    assert training_artifacts.prediction_relational_state_fingerprint is not None
    assert training_artifacts.prediction_relational_provenance_kind == "oof_unified_v1"
    assert len(training_artifacts.oof_fold_relational_states) == 2
    assert training_artifacts.heldout_safe_relational_state is not None
    assert (
        training_artifacts.heldout_safe_relational_state["fit_population_label"]
        == "full_train_heldout_safe"
    )
    assert training_artifacts.model_bundle["relational_state_fingerprint"] == (
        training_artifacts.relational_state_fingerprint
    )
    assert training_artifacts.model_bundle["feature_columns"] == [
        "feature_a",
        "kmeans_nearest_distance",
    ]
    assert training_artifacts.relational_audit_frame is not None
    relational_audit_frame = training_artifacts.relational_audit_frame
    train_roles = set(
        relational_audit_frame.loc[
            relational_audit_frame["split"] == "train",
            "prediction_role",
        ]
        .dropna()
        .astype(str)
        .tolist()
    )
    assert train_roles == {"train_oof"}
    heldout_roles = set(
        relational_audit_frame.loc[
            relational_audit_frame["split"] != "train",
            "prediction_role",
        ]
        .dropna()
        .astype(str)
        .tolist()
    )
    assert heldout_roles == {"validation_heldout", "test_heldout"}
    fold_indices = sorted(
        int(value)
        for value in relational_audit_frame.loc[
            relational_audit_frame["split"] == "train",
            "fold_index",
        ]
        .dropna()
        .tolist()
    )
    assert fold_indices == [0, 0, 1, 1]
    assert "relational_state_fingerprint" in relational_audit_frame.columns
    assert "relational_fit_population_label" in relational_audit_frame.columns

    train_state_fingerprints = set(
        relational_audit_frame.loc[
            relational_audit_frame["split"] == "train",
            "relational_state_fingerprint",
        ]
        .dropna()
        .astype(str)
        .tolist()
    )
    heldout_state_fingerprints = set(
        relational_audit_frame.loc[
            relational_audit_frame["split"] != "train",
            "relational_state_fingerprint",
        ]
        .dropna()
        .astype(str)
        .tolist()
    )
    assert len(train_state_fingerprints) == 2
    assert len(heldout_state_fingerprints) == 1
    assert train_state_fingerprints.isdisjoint(heldout_state_fingerprints)

    train_fit_population_labels = set(
        relational_audit_frame.loc[
            relational_audit_frame["split"] == "train",
            "relational_fit_population_label",
        ]
        .dropna()
        .astype(str)
        .tolist()
    )
    heldout_fit_population_labels = set(
        relational_audit_frame.loc[
            relational_audit_frame["split"] != "train",
            "relational_fit_population_label",
        ]
        .dropna()
        .astype(str)
        .tolist()
    )
    assert train_fit_population_labels == {"fold_0_fit", "fold_1_fit"}
    assert heldout_fit_population_labels == {"full_train_heldout_safe"}


def test_oof_training_records_fold_local_sample_weighting() -> None:
    """OOF sample weights should be computed inside each fold-local fit population."""

    stage_frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "split": "train",
                "feature_a": 1.0,
                "outcome": 0.0,
            },
            {
                "pool_address": "pool_b",
                "split": "train",
                "feature_a": 2.0,
                "outcome": 1.0,
            },
            {
                "pool_address": "pool_c",
                "split": "train",
                "feature_a": 3.0,
                "outcome": 0.0,
            },
            {
                "pool_address": "pool_d",
                "split": "train",
                "feature_a": 4.0,
                "outcome": 1.0,
            },
            {
                "pool_address": "pool_e",
                "split": "train",
                "feature_a": 5.0,
                "outcome": 0.0,
            },
            {
                "pool_address": "pool_f",
                "split": "train",
                "feature_a": 6.0,
                "outcome": 1.0,
            },
            {
                "pool_address": "pool_g",
                "split": "validation",
                "feature_a": 7.0,
                "outcome": 1.0,
            },
        ]
    )
    preprocessing_contract = resolved_preprocessing_contract(
        PreprocessingPolicySpec(imputation="median", fit_on_train_only=True)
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
    training_policy = TrainingPolicySpec.model_validate(
        {
            "mode": "oof_kfold",
            "n_splits": 3,
            "group_key": "pool_address",
            "stratify_field": "outcome",
            "final_refit": True,
            "sample_weighting": {"mode": "balanced_binary"},
        }
    )

    training_artifacts = execute_training_policy(
        model_spec=model_spec,
        tasks_by_head={output_head.head_id: task},
        stage_frame=stage_frame,
        feature_columns=["feature_a"],
        output_heads=[output_head],
        training_policy=training_policy,
        preprocessing_contract=preprocessing_contract,
        producer_code_fingerprint="producer_fp_v1",
        declared_split_order=["train", "validation"],
    )

    weighting = training_artifacts.training_provenance["sample_weighting"]
    assert weighting["declaration"] == {"mode": "balanced_binary"}
    assert len(weighting["folds"]) == 3
    for fold_payload in weighting["folds"]:
        head_payload = fold_payload["by_head"]["buy_binary"]
        assert head_payload["mode"] == "balanced_binary"
        assert head_payload["class_balance"]["status"] == "applied"
        assert head_payload["summary"]["row_count"] == 4
    assert weighting["heldout_safe_by_head"]["buy_binary"]["summary"]["row_count"] == 6
