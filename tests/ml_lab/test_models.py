"""Focused tests for ML-lab model parameter normalization."""

from __future__ import annotations

import types
from pathlib import Path

import pandas as pd
import pytest

from dev.ml_lab.lib import models as models_lib
from dev.ml_lab.lib.specs.common import SampleWeightingSpec
from dev.ml_lab.lib.specs.models import ModelSpec
from dev.ml_lab.lib.specs.tasks import TaskSpec
import helios.utils.native_runtime as native_runtime


def _model_spec(
    *, family: str = "lightgbm", params: dict[str, object] | None = None
) -> ModelSpec:
    """Return one minimal validated model spec for parameter-cleaning tests."""

    return ModelSpec.model_validate(
        {
            "schema_version": "v1",
            "title": "Test Model",
            "model_id": "test_model_v1",
            "family": family,
            "params": params or {},
        }
    )


def _binary_task() -> TaskSpec:
    """Return a minimal binary task for model-fit tests."""

    return TaskSpec(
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


def _anomaly_task() -> TaskSpec:
    """Return a minimal unsupervised anomaly-screen task."""

    return TaskSpec(
        task_id="scam_screen_v1",
        title="Scam Screen",
        framing="anomaly_screen",
        supervision_mode="unsupervised",
        label_role="none",
        target_kind="ranking",
        label_fields=[],
        target_definition="unsupervised anomaly score",
        default_output_kind="anomaly_score",
        primary_metric="review_yield",
        evaluation_metrics=["review_yield"],
        prevalence_interpretation="none",
    )


def test_clean_model_params_defaults_random_state() -> None:
    """Model params should pick a stable random_state when omitted."""

    params = models_lib._clean_model_params(_model_spec())

    assert params["random_state"] == 42


def test_clean_model_params_forces_single_thread_lightgbm_with_faiss_on_macos_arm64(
    monkeypatch,
) -> None:
    """Guarded macOS ARM64 runtimes should default LightGBM to one thread."""

    monkeypatch.setattr(models_lib.sys, "platform", "darwin")
    monkeypatch.setattr(models_lib.platform, "machine", lambda: "arm64")
    monkeypatch.setitem(models_lib.sys.modules, "faiss", types.SimpleNamespace())

    params = models_lib._clean_model_params(_model_spec())

    assert params["num_threads"] == 1


def test_clean_model_params_does_not_force_single_thread_without_faiss(
    monkeypatch,
) -> None:
    """No FAISS import means the guarded fallback should stay inactive."""

    monkeypatch.setattr(models_lib.sys, "platform", "darwin")
    monkeypatch.setattr(models_lib.platform, "machine", lambda: "arm64")
    monkeypatch.delitem(models_lib.sys.modules, "faiss", raising=False)

    params = models_lib._clean_model_params(_model_spec())

    assert "num_threads" not in params


def test_clean_model_params_respects_explicit_lightgbm_thread_override(
    monkeypatch,
) -> None:
    """Explicit LightGBM threading params should win over the guard default."""

    monkeypatch.setattr(models_lib.sys, "platform", "darwin")
    monkeypatch.setattr(models_lib.platform, "machine", lambda: "arm64")
    monkeypatch.setitem(models_lib.sys.modules, "faiss", types.SimpleNamespace())

    params = models_lib._clean_model_params(_model_spec(params={"num_threads": 4}))

    assert params["num_threads"] == 4


def test_clean_model_params_respects_explicit_lightgbm_n_jobs_override(
    monkeypatch,
) -> None:
    """An explicit n_jobs override should also suppress the guard default."""

    monkeypatch.setattr(models_lib.sys, "platform", "darwin")
    monkeypatch.setattr(models_lib.platform, "machine", lambda: "arm64")
    monkeypatch.setitem(models_lib.sys.modules, "faiss", types.SimpleNamespace())

    params = models_lib._clean_model_params(_model_spec(params={"n_jobs": 4}))

    assert "num_threads" not in params
    assert params["n_jobs"] == 4


def test_load_model_bundle_guards_lightgbm_deserialization_after_faiss(
    monkeypatch, tmp_path: Path
) -> None:
    """Bundle reloads should apply the macOS ARM64 FAISS/OpenMP safety guard."""

    bundle_path = tmp_path / "bundle.joblib"
    bundle_path.write_text("placeholder", encoding="utf-8")
    monkeypatch.setattr(native_runtime.sys, "platform", "darwin")
    monkeypatch.setattr(native_runtime.platform, "machine", lambda: "arm64")
    monkeypatch.setitem(native_runtime.sys.modules, "faiss", types.SimpleNamespace())
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)

    observed: dict[str, str | None] = {}

    def _fake_load(path: Path) -> dict[str, bool]:
        observed["omp_num_threads"] = native_runtime.os.environ.get("OMP_NUM_THREADS")
        assert path == bundle_path
        return {"loaded": True}

    monkeypatch.setattr(models_lib.joblib, "load", _fake_load)

    loaded_bundle = models_lib.load_model_bundle(bundle_path)

    assert loaded_bundle == {"loaded": True}
    assert observed["omp_num_threads"] == "1"


def test_one_class_svm_fits_unsupervised_anomaly_stage() -> None:
    """One-Class SVM should plug into the anomaly-screen model path."""

    fit_frame = pd.DataFrame(
        [
            {"pool_address": "pool_a", "split": "train", "feature_a": 0.0},
            {"pool_address": "pool_b", "split": "train", "feature_a": 0.2},
            {"pool_address": "pool_c", "split": "train", "feature_a": 0.4},
            {"pool_address": "pool_d", "split": "validation", "feature_a": 5.0},
        ]
    )
    task = _anomaly_task()
    model_spec = _model_spec(
        family="one_class_svm",
        params={"nu": 0.25, "kernel": "rbf", "gamma": "scale"},
    )

    bundle = models_lib.fit_model_bundle_from_frame(
        model_spec=model_spec,
        tasks_by_head={"scam_anomaly": task},
        fit_frame=fit_frame.loc[fit_frame["split"] == "train"].copy(),
        feature_columns=["feature_a"],
    )
    outputs = models_lib.predict_heads(
        bundle=bundle,
        tasks_by_head={"scam_anomaly": task},
        stage_frame=fit_frame,
        feature_columns=["feature_a"],
    )

    anomaly_output = outputs["scam_anomaly"]
    assert len(anomaly_output.primary_values) == len(fit_frame)
    assert anomaly_output.primary_values.min() >= 0.0
    assert anomaly_output.primary_values.max() <= 1.0
    assert bundle["sample_weighting_by_head"]["scam_anomaly"]["mode"] == "none"


def test_sample_weighting_balances_binary_labels_and_column_values() -> None:
    """Sample weighting should combine scale-pos-weight and source-column weights."""

    fit_frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "split": "train",
                "feature_a": 1.0,
                "outcome": 0.0,
                "source_dataset_id": "dataset_1",
            },
            {
                "pool_address": "pool_b",
                "split": "train",
                "feature_a": 2.0,
                "outcome": 0.0,
                "source_dataset_id": "dataset_1",
            },
            {
                "pool_address": "pool_c",
                "split": "train",
                "feature_a": 3.0,
                "outcome": 0.0,
                "source_dataset_id": "dataset_2",
            },
            {
                "pool_address": "pool_d",
                "split": "train",
                "feature_a": 4.0,
                "outcome": 1.0,
                "source_dataset_id": "dataset_3",
            },
        ]
    )
    sample_weighting = SampleWeightingSpec.model_validate(
        {
            "mode": "balanced_binary_x_column_value",
            "column_value": {
                "column": "source_dataset_id",
                "weights": {
                    "dataset_1": 1.0,
                    "dataset_2": 0.5,
                    "dataset_3": 2.0,
                },
            },
        }
    )

    bundle = models_lib.fit_model_bundle_from_frame(
        model_spec=_model_spec(family="dummy"),
        tasks_by_head={"buy_binary": _binary_task()},
        fit_frame=fit_frame,
        feature_columns=["feature_a"],
        sample_weighting=sample_weighting,
    )

    estimator = bundle["models_by_head"]["buy_binary"]
    positive_index = list(estimator.classes_).index(1)
    assert estimator.class_prior_[positive_index] == pytest.approx(6.0 / 8.5)

    provenance = bundle["sample_weighting_by_head"]["buy_binary"]
    assert provenance["mode"] == "balanced_binary_x_column_value"
    assert provenance["class_balance"]["positive_weight"] == 3.0
    assert provenance["column_value"]["matched_counts"] == {
        "dataset_1": 2,
        "dataset_2": 1,
        "dataset_3": 1,
    }
    assert provenance["summary"]["max"] == 6.0
