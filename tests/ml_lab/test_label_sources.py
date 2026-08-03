"""Tests for typed external label-source imports."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from dev.ml_lab.lib.label_sources import LabelSourceImportError, import_label_source
from dev.ml_lab.lib.paths import label_source_data_path
from dev.ml_lab.lib.specs.label_sources import LabelSourceSpec
from dev.ml_lab.scripts.freeze_dataset import main as freeze_dataset_main
from dev.ml_lab.scripts.import_label_source import main as import_label_source_main
from tests.ml_lab.bootstrap_test_helpers import build_bootstrap_fixture


def _bootstrap_export(fixture) -> None:
    """Freeze the fixture dataset into canonical raw export tables."""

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


def test_import_membership_txt_writes_canonical_artifact_and_semantic_fingerprint(
    tmp_path: Path,
) -> None:
    """Membership TXT imports should normalize pool-address keyed flags."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_export(fixture)
    raw_path = tmp_path / "blacklist.txt"
    raw_path.write_text(
        f"{fixture.pool_alpha}\n" "pool_outside_membership\n" "\n",
        encoding="utf-8",
    )

    spec = LabelSourceSpec(
        title="Fixture Blacklist",
        label_source_id="fixture_blacklist_v1",
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        source_kind="membership_txt",
        source_path=str(raw_path),
        parser_version="membership_txt_pool_address_v1",
        membership_output_column={
            "name": "scam_blacklist_flag",
            "kind": "flag",
        },
    )
    manifest = import_label_source(spec, ml_lab_root=fixture.ml_lab_root)

    assert manifest.source_kind == "membership_txt"
    assert manifest.output_columns == ("scam_blacklist_flag",)
    assert manifest.row_count == 2
    assert manifest.unmatched_row_count == 1
    assert manifest.data_fingerprint

    frame = pd.read_parquet(
        label_source_data_path(
            fixture.dataset_id,
            fixture.export_id,
            "fixture_blacklist_v1",
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert frame.to_dict(orient="records") == [
        {"pool_address": fixture.pool_alpha, "scam_blacklist_flag": 1},
        {"pool_address": "pool_outside_membership", "scam_blacklist_flag": 1},
    ]

    parser_v2 = spec.model_copy(
        update={
            "label_source_id": "fixture_blacklist_v2",
            "parser_version": "membership_txt_pool_address_v2",
        }
    )
    manifest_v2 = import_label_source(parser_v2, ml_lab_root=fixture.ml_lab_root)
    assert manifest_v2.artifact_fingerprint != manifest.artifact_fingerprint


def test_import_csv_column_mapping_writes_mapped_columns(tmp_path: Path) -> None:
    """CSV mapping imports should preserve declared multidimensional labels."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_export(fixture)
    raw_path = tmp_path / "manual_labels.csv"
    pd.DataFrame(
        [
            {
                "pool_address": fixture.pool_beta,
                "price_manipulation": "organic",
                "comment": "fixture organic",
            },
            {
                "pool_address": "pool_outside_membership",
                "price_manipulation": "manipulated",
                "comment": "fixture external",
            },
        ]
    ).to_csv(raw_path, index=False)

    manifest = import_label_source(
        LabelSourceSpec(
            title="Fixture Manual Labels",
            label_source_id="fixture_manual_labels_v1",
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            source_kind="csv_column_mapping",
            source_path=str(raw_path),
            parser_version="csv_pool_address_column_mapping_v1",
            column_mapping=[
                {
                    "source_column": "price_manipulation",
                    "output_column": "manual_price_manipulation",
                    "kind": "string",
                },
                {
                    "source_column": "comment",
                    "output_column": "manual_review_comment",
                    "kind": "string",
                },
            ],
        ),
        ml_lab_root=fixture.ml_lab_root,
    )

    assert manifest.source_kind == "csv_column_mapping"
    assert manifest.output_columns == (
        "manual_price_manipulation",
        "manual_review_comment",
    )
    assert manifest.column_mapping == {
        "manual_price_manipulation": "price_manipulation",
        "manual_review_comment": "comment",
    }
    assert manifest.row_count == 2
    assert manifest.unmatched_row_count == 1


def test_import_label_source_cli_loads_spec_file(tmp_path: Path) -> None:
    """The CLI should import through the same typed canonical seam."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_export(fixture)
    raw_path = tmp_path / "blacklist.txt"
    raw_path.write_text(f"{fixture.pool_alpha}\n", encoding="utf-8")
    spec_path = tmp_path / "blacklist.yaml"
    spec_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Fixture Blacklist",
                "label_source_id: fixture_cli_blacklist_v1",
                f"dataset_id: {fixture.dataset_id}",
                f"export_id: {fixture.export_id}",
                "source_kind: membership_txt",
                f"source_path: {raw_path}",
                "parser_version: membership_txt_pool_address_v1",
                "membership_output_column:",
                "  name: scam_blacklist_flag",
                "  kind: flag",
                "",
            ]
        ),
        encoding="utf-8",
    )

    assert (
        import_label_source_main(
            [
                "--label-source",
                str(spec_path),
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )
        == 0
    )


def test_import_label_source_cli_allows_export_override(tmp_path: Path) -> None:
    """Chunked exports should be able to reuse one external label-source spec."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_export(fixture)
    raw_path = tmp_path / "manual_labels.csv"
    pd.DataFrame(
        [
            {
                "pool_address": fixture.pool_alpha,
                "label": "organic",
                "comment": "fixture label",
            }
        ]
    ).to_csv(raw_path, index=False)
    spec_path = tmp_path / "manual_labels.yaml"
    spec_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Fixture Manual Labels",
                "label_source_id: fixture_cli_manual_labels_v1",
                f"dataset_id: {fixture.dataset_id}",
                "export_id: stale_export_id",
                "source_kind: csv_column_mapping",
                f"source_path: {raw_path}",
                "parser_version: csv_pool_address_column_mapping_v1",
                "column_mapping:",
                "  - source_column: label",
                "    output_column: manual_label",
                "    kind: string",
                "  - source_column: comment",
                "    output_column: manual_comment",
                "    kind: string",
                "",
            ]
        ),
        encoding="utf-8",
    )

    assert (
        import_label_source_main(
            [
                "--label-source",
                str(spec_path),
                "--export-id",
                fixture.export_id,
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )
        == 0
    )


def test_import_label_source_rejects_duplicate_join_keys(tmp_path: Path) -> None:
    """Imports should fail closed on duplicate pool-address keys."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_export(fixture)
    raw_path = tmp_path / "blacklist.txt"
    raw_path.write_text(
        f"{fixture.pool_alpha}\n{fixture.pool_alpha}\n",
        encoding="utf-8",
    )

    with pytest.raises(LabelSourceImportError, match="duplicate pool_address"):
        import_label_source(
            LabelSourceSpec(
                title="Duplicate Blacklist",
                label_source_id="fixture_duplicate_blacklist_v1",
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


def test_import_csv_rejects_missing_join_column(tmp_path: Path) -> None:
    """CSV imports should fail closed when the declared join key is unavailable."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_export(fixture)
    raw_path = tmp_path / "manual_labels.csv"
    pd.DataFrame([{"not_pool_address": fixture.pool_alpha, "label": "organic"}]).to_csv(
        raw_path,
        index=False,
    )

    with pytest.raises(LabelSourceImportError, match="required CSV columns"):
        import_label_source(
            LabelSourceSpec(
                title="Bad Manual Labels",
                label_source_id="fixture_bad_manual_labels_v1",
                dataset_id=fixture.dataset_id,
                export_id=fixture.export_id,
                source_kind="csv_column_mapping",
                source_path=str(raw_path),
                parser_version="csv_pool_address_column_mapping_v1",
                column_mapping=[
                    {
                        "source_column": "label",
                        "output_column": "manual_label",
                        "kind": "string",
                    }
                ],
            ),
            ml_lab_root=fixture.ml_lab_root,
        )
