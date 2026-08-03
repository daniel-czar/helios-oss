"""Tests for generic standalone prod-dense Pull helpers."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from dev.ml_lab.lib.dense_pull import (
    build_dense_pull_plan,
    chunk_manifest_path,
    load_dense_pull_config,
    prepare_dense_pull_pool_lists,
    run_dense_pull_data_readiness,
    write_dense_pull_standalone_summary,
)


def test_pull_e_config_builds_expected_tn_plan() -> None:
    """Pull E should be a standalone four-chunk T2/T3/T5-ready plan."""

    config = load_dense_pull_config("dev.ml_lab.lib.fresh_pumpswap_pull_e")
    plan = build_dense_pull_plan(config)

    assert plan["dataset_id"] == "fresh_pumpswap_pull_e_v1"
    assert plan["population_view_id"] == "fresh_pumpswap_pull_e_population_v1"
    assert plan["chunk_count"] == 4
    chunks = plan["chunks"]
    assert isinstance(chunks, list)
    assert [chunk["export_id"] for chunk in chunks] == [
        "pull_e_20260501_evening",
        "pull_e_20260502",
        "pull_e_20260503",
        "pull_e_20260504_partial",
    ]
    assert chunks[0]["export_start_ts"] == "2026-05-01T17:19:00Z"
    assert chunks[-1]["population_end_ts"] == "2026-05-04T23:01:00Z"
    assert chunks[-1]["export_end_ts"] == "2026-05-05T00:01:00Z"


def test_prepare_dense_pull_pool_lists_writes_standalone_manifest(
    tmp_path: Path,
) -> None:
    """Pool-list preparation should write Pull E artifacts under its own dataset."""

    config = load_dense_pull_config("dev.ml_lab.lib.fresh_pumpswap_pull_e")
    ml_lab_root = tmp_path / "dev" / "ml_lab"
    rows_by_export_id = {
        chunk.export_id: [
            {
                "pool_address": f"POOL_{index}",
                "created_time": datetime(2026, 5, 2, 0, index, tzinfo=timezone.utc),
            }
        ]
        for index, chunk in enumerate(config.chunks)
    }

    manifest = prepare_dense_pull_pool_lists(
        config,
        statement_timeout="5min",
        membership_rows_by_export_id=rows_by_export_id,
        ml_lab_root=ml_lab_root,
        repo_root=tmp_path,
    )

    assert manifest["dataset_id"] == "fresh_pumpswap_pull_e_v1"
    assert manifest["chunk_count"] == 4
    assert manifest["pool_count"] == 4
    assert manifest["statement_timeout"] == "5min"
    path = chunk_manifest_path(config, ml_lab_root=ml_lab_root)
    assert path.exists()
    assert "fresh_pumpswap_pull_ad_v1" not in path.as_posix()


def test_run_dense_pull_data_readiness_materializes_targets_without_union(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """The standalone runner should call v2 target materialization per chunk."""

    config = load_dense_pull_config("dev.ml_lab.lib.fresh_pumpswap_pull_e")
    ml_lab_root = tmp_path / "dev" / "ml_lab"
    rows_by_export_id = {
        config.chunks[0].export_id: [
            {
                "pool_address": "POOL_ALPHA",
                "created_time": datetime(2026, 5, 1, 18, 0, tzinfo=timezone.utc),
            }
        ]
    }
    prepare_dense_pull_pool_lists(
        config,
        statement_timeout="5min",
        only_export_id=config.chunks[0].export_id,
        membership_rows_by_export_id=rows_by_export_id,
        ml_lab_root=ml_lab_root,
        repo_root=tmp_path,
    )
    target_calls: list[tuple[str, str, Path]] = []

    class FakeSource:
        """Minimal fake source wrapper used after monkeypatching export itself."""

        @classmethod
        def from_app_config(cls, *, statement_timeout: str) -> "FakeSource":
            assert statement_timeout == "5min"
            return cls()

        def close(self) -> None:
            """Release fake resources."""

    def fake_export(*args, **kwargs):
        assert kwargs["statement_timeout"] == "5min"
        return SimpleNamespace(row_counts={"pool_membership": 1})

    def fake_contract(*args, **kwargs):
        return SimpleNamespace(
            checked_window_partitions=1,
            checked_timeseries_partitions=1,
            checked_representation_partitions=1,
            warnings=(),
        )

    def fake_representation(*args, **kwargs):
        return SimpleNamespace(build_parameters={"row_count": 3})

    def fake_target(
        target_recipe_path: Path, *, dataset_id: str, export_id: str, **kwargs
    ):
        target_calls.append((dataset_id, export_id, target_recipe_path))
        return SimpleNamespace(
            target_matrix_id="r_realizable_60s_v2",
            row_count=1,
            all_null_row_count=0,
            all_null_reason_counts={},
        )

    monkeypatch.setattr(
        "dev.ml_lab.lib.dense_pull.PsycopgProdDense15sDataSource",
        FakeSource,
    )
    monkeypatch.setattr("dev.ml_lab.lib.dense_pull.export_prod_dense_15s", fake_export)
    monkeypatch.setattr(
        "dev.ml_lab.lib.dense_pull.check_dense_activity_contract",
        fake_contract,
    )
    monkeypatch.setattr(
        "dev.ml_lab.lib.dense_pull.materialize_dense_grid", fake_representation
    )
    monkeypatch.setattr(
        "dev.ml_lab.lib.dense_pull.materialize_target_matrix_from_recipe_file",
        fake_target,
    )

    summary = run_dense_pull_data_readiness(
        config,
        dataset_spec_path=Path(
            "dev/ml_lab/specs/datasets/fresh_pumpswap_pull_e_v1.yaml"
        ),
        target_recipe_path=Path(
            "dev/ml_lab/spec_sources/target_recipes/r_realizable_60s_v2.yaml"
        ),
        statement_timeout="5min",
        only_export_id=config.chunks[0].export_id,
        reuse_existing_pool_lists=True,
        ml_lab_root=ml_lab_root,
        repo_root=tmp_path,
    )

    assert summary["dataset_id"] == "fresh_pumpswap_pull_e_v1"
    assert target_calls == [
        (
            "fresh_pumpswap_pull_e_v1",
            "pull_e_20260501_evening",
            Path("dev/ml_lab/spec_sources/target_recipes/r_realizable_60s_v2.yaml"),
        )
    ]
    assert not (ml_lab_root / "datasets" / config.dataset_id / "labels").exists()


def test_write_dense_pull_standalone_summary_from_existing_artifacts(
    tmp_path: Path,
) -> None:
    """The summary-only path should aggregate built artifacts without rerunning pulls."""

    config = load_dense_pull_config("dev.ml_lab.lib.fresh_pumpswap_pull_e")
    ml_lab_root = tmp_path / "dev" / "ml_lab"
    export_id = config.chunks[0].export_id
    rows_by_export_id = {
        export_id: [
            {
                "pool_address": "POOL_ALPHA",
                "created_time": datetime(2026, 5, 1, 18, 0, tzinfo=timezone.utc),
            }
        ]
    }
    prepare_dense_pull_pool_lists(
        config,
        statement_timeout="5min",
        only_export_id=export_id,
        membership_rows_by_export_id=rows_by_export_id,
        ml_lab_root=ml_lab_root,
        repo_root=tmp_path,
    )
    export_root = ml_lab_root / "datasets" / config.dataset_id / "exports" / export_id
    representation_root = export_root / "representations" / "dense_grid_15s_v1"
    target_root = export_root / "target_matrices" / "r_realizable_60s_v2"
    _write_json(
        export_root / "manifest.json",
        {
            "row_counts": {
                "pool_membership": 1,
                "windows_15s_grid_source": 3,
            },
            "source_provenance": {"statement_timeout": "5min"},
        },
    )
    _write_json(
        representation_root / "manifest.json",
        {"build_parameters": {"row_count": 3}},
    )
    _write_json(
        target_root / "manifest.json",
        {
            "target_matrix_id": "r_realizable_60s_v2",
            "row_count": 1,
            "all_null_row_count": 0,
            "all_null_reason_counts": {},
        },
    )

    summary = write_dense_pull_standalone_summary(
        config,
        target_recipe_path=Path(
            "dev/ml_lab/spec_sources/target_recipes/r_realizable_60s_v2.yaml"
        ),
        only_export_id=export_id,
        ml_lab_root=ml_lab_root,
    )

    output = summary["validation_outputs"]
    assert isinstance(output, list)
    assert output[0]["export_id"] == "pull_e_20260501_evening"
    assert output[0]["representation_row_count"] == 3
    assert output[0]["target_matrix_id"] == "r_realizable_60s_v2"
    assert (
        ml_lab_root
        / "datasets"
        / config.dataset_id
        / "standalone_readiness_summary.json"
    ).exists()


def _write_json(path: Path, payload: dict[str, object]) -> None:
    """Write a small JSON fixture."""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
