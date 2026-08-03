"""Tests for P4 sidecar package validation."""

from __future__ import annotations

import json
import hashlib
from collections.abc import Mapping
from pathlib import Path

import pandas as pd
import pytest
import yaml  # type: ignore[import-untyped]

from dev.ml_lab.lib.artifacts import read_manifest, write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    RAW_POOL_METADATA_TABLE,
    RAW_POOL_MEMBERSHIP_TABLE,
    write_parquet_dataframe,
)
from dev.ml_lab.lib.fingerprints import (
    SemanticFingerprintInput,
    semantic_fingerprint,
    sha256_hex,
    stable_json_dumps,
)
from dev.ml_lab.lib.manifests import (
    SidecarFrameManifest,
    SidecarFrameRef,
    SidecarStateManifest,
    SplitBoundaryManifest,
    SplitBoundaryPolicyManifest,
    SplitManifest,
    SplitPartitionTimeRange,
    SplitTimestampSourceManifest,
    TargetFreeAssignmentAudit,
    sidecar_frame_artifact_id,
)
from dev.ml_lab.lib.paths import (
    feature_frame_data_path,
    feature_frame_manifest_path,
    dataset_export_table_file_path,
    sidecar_frame_data_path,
    sidecar_frame_manifest_path,
    sidecar_package_manifest_path,
    sidecar_state_manifest_path,
    sidecar_state_payload_path,
    split_data_path,
    split_manifest_path,
    train_eligibility_manifest_path,
)
from dev.ml_lab.lib.sidecar_packages import (
    SidecarPackageValidationRequest,
    build_sidecar_package_validation_request,
    validate_sidecar_package,
)
from dev.ml_lab.lib.split_proofs import (
    temporal_assignment_payload_fingerprint,
    temporal_split_artifact_fingerprint,
)
from dev.ml_lab.lib.types import RequiredPackageKind
from dev.ml_lab.lib.specs.common import (
    OutputColumnDescriptor,
    SidecarStateRef,
    TargetAccessAudit,
)
from dev.ml_lab.lib.specs.sidecar_recipes import SidecarRecipeSpec
from dev.ml_lab.lib.sidecars.materialization import (
    SidecarMaterializationError,
    fit_sidecar,
    fit_transform_sidecar,
    mark_train_eligible,
    oof_transform_sidecar,
    transform_sidecar,
)
from dev.ml_lab.scripts.validate_sidecar_package import main as package_cli_main
from tests.ml_lab.test_sidecar_materialization import (
    _ad_corpus,
    _corpus,
    _e_corpus,
    _eligibility_ref,
    _ml_lab_root,
    _request,
    _rows,
    _write_feature_bundle,
    _write_recipe_spec,
)


def test_package_validator_passes_seeded_hard_gate_package(tmp_path: Path) -> None:
    """A fully represented seeded package should pass and write a manifest."""

    ml_lab_root, request = _proving_package_request(tmp_path)

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is True
    assert result.package_manifest.package_validation_status == "passed"
    assert result.package_manifest.validation_evidence_kind == "seeded_holdout"
    upstream_keys = {
        (ref.artifact_kind, ref.artifact_id)
        for ref in result.package_manifest.upstream_artifacts
    }
    assert ("semantic_contract", "proving_package_semantic_v1") in upstream_keys
    assert ("decision_stack", "proving_stack_v1") in upstream_keys
    assert (
        "denominator_report",
        "dev/ml_lab/reports/proving_denominator_report.json",
    ) in upstream_keys
    assert sidecar_package_manifest_path(
        str(request.sidecar_package_id),
        ml_lab_root=ml_lab_root,
    ).exists()


def test_package_cli_validates_request_and_writes_manifest(tmp_path: Path) -> None:
    """The P4 CLI should expose the same package gate as the library API."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    request_path = ml_lab_root / "package_request.json"
    request_path.write_text(
        json.dumps(request.model_dump(mode="json"), indent=2, sort_keys=True),
        encoding="utf-8",
    )

    assert (
        package_cli_main(
            [
                "--package",
                str(request_path),
                "--ml-lab-root",
                str(ml_lab_root),
            ]
        )
        == 0
    )


def test_package_request_builder_derives_package_contract_from_frame_manifest(
    tmp_path: Path,
) -> None:
    """Operators should not need to hand-build the P4 request shape."""

    ml_lab_root, request = _proving_package_request(tmp_path)

    built_request = build_sidecar_package_validation_request(
        sidecar_package_id="built_proving_package_v1",
        frame_refs=(("pull_e_v1", "proving_e_v1"),),
        required_package_kind="decision_stack",
        semantic_contract_refs=("proving_package_semantic_v1",),
        decision_stack_contract_ref="proving_stack_v1",
        denominator_accounting_report_ref=request.denominator_accounting_report_ref,
        ml_lab_root=ml_lab_root,
    )

    assert (
        built_request.required_sidecar_recipe_ids == request.required_sidecar_recipe_ids
    )
    assert (
        built_request.required_sidecar_state_refs == request.required_sidecar_state_refs
    )
    assert (
        built_request.required_sidecar_frame_refs == request.required_sidecar_frame_refs
    )
    assert built_request.expected_output_schemas == request.expected_output_schemas
    assert (
        built_request.expected_materialization_modes
        == request.expected_materialization_modes
    )
    result = validate_sidecar_package(built_request, ml_lab_root=ml_lab_root)
    assert result.passed is True


def test_package_cli_can_build_request_from_frame_manifest(tmp_path: Path) -> None:
    """The official package CLI should cover request build plus validation."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    request_path = ml_lab_root / "built_package_request.json"

    assert (
        package_cli_main(
            [
                "--build-package-id",
                "cli_built_proving_package_v1",
                "--frame",
                "pull_e_v1:proving_e_v1",
                "--required-package-kind",
                "decision_stack",
                "--semantic-contract-ref",
                "proving_package_semantic_v1",
                "--decision-stack-contract-ref",
                "proving_stack_v1",
                "--denominator-accounting-report-ref",
                str(request.denominator_accounting_report_ref),
                "--write-request",
                str(request_path),
                "--ml-lab-root",
                str(ml_lab_root),
            ]
        )
        == 0
    )
    built_payload = json.loads(request_path.read_text(encoding="utf-8"))
    assert built_payload["expected_materialization_modes"] == (
        request.model_dump(mode="json")["expected_materialization_modes"]
    )


def test_package_request_requires_materialization_modes_for_all_frames(
    tmp_path: Path,
) -> None:
    """Package requests must declare the expected frame lifecycle mode."""

    _, request = _proving_package_request(tmp_path)
    payload = request.model_dump(mode="json")
    payload["expected_materialization_modes"] = {}

    with pytest.raises(ValueError, match="expected_materialization_modes"):
        SidecarPackageValidationRequest.model_validate(payload)


def test_package_validator_rejects_multi_frame_population_mismatch(
    tmp_path: Path,
) -> None:
    """A package cannot merge same-sized sidecar evidence from different row sets."""

    ml_lab_root, e_request = _proving_package_request(tmp_path)
    recipe_path = ml_lab_root / "specs" / "sidecar_recipes" / "proving_sidecar_v1.yaml"
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_g_v1",
        export_id="G",
        rows=_rows(("G",), split="test"),
    )
    g_result = fit_transform_sidecar(
        _request(
            mode="fit-transform",
            recipe_path=recipe_path,
            state_id="proving_ad_for_g_v1",
            frame_id="proving_g_v1",
            fit_corpus=_ad_corpus(),
            score_corpus=_corpus(
                corpus_id="pull_g_score_v1",
                dataset_id="pull_g_v1",
                export_id="G",
                included_exports=("G",),
                label_policy="transform_targets_forbidden",
            ),
        ),
        ml_lab_root=ml_lab_root,
    )
    assert g_result.frame_manifest is not None
    g_request = _package_request_from_frame(
        g_result.frame_manifest,
        semantic_contract_refs=("proving_package_semantic_v1",),
        decision_stack_contract_ref="proving_stack_v1",
        denominator_report_ref=e_request.denominator_accounting_report_ref,
        required_package_kind="decision_stack",
    )
    request = e_request.model_copy(
        update={
            "required_sidecar_state_refs": (
                *e_request.required_sidecar_state_refs,
                *g_request.required_sidecar_state_refs,
            ),
            "required_sidecar_frame_refs": (
                *e_request.required_sidecar_frame_refs,
                *g_request.required_sidecar_frame_refs,
            ),
            "expected_output_schemas": {
                **e_request.expected_output_schemas,
                **g_request.expected_output_schemas,
            },
            "expected_materialization_modes": {
                **e_request.expected_materialization_modes,
                **g_request.expected_materialization_modes,
            },
        }
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SIDECAR_PACKAGE_FRAME_ROW_SET_MISMATCH" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_blocks_temporal_holdout_evidence_kind(
    tmp_path: Path,
) -> None:
    """Temporal-holdout requests should reject seeded split proof."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    request = request.model_copy(
        update={"validation_evidence_kind": "temporal_holdout"}
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert result.package_manifest.package_validation_status == "blocked"
    assert result.package_manifest.validation_evidence_kind == "temporal_holdout"
    assert "TEMPORAL_SPLIT_SEEDED_PROOF" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_blocks_temporal_holdout_semantic_claims(
    tmp_path: Path,
) -> None:
    """Semantic temporal claims need temporal package evidence."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    _write_package_semantic_contract(
        ml_lab_root,
        include_gate=True,
        sidecar_score_universe="temporal_holdout",
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SEMANTIC_TEMPORAL_HOLDOUT_REQUIRES_TEMPORAL_EVIDENCE" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_blocks_temporal_holdout_without_split_proof(
    tmp_path: Path,
) -> None:
    """Temporal package evidence should not pass when split proof is absent."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    request = request.model_copy(
        update={"validation_evidence_kind": "temporal_holdout"}
    )
    split_manifest_path(
        "pull_e_v1",
        "pool_split_seed42_v1",
        ml_lab_root=ml_lab_root,
    ).unlink()

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "TEMPORAL_SPLIT_PROOF_MISSING" in {
        blocker.code for blocker in result.blockers
    }


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        ("missing_audit", "TEMPORAL_SPLIT_AUDIT_MISSING"),
        ("loaded_labels", "TEMPORAL_SPLIT_AUDIT_LOADED_FORBIDDEN_SOURCES"),
        ("wrong_timestamp_source", "TEMPORAL_SPLIT_TIMESTAMP_SOURCE_MISMATCH"),
        ("malformed_boundaries", "TEMPORAL_SPLIT_PROOF_INCOMPLETE"),
        ("single_open_boundary", "TEMPORAL_SPLIT_PROOF_INCOMPLETE"),
        ("bad_minimum_count_value", "TEMPORAL_SPLIT_PROOF_INCOMPLETE"),
        ("undeclared_minimum_count", "TEMPORAL_SPLIT_PROOF_INCOMPLETE"),
        ("unsatisfied_minimum_count", "TEMPORAL_SPLIT_PROOF_INCOMPLETE"),
        ("label_view_id", "TEMPORAL_SPLIT_PROOF_INCOMPLETE"),
        ("stratify_fields", "TEMPORAL_SPLIT_PROOF_INCOMPLETE"),
        ("seed", "TEMPORAL_SPLIT_PROOF_INCOMPLETE"),
        ("partition_ratios", "TEMPORAL_SPLIT_PROOF_INCOMPLETE"),
        ("seeded_policy", "TEMPORAL_SPLIT_PROOF_INCOMPLETE"),
        ("label_view_timestamp_upstream", "TEMPORAL_SPLIT_PROOF_INCOMPLETE"),
        ("bad_time_range", "TEMPORAL_SPLIT_PROOF_INCOMPLETE"),
        ("extra_raw_source", "TEMPORAL_SPLIT_AUDIT_LOADED_FORBIDDEN_SOURCES"),
    ],
)
def test_package_validator_blocks_incomplete_temporal_split_proof(
    tmp_path: Path,
    mutation: str,
    expected_code: str,
) -> None:
    """Temporal package proof should distinguish incomplete split-manifest evidence."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        temporal_score_split=True,
    )
    request = request.model_copy(
        update={"validation_evidence_kind": "temporal_holdout"}
    )
    split_manifest_file = split_manifest_path(
        "pull_e_v1",
        "pool_split_seed42_v1",
        ml_lab_root=ml_lab_root,
    )
    payload = json.loads(split_manifest_file.read_text(encoding="utf-8"))
    if mutation == "missing_audit":
        payload.pop("target_free_assignment_audit")
    elif mutation == "loaded_labels":
        audit = payload["target_free_assignment_audit"]
        assert isinstance(audit, dict)
        audit["loaded_label_sources"] = ["labels_v1"]
    elif mutation == "wrong_timestamp_source":
        timestamp_source = payload["timestamp_source"]
        assert isinstance(timestamp_source, dict)
        timestamp_source["table_name"] = "feature_frames"
    elif mutation == "malformed_boundaries":
        boundary_policy = payload["boundary_policy"]
        assert isinstance(boundary_policy, dict)
        boundary_policy["boundaries"] = [
            {"partition": "test", "end_exclusive_utc": None},
            {"partition": "test", "end_exclusive_utc": None},
        ]
    elif mutation == "single_open_boundary":
        boundary_policy = payload["boundary_policy"]
        assert isinstance(boundary_policy, dict)
        boundary_policy["boundaries"] = [
            {"partition": "test", "end_exclusive_utc": None}
        ]
    elif mutation in {
        "bad_minimum_count_value",
        "undeclared_minimum_count",
        "unsatisfied_minimum_count",
    }:
        boundary_policy = payload["boundary_policy"]
        assert isinstance(boundary_policy, dict)
        if mutation == "bad_minimum_count_value":
            boundary_policy["minimum_partition_counts"] = {"train": 0}
        elif mutation == "undeclared_minimum_count":
            boundary_policy["minimum_partition_counts"] = {"holdout": 1}
        else:
            boundary_policy["minimum_partition_counts"] = {"test": 99}
    elif mutation == "label_view_id":
        payload["label_view_id"] = "sneaky_label_view_v1"
    elif mutation == "stratify_fields":
        payload["stratify_fields"] = ["r_realizable_60s"]
    elif mutation == "seed":
        payload["seed"] = 42
    elif mutation == "partition_ratios":
        payload["partition_ratios"] = {"train": 0.5, "test": 0.5}
    elif mutation == "seeded_policy":
        payload["deterministic_policy"] = "seeded_hash_bucket"
    elif mutation == "label_view_timestamp_upstream":
        payload["upstream_timestamp_artifacts"] = [
            {
                "artifact_kind": "label_view",
                "artifact_id": "sneaky_label_view_v1",
                "artifact_fingerprint": "sneaky_label_view_fingerprint",
            }
        ]
    elif mutation == "bad_time_range":
        ranges = payload["partition_time_ranges"]
        assert isinstance(ranges, dict)
        test_range = ranges["test"]
        assert isinstance(test_range, dict)
        test_range["row_count"] = 99
    elif mutation == "extra_raw_source":
        audit = payload["target_free_assignment_audit"]
        assert isinstance(audit, dict)
        audit["loaded_raw_sources"] = [
            "raw.pool_membership",
            "raw.pool_metadata",
            "raw.other_source",
        ]
    split_manifest_file.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert expected_code in {blocker.code for blocker in result.blockers}


def test_package_validator_blocks_temporal_split_with_seeded_package_evidence(
    tmp_path: Path,
) -> None:
    """Package evidence kind must agree with the referenced score split evidence."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        temporal_score_split=True,
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "TEMPORAL_SPLIT_PACKAGE_EVIDENCE_KIND_MISMATCH" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_passes_complete_temporal_split_proof(
    tmp_path: Path,
) -> None:
    """Complete P5 split evidence should pass the package temporal-evidence gate."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        temporal_score_split=True,
    )
    request = request.model_copy(
        update={"validation_evidence_kind": "temporal_holdout"}
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is True
    assert result.package_manifest.validation_evidence_kind == "temporal_holdout"
    assert any(
        path.endswith("dev/ml_lab/lib/split_proofs.py")
        for path in result.package_manifest.producer.resolved_file_paths
    )


def test_package_validator_blocks_temporal_split_without_pool_address_group_key(
    tmp_path: Path,
) -> None:
    """Temporal package proof must stay bound to the approved pool_address key."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        temporal_score_split=True,
    )
    split_manifest_file = split_manifest_path(
        "pull_e_v1",
        "pool_split_seed42_v1",
        ml_lab_root=ml_lab_root,
    )
    payload = json.loads(split_manifest_file.read_text(encoding="utf-8"))
    payload["group_key"] = "pool_alias"
    split_manifest_file.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    request = request.model_copy(
        update={"validation_evidence_kind": "temporal_holdout"}
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "TEMPORAL_SPLIT_TIMESTAMP_SOURCE_MISMATCH" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_blocks_temporal_assignments_missing_membership_rows(
    tmp_path: Path,
) -> None:
    """Temporal assignment proof must cover the frozen membership denominator."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        temporal_score_split=True,
    )
    membership_path = dataset_export_table_file_path(
        "pull_e_v1",
        "E",
        "raw",
        RAW_POOL_MEMBERSHIP_TABLE,
        ml_lab_root=ml_lab_root,
    )
    membership = pd.read_parquet(membership_path)
    write_parquet_dataframe(membership.iloc[1:].reset_index(drop=True), membership_path)
    request = request.model_copy(
        update={"validation_evidence_kind": "temporal_holdout"}
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "TEMPORAL_SPLIT_PAYLOAD_ASSIGNMENT_MISMATCH" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_blocks_temporal_manifest_without_payload_proof(
    tmp_path: Path,
) -> None:
    """A relabeled manifest is not enough without chronological assignment rows."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        temporal_score_split=True,
    )
    split_frame_path = split_data_path(
        "pull_e_v1",
        "pool_split_seed42_v1",
        ml_lab_root=ml_lab_root,
    )
    split_frame = pd.read_parquet(split_frame_path).drop(
        columns=["assignment_timestamp_utc"]
    )
    write_parquet_dataframe(split_frame, split_frame_path)
    request = request.model_copy(
        update={"validation_evidence_kind": "temporal_holdout"}
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "TEMPORAL_SPLIT_PAYLOAD_PROOF_MISSING" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_blocks_extra_temporal_assignment_payload_columns(
    tmp_path: Path,
) -> None:
    """Temporal assignment payloads must not carry target or label columns."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        temporal_score_split=True,
    )
    split_frame_path = split_data_path(
        "pull_e_v1",
        "pool_split_seed42_v1",
        ml_lab_root=ml_lab_root,
    )
    split_frame = pd.read_parquet(split_frame_path)
    split_frame["r_realizable_60s"] = [1 for _ in range(len(split_frame))]
    write_parquet_dataframe(split_frame, split_frame_path)
    request = request.model_copy(
        update={"validation_evidence_kind": "temporal_holdout"}
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "TEMPORAL_SPLIT_PAYLOAD_PROOF_MALFORMED" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_blocks_stale_temporal_split_fingerprint(
    tmp_path: Path,
) -> None:
    """Temporal proof must bind the split manifest fingerprint to its evidence."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        temporal_score_split=True,
    )
    split_manifest_file = split_manifest_path(
        "pull_e_v1",
        "pool_split_seed42_v1",
        ml_lab_root=ml_lab_root,
    )
    payload = json.loads(split_manifest_file.read_text(encoding="utf-8"))
    payload["artifact_fingerprint"] = "stale_seeded_split_fingerprint"
    split_manifest_file.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    request = request.model_copy(
        update={"validation_evidence_kind": "temporal_holdout"}
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "TEMPORAL_SPLIT_ARTIFACT_FINGERPRINT_MISMATCH" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_allows_semantic_temporal_claim_with_split_proof(
    tmp_path: Path,
) -> None:
    """Semantic temporal_holdout score universes need temporal package proof."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        temporal_score_split=True,
    )
    _write_package_semantic_contract(
        ml_lab_root,
        include_gate=True,
        sidecar_score_universe="temporal_holdout",
    )
    request = request.model_copy(
        update={"validation_evidence_kind": "temporal_holdout"}
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is True


def test_package_validator_allows_temporal_decision_stack_root_with_split_proof(
    tmp_path: Path,
) -> None:
    """Decision-stack temporal roots need temporal package proof."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        temporal_score_split=True,
    )
    _write_decision_stack(
        ml_lab_root,
        include_sidecar_stage=True,
        root_universe_ref="temporal_holdout/full_denominator",
    )
    request = request.model_copy(
        update={"validation_evidence_kind": "temporal_holdout"}
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is True


def test_package_validator_blocks_disabled_semantic_validation(
    tmp_path: Path,
) -> None:
    """P4 packages should not let callers bypass semantic permission checks."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    request = request.model_copy(
        update={
            "semantic_contract_refs": (),
            "semantic_validation_required": False,
            "decision_stack_contract_ref": None,
            "denominator_accounting_report_ref": None,
        }
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SEMANTIC_VALIDATION_DISABLED" in {
        blocker.code for blocker in result.blockers
    }


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        ("state_payload", "SIDECAR_STATE_PAYLOAD_FINGERPRINT_MISMATCH"),
        ("frame_payload", "SIDECAR_FRAME_PAYLOAD_FINGERPRINT_MISMATCH"),
        ("state_payload_and_manifest", "SIDECAR_STATE_ARTIFACT_FINGERPRINT_MISMATCH"),
    ],
)
def test_package_validator_blocks_stale_payload_bytes(
    tmp_path: Path,
    mutation: str,
    expected_code: str,
) -> None:
    """Package validation should verify payload bytes, not only manifest refs."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    if mutation == "state_payload":
        state_id = str(request.required_sidecar_state_refs[0].sidecar_state_id)
        payload_path = sidecar_state_payload_path(state_id, ml_lab_root=ml_lab_root)
        payload = json.loads(payload_path.read_text(encoding="utf-8"))
        assert isinstance(payload, dict)
        payload["tampered"] = True
        payload_path.write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    elif mutation == "frame_payload":
        frame_ref = request.required_sidecar_frame_refs[0]
        frame_path = sidecar_frame_data_path(
            frame_ref.dataset_id,
            str(frame_ref.sidecar_frame_id),
            ml_lab_root=ml_lab_root,
        )
        frame = pd.read_parquet(frame_path)
        output_column = request.expected_output_schemas[
            sidecar_frame_artifact_id(
                frame_ref.dataset_id,
                frame_ref.sidecar_frame_id,
            )
        ][0].name
        frame.loc[frame.index[0], output_column] = (
            frame.loc[frame.index[0], output_column] + 1.0
        )
        write_parquet_dataframe(frame, frame_path)
    elif mutation == "state_payload_and_manifest":
        state_ref = request.required_sidecar_state_refs[0]
        state_id = str(state_ref.sidecar_state_id)
        payload_path = sidecar_state_payload_path(state_id, ml_lab_root=ml_lab_root)
        payload = json.loads(payload_path.read_text(encoding="utf-8"))
        assert isinstance(payload, dict)
        payload["tampered"] = True
        payload_path.write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        payload_fingerprint = sha256_hex(stable_json_dumps(payload))
        manifest_path = sidecar_state_manifest_path(state_id, ml_lab_root=ml_lab_root)
        manifest = read_manifest(manifest_path)
        assert isinstance(manifest, SidecarStateManifest)
        write_manifest(
            manifest.model_copy(
                update={"state_payload_fingerprint": payload_fingerprint}
            ),
            manifest_path,
        )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert expected_code in {blocker.code for blocker in result.blockers}


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        ("missing_split_payload", "SIDECAR_FRAME_PAYLOAD_COLUMNS_MISSING"),
        ("split_count_drift", "SIDECAR_FRAME_SPLIT_COUNTS_MISMATCH"),
    ],
)
def test_package_validator_requires_split_payload_proof_for_pool_only_sidecars(
    tmp_path: Path,
    mutation: str,
    expected_code: str,
) -> None:
    """Package proof should not trust split_counts without split payload evidence."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        recipe_join_keys=("pool_address",),
        recipe_row_grain="pool_address",
    )
    if mutation == "split_count_drift":
        frame_ref = request.required_sidecar_frame_refs[0]
        frame_path = sidecar_frame_data_path(
            frame_ref.dataset_id,
            str(frame_ref.sidecar_frame_id),
            ml_lab_root=ml_lab_root,
        )
        frame = pd.read_parquet(frame_path)
        frame["split"] = ["test", "test", "validation"]
        write_parquet_dataframe(frame, frame_path)
    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert expected_code in {blocker.code for blocker in result.blockers}


def test_package_validator_accepts_payload_split_proof_without_manifest_counts(
    tmp_path: Path,
) -> None:
    """Pool-only sidecars can prove split lineage from payload/base assignments."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        recipe_join_keys=("pool_address",),
        recipe_row_grain="pool_address",
    )
    frame_ref = request.required_sidecar_frame_refs[0]
    manifest_path = sidecar_frame_manifest_path(
        frame_ref.dataset_id,
        str(frame_ref.sidecar_frame_id),
        ml_lab_root=ml_lab_root,
    )
    manifest = read_manifest(manifest_path)
    assert isinstance(manifest, SidecarFrameManifest)
    frame_path = sidecar_frame_data_path(
        frame_ref.dataset_id,
        str(frame_ref.sidecar_frame_id),
        ml_lab_root=ml_lab_root,
    )
    frame = pd.read_parquet(frame_path)
    score_frame = pd.read_parquet(
        feature_frame_data_path(
            manifest.score_corpus_ref.dataset_id,
            manifest.score_corpus_ref.source_feature_frame_id,
            ml_lab_root=ml_lab_root,
        )
    ).loc[:, ["pool_address", "split"]]
    frame = frame.merge(
        score_frame, on="pool_address", how="left", validate="one_to_one"
    )
    write_parquet_dataframe(frame, frame_path)
    suppressed_manifest = manifest.model_copy(
        update={
            "split_counts": {},
            "partition_safety_by_split": {},
            "state_role_by_split": {},
        }
    )
    artifact_fingerprint = _frame_artifact_fingerprint_for_manifest(
        ml_lab_root,
        suppressed_manifest,
        frame,
    )
    suppressed_manifest = suppressed_manifest.model_copy(
        update={"artifact_fingerprint": artifact_fingerprint}
    )
    write_manifest(suppressed_manifest, manifest_path)
    request = request.model_copy(
        update={
            "required_sidecar_frame_refs": (
                frame_ref.model_copy(
                    update={"artifact_fingerprint": artifact_fingerprint}
                ),
            )
        }
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is True


def test_package_validator_requires_score_split_proof_when_counts_suppressed(
    tmp_path: Path,
) -> None:
    """Suppressed manifest counts still require score-frame split assignments."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        recipe_join_keys=("pool_address",),
        recipe_row_grain="pool_address",
    )
    frame_ref = request.required_sidecar_frame_refs[0]
    manifest_path = sidecar_frame_manifest_path(
        frame_ref.dataset_id,
        str(frame_ref.sidecar_frame_id),
        ml_lab_root=ml_lab_root,
    )
    manifest = read_manifest(manifest_path)
    assert isinstance(manifest, SidecarFrameManifest)
    frame_path = sidecar_frame_data_path(
        frame_ref.dataset_id,
        str(frame_ref.sidecar_frame_id),
        ml_lab_root=ml_lab_root,
    )
    frame = pd.read_parquet(frame_path)
    score_frame_path = feature_frame_data_path(
        manifest.score_corpus_ref.dataset_id,
        manifest.score_corpus_ref.source_feature_frame_id,
        ml_lab_root=ml_lab_root,
    )
    score_frame = pd.read_parquet(score_frame_path)
    write_parquet_dataframe(score_frame.drop(columns=["split"]), score_frame_path)
    suppressed_manifest = manifest.model_copy(
        update={
            "split_counts": {},
            "partition_safety_by_split": {},
            "state_role_by_split": {},
        }
    )
    artifact_fingerprint = _frame_artifact_fingerprint_for_manifest(
        ml_lab_root,
        suppressed_manifest,
        frame,
    )
    write_manifest(
        suppressed_manifest.model_copy(
            update={"artifact_fingerprint": artifact_fingerprint}
        ),
        manifest_path,
    )
    request = request.model_copy(
        update={
            "required_sidecar_frame_refs": (
                frame_ref.model_copy(
                    update={"artifact_fingerprint": artifact_fingerprint}
                ),
            )
        }
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SCORE_FEATURE_FRAME_SPLIT_MISSING" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_authenticates_score_split_assignments(
    tmp_path: Path,
) -> None:
    """Forged sidecar/score-frame split columns cannot replace the split artifact."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        recipe_join_keys=("pool_address",),
        recipe_row_grain="pool_address",
    )
    frame_ref = request.required_sidecar_frame_refs[0]
    manifest_path = sidecar_frame_manifest_path(
        frame_ref.dataset_id,
        str(frame_ref.sidecar_frame_id),
        ml_lab_root=ml_lab_root,
    )
    manifest = read_manifest(manifest_path)
    assert isinstance(manifest, SidecarFrameManifest)
    frame_path = sidecar_frame_data_path(
        frame_ref.dataset_id,
        str(frame_ref.sidecar_frame_id),
        ml_lab_root=ml_lab_root,
    )
    frame = pd.read_parquet(frame_path)
    score_frame_path = feature_frame_data_path(
        manifest.score_corpus_ref.dataset_id,
        manifest.score_corpus_ref.source_feature_frame_id,
        ml_lab_root=ml_lab_root,
    )
    score_frame = pd.read_parquet(score_frame_path)
    forged_split = "validation"
    score_frame["split"] = forged_split
    frame = frame.drop(columns=["split"], errors="ignore").merge(
        score_frame.loc[:, ["pool_address", "split"]],
        on="pool_address",
        how="left",
        validate="one_to_one",
    )
    write_parquet_dataframe(score_frame, score_frame_path)
    write_parquet_dataframe(frame, frame_path)
    suppressed_manifest = manifest.model_copy(
        update={
            "split_counts": {},
            "partition_safety_by_split": {},
            "state_role_by_split": {},
        }
    )
    artifact_fingerprint = _frame_artifact_fingerprint_for_manifest(
        ml_lab_root,
        suppressed_manifest,
        frame,
    )
    write_manifest(
        suppressed_manifest.model_copy(
            update={"artifact_fingerprint": artifact_fingerprint}
        ),
        manifest_path,
    )
    request = request.model_copy(
        update={
            "required_sidecar_frame_refs": (
                frame_ref.model_copy(
                    update={"artifact_fingerprint": artifact_fingerprint}
                ),
            )
        }
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SCORE_FEATURE_FRAME_SPLIT_ASSIGNMENT_MISMATCH" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_requires_score_split_group_key(
    tmp_path: Path,
) -> None:
    """Split assignment proof cannot move to a group key absent from score rows."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    frame_ref = request.required_sidecar_frame_refs[0]
    manifest_path = sidecar_frame_manifest_path(
        frame_ref.dataset_id,
        str(frame_ref.sidecar_frame_id),
        ml_lab_root=ml_lab_root,
    )
    manifest = read_manifest(manifest_path)
    assert isinstance(manifest, SidecarFrameManifest)
    split_ref = manifest.score_corpus_ref.split_id
    assert split_ref is not None
    split_manifest_file = split_manifest_path(
        frame_ref.dataset_id,
        split_ref,
        ml_lab_root=ml_lab_root,
    )
    split_payload_path = split_data_path(
        frame_ref.dataset_id,
        split_ref,
        ml_lab_root=ml_lab_root,
    )
    split_manifest_payload = json.loads(split_manifest_file.read_text(encoding="utf-8"))
    split_manifest_payload["group_key"] = "ghost_group"
    split_manifest_file.write_text(
        json.dumps(split_manifest_payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    split_assignments = pd.read_parquet(split_payload_path)
    split_assignments["ghost_group"] = [
        f"ghost_{index}" for index in range(len(split_assignments))
    ]
    write_parquet_dataframe(
        split_assignments.loc[:, ["ghost_group", "split"]],
        split_payload_path,
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SCORE_FEATURE_FRAME_SPLIT_GROUP_KEY_MISSING" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_binds_score_split_manifest_identity(
    tmp_path: Path,
) -> None:
    """Split manifests loaded by path must declare the requested split identity."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    frame_ref = request.required_sidecar_frame_refs[0]
    manifest_path = sidecar_frame_manifest_path(
        frame_ref.dataset_id,
        str(frame_ref.sidecar_frame_id),
        ml_lab_root=ml_lab_root,
    )
    manifest = read_manifest(manifest_path)
    assert isinstance(manifest, SidecarFrameManifest)
    split_ref = manifest.score_corpus_ref.split_id
    assert split_ref is not None
    split_manifest_file = split_manifest_path(
        frame_ref.dataset_id,
        split_ref,
        ml_lab_root=ml_lab_root,
    )
    split_manifest_payload = json.loads(split_manifest_file.read_text(encoding="utf-8"))
    split_manifest_payload["split_id"] = "ghost_split_v1"
    split_manifest_payload["artifact_fingerprint"] = "ghost_split_fp"
    split_manifest_file.write_text(
        json.dumps(split_manifest_payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SCORE_FEATURE_FRAME_SPLIT_MANIFEST_MISMATCH" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_rejects_degenerate_score_split_group_key(
    tmp_path: Path,
) -> None:
    """Split proof cannot use split itself as the row assignment group key."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    frame_ref = request.required_sidecar_frame_refs[0]
    manifest_path = sidecar_frame_manifest_path(
        frame_ref.dataset_id,
        str(frame_ref.sidecar_frame_id),
        ml_lab_root=ml_lab_root,
    )
    manifest = read_manifest(manifest_path)
    assert isinstance(manifest, SidecarFrameManifest)
    split_ref = manifest.score_corpus_ref.split_id
    assert split_ref is not None
    split_manifest_file = split_manifest_path(
        frame_ref.dataset_id,
        split_ref,
        ml_lab_root=ml_lab_root,
    )
    split_manifest_payload = json.loads(split_manifest_file.read_text(encoding="utf-8"))
    split_manifest_payload["group_key"] = "split"
    split_manifest_file.write_text(
        json.dumps(split_manifest_payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SCORE_FEATURE_FRAME_SPLIT_GROUP_KEY_INVALID" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_authenticates_score_upstream_fingerprints(
    tmp_path: Path,
) -> None:
    """Current score feature/split manifests must match sidecar upstream refs."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    frame_ref = request.required_sidecar_frame_refs[0]
    manifest_path = sidecar_frame_manifest_path(
        frame_ref.dataset_id,
        str(frame_ref.sidecar_frame_id),
        ml_lab_root=ml_lab_root,
    )
    manifest = read_manifest(manifest_path)
    assert isinstance(manifest, SidecarFrameManifest)
    feature_manifest_file = feature_frame_manifest_path(
        manifest.score_corpus_ref.dataset_id,
        manifest.score_corpus_ref.source_feature_frame_id,
        ml_lab_root=ml_lab_root,
    )
    feature_manifest_payload = json.loads(
        feature_manifest_file.read_text(encoding="utf-8")
    )
    feature_manifest_payload["artifact_fingerprint"] = "mutated_score_feature_fp"
    feature_manifest_file.write_text(
        json.dumps(feature_manifest_payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SCORE_FEATURE_FRAME_UPSTREAM_FINGERPRINT_MISMATCH" in {
        blocker.code for blocker in result.blockers
    }


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        ("missing_recipe", "SIDECAR_RECIPE_MISSING"),
        ("state_fingerprint", "SIDECAR_STATE_FINGERPRINT_MISMATCH"),
        ("state_self_identity", "SIDECAR_STATE_REF_ID_MISMATCH"),
        ("frame_fingerprint", "SIDECAR_FRAME_FINGERPRINT_MISMATCH"),
        ("frame_self_identity", "SIDECAR_FRAME_REF_ID_MISMATCH"),
        ("state_producer", "SIDECAR_STATE_PRODUCER_UNSUPPORTED"),
        ("frame_producer", "SIDECAR_FRAME_PRODUCER_UNSUPPORTED"),
        ("frame_schema", "SIDECAR_FRAME_SCHEMA_MISMATCH"),
        ("target_audit_failed", "TARGET_ACCESS_AUDIT_FAILED"),
    ],
)
def test_package_validator_blocks_mechanical_failures(
    tmp_path: Path,
    mutation: str,
    expected_code: str,
) -> None:
    """Missing artifacts, fingerprint drift, schema drift, and audit failure block."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    if mutation == "missing_recipe":
        (ml_lab_root / "specs" / "sidecar_recipes" / "proving_sidecar_v1.yaml").unlink()
    elif mutation == "state_fingerprint":
        state_ref = request.required_sidecar_state_refs[0].model_copy(
            update={"artifact_fingerprint": "wrong_state_fp"}
        )
        request = request.model_copy(
            update={"required_sidecar_state_refs": (state_ref,)}
        )
    elif mutation == "state_self_identity":
        state_ref = request.required_sidecar_state_refs[0]
        manifest_path = sidecar_state_manifest_path(
            str(state_ref.sidecar_state_id),
            ml_lab_root=ml_lab_root,
        )
        manifest = SidecarStateManifest.model_validate_json(
            manifest_path.read_text(encoding="utf-8")
        )
        write_manifest(
            manifest.model_copy(update={"sidecar_state_id": "other_state_v1"}),
            manifest_path,
        )
    elif mutation == "state_producer":
        state_ref = request.required_sidecar_state_refs[0]
        manifest_path = sidecar_state_manifest_path(
            str(state_ref.sidecar_state_id),
            ml_lab_root=ml_lab_root,
        )
        manifest = SidecarStateManifest.model_validate_json(
            manifest_path.read_text(encoding="utf-8")
        )
        write_manifest(
            manifest.model_copy(
                update={
                    "producer": manifest.producer.model_copy(
                        update={
                            "entrypoint_path": "dev/ml_lab/scripts/manual.py",
                            "resolved_file_paths": (
                                *manifest.producer.resolved_file_paths,
                                "dev/ml_lab/scripts/manual.py",
                            ),
                        }
                    )
                }
            ),
            manifest_path,
        )
    elif mutation == "frame_fingerprint":
        frame_ref = request.required_sidecar_frame_refs[0].model_copy(
            update={"artifact_fingerprint": "wrong_frame_fp"}
        )
        request = request.model_copy(
            update={"required_sidecar_frame_refs": (frame_ref,)}
        )
    elif mutation == "frame_self_identity":
        frame_ref = request.required_sidecar_frame_refs[0]
        manifest_path = sidecar_frame_manifest_path(
            frame_ref.dataset_id,
            str(frame_ref.sidecar_frame_id),
            ml_lab_root=ml_lab_root,
        )
        manifest = SidecarFrameManifest.model_validate_json(
            manifest_path.read_text(encoding="utf-8")
        )
        write_manifest(
            manifest.model_copy(update={"sidecar_frame_id": "other_sidecar_frame_v1"}),
            manifest_path,
        )
    elif mutation == "frame_producer":
        frame_ref = request.required_sidecar_frame_refs[0]
        manifest_path = sidecar_frame_manifest_path(
            frame_ref.dataset_id,
            str(frame_ref.sidecar_frame_id),
            ml_lab_root=ml_lab_root,
        )
        manifest = SidecarFrameManifest.model_validate_json(
            manifest_path.read_text(encoding="utf-8")
        )
        write_manifest(
            manifest.model_copy(
                update={
                    "producer": manifest.producer.model_copy(
                        update={
                            "entrypoint_path": "dev/ml_lab/scripts/manual.py",
                            "resolved_file_paths": (
                                *manifest.producer.resolved_file_paths,
                                "dev/ml_lab/scripts/manual.py",
                            ),
                        }
                    )
                }
            ),
            manifest_path,
        )
    elif mutation == "frame_schema":
        frame_key = next(iter(request.expected_output_schemas))
        request = request.model_copy(
            update={
                "expected_output_schemas": {
                    frame_key: (
                        OutputColumnDescriptor(name="other_score", kind="score"),
                    )
                }
            }
        )
    elif mutation == "target_audit_failed":
        frame_ref = request.required_sidecar_frame_refs[0]
        manifest_path = sidecar_frame_manifest_path(
            frame_ref.dataset_id,
            str(frame_ref.sidecar_frame_id),
            ml_lab_root=ml_lab_root,
        )
        manifest = SidecarFrameManifest.model_validate_json(
            manifest_path.read_text(encoding="utf-8")
        )
        write_manifest(
            manifest.model_copy(
                update={
                    "target_access_audit": TargetAccessAudit(
                        passed=False,
                        loaded_label_sources=("labels.parquet",),
                    )
                }
            ),
            manifest_path,
        )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert expected_code in {blocker.code for blocker in result.blockers}
    assert result.package_manifest.package_validation_status == "blocked"


def test_package_validator_binds_target_access_audit_to_frame_fingerprint(
    tmp_path: Path,
) -> None:
    """A hand-edited target-access audit should stale the frame artifact identity."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    frame_ref = request.required_sidecar_frame_refs[0]
    manifest_path = sidecar_frame_manifest_path(
        frame_ref.dataset_id,
        str(frame_ref.sidecar_frame_id),
        ml_lab_root=ml_lab_root,
    )
    manifest = read_manifest(manifest_path)
    assert isinstance(manifest, SidecarFrameManifest)
    write_manifest(
        manifest.model_copy(
            update={
                "target_access_audit": TargetAccessAudit(
                    passed=True,
                    loaded_feature_sources=("feature_frames/alternate.parquet",),
                )
            }
        ),
        manifest_path,
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SIDECAR_FRAME_PAYLOAD_FINGERPRINT_MISMATCH" in {
        blocker.code for blocker in result.blockers
    }


@pytest.mark.parametrize(
    ("component_packageability", "feature_packageability", "expected_code"),
    [
        ("diagnostic_only", "packageable", "SEMANTIC_COMPONENT_BLOCKED"),
        ("forbidden", "packageable", "SEMANTIC_COMPONENT_BLOCKED"),
        ("unknown", "packageable", "SEMANTIC_COMPONENT_BLOCKED"),
        ("packageable", "diagnostic_only", "SEMANTIC_FEATURE_BLOCKED"),
        ("packageable", "forbidden", "SEMANTIC_FEATURE_BLOCKED"),
        ("packageable", "unknown", "SEMANTIC_FEATURE_BLOCKED"),
    ],
)
def test_package_validator_blocks_semantic_packageability_failures(
    tmp_path: Path,
    component_packageability: str,
    feature_packageability: str,
    expected_code: str,
) -> None:
    """P4 should fail closed on diagnostic, forbidden, and unknown semantics."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        component_packageability=component_packageability,
        feature_packageability=feature_packageability,
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert expected_code in {blocker.code for blocker in result.blockers}


def test_conditional_packageability_blocks_without_concrete_package_proof(
    tmp_path: Path,
) -> None:
    """packageable_if_scorer_exists should remain blocked until proof resolves."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        feature_packageability="packageable_if_scorer_exists",
        feature_required_package_kind="reference_package",
        feature_sidecar_recipe_id=None,
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "CONDITIONAL_PACKAGE_PROOF_MISSING" in {
        blocker.code for blocker in result.blockers
    }


def test_conditional_packageability_cannot_override_forbidden_dependencies(
    tmp_path: Path,
) -> None:
    """Conditional scorer proof must not promote forbidden scored-row dependencies."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        feature_packageability="packageable_if_scorer_exists",
        feature_required_package_kind="scorer",
    )
    _write_package_semantic_contract(
        ml_lab_root,
        include_gate=True,
        feature_packageability="packageable_if_scorer_exists",
        feature_required_package_kind="scorer",
        feature_scored_row_future_dependency="forbidden",
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SPEC_VALIDATION_FAILED" in {blocker.code for blocker in result.blockers}


@pytest.mark.parametrize(
    "feature_time_class", ["posthoc_diagnostic", "forbidden_target"]
)
def test_conditional_packageability_cannot_override_forbidden_time_class(
    tmp_path: Path,
    feature_time_class: str,
) -> None:
    """Conditional scorer proof must not promote target or post-hoc feature classes."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        feature_packageability="packageable_if_scorer_exists",
        feature_required_package_kind="scorer",
    )
    _write_package_semantic_contract(
        ml_lab_root,
        include_gate=True,
        feature_packageability="packageable_if_scorer_exists",
        feature_required_package_kind="scorer",
        feature_time_class=feature_time_class,
        feature_score_time_available=False,
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SPEC_VALIDATION_FAILED" in {blocker.code for blocker in result.blockers}


@pytest.mark.parametrize(
    ("learned_state_role", "score_materialization_mode"),
    [
        ("heldout_safe_final_fit", "train_oof"),
        ("fold_local_oof", "heldout_safe_transform"),
    ],
)
def test_conditional_packageability_cannot_override_oof_fresh_safety(
    tmp_path: Path,
    learned_state_role: str,
    score_materialization_mode: str,
) -> None:
    """Conditional scorer proof must not promote train-OOF/fold-local semantics."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        feature_packageability="packageable_if_scorer_exists",
        feature_required_package_kind="scorer",
    )
    _write_package_semantic_contract(
        ml_lab_root,
        include_gate=True,
        feature_packageability="packageable_if_scorer_exists",
        feature_required_package_kind="scorer",
        feature_learned_state_role=learned_state_role,
        feature_score_materialization_mode=score_materialization_mode,
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SEMANTIC_FEATURE_OOF_BLOCKED" in {
        blocker.code for blocker in result.blockers
    }


@pytest.mark.parametrize(
    "feature_packageability", ["packageable", "packageable_if_scorer_exists"]
)
def test_feature_packageability_cannot_override_oof_time_class(
    tmp_path: Path,
    feature_packageability: str,
) -> None:
    """Feature packageability must not promote OOF time-class semantics."""

    required_package_kind = (
        "scorer" if feature_packageability == "packageable_if_scorer_exists" else "none"
    )
    ml_lab_root, request = _proving_package_request(
        tmp_path,
        feature_packageability=feature_packageability,
        feature_required_package_kind=required_package_kind,
    )
    _write_package_semantic_contract(
        ml_lab_root,
        include_gate=True,
        feature_packageability=feature_packageability,
        feature_required_package_kind=required_package_kind,
        feature_time_class="oof_prediction",
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SEMANTIC_FEATURE_OOF_BLOCKED" in {
        blocker.code for blocker in result.blockers
    }


@pytest.mark.parametrize(
    "component_packageability", ["packageable", "packageable_if_scorer_exists"]
)
@pytest.mark.parametrize(
    ("learned_state_role", "score_materialization_mode"),
    [
        ("heldout_safe_final_fit", "train_oof"),
        ("fold_local_oof", "heldout_safe_transform"),
    ],
)
def test_component_packageability_cannot_override_oof_fresh_safety(
    tmp_path: Path,
    component_packageability: str,
    learned_state_role: str,
    score_materialization_mode: str,
) -> None:
    """Component packageability must not promote train-OOF/fold-local semantics."""

    ml_lab_root, request = _proving_package_request(
        tmp_path,
        component_packageability=component_packageability,
    )
    _write_package_semantic_contract(
        ml_lab_root,
        include_gate=True,
        component_packageability=component_packageability,
        component_learned_state_role=learned_state_role,
        component_score_materialization_mode=score_materialization_mode,
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SEMANTIC_COMPONENT_OOF_BLOCKED" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_rejects_train_oof_frame_as_fresh_input(
    tmp_path: Path,
) -> None:
    """Train OOF frames and fold-local states cannot authorize fresh package use."""

    ml_lab_root = _ml_lab_root(tmp_path)
    recipe_path = _write_recipe_spec(ml_lab_root)
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_ad_v1",
        export_id="A_D",
        rows=[
            *_rows(("A", "B", "C", "D"), split="train", rows_per_export=2),
            *_rows(("V",), split="validation", rows_per_export=2),
            *_rows(("T",), split="test", rows_per_export=2),
        ],
    )
    result = oof_transform_sidecar(
        _request(
            mode="oof-transform",
            recipe_path=recipe_path,
            state_id="proving_oof_v1",
            frame_id="proving_oof_frame_v1",
            fit_corpus=_corpus(
                corpus_id="pull_ad_fit_v1",
                dataset_id="pull_ad_v1",
                export_id="A_D",
                included_exports=("A", "B", "C", "D"),
                partition_names=("train",),
                label_policy="fit_only_labels_allowed",
            ),
            score_corpus=_corpus(
                corpus_id="pull_ad_score_v1",
                dataset_id="pull_ad_v1",
                export_id="A_D",
                included_exports=("A", "B", "C", "D"),
                label_policy="transform_targets_forbidden",
            ),
        ),
        ml_lab_root=ml_lab_root,
    )
    assert result.frame_manifest is not None
    _write_package_semantic_contract(ml_lab_root)
    request = _package_request_from_frame(
        result.frame_manifest,
        semantic_contract_refs=("proving_package_semantic_v1",),
        decision_stack_contract_ref=None,
        denominator_report_ref=None,
    )

    package_result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert package_result.passed is False
    blocker_codes = {blocker.code for blocker in package_result.blockers}
    assert "TRAIN_OOF_FRAME_FRESH_FORBIDDEN" in blocker_codes
    assert "FOLD_LOCAL_OOF_STATE_FRESH_FORBIDDEN" in blocker_codes


def test_successor_refit_package_requires_train_eligibility_marker(
    tmp_path: Path,
) -> None:
    """A-D+E successor state can score F only while E eligibility is present."""

    ml_lab_root, request = _successor_f_package_request(tmp_path)
    marker_path = train_eligibility_manifest_path(
        "pull_e_v1",
        "E",
        ml_lab_root=ml_lab_root,
    )
    marker_path.unlink()

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "TRAIN_ELIGIBILITY_MANIFEST_MISSING" in {
        blocker.code for blocker in result.blockers
    }


def test_successor_refit_package_scores_f_after_e_train_eligibility(
    tmp_path: Path,
) -> None:
    """The rolling A-D then A-D+E lifecycle should pass at package scale."""

    ml_lab_root, request = _successor_f_package_request(tmp_path)

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is True


def test_package_validator_binds_frame_to_required_source_state(
    tmp_path: Path,
) -> None:
    """A package cannot validate one state while packaging a frame from another."""

    ml_lab_root, request = _successor_f_package_request(tmp_path)
    ad_manifest = read_manifest(
        sidecar_state_manifest_path("proving_ad_v1", ml_lab_root=ml_lab_root)
    )
    assert isinstance(ad_manifest, SidecarStateManifest)
    unrelated_state_ref = SidecarStateRef(
        sidecar_state_id=ad_manifest.sidecar_state_id,
        sidecar_recipe_id=ad_manifest.sidecar_recipe_id,
        state_role=ad_manifest.state_role,
        fit_corpus_ref=ad_manifest.fit_corpus_ref,
        score_corpus_ref=request.required_sidecar_state_refs[0].score_corpus_ref,
        materialization_mode=request.required_sidecar_state_refs[
            0
        ].materialization_mode,
        state_generation=ad_manifest.state_generation,
        refit_from_state_id=ad_manifest.refit_from_state_id,
        artifact_fingerprint=ad_manifest.artifact_fingerprint,
    )
    request = request.model_copy(
        update={"required_sidecar_state_refs": (unrelated_state_ref,)}
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SIDECAR_FRAME_STATE_REF_MISSING" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_binds_state_refs_to_loaded_state_manifest(
    tmp_path: Path,
) -> None:
    """State refs cannot forge fit lineage independently of the state manifest."""

    ml_lab_root, request = _successor_f_package_request(tmp_path)
    fit_corpus_ref = request.required_sidecar_state_refs[0].fit_corpus_ref
    assert fit_corpus_ref is not None
    forged_state_ref = request.required_sidecar_state_refs[0].model_copy(
        update={
            "fit_corpus_ref": fit_corpus_ref.model_copy(
                update={"corpus_id": "forged_fit_v1"}
            )
        }
    )
    frame_ref = request.required_sidecar_frame_refs[0]
    manifest_path = sidecar_frame_manifest_path(
        frame_ref.dataset_id,
        str(frame_ref.sidecar_frame_id),
        ml_lab_root=ml_lab_root,
    )
    manifest = read_manifest(manifest_path)
    assert isinstance(manifest, SidecarFrameManifest)
    write_manifest(
        manifest.model_copy(update={"source_sidecar_state_refs": (forged_state_ref,)}),
        manifest_path,
    )
    request = request.model_copy(
        update={"required_sidecar_state_refs": (forged_state_ref,)}
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    blocker_codes = {blocker.code for blocker in result.blockers}
    assert "SIDECAR_STATE_LINEAGE_MISMATCH" in blocker_codes
    assert "SIDECAR_FRAME_STATE_LINEAGE_MISMATCH" in blocker_codes


def test_package_validator_binds_state_manifest_fit_lineage_to_artifact(
    tmp_path: Path,
) -> None:
    """A state manifest cannot drift fit lineage without changing artifact identity."""

    ml_lab_root, request = _successor_f_package_request(tmp_path)
    state_ref = request.required_sidecar_state_refs[0]
    fit_corpus_ref = state_ref.fit_corpus_ref
    assert fit_corpus_ref is not None
    forged_fit_corpus_ref = fit_corpus_ref.model_copy(
        update={"corpus_id": "forged_fit_v1"}
    )
    state_manifest_path = sidecar_state_manifest_path(
        str(state_ref.sidecar_state_id),
        ml_lab_root=ml_lab_root,
    )
    state_manifest = read_manifest(state_manifest_path)
    assert isinstance(state_manifest, SidecarStateManifest)
    write_manifest(
        state_manifest.model_copy(update={"fit_corpus_ref": forged_fit_corpus_ref}),
        state_manifest_path,
    )
    forged_state_ref = state_ref.model_copy(
        update={"fit_corpus_ref": forged_fit_corpus_ref}
    )
    frame_ref = request.required_sidecar_frame_refs[0]
    frame_manifest_path = sidecar_frame_manifest_path(
        frame_ref.dataset_id,
        str(frame_ref.sidecar_frame_id),
        ml_lab_root=ml_lab_root,
    )
    frame_manifest = read_manifest(frame_manifest_path)
    assert isinstance(frame_manifest, SidecarFrameManifest)
    write_manifest(
        frame_manifest.model_copy(
            update={"source_sidecar_state_refs": (forged_state_ref,)}
        ),
        frame_manifest_path,
    )
    request = request.model_copy(
        update={"required_sidecar_state_refs": (forged_state_ref,)}
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SIDECAR_STATE_ARTIFACT_FINGERPRINT_MISMATCH" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_binds_frame_state_score_corpus_to_frame(
    tmp_path: Path,
) -> None:
    """Frame state refs cannot redirect score membership away from the frame."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    state_ref = request.required_sidecar_state_refs[0]
    score_corpus_ref = state_ref.score_corpus_ref
    assert score_corpus_ref is not None
    forged_state_ref = state_ref.model_copy(
        update={
            "score_corpus_ref": score_corpus_ref.model_copy(
                update={"included_exports": ("F",)}
            )
        }
    )
    frame_ref = request.required_sidecar_frame_refs[0]
    manifest_path = sidecar_frame_manifest_path(
        frame_ref.dataset_id,
        str(frame_ref.sidecar_frame_id),
        ml_lab_root=ml_lab_root,
    )
    manifest = read_manifest(manifest_path)
    assert isinstance(manifest, SidecarFrameManifest)
    write_manifest(
        manifest.model_copy(update={"source_sidecar_state_refs": (forged_state_ref,)}),
        manifest_path,
    )
    request = request.model_copy(
        update={"required_sidecar_state_refs": (forged_state_ref,)}
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SIDECAR_FRAME_STATE_SCORE_CORPUS_MISMATCH" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_rejects_misdeclared_score_membership(
    tmp_path: Path,
) -> None:
    """Score corpus included_exports cannot claim another sealed export."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    frame_ref = request.required_sidecar_frame_refs[0]
    manifest_path = sidecar_frame_manifest_path(
        frame_ref.dataset_id,
        str(frame_ref.sidecar_frame_id),
        ml_lab_root=ml_lab_root,
    )
    manifest = read_manifest(manifest_path)
    assert isinstance(manifest, SidecarFrameManifest)
    forged_score_ref = manifest.score_corpus_ref.model_copy(
        update={"included_exports": ("F",)}
    )
    forged_state_refs = tuple(
        state_ref.model_copy(update={"score_corpus_ref": forged_score_ref})
        for state_ref in manifest.source_sidecar_state_refs
    )
    forged_manifest = manifest.model_copy(
        update={
            "score_corpus_ref": forged_score_ref,
            "source_sidecar_state_refs": forged_state_refs,
        }
    )
    frame = pd.read_parquet(
        sidecar_frame_data_path(
            frame_ref.dataset_id,
            str(frame_ref.sidecar_frame_id),
            ml_lab_root=ml_lab_root,
        )
    )
    artifact_fingerprint = _frame_artifact_fingerprint_for_manifest(
        ml_lab_root,
        forged_manifest,
        frame,
    )
    forged_manifest = forged_manifest.model_copy(
        update={"artifact_fingerprint": artifact_fingerprint}
    )
    write_manifest(forged_manifest, manifest_path)
    request = request.model_copy(
        update={
            "required_sidecar_state_refs": forged_state_refs,
            "required_sidecar_frame_refs": (
                frame_ref.model_copy(
                    update={"artifact_fingerprint": artifact_fingerprint}
                ),
            ),
        }
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SIDECAR_SCORE_CORPUS_EXPORT_MEMBERSHIP_UNVERIFIED" in {
        blocker.code for blocker in result.blockers
    }


def test_e_in_fit_state_scoring_e_fails_before_package_pass(tmp_path: Path) -> None:
    """A successor state that learned E must not be usable to claim sealed-E scoring."""

    ml_lab_root, request = _successor_f_package_request(tmp_path)
    frame_ref = request.required_sidecar_frame_refs[0]

    with pytest.raises(SidecarMaterializationError, match="overlaps fitted"):
        transform_sidecar(
            _request(
                mode="transform",
                recipe_path=ml_lab_root
                / "specs"
                / "sidecar_recipes"
                / "proving_sidecar_v1.yaml",
                frame_id="bad_e_from_ade_v1",
                score_corpus=_e_corpus(),
                source_state_manifest_path=(
                    ml_lab_root
                    / "artifacts"
                    / "sidecar_states"
                    / str(request.required_sidecar_state_refs[0].sidecar_state_id)
                    / "manifest.json"
                ),
                materialization_mode="heldout_safe_transform",
            ),
            ml_lab_root=ml_lab_root,
        )
    assert frame_ref.dataset_id == "pull_f_v1"


def test_multi_component_package_requires_decision_stack_contract(
    tmp_path: Path,
) -> None:
    """Multi-component/funnel packages should not pass without a stack contract."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    request = request.model_copy(
        update={
            "decision_stack_contract_ref": None,
            "denominator_accounting_report_ref": None,
        }
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "DECISION_STACK_CONTRACT_MISSING" in {
        blocker.code for blocker in result.blockers
    }


def test_single_strong_gate_component_requires_decision_stack_contract(
    tmp_path: Path,
) -> None:
    """A single semantic component with routing power still needs stack proof."""

    ml_lab_root, request = _successor_f_package_request(tmp_path)
    _write_package_semantic_contract(
        ml_lab_root,
        include_gate=False,
        component_decision_power="strong_gate",
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "DECISION_STACK_CONTRACT_MISSING" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_blocks_stack_components_outside_package_refs(
    tmp_path: Path,
) -> None:
    """Decision-stack components must be bound to the package semantic refs."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    _write_external_semantic_contract(ml_lab_root)
    _write_decision_stack(ml_lab_root, component_id="external_gate_v1")

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "DECISION_STACK_COMPONENTS_UNBOUND" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_blocks_stack_missing_package_decision_component(
    tmp_path: Path,
) -> None:
    """Decision stacks should cover all decision-affecting package components."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    _write_decision_stack(ml_lab_root)

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "DECISION_STACK_COMPONENTS_INCOMPLETE" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_binds_frame_schema_to_recipe(
    tmp_path: Path,
) -> None:
    """A hand-edited frame manifest cannot redefine recipe join semantics."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    frame_ref = request.required_sidecar_frame_refs[0]
    manifest_path = sidecar_frame_manifest_path(
        frame_ref.dataset_id,
        str(frame_ref.sidecar_frame_id),
        ml_lab_root=ml_lab_root,
    )
    manifest = read_manifest(manifest_path)
    assert isinstance(manifest, SidecarFrameManifest)
    write_manifest(
        manifest.model_copy(
            update={
                "row_grain": "pool_address",
                "join_keys": ("pool_address",),
            }
        ),
        manifest_path,
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "SIDECAR_FRAME_RECIPE_SCHEMA_MISMATCH" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_requires_semantics_for_packaged_output(
    tmp_path: Path,
) -> None:
    """Semantic refs cannot prove only a gate while ignoring the sidecar output."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    _write_package_semantic_contract(
        ml_lab_root,
        include_gate=True,
        include_sidecar=False,
    )
    _write_decision_stack(ml_lab_root)

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "PACKAGE_OUTPUT_SEMANTIC_MISSING" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_requires_package_local_output_source_component(
    tmp_path: Path,
) -> None:
    """Output semantics cannot import an unchecked external source component."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    _write_external_semantic_contract(ml_lab_root, include_sidecar_component=True)
    _write_package_semantic_contract(
        ml_lab_root,
        include_gate=True,
        feature_source_component_id="external_sidecar_component_v1",
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    blocker_codes = {blocker.code for blocker in result.blockers}
    assert "PACKAGE_OUTPUT_RECIPE_UNBOUND" in blocker_codes
    assert "DECISION_STACK_OUTPUTS_UNBOUND" in blocker_codes


def test_package_validator_requires_stack_route_to_use_packaged_output(
    tmp_path: Path,
) -> None:
    """Owning stack stages cannot list package outputs without routing on them."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    _write_decision_stack(
        ml_lab_root,
        include_sidecar_stage=True,
        sidecar_route_column="hard_scam_filter_output",
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "DECISION_STACK_OUTPUTS_UNBOUND" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_requires_route_columns_to_be_stage_io(
    tmp_path: Path,
) -> None:
    """Route predicates cannot mention free-floating undeclared columns."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    _write_decision_stack(
        ml_lab_root,
        include_sidecar_stage=True,
        declare_sidecar_output_io=False,
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "DECISION_STACK_ROUTE_COLUMNS_UNDECLARED" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_binds_string_route_columns_to_stage_io(
    tmp_path: Path,
) -> None:
    """String route predicates must not hide undeclared package columns."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    _write_decision_stack(
        ml_lab_root,
        include_sidecar_stage=True,
        sidecar_route_column="ghost_score",
        sidecar_route_as_string=True,
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "DECISION_STACK_ROUTE_COLUMNS_UNDECLARED" in {
        blocker.code for blocker in result.blockers
    }


@pytest.mark.parametrize(
    "root_universe_ref",
    [
        "temporal_holdout/full_denominator",
        "pull_e_v1/temporal_holdout/full_denominator",
        "seeded_holdout/temporal_holdout",
        "temporal_holdout-v1/full_denominator",
        "pull_e_v1/temporal_holdout_v1/full_denominator",
        "pull_e_v1.temporal_holdout.full_denominator",
    ],
)
def test_package_validator_blocks_temporal_decision_stack_root(
    tmp_path: Path,
    root_universe_ref: str,
) -> None:
    """Seeded package evidence cannot smuggle temporal holdout through the stack."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    _write_decision_stack(
        ml_lab_root,
        include_sidecar_stage=True,
        root_universe_ref=root_universe_ref,
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "DECISION_STACK_TEMPORAL_HOLDOUT_REQUIRES_TEMPORAL_EVIDENCE" in {
        blocker.code for blocker in result.blockers
    }


@pytest.mark.parametrize("route_as_string", [False, True])
def test_package_validator_binds_route_rhs_columns_to_stage_io(
    tmp_path: Path,
    route_as_string: bool,
) -> None:
    """Route predicates cannot hide undeclared RHS column dependencies."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    _write_decision_stack(
        ml_lab_root,
        include_sidecar_stage=True,
        sidecar_route_column="proving_score",
        sidecar_route_rhs="ghost_score",
        sidecar_route_as_string=route_as_string,
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "DECISION_STACK_ROUTE_COLUMNS_UNDECLARED" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_requires_stack_columns_in_package_evidence(
    tmp_path: Path,
) -> None:
    """Stack route and terminal columns must exist in package evidence payloads."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    score_frame_path = feature_frame_data_path(
        "pull_e_v1",
        "behavior_trajectory_t15_v1",
        ml_lab_root=ml_lab_root,
    )
    score_frame = pd.read_parquet(score_frame_path)
    write_parquet_dataframe(
        score_frame.drop(columns=["proving_score_terminal_reason"]),
        score_frame_path,
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "DECISION_STACK_EVIDENCE_COLUMNS_MISSING" in {
        blocker.code for blocker in result.blockers
    }


def test_package_validator_rejects_absolute_denominator_report_ref(
    tmp_path: Path,
) -> None:
    """Denominator evidence should stay durable and repo-relative."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    external_report_path = tmp_path / "external_denominator_report.json"
    external_report_path.write_text(
        json.dumps(
            {
                "schema_version": "v1",
                "report_id": "external_denominator_report_v1",
                "root_row_count": 3,
                "input_count": 3,
                "pass_count": 1,
                "fail_count": 2,
                "abstain_count": 0,
                "no_score_count": 0,
                "final_output_count": 1,
                "terminal_reason_counts": {"scam_no_touch": 2},
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    request = request.model_copy(
        update={"denominator_accounting_report_ref": str(external_report_path)}
    )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert "DENOMINATOR_REPORT_PATH_NON_DURABLE" in {
        blocker.code for blocker in result.blockers
    }


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        ("missing_terminal_reason", "SPEC_VALIDATION_FAILED"),
        ("survivor_only_report", "DENOMINATOR_REPORT_ROOT_MISMATCH"),
        ("colluding_survivor_counts", "DENOMINATOR_REPORT_ROOT_MISMATCH"),
        ("survivor_root_contract", "DENOMINATOR_ROOT_CONTRACT_UNSUPPORTED"),
        ("missing_stage_counts", "DENOMINATOR_STAGE_COUNTS_INCOMPLETE"),
        ("stage_absolute_report_ref", "DENOMINATOR_REPORT_PATH_NON_DURABLE"),
        ("stage_mismatched_report_ref", "DENOMINATOR_REPORT_REF_MISMATCH"),
        ("abstain_no_score_mismatch", "DENOMINATOR_REPORT_ABSTAIN_COUNT_MISMATCH"),
    ],
)
def test_hard_gate_stack_denominator_failures_block_package(
    tmp_path: Path,
    mutation: str,
    expected_code: str,
) -> None:
    """Hard gates need terminal reasons and full-denominator report evidence."""

    ml_lab_root, request = _proving_package_request(tmp_path)
    request = request.model_copy(update={"required_package_kind": "decision_stack"})
    if mutation == "missing_terminal_reason":
        _write_decision_stack(ml_lab_root, missing_terminal_reason=True)
    elif mutation == "survivor_only_report":
        _write_denominator_report(
            ml_lab_root,
            root=1,
            passed=1,
            failed=0,
            terminal_reason_counts={},
        )
    elif mutation == "colluding_survivor_counts":
        _write_decision_stack(
            ml_lab_root,
            include_sidecar_stage=True,
            root_row_count=1,
            pass_count=1,
            fail_count=0,
        )
        _write_denominator_report(
            ml_lab_root,
            root=1,
            passed=1,
            failed=0,
            terminal_reason_counts={},
        )
    elif mutation == "survivor_root_contract":
        _write_decision_stack(
            ml_lab_root,
            include_sidecar_stage=True,
            root_row_count_contract="survivor_only",
        )
    elif mutation == "missing_stage_counts":
        _write_decision_stack(
            ml_lab_root,
            include_sidecar_stage=True,
            include_denominator_counts=False,
        )
    elif mutation == "stage_absolute_report_ref":
        _write_decision_stack(
            ml_lab_root,
            include_sidecar_stage=True,
            stage_report_ref=str(tmp_path / "external_stage_report.json"),
        )
    elif mutation == "stage_mismatched_report_ref":
        _write_decision_stack(
            ml_lab_root,
            include_sidecar_stage=True,
            stage_report_ref="dev/ml_lab/reports/other_report.json",
        )
    elif mutation == "abstain_no_score_mismatch":
        _write_decision_stack(
            ml_lab_root,
            include_sidecar_stage=True,
            abstain_count=1,
            no_score_count=0,
        )
        _write_denominator_report(
            ml_lab_root,
            root=3,
            passed=1,
            failed=1,
            abstain_count=0,
            no_score_count=1,
            terminal_reason_counts={"scam_no_touch": 1},
        )

    result = validate_sidecar_package(request, ml_lab_root=ml_lab_root)

    assert result.passed is False
    assert expected_code in {blocker.code for blocker in result.blockers}


def _proving_package_request(
    tmp_path: Path,
    *,
    component_packageability: str = "packageable",
    feature_packageability: str = "packageable",
    feature_required_package_kind: str = "none",
    feature_sidecar_recipe_id: str | None = "proving_sidecar_v1",
    recipe_join_keys: tuple[str, ...] = ("pool_address", "split"),
    recipe_row_grain: str = "pool_address_split",
    temporal_score_split: bool = False,
) -> tuple[Path, SidecarPackageValidationRequest]:
    """Create the fixture A-D state scoring E plus semantic/stack evidence."""

    ml_lab_root = _ml_lab_root(tmp_path)
    recipe_path = _write_recipe_spec(
        ml_lab_root,
        row_grain=recipe_row_grain,
        join_keys=recipe_join_keys,
    )
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_ad_v1",
        export_id="A_D",
        rows=_rows(("A", "B", "C", "D"), split="train"),
    )
    score_rows = _rows(("E",), split="test")
    if temporal_score_split:
        score_rows[0]["split"] = "train"
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_e_v1",
        export_id="E",
        rows=score_rows,
    )
    if temporal_score_split:
        _write_temporal_split_proof_for_feature_bundle(
            ml_lab_root,
            dataset_id="pull_e_v1",
            export_id="E",
            split_id="pool_split_seed42_v1",
        )
    materialized = fit_transform_sidecar(
        _request(
            mode="fit-transform",
            recipe_path=recipe_path,
            state_id="proving_ad_v1",
            frame_id="proving_e_v1",
            fit_corpus=_ad_corpus(),
            score_corpus=_e_corpus(),
        ),
        ml_lab_root=ml_lab_root,
    )
    assert materialized.frame_manifest is not None
    _write_package_semantic_contract(
        ml_lab_root,
        component_packageability=component_packageability,
        feature_packageability=feature_packageability,
        feature_required_package_kind=feature_required_package_kind,
        feature_sidecar_recipe_id=feature_sidecar_recipe_id,
        include_gate=True,
    )
    _write_decision_stack(ml_lab_root, include_sidecar_stage=True)
    report_ref = _write_denominator_report(
        ml_lab_root,
        root=3,
        passed=1,
        failed=2,
        terminal_reason_counts={"scam_no_touch": 2},
    )
    return (
        ml_lab_root,
        _package_request_from_frame(
            materialized.frame_manifest,
            semantic_contract_refs=("proving_package_semantic_v1",),
            decision_stack_contract_ref="proving_stack_v1",
            denominator_report_ref=report_ref,
            required_package_kind="decision_stack",
        ),
    )


def _successor_f_package_request(
    tmp_path: Path,
) -> tuple[Path, SidecarPackageValidationRequest]:
    """Create A-D scoring E, approve E, then A-D+E scoring F."""

    ml_lab_root = _ml_lab_root(tmp_path)
    recipe_path = _write_recipe_spec(ml_lab_root)
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_ad_v1",
        export_id="A_D",
        rows=_rows(("A", "B", "C", "D"), split="train"),
    )
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_e_v1",
        export_id="E",
        rows=_rows(("E",), split="test"),
    )
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_ade_v1",
        export_id="A_D_E",
        rows=[
            *_rows(("A", "B", "C", "D"), split="train"),
            *_rows(("E",), split="train"),
        ],
    )
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_f_v1",
        export_id="F",
        rows=_rows(("F",), split="test"),
    )
    ad_result = fit_transform_sidecar(
        _request(
            mode="fit-transform",
            recipe_path=recipe_path,
            state_id="proving_ad_v1",
            frame_id="proving_e_v1",
            fit_corpus=_ad_corpus(),
            score_corpus=_e_corpus(),
        ),
        ml_lab_root=ml_lab_root,
    )
    assert ad_result.frame_manifest is not None
    mark_train_eligible(
        _request(
            mode="mark-train-eligible",
            score_corpus=_e_corpus(),
            approved_by="danielczar",
            approval_reason="Fixture E evaluation frozen.",
            approval_evidence_artifact_kind="sidecar_frame",
            approval_evidence_artifact_id="pull_e_v1:proving_e_v1",
            approval_evidence_artifact_fingerprint=(
                ad_result.frame_manifest.artifact_fingerprint
            ),
        ),
        ml_lab_root=ml_lab_root,
    )
    successor_result = fit_sidecar(
        _request(
            mode="fit",
            recipe_path=recipe_path,
            state_id="proving_ade_v1",
            fit_corpus=_corpus(
                corpus_id="pull_ade_fit_v1",
                dataset_id="pull_ade_v1",
                export_id="A_D_E",
                included_exports=("A", "B", "C", "D", "E"),
                excluded_exports=("F",),
                label_policy="fit_only_labels_allowed",
            ),
            refit_from_state_id="proving_ad_v1",
            train_eligibility_refs=(_eligibility_ref("pull_e_v1", "E"),),
        ),
        ml_lab_root=ml_lab_root,
    )
    f_result = transform_sidecar(
        _request(
            mode="transform",
            recipe_path=recipe_path,
            frame_id="proving_f_v1",
            score_corpus=_corpus(
                corpus_id="pull_f_score_v1",
                dataset_id="pull_f_v1",
                export_id="F",
                included_exports=("F",),
                label_policy="transform_targets_forbidden",
            ),
            source_state_manifest_path=successor_result.state_manifest_paths[0],
            materialization_mode="fresh_transform",
        ),
        ml_lab_root=ml_lab_root,
    )
    assert f_result.frame_manifest is not None
    _write_package_semantic_contract(ml_lab_root, include_gate=False)
    return (
        ml_lab_root,
        _package_request_from_frame(
            f_result.frame_manifest,
            semantic_contract_refs=("proving_package_semantic_v1",),
            decision_stack_contract_ref=None,
            denominator_report_ref=None,
        ),
    )


def _package_request_from_frame(
    frame_manifest: SidecarFrameManifest,
    *,
    semantic_contract_refs: tuple[str, ...],
    decision_stack_contract_ref: str | None,
    denominator_report_ref: str | None,
    required_package_kind: RequiredPackageKind = "scorer",
) -> SidecarPackageValidationRequest:
    """Build a package validation request for one materialized sidecar frame."""

    frame_key = sidecar_frame_artifact_id(
        frame_manifest.dataset_id,
        frame_manifest.sidecar_frame_id,
    )
    state_refs = (
        frame_manifest.source_sidecar_state_set_ref.state_refs
        if frame_manifest.source_sidecar_state_set_ref is not None
        else frame_manifest.source_sidecar_state_refs
    )
    return SidecarPackageValidationRequest(
        sidecar_package_id="proving_package_v1",
        required_sidecar_recipe_ids=(frame_manifest.sidecar_recipe_id,),
        required_sidecar_state_refs=state_refs,
        required_sidecar_frame_refs=(
            SidecarFrameRef(
                dataset_id=frame_manifest.dataset_id,
                sidecar_frame_id=frame_manifest.sidecar_frame_id,
                artifact_fingerprint=frame_manifest.artifact_fingerprint,
                manifest_path=(
                    f"dev/ml_lab/datasets/{frame_manifest.dataset_id}/sidecars/"
                    f"{frame_manifest.sidecar_frame_id}/manifest.json"
                ),
            ),
        ),
        expected_output_schemas={frame_key: frame_manifest.output_columns},
        required_package_kind=required_package_kind,
        semantic_contract_refs=semantic_contract_refs,
        decision_stack_contract_ref=decision_stack_contract_ref,
        denominator_accounting_report_ref=denominator_report_ref,
        expected_materialization_modes={
            frame_key: frame_manifest.materialization_mode,
        },
        validation_evidence_kind="seeded_holdout",
    )


def _write_temporal_split_proof_for_feature_bundle(
    ml_lab_root: Path,
    *,
    dataset_id: str,
    export_id: str,
    split_id: str,
) -> SplitManifest:
    """Rewrite a fixture score split as a self-consistent temporal proof."""

    manifest_path = split_manifest_path(
        dataset_id,
        split_id,
        ml_lab_root=ml_lab_root,
    )
    split_manifest = read_manifest(manifest_path)
    assert isinstance(split_manifest, SplitManifest)
    split_frame_path = split_data_path(dataset_id, split_id, ml_lab_root=ml_lab_root)
    split_frame = pd.read_parquet(split_frame_path)
    split_frame["split_id"] = split_id
    split_frame["dataset_id"] = dataset_id
    split_frame["export_id"] = export_id
    split_frame["group_key"] = "pool_address"
    split_frame["group_value"] = split_frame["pool_address"]
    split_frame["assignment_policy"] = "chronological_cut"
    split_frame["assignment_timestamp_utc"] = split_frame["split"].map(
        {
            "train": "2026-01-02T00:00:00Z",
            "test": "2026-01-06T00:00:00Z",
        }
    )
    write_parquet_dataframe(split_frame, split_frame_path)
    write_parquet_dataframe(
        pd.DataFrame(
            {
                "pool_address": split_frame["pool_address"],
                "created_time": split_frame["assignment_timestamp_utc"],
            }
        ),
        dataset_export_table_file_path(
            dataset_id,
            export_id,
            "raw",
            RAW_POOL_METADATA_TABLE,
            ml_lab_root=ml_lab_root,
        ),
    )
    write_parquet_dataframe(
        pd.DataFrame({"pool_address": split_frame["pool_address"]}),
        dataset_export_table_file_path(
            dataset_id,
            export_id,
            "raw",
            RAW_POOL_MEMBERSHIP_TABLE,
            ml_lab_root=ml_lab_root,
        ),
    )

    partition_counts = {
        "train": int((split_frame["split"] == "train").sum()),
        "test": int((split_frame["split"] == "test").sum()),
    }
    partition_time_ranges = {
        partition: SplitPartitionTimeRange(
            min_timestamp_utc=timestamp,
            max_timestamp_utc=timestamp,
            row_count=partition_counts[partition],
        )
        for partition, timestamp in {
            "train": "2026-01-02T00:00:00Z",
            "test": "2026-01-06T00:00:00Z",
        }.items()
    }
    temporal_manifest = split_manifest.model_copy(
        update={
            "assignment_policy": "chronological_cut",
            "validation_evidence_kind": "temporal_holdout",
            "deterministic_policy": "fixed_utc_chronological_cut",
            "seed": None,
            "partition_ratios": {},
            "partition_counts": partition_counts,
            "assignment_row_count": sum(partition_counts.values()),
            "assignment_payload_fingerprint": temporal_assignment_payload_fingerprint(
                split_frame,
                group_key="pool_address",
            ),
            "timestamp_source": SplitTimestampSourceManifest(
                source_kind="raw_table",
                table_name="pool_metadata",
                column="created_time",
                join_key="pool_address",
            ),
            "boundary_policy": SplitBoundaryPolicyManifest(
                mode="fixed_utc",
                boundaries=(
                    SplitBoundaryManifest(
                        partition="train",
                        end_exclusive_utc="2026-01-03T00:00:00Z",
                    ),
                    SplitBoundaryManifest(
                        partition="test",
                        end_exclusive_utc=None,
                    ),
                ),
            ),
            "timezone_normalization": "UTC",
            "null_timestamp_policy": "fail",
            "null_timestamp_count": 0,
            "malformed_timestamp_count": 0,
            "excluded_count": 0,
            "partition_time_ranges": partition_time_ranges,
            "target_free_assignment_audit": TargetFreeAssignmentAudit(
                passed=True,
                loaded_timestamp_sources=("raw.pool_metadata.created_time",),
                loaded_raw_sources=("raw.pool_membership", "raw.pool_metadata"),
                loaded_representation_sources=(),
                loaded_feature_sources=(),
                loaded_label_sources=(),
                loaded_target_sources=(),
                loaded_research_view_sources=(),
                assignment_completed_before_feature_build=True,
                assignment_completed_before_evaluation=True,
            ),
            "upstream_timestamp_artifacts": split_manifest.upstream_artifacts,
            "loaded_source_tables": ("raw.pool_membership", "raw.pool_metadata"),
            "artifact_fingerprint": "pending_temporal_split_fingerprint",
        }
    )
    temporal_manifest = temporal_manifest.model_copy(
        update={
            "artifact_fingerprint": temporal_split_artifact_fingerprint(
                temporal_manifest
            )
        }
    )
    write_manifest(temporal_manifest, manifest_path)
    return temporal_manifest


def _write_package_semantic_contract(
    ml_lab_root: Path,
    *,
    component_packageability: str = "packageable",
    component_decision_power: str = "ranker",
    component_learned_state_role: str = "heldout_safe_final_fit",
    component_score_materialization_mode: str = "heldout_safe_transform",
    feature_packageability: str = "packageable",
    feature_required_package_kind: str = "none",
    feature_sidecar_recipe_id: str | None = "proving_sidecar_v1",
    feature_scored_row_label_dependency: str = "none",
    feature_scored_row_future_dependency: str = "none",
    feature_time_class: str = "final_fit_prediction",
    feature_score_time_available: bool = True,
    feature_learned_state_role: str = "heldout_safe_final_fit",
    feature_score_materialization_mode: str = "heldout_safe_transform",
    include_gate: bool = False,
    include_sidecar: bool = True,
    sidecar_score_universe: str = "pull_e",
    feature_source_component_id: str = "proving_sidecar_component_v1",
) -> None:
    """Write a package-focused semantic contract fixture."""

    components: list[dict[str, object]] = []
    features: list[dict[str, object]] = []
    if include_gate:
        components.append(
            {
                "component_id": "hard_scam_gate_v1",
                "component_name": "Hard Scam Gate V1",
                "component_role": "gate",
                "funnel_position": "scam_filter",
                "decision_power": "neckbreaker",
                "fit_universe": "none",
                "score_universe": "pull_e",
                "learned_state_role": "none",
                "score_materialization_mode": "none",
                "output_kind": "flag",
                "promotion_status": "promotion_candidate",
                "packageability_check": {
                    "packageability": "packageable",
                    "required_package_kind": "none",
                    "reason": "Pure score-time hard gate.",
                    "blocking": False,
                },
            }
        )
        features.append(
            {
                "feature_name": "hard_scam_filter_output",
                "source_component_id": "hard_scam_gate_v1",
                "feature_role": "policy_flag",
                "feature_time_class": "ex_ante",
                "score_time_available": True,
                "fit_time_label_dependency": "none",
                "scored_row_label_dependency": "none",
                "scored_row_future_dependency": "none",
                "fold_safety": "not_applicable",
                "learned_state_role": "none",
                "score_materialization_mode": "none",
                "pull_e_packageability": "packageable",
                "live_packageability": "packageable",
                "required_package_kind": "none",
                "reason": "Fixture hard gate output.",
            }
        )
    if include_sidecar:
        components.append(
            {
                "component_id": "proving_sidecar_component_v1",
                "component_name": "Proving Sidecar Component V1",
                "component_role": "scorer",
                "funnel_position": "organic_quality",
                "decision_power": component_decision_power,
                "fit_universe": "pull_ad",
                "score_universe": sidecar_score_universe,
                "learned_state_role": component_learned_state_role,
                "score_materialization_mode": component_score_materialization_mode,
                "output_kind": "score",
                "promotion_status": "promotion_candidate",
                "packageability_check": {
                    "packageability": component_packageability,
                    "required_package_kind": (
                        "none"
                        if component_packageability == "packageable"
                        else (
                            "scorer"
                            if component_packageability
                            == "packageable_if_scorer_exists"
                            else "none"
                        )
                    ),
                    "reason": "Fixture sidecar scorer.",
                    "blocking": component_packageability != "packageable",
                },
                "sidecar_recipe_id": "proving_sidecar_v1",
            }
        )
        feature_payload: dict[str, object] = {
            "feature_name": "proving_score",
            "source_component_id": feature_source_component_id,
            "feature_role": "model_prediction",
            "feature_time_class": feature_time_class,
            "score_time_available": feature_score_time_available,
            "fit_time_label_dependency": "none",
            "scored_row_label_dependency": feature_scored_row_label_dependency,
            "scored_row_future_dependency": feature_scored_row_future_dependency,
            "fold_safety": "final_fit_only",
            "learned_state_role": feature_learned_state_role,
            "score_materialization_mode": feature_score_materialization_mode,
            "pull_e_packageability": feature_packageability,
            "live_packageability": feature_packageability,
            "required_package_kind": feature_required_package_kind,
            "reason": "P4 fixture packageable sidecar output.",
        }
        if feature_sidecar_recipe_id is not None:
            feature_payload["sidecar_recipe_id"] = feature_sidecar_recipe_id
        features.append(feature_payload)
    payload = {
        "schema_version": "v1",
        "semantic_contract_id": "proving_package_semantic_v1",
        "title": "Proving Package Semantic V1",
        "contract_name": "Proving Package Semantic V1",
        "status": "promotion_candidate",
        "components": components,
        "features": features,
    }
    _write_yaml(
        ml_lab_root
        / "specs"
        / "semantic_contracts"
        / "proving_package_semantic_v1.yaml",
        payload,
    )


def _write_external_semantic_contract(
    ml_lab_root: Path,
    *,
    include_sidecar_component: bool = False,
) -> None:
    """Write an extra loaded semantic contract outside the package refs."""

    components: list[dict[str, object]] = [
        {
            "component_id": "external_gate_v1",
            "component_name": "External Gate V1",
            "component_role": "gate",
            "funnel_position": "scam_filter",
            "decision_power": "neckbreaker",
            "fit_universe": "none",
            "score_universe": "pull_e",
            "learned_state_role": "none",
            "score_materialization_mode": "none",
            "output_kind": "flag",
            "promotion_status": "promotion_candidate",
            "packageability_check": {
                "packageability": "packageable",
                "required_package_kind": "none",
                "reason": "External fixture gate.",
                "blocking": False,
            },
        }
    ]
    if include_sidecar_component:
        components.append(
            {
                "component_id": "external_sidecar_component_v1",
                "component_name": "External Sidecar Component V1",
                "component_role": "scorer",
                "funnel_position": "organic_quality",
                "decision_power": "strong_gate",
                "fit_universe": "pull_ad",
                "score_universe": "temporal_holdout",
                "learned_state_role": "heldout_safe_final_fit",
                "score_materialization_mode": "heldout_safe_transform",
                "output_kind": "score",
                "promotion_status": "promotion_candidate",
                "packageability_check": {
                    "packageability": "forbidden",
                    "required_package_kind": "none",
                    "reason": "External component should not authorize package output.",
                    "blocking": True,
                },
                "sidecar_recipe_id": "proving_sidecar_v1",
            }
        )
    payload = {
        "schema_version": "v1",
        "semantic_contract_id": "external_semantic_v1",
        "title": "External Semantic V1",
        "contract_name": "External Semantic V1",
        "status": "promotion_candidate",
        "components": components,
        "features": [
            {
                "feature_name": "external_gate_output",
                "source_component_id": "external_gate_v1",
                "feature_role": "policy_flag",
                "feature_time_class": "ex_ante",
                "score_time_available": True,
                "fit_time_label_dependency": "none",
                "scored_row_label_dependency": "none",
                "scored_row_future_dependency": "none",
                "fold_safety": "not_applicable",
                "learned_state_role": "none",
                "score_materialization_mode": "none",
                "pull_e_packageability": "packageable",
                "live_packageability": "packageable",
                "required_package_kind": "none",
                "reason": "External fixture output.",
            }
        ],
    }
    _write_yaml(
        ml_lab_root / "specs" / "semantic_contracts" / "external_semantic_v1.yaml",
        payload,
    )


def _write_decision_stack(
    ml_lab_root: Path,
    *,
    component_id: str = "hard_scam_gate_v1",
    missing_terminal_reason: bool = False,
    include_sidecar_stage: bool = False,
    stage_report_ref: str = "dev/ml_lab/reports/proving_denominator_report.json",
    abstain_count: int = 0,
    no_score_count: int = 0,
    root_row_count_contract: str = "preserve_full_denominator",
    include_denominator_counts: bool = True,
    sidecar_route_column: str = "proving_score",
    sidecar_route_rhs: str | float = 0.0,
    declare_sidecar_output_io: bool = True,
    sidecar_route_as_string: bool = False,
    root_universe_ref: str = "pull_e_v1/full_denominator",
    root_row_count: int = 3,
    pass_count: int = 1,
    fail_count: int = 2,
) -> None:
    """Write a hard-gate stack contract fixture."""

    denominator_accounting: dict[str, object] = {
        "mode": "preserve_full_denominator",
        "denominator_accounting_report_ref": stage_report_ref,
    }
    if include_denominator_counts:
        denominator_accounting.update(
            {
                "root_row_count": root_row_count,
                "input_count": root_row_count,
                "pass_count": pass_count,
                "fail_count": fail_count - abstain_count - no_score_count,
                "abstain_count": abstain_count,
                "no_score_count": no_score_count,
            }
        )
    stage: dict[str, object] = {
        "stage_id": "hard_scam_gate",
        "component_id": component_id,
        "stage_kind": "hard_gate",
        "consumes_population": "root",
        "required_input_columns": ["hard_scam_filter_output"],
        "emitted_columns": ["hard_scam_filter_output", "hard_scam_terminal_reason"],
        "route_policy": {
            "pass_condition": {
                "kind": "column_value",
                "column": "hard_scam_filter_output",
                "operator": "=",
                "value": "pass",
            },
            "fail_condition": {
                "kind": "column_value",
                "column": "hard_scam_filter_output",
                "operator": "=",
                "value": "no_touch",
            },
            "pass_route": "pass_to_quality",
            "pass_route_outcome": "final_candidate_set",
            "fail_route": "terminal_no_touch",
            "default_route": "forbidden",
        },
        "denominator_accounting": denominator_accounting,
    }
    if not missing_terminal_reason:
        stage["terminal_reason_column"] = "hard_scam_terminal_reason"
    stages = [stage]
    if include_sidecar_stage:
        sidecar_pass_condition: dict[str, object] | str
        sidecar_fail_condition: dict[str, object] | str
        if sidecar_route_as_string:
            sidecar_pass_condition = f"{sidecar_route_column} >= {sidecar_route_rhs}"
            sidecar_fail_condition = f"{sidecar_route_column} < {sidecar_route_rhs}"
        else:
            sidecar_pass_condition = {
                "kind": "threshold",
                "column": sidecar_route_column,
                "operator": ">=",
                "value": sidecar_route_rhs,
            }
            sidecar_fail_condition = {
                "kind": "threshold",
                "column": sidecar_route_column,
                "operator": "<",
                "value": sidecar_route_rhs,
            }
        stages.append(
            {
                "stage_id": "proving_sidecar_score",
                "component_id": "proving_sidecar_component_v1",
                "stage_kind": "scorer",
                "consumes_population": "named_route",
                "consumes_route": "pass_to_quality",
                "required_input_columns": (
                    ["proving_score"] if declare_sidecar_output_io else []
                ),
                "emitted_columns": (
                    ["proving_score", "proving_score_terminal_reason"]
                    if declare_sidecar_output_io
                    else ["proving_score_terminal_reason"]
                ),
                "terminal_reason_column": "proving_score_terminal_reason",
                "route_policy": {
                    "pass_condition": sidecar_pass_condition,
                    "fail_condition": sidecar_fail_condition,
                    "pass_route": "pass_to_quality",
                    "pass_route_outcome": "final_candidate_set",
                    "fail_route": "terminal_abstain",
                    "default_route": "forbidden",
                },
                "denominator_accounting": denominator_accounting,
            }
        )
    payload = {
        "schema_version": "v1",
        "decision_stack_id": "proving_stack_v1",
        "title": "Proving Stack V1",
        "stack_name": "Proving Stack V1",
        "stack_status": "promotion_candidate",
        "root_universe_ref": root_universe_ref,
        "root_row_count_contract": root_row_count_contract,
        "root_input_columns": (
            [
                "pool_address",
                "hard_scam_filter_output",
                "proving_score",
            ]
            if include_sidecar_stage
            else ["pool_address", "hard_scam_filter_output"]
        ),
        "stack_output_kind": "filtered_population",
        "stages": stages,
        "final_outputs": {
            "selected_route": "pass_to_quality",
            "terminal_routes": (
                ["terminal_no_touch", "terminal_abstain"]
                if include_sidecar_stage
                else ["terminal_no_touch"]
            ),
            "required_reports": [
                "full_denominator_counts",
                "terminal_reason_counts",
            ],
            "output_columns": (
                [
                    "hard_scam_filter_output",
                    "hard_scam_terminal_reason",
                    "proving_score",
                ]
                if include_sidecar_stage and declare_sidecar_output_io
                else [
                    "hard_scam_filter_output",
                    "hard_scam_terminal_reason",
                ]
            ),
        },
    }
    _write_yaml(
        ml_lab_root / "specs" / "decision_stacks" / "proving_stack_v1.yaml",
        payload,
    )


def _write_denominator_report(
    ml_lab_root: Path,
    *,
    root: int,
    passed: int,
    failed: int,
    terminal_reason_counts: dict[str, int],
    abstain_count: int = 0,
    no_score_count: int = 0,
) -> str:
    """Write a fixture denominator accounting report and return its repo ref."""

    report_path = ml_lab_root / "reports" / "proving_denominator_report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(
            {
                "schema_version": "v1",
                "report_id": "proving_denominator_report_v1",
                "root_row_count": root,
                "input_count": root,
                "pass_count": passed,
                "fail_count": failed,
                "abstain_count": abstain_count,
                "no_score_count": no_score_count,
                "final_output_count": passed,
                "terminal_reason_counts": terminal_reason_counts,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return "dev/ml_lab/reports/proving_denominator_report.json"


def _frame_artifact_fingerprint_for_manifest(
    ml_lab_root: Path,
    manifest: SidecarFrameManifest,
    frame: pd.DataFrame,
) -> str:
    """Return the expected artifact fingerprint for one fixture sidecar frame."""

    recipe_path = (
        ml_lab_root / "specs" / "sidecar_recipes" / f"{manifest.sidecar_recipe_id}.yaml"
    )
    recipe_payload = yaml.safe_load(recipe_path.read_text(encoding="utf-8"))
    assert isinstance(recipe_payload, dict)
    recipe_spec = SidecarRecipeSpec.model_validate(recipe_payload)
    data_fingerprint = hashlib.sha256(
        frame.to_json(orient="records", double_precision=12).encode("utf-8")
    ).hexdigest()
    return semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=recipe_spec.normalized_payload(),
            upstream_artifact_fingerprints={
                f"{ref.artifact_kind}:{ref.artifact_id}": ref.artifact_fingerprint
                for ref in manifest.upstream_artifacts
            },
            execution_parameters={
                "artifact_kind": "sidecar_frame",
                "sidecar_frame_id": str(manifest.sidecar_frame_id),
                "materialization_mode": manifest.materialization_mode,
                "score_corpus_ref": manifest.score_corpus_ref.model_dump(
                    mode="json",
                    exclude_none=True,
                ),
                "row_count": int(len(frame)),
                "split_counts": manifest.split_counts,
                "data_fingerprint": data_fingerprint,
                "target_access_audit": manifest.target_access_audit.model_dump(
                    mode="json",
                    exclude_none=True,
                ),
            },
            producer_code_fingerprint=manifest.producer.producer_code_fingerprint,
        )
    )


def _write_yaml(path: Path, payload: Mapping[str, object]) -> None:
    """Write one YAML fixture."""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
