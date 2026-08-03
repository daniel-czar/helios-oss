"""Focused pipeline tests for the Run 4B FAISS backend."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from dev.ml_lab.lib.pipeline_executor import execute_pipeline_spec
from tests.ml_lab.bootstrap_test_helpers import (
    TRAJECTORY_FEATURE_COLUMNS,
    TRAJECTORY_FEATURE_FRAME_ID,
)
from tests.ml_lab.kmeans_test_helpers import (
    expand_trader_cohort_train_population,
    install_kmeans_support_specs,
    write_pipeline_text,
)
from tests.ml_lab.pipeline_test_helpers import (
    build_pipeline_fixture,
    materialize_behavior_trajectory_feature_frame,
    materialize_pipeline_inputs,
)


def _single_stage_faiss_pipeline_lines(
    fixture,
    *,
    k: int,
    training_policy_lines: list[str] | None = None,
) -> list[str]:
    """Return one single-stage FAISS reference-like pipeline document."""

    resolved_training_policy_lines = training_policy_lines or ["      mode: full_fit"]
    lines = [
        "schema_version: v1",
        "title: Scam Binary FAISS Single Stage",
        "pipeline_id: scam_binary_faiss_single_stage_v1",
        f"dataset_id: {fixture.dataset_id}",
        f"export_id: {fixture.export_id}",
        f"default_label_view_id: {fixture.label_view_id}",
        f"split_id: {fixture.split_id}",
        "nodes:",
        "  - id: scam_stage",
        "    kind: prediction_stage",
        f"    feature_frame_id: {TRAJECTORY_FEATURE_FRAME_ID}",
        "    model_id: lgbm_scam_v1",
        "    relational_runtime_features:",
        "      - transform_id: trader_faiss_v1",
        "        method: faiss_neighbor_features",
        "        input_columns:",
    ]
    lines.extend(
        f"          - {column_name}" for column_name in TRAJECTORY_FEATURE_COLUMNS
    )
    lines.extend(
        [
            "        params:",
            "          backend: flat",
            "          distance_metric: l2",
            "          input_scaling: zscore_train_only",
            f"          k: {k}",
            "          self_exclusion: true",
            "        output_columns:",
            "          - name: mean_neighbor_distance",
            "            kind: mean_neighbor_distance",
            "          - name: local_density",
            "            kind: local_density",
            "        sidecar:",
            "          kind: retrieval_rows",
            "          label_field: scam_flag",
            "          sink: run_local",
            "    output_heads:",
            "      - head_id: scam_binary",
            "        task_id: scam_binary",
            "        output_kind: binary_score",
            "    training_policy:",
            *resolved_training_policy_lines,
            "  - id: faiss_eval",
            "    kind: stage_evaluator",
            "    depends_on:",
            "      - scam_stage",
            "    target_stage_id: scam_stage",
            "    metrics:",
            "      - average_precision",
            "      - roc_auc",
            "  - id: pipeline_eval",
            "    kind: pipeline_evaluator",
            "    depends_on:",
            "      - scam_stage",
            "    report_policy:",
            "      include_stage_metrics: true",
            "      include_economic_metrics: true",
            "      include_filtered_denominator_disclosure: true",
        ]
    )
    return lines


def _single_stage_task_target_faiss_pipeline_lines(
    fixture,
    *,
    k: int,
) -> list[str]:
    """Return one single-stage FAISS pipeline using a binary stage task target."""

    lines = [
        "schema_version: v1",
        "title: Scam Binary FAISS Task Target Single Stage",
        "pipeline_id: scam_binary_faiss_task_target_single_stage_v1",
        f"dataset_id: {fixture.dataset_id}",
        f"export_id: {fixture.export_id}",
        f"default_label_view_id: {fixture.label_view_id}",
        f"split_id: {fixture.split_id}",
        "nodes:",
        "  - id: scam_stage",
        "    kind: prediction_stage",
        f"    feature_frame_id: {TRAJECTORY_FEATURE_FRAME_ID}",
        "    model_id: lgbm_scam_v1",
        "    relational_runtime_features:",
        "      - transform_id: trader_faiss_task_target_v1",
        "        method: faiss_neighbor_features",
        "        input_columns:",
    ]
    lines.extend(
        f"          - {column_name}" for column_name in TRAJECTORY_FEATURE_COLUMNS
    )
    lines.extend(
        [
            "        params:",
            "          backend: flat",
            "          distance_metric: l2",
            "          input_scaling: zscore_train_only",
            f"          k: {k}",
            "          self_exclusion: true",
            "        output_columns:",
            "          - name: scam_neighbor_ratio",
            "            kind: neighbor_label_ratio",
            "            target_task_id: scam_binary",
            "        sidecar:",
            "          kind: retrieval_rows",
            "          target_task_id: scam_binary",
            "          sink: run_local",
            "    output_heads:",
            "      - head_id: scam_binary",
            "        task_id: scam_binary",
            "        output_kind: binary_score",
            "    training_policy:",
            "      mode: full_fit",
            "  - id: faiss_eval",
            "    kind: stage_evaluator",
            "    depends_on:",
            "      - scam_stage",
            "    target_stage_id: scam_stage",
            "    metrics:",
            "      - average_precision",
            "      - roc_auc",
            "  - id: pipeline_eval",
            "    kind: pipeline_evaluator",
            "    depends_on:",
            "      - scam_stage",
            "    report_policy:",
            "      include_stage_metrics: true",
            "      include_economic_metrics: true",
            "      include_filtered_denominator_disclosure: true",
        ]
    )
    return lines


def test_faiss_single_stage_pipeline_writes_retrieval_sidecars_and_reports(
    tmp_path: Path,
) -> None:
    """A FAISS stage should emit retrieval sidecars and surface summaries in reports."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)
    install_kmeans_support_specs(fixture)
    materialize_behavior_trajectory_feature_frame(fixture)
    expand_trader_cohort_train_population(
        fixture,
        feature_frame_id=TRAJECTORY_FEATURE_FRAME_ID,
    )

    pipeline_path = write_pipeline_text(
        fixture.ml_lab_root / "specs" / "pipelines" / "reference" / "faiss_single.yaml",
        lines=_single_stage_faiss_pipeline_lines(fixture, k=2),
    )

    result = execute_pipeline_spec(
        pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    metrics_payload = json.loads(result.metrics_path.read_text(encoding="utf-8"))
    stage_report = metrics_payload["stage_reports"]["scam_stage"]
    relational_summary = stage_report["relational_summary"]
    sidecar_summary = relational_summary["sidecars"]["trader_faiss_v1"]
    retrieval_summary = sidecar_summary["retrieval_summary"]

    assert relational_summary["relational_provenance_kind"] == "single_state_v1"
    assert retrieval_summary["query_row_count"] > 0
    assert retrieval_summary["state_group_count"] == 1
    assert retrieval_summary["fit_population_label"] == "train"
    assert retrieval_summary["label_field"] == "scam_flag"
    assert retrieval_summary["label_source_kind"] == "label_field"
    assert retrieval_summary["requested_fit_row_count"] >= 1
    assert retrieval_summary["eligible_fit_row_count"] >= 1
    assert retrieval_summary["excluded_fit_row_count"] == 0
    assert (
        retrieval_summary["archive_row_count"]
        == retrieval_summary["eligible_fit_row_count"]
    )

    retrieval_rows_path = tmp_path / sidecar_summary["retrieval_rows_path"]
    retrieval_summary_path = tmp_path / sidecar_summary["retrieval_summary_path"]
    assert retrieval_rows_path.exists()
    assert retrieval_summary_path.exists()

    retrieval_rows = pd.read_parquet(retrieval_rows_path)
    assert not retrieval_rows.empty
    assert not (
        retrieval_rows["pool_address"].astype(str)
        == retrieval_rows["neighbor_pool_address"].astype(str)
    ).any()

    pipeline_report_markdown = result.pipeline_report_path.read_text(encoding="utf-8")
    assert "relational_summary" in pipeline_report_markdown
    assert "retrieval_summary" in pipeline_report_markdown


def test_faiss_pipeline_supports_task_target_neighbor_ratio_sources(
    tmp_path: Path,
) -> None:
    """FAISS pipelines should report task-target provenance and retrieval metadata."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)
    install_kmeans_support_specs(fixture)
    materialize_behavior_trajectory_feature_frame(fixture)
    expand_trader_cohort_train_population(
        fixture,
        feature_frame_id=TRAJECTORY_FEATURE_FRAME_ID,
    )

    pipeline_path = write_pipeline_text(
        fixture.ml_lab_root
        / "specs"
        / "pipelines"
        / "reference"
        / "faiss_task_target_single.yaml",
        lines=_single_stage_task_target_faiss_pipeline_lines(fixture, k=2),
    )

    result = execute_pipeline_spec(
        pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    metrics_payload = json.loads(result.metrics_path.read_text(encoding="utf-8"))
    stage_report = metrics_payload["stage_reports"]["scam_stage"]
    sidecar_summary = stage_report["relational_summary"]["sidecars"][
        "trader_faiss_task_target_v1"
    ]
    retrieval_summary = sidecar_summary["retrieval_summary"]

    assert retrieval_summary["label_source_kind"] == "task_target"
    assert retrieval_summary["target_task_id"] == "scam_binary"
    assert retrieval_summary["requested_fit_row_count"] == 6
    assert retrieval_summary["eligible_fit_row_count"] == 6
    assert retrieval_summary["excluded_fit_row_count"] == 0
    assert retrieval_summary["archive_row_count"] == 6

    retrieval_rows = pd.read_parquet(tmp_path / sidecar_summary["retrieval_rows_path"])
    assert not retrieval_rows.empty
    assert retrieval_rows["label_source_kind"].dropna().eq("task_target").all()
    assert retrieval_rows["target_task_id"].dropna().eq("scam_binary").all()
    assert "query_target_value" in retrieval_rows.columns
    assert "neighbor_target_value" in retrieval_rows.columns


def test_faiss_oof_retrieval_summary_stays_partitioned_by_fitted_state(
    tmp_path: Path,
) -> None:
    """OOF FAISS reports should keep retrieval rows scoped to their fitted state."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)
    install_kmeans_support_specs(fixture)
    materialize_behavior_trajectory_feature_frame(fixture)
    expand_trader_cohort_train_population(
        fixture,
        feature_frame_id=TRAJECTORY_FEATURE_FRAME_ID,
    )

    pipeline_path = write_pipeline_text(
        fixture.ml_lab_root / "specs" / "pipelines" / "reference" / "faiss_oof.yaml",
        lines=_single_stage_faiss_pipeline_lines(
            fixture,
            k=2,
            training_policy_lines=[
                "      mode: oof_kfold",
                "      n_splits: 2",
                "      group_key: pool_address",
                "      final_refit: true",
            ],
        ),
    )

    result = execute_pipeline_spec(
        pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    metrics_payload = json.loads(result.metrics_path.read_text(encoding="utf-8"))
    stage_report = metrics_payload["stage_reports"]["scam_stage"]
    relational_summary = stage_report["relational_summary"]
    sidecar_summary = relational_summary["sidecars"]["trader_faiss_v1"]
    retrieval_summary = sidecar_summary["retrieval_summary"]
    state_groups = retrieval_summary["state_groups"]
    fit_population_labels = {
        state_payload.get("fit_population_label")
        for state_payload in state_groups.values()
    }

    assert relational_summary["relational_provenance_kind"] == "oof_unified_v1"
    assert retrieval_summary["state_group_count"] == 3
    assert len(state_groups) == retrieval_summary["state_group_count"]
    assert "full_train_heldout_safe" in fit_population_labels
    assert {"fold_0_fit", "fold_1_fit"}.issubset(fit_population_labels)

    evaluator_snapshot = metrics_payload["evaluator_reports"]["faiss_eval"]
    evaluator_summary = evaluator_snapshot["stage_report_snapshot"][
        "relational_summary"
    ]["sidecars"]["trader_faiss_v1"]["retrieval_summary"]
    assert evaluator_summary["state_groups"] == state_groups
