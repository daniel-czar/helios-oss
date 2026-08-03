"""Helpers for Run 3 K-means pipeline tests."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from dev.ml_lab.lib.paths import feature_frame_data_path, label_view_data_path
from tests.ml_lab.bootstrap_test_helpers import TRADER_COHORT_FEATURE_FRAME_ID
from tests.ml_lab.pipeline_test_helpers import PipelineFixture


def install_kmeans_support_specs(fixture: PipelineFixture) -> None:
    """Install the weakly supervised support specs used by K-means references."""

    tasks_root = fixture.ml_lab_root / "specs" / "tasks"
    models_root = fixture.ml_lab_root / "specs" / "models"

    tasks_root.joinpath("scam_binary.yaml").write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Scam Binary Task",
                "task_id: scam_binary",
                "framing: discriminator",
                "supervision_mode: weakly_supervised",
                "label_role: target",
                "target_kind: binary",
                f"label_view_id: {fixture.label_view_id}",
                "label_fields:",
                "  - scam_flag",
                "target_field: scam_flag",
                "target_definition: weak scam indicator equals 1",
                "default_output_kind: binary_score",
                "primary_metric: average_precision",
                "evaluation_metrics:",
                "  - average_precision",
                "  - roc_auc",
                "prevalence_interpretation: enriched_dataset",
                "",
            ]
        ),
        encoding="utf-8",
    )
    models_root.joinpath("lgbm_scam_v1.yaml").write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: LightGBM Scam Binary Model",
                "model_id: lgbm_scam_v1",
                "family: lightgbm",
                "params:",
                "  objective: binary",
                "  num_leaves: 15",
                "  learning_rate: 0.05",
                "",
            ]
        ),
        encoding="utf-8",
    )


def expand_trader_cohort_train_population(
    fixture: PipelineFixture,
    *,
    extra_variants_per_train_row: int = 2,
    feature_frame_id: str = TRADER_COHORT_FEATURE_FRAME_ID,
) -> None:
    """Duplicate train rows with unique pool IDs so OOF K-means has enough fit rows."""

    feature_path = feature_frame_data_path(
        fixture.dataset_id,
        feature_frame_id,
        ml_lab_root=fixture.ml_lab_root,
    )
    label_path = label_view_data_path(
        fixture.dataset_id,
        fixture.label_view_id,
        ml_lab_root=fixture.ml_lab_root,
    )
    feature_frame = pd.read_parquet(feature_path)
    label_frame = pd.read_parquet(label_path)

    train_rows = feature_frame.loc[feature_frame["split"] == "train"].copy()
    synthetic_feature_rows: list[pd.Series] = []
    synthetic_label_rows: list[pd.Series] = []
    for row_index, (_, feature_row) in enumerate(train_rows.iterrows()):
        source_pool_address = str(feature_row["pool_address"])
        label_row = label_frame.loc[
            label_frame["pool_address"].astype(str) == source_pool_address
        ].iloc[0]
        for variant in range(extra_variants_per_train_row):
            new_pool_address = f"{source_pool_address}_clone_{row_index}_{variant}"
            cloned_feature_row = feature_row.copy()
            cloned_feature_row["pool_address"] = new_pool_address
            for column_name in feature_frame.columns:
                if column_name in {"pool_address", "split"}:
                    continue
                raw_value = cloned_feature_row[column_name]
                if isinstance(raw_value, (int, float)):
                    cloned_feature_row[column_name] = raw_value * (
                        1.0 + (0.05 * (variant + 1))
                    )
            synthetic_feature_rows.append(cloned_feature_row)

            cloned_label_row = label_row.copy()
            cloned_label_row["pool_address"] = new_pool_address
            synthetic_label_rows.append(cloned_label_row)

    if synthetic_feature_rows:
        feature_frame = pd.concat(
            [feature_frame, pd.DataFrame(synthetic_feature_rows)],
            ignore_index=True,
            sort=False,
        )
        feature_frame.to_parquet(feature_path, index=False)
    if synthetic_label_rows:
        label_frame = pd.concat(
            [label_frame, pd.DataFrame(synthetic_label_rows)],
            ignore_index=True,
            sort=False,
        )
        label_frame.to_parquet(label_path, index=False)


def write_pipeline_text(path: Path, *, lines: list[str]) -> Path:
    """Write a compact pipeline YAML document for one test."""

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
