"""Tests for P2 sidecar materialization and target-blind audit behavior."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
import yaml  # type: ignore[import-untyped]

from dev.ml_lab.lib.artifacts import write_manifest
from dev.ml_lab.lib.bootstrap_common import write_parquet_dataframe
from dev.ml_lab.lib.manifests import (
    DatasetExportManifest,
    FeatureFrameManifest,
    LabelViewManifest,
    SplitManifest,
)
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    dataset_export_manifest_path,
    feature_frame_data_path,
    feature_frame_manifest_path,
    label_view_data_path,
    label_view_manifest_path,
    sidecar_frame_data_path,
    sidecar_frame_manifest_path,
    sidecar_state_manifest_path,
    sidecar_state_payload_path,
    split_data_path,
    split_manifest_path,
)
from dev.ml_lab.lib.sidecars.materialization import (
    SidecarCorpusMaterializationRequest,
    SidecarMaterializationError,
    SidecarMaterializationRequest,
    TrainEligibilityMaterializationRef,
    fit_sidecar,
    fit_transform_sidecar,
    mark_train_eligible,
    oof_transform_sidecar,
    transform_sidecar,
)
from tests.ml_lab.manifest_test_helpers import sample_producer, upstream_ref


def test_fit_transform_writes_state_frame_and_target_blind_audit(
    tmp_path: Path,
) -> None:
    """A-D state scoring E should write canonical artifacts without target reads."""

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

    result = fit_transform_sidecar(
        _request(
            mode="fit-transform",
            recipe_path=recipe_path,
            state_id="proving_ad_v1",
            frame_id="proving_e_v1",
            fit_corpus=_corpus(
                corpus_id="pull_ad_fit_v1",
                dataset_id="pull_ad_v1",
                export_id="A_D",
                included_exports=("A", "B", "C", "D"),
                excluded_exports=("E",),
                label_policy="fit_only_labels_allowed",
            ),
            score_corpus=_corpus(
                corpus_id="pull_e_score_v1",
                dataset_id="pull_e_v1",
                export_id="E",
                included_exports=("E",),
                label_policy="transform_targets_forbidden",
            ),
        ),
        ml_lab_root=ml_lab_root,
    )

    state_manifest = result.state_manifests[0]
    frame_manifest = result.frame_manifest
    assert frame_manifest is not None
    assert sidecar_state_manifest_path(
        "proving_ad_v1",
        ml_lab_root=ml_lab_root,
    ).exists()
    assert sidecar_frame_manifest_path(
        "pull_e_v1",
        "proving_e_v1",
        ml_lab_root=ml_lab_root,
    ).exists()
    assert sidecar_frame_data_path(
        "pull_e_v1",
        "proving_e_v1",
        ml_lab_root=ml_lab_root,
    ).exists()
    assert state_manifest.state_payload_fingerprint
    state_upstream_kinds = {
        upstream.artifact_kind for upstream in state_manifest.upstream_artifacts
    }
    frame_upstream_kinds = {
        upstream.artifact_kind for upstream in frame_manifest.upstream_artifacts
    }
    assert {"dataset_export", "feature_frame", "split"} <= state_upstream_kinds
    assert {"dataset_export", "feature_frame", "split", "sidecar_state"} <= (
        frame_upstream_kinds
    )
    assert frame_manifest.target_access_audit.passed is True
    assert frame_manifest.target_access_audit.loaded_label_sources == ()
    assert frame_manifest.target_access_audit.loaded_target_sources == ()

    sidecar_frame = pd.read_parquet(
        sidecar_frame_data_path(
            "pull_e_v1",
            "proving_e_v1",
            ml_lab_root=ml_lab_root,
        )
    )
    assert "target_signal" not in sidecar_frame.columns
    assert set(sidecar_frame.columns) == {"pool_address", "split", "proving_score"}


def test_duplicate_score_join_keys_fail_before_frame_manifest_write(
    tmp_path: Path,
) -> None:
    """Duplicate score row-grain keys should stop before a frame manifest exists."""

    ml_lab_root = _ml_lab_root(tmp_path)
    recipe_path = _write_recipe_spec(ml_lab_root)
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_ad_v1",
        export_id="A_D",
        rows=_rows(("A", "B"), split="train"),
    )
    duplicate_rows = _rows(("E",), split="test")
    duplicate_rows.append(dict(duplicate_rows[0]))
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_e_v1",
        export_id="E",
        rows=duplicate_rows,
    )

    with pytest.raises(SidecarMaterializationError, match="duplicate join keys"):
        fit_transform_sidecar(
            _request(
                mode="fit-transform",
                recipe_path=recipe_path,
                state_id="proving_ad_v1",
                frame_id="bad_duplicate_keys_v1",
                fit_corpus=_ad_corpus(),
                score_corpus=_corpus(
                    corpus_id="pull_e_score_v1",
                    dataset_id="pull_e_v1",
                    export_id="E",
                    included_exports=("E",),
                    label_policy="transform_targets_forbidden",
                    split_id=None,
                ),
            ),
            ml_lab_root=ml_lab_root,
        )

    assert not sidecar_frame_manifest_path(
        "pull_e_v1",
        "bad_duplicate_keys_v1",
        ml_lab_root=ml_lab_root,
    ).exists()


@pytest.mark.parametrize(
    ("transform_function", "message"),
    [
        ("transform_missing_declared_output", "missing declared columns"),
        ("transform_with_extra_output", "undeclared columns"),
        ("transform_with_row_drift", "row set does not match"),
    ],
)
def test_bad_recipe_outputs_fail_before_frame_manifest_write(
    tmp_path: Path,
    transform_function: str,
    message: str,
) -> None:
    """Missing outputs, extra outputs, and row drift should fail pre-manifest."""

    ml_lab_root = _ml_lab_root(tmp_path)
    recipe_path = _write_recipe_spec(
        ml_lab_root,
        transform_function=transform_function,
    )
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_ad_v1",
        export_id="A_D",
        rows=_rows(("A", "B"), split="train"),
    )
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_e_v1",
        export_id="E",
        rows=_rows(("E",), split="test"),
    )

    with pytest.raises(SidecarMaterializationError, match=message):
        fit_transform_sidecar(
            _request(
                mode="fit-transform",
                recipe_path=recipe_path,
                state_id="proving_ad_v1",
                frame_id="bad_output_v1",
                fit_corpus=_ad_corpus(),
                score_corpus=_e_corpus(),
            ),
            ml_lab_root=ml_lab_root,
        )

    assert not sidecar_frame_manifest_path(
        "pull_e_v1",
        "bad_output_v1",
        ml_lab_root=ml_lab_root,
    ).exists()


@pytest.mark.parametrize("state_role", ["fold_local_oof", "diagnostic_state"])
def test_transform_only_rejects_non_heldout_safe_states(
    tmp_path: Path,
    state_role: str,
) -> None:
    """Heldout/fresh transform-only should reject OOF and diagnostic states."""

    ml_lab_root = _ml_lab_root(tmp_path)
    recipe_path = _write_recipe_spec(ml_lab_root)
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_ad_v1",
        export_id="A_D",
        rows=_rows(("A", "B"), split="train"),
    )
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_f_v1",
        export_id="F",
        rows=_rows(("F",), split="test"),
    )
    fit_result = fit_sidecar(
        _request(
            mode="fit",
            recipe_path=recipe_path,
            state_id=f"{state_role}_state_v1",
            fit_corpus=_ad_corpus(),
            materialization_mode="diagnostic_transform",
        ),
        ml_lab_root=ml_lab_root,
        state_role=state_role,  # type: ignore[arg-type]
    )

    with pytest.raises(SidecarMaterializationError, match="heldout/fresh"):
        transform_sidecar(
            _request(
                mode="transform",
                recipe_path=recipe_path,
                frame_id="bad_transform_v1",
                score_corpus=_corpus(
                    corpus_id="pull_f_score_v1",
                    dataset_id="pull_f_v1",
                    export_id="F",
                    included_exports=("F",),
                    label_policy="transform_targets_forbidden",
                ),
                source_state_manifest_path=fit_result.state_manifest_paths[0],
                materialization_mode="fresh_transform",
            ),
            ml_lab_root=ml_lab_root,
        )


def test_score_frame_requests_reject_refit_state_materialization_mode(
    tmp_path: Path,
) -> None:
    """refit_state is a state lifecycle marker, not a score-frame mode."""

    ml_lab_root = _ml_lab_root(tmp_path)
    recipe_path = _write_recipe_spec(ml_lab_root)

    with pytest.raises(ValueError, match="refit_state"):
        _request(
            mode="fit-transform",
            recipe_path=recipe_path,
            state_id="bad_refit_state_v1",
            frame_id="bad_refit_state_frame_v1",
            fit_corpus=_ad_corpus(),
            score_corpus=_e_corpus(),
            materialization_mode="refit_state",
        )


def test_oof_transform_writes_state_set_and_split_safety_maps(
    tmp_path: Path,
) -> None:
    """OOF mode should record fold-local and heldout-safe state refs."""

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

    frame_manifest = result.frame_manifest
    assert frame_manifest is not None
    assert frame_manifest.source_sidecar_state_set_ref is not None
    state_roles = {
        ref.state_role for ref in frame_manifest.source_sidecar_state_set_ref.state_refs
    }
    assert "fold_local_oof" in state_roles
    assert "heldout_safe_final_fit" in state_roles
    assert frame_manifest.partition_safety_by_split["train"] == "fold_local_oof"
    assert frame_manifest.state_role_by_split["validation"] == "heldout_safe_final_fit"


def test_oof_transform_uses_scoring_splits_when_split_not_output(
    tmp_path: Path,
) -> None:
    """OOF split safety should not require sidecar outputs to include split."""

    ml_lab_root = _ml_lab_root(tmp_path)
    recipe_path = _write_recipe_spec(
        ml_lab_root,
        row_grain="pool_address",
        join_keys=("pool_address",),
    )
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
            state_id="proving_oof_pool_v1",
            frame_id="proving_oof_pool_frame_v1",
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

    frame_manifest = result.frame_manifest
    assert frame_manifest is not None
    assert frame_manifest.split_counts == {"test": 2, "train": 8, "validation": 2}
    assert frame_manifest.partition_safety_by_split["train"] == "fold_local_oof"
    sidecar_frame = pd.read_parquet(
        sidecar_frame_data_path(
            "pull_ad_v1",
            "proving_oof_pool_frame_v1",
            ml_lab_root=ml_lab_root,
        )
    )
    assert "split" not in sidecar_frame.columns


def test_oof_transform_rejects_fit_score_train_row_mismatch_pre_write(
    tmp_path: Path,
) -> None:
    """OOF state fits should not silently use score rows with fit lineage."""

    ml_lab_root = _ml_lab_root(tmp_path)
    recipe_path = _write_recipe_spec(ml_lab_root)
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_fit_v1",
        export_id="FIT",
        rows=[
            *_rows(("A", "B"), split="train", rows_per_export=2),
            *_rows(("V",), split="validation", rows_per_export=2),
        ],
    )
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_score_v1",
        export_id="SCORE",
        rows=[
            *_rows(("C", "D"), split="train", rows_per_export=2),
            *_rows(("T",), split="test", rows_per_export=2),
        ],
    )

    with pytest.raises(SidecarMaterializationError, match="row sets must match"):
        oof_transform_sidecar(
            _request(
                mode="oof-transform",
                recipe_path=recipe_path,
                state_id="bad_oof_v1",
                frame_id="bad_oof_frame_v1",
                fit_corpus=_corpus(
                    corpus_id="fit_train_v1",
                    dataset_id="pull_fit_v1",
                    export_id="FIT",
                    included_exports=("A", "B"),
                    label_policy="fit_only_labels_allowed",
                ),
                score_corpus=_corpus(
                    corpus_id="score_train_v1",
                    dataset_id="pull_score_v1",
                    export_id="SCORE",
                    included_exports=("C", "D"),
                    label_policy="transform_targets_forbidden",
                ),
            ),
            ml_lab_root=ml_lab_root,
        )

    assert not sidecar_state_manifest_path(
        "bad_oof_v1_fold_0",
        ml_lab_root=ml_lab_root,
    ).exists()


def test_oof_fit_only_labels_are_filtered_to_fold_fit_rows(
    tmp_path: Path,
) -> None:
    """Fold-local supervised fits must not see labels for their score fold."""

    ml_lab_root = _ml_lab_root(tmp_path)
    recipe_path = _write_recipe_spec(
        ml_lab_root,
        target_dependency="fit_only",
        fit_label_view_id="proving_labels_v1",
        fit_label_fields=("is_good",),
    )
    rows = [
        *_rows(("A", "B", "C", "D"), split="train", rows_per_export=2),
        *_rows(("V",), split="validation", rows_per_export=2),
        *_rows(("T",), split="test", rows_per_export=2),
    ]
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_ad_v1",
        export_id="A_D",
        rows=rows,
    )
    _write_label_view_bundle(
        ml_lab_root,
        dataset_id="pull_ad_v1",
        export_id="A_D",
        label_view_id="proving_labels_v1",
        rows=[
            {
                "pool_address": row["pool_address"],
                "split": row["split"],
                "is_good": True,
            }
            for row in rows
            if row["split"] == "train"
        ],
    )

    result = oof_transform_sidecar(
        _request(
            mode="oof-transform",
            recipe_path=recipe_path,
            state_id="supervised_oof_v1",
            frame_id="supervised_oof_frame_v1",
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

    fold_states = [
        manifest
        for manifest in result.state_manifests
        if manifest.state_role == "fold_local_oof"
    ]
    assert fold_states
    for manifest in fold_states:
        payload = json.loads(
            (ml_lab_root.parent.parent / manifest.state_payload_path).read_text(
                encoding="utf-8"
            )
        )
        assert payload["fit_label_row_count"] == manifest.fit_row_count
        assert payload["fit_label_row_count"] < 8


def test_split_manifest_mismatch_fails_before_state_write(tmp_path: Path) -> None:
    """Embedded split columns must agree with requested split assignments."""

    ml_lab_root = _ml_lab_root(tmp_path)
    recipe_path = _write_recipe_spec(ml_lab_root)
    feature_rows = _rows(("A",), split="train")
    split_rows = [
        {"pool_address": row["pool_address"], "split": "test"} for row in feature_rows
    ]
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_ad_v1",
        export_id="A_D",
        rows=feature_rows,
        split_rows=split_rows,
    )

    with pytest.raises(SidecarMaterializationError, match="mismatches split manifest"):
        fit_sidecar(
            _request(
                mode="fit",
                recipe_path=recipe_path,
                state_id="bad_split_state_v1",
                fit_corpus=_ad_corpus(),
            ),
            ml_lab_root=ml_lab_root,
        )

    assert not sidecar_state_payload_path(
        "bad_split_state_v1",
        ml_lab_root=ml_lab_root,
    ).exists()


def test_transform_recipe_mismatch_fails_before_frame_data_write(
    tmp_path: Path,
) -> None:
    """Transform-only must reject a source state from another recipe."""

    ml_lab_root = _ml_lab_root(tmp_path)
    recipe_a = _write_recipe_spec(ml_lab_root, sidecar_recipe_id="recipe_a_v1")
    recipe_b = _write_recipe_spec(ml_lab_root, sidecar_recipe_id="recipe_b_v1")
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_ad_v1",
        export_id="A_D",
        rows=_rows(("A", "B"), split="train"),
    )
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_e_v1",
        export_id="E",
        rows=_rows(("E",), split="test"),
    )
    fit_result = fit_sidecar(
        _request(
            mode="fit",
            recipe_path=recipe_a,
            state_id="recipe_a_state_v1",
            fit_corpus=_ad_corpus(),
        ),
        ml_lab_root=ml_lab_root,
    )

    with pytest.raises(SidecarMaterializationError, match="recipe mismatch"):
        transform_sidecar(
            _request(
                mode="transform",
                recipe_path=recipe_b,
                frame_id="bad_recipe_mismatch_v1",
                score_corpus=_e_corpus(),
                source_state_manifest_path=fit_result.state_manifest_paths[0],
            ),
            ml_lab_root=ml_lab_root,
        )

    assert not sidecar_frame_data_path(
        "pull_e_v1",
        "bad_recipe_mismatch_v1",
        ml_lab_root=ml_lab_root,
    ).exists()


def test_fit_only_labels_require_fit_label_policy(tmp_path: Path) -> None:
    """A fit-only recipe must not load labels from a forbidden fit corpus."""

    ml_lab_root = _ml_lab_root(tmp_path)
    recipe_path = _write_recipe_spec(
        ml_lab_root,
        target_dependency="fit_only",
        fit_label_view_id="proving_labels_v1",
        fit_label_fields=("is_good",),
    )
    _write_feature_bundle(
        ml_lab_root,
        dataset_id="pull_ad_v1",
        export_id="A_D",
        rows=_rows(("A", "B"), split="train"),
    )

    with pytest.raises(SidecarMaterializationError, match="fit_only_labels_allowed"):
        fit_sidecar(
            _request(
                mode="fit",
                recipe_path=recipe_path,
                state_id="bad_label_policy_state_v1",
                fit_corpus=_corpus(
                    corpus_id="pull_ad_fit_v1",
                    dataset_id="pull_ad_v1",
                    export_id="A_D",
                    included_exports=("A", "B"),
                    label_policy="transform_targets_forbidden",
                ),
            ),
            ml_lab_root=ml_lab_root,
        )


def test_pathy_output_ids_rejected_at_request_boundary() -> None:
    """Output artifact IDs must be path components, not arbitrary paths."""

    with pytest.raises(ValueError, match="safe artifact ID"):
        _request(
            mode="fit",
            recipe_path=Path("recipe.yaml"),
            state_id="../bad_state",
            fit_corpus=_ad_corpus(),
        )


def test_legacy_export_only_train_eligibility_refs_are_rejected() -> None:
    """Successor refits must use dataset-scoped train-eligibility refs."""

    with pytest.raises(ValueError, match="dataset-scoped"):
        _request(
            mode="fit",
            recipe_path=Path("recipe.yaml"),
            state_id="successor_state_v1",
            fit_corpus=_ad_corpus(),
            refit_from_state_id="previous_state_v1",
            train_eligibility_export_ids=("E",),
        )


def test_real_root_train_eligibility_write_requires_explicit_override() -> None:
    """The official runner should not write real-root eligibility by default."""

    with pytest.raises(SidecarMaterializationError, match="real ML lab root"):
        mark_train_eligible(
            _request(
                mode="mark-train-eligible",
                score_corpus=_e_corpus(),
                approved_by="danielczar",
                approval_reason="Fixture only.",
                approval_evidence_artifact_kind="sidecar_frame",
                approval_evidence_artifact_id="pull_e_v1:frame_v1",
                approval_evidence_artifact_fingerprint="frame_fp",
            ),
            ml_lab_root=ML_LAB_ROOT,
        )


def test_successor_refit_requires_train_eligibility_then_scores_f(
    tmp_path: Path,
) -> None:
    """A-D+E refit should block until E is explicitly train-eligible."""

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

    successor_request = _request(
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
    )
    with pytest.raises(SidecarMaterializationError, match="train-eligibility"):
        fit_sidecar(successor_request, ml_lab_root=ml_lab_root)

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
                if ad_result.frame_manifest is not None
                else "missing"
            ),
        ),
        ml_lab_root=ml_lab_root,
    )
    successor_result = fit_sidecar(successor_request, ml_lab_root=ml_lab_root)
    successor_state = successor_result.state_manifests[0]
    assert successor_state.state_role == "successor_refit"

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
    assert f_result.frame_manifest.score_corpus_ref.export_id == "F"

    with pytest.raises(SidecarMaterializationError, match="overlaps fitted"):
        transform_sidecar(
            _request(
                mode="transform",
                recipe_path=recipe_path,
                frame_id="bad_e_from_ade_v1",
                score_corpus=_e_corpus(),
                source_state_manifest_path=successor_result.state_manifest_paths[0],
                materialization_mode="heldout_safe_transform",
            ),
            ml_lab_root=ml_lab_root,
        )


def _ml_lab_root(tmp_path: Path) -> Path:
    """Return a temporary ML lab root under a fake repo."""

    return tmp_path / "repo" / "dev" / "ml_lab"


def _write_recipe_spec(
    ml_lab_root: Path,
    *,
    sidecar_recipe_id: str = "proving_sidecar_v1",
    transform_function: str = "transform_mean_centered_score",
    row_grain: str = "pool_address_split",
    join_keys: tuple[str, ...] = ("pool_address", "split"),
    target_dependency: str = "none",
    fit_label_view_id: str | None = None,
    fit_label_fields: tuple[str, ...] = (),
) -> Path:
    """Write a minimal sidecar recipe spec for materializer tests."""

    recipe_path = (
        ml_lab_root / "specs" / "sidecar_recipes" / f"{sidecar_recipe_id}.yaml"
    )
    recipe_path.parent.mkdir(parents=True, exist_ok=True)
    spec_payload: dict[str, object] = {
        "schema_version": "v1",
        "sidecar_recipe_id": sidecar_recipe_id,
        "title": "Proving Sidecar V1",
        "recipe_kind": "deterministic_transform",
        "implementation": {
            "module": "dev.ml_lab.lib.sidecars.recipes",
            "fit_function": "fit_mean_centered_score",
            "transform_function": transform_function,
        },
        "cutoff_minutes": 15,
        "row_grain": row_grain,
        "join_keys": list(join_keys),
        "input_columns": ["feature_a", "feature_b"],
        "forbidden_transform_columns": ["target_signal", "r_realizable"],
        "target_dependency": target_dependency,
        "output_columns": [{"name": "proving_score", "kind": "score"}],
        "promotion_status_floor": "recipe_backed",
    }
    if fit_label_view_id is not None:
        spec_payload["fit_label_view_id"] = fit_label_view_id
    if fit_label_fields:
        spec_payload["fit_label_fields"] = list(fit_label_fields)
    recipe_path.write_text(
        yaml.safe_dump(spec_payload, sort_keys=False),
        encoding="utf-8",
    )
    return recipe_path


def _write_feature_bundle(
    ml_lab_root: Path,
    *,
    dataset_id: str,
    export_id: str,
    rows: list[dict[str, object]],
    feature_frame_id: str = "behavior_trajectory_t15_v1",
    split_id: str = "pool_split_seed42_v1",
    split_rows: list[dict[str, object]] | None = None,
) -> None:
    """Write temporary feature-frame and split artifacts."""

    frame = pd.DataFrame(rows)
    export_manifest = DatasetExportManifest(
        dataset_id=dataset_id,
        export_id=export_id,
        membership_oracle_path=f"dev/ml_lab/datasets/{dataset_id}/exports/{export_id}/membership_oracle.csv",
        row_counts={"pools": len(frame)},
        source_table_names=("fixture_pools",),
        source_provenance={"fixture": True},
        extracted_at_utc="2026-05-07T00:00:00Z",
        artifact_fingerprint=f"{dataset_id}_{export_id}_export_fp",
        producer=sample_producer(),
    )
    write_manifest(
        export_manifest,
        dataset_export_manifest_path(dataset_id, export_id, ml_lab_root=ml_lab_root),
    )
    write_parquet_dataframe(
        frame,
        feature_frame_data_path(
            dataset_id,
            feature_frame_id,
            ml_lab_root=ml_lab_root,
        ),
    )
    split_frame = (
        pd.DataFrame(split_rows)
        if split_rows is not None
        else frame.loc[:, ["pool_address", "split"]].copy()
    )
    write_parquet_dataframe(
        split_frame,
        split_data_path(dataset_id, split_id, ml_lab_root=ml_lab_root),
    )
    split_counts = {
        str(split): int(count)
        for split, count in split_frame["split"].value_counts().sort_index().items()
    }
    split_manifest = SplitManifest(
        dataset_id=dataset_id,
        export_id=export_id,
        split_id=split_id,
        group_key="pool_address",
        seed=42,
        partition_counts=split_counts,
        upstream_artifacts=(
            upstream_ref(
                "dataset_export",
                export_id,
                export_manifest.artifact_fingerprint,
            ),
        ),
        artifact_fingerprint=f"{dataset_id}_{export_id}_split_fp",
        producer=sample_producer(),
    )
    write_manifest(
        split_manifest,
        split_manifest_path(dataset_id, split_id, ml_lab_root=ml_lab_root),
    )
    feature_manifest = FeatureFrameManifest(
        dataset_id=dataset_id,
        export_id=export_id,
        feature_frame_id=feature_frame_id,
        split_id=split_id,
        feature_columns=(
            "feature_a",
            "feature_b",
            "target_signal",
            "hard_scam_filter_output",
            "hard_scam_terminal_reason",
            "proving_score_terminal_reason",
        ),
        cutoff_minutes=15,
        upstream_artifacts=(
            upstream_ref("split", split_id, split_manifest.artifact_fingerprint),
        ),
        row_count=len(frame),
        column_count=len(frame.columns),
        artifact_fingerprint=f"{dataset_id}_{export_id}_feature_fp",
        producer=sample_producer(),
    )
    write_manifest(
        feature_manifest,
        feature_frame_manifest_path(
            dataset_id,
            feature_frame_id,
            ml_lab_root=ml_lab_root,
        ),
    )


def _write_label_view_bundle(
    ml_lab_root: Path,
    *,
    dataset_id: str,
    export_id: str,
    label_view_id: str,
    rows: list[dict[str, object]],
) -> None:
    """Write a temporary label-view artifact."""

    label_frame = pd.DataFrame(rows)
    write_parquet_dataframe(
        label_frame,
        label_view_data_path(dataset_id, label_view_id, ml_lab_root=ml_lab_root),
    )
    label_manifest = LabelViewManifest(
        dataset_id=dataset_id,
        export_id=export_id,
        label_view_id=label_view_id,
        output_columns=("is_good",),
        primary_outcome_field="is_good",
        row_count=len(label_frame),
        upstream_artifacts=(upstream_ref("dataset_export", export_id, "export_fp"),),
        artifact_fingerprint=f"{dataset_id}_{export_id}_{label_view_id}_fp",
        producer=sample_producer(),
    )
    write_manifest(
        label_manifest,
        label_view_manifest_path(dataset_id, label_view_id, ml_lab_root=ml_lab_root),
    )


def _rows(
    export_labels: tuple[str, ...],
    *,
    split: str,
    rows_per_export: int = 3,
) -> list[dict[str, object]]:
    """Return deterministic feature rows for export labels."""

    rows: list[dict[str, object]] = []
    for export_index, export_label in enumerate(export_labels):
        for row_index in range(rows_per_export):
            ordinal = export_index * 10 + row_index
            rows.append(
                {
                    "pool_address": f"pool_{export_label}_{row_index}",
                    "split": split,
                    "feature_a": float(ordinal + 1),
                    "feature_b": float(ordinal + 2),
                    "target_signal": float(ordinal + 99),
                    "hard_scam_filter_output": (
                        "pass" if row_index == 0 else "no_touch"
                    ),
                    "hard_scam_terminal_reason": (
                        "candidate" if row_index == 0 else "scam_no_touch"
                    ),
                    "proving_score_terminal_reason": (
                        "candidate" if row_index == 0 else "score_below_threshold"
                    ),
                }
            )
    return rows


def _request(
    *,
    mode: str,
    recipe_path: Path | None = None,
    fit_corpus: SidecarCorpusMaterializationRequest | None = None,
    score_corpus: SidecarCorpusMaterializationRequest | None = None,
    state_id: str | None = None,
    frame_id: str | None = None,
    materialization_mode: str = "heldout_safe_transform",
    source_state_manifest_path: Path | None = None,
    refit_from_state_id: str | None = None,
    train_eligibility_export_ids: tuple[str, ...] = (),
    train_eligibility_refs: tuple[TrainEligibilityMaterializationRef, ...] = (),
    approved_by: str | None = None,
    approval_reason: str | None = None,
    approval_evidence_artifact_kind: str | None = None,
    approval_evidence_artifact_id: str | None = None,
    approval_evidence_artifact_fingerprint: str | None = None,
    allow_real_train_eligibility_write: bool = False,
) -> SidecarMaterializationRequest:
    """Return a P2 materialization request."""

    return SidecarMaterializationRequest(
        mode=mode,  # type: ignore[arg-type]
        recipe_spec_path=recipe_path,
        fit_corpus=fit_corpus,
        score_corpus=score_corpus,
        sidecar_state_id=state_id,
        sidecar_frame_id=frame_id,
        materialization_mode=materialization_mode,  # type: ignore[arg-type]
        source_state_manifest_path=source_state_manifest_path,
        refit_from_state_id=refit_from_state_id,
        train_eligibility_export_ids=train_eligibility_export_ids,
        train_eligibility_refs=train_eligibility_refs,
        approved_by=approved_by,
        approval_reason=approval_reason,
        approval_evidence_artifact_kind=approval_evidence_artifact_kind,  # type: ignore[arg-type]
        approval_evidence_artifact_id=approval_evidence_artifact_id,
        approval_evidence_artifact_fingerprint=approval_evidence_artifact_fingerprint,
        allow_real_train_eligibility_write=allow_real_train_eligibility_write,
    )


def _corpus(
    *,
    corpus_id: str,
    dataset_id: str,
    export_id: str,
    included_exports: tuple[str, ...],
    label_policy: str,
    excluded_exports: tuple[str, ...] = (),
    partition_names: tuple[str, ...] = (),
    split_id: str | None = "pool_split_seed42_v1",
) -> SidecarCorpusMaterializationRequest:
    """Return one corpus request."""

    return SidecarCorpusMaterializationRequest(
        corpus_id=corpus_id,
        dataset_id=dataset_id,
        export_id=export_id,
        source_feature_frame_id="behavior_trajectory_t15_v1",
        split_id=split_id,
        included_exports=included_exports,
        excluded_exports=excluded_exports,
        partition_names=partition_names,
        label_availability_policy=label_policy,  # type: ignore[arg-type]
    )


def _eligibility_ref(
    dataset_id: str,
    export_id: str,
) -> TrainEligibilityMaterializationRef:
    """Return one dataset-scoped train-eligibility request ref."""

    return TrainEligibilityMaterializationRef(
        dataset_id=dataset_id,
        export_id=export_id,
    )


def _ad_corpus() -> SidecarCorpusMaterializationRequest:
    """Return the standard A-D fit corpus."""

    return _corpus(
        corpus_id="pull_ad_fit_v1",
        dataset_id="pull_ad_v1",
        export_id="A_D",
        included_exports=("A", "B", "C", "D"),
        excluded_exports=("E",),
        label_policy="fit_only_labels_allowed",
    )


def _e_corpus() -> SidecarCorpusMaterializationRequest:
    """Return the standard E score corpus."""

    return _corpus(
        corpus_id="pull_e_score_v1",
        dataset_id="pull_e_v1",
        export_id="E",
        included_exports=("E",),
        label_policy="transform_targets_forbidden",
    )
