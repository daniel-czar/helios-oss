"""Report-shape and check-mode tests for the ML-lab readiness layer."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from dev.ml_lab.lib.readiness_checks import check_prompt_text, check_run_root
from dev.ml_lab.lib.readiness_resolver import (
    SealedAccessError,
    SealedPathGuard,
    load_current_pointers,
    load_registry_index,
    sealed_dataset_roots,
)
from dev.ml_lab.scripts.ml_lab_readiness import (
    generate_readiness_report,
    main as readiness_main,
    update_report_pointer,
    write_report_artifacts,
)
from tests.ml_lab.test_ml_lab_readiness import (
    CLEAN_GIT,
    SEALED_ROOT_REL,
    _generate,
    build_fixture_repo,
    stub_validators_ok,
)

EXPECTED_PHASES = [
    "current_pointers_resolved",
    "labels_ready",
    "target_compatible",
    "features_ready",
    "denominator_and_folds_ready",
    "prompt_contract_ready",
]


def test_first_screen_shape(tmp_path: Path) -> None:
    """The first screen must follow the blueprint field order and shape."""

    repo = build_fixture_repo(tmp_path)
    report = _generate(repo)
    screen = report.first_screen_markdown()
    lines = screen.splitlines()
    assert lines[0] == "readiness_status: ready_for_ah_oof_diagnostic_prompt"
    assert lines[1] == "blocker_code: none"
    assert lines[2].startswith("one_line_blocker:")
    assert lines[3].startswith("contract_snapshot_id:")
    assert lines[4].startswith("next_safe_command:")
    assert "authorized_actions:" in screen
    assert "forbidden_actions:" in screen
    assert "paste_ready_lane_contract:" in screen
    assert "readiness_basis: canon_clean_checkout" in screen


def test_all_dag_phases_present_in_report(tmp_path: Path) -> None:
    """All six model-bundle DAG phases must appear, in order."""

    repo = build_fixture_repo(tmp_path)
    report = _generate(repo)
    observed = [str(phase.phase) for phase in report.phase_statuses]
    assert observed == EXPECTED_PHASES
    assert all(str(phase.status) == "pass" for phase in report.phase_statuses)


def test_report_json_round_trips(tmp_path: Path) -> None:
    """The report payload must be JSON-serializable and self-consistent."""

    repo = build_fixture_repo(tmp_path)
    report = _generate(repo)
    payload = json.loads(json.dumps(report.as_dict()))
    assert payload["readiness_status"] == "ready_for_ah_oof_diagnostic_prompt"
    assert payload["contract_snapshot_id"] == report.contract_snapshot_id
    assert len(payload["denominator_matrix"]) == 4
    assert payload["access_audit"]["no_pull_j_row_level_reads"] is True


def test_lane_contract_block_names_current_inputs(tmp_path: Path) -> None:
    """The paste-ready lane contract must carry the resolved inputs."""

    repo = build_fixture_repo(tmp_path)
    report = _generate(repo)
    block = report.prompt_contract_block
    assert "label_sot_id: stage2_buyside_modelling_label_sot_v1" in block
    assert "pull_i_boundary: dev_validation_only_no_AH_training_or_scoring" in block
    assert "pull_j_boundary: sealed_no_row_level_access" in block
    assert (
        "embedded_target_forbidden_use: "
        "supervised_training_target_without_registered_target_surface" in block
    )
    assert "fold_scaffold_rows: 2" in block
    assert "fixture authorized action" in block


def test_check_prompt_flags_stale_references(tmp_path: Path) -> None:
    """Prompts referencing superseded surfaces must be flagged."""

    repo = build_fixture_repo(tmp_path)
    registry = load_registry_index(repo / "dev/ml_lab/catalog")
    stale_text = (
        "Use stage2_buyside_all_reviewed_labels_v1 as the reviewed labels\n"
        "and join against the modelling SOT.\n"
    )
    findings = check_prompt_text(stale_text, registry)
    assert len(findings) == 1
    assert findings[0].token == "stage2_buyside_all_reviewed_labels_v1"
    assert findings[0].line_number == 1

    clean_text = "Use stage2_buyside_all_reviewed_labels_v2 as provenance.\n"
    assert check_prompt_text(clean_text, registry) == []


def test_check_run_root_validates_lane_dependency(tmp_path: Path) -> None:
    """Lane run roots must satisfy the minimum dependency contract."""

    guard = SealedPathGuard([])
    run_root = tmp_path / "lane_run"
    run_root.mkdir()
    manifest = {
        "status": "complete",
        "lane_status": "contract_clean_pass",
        "adversarial_review_status": "pass",
        "label_sot_row_fingerprint": "fp_current",
        "access_audit": {
            "pull_j_row_level_reads": 0,
            "pull_i_training_or_scoring": False,
        },
    }
    (run_root / "lane_run_manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    (run_root / "validation_summary.json").write_text(
        json.dumps({"overall_status": "pass"}), encoding="utf-8"
    )
    findings = check_run_root(run_root, guard, current_label_fingerprint="fp_current")
    assert findings == []

    stale = check_run_root(run_root, guard, current_label_fingerprint="fp_newer")
    assert [item.token for item in stale] == ["label_sot_row_fingerprint"]

    manifest["lane_status"] = "diagnostic_only"
    (run_root / "lane_run_manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    diagnostic = check_run_root(run_root, guard, current_label_fingerprint="fp_current")
    assert any(item.token == "lane_status" for item in diagnostic)


def test_check_run_root_missing_manifest_fails(tmp_path: Path) -> None:
    """A lane root without a manifest is not a usable dependency."""

    guard = SealedPathGuard([])
    run_root = tmp_path / "empty_lane"
    run_root.mkdir()
    findings = check_run_root(run_root, guard, current_label_fingerprint=None)
    assert [item.token for item in findings] == ["lane_run_manifest.json"]


def _write_lane_run(
    run_root: Path,
    access_audit: object,
) -> None:
    """Write an otherwise-clean lane run root with one access audit."""

    run_root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "status": "complete",
        "lane_status": "contract_clean_pass",
        "adversarial_review_status": "pass",
        "label_sot_row_fingerprint": "fp_current",
        "access_audit": access_audit,
    }
    if access_audit is None:
        del manifest["access_audit"]
    (run_root / "lane_run_manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    (run_root / "validation_summary.json").write_text(
        json.dumps({"overall_status": "pass"}), encoding="utf-8"
    )


def test_check_run_root_audit_with_forbidden_values_fails(tmp_path: Path) -> None:
    """An audit recording Pull J reads or Pull I scoring must fail."""

    guard = SealedPathGuard([])
    run_root = tmp_path / "contaminated_lane"
    _write_lane_run(
        run_root,
        {"pull_j_row_level_reads": 7, "pull_i_scoring": True},
    )
    findings = check_run_root(run_root, guard, current_label_fingerprint="fp_current")
    tokens = [item.token for item in findings]
    assert "pull_j_row_level_reads" in tokens
    assert "pull_i_scoring" in tokens


def test_check_run_root_audit_must_cover_both_boundaries(tmp_path: Path) -> None:
    """An audit proving only one boundary must fail closed on the other."""

    guard = SealedPathGuard([])
    run_root = tmp_path / "half_proven_lane"
    _write_lane_run(run_root, {"pull_j_row_level_reads": 0})
    findings = check_run_root(run_root, guard, current_label_fingerprint="fp_current")
    assert any(
        item.token == "access_audit" and "Pull I" in item.reason for item in findings
    )


def test_check_run_root_audit_unknown_shape_fails_closed(tmp_path: Path) -> None:
    """Unrecognized audit value shapes must fail closed, not pass."""

    guard = SealedPathGuard([])
    stringly_lane = tmp_path / "stringly_lane"
    _write_lane_run(
        stringly_lane,
        {
            "pull_j_row_level_reads": "none",
            "no_pull_i_training_or_scoring": True,
        },
    )
    findings = check_run_root(
        stringly_lane, guard, current_label_fingerprint="fp_current"
    )
    assert any(item.token == "pull_j_row_level_reads" for item in findings)

    non_mapping_lane = tmp_path / "non_mapping_lane"
    _write_lane_run(non_mapping_lane, "clean")
    findings = check_run_root(
        non_mapping_lane, guard, current_label_fingerprint="fp_current"
    )
    assert any(item.token == "access_audit" for item in findings)


def test_check_run_root_audit_file_values_are_inspected(tmp_path: Path) -> None:
    """A sidecar access_audit.json must be value-checked, not just stat-ed."""

    guard = SealedPathGuard([])
    run_root = tmp_path / "sidecar_lane"
    _write_lane_run(run_root, None)
    audit_path = run_root / "access_audit.json"
    audit_path.write_text(
        json.dumps(
            {
                "no_pull_j_row_level_reads": False,
                "no_pull_i_training_or_scoring": True,
            }
        ),
        encoding="utf-8",
    )
    findings = check_run_root(run_root, guard, current_label_fingerprint="fp_current")
    assert any(item.token == "no_pull_j_row_level_reads" for item in findings)

    audit_path.write_text("{not json", encoding="utf-8")
    findings = check_run_root(run_root, guard, current_label_fingerprint="fp_current")
    assert any(
        item.token == "access_audit" and "JSON" in item.reason for item in findings
    )


def test_check_run_root_audit_case_variant_violations_fail(tmp_path: Path) -> None:
    """Case-variant Pull I/J violation fields must still be inspected."""

    guard = SealedPathGuard([])
    run_root = tmp_path / "case_evasion_lane"
    _write_lane_run(
        run_root,
        {
            "no_pull_j_row_level_reads": True,
            "no_pull_i_training_or_scoring": True,
            "Pull_J_rows_actually_read": 9999,
            "PULL_I_scoring_runs": 42,
        },
    )
    findings = check_run_root(run_root, guard, current_label_fingerprint="fp_current")
    tokens = [item.token for item in findings]
    assert "Pull_J_rows_actually_read" in tokens
    assert "PULL_I_scoring_runs" in tokens


def test_check_run_root_audit_substring_keys_do_not_prove(tmp_path: Path) -> None:
    """Coincidental substrings like pull_jobs must not prove a boundary."""

    guard = SealedPathGuard([])
    run_root = tmp_path / "substring_lane"
    _write_lane_run(
        run_root,
        {"pull_jobs": 0, "pull_index": 0, "sealed_rows_read": 5000},
    )
    findings = check_run_root(run_root, guard, current_label_fingerprint="fp_current")
    assert any(
        item.token == "access_audit" and "Pull J" in item.reason for item in findings
    )
    assert any(
        item.token == "access_audit" and "Pull I" in item.reason for item in findings
    )


def test_check_run_root_audit_requires_canonical_proof_fields(
    tmp_path: Path,
) -> None:
    """Clean but non-canonical fields must not count as boundary proof."""

    guard = SealedPathGuard([])
    run_root = tmp_path / "noncanonical_lane"
    _write_lane_run(
        run_root,
        {"pull_j_touch_count": 0, "pull_i_scoring_runs": 0},
    )
    findings = check_run_root(run_root, guard, current_label_fingerprint="fp_current")
    assert not any(item.token == "pull_j_touch_count" for item in findings)
    assert not any(item.token == "pull_i_scoring_runs" for item in findings)
    assert any(
        item.token == "access_audit" and "Pull J" in item.reason for item in findings
    )
    assert any(
        item.token == "access_audit" and "Pull I" in item.reason for item in findings
    )


def test_check_run_root_accepts_report_shaped_audit(tmp_path: Path) -> None:
    """The readiness report's own access-audit shape must be accepted."""

    guard = SealedPathGuard([])
    run_root = tmp_path / "report_shaped_lane"
    _write_lane_run(
        run_root,
        {
            "sealed_roots": ["/sealed/root"],
            "sealed_touch_attempts": [],
            "touched_event_count": 3,
            "touched_unique_path_count": 2,
            "no_pull_j_row_level_reads": True,
            "no_pull_i_training_or_scoring": True,
        },
    )
    findings = check_run_root(run_root, guard, current_label_fingerprint="fp_current")
    assert findings == []


def test_cli_check_prompt_refuses_sealed_prompt_path(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``--check-prompt`` under a sealed root must be refused unread."""

    repo = build_fixture_repo(tmp_path)
    sealed_prompt = repo / SEALED_ROOT_REL / "prompt.md"
    sealed_prompt.write_text("clean prompt text\n", encoding="utf-8")
    exit_code = readiness_main(
        ["current", "--repo-root", str(repo), "--check-prompt", str(sealed_prompt)]
    )
    captured = capsys.readouterr()
    assert exit_code == 2
    assert "sealed" in captured.err
    assert "check-prompt pass" not in captured.out


def test_cli_check_prompt_exit_codes_outside_sealed_roots(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``--check-prompt`` keeps its pass/fail exit codes for allowed paths."""

    repo = build_fixture_repo(tmp_path)
    clean_prompt = tmp_path / "clean_prompt.md"
    clean_prompt.write_text(
        "Use stage2_buyside_all_reviewed_labels_v2 as provenance.\n",
        encoding="utf-8",
    )
    assert (
        readiness_main(
            ["current", "--repo-root", str(repo), "--check-prompt", str(clean_prompt)]
        )
        == 0
    )
    stale_prompt = tmp_path / "stale_prompt.md"
    stale_prompt.write_text(
        "Use stage2_buyside_all_reviewed_labels_v1 as provenance.\n",
        encoding="utf-8",
    )
    assert (
        readiness_main(
            ["current", "--repo-root", str(repo), "--check-prompt", str(stale_prompt)]
        )
        == 1
    )
    capsys.readouterr()


def test_cli_pointers_override_under_sealed_root_is_refused(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``--pointers`` under a sealed root must be refused before reading."""

    repo = build_fixture_repo(tmp_path)
    canonical = repo / "dev/ml_lab/catalog/current_ml_lab_pointers.yaml"
    sealed_pointers = repo / SEALED_ROOT_REL / "pointers.yaml"
    sealed_pointers.write_bytes(canonical.read_bytes())
    clean_prompt = tmp_path / "clean_prompt.md"
    clean_prompt.write_text("nothing stale here\n", encoding="utf-8")
    exit_code = readiness_main(
        [
            "current",
            "--repo-root",
            str(repo),
            "--pointers",
            str(sealed_pointers),
            "--check-prompt",
            str(clean_prompt),
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == 2
    assert "sealed" in captured.err


def test_generate_report_refuses_sealed_pointers_path(tmp_path: Path) -> None:
    """The library entrypoint must refuse a sealed pointer registry path."""

    repo = build_fixture_repo(tmp_path)
    canonical = repo / "dev/ml_lab/catalog/current_ml_lab_pointers.yaml"
    sealed_pointers = repo / SEALED_ROOT_REL / "current_ml_lab_pointers.yaml"
    sealed_pointers.write_bytes(canonical.read_bytes())
    with pytest.raises(SealedAccessError):
        generate_readiness_report(
            repo_root=repo,
            pointers_path=sealed_pointers,
            family="stage2_buyside",
            scope="ah_oof",
            allow_local=False,
            run_validators=True,
            git_runner=CLEAN_GIT,
            validator_runner=stub_validators_ok,
        )


def test_write_report_artifacts_refuses_sealed_targets(tmp_path: Path) -> None:
    """Sealed output roots and override targets must refuse all writes."""

    repo = build_fixture_repo(tmp_path)
    report = _generate(repo)
    pointers = load_current_pointers(
        repo / "dev/ml_lab/catalog/current_ml_lab_pointers.yaml"
    )
    registry = load_registry_index(repo / "dev/ml_lab/catalog")
    guard = SealedPathGuard(sealed_dataset_roots(pointers, registry, repo))

    sealed_output_root = repo / SEALED_ROOT_REL / "reports"
    with pytest.raises(SealedAccessError):
        write_report_artifacts(
            report,
            output_root=sealed_output_root,
            family="stage2_buyside",
            summary_json=None,
            prompt_block_path=None,
            guard=guard,
        )
    assert not sealed_output_root.exists()

    safe_output_root = tmp_path / "safe_out"
    with pytest.raises(SealedAccessError):
        write_report_artifacts(
            report,
            output_root=safe_output_root,
            family="stage2_buyside",
            summary_json=repo / SEALED_ROOT_REL / "summary.json",
            prompt_block_path=None,
            guard=guard,
        )
    with pytest.raises(SealedAccessError):
        write_report_artifacts(
            report,
            output_root=safe_output_root,
            family="stage2_buyside",
            summary_json=None,
            prompt_block_path=repo / SEALED_ROOT_REL / "lane_contract.md",
            guard=guard,
        )
    assert not safe_output_root.exists()
    assert not (repo / SEALED_ROOT_REL / "summary.json").exists()
    assert not (repo / SEALED_ROOT_REL / "lane_contract.md").exists()


def test_cli_check_run_root_under_sealed_root_is_refused(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``--check-run-root`` under a sealed root must be refused unread."""

    repo = build_fixture_repo(tmp_path)
    sealed_lane = repo / SEALED_ROOT_REL / "lane_run"
    exit_code = readiness_main(
        ["current", "--repo-root", str(repo), "--check-run-root", str(sealed_lane)]
    )
    captured = capsys.readouterr()
    assert exit_code == 2
    assert "sealed" in captured.err


def test_registry_loads_refuse_sealed_symlinks(tmp_path: Path) -> None:
    """A catalog registry symlinked into the sealed root must be refused."""

    repo = build_fixture_repo(tmp_path)
    catalog = repo / "dev/ml_lab/catalog"
    sealed_registry = repo / SEALED_ROOT_REL / "sidecar_surfaces.yaml"
    sealed_registry.write_text(
        "catalog_kind: sidecar_surfaces\nentries: []\n", encoding="utf-8"
    )
    (catalog / "sidecar_surfaces.yaml").symlink_to(sealed_registry)

    floor_guard = SealedPathGuard([repo / SEALED_ROOT_REL])
    with pytest.raises(SealedAccessError):
        load_registry_index(catalog, guard=floor_guard)
    with pytest.raises(SealedAccessError):
        _generate(repo)


def test_update_report_pointer_refuses_sealed_registry(tmp_path: Path) -> None:
    """The report-pointer rewrite must respect the sealed-path guard."""

    repo = build_fixture_repo(tmp_path)
    report = _generate(repo)
    contrived_guard = SealedPathGuard([repo / "dev/ml_lab/catalog"])
    artifact_paths = {
        "markdown": tmp_path / "report.md",
        "json": tmp_path / "report.json",
        "contract": tmp_path / "contract.md",
    }
    with pytest.raises(SealedAccessError):
        update_report_pointer(
            repo,
            report,
            artifact_paths,
            producing_command="test",
            guard=contrived_guard,
        )


def test_contract_snapshot_id_tracks_scope_contract_edits(tmp_path: Path) -> None:
    """Scope-contract semantic edits must change the contract snapshot id."""

    repo = build_fixture_repo(tmp_path)
    baseline = _generate(repo)
    assert _generate(repo).contract_snapshot_id == baseline.contract_snapshot_id

    pointers_path = repo / "dev/ml_lab/catalog/current_ml_lab_pointers.yaml"
    payload = yaml.safe_load(pointers_path.read_text(encoding="utf-8"))
    for entry in payload["entries"]:
        if entry["surface_id"] == "current_ptr_stage2_buyside_ah_oof_scope_contract":
            entry["semantics"]["authorized_actions"] = [
                "edited fixture authorized action"
            ]
    pointers_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    edited = _generate(repo)
    assert edited.readiness_status == "ready_for_ah_oof_diagnostic_prompt"
    assert edited.contract_snapshot_id != baseline.contract_snapshot_id


def test_contract_snapshot_id_tracks_registry_file_content(tmp_path: Path) -> None:
    """Catalog registry file edits must change the contract snapshot id."""

    repo = build_fixture_repo(tmp_path)
    baseline = _generate(repo).contract_snapshot_id

    registry_path = repo / "dev/ml_lab/catalog/label_surfaces.yaml"
    payload = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    payload["description"] = "edited fixture description"
    registry_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    edited = _generate(repo)
    assert edited.readiness_status == "ready_for_ah_oof_diagnostic_prompt"
    assert edited.contract_snapshot_id != baseline
