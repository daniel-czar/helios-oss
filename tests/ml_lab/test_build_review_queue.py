"""Tests for the Run 3b review-queue materialization entrypoint."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from pydantic import ValidationError

from dev.ml_lab.lib.artifacts import read_manifest
from dev.ml_lab.lib.bootstrap_common import (
    RAW_POOL_TIMESERIES_TABLE,
    RAW_WINDOWS_GRID_TABLE,
)
from dev.ml_lab.lib.manifests import ReviewQueueManifest
from dev.ml_lab.lib.paths import (
    dataset_export_table_partition_path,
    representation_pool_data_path,
    review_queue_data_path,
    review_queue_manifest_path,
)
from dev.ml_lab.lib.review_queues import build_review_queue_from_spec_file
from dev.ml_lab.scripts.build_review_queue import main as build_review_queue_main
from dev.ml_lab.scripts.freeze_dataset import main as freeze_dataset_main
from dev.ml_lab.scripts.materialize_dense_grid import (
    main as materialize_dense_grid_main,
)
from dev.ml_lab.scripts.materialize_label_view import (
    main as materialize_label_view_main,
)
from tests.ml_lab.bootstrap_test_helpers import build_bootstrap_fixture


def _bootstrap_label_view(fixture) -> None:
    """Freeze the fixture dataset, dense grid, and label view."""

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


def test_build_review_queue_materializes_manifest_and_evidence_links(
    tmp_path: Path,
) -> None:
    """Review queues should materialize deterministic rows with explicit evidence links."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_label_view(fixture)

    assert (
        build_review_queue_main(
            [
                "--review-queue-spec",
                str(fixture.review_queue_spec_path),
                "--label-view",
                fixture.label_view_id,
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )
        == 0
    )

    manifest = read_manifest(
        review_queue_manifest_path(
            fixture.dataset_id,
            fixture.review_queue_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert isinstance(manifest, ReviewQueueManifest)
    assert manifest.label_view_id == fixture.label_view_id
    assert manifest.summary_fields == ("pool_address", "scam_flag", "r_realizable")
    assert manifest.evidence_policy == "linked_bundle_if_available"
    assert manifest.evidence_missing_count == 0

    queue_frame = pd.read_parquet(
        review_queue_data_path(
            fixture.dataset_id,
            fixture.review_queue_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert queue_frame["pool_address"].tolist() == [fixture.pool_alpha]
    assert bool(queue_frame.iloc[0]["evidence_missing"]) is False

    evidence_path = Path(str(queue_frame.iloc[0]["evidence_path"]))
    resolved_evidence_path = (
        evidence_path
        if evidence_path.is_absolute()
        else fixture.ml_lab_root.parents[1] / evidence_path
    )
    assert resolved_evidence_path.exists()


def test_build_review_queue_marks_missing_evidence_without_failing(
    tmp_path: Path,
) -> None:
    """Review-queue rows should flag missing evidence instead of aborting the queue."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_label_view(fixture)

    representation_pool_data_path(
        fixture.dataset_id,
        fixture.export_id,
        fixture.representation_id,
        fixture.pool_alpha,
        ml_lab_root=fixture.ml_lab_root,
    ).unlink()
    dataset_export_table_partition_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        RAW_WINDOWS_GRID_TABLE,
        fixture.pool_alpha,
        ml_lab_root=fixture.ml_lab_root,
    ).unlink()
    dataset_export_table_partition_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        RAW_POOL_TIMESERIES_TABLE,
        fixture.pool_alpha,
        ml_lab_root=fixture.ml_lab_root,
    ).unlink()

    assert (
        build_review_queue_main(
            [
                "--review-queue-spec",
                str(fixture.review_queue_spec_path),
                "--label-view",
                fixture.label_view_id,
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )
        == 0
    )

    queue_frame = pd.read_parquet(
        review_queue_data_path(
            fixture.dataset_id,
            fixture.review_queue_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert bool(queue_frame.iloc[0]["evidence_missing"]) is True
    assert pd.isna(queue_frame.iloc[0]["evidence_path"])


def test_build_review_queue_rejects_unknown_evidence_policy(tmp_path: Path) -> None:
    """Review-queue specs should fail fast on unsupported evidence policies."""

    fixture = build_bootstrap_fixture(tmp_path)
    fixture.review_queue_spec_path.write_text(
        fixture.review_queue_spec_path.read_text(encoding="utf-8").replace(
            "evidence_policy: linked_bundle_if_available",
            "evidence_policy: unsupported_policy_v1",
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError, match="evidence_policy"):
        build_review_queue_from_spec_file(
            fixture.review_queue_spec_path,
            label_view_id=fixture.label_view_id,
            ml_lab_root=fixture.ml_lab_root,
        )


def test_build_review_queue_orders_rows_by_priority_then_pool_address(
    tmp_path: Path,
) -> None:
    """Review-queue materialization should use pool_address as the stable tiebreak."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_label_view(fixture)
    fixture.review_queue_spec_path.write_text(
        fixture.review_queue_spec_path.read_text(encoding="utf-8")
        .replace(
            "selection:\n  - field: scam_flag\n    operator: eq\n    value: 1\n",
            "",
        )
        .replace(
            "priority_order:\n  - field: r_realizable\n    direction: asc",
            "priority_order:\n  - field: scam_flag\n    direction: desc",
        ),
        encoding="utf-8",
    )

    assert (
        build_review_queue_main(
            [
                "--review-queue-spec",
                str(fixture.review_queue_spec_path),
                "--label-view",
                fixture.label_view_id,
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )
        == 0
    )

    queue_frame = pd.read_parquet(
        review_queue_data_path(
            fixture.dataset_id,
            fixture.review_queue_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert queue_frame["queue_rank"].tolist() == [1, 2, 3]
    assert queue_frame["pool_address"].tolist() == [
        fixture.pool_alpha,
        fixture.pool_beta,
        fixture.pool_gamma,
    ]
