"""Tests for Phase 2 manifest contracts."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from dev.ml_lab.lib.artifacts import (
    canonical_manifest_path,
    is_artifact_manifest,
    read_manifest,
    write_manifest,
)
from dev.ml_lab.lib.manifests import (
    DecisionArtifactManifest,
    DerivedRepresentationManifest,
    LabelSourceManifest,
    LabelViewManifest,
    PredictionArtifactManifest,
    RunManifest,
    SidecarFrameManifest,
    SidecarPackageManifest,
    SidecarStateManifest,
    TargetMatrixManifest,
    TrainEligibilityManifest,
    sidecar_frame_artifact_id,
)
from tests.ml_lab.manifest_test_helpers import (
    dataset_export_manifest,
    label_source_manifest,
    label_view_manifest,
    prediction_artifact_manifest,
    sample_producer,
    target_matrix_manifest,
    upstream_ref,
)


def test_representation_manifest_requires_explicit_representation_lineage() -> None:
    """Derived representations should require aligned explicit export lineage."""

    with pytest.raises(ValidationError, match="source_export_id must match export_id"):
        DerivedRepresentationManifest(
            dataset_id="dataset_v1",
            export_id="export_v1",
            source_export_id="export_v2",
            representation_id="dense_grid_t15_v1",
            representation_kind="dense_grid",
            build_parameters={"cadence_seconds": 15},
            upstream_artifacts=(
                upstream_ref("dataset_export", "export_v1", "export_fp_v1"),
            ),
            artifact_fingerprint="representation_fp_v1",
            producer=sample_producer(),
        )


def test_label_view_manifest_rejects_stray_representation_id() -> None:
    """Representation lineage should not leak into manifest kinds that do not own it."""

    payload = label_view_manifest().model_dump(mode="json")
    payload["representation_id"] = "dense_grid_t15_v1"

    with pytest.raises(ValidationError):
        LabelViewManifest.model_validate(payload)


def test_target_matrix_manifest_requires_unique_output_columns() -> None:
    """Target matrices should reject duplicate declared output fields."""

    payload = target_matrix_manifest().model_dump(mode="json")
    payload["output_columns"] = [
        "r_realizable_60s_at_1min",
        "r_realizable_60s_at_1min",
    ]

    with pytest.raises(ValidationError, match="output_columns must be unique"):
        TargetMatrixManifest.model_validate(payload)


def test_target_matrix_manifest_rejects_impossible_null_count_contract() -> None:
    """Target matrices should reject impossible denominator metadata."""

    payload = target_matrix_manifest().model_dump(mode="json")
    payload["all_null_row_count"] = 11
    payload["all_null_reason_counts"] = {"missing_target_input_rows": 10}

    with pytest.raises(
        ValidationError,
        match="all_null_reason_counts must sum to all_null_row_count",
    ):
        TargetMatrixManifest.model_validate(payload)


def test_target_matrix_manifest_requires_membership_count_to_match_rows() -> None:
    """Target matrices should keep membership and written row counts aligned."""

    payload = target_matrix_manifest().model_dump(mode="json")
    payload["membership_pool_count"] = 2217

    with pytest.raises(
        ValidationError,
        match="membership_pool_count must match row_count",
    ):
        TargetMatrixManifest.model_validate(payload)


def test_target_matrix_manifest_requires_membership_count() -> None:
    """Target matrices should require explicit membership cardinality metadata."""

    payload = target_matrix_manifest().model_dump(mode="json")
    del payload["membership_pool_count"]

    with pytest.raises(ValidationError, match="membership_pool_count"):
        TargetMatrixManifest.model_validate(payload)


def test_target_matrix_manifest_requires_upstream_lineage() -> None:
    """Target matrices should require explicit upstream export lineage."""

    payload = target_matrix_manifest().model_dump(mode="json")
    payload["upstream_artifacts"] = []

    with pytest.raises(ValidationError, match="must declare upstream_artifacts"):
        TargetMatrixManifest.model_validate(payload)


def test_label_source_manifest_requires_column_mapping_for_outputs() -> None:
    """Imported label sources should bind normalized outputs to import semantics."""

    payload = label_source_manifest().model_dump(mode="json")
    payload["column_mapping"] = {}

    with pytest.raises(ValidationError, match="column_mapping must cover"):
        LabelSourceManifest.model_validate(payload)


def test_label_source_manifest_rejects_impossible_unmatched_count() -> None:
    """Imported label sources should keep unmatched-row provenance possible."""

    payload = label_source_manifest().model_dump(mode="json")
    payload["unmatched_row_count"] = 11

    with pytest.raises(
        ValidationError,
        match="unmatched_row_count must not exceed row_count",
    ):
        LabelSourceManifest.model_validate(payload)


def test_decision_manifest_requires_source_prediction_lineage() -> None:
    """Decision artifacts should require explicit source prediction lineage."""

    payload = {
        "schema_version": "v1",
        "artifact_kind": "decision",
        "dataset_id": "dataset_v1",
        "export_id": "export_v1",
        "decision_artifact_id": "decision_v1",
        "source_run_id": "run_v1",
        "stage_id": "buy_gate",
        "source_head_id": "buy_binary_t15_v1",
        "decision_policy_type": "threshold",
        "artifact_fingerprint": "decision_fp_v1",
        "producer": sample_producer().model_dump(mode="json"),
    }

    with pytest.raises(ValidationError, match="source_prediction_artifact_id"):
        DecisionArtifactManifest.model_validate(payload)


def test_run_manifest_requires_exactly_one_scope_identifier() -> None:
    """Run manifests should not mix pipeline and sweep identities."""

    with pytest.raises(ValidationError, match="exactly one of pipeline_id or sweep_id"):
        RunManifest(
            run_id="run_v1",
            dataset_id="dataset_v1",
            export_id="export_v1",
            artifact_fingerprint="run_fp_v1",
            producer=sample_producer(),
        )


def test_dataset_export_manifest_rejects_upstream_artifacts() -> None:
    """Dataset exports should remain the root of artifact-native lineage."""

    payload = dataset_export_manifest().model_dump(mode="json")
    payload["upstream_artifacts"] = [
        {
            "artifact_kind": "label_view",
            "artifact_id": "labels_v1",
            "artifact_fingerprint": "label_fp_v1",
        }
    ]

    with pytest.raises(ValidationError, match="must not declare upstream_artifacts"):
        type(dataset_export_manifest()).model_validate(payload)


def test_dataset_export_manifest_rejects_unknown_schema_version() -> None:
    """Manifests should reject schema versions outside the v1 contract."""

    payload = dataset_export_manifest().model_dump(mode="json")
    payload["schema_version"] = "v999"

    with pytest.raises(ValidationError, match="schema_version"):
        type(dataset_export_manifest()).model_validate(payload)


def test_prediction_manifest_rejects_relational_oof_fields_without_kind() -> None:
    """Relational OOF state payloads should require the unified kind marker."""

    payload = prediction_artifact_manifest().model_dump(mode="json")
    payload["oof_fold_relational_states"] = [
        {
            "fold_index": 0,
            "fit_population_label": "fold_0_fit",
            "fit_row_count": 10,
            "produced_partition_kind": "train_oof",
            "produced_split": "train",
            "relational_state_fingerprint": "rel_fp_v1",
            "transform_states": [],
        }
    ]

    with pytest.raises(ValidationError, match="relational_provenance_kind"):
        PredictionArtifactManifest.model_validate(payload)


def test_prediction_manifest_accepts_relational_oof_shape_when_declared() -> None:
    """Prediction manifests should accept the unified relational OOF scaffold."""

    manifest = PredictionArtifactManifest.model_validate(
        {
            **prediction_artifact_manifest().model_dump(mode="json"),
            "relational_contract": [
                {
                    "transform_id": "trader_kmeans_v1",
                    "method": "kmeans_centroid_features",
                    "input_columns": ["feature_a"],
                    "params": {"n_clusters": 2},
                    "output_columns": [
                        {
                            "name": "kmeans_nearest_distance",
                            "kind": "nearest_centroid_distance",
                        }
                    ],
                }
            ],
            "relational_state_fingerprint": "relational_fp_v1",
            "relational_provenance_kind": "oof_unified_v1",
            "relational_provenance": {"kind": "oof_unified_v1"},
            "oof_fold_relational_states": [
                {
                    "fold_index": 0,
                    "fit_population_label": "fold_0_fit",
                    "fit_row_count": 10,
                    "produced_partition_kind": "train_oof",
                    "produced_split": "train",
                    "relational_state_fingerprint": "fold_rel_fp_v1",
                    "transform_states": [],
                }
            ],
            "heldout_safe_relational_state": {
                "fit_population_label": "full_train_heldout_safe",
                "fit_row_count": 20,
                "produced_partition_kind": "heldout_safe",
                "produced_splits": ["validation", "test"],
                "relational_state_fingerprint": "heldout_rel_fp_v1",
                "transform_states": [],
            },
        }
    )

    assert manifest.relational_provenance_kind == "oof_unified_v1"


def test_sidecar_state_manifest_validates_ad_fit_state() -> None:
    """Sidecar states should carry the concrete fit corpus and state payload."""

    manifest = _sidecar_state_manifest()

    assert manifest.artifact_kind == "sidecar_state"
    assert manifest.fit_corpus_ref.included_exports == ("A", "B", "C", "D")
    assert manifest.state_generation == "ad_v1"


def test_sidecar_state_manifest_requires_upstream_lineage() -> None:
    """Sidecar states should not validate without artifact-native lineage."""

    payload = _sidecar_state_manifest().model_dump(mode="json")
    payload["upstream_artifacts"] = []

    with pytest.raises(ValidationError, match="must declare upstream_artifacts"):
        SidecarStateManifest.model_validate(payload)


def test_sidecar_state_manifest_requires_successor_train_eligibility() -> None:
    """Successor refits should require explicit train-eligibility export gates."""

    payload = _sidecar_state_manifest().model_dump(mode="json")
    payload["state_role"] = "successor_refit"
    payload["refit_from_state_id"] = "organic_quality_ad_v0"
    payload["fit_corpus_ref"]["export_id"] = "A_D_E"
    payload["fit_corpus_ref"]["included_exports"] = ["A", "B", "C", "D", "E"]
    payload["fit_corpus_ref"]["excluded_exports"] = ["F"]

    with pytest.raises(ValidationError, match="train eligibility exports"):
        SidecarStateManifest.model_validate(payload)


def test_sidecar_state_manifest_requires_successor_train_eligibility_lineage() -> None:
    """Successor refits should bind train-eligibility refs to upstream artifacts."""

    payload = _sidecar_state_manifest().model_dump(mode="json")
    payload["state_role"] = "successor_refit"
    payload["refit_from_state_id"] = "organic_quality_ad_v0"
    payload["fit_corpus_ref"]["export_id"] = "A_D_E"
    payload["fit_corpus_ref"]["included_exports"] = ["A", "B", "C", "D", "E"]
    payload["fit_corpus_ref"]["excluded_exports"] = ["F"]
    payload["fit_corpus_ref"]["required_train_eligibility_export_ids"] = ["E"]
    payload["fit_corpus_ref"]["required_train_eligibility_artifact_ids"] = [
        "pull_e_v1:E:train_eligibility"
    ]
    payload["fit_corpus_ref"]["train_eligibility_refs"] = [
        {
            "dataset_id": "pull_e_v1",
            "export_id": "E",
            "status": "train_eligible",
            "approved_by": "danielczar",
            "manifest_path": (
                "dev/ml_lab/datasets/pull_e_v1/exports/E/"
                "train_eligibility/manifest.json"
            ),
            "artifact_fingerprint": "train_eligibility_fp_v1",
        }
    ]

    with pytest.raises(ValidationError, match="upstream_artifacts must cover"):
        SidecarStateManifest.model_validate(payload)

    wrong_dataset_payload = {
        **payload,
        "fit_corpus_ref": {
            **payload["fit_corpus_ref"],
            "train_eligibility_refs": [
                {
                    **payload["fit_corpus_ref"]["train_eligibility_refs"][0],
                    "dataset_id": "wrong_dataset_v1",
                    "manifest_path": (
                        "dev/ml_lab/datasets/wrong_dataset_v1/exports/E/"
                        "train_eligibility/manifest.json"
                    ),
                }
            ],
        },
    }
    with pytest.raises(ValidationError, match="artifact IDs"):
        SidecarStateManifest.model_validate(wrong_dataset_payload)

    payload["upstream_artifacts"] = [
        *payload["upstream_artifacts"],
        {
            "artifact_kind": "train_eligibility",
            "artifact_id": "pull_e_v1:E:train_eligibility",
            "artifact_fingerprint": "train_eligibility_fp_v1",
        },
    ]
    payload["fit_corpus_ref"]["train_eligibility_refs"][0][
        "manifest_path"
    ] = "dev/ml_lab/datasets/wrong_dataset_v1/exports/E/train_eligibility/manifest.json"

    with pytest.raises(ValidationError, match="canonical path"):
        SidecarStateManifest.model_validate(payload)


def test_sidecar_frame_manifest_validates_e_scored_by_ad_state() -> None:
    """Sidecar frames should bind score corpus, source state, and target audit."""

    manifest = _sidecar_frame_manifest()

    assert manifest.artifact_kind == "sidecar_frame"
    assert manifest.artifact_id == sidecar_frame_artifact_id(
        "pull_e_v1",
        "organic_quality_e_scored_v1",
    )
    assert manifest.score_corpus_ref.export_id == "E"
    assert manifest.target_access_audit.passed is True


def test_sidecar_frame_manifest_requires_state_ref_lifecycle_evidence() -> None:
    """Heldout and fresh frames should carry auditable state lifecycle refs."""

    payload = _sidecar_frame_manifest().model_dump(mode="json")
    del payload["source_sidecar_state_refs"][0]["fit_corpus_ref"]

    with pytest.raises(ValidationError, match="lifecycle-complete"):
        SidecarFrameManifest.model_validate(payload)


def test_sidecar_frame_manifest_requires_upstream_state_alignment() -> None:
    """Frame lineage should cover the declared source sidecar states."""

    payload = _sidecar_frame_manifest().model_dump(mode="json")
    payload["upstream_artifacts"][0]["artifact_id"] = "other_state_v1"

    with pytest.raises(ValidationError, match="upstream_artifacts must cover"):
        SidecarFrameManifest.model_validate(payload)


def test_train_oof_frame_manifest_requires_split_role_routing() -> None:
    """OOF frames should expose which split uses fold-local vs heldout-safe states."""

    manifest_payload = _train_oof_sidecar_frame_manifest().model_dump(mode="json")
    manifest_payload["state_role_by_split"] = {}

    with pytest.raises(ValidationError, match="state_role_by_split"):
        SidecarFrameManifest.model_validate(manifest_payload)


def test_train_oof_frame_manifest_requires_split_safety_maps() -> None:
    """OOF frames should not omit split counts or partition safety."""

    manifest_payload = _train_oof_sidecar_frame_manifest().model_dump(mode="json")
    manifest_payload["split_counts"] = {}
    manifest_payload["partition_safety_by_split"] = {}

    with pytest.raises(ValidationError, match="split_counts"):
        SidecarFrameManifest.model_validate(manifest_payload)


def test_train_oof_frame_manifest_requires_state_ref_lifecycle_evidence() -> None:
    """OOF state-set refs should carry auditable fit and score lifecycle evidence."""

    manifest_payload = _train_oof_sidecar_frame_manifest().model_dump(mode="json")
    del manifest_payload["source_sidecar_state_set_ref"]["state_refs"][0][
        "artifact_fingerprint"
    ]

    with pytest.raises(ValidationError, match="lifecycle-complete"):
        SidecarFrameManifest.model_validate(manifest_payload)


def test_train_oof_frame_manifest_rejects_swapped_split_roles() -> None:
    """Train OOF split roles should match the declared partition safety."""

    manifest_payload = _train_oof_sidecar_frame_manifest().model_dump(mode="json")
    manifest_payload["state_role_by_split"] = {
        "train": "heldout_safe_final_fit",
        "validation": "fold_local_oof",
    }

    with pytest.raises(ValidationError, match="partition_safety_by_split"):
        SidecarFrameManifest.model_validate(manifest_payload)


def test_sidecar_frame_manifest_rejects_fresh_frame_from_oof_state() -> None:
    """Fresh sidecar frames should not be sourced from fold-local OOF states."""

    payload = _sidecar_frame_manifest().model_dump(mode="json")
    payload["source_sidecar_state_refs"][0]["state_role"] = "fold_local_oof"

    with pytest.raises(ValidationError, match="heldout-safe"):
        SidecarFrameManifest.model_validate(payload)


def test_sidecar_package_manifest_represents_passed_and_blocked_states() -> None:
    """Sidecar packages should record package status without implying P4 checks."""

    passed = _sidecar_package_manifest(package_validation_status="passed")
    blocked_payload = _sidecar_package_manifest(
        package_validation_status="blocked",
        validation_reason="denominator accounting report missing",
    ).model_dump(mode="json")

    assert passed.package_validation_status == "passed"
    assert SidecarPackageManifest.model_validate(blocked_payload).required_package_kind
    blocked_payload["validation_reason"] = None
    with pytest.raises(ValidationError, match="blocked sidecar packages"):
        SidecarPackageManifest.model_validate(blocked_payload)


def test_sidecar_package_manifest_requires_dataset_scoped_frame_refs() -> None:
    """Package manifests should not lose the dataset scope of sidecar frames."""

    manifest = _sidecar_package_manifest(package_validation_status="passed")
    frame_ref = manifest.required_sidecar_frame_refs[0]

    assert frame_ref.dataset_id == "pull_e_v1"
    assert frame_ref.sidecar_frame_id == "organic_quality_e_scored_v1"


def test_sidecar_package_manifest_validates_dataset_scoped_frame_ref_keys() -> None:
    """Package frame schemas should use the dataset-scoped frame identity."""

    payload = _sidecar_package_manifest(
        package_validation_status="passed",
    ).model_dump(mode="json")
    payload["required_sidecar_frame_refs"][0]["dataset_id"] = "wrong_dataset_v1"

    with pytest.raises(ValidationError, match="required_sidecar_frame_refs"):
        SidecarPackageManifest.model_validate(payload)


def test_sidecar_package_manifest_validates_frame_manifest_path() -> None:
    """Frame ref manifest paths should match their dataset-scoped identity."""

    payload = _sidecar_package_manifest(
        package_validation_status="passed",
    ).model_dump(mode="json")
    payload["required_sidecar_frame_refs"][0]["manifest_path"] = (
        "dev/ml_lab/datasets/wrong_dataset_v1/sidecars/"
        "organic_quality_e_scored_v1/manifest.json"
    )

    with pytest.raises(ValidationError, match="canonical dataset-scoped paths"):
        SidecarPackageManifest.model_validate(payload)


def test_sidecar_package_manifest_requires_member_fingerprints() -> None:
    """Package member refs should bind to exact state and frame artifacts."""

    payload = _sidecar_package_manifest(
        package_validation_status="passed",
    ).model_dump(mode="json")
    del payload["required_sidecar_state_refs"][0]["artifact_fingerprint"]

    with pytest.raises(ValidationError, match="artifact_fingerprint"):
        SidecarPackageManifest.model_validate(payload)

    payload = _sidecar_package_manifest(
        package_validation_status="passed",
    ).model_dump(mode="json")
    del payload["required_sidecar_frame_refs"][0]["artifact_fingerprint"]

    with pytest.raises(ValidationError, match="artifact_fingerprint"):
        SidecarPackageManifest.model_validate(payload)


def test_sidecar_package_manifest_requires_upstream_membership_alignment() -> None:
    """Package lineage should cover the declared sidecar states and frames."""

    payload = _sidecar_package_manifest(
        package_validation_status="passed",
    ).model_dump(mode="json")
    for upstream_artifact in payload["upstream_artifacts"]:
        if upstream_artifact["artifact_kind"] == "sidecar_frame":
            upstream_artifact["artifact_id"] = "other_frame_v1"

    with pytest.raises(ValidationError, match="upstream_artifacts must cover"):
        SidecarPackageManifest.model_validate(payload)


def test_sidecar_package_manifest_rejects_extra_output_schema_entries() -> None:
    """Expected schemas should describe exactly the declared sidecar frames."""

    payload = _sidecar_package_manifest(
        package_validation_status="passed",
    ).model_dump(mode="json")
    payload["expected_output_schemas"]["other_frame_v1"] = [
        {"name": "other_score", "kind": "score"}
    ]

    with pytest.raises(ValidationError, match="undeclared sidecar frames"):
        SidecarPackageManifest.model_validate(payload)


def test_train_eligibility_manifest_requires_daniel_approval() -> None:
    """Train eligibility markers should be explicit export-scoped approvals."""

    manifest = _train_eligibility_manifest()

    assert manifest.status == "train_eligible"
    assert manifest.approved_by == "danielczar"

    payload = manifest.model_dump(mode="json")
    payload["approved_by"] = "other_user"
    with pytest.raises(ValidationError, match="approved_by"):
        TrainEligibilityManifest.model_validate(payload)


def test_train_eligibility_manifest_requires_matching_lineage() -> None:
    """Approval basis and artifact-native lineage should not drift."""

    payload = _train_eligibility_manifest().model_dump(mode="json")
    payload["upstream_artifacts"] = []

    with pytest.raises(ValidationError, match="must declare upstream_artifacts"):
        TrainEligibilityManifest.model_validate(payload)

    payload = _train_eligibility_manifest().model_dump(mode="json")
    payload["upstream_artifacts"][0]["artifact_id"] = "other_package_v1"

    with pytest.raises(ValidationError, match="eligible_after_artifact_refs"):
        TrainEligibilityManifest.model_validate(payload)


def test_sidecar_manifests_round_trip_and_route_canonically(tmp_path: Path) -> None:
    """Every P1 manifest kind should read/write and route to its V1 path."""

    ml_lab_root = tmp_path / "repo" / "dev" / "ml_lab"
    manifests = (
        _sidecar_state_manifest(),
        _sidecar_frame_manifest(),
        _sidecar_package_manifest(package_validation_status="passed"),
        _train_eligibility_manifest(),
    )

    for manifest in manifests:
        path = canonical_manifest_path(manifest, ml_lab_root=ml_lab_root)
        write_manifest(manifest, path)
        loaded_manifest = read_manifest(path)

        assert loaded_manifest == manifest
        assert is_artifact_manifest(loaded_manifest)
        assert canonical_manifest_path(loaded_manifest, ml_lab_root=ml_lab_root) == path


def _sidecar_state_manifest() -> SidecarStateManifest:
    """Return a canonical sidecar-state manifest fixture."""

    return SidecarStateManifest(
        sidecar_state_id="organic_quality_ad_v1",
        sidecar_recipe_id="organic_quality_reference_v1",
        fit_corpus_ref=_sidecar_corpus(
            corpus_id="pull_ad_fit_v1",
            dataset_id="pull_ad_v1",
            export_id="A_D",
            included_exports=("A", "B", "C", "D"),
            excluded_exports=("E",),
            label_availability_policy="fit_only_labels_allowed",
        ),
        target_dependency="fit_only",
        state_role="heldout_safe_final_fit",
        knowledge_cutoff="before_pull_e_evaluation",
        state_generation="ad_v1",
        state_payload_path=(
            "dev/ml_lab/artifacts/sidecar_states/organic_quality_ad_v1/data/state.joblib"
        ),
        state_payload_fingerprint="state_payload_fp_v1",
        fit_label_view_id="labels_v1",
        fit_label_fields=("organic_label",),
        fit_partition_names=("train",),
        fit_row_count=1200,
        upstream_artifacts=(
            upstream_ref("feature_frame", "features_v1", "feature_fp_v1"),
        ),
        artifact_fingerprint="sidecar_state_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_sidecar_state",
    )


def _sidecar_frame_manifest() -> SidecarFrameManifest:
    """Return a canonical sidecar-frame manifest fixture."""

    fit_corpus = _sidecar_corpus(
        corpus_id="pull_ad_fit_v1",
        dataset_id="pull_ad_v1",
        export_id="A_D",
        included_exports=("A", "B", "C", "D"),
        excluded_exports=("E",),
        label_availability_policy="fit_only_labels_allowed",
    )
    score_corpus = _sidecar_corpus(
        corpus_id="pull_e_score_v1",
        dataset_id="pull_e_v1",
        export_id="E",
        included_exports=("E",),
        label_availability_policy="transform_targets_forbidden",
    )

    return SidecarFrameManifest(
        dataset_id="pull_e_v1",
        export_id="E",
        sidecar_frame_id="organic_quality_e_scored_v1",
        sidecar_recipe_id="organic_quality_reference_v1",
        score_corpus_ref=score_corpus,
        source_sidecar_state_refs=(
            {
                "sidecar_state_id": "organic_quality_ad_v1",
                "sidecar_recipe_id": "organic_quality_reference_v1",
                "state_role": "heldout_safe_final_fit",
                "fit_corpus_ref": fit_corpus,
                "score_corpus_ref": score_corpus,
                "materialization_mode": "heldout_safe_transform",
                "state_generation": "ad_v1",
                "artifact_fingerprint": "sidecar_state_fp_v1",
            },
        ),
        materialization_mode="heldout_safe_transform",
        output_columns=({"name": "organic_quality_score", "kind": "score"},),
        row_grain="pool_address_split",
        join_keys=("pool_address", "split"),
        row_count=20,
        split_counts={"test": 20},
        duplicate_key_count=0,
        partition_safety_by_split={"test": "heldout_safe"},
        state_role_by_split={"test": "heldout_safe_final_fit"},
        target_access_audit={
            "forbidden_transform_columns": ("r_realizable",),
            "loaded_feature_sources": ("features.parquet",),
            "loaded_label_sources": (),
            "loaded_target_sources": (),
            "evaluation_deferred_until_after_freeze": True,
            "passed": True,
        },
        upstream_artifacts=(
            upstream_ref(
                "sidecar_state", "organic_quality_ad_v1", "sidecar_state_fp_v1"
            ),
        ),
        artifact_fingerprint="sidecar_frame_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_sidecar_frame",
    )


def _train_oof_sidecar_frame_manifest() -> SidecarFrameManifest:
    """Return a canonical train-OOF sidecar-frame manifest fixture."""

    train_corpus = _sidecar_corpus(
        corpus_id="pull_ad_train_fit_v1",
        dataset_id="pull_ad_v1",
        export_id="A_D_train",
        included_exports=("A_D_train",),
        label_availability_policy="fit_only_labels_allowed",
    )
    validation_corpus = _sidecar_corpus(
        corpus_id="pull_ad_validation_score_v1",
        dataset_id="pull_ad_v1",
        export_id="A_D_validation",
        included_exports=("A_D_validation",),
        label_availability_policy="transform_targets_forbidden",
    )
    state_set = {
        "state_set_id": "organic_quality_oof_state_set_v1",
        "sidecar_recipe_id": "organic_quality_reference_v1",
        "state_refs": [
            {
                "sidecar_state_id": "organic_quality_fold_0_v1",
                "sidecar_recipe_id": "organic_quality_reference_v1",
                "state_role": "fold_local_oof",
                "fit_corpus_ref": train_corpus,
                "score_corpus_ref": train_corpus,
                "materialization_mode": "train_oof",
                "state_generation": "ad_fold_0_v1",
                "artifact_fingerprint": "fold_state_fp_v1",
            },
            {
                "sidecar_state_id": "organic_quality_ad_final_v1",
                "sidecar_recipe_id": "organic_quality_reference_v1",
                "state_role": "heldout_safe_final_fit",
                "fit_corpus_ref": train_corpus,
                "score_corpus_ref": validation_corpus,
                "materialization_mode": "heldout_safe_transform",
                "state_generation": "ad_final_v1",
                "artifact_fingerprint": "final_state_fp_v1",
            },
        ],
    }
    return SidecarFrameManifest(
        dataset_id="pull_ad_v1",
        export_id="A_D_validation",
        sidecar_frame_id="organic_quality_train_oof_v1",
        sidecar_recipe_id="organic_quality_reference_v1",
        score_corpus_ref=validation_corpus,
        source_sidecar_state_set_ref=state_set,
        materialization_mode="train_oof",
        output_columns=({"name": "organic_quality_score", "kind": "score"},),
        row_grain="pool_address_split",
        join_keys=("pool_address", "split"),
        row_count=30,
        split_counts={"train": 20, "validation": 10},
        duplicate_key_count=0,
        partition_safety_by_split={
            "train": "fold_local_oof",
            "validation": "heldout_safe",
        },
        state_role_by_split={
            "train": "fold_local_oof",
            "validation": "heldout_safe_final_fit",
        },
        target_access_audit={
            "forbidden_transform_columns": ("r_realizable",),
            "loaded_feature_sources": ("features.parquet",),
            "loaded_label_sources": (),
            "loaded_target_sources": (),
            "evaluation_deferred_until_after_freeze": True,
            "passed": True,
        },
        upstream_artifacts=(
            upstream_ref(
                "sidecar_state", "organic_quality_fold_0_v1", "fold_state_fp_v1"
            ),
            upstream_ref(
                "sidecar_state", "organic_quality_ad_final_v1", "final_state_fp_v1"
            ),
        ),
        artifact_fingerprint="sidecar_frame_oof_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_sidecar_oof_frame",
    )


def _sidecar_package_manifest(
    *,
    package_validation_status: str,
    validation_reason: str | None = None,
) -> SidecarPackageManifest:
    """Return a canonical sidecar-package manifest fixture."""

    frame_manifest = _sidecar_frame_manifest()
    state_ref = frame_manifest.source_sidecar_state_refs[0]
    return SidecarPackageManifest(
        sidecar_package_id="organic_quality_package_v1",
        required_sidecar_recipe_ids=("organic_quality_reference_v1",),
        required_sidecar_state_refs=(state_ref,),
        required_sidecar_frame_refs=(
            {
                "dataset_id": frame_manifest.dataset_id,
                "sidecar_frame_id": frame_manifest.sidecar_frame_id,
                "artifact_fingerprint": frame_manifest.artifact_fingerprint,
                "manifest_path": (
                    "dev/ml_lab/datasets/pull_e_v1/sidecars/"
                    "organic_quality_e_scored_v1/manifest.json"
                ),
            },
        ),
        expected_output_schemas={
            "pull_e_v1:organic_quality_e_scored_v1": (
                {"name": "organic_quality_score", "kind": "score"},
            )
        },
        expected_materialization_modes={
            "pull_e_v1:organic_quality_e_scored_v1": "heldout_safe_transform",
        },
        package_validation_status=package_validation_status,
        required_package_kind="scorer",
        validation_reason=validation_reason,
        denominator_accounting_report_ref=None,
        semantic_contract_refs=("organic_quality_semantic_v1",),
        upstream_artifacts=(
            upstream_ref(
                "sidecar_state",
                "organic_quality_ad_v1",
                "sidecar_state_fp_v1",
            ),
            upstream_ref(
                "sidecar_frame",
                "pull_e_v1:organic_quality_e_scored_v1",
                "sidecar_frame_fp_v1",
            ),
            upstream_ref(
                "semantic_contract",
                "organic_quality_semantic_v1",
                "semantic_contract_fp_v1",
            ),
        ),
        artifact_fingerprint="sidecar_package_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_sidecar_package",
    )


def _train_eligibility_manifest() -> TrainEligibilityManifest:
    """Return a canonical train-eligibility manifest fixture."""

    return TrainEligibilityManifest(
        dataset_id="pull_e_v1",
        export_id="E",
        approved_by="danielczar",
        approved_at_utc="2026-05-07T12:00:00Z",
        eligible_after_artifact_refs=(
            upstream_ref(
                "sidecar_package",
                "organic_quality_package_v1",
                "sidecar_package_fp_v1",
            ),
        ),
        reason="Pull E evaluation frozen; approved for successor training corpus.",
        upstream_artifacts=(
            upstream_ref(
                "sidecar_package",
                "organic_quality_package_v1",
                "sidecar_package_fp_v1",
            ),
        ),
        artifact_fingerprint="train_eligibility_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_train_eligibility",
    )


def _sidecar_corpus(
    *,
    corpus_id: str,
    dataset_id: str,
    export_id: str,
    included_exports: tuple[str, ...],
    excluded_exports: tuple[str, ...] = (),
    label_availability_policy: str,
) -> dict[str, object]:
    """Return one sidecar corpus-ref payload for manifest fixtures."""

    return {
        "corpus_id": corpus_id,
        "dataset_id": dataset_id,
        "export_id": export_id,
        "source_feature_frame_id": "behavior_trajectory_t15_v1",
        "split_id": "pool_split_seed42_v1",
        "included_exports": included_exports,
        "excluded_exports": excluded_exports,
        "label_availability_policy": label_availability_policy,
    }
