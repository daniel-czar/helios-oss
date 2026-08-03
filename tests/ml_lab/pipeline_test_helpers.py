"""Helpers for synthetic Phase 4 pipeline-execution fixtures."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from dev.ml_lab.scripts.build_feature_frame import main as build_feature_frame_main
from dev.ml_lab.scripts.freeze_dataset import main as freeze_dataset_main
from dev.ml_lab.scripts.make_pool_splits import main as make_pool_splits_main
from dev.ml_lab.scripts.materialize_dense_grid import (
    main as materialize_dense_grid_main,
)
from dev.ml_lab.scripts.materialize_label_view import (
    main as materialize_label_view_main,
)
from tests.ml_lab.bootstrap_test_helpers import (
    BootstrapFixture,
    build_bootstrap_fixture,
    write_trajectory_feature_spec,
    write_trader_cohort_feature_spec,
)


@dataclass(frozen=True)
class PipelineFixture:
    """Synthetic fixture with Phase 4-compatible specs and materialized inputs."""

    bootstrap: BootstrapFixture
    buy_task_spec_path: Path
    exit_task_spec_path: Path
    scam_screen_task_spec_path: Path
    single_stage_pipeline_path: Path
    anomaly_sidecar_pipeline_path: Path
    decision_pipeline_path: Path
    oof_pipeline_path: Path
    ensemble_pipeline_path: Path

    @property
    def ml_lab_root(self) -> Path:
        """Return the fixture ML lab root."""

        return self.bootstrap.ml_lab_root

    @property
    def dataset_id(self) -> str:
        """Return the fixture dataset identifier."""

        return self.bootstrap.dataset_id

    @property
    def export_id(self) -> str:
        """Return the fixture export identifier."""

        return self.bootstrap.export_id

    @property
    def split_id(self) -> str:
        """Return the fixture split identifier."""

        return self.bootstrap.split_id

    @property
    def label_view_id(self) -> str:
        """Return the fixture label-view identifier."""

        return self.bootstrap.label_view_id

    @property
    def feature_frame_id(self) -> str:
        """Return the fixture feature-frame identifier."""

        return self.bootstrap.feature_frame_id


def _write_task_specs(bootstrap: BootstrapFixture) -> tuple[Path, Path, Path]:
    """Write Phase 4-compatible task specs into the synthetic spec tree."""

    specs_root = bootstrap.ml_lab_root / "specs" / "tasks"
    buy_task_path = specs_root / "buy_binary.yaml"
    exit_task_path = specs_root / "exit_multiple_bucket.yaml"
    scam_screen_task_path = specs_root / "scam_screen.yaml"

    buy_task_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Buy Binary Task",
                "task_id: buy_binary",
                "framing: discriminator",
                "supervision_mode: supervised",
                "label_role: target",
                "target_kind: binary",
                f"label_view_id: {bootstrap.label_view_id}",
                "label_fields:",
                "  - r_realizable",
                "target_field: r_realizable",
                "target_definition: r_realizable >= 2.0",
                "cutoff_minutes: 15",
                "default_output_kind: binary_score",
                "primary_metric: average_precision",
                "evaluation_metrics:",
                "  - average_precision",
                "  - roc_auc",
                "  - top_k_precision",
                "prevalence_interpretation: enriched_dataset",
                "",
            ]
        ),
        encoding="utf-8",
    )
    exit_task_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Exit Multiple Bucket Task",
                "task_id: exit_multiple_bucket",
                "framing: estimator",
                "supervision_mode: supervised",
                "label_role: target",
                "target_kind: multiclass",
                f"label_view_id: {bootstrap.label_view_id}",
                "label_fields:",
                "  - r_realizable",
                "target_field: r_realizable",
                "target_definition: bucket realized multiple into 1x/2x/5x/10x",
                "cutoff_minutes: 15",
                "default_output_kind: multiclass_distribution",
                "primary_metric: macro_f1",
                "evaluation_metrics:",
                "  - macro_f1",
                "  - log_loss",
                "prevalence_interpretation: enriched_dataset",
                "",
            ]
        ),
        encoding="utf-8",
    )
    scam_screen_task_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Scam Screening Task",
                "task_id: scam_screen",
                "framing: anomaly_screen",
                "supervision_mode: unsupervised",
                "label_role: none",
                "target_kind: ranking",
                "label_fields: []",
                "target_definition: unsupervised anomaly score for suspicious pools",
                "default_output_kind: anomaly_score",
                "primary_metric: review_yield",
                "evaluation_metrics:",
                "  - review_yield",
                "  - enrichment_at_k",
                "prevalence_interpretation: none",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return buy_task_path, exit_task_path, scam_screen_task_path


def _write_model_specs(bootstrap: BootstrapFixture) -> None:
    """Write the model specs used by the synthetic pipeline fixtures."""

    specs_root = bootstrap.ml_lab_root / "specs" / "models"
    specs_root.mkdir(parents=True, exist_ok=True)

    for file_name, contents in {
        "lgbm_buy_v1.yaml": [
            "schema_version: v1",
            "title: LightGBM Buy Binary Model",
            "model_id: lgbm_buy_v1",
            "family: lightgbm",
            "params:",
            "  objective: binary",
            "  num_leaves: 7",
            "  learning_rate: 0.1",
        ],
        "lgbm_buy_exit_v1.yaml": [
            "schema_version: v1",
            "title: LightGBM Buy And Exit Model",
            "model_id: lgbm_buy_exit_v1",
            "family: lightgbm",
            "params:",
            "  objective: multiclass",
            "  num_class: 4",
            "  learning_rate: 0.1",
        ],
        "lgbm_buy_alt_v1.yaml": [
            "schema_version: v1",
            "title: Alternate LightGBM Buy Binary Model",
            "model_id: lgbm_buy_alt_v1",
            "family: lightgbm",
            "params:",
            "  objective: binary",
            "  num_leaves: 15",
            "  learning_rate: 0.05",
        ],
        "isolation_forest_scam_screen_v1.yaml": [
            "schema_version: v1",
            "title: Isolation Forest Scam Screen Model",
            "model_id: isolation_forest_scam_screen_v1",
            "family: isolation_forest",
            "params:",
            "  contamination: 0.25",
            "  n_estimators: 32",
        ],
    }.items():
        (specs_root / file_name).write_text(
            "\n".join(contents) + "\n", encoding="utf-8"
        )


def _write_pipeline_specs(
    bootstrap: BootstrapFixture,
) -> tuple[Path, Path, Path, Path, Path]:
    """Write the synthetic pipeline specs used by the Phase 4 test suite."""

    specs_root = bootstrap.ml_lab_root / "specs" / "pipelines" / "reference"
    specs_root.mkdir(parents=True, exist_ok=True)
    common_header = [
        "schema_version: v1",
        f"dataset_id: {bootstrap.dataset_id}",
        f"export_id: {bootstrap.export_id}",
        f"default_label_view_id: {bootstrap.label_view_id}",
        f"split_id: {bootstrap.split_id}",
    ]

    single_stage_path = specs_root / "single_stage_buy_binary_v1.yaml"
    single_stage_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Single Stage Buy Binary",
                "pipeline_id: single_stage_buy_binary_v1",
                *common_header[1:],
                "nodes:",
                "  - id: buy_stage",
                "    kind: prediction_stage",
                f"    feature_frame_id: {bootstrap.feature_frame_id}",
                "    model_id: lgbm_buy_v1",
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
                "",
            ]
        ),
        encoding="utf-8",
    )

    anomaly_sidecar_path = specs_root / "anomaly_sidecar_v1.yaml"
    anomaly_sidecar_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Buy Stage With Anomaly Sidecar",
                "pipeline_id: anomaly_sidecar_v1",
                f"dataset_id: {bootstrap.dataset_id}",
                f"export_id: {bootstrap.export_id}",
                f"default_label_view_id: {bootstrap.label_view_id}",
                f"split_id: {bootstrap.split_id}",
                "nodes:",
                "  - id: scam_sidecar",
                "    kind: prediction_stage",
                f"    feature_frame_id: {bootstrap.feature_frame_id}",
                "    model_id: isolation_forest_scam_screen_v1",
                "    output_heads:",
                "      - head_id: scam_screen",
                "        task_id: scam_screen",
                "        output_kind: anomaly_score",
                "    training_policy:",
                "      mode: full_fit",
                "  - id: buy_stage",
                "    kind: prediction_stage",
                f"    feature_frame_id: {bootstrap.feature_frame_id}",
                "    model_id: lgbm_buy_v1",
                "    output_heads:",
                "      - head_id: buy_binary",
                "        task_id: buy_binary",
                "        output_kind: binary_score",
                "    training_policy:",
                "      mode: full_fit",
                "  - id: sidecar_eval",
                "    kind: stage_evaluator",
                "    depends_on:",
                "      - scam_sidecar",
                "    target_stage_id: scam_sidecar",
                "    metrics:",
                "      - review_yield",
                "      - enrichment_at_k",
                "  - id: pipeline_eval",
                "    kind: pipeline_evaluator",
                "    depends_on:",
                "      - scam_sidecar",
                "      - buy_stage",
                "    report_policy:",
                "      include_stage_metrics: true",
                "      include_economic_metrics: true",
                "      include_filtered_denominator_disclosure: true",
                "",
            ]
        ),
        encoding="utf-8",
    )

    decision_pipeline_path = specs_root / "two_stage_scam_screen_buy_full_fit_v1.yaml"
    decision_pipeline_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Two Stage Scam Screen To Buy Full Fit",
                "pipeline_id: two_stage_scam_screen_buy_full_fit_v1",
                f"dataset_id: {bootstrap.dataset_id}",
                f"export_id: {bootstrap.export_id}",
                f"split_id: {bootstrap.split_id}",
                "nodes:",
                "  - id: scam_stage",
                "    kind: prediction_stage",
                f"    feature_frame_id: {bootstrap.feature_frame_id}",
                "    model_id: isolation_forest_scam_screen_v1",
                "    output_heads:",
                "      - head_id: scam_screen",
                "        task_id: scam_screen",
                "        output_kind: anomaly_score",
                "    training_policy:",
                "      mode: full_fit",
                "  - id: scam_gate",
                "    kind: decision_stage",
                "    depends_on:",
                "      - scam_stage",
                "    policy:",
                "      type: threshold",
                "      input_head:",
                "        stage_id: scam_stage",
                "        head_id: scam_screen",
                "      field: primary_value",
                "      lt: 1.1",
                "  - id: buy_stage",
                "    kind: prediction_stage",
                "    depends_on:",
                "      - scam_gate",
                f"    feature_frame_id: {bootstrap.feature_frame_id}",
                "    model_id: lgbm_buy_v1",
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
                "",
            ]
        ),
        encoding="utf-8",
    )

    oof_pipeline_path = specs_root / "two_stage_scam_screen_buy_oof_v1.yaml"
    oof_pipeline_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Two Stage Scam Screen To Buy OOF",
                "pipeline_id: two_stage_scam_screen_buy_oof_v1",
                f"dataset_id: {bootstrap.dataset_id}",
                f"export_id: {bootstrap.export_id}",
                f"split_id: {bootstrap.split_id}",
                "nodes:",
                "  - id: scam_stage",
                "    kind: prediction_stage",
                f"    feature_frame_id: {bootstrap.feature_frame_id}",
                "    model_id: isolation_forest_scam_screen_v1",
                "    output_heads:",
                "      - head_id: scam_screen",
                "        task_id: scam_screen",
                "        output_kind: anomaly_score",
                "    training_policy:",
                "      mode: oof_kfold",
                "      n_splits: 2",
                "      group_key: pool_address",
                "      final_refit: true",
                "  - id: scam_gate",
                "    kind: decision_stage",
                "    depends_on:",
                "      - scam_stage",
                "    policy:",
                "      type: threshold",
                "      input_head:",
                "        stage_id: scam_stage",
                "        head_id: scam_screen",
                "      field: primary_value",
                "      lt: 1.1",
                "  - id: buy_stage",
                "    kind: prediction_stage",
                "    depends_on:",
                "      - scam_gate",
                f"    feature_frame_id: {bootstrap.feature_frame_id}",
                "    model_id: lgbm_buy_v1",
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
                "",
            ]
        ),
        encoding="utf-8",
    )

    ensemble_pipeline_path = specs_root / "compatible_head_ensemble_full_fit_v1.yaml"
    ensemble_pipeline_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Compatible Head Ensemble Full Fit",
                "pipeline_id: compatible_head_ensemble_full_fit_v1",
                *common_header[1:],
                "nodes:",
                "  - id: buy_lgbm_stage",
                "    kind: prediction_stage",
                f"    feature_frame_id: {bootstrap.feature_frame_id}",
                "    model_id: lgbm_buy_v1",
                "    output_heads:",
                "      - head_id: buy_binary",
                "        task_id: buy_binary",
                "        output_kind: binary_score",
                "    training_policy:",
                "      mode: full_fit",
                "  - id: buy_alt_stage",
                "    kind: prediction_stage",
                f"    feature_frame_id: {bootstrap.feature_frame_id}",
                "    model_id: lgbm_buy_alt_v1",
                "    output_heads:",
                "      - head_id: buy_binary",
                "        task_id: buy_binary",
                "        output_kind: binary_score",
                "    training_policy:",
                "      mode: full_fit",
                "  - id: buy_ensemble",
                "    kind: ensemble_stage",
                "    depends_on:",
                "      - buy_lgbm_stage",
                "      - buy_alt_stage",
                "    inputs:",
                "      - stage_id: buy_lgbm_stage",
                "        head_id: buy_binary",
                "      - stage_id: buy_alt_stage",
                "        head_id: buy_binary",
                "    policy:",
                "      type: weighted_score",
                "      weights:",
                "        buy_lgbm_stage: 0.6",
                "        buy_alt_stage: 0.4",
                "    output_head:",
                "      head_id: buy_binary_ensemble",
                "      task_id: buy_binary",
                "      output_kind: binary_score",
                "  - id: pipeline_eval",
                "    kind: pipeline_evaluator",
                "    depends_on:",
                "      - buy_ensemble",
                "    report_policy:",
                "      include_stage_metrics: true",
                "      include_economic_metrics: true",
                "      include_filtered_denominator_disclosure: true",
                "",
            ]
        ),
        encoding="utf-8",
    )

    return (
        single_stage_path,
        anomaly_sidecar_path,
        decision_pipeline_path,
        oof_pipeline_path,
        ensemble_pipeline_path,
    )


def build_pipeline_fixture(tmp_path: Path) -> PipelineFixture:
    """Create a synthetic ML-lab tree with Phase 4-compatible specs."""

    bootstrap = build_bootstrap_fixture(tmp_path)
    bootstrap.feature_spec_path.write_text(
        bootstrap.feature_spec_path.read_text(encoding="utf-8").replace(
            "  imputation: median",
            "  imputation: none",
            1,
        ),
        encoding="utf-8",
    )
    buy_task_path, exit_task_path, scam_screen_task_path = _write_task_specs(bootstrap)
    _write_model_specs(bootstrap)
    (
        single_stage_path,
        anomaly_sidecar_path,
        decision_pipeline_path,
        oof_pipeline_path,
        ensemble_pipeline_path,
    ) = _write_pipeline_specs(bootstrap)
    return PipelineFixture(
        bootstrap=bootstrap,
        buy_task_spec_path=buy_task_path,
        exit_task_spec_path=exit_task_path,
        scam_screen_task_spec_path=scam_screen_task_path,
        single_stage_pipeline_path=single_stage_path,
        anomaly_sidecar_pipeline_path=anomaly_sidecar_path,
        decision_pipeline_path=decision_pipeline_path,
        oof_pipeline_path=oof_pipeline_path,
        ensemble_pipeline_path=ensemble_pipeline_path,
    )


def materialize_pipeline_inputs(fixture: PipelineFixture) -> None:
    """Freeze and materialize the synthetic inputs required for Phase 4 execution."""

    bootstrap = fixture.bootstrap
    assert (
        freeze_dataset_main(
            [
                "--dataset-spec",
                str(bootstrap.dataset_spec_path),
                "--ml-lab-root",
                str(bootstrap.ml_lab_root),
            ]
        )
        == 0
    )
    assert (
        materialize_dense_grid_main(
            [
                "--dataset",
                bootstrap.dataset_id,
                "--export",
                bootstrap.export_id,
                "--ml-lab-root",
                str(bootstrap.ml_lab_root),
            ]
        )
        == 0
    )
    assert (
        materialize_label_view_main(
            [
                "--label-spec",
                str(bootstrap.label_spec_path),
                "--dataset",
                bootstrap.dataset_id,
                "--export",
                bootstrap.export_id,
                "--ml-lab-root",
                str(bootstrap.ml_lab_root),
            ]
        )
        == 0
    )
    assert (
        make_pool_splits_main(
            [
                "--split-spec",
                str(bootstrap.split_spec_path),
                "--dataset",
                bootstrap.dataset_id,
                "--export",
                bootstrap.export_id,
                "--label-view",
                bootstrap.label_view_id,
                "--ml-lab-root",
                str(bootstrap.ml_lab_root),
            ]
        )
        == 0
    )
    assert (
        build_feature_frame_main(
            [
                "--feature-spec",
                str(bootstrap.feature_spec_path),
                "--dataset",
                bootstrap.dataset_id,
                "--export",
                bootstrap.export_id,
                "--split",
                bootstrap.split_id,
                "--task-spec",
                str(fixture.buy_task_spec_path),
                "--ml-lab-root",
                str(bootstrap.ml_lab_root),
            ]
        )
        == 0
    )


def materialize_trader_cohort_feature_frame(
    fixture: PipelineFixture,
    *,
    task_spec_path: Path | None = None,
) -> Path:
    """Build the Run 2 trader-cohort feature frame into one synthetic fixture."""

    bootstrap = fixture.bootstrap
    feature_spec_path = write_trader_cohort_feature_spec(
        ml_lab_root=bootstrap.ml_lab_root,
        dataset_id=bootstrap.dataset_id,
        export_id=bootstrap.export_id,
        representation_id=bootstrap.representation_id,
    )
    assert (
        build_feature_frame_main(
            [
                "--feature-spec",
                str(feature_spec_path),
                "--dataset",
                bootstrap.dataset_id,
                "--export",
                bootstrap.export_id,
                "--split",
                bootstrap.split_id,
                "--task-spec",
                str(task_spec_path or fixture.buy_task_spec_path),
                "--ml-lab-root",
                str(bootstrap.ml_lab_root),
            ]
        )
        == 0
    )
    return feature_spec_path


def materialize_behavior_trajectory_feature_frame(
    fixture: PipelineFixture,
    *,
    task_spec_path: Path | None = None,
) -> Path:
    """Build the Run 4A behavior-trajectory feature frame into one fixture."""

    bootstrap = fixture.bootstrap
    feature_spec_path = write_trajectory_feature_spec(
        ml_lab_root=bootstrap.ml_lab_root,
        dataset_id=bootstrap.dataset_id,
        export_id=bootstrap.export_id,
        representation_id=bootstrap.representation_id,
    )
    feature_spec_path.write_text(
        feature_spec_path.read_text(encoding="utf-8").replace(
            "  imputation: median",
            "  imputation: none",
            1,
        ),
        encoding="utf-8",
    )
    assert (
        build_feature_frame_main(
            [
                "--feature-spec",
                str(feature_spec_path),
                "--dataset",
                bootstrap.dataset_id,
                "--export",
                bootstrap.export_id,
                "--split",
                bootstrap.split_id,
                "--task-spec",
                str(task_spec_path or fixture.buy_task_spec_path),
                "--ml-lab-root",
                str(bootstrap.ml_lab_root),
            ]
        )
        == 0
    )
    return feature_spec_path
