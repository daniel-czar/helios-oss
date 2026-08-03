"""Tests for the Run 3a label-view materialization entrypoint."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from dev.ml_lab.lib.artifacts import read_manifest, write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    load_label_spec_file,
    read_dataset_export_manifest,
)
from dev.ml_lab.lib.label_sources import import_label_source
from dev.ml_lab.lib.manifests import (
    LabelViewManifest,
    TargetMatrixManifest,
    UpstreamArtifactRef,
)
from dev.ml_lab.lib.labeling import LabelMaterializationError, materialize_label_view
from dev.ml_lab.lib.paths import (
    dataset_export_table_file_path,
    label_view_data_path,
    label_view_manifest_path,
    target_matrix_data_path,
    target_matrix_manifest_path,
)
from dev.ml_lab.lib.specs.label_sources import LabelSourceSpec
from dev.ml_lab.lib.specs.labels import LabelSpec
from dev.ml_lab.scripts.freeze_dataset import main as freeze_dataset_main
from dev.ml_lab.scripts.materialize_dense_grid import (
    main as materialize_dense_grid_main,
)
from dev.ml_lab.scripts.materialize_label_view import (
    main as materialize_label_view_main,
)
from helios.constants import (
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    RAYDIUM_V4_PROGRAM_DEFAULT,
)
from tests.ml_lab.bootstrap_test_helpers import build_bootstrap_fixture

REPO_ROOT = Path(__file__).resolve().parents[2]


def _bootstrap_dense_grid(fixture) -> None:
    """Freeze the fixture dataset and materialize its dense-grid representation."""

    assert (
        freeze_dataset_main(
            [
                "--dataset-spec",
                str(fixture.dataset_spec_path),
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )
        == 0
    )
    assert (
        materialize_dense_grid_main(
            [
                "--dataset",
                fixture.dataset_id,
                "--export",
                fixture.export_id,
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )
        == 0
    )


def _install_v2_label_spec(fixture) -> Path:
    """Copy the checked-in v2 label spec into the synthetic fixture tree."""

    template_path = (
        REPO_ROOT / "dev" / "ml_lab" / "specs" / "labels" / "r_realizable_scam_v2.yaml"
    )
    target_path = fixture.ml_lab_root / "specs" / "labels" / "r_realizable_scam_v2.yaml"
    target_path.write_text(
        template_path.read_text(encoding="utf-8")
        .replace("dataset_id: helios_research_v1", f"dataset_id: {fixture.dataset_id}")
        .replace("export_id: export_seed_v1", f"export_id: {fixture.export_id}"),
        encoding="utf-8",
    )
    return target_path


def _install_v3_label_spec(fixture) -> Path:
    """Copy the checked-in v3 label spec into the synthetic fixture tree."""

    template_path = (
        REPO_ROOT / "dev" / "ml_lab" / "specs" / "labels" / "r_realizable_scam_v3.yaml"
    )
    target_path = fixture.ml_lab_root / "specs" / "labels" / "r_realizable_scam_v3.yaml"
    target_path.write_text(
        template_path.read_text(encoding="utf-8")
        .replace("dataset_id: helios_research_v1", f"dataset_id: {fixture.dataset_id}")
        .replace("export_id: export_seed_v2", f"export_id: {fixture.export_id}"),
        encoding="utf-8",
    )
    return target_path


def _write_fixture_target_matrix(fixture) -> None:
    """Write a small target-matrix artifact for research label-view tests."""

    export_manifest = read_dataset_export_manifest(
        fixture.dataset_id,
        fixture.export_id,
        ml_lab_root=fixture.ml_lab_root,
    )
    target_frame = pd.DataFrame(
        [
            {
                "pool_address": fixture.pool_alpha,
                "r_realizable_60s_at_2min": 4.0,
                "r_realizable_60s_at_15min": 2.0,
            },
            {
                "pool_address": fixture.pool_beta,
                "r_realizable_60s_at_2min": 1.5,
                "r_realizable_60s_at_15min": 3.0,
            },
            {
                "pool_address": fixture.pool_gamma,
                "r_realizable_60s_at_2min": None,
                "r_realizable_60s_at_15min": None,
            },
        ]
    )
    target_data_path = target_matrix_data_path(
        fixture.dataset_id,
        fixture.export_id,
        "r_realizable_60s_v1",
        ml_lab_root=fixture.ml_lab_root,
    )
    target_data_path.parent.mkdir(parents=True, exist_ok=True)
    target_frame.to_parquet(target_data_path, index=False)
    write_manifest(
        TargetMatrixManifest(
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            target_matrix_id="r_realizable_60s_v1",
            target_recipe_id="r_realizable_60s_v1",
            recipe_kind="r_realizable_custom",
            target_input_source_kind="frozen_export_raw_tables_v1",
            output_columns=(
                "r_realizable_60s_at_2min",
                "r_realizable_60s_at_15min",
            ),
            recipe_parameters={
                "persistence_seconds": 60,
                "cutoff_minutes": [2, 15],
            },
            required_source_tables=(
                "pool_membership",
                "windows_15s_grid_source",
                "pool_timeseries",
                "pool_metadata",
            ),
            membership_pool_count=3,
            row_count=3,
            all_null_row_count=1,
            all_null_reason_counts={"no_realizable_peak": 1},
            upstream_artifacts=(
                UpstreamArtifactRef(
                    artifact_kind=export_manifest.artifact_kind,
                    artifact_id=export_manifest.export_id,
                    artifact_fingerprint=export_manifest.artifact_fingerprint,
                ),
            ),
            produced_at_utc="2026-04-30T18:00:00Z",
            artifact_fingerprint="fixture_target_matrix_fp_v1",
            producer=export_manifest.producer,
            producer_git_sha="fixture_git_sha",
        ),
        target_matrix_manifest_path(
            fixture.dataset_id,
            fixture.export_id,
            "r_realizable_60s_v1",
            ml_lab_root=fixture.ml_lab_root,
        ),
    )


def _research_label_spec(fixture) -> LabelSpec:
    """Return a fixture research label-view spec rooted on target and import artifacts."""

    return LabelSpec.model_validate(
        {
            "schema_version": "v1",
            "title": "Fixture Research Labels",
            "label_view_id": "research_label_matrix_v1",
            "dataset_id": fixture.dataset_id,
            "export_id": fixture.export_id,
            "source_columns": [
                "r_realizable_60s_at_2min",
                "r_realizable_60s_at_15min",
                "scam_blacklist_flag",
                "manual_price_manipulation",
            ],
            "target_matrix_sources": [
                {
                    "target_matrix_id": "r_realizable_60s_v1",
                    "columns": [
                        "r_realizable_60s_at_2min",
                        "r_realizable_60s_at_15min",
                    ],
                }
            ],
            "imported_label_sources": [
                {
                    "label_source_id": "fixture_blacklist_v1",
                    "columns": ["scam_blacklist_flag"],
                    "fill_values": {"scam_blacklist_flag": 0},
                },
                {
                    "label_source_id": "fixture_manual_labels_v1",
                    "columns": ["manual_price_manipulation"],
                },
            ],
            "output_columns": [
                {"name": "pool_address", "kind": "string"},
                {"name": "source_export_id", "kind": "string"},
                {"name": "label_spec_id", "kind": "string"},
                {
                    "name": "r_realizable_60s_at_2min",
                    "kind": "numeric",
                    "target_semantics": {
                        "target_recipe_id": "r_realizable_60s_v1",
                        "source_target_matrix_id": "r_realizable_60s_v1",
                        "cutoff_minutes": 2,
                    },
                },
                {
                    "name": "r_realizable_60s_at_15min",
                    "kind": "numeric",
                    "target_semantics": {
                        "target_recipe_id": "r_realizable_60s_v1",
                        "source_target_matrix_id": "r_realizable_60s_v1",
                        "cutoff_minutes": 15,
                    },
                },
                {"name": "scam_blacklist_flag", "kind": "flag"},
                {"name": "manual_price_manipulation", "kind": "string"},
            ],
            "primary_outcome_field": "r_realizable_60s_at_2min",
            "weak_label_fields": ["scam_blacklist_flag"],
        }
    )


def _import_fixture_label_sources(fixture, tmp_path: Path) -> None:
    """Import fixture blacklist and manual-label artifacts."""

    blacklist_path = tmp_path / "blacklist.txt"
    blacklist_path.write_text(f"{fixture.pool_alpha}\n", encoding="utf-8")
    import_label_source(
        LabelSourceSpec(
            title="Fixture Blacklist",
            label_source_id="fixture_blacklist_v1",
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            source_kind="membership_txt",
            source_path=str(blacklist_path),
            parser_version="membership_txt_pool_address_v1",
            membership_output_column={
                "name": "scam_blacklist_flag",
                "kind": "flag",
            },
        ),
        ml_lab_root=fixture.ml_lab_root,
    )

    manual_path = tmp_path / "manual.csv"
    pd.DataFrame(
        [
            {
                "pool_address": fixture.pool_beta,
                "price_manipulation": "organic",
            }
        ]
    ).to_csv(manual_path, index=False)
    import_label_source(
        LabelSourceSpec(
            title="Fixture Manual Labels",
            label_source_id="fixture_manual_labels_v1",
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            source_kind="csv_column_mapping",
            source_path=str(manual_path),
            parser_version="csv_pool_address_column_mapping_v1",
            column_mapping=[
                {
                    "source_column": "price_manipulation",
                    "output_column": "manual_price_manipulation",
                    "kind": "string",
                }
            ],
        ),
        ml_lab_root=fixture.ml_lab_root,
    )


def test_materialize_label_view_stays_offline_and_emits_accepted_fields(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Label-view materialization should stay offline and preserve the accepted ontology fields."""

    fixture = build_bootstrap_fixture(tmp_path)

    _bootstrap_dense_grid(fixture)

    def _fail_live_boundary(*args, **kwargs):
        raise AssertionError(
            "label-view materialization must stay offline after freeze"
        )

    monkeypatch.setattr(
        "dev.ml_lab.lib.dataset_freeze.resolve_local_backfill_source_bundle",
        _fail_live_boundary,
    )

    exit_code = materialize_label_view_main(
        [
            "--label-spec",
            str(fixture.label_spec_path),
            "--dataset",
            fixture.dataset_id,
            "--export",
            fixture.export_id,
            "--ml-lab-root",
            str(fixture.ml_lab_root),
        ]
    )
    assert exit_code == 0

    manifest = read_manifest(
        label_view_manifest_path(
            fixture.dataset_id,
            fixture.label_view_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert isinstance(manifest, LabelViewManifest)
    assert manifest.primary_outcome_field == "r_realizable"
    assert manifest.weak_label_fields == ("scam_flag",)
    assert tuple(ref.artifact_kind for ref in manifest.upstream_artifacts) == (
        "dataset_export",
        "derived_representation",
    )

    label_frame = pd.read_parquet(
        label_view_data_path(
            fixture.dataset_id,
            fixture.label_view_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    ).set_index("pool_address")

    alpha = label_frame.loc[fixture.pool_alpha]
    assert alpha["source_export_id"] == fixture.export_id
    assert alpha["source_representation_id"] == fixture.representation_id
    assert alpha["label_spec_id"] == fixture.label_view_id
    assert alpha["r_realizable"] == 3.0
    assert alpha["ath_raw"] == 3.0
    assert bool(alpha["baseline_missing"]) is False
    assert alpha["scam_flag"] == 1
    assert alpha["auto_tags"] == "wash_trading_or_sybil"

    beta = label_frame.loc[fixture.pool_beta]
    assert pd.isna(beta["r_realizable"])
    assert beta["ath_raw"] == 10.0
    assert bool(beta["baseline_missing"]) is False
    assert beta["n_realizable_windows"] == 0
    assert beta["scam_flag"] == 0

    gamma = label_frame.loc[fixture.pool_gamma]
    assert pd.isna(gamma["r_realizable"])
    assert pd.isna(gamma["ath_raw"])
    assert bool(gamma["baseline_missing"]) is True
    assert gamma["scam_flag"] == 0


def test_materialize_label_view_rejects_manual_override_sources_during_run_3a(
    tmp_path: Path,
) -> None:
    """Run 3a should fail closed on unsupported manual override sources."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_dense_grid(fixture)

    original_text = fixture.label_spec_path.read_text(encoding="utf-8")
    fixture.label_spec_path.write_text(
        original_text.replace(
            "source_columns:\n",
            "manual_override_sources:\n  - dev/manual_overrides/review.csv\nsource_columns:\n",
            1,
        ),
        encoding="utf-8",
    )

    label_spec = load_label_spec_file(fixture.label_spec_path)
    with pytest.raises(LabelMaterializationError, match="manual_override_sources"):
        materialize_label_view(
            label_spec,
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            representation_id=fixture.representation_id,
            ml_lab_root=fixture.ml_lab_root,
        )


def test_materialize_research_label_view_joins_target_matrix_and_imported_sources(
    tmp_path: Path,
) -> None:
    """Research label views should join canonical artifacts, not raw external files."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_dense_grid(fixture)
    _write_fixture_target_matrix(fixture)
    _import_fixture_label_sources(fixture, tmp_path)

    manifest = materialize_label_view(
        _research_label_spec(fixture),
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        representation_id=fixture.representation_id,
        ml_lab_root=fixture.ml_lab_root,
    )

    assert manifest.label_view_id == "research_label_matrix_v1"
    assert tuple(ref.artifact_kind for ref in manifest.upstream_artifacts) == (
        "dataset_export",
        "target_matrix",
        "label_source",
        "label_source",
    )
    assert (
        manifest.target_column_semantics["r_realizable_60s_at_2min"]["cutoff_minutes"]
        == 2
    )

    label_frame = pd.read_parquet(
        label_view_data_path(
            fixture.dataset_id,
            "research_label_matrix_v1",
            ml_lab_root=fixture.ml_lab_root,
        )
    ).set_index("pool_address")

    assert list(label_frame.index) == [
        fixture.pool_alpha,
        fixture.pool_beta,
        fixture.pool_gamma,
    ]
    assert label_frame.loc[fixture.pool_alpha, "r_realizable_60s_at_2min"] == 4.0
    assert label_frame.loc[fixture.pool_alpha, "scam_blacklist_flag"] == 1
    assert label_frame.loc[fixture.pool_beta, "scam_blacklist_flag"] == 0
    assert label_frame.loc[fixture.pool_beta, "manual_price_manipulation"] == "organic"
    assert pd.isna(label_frame.loc[fixture.pool_gamma, "manual_price_manipulation"])


def test_materialize_research_label_view_rejects_duplicate_imported_join_keys(
    tmp_path: Path,
) -> None:
    """Final research label views should fail closed on non-unique source joins."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_dense_grid(fixture)
    _write_fixture_target_matrix(fixture)
    _import_fixture_label_sources(fixture, tmp_path)

    manual_source_path = (
        fixture.ml_lab_root
        / "datasets"
        / fixture.dataset_id
        / "exports"
        / fixture.export_id
        / "label_sources"
        / "fixture_manual_labels_v1"
        / "data"
        / "labels.parquet"
    )
    manual_source = pd.read_parquet(manual_source_path)
    manual_source = pd.concat([manual_source, manual_source], ignore_index=True)
    manual_source.to_parquet(manual_source_path, index=False)

    with pytest.raises(LabelMaterializationError, match="duplicate pool_address"):
        materialize_label_view(
            _research_label_spec(fixture),
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            representation_id=fixture.representation_id,
            ml_lab_root=fixture.ml_lab_root,
        )


def test_materialize_research_label_view_rejects_unmatched_import_by_default(
    tmp_path: Path,
) -> None:
    """Imported label sources with unmatched rows should need explicit policy."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_dense_grid(fixture)
    _write_fixture_target_matrix(fixture)
    raw_path = tmp_path / "unmatched_blacklist.txt"
    raw_path.write_text("pool_outside_membership\n", encoding="utf-8")
    import_label_source(
        LabelSourceSpec(
            title="Unmatched Blacklist",
            label_source_id="fixture_unmatched_blacklist_v1",
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            source_kind="membership_txt",
            source_path=str(raw_path),
            parser_version="membership_txt_pool_address_v1",
            membership_output_column={
                "name": "scam_blacklist_flag",
                "kind": "flag",
            },
        ),
        ml_lab_root=fixture.ml_lab_root,
    )

    label_spec = LabelSpec.model_validate(
        {
            "schema_version": "v1",
            "title": "Unmatched Research Labels",
            "label_view_id": "research_label_matrix_unmatched_v1",
            "dataset_id": fixture.dataset_id,
            "export_id": fixture.export_id,
            "source_columns": ["r_realizable_60s_at_2min", "scam_blacklist_flag"],
            "target_matrix_sources": [
                {
                    "target_matrix_id": "r_realizable_60s_v1",
                    "columns": ["r_realizable_60s_at_2min"],
                }
            ],
            "imported_label_sources": [
                {
                    "label_source_id": "fixture_unmatched_blacklist_v1",
                    "columns": ["scam_blacklist_flag"],
                    "fill_values": {"scam_blacklist_flag": 0},
                }
            ],
            "output_columns": [
                {"name": "pool_address", "kind": "string"},
                {"name": "source_export_id", "kind": "string"},
                {"name": "label_spec_id", "kind": "string"},
                {
                    "name": "r_realizable_60s_at_2min",
                    "kind": "numeric",
                    "target_semantics": {
                        "target_recipe_id": "r_realizable_60s_v1",
                        "source_target_matrix_id": "r_realizable_60s_v1",
                        "cutoff_minutes": 2,
                    },
                },
                {"name": "scam_blacklist_flag", "kind": "flag"},
            ],
            "primary_outcome_field": "r_realizable_60s_at_2min",
        }
    )

    with pytest.raises(LabelMaterializationError, match="unmatched rows"):
        materialize_label_view(
            label_spec,
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            representation_id=fixture.representation_id,
            ml_lab_root=fixture.ml_lab_root,
        )


def test_materialize_research_label_view_rejects_imported_data_drift(
    tmp_path: Path,
) -> None:
    """Label views should not consume mutated imported parquet under stale lineage."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_dense_grid(fixture)
    _write_fixture_target_matrix(fixture)
    _import_fixture_label_sources(fixture, tmp_path)

    manual_source_path = (
        fixture.ml_lab_root
        / "datasets"
        / fixture.dataset_id
        / "exports"
        / fixture.export_id
        / "label_sources"
        / "fixture_manual_labels_v1"
        / "data"
        / "labels.parquet"
    )
    manual_source = pd.read_parquet(manual_source_path)
    manual_source.loc[0, "manual_price_manipulation"] = "manipulated"
    manual_source.to_parquet(manual_source_path, index=False)

    with pytest.raises(LabelMaterializationError, match="data_fingerprint drifted"):
        materialize_label_view(
            _research_label_spec(fixture),
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            representation_id=fixture.representation_id,
            ml_lab_root=fixture.ml_lab_root,
        )


def test_materialize_research_label_view_rejects_target_recipe_semantic_drift(
    tmp_path: Path,
) -> None:
    """Target-column semantics should be verified against target matrix manifests."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_dense_grid(fixture)
    _write_fixture_target_matrix(fixture)
    _import_fixture_label_sources(fixture, tmp_path)

    manifest_path = target_matrix_manifest_path(
        fixture.dataset_id,
        fixture.export_id,
        "r_realizable_60s_v1",
        ml_lab_root=fixture.ml_lab_root,
    )
    payload = read_manifest(manifest_path).model_dump(mode="json")
    payload["target_recipe_id"] = "r_realizable_60s_v2"
    write_manifest(TargetMatrixManifest.model_validate(payload), manifest_path)

    with pytest.raises(LabelMaterializationError, match="target_recipe_id"):
        materialize_label_view(
            _research_label_spec(fixture),
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            representation_id=fixture.representation_id,
            ml_lab_root=fixture.ml_lab_root,
        )


def test_materialize_label_view_emits_v2_scam_gate_replay_fields(
    tmp_path: Path,
) -> None:
    """The v2 label view should expose deterministic replay fields without mutating v1 sidecars."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_dense_grid(fixture)

    auto_labels_path = dataset_export_table_file_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "auto_labels_reference",
        ml_lab_root=fixture.ml_lab_root,
    )
    auto_labels = pd.read_parquet(auto_labels_path)
    auto_labels.loc[
        auto_labels["pool_address"] == fixture.pool_alpha,
        "reasons_json",
    ] = json.dumps(
        {
            "same_block_self_snipe": {"top_wallet_buy_usd": 12000},
            "supply_outside_pool": {"ratio": "0.30"},
        },
        sort_keys=True,
    )
    auto_labels.loc[
        auto_labels["pool_address"] == fixture.pool_beta,
        "reasons_json",
    ] = json.dumps(
        {
            "same_block_self_snipe": {"total_buy_usd": 2500},
            "supply_outside_pool": {"ratio": "0.05"},
        },
        sort_keys=True,
    )
    auto_labels.loc[
        auto_labels["pool_address"] == fixture.pool_gamma,
        "reasons_json",
    ] = json.dumps(
        {
            "same_block_self_snipe": {"total_buy_usd": 15000},
            "supply_outside_pool": {"ratio": "0.15"},
        },
        sort_keys=True,
    )
    auto_labels.to_parquet(auto_labels_path, index=False)

    pool_metadata_path = dataset_export_table_file_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "pool_metadata",
        ml_lab_root=fixture.ml_lab_root,
    )
    pool_metadata = pd.read_parquet(pool_metadata_path)
    pool_metadata.loc[
        pool_metadata["pool_address"] == fixture.pool_alpha,
        "program_id",
    ] = RAYDIUM_V4_PROGRAM_DEFAULT
    pool_metadata.loc[
        pool_metadata["pool_address"] == fixture.pool_beta,
        "program_id",
    ] = RAYDIUM_CPMM_PROGRAM_DEFAULT
    pool_metadata.loc[
        pool_metadata["pool_address"] == fixture.pool_gamma,
        "program_id",
    ] = RAYDIUM_V4_PROGRAM_DEFAULT
    pool_metadata.to_parquet(pool_metadata_path, index=False)

    v2_label_spec_path = _install_v2_label_spec(fixture)

    assert (
        materialize_label_view_main(
            [
                "--label-spec",
                str(v2_label_spec_path),
                "--dataset",
                fixture.dataset_id,
                "--export",
                fixture.export_id,
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )
        == 0
    )

    label_frame = pd.read_parquet(
        label_view_data_path(
            fixture.dataset_id,
            "r_realizable_scam_v2",
            ml_lab_root=fixture.ml_lab_root,
        )
    ).set_index("pool_address")

    alpha = label_frame.loc[fixture.pool_alpha]
    assert alpha["scam_gate_replay_flag"] == 1
    assert alpha["scam_gate_replay_block_tags"] == "scam:same_slot_whale"
    assert alpha["scam_gate_replay_evidence_tags"] == ""
    assert alpha["scam_gate_replay_data_gaps"] == ""
    assert alpha["scam_flag"] == 1

    beta = label_frame.loc[fixture.pool_beta]
    assert beta["scam_gate_replay_flag"] == 1
    assert beta["scam_gate_replay_block_tags"] == "scam:supply_outside_pool"
    assert beta["scam_gate_replay_evidence_tags"] == ""
    assert beta["scam_gate_replay_data_gaps"] == ""
    assert beta["scam_flag"] == 0

    gamma = label_frame.loc[fixture.pool_gamma]
    assert gamma["scam_gate_replay_flag"] == 0
    assert gamma["scam_gate_replay_block_tags"] == ""
    assert gamma["scam_gate_replay_evidence_tags"] == "scam:supply_outside_pool"
    assert gamma["scam_gate_replay_data_gaps"] == "scam:same_slot_whale"
    assert (
        gamma["scam_gate_replay_missing_rules"]
        == "scam:blacklisted_creator,scam:same_slot_coordinated"
    )


def test_materialize_label_view_v1_ignores_missing_pool_metadata(
    tmp_path: Path,
) -> None:
    """The historical v1 path should not require replay-only pool metadata."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_dense_grid(fixture)

    pool_metadata_path = dataset_export_table_file_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "pool_metadata",
        ml_lab_root=fixture.ml_lab_root,
    )
    pool_metadata_path.unlink()

    assert (
        materialize_label_view_main(
            [
                "--label-spec",
                str(fixture.label_spec_path),
                "--dataset",
                fixture.dataset_id,
                "--export",
                fixture.export_id,
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )
        == 0
    )


def test_materialize_label_view_v2_marks_supply_gap_when_program_id_is_missing(
    tmp_path: Path,
) -> None:
    """The v2 replay should disclose a supply gap when venue applicability is unknown."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_dense_grid(fixture)

    auto_labels_path = dataset_export_table_file_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "auto_labels_reference",
        ml_lab_root=fixture.ml_lab_root,
    )
    auto_labels = pd.read_parquet(auto_labels_path)
    auto_labels.loc[
        auto_labels["pool_address"] == fixture.pool_gamma,
        "reasons_json",
    ] = json.dumps(
        {
            "same_block_self_snipe": {"total_buy_usd": 1000},
            "supply_outside_pool": {"ratio": "0.15"},
        },
        sort_keys=True,
    )
    auto_labels.to_parquet(auto_labels_path, index=False)

    pool_metadata_path = dataset_export_table_file_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "pool_metadata",
        ml_lab_root=fixture.ml_lab_root,
    )
    pool_metadata = pd.read_parquet(pool_metadata_path)
    pool_metadata.loc[
        pool_metadata["pool_address"] == fixture.pool_gamma,
        "program_id",
    ] = None
    pool_metadata.to_parquet(pool_metadata_path, index=False)

    v2_label_spec_path = _install_v2_label_spec(fixture)
    assert (
        materialize_label_view_main(
            [
                "--label-spec",
                str(v2_label_spec_path),
                "--dataset",
                fixture.dataset_id,
                "--export",
                fixture.export_id,
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )
        == 0
    )

    label_frame = pd.read_parquet(
        label_view_data_path(
            fixture.dataset_id,
            "r_realizable_scam_v2",
            ml_lab_root=fixture.ml_lab_root,
        )
    ).set_index("pool_address")
    gamma = label_frame.loc[fixture.pool_gamma]

    assert gamma["scam_gate_replay_flag"] == 0
    assert gamma["scam_gate_replay_block_tags"] == ""
    assert gamma["scam_gate_replay_evidence_tags"] == ""
    assert gamma["scam_gate_replay_data_gaps"] == "scam:supply_outside_pool"


def test_materialize_label_view_v3_uses_same_slot_single_tx_sidecar(
    tmp_path: Path,
) -> None:
    """The v3 label view should replay whale from the frozen single-tx sidecar only."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_dense_grid(fixture)

    auto_labels_path = dataset_export_table_file_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "auto_labels_reference",
        ml_lab_root=fixture.ml_lab_root,
    )
    auto_labels = pd.read_parquet(auto_labels_path)
    auto_labels.loc[
        auto_labels["pool_address"] == fixture.pool_alpha,
        [
            "same_slot_window_max_single_tx_usd",
            "same_slot_window_source",
            "same_slot_window_missing_reason",
            "reasons_json",
        ],
    ] = [
        12000.0,
        "discovery_slot_window_single_tx_max_v1",
        "",
        json.dumps({"supply_outside_pool": {"ratio": "0.30"}}, sort_keys=True),
    ]
    auto_labels.loc[
        auto_labels["pool_address"] == fixture.pool_beta,
        [
            "same_slot_window_max_single_tx_usd",
            "same_slot_window_source",
            "same_slot_window_missing_reason",
            "reasons_json",
        ],
    ] = [
        2500.0,
        "discovery_slot_window_single_tx_max_v1",
        "",
        json.dumps({"supply_outside_pool": {"ratio": "0.05"}}, sort_keys=True),
    ]
    auto_labels.loc[
        auto_labels["pool_address"] == fixture.pool_gamma,
        [
            "same_slot_window_max_single_tx_usd",
            "same_slot_window_source",
            "same_slot_window_missing_reason",
            "reasons_json",
        ],
    ] = [
        None,
        "",
        "missing_pool_discovery_log",
        json.dumps({"supply_outside_pool": {"ratio": "0.15"}}, sort_keys=True),
    ]
    auto_labels.to_parquet(auto_labels_path, index=False)

    pool_metadata_path = dataset_export_table_file_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "pool_metadata",
        ml_lab_root=fixture.ml_lab_root,
    )
    pool_metadata = pd.read_parquet(pool_metadata_path)
    pool_metadata.loc[
        pool_metadata["pool_address"] == fixture.pool_alpha,
        "program_id",
    ] = RAYDIUM_V4_PROGRAM_DEFAULT
    pool_metadata.loc[
        pool_metadata["pool_address"] == fixture.pool_beta,
        "program_id",
    ] = RAYDIUM_CPMM_PROGRAM_DEFAULT
    pool_metadata.loc[
        pool_metadata["pool_address"] == fixture.pool_gamma,
        "program_id",
    ] = RAYDIUM_V4_PROGRAM_DEFAULT
    pool_metadata.to_parquet(pool_metadata_path, index=False)

    v3_label_spec_path = _install_v3_label_spec(fixture)

    assert (
        materialize_label_view_main(
            [
                "--label-spec",
                str(v3_label_spec_path),
                "--dataset",
                fixture.dataset_id,
                "--export",
                fixture.export_id,
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )
        == 0
    )

    label_frame = pd.read_parquet(
        label_view_data_path(
            fixture.dataset_id,
            "r_realizable_scam_v3",
            ml_lab_root=fixture.ml_lab_root,
        )
    ).set_index("pool_address")

    alpha = label_frame.loc[fixture.pool_alpha]
    assert alpha["scam_gate_replay_flag"] == 1
    assert alpha["scam_gate_replay_block_tags"] == "scam:same_slot_whale"
    assert alpha["scam_gate_replay_data_gaps"] == ""
    assert alpha["scam_gate_replay_source"] == "same_slot_single_tx_replay_v1"

    beta = label_frame.loc[fixture.pool_beta]
    assert beta["scam_gate_replay_flag"] == 1
    assert beta["scam_gate_replay_block_tags"] == "scam:supply_outside_pool"
    assert beta["scam_gate_replay_data_gaps"] == ""
    assert beta["scam_gate_replay_source"] == "same_slot_single_tx_replay_v1"

    gamma = label_frame.loc[fixture.pool_gamma]
    assert gamma["scam_gate_replay_flag"] == 0
    assert gamma["scam_gate_replay_block_tags"] == ""
    assert gamma["scam_gate_replay_evidence_tags"] == "scam:supply_outside_pool"
    assert gamma["scam_gate_replay_data_gaps"] == "scam:same_slot_whale"
    assert gamma["scam_gate_replay_source"] == "same_slot_single_tx_replay_v1"


def test_materialize_label_view_v1_ignores_malformed_replay_reasons(
    tmp_path: Path,
) -> None:
    """The historical v1 path should fail open on malformed replay-side reasons."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_dense_grid(fixture)

    auto_labels_path = dataset_export_table_file_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "auto_labels_reference",
        ml_lab_root=fixture.ml_lab_root,
    )
    auto_labels = pd.read_parquet(auto_labels_path)
    auto_labels.loc[
        auto_labels["pool_address"] == fixture.pool_alpha,
        "reasons_json",
    ] = "{not-valid-json"
    auto_labels.to_parquet(auto_labels_path, index=False)

    assert (
        materialize_label_view_main(
            [
                "--label-spec",
                str(fixture.label_spec_path),
                "--dataset",
                fixture.dataset_id,
                "--export",
                fixture.export_id,
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )
        == 0
    )


def test_materialize_label_view_rejects_output_contract_drift(
    tmp_path: Path,
) -> None:
    """Materialization should fail if the declared output contract is not produced."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_dense_grid(fixture)

    original_text = fixture.label_spec_path.read_text(encoding="utf-8")
    fixture.label_spec_path.write_text(
        original_text.replace(
            "  - name: scam_source\n    kind: string",
            "  - name: scam_source\n    kind: string\n  - name: manual_review_status\n    kind: string",
            1,
        ),
        encoding="utf-8",
    )

    label_spec = load_label_spec_file(fixture.label_spec_path)
    with pytest.raises(
        LabelMaterializationError,
        match="does not match declared output_columns",
    ):
        materialize_label_view(
            label_spec,
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            representation_id=fixture.representation_id,
            ml_lab_root=fixture.ml_lab_root,
        )
