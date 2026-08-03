"""Tests for the fresh PumpSwap Pull A-D research population view."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from dev.ml_lab.lib.artifacts import write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    RAW_POOL_MEMBERSHIP_TABLE,
    RAW_POOL_METADATA_TABLE,
    write_json_file,
    write_parquet_dataframe,
)
from dev.ml_lab.lib.fresh_pumpswap_pull_ad import (
    DATASET_ID,
    LABEL_SOURCE_ID,
    POPULATION_VIEW_ID,
    TARGET_MATRIX_ID,
    WINNER_DISCRIMINATOR_EXCLUSIONS_RELPATH,
    WINNER_DISCRIMINATOR_VIEW_ID,
    FreshPumpSwapPullAdError,
    materialize_fresh_pumpswap_population_view,
    materialize_fresh_pumpswap_winner_discriminator_cohort,
    population_input_root,
    population_view_data_path,
    winner_discriminator_data_path,
)
from dev.ml_lab.lib.manifests import (
    DatasetExportManifest,
    LabelSourceManifest,
    ProducerCodeManifest,
    TargetMatrixManifest,
    UpstreamArtifactRef,
)
from dev.ml_lab.lib.paths import (
    dataset_export_manifest_path,
    dataset_export_table_file_path,
    label_source_data_path,
    label_source_manifest_path,
    target_matrix_data_path,
    target_matrix_manifest_path,
)


def _producer() -> ProducerCodeManifest:
    """Return a minimal valid producer manifest."""

    return ProducerCodeManifest(
        entrypoint_path="tests/ml_lab/test_fresh_pumpswap_pull_ad.py",
        resolved_file_paths=("tests/ml_lab/test_fresh_pumpswap_pull_ad.py",),
        producer_code_fingerprint="test-producer",
    )


def _upstream(export_id: str) -> UpstreamArtifactRef:
    """Return a dataset-export upstream reference."""

    return UpstreamArtifactRef(
        artifact_kind="dataset_export",
        artifact_id=export_id,
        artifact_fingerprint=f"{export_id}-fingerprint",
    )


def _write_chunk_manifest(
    ml_lab_root: Path,
    *,
    chunks: list[dict[str, object]],
) -> None:
    """Write a synthetic Pull A-D chunk manifest."""

    root = population_input_root(ml_lab_root=ml_lab_root)
    root.mkdir(parents=True, exist_ok=True)
    write_json_file(
        root / "chunk_manifest.json",
        {
            "schema_version": "v1",
            "dataset_id": DATASET_ID,
            "population_view_id": POPULATION_VIEW_ID,
            "population_window_id": "exact_pull_a_d",
            "program_id": "pumpswap",
            "population_start_ts": "2026-04-24T00:00:00Z",
            "population_end_ts": "2026-05-01T17:19:07Z",
            "chunk_count": len(chunks),
            "pool_count": sum(int(chunk["pool_count"]) for chunk in chunks),
            "chunks": chunks,
        },
    )


def _write_export_artifacts(
    ml_lab_root: Path,
    *,
    export_id: str,
    pools: list[dict[str, object]],
    targets: list[dict[str, object]],
    labels: list[dict[str, object]],
) -> None:
    """Write minimal chunk artifacts consumed by the population materializer."""

    membership = pd.DataFrame(
        [{"pool_address": str(pool["pool_address"])} for pool in pools]
    )
    metadata = pd.DataFrame(pools)
    target_frame = pd.DataFrame(targets)
    label_frame = pd.DataFrame(labels)
    write_parquet_dataframe(
        membership,
        dataset_export_table_file_path(
            DATASET_ID,
            export_id,
            "raw",
            RAW_POOL_MEMBERSHIP_TABLE,
            ml_lab_root=ml_lab_root,
        ),
    )
    write_parquet_dataframe(
        metadata,
        dataset_export_table_file_path(
            DATASET_ID,
            export_id,
            "raw",
            RAW_POOL_METADATA_TABLE,
            ml_lab_root=ml_lab_root,
        ),
    )
    write_parquet_dataframe(
        target_frame,
        target_matrix_data_path(
            DATASET_ID,
            export_id,
            TARGET_MATRIX_ID,
            ml_lab_root=ml_lab_root,
        ),
    )
    write_parquet_dataframe(
        label_frame,
        label_source_data_path(
            DATASET_ID,
            export_id,
            LABEL_SOURCE_ID,
            ml_lab_root=ml_lab_root,
        ),
    )

    write_manifest(
        DatasetExportManifest(
            dataset_id=DATASET_ID,
            export_id=export_id,
            membership_oracle_path=f"{export_id}.csv",
            row_counts={
                RAW_POOL_MEMBERSHIP_TABLE: len(membership),
                RAW_POOL_METADATA_TABLE: len(metadata),
            },
            source_table_names=(RAW_POOL_MEMBERSHIP_TABLE, RAW_POOL_METADATA_TABLE),
            source_provenance={"source_bundle_kind": "prod_db_dense_15s_v1"},
            artifact_fingerprint=f"{export_id}-fingerprint",
            producer=_producer(),
        ),
        dataset_export_manifest_path(DATASET_ID, export_id, ml_lab_root=ml_lab_root),
    )
    write_manifest(
        TargetMatrixManifest(
            dataset_id=DATASET_ID,
            export_id=export_id,
            target_matrix_id=TARGET_MATRIX_ID,
            target_recipe_id=TARGET_MATRIX_ID,
            recipe_kind="r_realizable_custom",
            target_input_source_kind="frozen_export_raw_tables_v1",
            output_columns=("r_realizable_60s_at_2min",),
            recipe_parameters={"cutoff_minutes": [2], "persistence_seconds": 60},
            required_source_tables=(RAW_POOL_MEMBERSHIP_TABLE,),
            upstream_artifacts=(_upstream(export_id),),
            membership_pool_count=len(membership),
            row_count=len(membership),
            all_null_row_count=0,
            all_null_reason_counts={},
            artifact_fingerprint=f"{export_id}-target-fingerprint",
            producer=_producer(),
        ),
        target_matrix_manifest_path(
            DATASET_ID,
            export_id,
            TARGET_MATRIX_ID,
            ml_lab_root=ml_lab_root,
        ),
    )
    write_manifest(
        LabelSourceManifest(
            dataset_id=DATASET_ID,
            export_id=export_id,
            label_source_id=LABEL_SOURCE_ID,
            source_kind="csv_column_mapping",
            original_path="labels.csv",
            content_hash="content-hash",
            data_fingerprint="stable-label-data",
            join_key="pool_address",
            output_columns=(
                "label_pool_date",
                "organic_manipulated_label",
                "organic_manipulated_comment",
            ),
            column_mapping={
                "label_pool_date": "pool_date",
                "organic_manipulated_label": "label",
                "organic_manipulated_comment": "comment",
            },
            dedupe_policy="fail",
            parser_version="csv_pool_address_column_mapping_v1",
            upstream_artifacts=(_upstream(export_id),),
            row_count=len(label_frame),
            unmatched_row_count=len(label_frame) - len(membership),
            artifact_fingerprint=f"{export_id}-label-fingerprint",
            producer=_producer(),
        ),
        label_source_manifest_path(
            DATASET_ID,
            export_id,
            LABEL_SOURCE_ID,
            ml_lab_root=ml_lab_root,
        ),
    )


def test_materialize_fresh_pumpswap_population_view_unions_chunks(
    tmp_path: Path,
) -> None:
    """The Pull A-D view should retain unlabeled rows and bucket the population."""

    ml_lab_root = tmp_path / "ml_lab"
    chunks = [
        {
            "export_id": "chunk_a",
            "population_start_ts": "2026-04-24T00:00:00Z",
            "population_end_ts": "2026-04-25T00:00:00Z",
            "pool_count": 2,
        },
        {
            "export_id": "chunk_b",
            "population_start_ts": "2026-04-25T00:00:00Z",
            "population_end_ts": "2026-04-26T00:00:00Z",
            "pool_count": 2,
        },
    ]
    _write_chunk_manifest(ml_lab_root, chunks=chunks)
    labels = [
        {
            "pool_address": "pool_alpha",
            "label_pool_date": "2026-04-24",
            "organic_manipulated_label": "organic",
            "organic_manipulated_comment": "real",
        },
        {
            "pool_address": "pool_gamma",
            "label_pool_date": "2026-04-25",
            "organic_manipulated_label": "manipulated",
            "organic_manipulated_comment": "staircase",
        },
        {
            "pool_address": "outside_pool",
            "label_pool_date": "2026-04-25",
            "organic_manipulated_label": "organic",
            "organic_manipulated_comment": "outside",
        },
    ]
    _write_export_artifacts(
        ml_lab_root,
        export_id="chunk_a",
        pools=[
            {
                "pool_address": "pool_alpha",
                "created_time": "2026-04-24T01:00:00Z",
            },
            {
                "pool_address": "pool_beta",
                "created_time": "2026-04-24T02:00:00Z",
            },
        ],
        targets=[
            {"pool_address": "pool_alpha", "r_realizable_60s_at_2min": 4.0},
            {"pool_address": "pool_beta", "r_realizable_60s_at_2min": 2.8},
        ],
        labels=labels,
    )
    _write_export_artifacts(
        ml_lab_root,
        export_id="chunk_b",
        pools=[
            {
                "pool_address": "pool_gamma",
                "created_time": "2026-04-25T01:00:00Z",
            },
            {
                "pool_address": "pool_delta",
                "created_time": "2026-04-25T02:00:00Z",
            },
        ],
        targets=[
            {"pool_address": "pool_gamma", "r_realizable_60s_at_2min": 4.5},
            {"pool_address": "pool_delta", "r_realizable_60s_at_2min": None},
        ],
        labels=labels,
    )

    manifest = materialize_fresh_pumpswap_population_view(ml_lab_root=ml_lab_root)
    assert manifest["row_count"] == 4
    assert manifest["label_counts"] == {
        "manipulated": 1,
        "organic": 1,
        "unlabeled": 2,
    }
    assert manifest["bucket_counts"] == {
        "easy_loser": 1,
        "hard_loser": 1,
        "manipulated_winner": 1,
        "manipulated_labeled_below_winner_cutoff": 0,
        "medium_loser": 0,
        "near_winner_unlabeled": 0,
        "organic_winner": 1,
        "organic_labeled_below_winner_cutoff": 0,
        "unclear_labeled": 0,
    }

    frame = pd.read_parquet(population_view_data_path(ml_lab_root=ml_lab_root))
    assert len(frame) == 4
    alpha = frame.loc[frame["pool_address"] == "pool_alpha"].iloc[0]
    assert alpha["organic_manipulated_comment"] == "real"
    assert alpha["population_bucket"] == "organic_winner"


def test_materialize_fresh_pumpswap_population_view_rejects_duplicate_pool(
    tmp_path: Path,
) -> None:
    """The union must fail closed if chunk boundaries overlap."""

    ml_lab_root = tmp_path / "ml_lab"
    _write_chunk_manifest(
        ml_lab_root,
        chunks=[
            {
                "export_id": "chunk_a",
                "population_start_ts": "2026-04-24T00:00:00Z",
                "population_end_ts": "2026-04-25T00:00:00Z",
                "pool_count": 1,
            },
            {
                "export_id": "chunk_b",
                "population_start_ts": "2026-04-25T00:00:00Z",
                "population_end_ts": "2026-04-26T00:00:00Z",
                "pool_count": 1,
            },
        ],
    )
    labels = [
        {
            "pool_address": "pool_alpha",
            "label_pool_date": "2026-04-24",
            "organic_manipulated_label": "organic",
            "organic_manipulated_comment": "real",
        }
    ]
    for export_id, created_time in (
        ("chunk_a", "2026-04-24T01:00:00Z"),
        ("chunk_b", "2026-04-25T01:00:00Z"),
    ):
        _write_export_artifacts(
            ml_lab_root,
            export_id=export_id,
            pools=[
                {
                    "pool_address": "pool_alpha",
                    "created_time": created_time,
                }
            ],
            targets=[{"pool_address": "pool_alpha", "r_realizable_60s_at_2min": 4.0}],
            labels=labels,
        )

    with pytest.raises(FreshPumpSwapPullAdError, match="duplicate pool_address"):
        materialize_fresh_pumpswap_population_view(ml_lab_root=ml_lab_root)


def test_materialize_fresh_pumpswap_population_view_writes_manifest(
    tmp_path: Path,
) -> None:
    """The custom manifest should point at the materialized parquet artifact."""

    ml_lab_root = tmp_path / "ml_lab"
    _write_chunk_manifest(
        ml_lab_root,
        chunks=[
            {
                "export_id": "chunk_a",
                "population_start_ts": "2026-04-24T00:00:00Z",
                "population_end_ts": "2026-04-25T00:00:00Z",
                "pool_count": 1,
            }
        ],
    )
    _write_export_artifacts(
        ml_lab_root,
        export_id="chunk_a",
        pools=[{"pool_address": "pool_alpha", "created_time": "2026-04-24T01:00:00Z"}],
        targets=[{"pool_address": "pool_alpha", "r_realizable_60s_at_2min": 4.0}],
        labels=[
            {
                "pool_address": "pool_alpha",
                "label_pool_date": "2026-04-24",
                "organic_manipulated_label": "organic",
                "organic_manipulated_comment": "real",
            }
        ],
    )

    manifest = materialize_fresh_pumpswap_population_view(ml_lab_root=ml_lab_root)
    manifest_path = (
        ml_lab_root
        / "datasets"
        / DATASET_ID
        / "research_views"
        / (POPULATION_VIEW_ID)
        / "manifest.json"
    )
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert payload["artifact_fingerprint"] == manifest["artifact_fingerprint"]
    assert payload["data_path"].endswith("data/population.parquet")


def test_materialize_winner_discriminator_cohort_uses_practical_floor(
    tmp_path: Path,
) -> None:
    """The first discriminator cohort should not use population_bucket as class."""

    ml_lab_root = tmp_path / "ml_lab"
    null_target_pool = "pool_null_target_excluded"
    exclusions_path = ml_lab_root / WINNER_DISCRIMINATOR_EXCLUSIONS_RELPATH
    exclusions_path.parent.mkdir(parents=True, exist_ok=True)
    exclusions_path.write_text(f"{null_target_pool}\n", encoding="utf-8")
    pools = [
        {
            "pool_address": "pool_organic_high",
            "created_time": "2026-04-24T01:00:00Z",
        },
        {
            "pool_address": "pool_organic_floor",
            "created_time": "2026-04-24T01:01:00Z",
        },
        {
            "pool_address": "pool_manipulated_floor",
            "created_time": "2026-04-24T01:02:00Z",
        },
        {
            "pool_address": "pool_manipulated_low",
            "created_time": "2026-04-24T01:03:00Z",
        },
        {
            "pool_address": null_target_pool,
            "created_time": "2026-04-24T01:04:00Z",
        },
        {
            "pool_address": "pool_unlabeled_high",
            "created_time": "2026-04-24T01:05:00Z",
        },
        {
            "pool_address": "pool_unclear_high",
            "created_time": "2026-04-24T01:06:00Z",
        },
    ]
    _write_chunk_manifest(
        ml_lab_root,
        chunks=[
            {
                "export_id": "chunk_a",
                "population_start_ts": "2026-04-24T00:00:00Z",
                "population_end_ts": "2026-04-25T00:00:00Z",
                "pool_count": len(pools),
            }
        ],
    )
    labels = [
        {
            "pool_address": "pool_organic_high",
            "label_pool_date": "2026-04-24",
            "organic_manipulated_label": "organic",
            "organic_manipulated_comment": "strong",
        },
        {
            "pool_address": "pool_organic_floor",
            "label_pool_date": "2026-04-24",
            "organic_manipulated_label": "organic",
            "organic_manipulated_comment": "floor",
        },
        {
            "pool_address": "pool_manipulated_floor",
            "label_pool_date": "2026-04-24",
            "organic_manipulated_label": "manipulated",
            "organic_manipulated_comment": "floor",
        },
        {
            "pool_address": "pool_manipulated_low",
            "label_pool_date": "2026-04-24",
            "organic_manipulated_label": "manipulated",
            "organic_manipulated_comment": "low",
        },
        {
            "pool_address": null_target_pool,
            "label_pool_date": "2026-04-24",
            "organic_manipulated_label": "manipulated",
            "organic_manipulated_comment": "null target",
        },
        {
            "pool_address": "pool_unclear_high",
            "label_pool_date": "2026-04-24",
            "organic_manipulated_label": "unclear",
            "organic_manipulated_comment": "unclear",
        },
        {
            "pool_address": "outside_pool",
            "label_pool_date": "2026-04-24",
            "organic_manipulated_label": "organic",
            "organic_manipulated_comment": "outside",
        },
        {
            "pool_address": "outside_pool_2",
            "label_pool_date": "2026-04-24",
            "organic_manipulated_label": "manipulated",
            "organic_manipulated_comment": "outside",
        },
    ]
    _write_export_artifacts(
        ml_lab_root,
        export_id="chunk_a",
        pools=pools,
        targets=[
            {
                "pool_address": "pool_organic_high",
                "r_realizable_60s_at_2min": 4.2,
            },
            {
                "pool_address": "pool_organic_floor",
                "r_realizable_60s_at_2min": 3.49,
            },
            {
                "pool_address": "pool_manipulated_floor",
                "r_realizable_60s_at_2min": 3.5,
            },
            {
                "pool_address": "pool_manipulated_low",
                "r_realizable_60s_at_2min": 0.155,
            },
            {
                "pool_address": null_target_pool,
                "r_realizable_60s_at_2min": None,
            },
            {
                "pool_address": "pool_unlabeled_high",
                "r_realizable_60s_at_2min": 10.0,
            },
            {
                "pool_address": "pool_unclear_high",
                "r_realizable_60s_at_2min": 9.0,
            },
        ],
        labels=labels,
    )
    materialize_fresh_pumpswap_population_view(ml_lab_root=ml_lab_root)

    manifest = materialize_fresh_pumpswap_winner_discriminator_cohort(
        ml_lab_root=ml_lab_root
    )

    assert manifest["cohort_view_id"] == WINNER_DISCRIMINATOR_VIEW_ID
    assert manifest["r_realizable_60s_v1_semantics_changed"] is False
    assert manifest["summary"]["included_label_counts"] == {
        "manipulated": 1,
        "organic": 2,
    }
    assert manifest["summary"]["included_null_target_count"] == 0
    assert manifest["summary"]["included_unlabeled_count"] == 0
    assert manifest["summary"]["included_unclear_count"] == 0
    assert manifest["summary"]["included_labeled_below_original_cutoff_count"] == 2
    assert manifest["summary"]["excluded_labeled_below_original_cutoff_count"] == 2
    assert (
        manifest["class_definition"][
            "does_not_use_population_bucket_as_class_definition"
        ]
        is True
    )

    cohort = pd.read_parquet(winner_discriminator_data_path(ml_lab_root=ml_lab_root))
    assert set(cohort["pool_address"]) == {
        "pool_organic_high",
        "pool_organic_floor",
        "pool_manipulated_floor",
    }
    assert null_target_pool not in set(cohort["pool_address"])
    assert cohort["r_realizable_60s_at_2min"].notna().all()
    assert set(cohort["winner_discriminator_binary_label"]) == {0, 1}
