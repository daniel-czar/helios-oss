"""Tests for Phase 2 semantic fingerprint helpers."""

from __future__ import annotations

from pathlib import Path

from dev.ml_lab.lib.bootstrap_common import load_dataset_spec_file
from dev.ml_lab.lib.dataset_freeze import (
    fingerprint_source_bundle,
    load_membership_oracle,
    resolve_local_backfill_source_bundle,
)
from dev.ml_lab.lib.fingerprints import (
    SemanticFingerprintInput,
    normalize_semantic_payload,
    producer_code_fingerprint,
    semantic_fingerprint,
)
from dev.ml_lab.lib.specs.stages import PredictionStageSpec
from dev.ml_lab.lib.stages.prediction import _normalized_stage_payload_for_fingerprint
from tests.ml_lab.bootstrap_test_helpers import build_bootstrap_fixture


def test_semantic_fingerprint_is_deterministic() -> None:
    """The same contract inputs should hash to the same fingerprint."""

    fingerprint_input = SemanticFingerprintInput(
        normalized_spec_payload={"dataset_id": "dataset_v1", "export_id": "export_v1"},
        upstream_artifact_fingerprints={"export": "export_fp_v1"},
        execution_parameters={"cadence_seconds": 15},
        producer_code_fingerprint="producer_fp_v1",
    )

    assert semantic_fingerprint(fingerprint_input) == semantic_fingerprint(
        fingerprint_input
    )


def test_semantic_fingerprint_ignores_timestamp_only_changes() -> None:
    """Provenance-only timestamp changes should not affect semantic identity."""

    base_payload = {
        "dataset_id": "dataset_v1",
        "export_id": "export_v1",
        "produced_at_utc": "2026-04-06T18:00:00Z",
        "nested": {"producer_git_sha": "abc123", "window": 15},
    }
    changed_payload = {
        "dataset_id": "dataset_v1",
        "export_id": "export_v1",
        "produced_at_utc": "2026-04-07T09:15:00Z",
        "nested": {"producer_git_sha": "def456", "window": 15},
    }

    first = SemanticFingerprintInput(
        normalized_spec_payload=normalize_semantic_payload(base_payload),
        upstream_artifact_fingerprints={"export": "export_fp_v1"},
        execution_parameters={"cadence_seconds": 15},
        producer_code_fingerprint="producer_fp_v1",
    )
    second = SemanticFingerprintInput(
        normalized_spec_payload=normalize_semantic_payload(changed_payload),
        upstream_artifact_fingerprints={"export": "export_fp_v1"},
        execution_parameters={"cadence_seconds": 15},
        producer_code_fingerprint="producer_fp_v1",
    )

    assert semantic_fingerprint(first) == semantic_fingerprint(second)


def test_producer_code_fingerprint_is_deterministic_and_records_files(
    tmp_path: Path,
) -> None:
    """Producer-code fingerprints should normalize file order and record resolved files."""

    repo_root = tmp_path / "repo"
    script_path = repo_root / "dev" / "ml_lab" / "scripts" / "producer.py"
    module_path = repo_root / "dev" / "ml_lab" / "lib" / "producer_support.py"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    module_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text("print('hello')\r\n", encoding="utf-8")
    module_path.write_text("VALUE = 1\n", encoding="utf-8")

    first = producer_code_fingerprint(
        entrypoint_path=script_path,
        producer_module_paths=[module_path],
        repo_root=repo_root,
    )
    second = producer_code_fingerprint(
        entrypoint_path=script_path,
        producer_module_paths=[module_path],
        repo_root=repo_root,
    )

    assert first == second
    assert first.entrypoint_path == "dev/ml_lab/scripts/producer.py"
    assert first.resolved_file_paths == (
        "dev/ml_lab/lib/producer_support.py",
        "dev/ml_lab/scripts/producer.py",
    )


def test_prediction_stage_fingerprint_payload_ignores_empty_relational_declarations() -> (
    None
):
    """Empty relational declarations should hash like the historical non-relational shape."""

    stage = PredictionStageSpec.model_validate(
        {
            "id": "buy_stage",
            "kind": "prediction_stage",
            "feature_frame_id": "frontier_t15_v1",
            "model_id": "lgbm_buy_v1",
            "output_heads": [
                {
                    "head_id": "buy_binary",
                    "task_id": "buy_binary_v1",
                    "output_kind": "binary_score",
                }
            ],
        }
    )
    historical_payload = stage.model_dump(mode="json", exclude_none=True)
    historical_payload.pop("relational_runtime_features", None)
    normalized_payload = _normalized_stage_payload_for_fingerprint(stage)

    assert normalized_payload == historical_payload

    current_input = SemanticFingerprintInput(
        normalized_spec_payload={"stage": normalized_payload},
        upstream_artifact_fingerprints={"feature_frame": "feature_fp_v1"},
        execution_parameters={"row_count": 20},
        producer_code_fingerprint="producer_fp_v1",
    )
    historical_input = SemanticFingerprintInput(
        normalized_spec_payload={"stage": historical_payload},
        upstream_artifact_fingerprints={"feature_frame": "feature_fp_v1"},
        execution_parameters={"row_count": 20},
        producer_code_fingerprint="producer_fp_v1",
    )

    assert semantic_fingerprint(current_input) == semantic_fingerprint(historical_input)


def test_source_bundle_fingerprint_ignores_checkout_root_changes(
    tmp_path: Path,
) -> None:
    """Equivalent source bundles should fingerprint the same across different roots."""

    fixture_a = build_bootstrap_fixture(tmp_path / "case_a")
    fixture_b = build_bootstrap_fixture(tmp_path / "case_b")

    dataset_spec_a = load_dataset_spec_file(fixture_a.dataset_spec_path)
    dataset_spec_b = load_dataset_spec_file(fixture_b.dataset_spec_path)

    bundle_a = resolve_local_backfill_source_bundle(dataset_spec_a)
    bundle_b = resolve_local_backfill_source_bundle(dataset_spec_b)
    pools_a = load_membership_oracle(bundle_a.membership_oracle_path)
    pools_b = load_membership_oracle(bundle_b.membership_oracle_path)

    fingerprint_a, file_count_a = fingerprint_source_bundle(bundle_a, pools_a)
    fingerprint_b, file_count_b = fingerprint_source_bundle(bundle_b, pools_b)

    assert pools_a == pools_b
    assert file_count_a == file_count_b
    assert fingerprint_a == fingerprint_b
