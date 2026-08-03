"""Focused pipeline tests for the Run 3 K-means backend."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from dev.ml_lab.lib.artifacts import read_manifest
from dev.ml_lab.lib.manifests import FeatureFrameManifest
from dev.ml_lab.lib.paths import feature_frame_manifest_path
from dev.ml_lab.lib.pipeline_executor import execute_pipeline_spec
from dev.ml_lab.lib.stages.prediction import _binary_overlay_summary
from tests.ml_lab.bootstrap_test_helpers import TRADER_COHORT_FEATURE_FRAME_ID
from tests.ml_lab.kmeans_test_helpers import (
    expand_trader_cohort_train_population,
    install_kmeans_support_specs,
    write_pipeline_text,
)
from tests.ml_lab.pipeline_test_helpers import (
    build_pipeline_fixture,
    materialize_pipeline_inputs,
    materialize_trader_cohort_feature_frame,
)


def _single_stage_kmeans_pipeline_lines(
    fixture,
    *,
    n_clusters: int,
    training_policy_lines: list[str] | None = None,
) -> list[str]:
    """Return one single-stage K-means reference-like pipeline document."""

    resolved_training_policy_lines = training_policy_lines or ["      mode: full_fit"]
    return [
        "schema_version: v1",
        "title: Scam Binary KMeans Single Stage",
        "pipeline_id: scam_binary_kmeans_single_stage_v1",
        f"dataset_id: {fixture.dataset_id}",
        f"export_id: {fixture.export_id}",
        f"default_label_view_id: {fixture.label_view_id}",
        f"split_id: {fixture.split_id}",
        "nodes:",
        "  - id: scam_stage",
        "    kind: prediction_stage",
        f"    feature_frame_id: {TRADER_COHORT_FEATURE_FRAME_ID}",
        "    model_id: lgbm_scam_v1",
        "    relational_runtime_features:",
        "      - transform_id: trader_kmeans_v1",
        "        method: kmeans_centroid_features",
        "        input_columns:",
        "          - liquidity_usd_locf",
        "          - swap_count_15s",
        "          - unique_traders_15s",
        "          - unique_traders_24h",
        "          - volume_15s_usd",
        "          - buy_volume_15s_usd",
        "          - sell_volume_15s_usd",
        "        params:",
        f"          n_clusters: {n_clusters}",
        "          random_state: 42",
        "          input_scaling: zscore_train_only",
        "        output_columns:",
        "          - name: kmeans_nearest_distance",
        "            kind: nearest_centroid_distance",
        "          - name: kmeans_margin",
        "            kind: centroid_margin",
        "          - name_prefix: kmeans_centroid_dist",
        "            kind: centroid_distance_vector",
        "          - name: kmeans_cluster_id",
        "            kind: cluster_label",
        "            output_mode: audit_only",
        "        sidecar:",
        "          kind: cohort_report",
        "          label_field: scam_flag",
        "          sink: stage_evaluator_only",
        "    output_heads:",
        "      - head_id: scam_binary",
        "        task_id: scam_binary",
        "        output_kind: binary_score",
        "    training_policy:",
        *resolved_training_policy_lines,
        "  - id: kmeans_eval",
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


def test_kmeans_single_stage_pipeline_surfaces_stage_evaluator_only_sidecars_without_run_local_files(
    tmp_path: Path,
) -> None:
    """A stage_evaluator_only K-means sidecar should stay report-only and skip run-local files."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)
    install_kmeans_support_specs(fixture)
    materialize_trader_cohort_feature_frame(fixture)

    pipeline_path = write_pipeline_text(
        fixture.ml_lab_root
        / "specs"
        / "pipelines"
        / "reference"
        / "kmeans_single.yaml",
        lines=_single_stage_kmeans_pipeline_lines(fixture, n_clusters=1),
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
    sidecar_summary = relational_summary["sidecars"]["trader_kmeans_v1"]
    cohort_report = sidecar_summary["cohort_report"]

    assert relational_summary["relational_provenance_kind"] == "single_state_v1"
    assert sidecar_summary["sink"] == "stage_evaluator_only"
    assert cohort_report["cluster_sizes"]
    assert cohort_report["clusters"]
    assert cohort_report["label_field"] == "scam_flag"
    assert cohort_report["label_overlay_summary"]["status"] == "computed"
    assert cohort_report["label_overlay_summary"]["field"] == "scam_flag"
    assert cohort_report["label_overlay_summary"]["overlay_type"] == "binary"
    assert cohort_report["silhouette"] == {
        "status": "not_computed",
        "reason": "comparable_transformed_geometry_not_persisted",
        "requires": "persisted comparable transformed geometry for the scored rows",
    }
    assert all(
        cluster_payload["label_overlay_summary"]["status"] == "computed"
        for cluster_payload in cohort_report["clusters"].values()
    )

    evaluator_snapshot = metrics_payload["evaluator_reports"]["kmeans_eval"]
    assert (
        evaluator_snapshot["stage_report_snapshot"]["relational_summary"]["sidecars"][
            "trader_kmeans_v1"
        ]["cohort_report"]["cluster_sizes"]
        == cohort_report["cluster_sizes"]
    )

    assert sidecar_summary["assignments_path"] is None
    assert sidecar_summary["cohort_report_path"] is None
    assert not (
        result.run_root / "sidecars" / "scam_stage" / "trader_kmeans_v1"
    ).exists()

    pipeline_report_markdown = result.pipeline_report_path.read_text(encoding="utf-8")
    assert "relational_summary" in pipeline_report_markdown
    assert "cohort_report" in pipeline_report_markdown
    assert "cluster_sizes" in pipeline_report_markdown


def test_kmeans_stage_evaluator_only_sidecars_survive_cached_prediction_reuse(
    tmp_path: Path,
) -> None:
    """Cached reruns should still surface evaluator-only K-means summaries without copying sidecar files."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)
    install_kmeans_support_specs(fixture)
    materialize_trader_cohort_feature_frame(fixture)

    pipeline_path = write_pipeline_text(
        fixture.ml_lab_root
        / "specs"
        / "pipelines"
        / "reference"
        / "kmeans_stage_evaluator_only_reuse.yaml",
        lines=_single_stage_kmeans_pipeline_lines(fixture, n_clusters=1),
    )

    execute_pipeline_spec(
        pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )
    reused_result = execute_pipeline_spec(
        pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    metrics_payload = json.loads(reused_result.metrics_path.read_text(encoding="utf-8"))
    stage_report = metrics_payload["stage_reports"]["scam_stage"]
    sidecar_summary = stage_report["relational_summary"]["sidecars"]["trader_kmeans_v1"]

    assert sidecar_summary["sink"] == "stage_evaluator_only"
    assert sidecar_summary["cohort_report"]["cluster_sizes"]
    assert sidecar_summary["cohort_report"]["silhouette"]["status"] == "not_computed"
    assert sidecar_summary["assignments_path"] is None
    assert sidecar_summary["cohort_report_path"] is None
    assert any(
        ref.artifact_kind == "prediction" and ref.materialization_status == "reused"
        for ref in reused_result.run_manifest.consumed_artifacts
    )
    assert not (
        reused_result.run_root / "sidecars" / "scam_stage" / "trader_kmeans_v1"
    ).exists()


def test_kmeans_oof_cohort_report_stays_partitioned_by_fitted_state(
    tmp_path: Path,
) -> None:
    """OOF K-means reports should keep raw cluster labels scoped to their fitted state."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)
    install_kmeans_support_specs(fixture)
    materialize_trader_cohort_feature_frame(fixture)
    expand_trader_cohort_train_population(fixture)

    pipeline_path = write_pipeline_text(
        fixture.ml_lab_root / "specs" / "pipelines" / "reference" / "kmeans_oof.yaml",
        lines=_single_stage_kmeans_pipeline_lines(
            fixture,
            n_clusters=1,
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
    sidecar_summary = relational_summary["sidecars"]["trader_kmeans_v1"]
    cohort_report = sidecar_summary["cohort_report"]
    state_groups = cohort_report["state_groups"]
    fit_population_labels = {
        state_payload.get("fit_population_label")
        for state_payload in state_groups.values()
    }

    assert relational_summary["relational_provenance_kind"] == "oof_unified_v1"
    assert cohort_report["state_group_count"] == 3
    assert cohort_report["label_overlay_summary"]["status"] == "computed"
    assert cohort_report["silhouette"]["status"] == "not_computed"
    assert len(state_groups) == cohort_report["state_group_count"]
    assert "cluster_sizes" not in cohort_report
    assert "clusters" not in cohort_report
    assert sum(
        int(state_payload["row_count"]) for state_payload in state_groups.values()
    ) == int(cohort_report["row_count"])
    assert sum(
        int(state_payload["cluster_count"]) for state_payload in state_groups.values()
    ) == int(cohort_report["cluster_count"])
    assert "full_train_heldout_safe" in fit_population_labels
    assert {"fold_0_fit", "fold_1_fit"}.issubset(fit_population_labels)
    assert all(
        state_payload["cluster_sizes"] == {"0": int(state_payload["row_count"])}
        for state_payload in state_groups.values()
    )
    assert all(
        list(state_payload["clusters"]) == ["0"]
        for state_payload in state_groups.values()
    )
    assert all(
        state_payload["label_overlay_summary"]["status"] == "computed"
        for state_payload in state_groups.values()
    )

    evaluator_snapshot = metrics_payload["evaluator_reports"]["kmeans_eval"]
    evaluator_cohort_report = evaluator_snapshot["stage_report_snapshot"][
        "relational_summary"
    ]["sidecars"]["trader_kmeans_v1"]["cohort_report"]
    assert evaluator_cohort_report["state_groups"] == state_groups


def test_kmeans_param_change_invalidates_model_and_prediction_not_feature_frame(
    tmp_path: Path,
) -> None:
    """Changing K-means params should rebuild stage-local artifacts without rematerializing the feature frame."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)
    install_kmeans_support_specs(fixture)
    materialize_trader_cohort_feature_frame(fixture)
    expand_trader_cohort_train_population(fixture)

    pipeline_path = write_pipeline_text(
        fixture.ml_lab_root / "specs" / "pipelines" / "reference" / "kmeans_cache.yaml",
        lines=_single_stage_kmeans_pipeline_lines(fixture, n_clusters=1),
    )
    first_result = execute_pipeline_spec(
        pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )
    first_model_id = next(
        ref.artifact_id
        for ref in first_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "model"
    )
    first_prediction_id = next(
        ref.artifact_id
        for ref in first_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "prediction"
    )
    refreshed_feature_manifest = read_manifest(
        feature_frame_manifest_path(
            fixture.dataset_id,
            TRADER_COHORT_FEATURE_FRAME_ID,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert isinstance(refreshed_feature_manifest, FeatureFrameManifest)
    baseline_feature_fingerprint = refreshed_feature_manifest.artifact_fingerprint

    write_pipeline_text(
        pipeline_path,
        lines=_single_stage_kmeans_pipeline_lines(fixture, n_clusters=2),
    )
    second_result = execute_pipeline_spec(
        pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )
    second_model_id = next(
        ref.artifact_id
        for ref in second_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "model"
    )
    second_prediction_id = next(
        ref.artifact_id
        for ref in second_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "prediction"
    )

    second_feature_manifest = read_manifest(
        feature_frame_manifest_path(
            fixture.dataset_id,
            TRADER_COHORT_FEATURE_FRAME_ID,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert isinstance(second_feature_manifest, FeatureFrameManifest)

    assert first_model_id != second_model_id
    assert first_prediction_id != second_prediction_id
    assert second_feature_manifest.artifact_fingerprint == baseline_feature_fingerprint


def test_kmeans_boolean_overlay_summary_ignores_nulls_and_counts_boolean_values() -> (
    None
):
    """Boolean overlays should be supported without categorical coercion."""

    frame = pd.DataFrame(
        {
            "is_blacklisted": pd.Series(
                [True, False, None, True],
                dtype="boolean",
            )
        }
    )

    summary = _binary_overlay_summary(frame, label_field="is_blacklisted")

    assert summary == {
        "status": "computed",
        "field": "is_blacklisted",
        "overlay_type": "boolean",
        "positive_rate": 2 / 3,
        "positive_count": 2,
        "negative_count": 1,
        "count": 3,
        "supported_overlay_types": ["binary", "boolean"],
    }
