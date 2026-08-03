"""Tests for the ML-lab readiness layer (resolver, checks, report)."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
import yaml

from dev.ml_lab.lib.label_sot_validation import (
    file_sha256,
    validate_label_sot_frame,
)
from dev.ml_lab.lib.readiness_checks import guarded_parquet_schema
from dev.ml_lab.lib.readiness_contracts import schema_fingerprint
from dev.ml_lab.lib.readiness_resolver import (
    GitRunner,
    ReadinessResolverError,
    RegistryIndex,
    SealedAccessError,
    SealedPathGuard,
    load_current_pointers,
    load_registry_index,
    sealed_dataset_roots,
)
from dev.ml_lab.scripts.ml_lab_readiness import generate_readiness_report


def CLEAN_GIT(args: list[str]) -> str:
    """Fake git runner reporting a clean working tree."""

    return ""


def DIRTY_GIT(args: list[str]) -> str:
    """Fake git runner reporting modified and untracked catalog paths."""

    return (
        " M dev/ml_lab/catalog/label_surfaces.yaml\n"
        "?? dev/ml_lab/catalog/new_file.yaml\n"
    )


LABEL_SOT_REL = (
    "dev/ml_lab/datasets/stage2_buyside_train_build_v1/labels/"
    "stage2_buyside_modelling_label_sot_v1/data/labels.parquet"
)
MANIFEST_REL = (
    "dev/ml_lab/datasets/stage2_buyside_train_build_v1/labels/"
    "stage2_buyside_modelling_label_sot_v1/manifest.json"
)
REVIEWED_REL = "external/reviewed_labels_v2.parquet"
FEATURES_REL = "external/model_input_AH.parquet"
ALLOWLIST_REL = "external/allowlist.csv"
FOLD_MAP_REL = "external/fold_map.parquet"
SEALED_ROOT_REL = "dev/ml_lab/datasets/fresh_pumpswap_pull_j_v1"


def _label_sot_frame() -> pd.DataFrame:
    """Return a minimal valid full-SOT payload with four pools."""

    def row(
        pool: str,
        pull: str,
        dataset: str,
        label: str,
        post_notouch: str,
        target: float | None,
    ) -> dict[str, object]:
        valid = "yes" if target is not None else "no"
        return {
            "pool_address": pool,
            "source_pull": pull,
            "dataset_id": dataset,
            "split_role": "train_build",
            "label_class": label,
            "survived_g0g1": "yes",
            "survived_post_g0g1_full_cascade": post_notouch,
            "post_notouch_survivor": post_notouch,
            "r_realizable_60s_at_3min": target,
            "r_realizable_60s_at_3min_valid": valid,
            "target_all_null": "no" if target is not None else "yes",
            "target_any_valid": valid,
            "label_basis": "fixture",
        }

    return pd.DataFrame(
        [
            row("pool_1", "AD", "fresh_pumpswap_pull_ad_v1", "red", "yes", 2.5),
            row("pool_2", "E", "fresh_pumpswap_pull_e_v1", "gray", "no", 1.1),
            row("pool_3", "G", "fresh_pumpswap_pull_g_v1", "green", "no", None),
            row("pool_4", "H", "fresh_pumpswap_pull_h_v1", "unsure", "yes", 3.0),
        ]
    )


def build_fixture_repo(
    tmp_path: Path,
    *,
    label_superseded: bool = False,
    target_pointer_mode: str = "not_pinned",
    allowlist_drop_column: bool = False,
    feature_leakage_column: bool = False,
    fold_extra_pool: bool = False,
    delete_fold_map: bool = False,
    tamper_label_payload: bool = False,
    label_path_under_sealed: bool = False,
    reviewed_includes_pull_j: bool = False,
) -> Path:
    """Build a synthetic mini-repo exercising the readiness layer.

    Args:
        tmp_path: Test temporary directory used as the repo root.
        label_superseded: Mark the label SOT registry entry superseded.
        target_pointer_mode: ``not_pinned``, ``lineage_mismatch``, or
            ``mixed_unsafe``.
        allowlist_drop_column: Drop one column from the allowlist CSV so the
            exact-match check fails.
        feature_leakage_column: Add a forbidden trainable column to both the
            model input and the allowlist.
        fold_extra_pool: Add a non-post-no-touch pool to the fold map.
        delete_fold_map: Remove the fold map payload after pinning.
        tamper_label_payload: Rewrite the label payload after pinning so the
            live sha/fingerprint no longer match the contract.
        label_path_under_sealed: Register the label payload under the sealed
            Pull J root in both the registry and the pointer.
        reviewed_includes_pull_j: Add a Pull J row to the reviewed
            entrypoint payload.

    Returns:
        Path: The fixture repo root.
    """

    repo = tmp_path / "repo"
    catalog = repo / "dev/ml_lab/catalog"
    catalog.mkdir(parents=True)
    (repo / SEALED_ROOT_REL / "data").mkdir(parents=True)
    (repo / SEALED_ROOT_REL / "data/secret.parquet").write_bytes(b"sealed")

    label_rel = (
        f"{SEALED_ROOT_REL}/labels.parquet"
        if label_path_under_sealed
        else LABEL_SOT_REL
    )
    label_frame = _label_sot_frame()
    label_path = repo / label_rel
    label_path.parent.mkdir(parents=True, exist_ok=True)
    label_frame.to_parquet(label_path, index=False)
    label_summary = validate_label_sot_frame(label_frame, path=None, profile="full_sot")
    assert label_summary.status == "pass"
    fingerprint = label_summary.canonical_row_fingerprint
    assert fingerprint is not None

    manifest_path = repo / MANIFEST_REL
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(
            {
                "artifact_id": "fixture_artifact_01",
                "canonical_row_fingerprint": fingerprint,
                "target_valid_count": label_summary.target_valid_count,
            }
        ),
        encoding="utf-8",
    )

    reviewed_rows = [
        {
            "pool_address": "pool_1",
            "split_role": "train_build",
            "source_pull": "AD",
        },
        {
            "pool_address": "pull_i_pool",
            "split_role": "dev_validation",
            "source_pull": "I",
        },
    ]
    if reviewed_includes_pull_j:
        reviewed_rows.append(
            {
                "pool_address": "pull_j_pool",
                "split_role": "train_build",
                "source_pull": "J",
            }
        )
    reviewed_frame = pd.DataFrame(reviewed_rows)
    reviewed_path = repo / REVIEWED_REL
    reviewed_path.parent.mkdir(parents=True)
    reviewed_frame.to_parquet(reviewed_path, index=False)
    reviewed_train_build_rows = int(
        (reviewed_frame["split_role"] == "train_build").sum()
    )
    reviewed_dev_rows = int((reviewed_frame["split_role"] == "dev_validation").sum())

    feature_columns = ["feature__a", "feature__b", "feature__c"]
    if feature_leakage_column:
        feature_columns.append("r_realizable_60s_at_3min")
    feature_frame = pd.DataFrame(
        {"pool_address": ["pool_1", "pool_2", "pool_3", "pool_4"]}
        | {name: [1.0, 2.0, 3.0, 4.0] for name in feature_columns}
    )
    features_path = repo / FEATURES_REL
    feature_frame.to_parquet(features_path, index=False)

    allowlist_columns = list(feature_columns)
    if allowlist_drop_column:
        allowlist_columns = allowlist_columns[:-1]
    allowlist_path = repo / ALLOWLIST_REL
    pd.DataFrame({"feature_column": allowlist_columns}).to_csv(
        allowlist_path, index=False
    )

    fold_pools = ["pool_1", "pool_4"]
    if fold_extra_pool:
        fold_pools.append("pool_2")
    fold_frame = pd.DataFrame(
        {
            "pool_address": fold_pools,
            "source_pull": ["AD", "H", "E"][: len(fold_pools)],
            "fold_id": list(range(len(fold_pools))),
            "fold_policy_id": ["fixture_fold_policy_v1"] * len(fold_pools),
            "fold_policy_version": ["v1"] * len(fold_pools),
            "route__post_notouch_survivor": [True] * len(fold_pools),
        }
    )
    fold_path = repo / FOLD_MAP_REL
    fold_frame.to_parquet(fold_path, index=False)

    guard = SealedPathGuard([])
    label_schema_pairs, _ = guarded_parquet_schema(guard, label_path)

    _write_registries(
        catalog,
        repo=repo,
        label_superseded=label_superseded,
        label_rel=label_rel,
    )
    _write_pointers(
        catalog,
        repo=repo,
        label_rel=label_rel,
        label_fingerprint=fingerprint,
        label_sha=file_sha256(label_path),
        label_schema_fingerprint=schema_fingerprint(label_schema_pairs),
        target_valid_count=label_summary.target_valid_count or 0,
        reviewed_sha=file_sha256(reviewed_path),
        reviewed_train_build_rows=reviewed_train_build_rows,
        reviewed_dev_rows=reviewed_dev_rows,
        feature_sha=file_sha256(features_path),
        allowlist_sha=file_sha256(allowlist_path),
        allowlist_count=len(allowlist_columns),
        fold_sha=file_sha256(fold_path),
        fold_rows=len(fold_frame),
        fold_count=len(fold_frame),
        target_pointer_mode=target_pointer_mode,
    )
    if delete_fold_map:
        fold_path.unlink()
    if tamper_label_payload:
        tampered = label_frame.copy()
        tampered.loc[0, "label_class"] = "gray"
        tampered.to_parquet(label_path, index=False)
    return repo


def _write_registries(
    catalog: Path,
    *,
    repo: Path,
    label_superseded: bool,
    label_rel: str = LABEL_SOT_REL,
) -> None:
    """Write minimal registry YAML files for the fixture repo."""

    label_semantics: dict[str, object] = {"artifact_id": "fixture_artifact_01"}
    if label_superseded:
        label_semantics["superseded_by"] = "stage2_buyside_modelling_label_sot_v2"
    label_surfaces = {
        "schema_version": "v1",
        "catalog_kind": "label_surfaces",
        "updated": "2026-06-11",
        "description": "fixture",
        "entries": [
            {
                "surface_id": "stage2_buyside_modelling_label_sot_v1",
                "title": "Fixture Label SOT",
                "status": "canon",
                "summary": "fixture",
                "semantics": label_semantics,
                "paths": [
                    {"kind": "labels_parquet", "path": label_rel, "exists": True},
                    {"kind": "manifest_json", "path": MANIFEST_REL, "exists": True},
                ],
                "owner_notes": ["fixture"],
            },
            {
                "surface_id": "stage2_buyside_all_reviewed_labels_v2",
                "title": "Fixture Reviewed Labels",
                "status": "canon",
                "summary": "fixture",
                "paths": [
                    {"kind": "labels_parquet", "path": REVIEWED_REL, "exists": True}
                ],
                "owner_notes": ["fixture"],
            },
            {
                "surface_id": "stage2_buyside_all_reviewed_labels_v1",
                "title": "Fixture Historical Reviewed Labels",
                "status": "historical",
                "summary": "fixture",
                "semantics": {"superseded_by": "stage2_buyside_all_reviewed_labels_v2"},
                "paths": [
                    {
                        "kind": "labels_parquet",
                        "path": "external/reviewed_labels_v1.parquet",
                        "exists": False,
                        "planned": True,
                    }
                ],
                "owner_notes": ["fixture"],
            },
        ],
    }
    (catalog / "label_surfaces.yaml").write_text(
        yaml.safe_dump(label_surfaces, sort_keys=False), encoding="utf-8"
    )

    feature_surfaces = {
        "schema_version": "v1",
        "catalog_kind": "feature_surfaces",
        "updated": "2026-06-11",
        "description": "fixture",
        "entries": [
            {
                "surface_id": "stage2_buyside_feature_engineering_v1",
                "title": "Fixture Feature Bundle",
                "status": "canon",
                "summary": "fixture",
                "paths": [
                    {
                        "kind": "model_input_ah_parquet",
                        "path": FEATURES_REL,
                        "exists": True,
                    },
                    {"kind": "allowlist_csv", "path": ALLOWLIST_REL, "exists": True},
                ],
                "owner_notes": ["fixture"],
            }
        ],
    }
    (catalog / "feature_surfaces.yaml").write_text(
        yaml.safe_dump(feature_surfaces, sort_keys=False), encoding="utf-8"
    )

    fold_scaffolds = {
        "schema_version": "v1",
        "catalog_kind": "fold_scaffolds",
        "updated": "2026-06-11",
        "description": "fixture",
        "entries": [
            {
                "surface_id": "fixture_fold_scaffold_v1",
                "title": "Fixture Fold Scaffold",
                "status": "canon",
                "summary": "fixture",
                "paths": [
                    {"kind": "fold_map_parquet", "path": FOLD_MAP_REL, "exists": True}
                ],
                "owner_notes": ["fixture"],
            }
        ],
    }
    (catalog / "fold_scaffolds.yaml").write_text(
        yaml.safe_dump(fold_scaffolds, sort_keys=False), encoding="utf-8"
    )

    dataset_pulls = {
        "schema_version": "v1",
        "catalog_kind": "dataset_pulls",
        "updated": "2026-06-11",
        "description": "fixture",
        "entries": [
            {
                "surface_id": "fresh_pumpswap_pull_j_v1",
                "title": "Fixture Pull J",
                "status": "local_untracked",
                "summary": "fixture sealed pull",
                "paths": [
                    {
                        "kind": "dataset_root",
                        "path": SEALED_ROOT_REL,
                        "exists": True,
                        "required": False,
                    }
                ],
                "owner_notes": ["fixture"],
            }
        ],
    }
    (catalog / "dataset_pulls.yaml").write_text(
        yaml.safe_dump(dataset_pulls, sort_keys=False), encoding="utf-8"
    )


def _write_pointers(
    catalog: Path,
    *,
    repo: Path,
    label_fingerprint: str,
    label_sha: str,
    label_schema_fingerprint: str,
    target_valid_count: int,
    reviewed_sha: str,
    reviewed_train_build_rows: int,
    reviewed_dev_rows: int,
    feature_sha: str,
    allowlist_sha: str,
    allowlist_count: int,
    fold_sha: str,
    fold_rows: int,
    fold_count: int,
    target_pointer_mode: str,
    label_rel: str = LABEL_SOT_REL,
) -> None:
    """Write the fixture current-pointer registry."""

    target_entry: dict[str, object]
    if target_pointer_mode == "not_pinned":
        target_entry = {
            "surface_id": "current_ptr_stage2_buyside_full_target_surface",
            "title": "Fixture Full Target Surface",
            "status": "evidence",
            "summary": "not pinned",
            "paths": [
                {
                    "kind": "planned_target_surface_registry",
                    "path": "dev/ml_lab/catalog/target_surfaces.yaml",
                    "exists": False,
                    "planned": True,
                    "required": False,
                }
            ],
            "semantics": {
                "family": "stage2_buyside",
                "scope": "ah_oof",
                "registry_reconciliation": "not_applicable",
                "pinned": False,
            },
            "owner_notes": ["fixture"],
        }
    else:
        declared_fingerprint = (
            label_fingerprint if target_pointer_mode == "mixed_unsafe" else "0" * 64
        )
        declared_artifact = (
            "fixture_artifact_01"
            if target_pointer_mode == "mixed_unsafe"
            else "wrong_artifact"
        )
        target_entry = {
            "surface_id": "current_ptr_stage2_buyside_full_target_surface",
            "title": "Fixture Pinned Target Surface",
            "status": "canon",
            "summary": "pinned fixture target surface",
            "paths": [
                {
                    "kind": "target_surface_parquet",
                    "path": "external/target_surface.parquet",
                    "exists": False,
                    "planned": True,
                    "required": False,
                }
            ],
            "semantics": {
                "family": "stage2_buyside",
                "scope": "ah_oof",
                "registry_reconciliation": "not_applicable",
                "pinned": True,
                "declared_label_sot_artifact_id": declared_artifact,
                "declared_label_sot_fingerprint": declared_fingerprint,
                "source_splits": ["AD", "E", "G", "H", "I"],
            },
            "owner_notes": ["fixture"],
        }

    pointers = {
        "schema_version": "v1",
        "catalog_kind": "current_pointers",
        "updated": "2026-06-11",
        "description": "fixture",
        "entries": [
            {
                "surface_id": "current_ptr_stage2_buyside_dataset_roles",
                "title": "Fixture Dataset Roles",
                "status": "canon",
                "summary": "fixture",
                "paths": [
                    {
                        "kind": "registry_source",
                        "path": "dev/ml_lab/catalog/dataset_pulls.yaml",
                        "exists": True,
                    }
                ],
                "semantics": {
                    "family": "stage2_buyside",
                    "scope": "all",
                    "registry_reconciliation": "not_applicable",
                    "accepted_training_canon": ["fresh_pumpswap_pull_ad_v1"],
                    "dev_validation": ["fresh_pumpswap_pull_i_v1"],
                    "sealed": ["fresh_pumpswap_pull_j_v1"],
                },
                "owner_notes": ["fixture"],
            },
            {
                "surface_id": "current_ptr_repo_dirty_gate",
                "title": "Fixture Dirty Gate",
                "status": "canon",
                "summary": "fixture",
                "paths": [
                    {
                        "kind": "dirty_gate_catalog",
                        "path": "dev/ml_lab/catalog",
                        "exists": True,
                    }
                ],
                "semantics": {
                    "family": "stage2_buyside",
                    "scope": "all",
                    "registry_reconciliation": "not_applicable",
                },
                "owner_notes": ["fixture"],
            },
            {
                "surface_id": "current_ptr_stage2_buyside_modelling_label_sot",
                "title": "Fixture Label SOT Pointer",
                "status": "canon",
                "summary": "fixture",
                "counts": {
                    "expected_rows": 4,
                    "expected_unique_pools": 4,
                    "expected_target_valid_count": target_valid_count,
                },
                "paths": [
                    {"kind": "labels_parquet", "path": label_rel, "exists": True},
                    {"kind": "manifest_json", "path": MANIFEST_REL, "exists": True},
                ],
                "semantics": {
                    "family": "stage2_buyside",
                    "scope": "ah_oof",
                    "refers_surface_id": "stage2_buyside_modelling_label_sot_v1",
                    "source_registry_status": "canon",
                    "validation_profile": "full_sot",
                    "artifact_id": "fixture_artifact_01",
                    "canonical_row_fingerprint": label_fingerprint,
                    "parquet_sha256": label_sha,
                    "schema_fingerprint": label_schema_fingerprint,
                },
                "owner_notes": ["fixture"],
            },
            {
                "surface_id": "current_ptr_stage2_buyside_reviewed_label_entrypoint",
                "title": "Fixture Reviewed Pointer",
                "status": "canon",
                "summary": "fixture",
                "counts": {
                    "expected_rows": reviewed_train_build_rows + reviewed_dev_rows,
                    "train_build_rows": reviewed_train_build_rows,
                    "pull_i_dev_validation_rows": reviewed_dev_rows,
                },
                "paths": [
                    {"kind": "labels_parquet", "path": REVIEWED_REL, "exists": True}
                ],
                "semantics": {
                    "family": "stage2_buyside",
                    "scope": "ah_oof",
                    "refers_surface_id": "stage2_buyside_all_reviewed_labels_v2",
                    "source_registry_status": "canon",
                    "parquet_sha256": reviewed_sha,
                },
                "owner_notes": ["fixture"],
            },
            {
                "surface_id": "current_ptr_stage2_buyside_embedded_t3_target",
                "title": "Fixture Embedded Target Pointer",
                "status": "canon",
                "summary": "fixture",
                "counts": {"target_valid_count": target_valid_count},
                "paths": [
                    {"kind": "labels_parquet", "path": label_rel, "exists": True}
                ],
                "semantics": {
                    "family": "stage2_buyside",
                    "scope": "ah_oof",
                    "refers_surface_id": "stage2_buyside_modelling_label_sot_v1",
                    "source_registry_status": "canon",
                    "target_column": "r_realizable_60s_at_3min",
                    "validity_column": "r_realizable_60s_at_3min_valid",
                    "allowed_use": ["sot_local_t3_target_audit"],
                    "forbidden_use": [
                        "supervised_training_target_without_registered_target_surface"
                    ],
                },
                "owner_notes": ["fixture"],
            },
            target_entry,
            {
                "surface_id": "current_ptr_stage2_buyside_feature_bundle",
                "title": "Fixture Feature Pointer",
                "status": "canon",
                "summary": "fixture",
                "counts": {
                    "expected_rows": 4,
                    "expected_trainable_columns": allowlist_count,
                },
                "paths": [
                    {
                        "kind": "model_input_ah_parquet",
                        "path": FEATURES_REL,
                        "exists": True,
                    },
                    {"kind": "allowlist_csv", "path": ALLOWLIST_REL, "exists": True},
                ],
                "semantics": {
                    "family": "stage2_buyside",
                    "scope": "ah_oof",
                    "refers_surface_id": "stage2_buyside_feature_engineering_v1",
                    "source_registry_status": "canon",
                    "join_key": "pool_address",
                    "model_input_sha256": feature_sha,
                    "allowlist_sha256": allowlist_sha,
                },
                "owner_notes": ["fixture"],
            },
            {
                "surface_id": "current_ptr_stage2_buyside_fold_scaffold",
                "title": "Fixture Fold Pointer",
                "status": "canon",
                "summary": "fixture",
                "counts": {
                    "expected_rows": fold_rows,
                    "expected_fold_count": fold_count,
                },
                "paths": [
                    {"kind": "fold_map_parquet", "path": FOLD_MAP_REL, "exists": True}
                ],
                "semantics": {
                    "family": "stage2_buyside",
                    "scope": "ah_oof",
                    "refers_surface_id": "fixture_fold_scaffold_v1",
                    "source_registry_status": "canon",
                    "fold_policy_id": "fixture_fold_policy_v1",
                    "denominator_route_column": "route__post_notouch_survivor",
                    "sot_route_column": "post_notouch_survivor",
                    "fold_map_sha256": fold_sha,
                },
                "owner_notes": ["fixture"],
            },
            {
                "surface_id": "current_ptr_stage2_buyside_ah_oof_scope_contract",
                "title": "Fixture Scope Contract",
                "status": "canon",
                "summary": "fixture",
                "paths": [
                    {
                        "kind": "procedure_doc",
                        "path": "dev/ml_lab/catalog/dataset_pulls.yaml",
                        "exists": True,
                    }
                ],
                "semantics": {
                    "family": "stage2_buyside",
                    "scope": "ah_oof",
                    "registry_reconciliation": "not_applicable",
                    "authorized_actions": ["fixture authorized action"],
                    "forbidden_actions": [
                        "Pull I training/scoring.",
                        "Pull J row-level reads.",
                    ],
                    "validation_commands": ["fixture validation command"],
                    "output_root_convention": "/tmp/fixture/<id>/",
                    "required_closeout_artifacts": ["lane_run_manifest.json"],
                },
                "owner_notes": ["fixture"],
            },
        ],
    }
    (catalog / "current_ml_lab_pointers.yaml").write_text(
        yaml.safe_dump(pointers, sort_keys=False), encoding="utf-8"
    )


def stub_validators_ok(repo_root: Path) -> dict[str, object]:
    """Fake validator gate reporting both subprocess validators green."""

    return {
        "catalog_validator": {"returncode": 0},
        "spec_validator": {"returncode": 0},
    }


def _generate(
    repo: Path,
    *,
    allow_local: bool = False,
    git_runner: GitRunner = CLEAN_GIT,
    run_validators: bool = True,
):
    """Generate a readiness report for the fixture repo."""

    return generate_readiness_report(
        repo_root=repo,
        pointers_path=repo / "dev/ml_lab/catalog/current_ml_lab_pointers.yaml",
        family="stage2_buyside",
        scope="ah_oof",
        allow_local=allow_local,
        run_validators=run_validators,
        git_runner=git_runner,
        validator_runner=stub_validators_ok,
    )


def test_current_pointer_resolution_resolves_ids(tmp_path: Path) -> None:
    """Pointer resolution should surface ids, paths, and refers ids."""

    repo = build_fixture_repo(tmp_path)
    report = _generate(repo)
    pointer = report.current_pointers["current_ptr_stage2_buyside_modelling_label_sot"]
    assert isinstance(pointer, dict)
    assert pointer["refers_surface_id"] == "stage2_buyside_modelling_label_sot_v1"
    assert report.readiness_status == "ready_for_ah_oof_diagnostic_prompt"
    assert report.readiness_basis == "canon_clean_checkout"
    assert report.blocker_code == "none"


def test_stale_pointer_detection_marks_report_stale(tmp_path: Path) -> None:
    """A superseded registry surface must produce a stale report."""

    repo = build_fixture_repo(tmp_path, label_superseded=True)
    report = _generate(repo)
    assert report.readiness_status == "stale"
    assert report.readiness_basis == "stale_pointer"
    assert report.blocker_code == "none"


def test_split_boundaries_encode_pull_i_and_pull_j(tmp_path: Path) -> None:
    """The report must encode Pull I/Pull J boundaries explicitly."""

    repo = build_fixture_repo(tmp_path)
    report = _generate(repo)
    assert (
        report.split_boundaries["fresh_pumpswap_pull_j_v1"]
        == "sealed; no row-level access"
    )
    assert "dev-validation" in report.split_boundaries["fresh_pumpswap_pull_i_v1"]
    assert any("Pull J" in action for action in report.forbidden_actions)
    assert any("Pull I" in action for action in report.forbidden_actions)


def test_pull_j_sealed_root_guard_raises(tmp_path: Path) -> None:
    """The guard must refuse any access under sealed dataset roots."""

    repo = build_fixture_repo(tmp_path)
    pointers = load_current_pointers(
        repo / "dev/ml_lab/catalog/current_ml_lab_pointers.yaml"
    )
    registry = load_registry_index(repo / "dev/ml_lab/catalog")
    roots = sealed_dataset_roots(pointers, registry, repo)
    assert roots == [(repo / SEALED_ROOT_REL).resolve()]
    guard = SealedPathGuard(roots)
    with pytest.raises(SealedAccessError):
        guard.exists(repo / SEALED_ROOT_REL / "data/secret.parquet")
    with pytest.raises(SealedAccessError):
        guard.read_bytes(repo / SEALED_ROOT_REL / "data/secret.parquet")


def test_sealed_guard_blocks_dotdot_traversal(tmp_path: Path) -> None:
    """Paths reaching the sealed root via ``..`` segments must be refused."""

    repo = build_fixture_repo(tmp_path)
    guard = SealedPathGuard([repo / SEALED_ROOT_REL])
    sneaky = (
        repo
        / "dev/ml_lab/datasets/other/.."
        / "fresh_pumpswap_pull_j_v1/data/secret.parquet"
    )
    with pytest.raises(SealedAccessError):
        guard.ensure_allowed(sneaky)


def test_sealed_guard_blocks_symlink_into_sealed_root(tmp_path: Path) -> None:
    """Symlinks pointing into the sealed root must be refused."""

    repo = build_fixture_repo(tmp_path)
    link = repo / "innocent_link"
    link.symlink_to(repo / SEALED_ROOT_REL)
    guard = SealedPathGuard([repo / SEALED_ROOT_REL])
    with pytest.raises(SealedAccessError):
        guard.ensure_allowed(link / "data/secret.parquet")


def test_sealed_guard_blocks_case_variant_alias(tmp_path: Path) -> None:
    """Case-variant aliases of the sealed root must be refused.

    On case-insensitive filesystems (macOS APFS default) a path differing
    only in case opens the same inode as the sealed root while comparing
    unequal as a string; the guard must catch the alias at inode level.
    """

    repo = build_fixture_repo(tmp_path)
    guard = SealedPathGuard([repo / SEALED_ROOT_REL])
    variant = repo / "dev/ml_lab/datasets/Fresh_Pumpswap_Pull_J_V1/data/secret.parquet"
    if not variant.exists():
        pytest.skip("case-sensitive filesystem; no case-alias to defend against")
    with pytest.raises(SealedAccessError):
        guard.ensure_allowed(variant)
    with pytest.raises(SealedAccessError):
        guard.ensure_allowed(repo / "dev/ml_lab/datasets/FRESH_PUMPSWAP_PULL_J_V1")


def test_sealed_floor_holds_without_catalog_metadata(tmp_path: Path) -> None:
    """The hardcoded floor must seal Pull J even without catalog metadata."""

    repo = build_fixture_repo(tmp_path)
    pointers = load_current_pointers(
        repo / "dev/ml_lab/catalog/current_ml_lab_pointers.yaml"
    )
    empty_registry = RegistryIndex(catalog_root=repo / "dev/ml_lab/catalog")
    with pytest.raises(ReadinessResolverError):
        sealed_dataset_roots(pointers, empty_registry, repo)

    pointers.entries.pop("current_ptr_stage2_buyside_dataset_roles")
    floor_roots = sealed_dataset_roots(pointers, empty_registry, repo)
    assert floor_roots == [(repo / SEALED_ROOT_REL).resolve()]


def test_pull_j_never_touched_during_full_report(tmp_path: Path) -> None:
    """A full readiness run must never touch sealed Pull J paths."""

    repo = build_fixture_repo(tmp_path)
    report = _generate(repo)
    audit = report.access_audit
    assert audit["no_pull_j_row_level_reads"] is True
    sealed_root = str((repo / SEALED_ROOT_REL).resolve())
    assert audit["sealed_roots"] == [sealed_root]
    assert audit["sealed_touch_attempts"] == []


def test_label_pointer_under_sealed_root_blocks(tmp_path: Path) -> None:
    """A payload registered under the sealed root must block, not read."""

    repo = build_fixture_repo(tmp_path, label_path_under_sealed=True)
    report = _generate(repo)
    assert report.readiness_status == "blocked"
    assert report.blocker_code == "pull_j_access_violation"
    assert report.access_audit["no_pull_j_row_level_reads"] is False
    assert report.access_audit["sealed_touch_attempts"]


def test_repo_dirty_blocks_without_allow_local(tmp_path: Path) -> None:
    """Dirty current pointer paths must block canon readiness."""

    repo = build_fixture_repo(tmp_path)
    report = _generate(repo, git_runner=DIRTY_GIT)
    assert report.readiness_status == "blocked"
    assert report.blocker_code == "dirty_current_pointer"
    states = {state.path: state.state for state in report.repo_state}
    assert states["dev/ml_lab/catalog/label_surfaces.yaml"] == "modified"
    assert states["dev/ml_lab/catalog/new_file.yaml"] == "untracked"


def test_repo_dirty_with_allow_local_is_local_only(tmp_path: Path) -> None:
    """Operator approval downgrades a dirty checkout to local_only."""

    repo = build_fixture_repo(tmp_path)
    report = _generate(repo, allow_local=True, git_runner=DIRTY_GIT)
    assert report.readiness_status == "local_only"
    assert report.readiness_basis == "local_only"
    assert report.blocker_code == "none"
    assert "local_only" in report.next_safe_command


def test_label_summary_reported_with_base_rates(tmp_path: Path) -> None:
    """The label SOT payload proof must carry counts and fingerprints."""

    repo = build_fixture_repo(tmp_path)
    report = _generate(repo)
    proof = next(
        proof
        for proof in report.live_payload_checks
        if proof.pointer_id == "current_ptr_stage2_buyside_modelling_label_sot"
    )
    assert proof.rows == 4
    label_counts = proof.extra["label_counts"]
    assert isinstance(label_counts, dict)
    assert label_counts == {"red": 1, "green": 1, "gray": 1, "unsure": 1}
    assert proof.extra["target_valid_count"] == 3
    assert isinstance(proof.extra["canonical_row_fingerprint"], str)


def test_target_lineage_incompatibility_blocks(tmp_path: Path) -> None:
    """A pinned target surface with wrong lineage must block."""

    repo = build_fixture_repo(tmp_path, target_pointer_mode="lineage_mismatch")
    report = _generate(repo)
    assert report.readiness_status == "blocked"
    assert report.blocker_code == "target_lineage_missing"


def test_mixed_target_without_safe_slice_blocks(tmp_path: Path) -> None:
    """A mixed A-H/Pull I target without a safe-read proof must block."""

    repo = build_fixture_repo(tmp_path, target_pointer_mode="mixed_unsafe")
    report = _generate(repo)
    assert report.readiness_status == "blocked"
    assert report.blocker_code == "full_target_surface_missing"


def test_feature_allowlist_mismatch_blocks(tmp_path: Path) -> None:
    """Trainable columns must exactly match the allowlist."""

    repo = build_fixture_repo(tmp_path, allowlist_drop_column=True)
    report = _generate(repo)
    assert report.readiness_status == "blocked"
    assert report.blocker_code == "feature_contract_invalid"


def test_forbidden_trainable_column_blocks(tmp_path: Path) -> None:
    """Target columns in the trainable feature set must block."""

    repo = build_fixture_repo(tmp_path, feature_leakage_column=True)
    report = _generate(repo)
    assert report.readiness_status == "blocked"
    assert report.blocker_code == "feature_contract_invalid"
    features_phase = next(
        phase for phase in report.phase_statuses if str(phase.phase) == "features_ready"
    )
    failed_ids = [check.check_id for check in phase_failed(features_phase)]
    assert "feature_no_forbidden_trainable_columns" in failed_ids


def test_denominator_antijoin_mismatch_blocks(tmp_path: Path) -> None:
    """Fold pools outside the SOT route universe must block."""

    repo = build_fixture_repo(tmp_path, fold_extra_pool=True)
    report = _generate(repo)
    assert report.readiness_status == "blocked"
    assert report.blocker_code == "fold_contract_invalid"


def test_missing_artifact_blocks(tmp_path: Path) -> None:
    """A missing required payload must block as unknown_required_input."""

    repo = build_fixture_repo(tmp_path, delete_fold_map=True)
    report = _generate(repo)
    assert report.readiness_status == "blocked"
    assert report.blocker_code == "unknown_required_input"


def phase_failed(phase: object) -> list[object]:
    """Return failed checks of one phase result."""

    return list(getattr(phase, "failed_checks"))


def test_tampered_label_payload_blocks(tmp_path: Path) -> None:
    """A payload that drifts from its pinned identity must block."""

    repo = build_fixture_repo(tmp_path, tamper_label_payload=True)
    report = _generate(repo)
    assert report.readiness_status == "blocked"
    assert report.blocker_code == "label_sot_invalid"
    labels = next(
        phase for phase in report.phase_statuses if str(phase.phase) == "labels_ready"
    )
    failed_ids = {check.check_id for check in labels.failed_checks}
    assert "label_sot_parquet_sha256" in failed_ids
    assert "label_sot_row_fingerprint" in failed_ids


def test_reviewed_entrypoint_with_pull_j_row_blocks(tmp_path: Path) -> None:
    """Pull J rows in the reviewed entrypoint must block readiness."""

    repo = build_fixture_repo(tmp_path, reviewed_includes_pull_j=True)
    report = _generate(repo)
    assert report.readiness_status == "blocked"
    assert report.blocker_code == "label_sot_invalid"
    labels = next(
        phase for phase in report.phase_statuses if str(phase.phase) == "labels_ready"
    )
    failed_ids = {check.check_id for check in labels.failed_checks}
    assert "reviewed_no_pull_j_rows" in failed_ids


def test_dirty_gate_rename_attributes_source_path(tmp_path: Path) -> None:
    """Renames out of the gate set must still block on the source path."""

    def rename_git(args: list[str]) -> str:
        return "R  dev/ml_lab/catalog/label_surfaces.yaml -> dev/elsewhere/x.yaml\n"

    repo = build_fixture_repo(tmp_path)
    report = _generate(repo, git_runner=rename_git)
    assert report.readiness_status == "blocked"
    assert report.blocker_code == "dirty_current_pointer"
    states = {state.path: state.state for state in report.repo_state}
    assert states["dev/ml_lab/catalog/label_surfaces.yaml"] == "renamed"
    assert "dev/ml_lab/catalog" not in {
        path for path, state in states.items() if state == "clean"
    }


def test_validators_skipped_caps_at_local_only(tmp_path: Path) -> None:
    """Skipping the validator gate must never yield canon readiness."""

    repo = build_fixture_repo(tmp_path)
    report = _generate(repo, run_validators=False)
    assert report.readiness_status == "local_only"
    assert report.readiness_basis == "local_only"
    assert "validator gate was skipped" in report.one_line_blocker


def test_consumed_pointer_with_mistyped_scope_blocks(tmp_path: Path) -> None:
    """A consumed pointer outside the family/scope selection must block."""

    repo = build_fixture_repo(tmp_path)
    pointers_path = repo / "dev/ml_lab/catalog/current_ml_lab_pointers.yaml"
    payload = yaml.safe_load(pointers_path.read_text(encoding="utf-8"))
    for entry in payload["entries"]:
        if entry["surface_id"] == "current_ptr_stage2_buyside_modelling_label_sot":
            entry["semantics"]["scope"] = "ah_oo"
    pointers_path.write_text(yaml.safe_dump(payload, sort_keys=False))
    report = _generate(repo)
    assert report.readiness_status == "blocked"
    assert report.blocker_code == "unknown_required_input"
    pointer_phase = next(
        phase
        for phase in report.phase_statuses
        if str(phase.phase) == "current_pointers_resolved"
    )
    failed_ids = {check.check_id for check in pointer_phase.failed_checks}
    assert (
        "current_ptr_stage2_buyside_modelling_label_sot__in_family_scope" in failed_ids
    )


def test_pointer_missing_refers_blocks(tmp_path: Path) -> None:
    """A pointer without registry binding or an explicit waiver must block."""

    repo = build_fixture_repo(tmp_path)
    pointers_path = repo / "dev/ml_lab/catalog/current_ml_lab_pointers.yaml"
    payload = yaml.safe_load(pointers_path.read_text(encoding="utf-8"))
    for entry in payload["entries"]:
        if entry["surface_id"] == "current_ptr_stage2_buyside_modelling_label_sot":
            del entry["semantics"]["refers_surface_id"]
    pointers_path.write_text(yaml.safe_dump(payload, sort_keys=False))
    report = _generate(repo)
    assert report.readiness_status == "blocked"
    assert report.blocker_code == "unknown_required_input"
