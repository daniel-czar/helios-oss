"""Focused tests for Phase 5 two-stage leakage safety."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from dev.ml_lab.lib.artifacts import read_manifest
from dev.ml_lab.lib.pipeline_executor import execute_pipeline_spec
from dev.ml_lab.lib.manifests import (
    DecisionArtifactManifest,
    ModelArtifactManifest,
    PredictionArtifactManifest,
)
from dev.ml_lab.lib.paths import (
    decision_artifact_data_path,
    feature_frame_data_path,
    prediction_artifact_data_path,
)
from tests.ml_lab.bootstrap_test_helpers import (
    TRAJECTORY_FEATURE_COLUMNS,
    TRAJECTORY_FEATURE_FRAME_ID,
    TRADER_COHORT_FEATURE_FRAME_ID,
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
    materialize_trader_cohort_feature_frame,
)


def test_safe_two_stage_pipeline_uses_oof_upstream_and_filters_downstream_population(
    tmp_path: Path,
) -> None:
    """Safe two-stage execution should filter downstream rows from OOF-safe decisions."""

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
    feature_frame_path = feature_frame_data_path(
        fixture.dataset_id,
        fixture.feature_frame_id,
        ml_lab_root=fixture.ml_lab_root,
    )
    feature_frame = pd.read_parquet(feature_frame_path)
    train_pools = sorted(
        feature_frame.loc[feature_frame["split"] == "train", "pool_address"]
        .astype(str)
        .tolist()
    )
    assert len(train_pools) == 2
    feature_frame.loc[
        feature_frame["pool_address"] == train_pools[0],
        "liquidity_usd",
    ] = 100.0
    feature_frame.loc[
        feature_frame["pool_address"] == train_pools[1],
        "liquidity_usd",
    ] = 900.0
    feature_frame.to_parquet(feature_frame_path, index=False)

    oof_pipeline = fixture.oof_pipeline_path
    oof_pipeline.write_text(
        oof_pipeline.read_text(encoding="utf-8").replace(
            "    policy:\n"
            "      type: threshold\n"
            "      input_head:\n"
            "        stage_id: scam_stage\n"
            "        head_id: scam_screen\n"
            "      field: primary_value\n"
            "      lt: 1.1",
            "    policy:\n"
            "      type: top_k\n"
            "      input_head:\n"
            "        stage_id: scam_stage\n"
            "        head_id: scam_screen\n"
            "      field: primary_value\n"
            "      k: 1",
        ),
        encoding="utf-8",
    )

    result = execute_pipeline_spec(
        fixture.oof_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    prediction_refs = {
        ref.artifact_kind + ":" + ref.artifact_id: ref
        for ref in result.run_manifest.produced_artifacts
        if ref.artifact_kind in {"prediction", "decision"}
    }
    scam_prediction_ref = next(
        ref
        for ref in result.run_manifest.produced_artifacts
        if ref.artifact_kind == "prediction" and "scam_stage" in ref.artifact_id
    )
    buy_prediction_ref = next(
        ref
        for ref in result.run_manifest.produced_artifacts
        if ref.artifact_kind == "prediction" and "buy_stage" in ref.artifact_id
    )
    decision_ref = next(
        ref
        for ref in result.run_manifest.produced_artifacts
        if ref.artifact_kind == "decision"
    )
    del prediction_refs  # sanity-only mapping

    scam_prediction_manifest = read_manifest(
        tmp_path / scam_prediction_ref.canonical_path / "manifest.json"
    )
    buy_prediction_manifest = read_manifest(
        tmp_path / buy_prediction_ref.canonical_path / "manifest.json"
    )
    buy_model_ref = next(
        ref
        for ref in result.run_manifest.produced_artifacts
        if ref.artifact_kind == "model" and "buy_stage" in ref.artifact_id
    )
    buy_model_manifest = read_manifest(
        tmp_path / buy_model_ref.canonical_path / "manifest.json"
    )
    decision_manifest = read_manifest(
        tmp_path / decision_ref.canonical_path / "manifest.json"
    )
    assert isinstance(scam_prediction_manifest, PredictionArtifactManifest)
    assert isinstance(buy_prediction_manifest, PredictionArtifactManifest)
    assert isinstance(buy_model_manifest, ModelArtifactManifest)
    assert isinstance(decision_manifest, DecisionArtifactManifest)
    assert scam_prediction_manifest.split_prediction_roles["train"] == "train_oof"
    assert scam_prediction_manifest.preprocessing_provenance_kind == "oof_unified_v1"

    decision_frame = pd.read_parquet(
        decision_artifact_data_path(
            decision_manifest.decision_artifact_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    buy_prediction_frame = pd.read_parquet(
        prediction_artifact_data_path(
            buy_prediction_manifest.prediction_artifact_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )

    selected_by_split = {
        str(split_name): set(
            split_frame.loc[split_frame["selected"], "pool_address"].astype(str)
        )
        for split_name, split_frame in decision_frame.groupby("split", sort=True)
    }
    buy_by_split = {
        str(split_name): set(split_frame["pool_address"].astype(str))
        for split_name, split_frame in buy_prediction_frame.groupby("split", sort=True)
    }
    assert buy_by_split
    for split_name, buy_pools in buy_by_split.items():
        assert buy_pools <= selected_by_split.get(split_name, set())
    selected_train_pools = set(
        decision_frame.loc[
            (decision_frame["split"] == "train") & decision_frame["selected"],
            "pool_address",
        ].astype(str)
    )
    assert len(selected_train_pools) == 1
    selected_train_pool = next(iter(selected_train_pools))
    filtered_train_pool = next(
        pool_address
        for pool_address in train_pools
        if pool_address != selected_train_pool
    )
    assert buy_model_manifest.preprocessing_provenance["fit_row_count"] == len(
        selected_train_pools
    )
    assert buy_model_manifest.preprocessing_provenance["imputation_values"][
        "liquidity_usd"
    ] == float(
        feature_frame.loc[
            feature_frame["pool_address"] == selected_train_pool,
            "liquidity_usd",
        ].iloc[0]
    )
    assert buy_model_manifest.preprocessing_provenance["imputation_values"][
        "liquidity_usd"
    ] != float(
        feature_frame.loc[
            feature_frame["pool_address"] == filtered_train_pool,
            "liquidity_usd",
        ].iloc[0]
    )


def test_two_stage_kmeans_pipeline_refits_downstream_on_filtered_survivors(
    tmp_path: Path,
) -> None:
    """Downstream K-means should fit only on survivors selected by the upstream OOF gate."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)
    install_kmeans_support_specs(fixture)
    materialize_trader_cohort_feature_frame(fixture)
    expand_trader_cohort_train_population(fixture)

    pipeline_path = write_pipeline_text(
        fixture.ml_lab_root
        / "specs"
        / "pipelines"
        / "reference"
        / "two_stage_kmeans.yaml",
        lines=[
            "schema_version: v1",
            "title: Two Stage Scam Screen To Buy KMeans",
            "pipeline_id: two_stage_scam_screen_to_buy_kmeans_v1",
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
            "      - transform_id: scam_stage_kmeans_v1",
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
            "          n_clusters: 1",
            "          random_state: 42",
            "          input_scaling: zscore_train_only",
            "        output_columns:",
            "          - name: scam_kmeans_nearest_distance",
            "            kind: nearest_centroid_distance",
            "          - name: scam_kmeans_cluster_id",
            "            kind: cluster_label",
            "            output_mode: audit_only",
            "    output_heads:",
            "      - head_id: scam_binary",
            "        task_id: scam_binary",
            "        output_kind: binary_score",
            "    training_policy:",
            "      mode: oof_kfold",
            "      n_splits: 2",
            "      group_key: pool_address",
            "      final_refit: true",
            "  - id: scam_screen",
            "    kind: decision_stage",
            "    depends_on:",
            "      - scam_stage",
            "    policy:",
            "      type: top_k",
            "      input_head:",
            "        stage_id: scam_stage",
            "        head_id: scam_binary",
            "      field: primary_value",
            "      k: 2",
            "  - id: buy_stage",
            "    kind: prediction_stage",
            "    depends_on:",
            "      - scam_screen",
            f"    feature_frame_id: {TRADER_COHORT_FEATURE_FRAME_ID}",
            "    model_id: lgbm_buy_v1",
            "    relational_runtime_features:",
            "      - transform_id: buy_stage_kmeans_v1",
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
            "          n_clusters: 1",
            "          random_state: 42",
            "          input_scaling: zscore_train_only",
            "        output_columns:",
            "          - name: buy_kmeans_nearest_distance",
            "            kind: nearest_centroid_distance",
            "          - name: buy_kmeans_cluster_id",
            "            kind: cluster_label",
            "            output_mode: audit_only",
            "    output_heads:",
            "      - head_id: buy_binary",
            "        task_id: buy_binary",
            "        output_kind: binary_score",
            "    training_policy:",
            "      mode: full_fit",
            "  - id: pipeline_eval",
            "    kind: pipeline_evaluator",
            "    depends_on:",
            "      - buy_stage",
            "    report_policy:",
            "      include_stage_metrics: true",
            "      include_economic_metrics: true",
            "      include_filtered_denominator_disclosure: true",
        ],
    )

    result = execute_pipeline_spec(
        pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    decision_ref = next(
        ref
        for ref in result.run_manifest.produced_artifacts
        if ref.artifact_kind == "decision"
    )
    buy_model_ref = next(
        ref
        for ref in result.run_manifest.produced_artifacts
        if ref.artifact_kind == "model" and "buy_stage" in ref.artifact_id
    )
    buy_prediction_ref = next(
        ref
        for ref in result.run_manifest.produced_artifacts
        if ref.artifact_kind == "prediction" and "buy_stage" in ref.artifact_id
    )

    decision_manifest = read_manifest(
        tmp_path / decision_ref.canonical_path / "manifest.json"
    )
    buy_model_manifest = read_manifest(
        tmp_path / buy_model_ref.canonical_path / "manifest.json"
    )
    buy_prediction_manifest = read_manifest(
        tmp_path / buy_prediction_ref.canonical_path / "manifest.json"
    )
    assert isinstance(decision_manifest, DecisionArtifactManifest)
    assert isinstance(buy_model_manifest, ModelArtifactManifest)
    assert isinstance(buy_prediction_manifest, PredictionArtifactManifest)

    decision_frame = pd.read_parquet(
        decision_artifact_data_path(
            decision_manifest.decision_artifact_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    selected_train_count = int(
        decision_frame.loc[
            (decision_frame["split"] == "train") & decision_frame["selected"],
            "pool_address",
        ]
        .astype(str)
        .nunique()
    )
    assert selected_train_count == 2
    assert (
        buy_model_manifest.relational_provenance["fit_row_count"]
        == selected_train_count
    )
    assert buy_model_manifest.relational_provenance["fit_population_label"] == "train"
    assert buy_prediction_manifest.relational_provenance_kind == "single_state_v1"


def test_two_stage_faiss_pipeline_refits_downstream_on_filtered_survivors(
    tmp_path: Path,
) -> None:
    """Downstream FAISS should fit only on survivors selected by the upstream OOF gate."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)
    install_kmeans_support_specs(fixture)
    materialize_behavior_trajectory_feature_frame(fixture)
    expand_trader_cohort_train_population(
        fixture,
        feature_frame_id=TRAJECTORY_FEATURE_FRAME_ID,
    )

    pipeline_lines = [
        "schema_version: v1",
        "title: Two Stage Scam Screen To Buy FAISS",
        "pipeline_id: two_stage_scam_screen_to_buy_faiss_v1",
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
        "      - transform_id: scam_stage_faiss_v1",
        "        method: faiss_neighbor_features",
        "        input_columns:",
    ]
    pipeline_lines.extend(
        f"          - {column_name}" for column_name in TRAJECTORY_FEATURE_COLUMNS
    )
    pipeline_lines.extend(
        [
            "        params:",
            "          backend: flat",
            "          distance_metric: l2",
            "          input_scaling: zscore_train_only",
            "          k: 1",
            "          self_exclusion: true",
            "        output_columns:",
            "          - name: scam_mean_neighbor_distance",
            "            kind: mean_neighbor_distance",
            "          - name: scam_local_density",
            "            kind: local_density",
            "    output_heads:",
            "      - head_id: scam_binary",
            "        task_id: scam_binary",
            "        output_kind: binary_score",
            "    training_policy:",
            "      mode: oof_kfold",
            "      n_splits: 2",
            "      group_key: pool_address",
            "      final_refit: true",
            "  - id: scam_screen",
            "    kind: decision_stage",
            "    depends_on:",
            "      - scam_stage",
            "    policy:",
            "      type: top_k",
            "      input_head:",
            "        stage_id: scam_stage",
            "        head_id: scam_binary",
            "      field: primary_value",
            "      k: 2",
            "  - id: buy_stage",
            "    kind: prediction_stage",
            "    depends_on:",
            "      - scam_screen",
            f"    feature_frame_id: {TRAJECTORY_FEATURE_FRAME_ID}",
            "    model_id: lgbm_buy_v1",
            "    relational_runtime_features:",
            "      - transform_id: buy_stage_faiss_v1",
            "        method: faiss_neighbor_features",
            "        input_columns:",
        ]
    )
    pipeline_lines.extend(
        f"          - {column_name}" for column_name in TRAJECTORY_FEATURE_COLUMNS
    )
    pipeline_lines.extend(
        [
            "        params:",
            "          backend: flat",
            "          distance_metric: l2",
            "          input_scaling: zscore_train_only",
            "          k: 1",
            "          self_exclusion: true",
            "        output_columns:",
            "          - name: buy_mean_neighbor_distance",
            "            kind: mean_neighbor_distance",
            "          - name: buy_local_density",
            "            kind: local_density",
            "    output_heads:",
            "      - head_id: buy_binary",
            "        task_id: buy_binary",
            "        output_kind: binary_score",
            "    training_policy:",
            "      mode: full_fit",
            "  - id: pipeline_eval",
            "    kind: pipeline_evaluator",
            "    depends_on:",
            "      - buy_stage",
            "    report_policy:",
            "      include_stage_metrics: true",
            "      include_economic_metrics: true",
            "      include_filtered_denominator_disclosure: true",
        ]
    )

    pipeline_path = write_pipeline_text(
        fixture.ml_lab_root
        / "specs"
        / "pipelines"
        / "reference"
        / "two_stage_faiss.yaml",
        lines=pipeline_lines,
    )

    result = execute_pipeline_spec(
        pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    decision_ref = next(
        ref
        for ref in result.run_manifest.produced_artifacts
        if ref.artifact_kind == "decision"
    )
    scam_model_ref = next(
        ref
        for ref in result.run_manifest.produced_artifacts
        if ref.artifact_kind == "model" and "scam_stage" in ref.artifact_id
    )
    buy_model_ref = next(
        ref
        for ref in result.run_manifest.produced_artifacts
        if ref.artifact_kind == "model" and "buy_stage" in ref.artifact_id
    )
    buy_prediction_ref = next(
        ref
        for ref in result.run_manifest.produced_artifacts
        if ref.artifact_kind == "prediction" and "buy_stage" in ref.artifact_id
    )

    decision_manifest = read_manifest(
        tmp_path / decision_ref.canonical_path / "manifest.json"
    )
    scam_model_manifest = read_manifest(
        tmp_path / scam_model_ref.canonical_path / "manifest.json"
    )
    buy_model_manifest = read_manifest(
        tmp_path / buy_model_ref.canonical_path / "manifest.json"
    )
    buy_prediction_manifest = read_manifest(
        tmp_path / buy_prediction_ref.canonical_path / "manifest.json"
    )
    assert isinstance(decision_manifest, DecisionArtifactManifest)
    assert isinstance(scam_model_manifest, ModelArtifactManifest)
    assert isinstance(buy_model_manifest, ModelArtifactManifest)
    assert isinstance(buy_prediction_manifest, PredictionArtifactManifest)

    decision_frame = pd.read_parquet(
        decision_artifact_data_path(
            decision_manifest.decision_artifact_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    selected_train_count = int(
        decision_frame.loc[
            (decision_frame["split"] == "train") & decision_frame["selected"],
            "pool_address",
        ]
        .astype(str)
        .nunique()
    )

    assert selected_train_count == 2
    assert (
        scam_model_manifest.relational_provenance["fit_row_count"]
        > selected_train_count
    )
    assert (
        buy_model_manifest.relational_provenance["fit_row_count"]
        == selected_train_count
    )
    assert buy_model_manifest.relational_provenance["fit_population_label"] == "train"
    assert (
        buy_model_manifest.relational_provenance["transform_states"][0]["transform_id"]
        == "buy_stage_faiss_v1"
    )
    assert buy_prediction_manifest.relational_provenance_kind == "single_state_v1"
