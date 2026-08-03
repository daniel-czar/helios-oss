#!/usr/bin/env python3
"""ML-lab readiness CLI.

Resolves current Stage 2 pointers, runs fail-closed live payload checks,
and emits a scoped readiness report plus a paste-ready modelling-lane
contract block.

Usage:
    .venv/bin/python dev/ml_lab/scripts/ml_lab_readiness.py current \
        --write-prompt-block /tmp/stage2_lane_contract.md

``current`` is the low-friction alias for
``model --family stage2_buyside --scope ah_oof``.

The top-level ``readiness_status`` vocabulary is closed:
``ready_for_ah_oof_diagnostic_prompt | blocked | stale | local_only``.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, TypeAlias

import yaml  # type: ignore[import-untyped]

from dev.ml_lab.lib.readiness_checks import (
    ReadinessContext,
    build_denominator_matrix,
    check_prompt_text,
    check_run_root,
    compose_split_boundaries,
    features_phase,
    folds_phase,
    guarded_sha256,
    labels_phase,
    resolve_pointers_phase,
    target_phase,
)
from dev.ml_lab.lib.readiness_contracts import (
    BlockerCode,
    JsonValue,
    PhaseName,
    PhaseResult,
    PhaseStatus,
    ReadinessBasis,
    ReadinessReport,
    ReadinessStatus,
    contract_snapshot_id,
    jsonify,
)
from dev.ml_lab.lib.readiness_resolver import (
    REGISTRY_FILES,
    SEALED_DATASET_FLOOR,
    CurrentPointers,
    GitRunner,
    ReadinessResolverError,
    RegistryIndex,
    SealedAccessError,
    SealedPathGuard,
    load_current_pointers,
    load_registry_index,
    resolve_repo_state,
    sealed_dataset_roots,
)

ValidatorRunner: TypeAlias = Callable[[Path], dict[str, "JsonValue"]]

DEFAULT_FAMILY = "stage2_buyside"
DEFAULT_SCOPE = "ah_oof"
DEFAULT_OUTPUT_ROOT = Path(
    os.environ.get("ML_LAB_OUTPUT_ROOT", "dev/local/ml_lab_readiness_runs")
)
POINTER_FILE_RELATIVE = Path("dev/ml_lab/catalog/current_ml_lab_pointers.yaml")
REPORTS_FILE_RELATIVE = Path("dev/ml_lab/catalog/latest_readiness_reports.yaml")

POINTER_LABEL_SOT = "current_ptr_stage2_buyside_modelling_label_sot"
POINTER_REVIEWED = "current_ptr_stage2_buyside_reviewed_label_entrypoint"
POINTER_EMBEDDED_TARGET = "current_ptr_stage2_buyside_embedded_t3_target"
POINTER_FULL_TARGET = "current_ptr_stage2_buyside_full_target_surface"
POINTER_FEATURES = "current_ptr_stage2_buyside_feature_bundle"
POINTER_FOLDS = "current_ptr_stage2_buyside_fold_scaffold"
POINTER_DIRTY_GATE = "current_ptr_repo_dirty_gate"
POINTER_SCOPE_CONTRACT = "current_ptr_stage2_buyside_ah_oof_scope_contract"

NEXT_SAFE_COMMANDS: dict[BlockerCode, str] = {
    BlockerCode.DIRTY_CURRENT_POINTER: (
        "Clean or commit the current pointer changes, then rerun pre-checks."
    ),
    BlockerCode.FULL_TARGET_SURFACE_MISSING: (
        "Register an A-H-only target slice or safe filtered target proof "
        "with lineage."
    ),
    BlockerCode.TARGET_LINEAGE_MISSING: (
        "Rebuild or re-pin the target surface against the current label SOT."
    ),
    BlockerCode.LABEL_SOT_INVALID: (
        "Rerun validate_label_sot.py --profile full_sot and reconcile the "
        "label SOT contract."
    ),
    BlockerCode.FEATURE_CONTRACT_INVALID: (
        "Reconcile the feature model input and allowlist against "
        "feature_surfaces.yaml."
    ),
    BlockerCode.FOLD_CONTRACT_INVALID: (
        "Rebuild or re-pin the fold scaffold against the lane denominator."
    ),
    BlockerCode.PULL_J_ACCESS_VIOLATION: (
        "Remove the Pull J access path; Pull J remains sealed."
    ),
    BlockerCode.UNKNOWN_REQUIRED_INPUT: (
        "Fix the failing pointer or registry contract, then rerun validators."
    ),
}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments."""

    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("current", "Low-friction alias for the Stage 2 A-H OOF report."),
        ("model", "Model-bundle readiness for one family/scope."),
    ):
        sub = subparsers.add_parser(name, help=help_text)
        sub.add_argument("--family", default=DEFAULT_FAMILY)
        sub.add_argument("--scope", default=DEFAULT_SCOPE)
        sub.add_argument("--repo-root", type=Path, default=Path("."))
        sub.add_argument(
            "--pointers",
            type=Path,
            default=None,
            help="Override the current pointer registry path.",
        )
        sub.add_argument(
            "--output-root",
            type=Path,
            default=DEFAULT_OUTPUT_ROOT,
            help="Root directory for generated readiness reports.",
        )
        sub.add_argument("--write-prompt-block", type=Path, default=None)
        sub.add_argument("--summary-json", type=Path, default=None)
        sub.add_argument("--check-prompt", type=Path, default=None)
        sub.add_argument("--check-run-root", type=Path, default=None)
        sub.add_argument(
            "--allow-local",
            action="store_true",
            help=(
                "Operator-approved local research mode: downgrades a dirty "
                "checkout from blocked to local_only. Never canon."
            ),
        )
        sub.add_argument(
            "--no-subprocess-validators",
            action="store_true",
            help="Skip catalog/spec subprocess validators (tests only).",
        )
        sub.add_argument(
            "--update-report-pointer",
            action="store_true",
            help=(
                "Rewrite latest_readiness_reports.yaml with this report; "
                "dirties the catalog until committed."
            ),
        )
        sub.add_argument(
            "--fail-on-not-ready",
            action="store_true",
            help="Exit non-zero unless readiness_status is the ready status.",
        )
    return parser.parse_args(argv)


def run_subprocess_validators(repo_root: Path) -> dict[str, JsonValue]:
    """Run the existing catalog and spec validators as gates."""

    results: dict[str, JsonValue] = {}
    commands = {
        "catalog_validator": [
            sys.executable,
            "dev/ml_lab/scripts/validate_ml_lab_catalog.py",
        ],
        "spec_validator": [
            sys.executable,
            "dev/ml_lab/scripts/validate_specs.py",
        ],
    }
    for name, command in commands.items():
        completed = subprocess.run(
            command,
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=300,
            env={"PYTHONPATH": ".", "PATH": "/usr/bin:/bin"},
            check=False,
        )
        results[name] = {
            "command": " ".join(command[1:]),
            "returncode": completed.returncode,
            "stdout_tail": completed.stdout.strip()[-500:],
            "stderr_tail": completed.stderr.strip()[-500:],
        }
    return results


def generate_readiness_report(
    *,
    repo_root: Path,
    pointers_path: Path,
    family: str,
    scope: str,
    allow_local: bool,
    run_validators: bool,
    git_runner: GitRunner | None = None,
    validator_runner: ValidatorRunner | None = None,
) -> ReadinessReport:
    """Generate one model-bundle readiness report.

    Args:
        repo_root: Repository root.
        pointers_path: Path to ``current_ml_lab_pointers.yaml``.
        family: Pointer family, for example ``stage2_buyside``.
        scope: Readiness scope, for example ``ah_oof``.
        allow_local: Operator-approved local research mode.
        run_validators: Whether to run the catalog/spec validator gate.
            When skipped, the report can never claim canon readiness; the
            best reachable status is ``local_only``.
        git_runner: Optional injectable git runner for tests.
        validator_runner: Optional injectable validator gate for tests;
            defaults to the subprocess validators.

    Returns:
        ReadinessReport: The composed report.

    Raises:
        SealedAccessError: If ``pointers_path`` itself sits under a sealed
            dataset root. The hardcoded sealed floor is enforced before
            the registry is read; catalog-declared sealed roots are
            re-checked immediately after the full guard is constructed.
    """

    floor_guard = SealedPathGuard(
        [repo_root / relative for relative in SEALED_DATASET_FLOOR]
    )
    floor_guard.ensure_allowed(pointers_path)
    pointers = load_current_pointers(pointers_path)
    registry = load_registry_index(repo_root / "dev/ml_lab/catalog", guard=floor_guard)
    guard = SealedPathGuard(sealed_dataset_roots(pointers, registry, repo_root))
    guard.ensure_allowed(pointers_path)
    context = ReadinessContext(guard=guard, repo_root=repo_root)

    dirty_gate = pointers.get(POINTER_DIRTY_GATE)
    dirty_paths = sorted(dirty_gate.paths.values()) if dirty_gate else []
    repo_state = resolve_repo_state(
        repo_root,
        dirty_paths,
        git_runner=git_runner,
    )
    dirty_entries = [state for state in repo_state if state.state != "clean"]

    validation_results: dict[str, JsonValue] = {}
    validators_failed = False
    if run_validators:
        runner = validator_runner or run_subprocess_validators
        validation_results = runner(repo_root)
        validators_failed = any(
            isinstance(result, dict) and result.get("returncode") != 0
            for result in validation_results.values()
        )
    else:
        validation_results = {
            "catalog_validator": "not_requested",
            "spec_validator": "not_requested",
        }

    phases: list[PhaseResult] = []
    sealed_violation: str | None = None
    pointer_phase = resolve_pointers_phase(
        pointers,
        registry,
        family=family,
        scope=scope,
        required_pointer_ids=(
            POINTER_DIRTY_GATE,
            POINTER_SCOPE_CONTRACT,
            "current_ptr_stage2_buyside_dataset_roles",
            POINTER_LABEL_SOT,
            POINTER_REVIEWED,
            POINTER_EMBEDDED_TARGET,
            POINTER_FEATURES,
            POINTER_FOLDS,
        ),
        optional_pointer_ids=(POINTER_FULL_TARGET,),
    )
    phases.append(pointer_phase)

    if pointer_phase.status in (PhaseStatus.PASS, PhaseStatus.STALE):
        try:
            phases.append(
                labels_phase(
                    pointers.require(POINTER_LABEL_SOT),
                    pointers.require(POINTER_REVIEWED),
                    context,
                )
            )
            phases.append(
                target_phase(
                    pointers.require(POINTER_EMBEDDED_TARGET),
                    pointers.get(POINTER_FULL_TARGET),
                    context,
                )
            )
            phases.append(features_phase(pointers.require(POINTER_FEATURES), context))
            fold_result = folds_phase(pointers.require(POINTER_FOLDS), context)
            denominator_cells, denominator_checks = build_denominator_matrix(context)
            failed_denominator = [
                check for check in denominator_checks if check.status == "fail"
            ]
            fold_result = PhaseResult(
                phase=fold_result.phase,
                status=(
                    PhaseStatus.BLOCKED if failed_denominator else fold_result.status
                ),
                blocker_code=(
                    BlockerCode.FOLD_CONTRACT_INVALID
                    if failed_denominator
                    else fold_result.blocker_code
                ),
                detail=(
                    failed_denominator[0].detail
                    if failed_denominator and fold_result.status == PhaseStatus.PASS
                    else fold_result.detail
                ),
                checks=tuple(fold_result.checks) + tuple(denominator_checks),
            )
            phases.append(fold_result)
        except SealedAccessError as exc:
            sealed_violation = str(exc)
            denominator_cells = []
        except ReadinessResolverError as exc:
            phases.append(
                PhaseResult(
                    phase=PhaseName.LABELS_READY,
                    status=PhaseStatus.BLOCKED,
                    blocker_code=BlockerCode.UNKNOWN_REQUIRED_INPUT,
                    detail=str(exc),
                )
            )
            denominator_cells = []
    else:
        denominator_cells = []

    computed_phase_names = {phase.phase for phase in phases}
    for phase_name in (
        PhaseName.LABELS_READY,
        PhaseName.TARGET_COMPATIBLE,
        PhaseName.FEATURES_READY,
        PhaseName.DENOMINATOR_AND_FOLDS_READY,
    ):
        if phase_name not in computed_phase_names:
            phases.append(
                PhaseResult(
                    phase=phase_name,
                    status=PhaseStatus.NOT_REQUESTED,
                    detail=(
                        "phase skipped: an earlier gate aborted the "
                        "payload-check pipeline"
                    ),
                )
            )

    status, basis, blocker, one_line = _compose_status(
        phases=phases,
        dirty=bool(dirty_entries),
        allow_local=allow_local,
        validators_failed=validators_failed,
        validators_skipped=not run_validators,
        sealed_violation=sealed_violation,
    )

    prompt_phase = PhaseResult(
        phase=PhaseName.PROMPT_CONTRACT_READY,
        status=(
            PhaseStatus.PASS
            if status
            in (
                ReadinessStatus.READY_FOR_AH_OOF_DIAGNOSTIC_PROMPT,
                ReadinessStatus.LOCAL_ONLY,
            )
            else PhaseStatus.BLOCKED
        ),
        blocker_code=blocker,
        detail=(
            "paste-ready lane contract emitted"
            if status
            in (
                ReadinessStatus.READY_FOR_AH_OOF_DIAGNOSTIC_PROMPT,
                ReadinessStatus.LOCAL_ONLY,
            )
            else "upstream phases must pass before a lane contract is emitted"
        ),
    )
    phases.append(prompt_phase)

    scope_contract = pointers.get(POINTER_SCOPE_CONTRACT)
    authorized = (
        scope_contract.semantic_list("authorized_actions") if scope_contract else []
    )
    forbidden = (
        scope_contract.semantic_list("forbidden_actions") if scope_contract else []
    )

    # The snapshot id must move with every contract-bearing input — full
    # pointer semantics (including scope-contract action text), catalog
    # registry file content, payload identity proofs (hashes, fingerprints,
    # schema fingerprints), and validator outcomes — so a semantic edit
    # cannot hide behind unchanged payload hashes or a stale `updated` date.
    catalog_file_hashes: dict[str, JsonValue] = {
        "current_pointers": guarded_sha256(guard, pointers_path),
    }
    for registry_file_name in REGISTRY_FILES:
        registry_file = repo_root / "dev/ml_lab/catalog" / registry_file_name
        if guard.exists(registry_file):
            catalog_file_hashes[registry_file_name] = guarded_sha256(
                guard, registry_file
            )
    validation_digests: dict[str, JsonValue] = {
        name: (result.get("returncode") if isinstance(result, dict) else result)
        for name, result in validation_results.items()
    }
    snapshot_components: dict[str, JsonValue] = {
        "family": family,
        "scope": scope,
        "pointer_ids": jsonify(sorted(pointers.entries)),
        "pointer_entries": jsonify(
            {
                pointer.pointer_id: pointer.as_canonical_dict()
                for pointer in pointers.for_family_scope(family, scope)
            }
        ),
        "catalog_file_hashes": catalog_file_hashes,
        "payload_proofs": jsonify(
            {
                proof.pointer_id: {
                    "sha256": proof.sha256,
                    "rows": proof.rows,
                    "extra": proof.extra,
                }
                for proof in context.payload_proofs
            }
        ),
        "label_fingerprint": (
            context.label_summary.canonical_row_fingerprint
            if context.label_summary
            else None
        ),
        "validation_digests": validation_digests,
        "pointers_updated": pointers.updated,
    }
    snapshot = contract_snapshot_id(snapshot_components)

    report = ReadinessReport(
        family=family,
        scope=scope,
        generated_at_utc=datetime.now(timezone.utc).isoformat(),
        readiness_status=status,
        readiness_basis=basis,
        blocker_code=blocker,
        one_line_blocker=one_line,
        contract_snapshot_id=snapshot,
        next_safe_command=_next_safe_command(status, blocker),
        current_pointers={
            pointer.pointer_id: {
                "refers_surface_id": pointer.semantic_str("refers_surface_id"),
                "paths": dict(pointer.paths),
                "status": pointer.status,
            }
            for pointer in pointers.for_family_scope(family, scope)
        },
        phase_statuses=phases,
        split_boundaries=compose_split_boundaries(pointers),
        authorized_actions=authorized,
        forbidden_actions=forbidden,
        repo_state=repo_state,
        live_payload_checks=context.payload_proofs,
        validation_results=validation_results,
        stale_pointer_warnings=context.stale_warnings,
        blocked_reasons=[
            f"{phase.phase}: {phase.detail}"
            for phase in phases
            if phase.status == PhaseStatus.BLOCKED
        ]
        + ([f"sealed access violation: {sealed_violation}"] if sealed_violation else [])
        + (
            [f"dirty current pointer paths: {len(dirty_entries)}"]
            if dirty_entries
            else []
        ),
        denominator_matrix=denominator_cells,
        next_actions=[_next_safe_command(status, blocker)],
        access_audit={
            "sealed_roots": guard.sealed_roots,
            "sealed_touch_attempts": ([sealed_violation] if sealed_violation else []),
            "touched_event_count": len(guard.touched_paths),
            "touched_unique_path_count": len(set(guard.touched_paths)),
            "no_pull_j_row_level_reads": sealed_violation is None,
            "no_pull_i_training_or_scoring": True,
        },
    )
    report.prompt_contract_block = build_prompt_contract_block(report, pointers)
    return report


def build_prompt_contract_block(
    report: ReadinessReport,
    pointers: CurrentPointers,
) -> str:
    """Build the paste-ready lane contract block from resolved pointers."""

    label = pointers.get(POINTER_LABEL_SOT)
    reviewed = pointers.get(POINTER_REVIEWED)
    embedded = pointers.get(POINTER_EMBEDDED_TARGET)
    features = pointers.get(POINTER_FEATURES)
    folds = pointers.get(POINTER_FOLDS)
    scope_contract = pointers.get(POINTER_SCOPE_CONTRACT)

    lines: list[str] = [
        f"readiness_status: {report.readiness_status}",
        f"readiness_basis: {report.readiness_basis}",
        f"blocker_code: {report.blocker_code}",
        f"blocker_detail: {report.one_line_blocker or 'none'}",
        f"contract_snapshot_id: {report.contract_snapshot_id}",
        f"next_safe_action: {report.next_safe_command}",
        "",
        "validation_commands:",
    ]
    commands = (
        scope_contract.semantic_list("validation_commands") if scope_contract else []
    )
    lines.extend(f"- {command}" for command in commands)
    lines.append("")
    lines.append("current_inputs:")
    if label is not None:
        lines.append(f"- label_sot_id: {label.semantic_str('refers_surface_id')}")
        lines.append(f"- label_sot_path: {label.paths.get('labels_parquet')}")
        lines.append(f"- label_sot_rows: {label.count_int('expected_rows')}")
        lines.append(f"- label_sot_artifact_id: {label.semantic_str('artifact_id')}")
        lines.append(
            "- label_sot_row_fingerprint: "
            f"{label.semantic_str('canonical_row_fingerprint')}"
        )
    if reviewed is not None:
        lines.append(
            "- reviewed_provenance_id: " f"{reviewed.semantic_str('refers_surface_id')}"
        )
        lines.append(
            f"- reviewed_provenance_path: {reviewed.paths.get('labels_parquet')}"
        )
    lines.append("- pull_i_boundary: dev_validation_only_no_AH_training_or_scoring")
    lines.append("- pull_j_boundary: sealed_no_row_level_access")
    if embedded is not None:
        lines.append(
            f"- embedded_target_pointer_id: {embedded.semantic_str('pointer_id') or embedded.pointer_id}"
        )
        lines.append(
            f"- embedded_target_column: {embedded.semantic_str('target_column')}"
        )
        lines.append(
            "- embedded_target_valid_count: "
            f"{embedded.count_int('target_valid_count')}"
        )
        lines.append(
            "- embedded_target_allowed_use: "
            + ", ".join(embedded.semantic_list("allowed_use"))
        )
        lines.append(
            "- embedded_target_forbidden_use: "
            + ", ".join(embedded.semantic_list("forbidden_use"))
        )
    if features is not None:
        lines.append(
            f"- feature_surface_id: {features.semantic_str('refers_surface_id')}"
        )
        lines.append(
            f"- feature_input_path: {features.paths.get('model_input_ah_parquet')}"
        )
        lines.append(f"- feature_allowlist_path: {features.paths.get('allowlist_csv')}")
        lines.append(
            "- feature_allowlist_count: "
            f"{features.count_int('expected_trainable_columns')}"
        )
    if folds is not None:
        lines.append(f"- fold_scaffold_id: {folds.semantic_str('refers_surface_id')}")
        lines.append(f"- fold_scaffold_path: {folds.paths.get('fold_map_parquet')}")
        lines.append(f"- fold_scaffold_rows: {folds.count_int('expected_rows')}")
        lines.append(f"- fold_count: {folds.count_int('expected_fold_count')}")
    lines.append("")
    lines.append("authorized_actions:")
    lines.extend(f"- {action}" for action in report.authorized_actions)
    lines.append("")
    lines.append("forbidden_actions:")
    lines.extend(f"- {action}" for action in report.forbidden_actions)
    lines.append("")
    output_root = (
        scope_contract.semantic_str("output_root_convention")
        if scope_contract
        else None
    )
    lines.append("output_root_convention:")
    lines.append(f"- {output_root or str(DEFAULT_OUTPUT_ROOT / '<id>_<lane_slug>')}")
    lines.append("")
    lines.append("required_closeout_artifacts:")
    closeout = (
        scope_contract.semantic_list("required_closeout_artifacts")
        if scope_contract
        else []
    )
    lines.extend(f"- {artifact}" for artifact in closeout)
    return "\n".join(lines) + "\n"


def write_report_artifacts(
    report: ReadinessReport,
    *,
    output_root: Path,
    family: str,
    summary_json: Path | None,
    prompt_block_path: Path | None,
    guard: SealedPathGuard,
) -> dict[str, Path]:
    """Write report artifacts and return their paths.

    Every write target — the run directory, the report files, and the
    caller-provided ``--summary-json`` / ``--write-prompt-block`` paths —
    is checked against the sealed roots before any directory or file is
    created, so report artifacts can never land under Pull J.

    Raises:
        SealedAccessError: If any write target sits under a sealed root;
            nothing is written in that case.
    """

    run_id = uuid.uuid4().hex[:16]
    run_dir = output_root / f"{run_id}_ml_lab_readiness"
    artifacts_dir = run_dir / "artifacts"
    markdown_path = run_dir / f"{run_id}_{family}_readiness_report.md"
    json_path = artifacts_dir / f"{family}_readiness_report.json"
    contract_path = artifacts_dir / f"{family}_lane_contract.md"

    write_targets = [run_dir, artifacts_dir, markdown_path, json_path, contract_path]
    if summary_json is not None:
        write_targets.append(summary_json)
    if prompt_block_path is not None:
        write_targets.append(prompt_block_path)
    for target in write_targets:
        guard.ensure_allowed(target)

    artifacts_dir.mkdir(parents=True, exist_ok=True)
    markdown_path.write_text(report.full_markdown(), encoding="utf-8")
    json_path.write_text(
        json.dumps(report.as_dict(), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    contract_path.write_text(report.prompt_contract_block, encoding="utf-8")

    if summary_json is not None:
        summary_json.parent.mkdir(parents=True, exist_ok=True)
        summary_json.write_text(
            json.dumps(report.as_dict(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    if prompt_block_path is not None:
        prompt_block_path.parent.mkdir(parents=True, exist_ok=True)
        prompt_block_path.write_text(report.prompt_contract_block, encoding="utf-8")
    return {
        "run_dir": run_dir,
        "markdown": markdown_path,
        "json": json_path,
        "contract": contract_path,
    }


def update_report_pointer(
    repo_root: Path,
    report: ReadinessReport,
    artifact_paths: dict[str, Path],
    *,
    producing_command: str,
    guard: SealedPathGuard,
) -> Path:
    """Rewrite the latest-readiness-report pointer registry."""

    pointer_path = guard.ensure_allowed(repo_root / REPORTS_FILE_RELATIVE)
    raw: object = yaml.safe_load(pointer_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ReadinessResolverError(f"{pointer_path} must contain a mapping to update")
    payload: dict[str, JsonValue] = {str(key): value for key, value in raw.items()}
    payload["updated"] = datetime.now(timezone.utc).date().isoformat()
    entries = payload.get("entries")
    if not isinstance(entries, list) or not entries:
        raise ReadinessResolverError(f"{pointer_path} has no entries to update")
    entry = entries[0]
    if not isinstance(entry, dict):
        raise ReadinessResolverError(f"{pointer_path} entry must be a mapping")
    entry["paths"] = [
        {
            "kind": "latest_markdown_report",
            "path": str(artifact_paths["markdown"]),
            "storage_scope": "external_tooling",
            "exists": True,
            "required": False,
            "local_untracked": True,
        },
        {
            "kind": "latest_json_report",
            "path": str(artifact_paths["json"]),
            "storage_scope": "external_tooling",
            "exists": True,
            "required": False,
            "local_untracked": True,
        },
        {
            "kind": "latest_lane_contract",
            "path": str(artifact_paths["contract"]),
            "storage_scope": "external_tooling",
            "exists": True,
            "required": False,
            "local_untracked": True,
        },
    ]
    semantics = entry.get("semantics")
    semantics_map: dict[str, JsonValue] = (
        {str(key): value for key, value in semantics.items()}
        if isinstance(semantics, dict)
        else {}
    )
    semantics_map.update(
        {
            "contract_snapshot_id": report.contract_snapshot_id,
            "generated_at_utc": report.generated_at_utc,
            "readiness_status": str(report.readiness_status),
            "local_only": report.readiness_status == ReadinessStatus.LOCAL_ONLY,
            "producing_command": producing_command,
        }
    )
    entry["semantics"] = semantics_map
    pointer_path.write_text(
        yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return pointer_path


def _compose_status(
    *,
    phases: list[PhaseResult],
    dirty: bool,
    allow_local: bool,
    validators_failed: bool,
    validators_skipped: bool,
    sealed_violation: str | None,
) -> tuple[ReadinessStatus, ReadinessBasis, BlockerCode, str]:
    """Compose the top-level status per the readiness decision table."""

    if sealed_violation is not None:
        return (
            ReadinessStatus.BLOCKED,
            ReadinessBasis.BLOCKED,
            BlockerCode.PULL_J_ACCESS_VIOLATION,
            sealed_violation,
        )
    if dirty and not allow_local:
        return (
            ReadinessStatus.BLOCKED,
            ReadinessBasis.BLOCKED,
            BlockerCode.DIRTY_CURRENT_POINTER,
            "repo-scoped current pointer path set is dirty or untracked",
        )
    if validators_failed:
        return (
            ReadinessStatus.BLOCKED,
            ReadinessBasis.BLOCKED,
            BlockerCode.UNKNOWN_REQUIRED_INPUT,
            "catalog or spec subprocess validator failed",
        )
    blocked = [phase for phase in phases if phase.status == PhaseStatus.BLOCKED]
    if blocked:
        return (
            ReadinessStatus.BLOCKED,
            ReadinessBasis.BLOCKED,
            blocked[0].blocker_code,
            blocked[0].detail,
        )
    stale = [phase for phase in phases if phase.status == PhaseStatus.STALE]
    if stale:
        return (
            ReadinessStatus.STALE,
            ReadinessBasis.STALE_POINTER,
            BlockerCode.NONE,
            stale[0].detail,
        )
    if dirty and allow_local:
        return (
            ReadinessStatus.LOCAL_ONLY,
            ReadinessBasis.LOCAL_ONLY,
            BlockerCode.NONE,
            "dirty checkout downgraded to local_only by operator approval",
        )
    if validators_skipped:
        return (
            ReadinessStatus.LOCAL_ONLY,
            ReadinessBasis.LOCAL_ONLY,
            BlockerCode.NONE,
            "catalog/spec validator gate was skipped; canon readiness is "
            "not claimable without it",
        )
    return (
        ReadinessStatus.READY_FOR_AH_OOF_DIAGNOSTIC_PROMPT,
        ReadinessBasis.CANON_CLEAN_CHECKOUT,
        BlockerCode.NONE,
        "",
    )


def _next_safe_command(
    status: ReadinessStatus,
    blocker: BlockerCode,
) -> str:
    """Return the copy-paste next safe action for the first screen."""

    if status == ReadinessStatus.READY_FOR_AH_OOF_DIAGNOSTIC_PROMPT:
        return (
            "Draft or run a bounded A-H OOF diagnostic lane using only the "
            "inputs in the lane contract block."
        )
    if status == ReadinessStatus.LOCAL_ONLY:
        return (
            "Run local research only; put readiness_basis: local_only in "
            "every lane manifest."
        )
    if status == ReadinessStatus.STALE:
        return "Reconcile the pointer layer before modelling."
    return NEXT_SAFE_COMMANDS.get(
        blocker, "Fix the failing contract, then rerun validators."
    )


def _run_check_prompt(
    prompt_path: Path,
    registry: RegistryIndex,
    guard: SealedPathGuard,
) -> int:
    """Run the stale-reference prompt check and print findings.

    The prompt file is read through the sealed-path guard so a prompt
    placed under a sealed dataset root is refused instead of read.
    """

    text = guard.read_text(prompt_path)
    findings = check_prompt_text(text, registry)
    if not findings:
        print(
            f"check-prompt pass: no stale current-pointer references in {prompt_path}"
        )
        return 0
    print(f"check-prompt FAIL: {len(findings)} stale reference(s) in {prompt_path}")
    for item in findings:
        print(f"  line {item.line_number}: {item.token} — {item.reason}")
    return 1


def _run_check_run_root(
    run_root: Path,
    pointers: CurrentPointers,
    guard: SealedPathGuard,
) -> int:
    """Run the lane dependency check and print findings."""

    label = pointers.get(POINTER_LABEL_SOT)
    fingerprint = label.semantic_str("canonical_row_fingerprint") if label else None
    findings = check_run_root(run_root, guard, current_label_fingerprint=fingerprint)
    if not findings:
        print(f"check-run-root pass: {run_root} is a compatible dependency")
        return 0
    print(f"check-run-root FAIL: {len(findings)} finding(s) for {run_root}")
    for item in findings:
        print(f"  {item.token}: {item.reason}")
    return 1


def main(argv: list[str] | None = None) -> int:
    """Run the readiness CLI.

    Fail-closed path handling: the sealed-root guard is constructed
    before any caller-provided path (``--pointers``, ``--check-prompt``,
    ``--check-run-root``, ``--output-root``, ``--summary-json``,
    ``--write-prompt-block``) is read or written, so no CLI flag can
    bypass the Pull J seal. The pointer registry itself is checked
    against the hardcoded sealed floor before it is read, then re-checked
    against the full catalog-derived seal.
    """

    args = parse_args(argv)
    repo_root: Path = args.repo_root.resolve()
    pointers_path: Path = (
        args.pointers
        if args.pointers is not None
        else repo_root / POINTER_FILE_RELATIVE
    )

    try:
        floor_guard = SealedPathGuard(
            [repo_root / relative for relative in SEALED_DATASET_FLOOR]
        )
        floor_guard.ensure_allowed(pointers_path)
        pointers = load_current_pointers(pointers_path)
        registry = load_registry_index(
            repo_root / "dev/ml_lab/catalog", guard=floor_guard
        )
        guard = SealedPathGuard(sealed_dataset_roots(pointers, registry, repo_root))
        guard.ensure_allowed(pointers_path)

        if args.check_prompt is not None:
            return _run_check_prompt(args.check_prompt, registry, guard)
        if args.check_run_root is not None:
            return _run_check_run_root(args.check_run_root, pointers, guard)

        report = generate_readiness_report(
            repo_root=repo_root,
            pointers_path=pointers_path,
            family=args.family,
            scope=args.scope,
            allow_local=args.allow_local,
            run_validators=not args.no_subprocess_validators,
        )
        artifact_paths = write_report_artifacts(
            report,
            output_root=args.output_root,
            family=args.family,
            summary_json=args.summary_json,
            prompt_block_path=args.write_prompt_block,
            guard=guard,
        )
        if args.update_report_pointer:
            pointer_path = update_report_pointer(
                repo_root,
                report,
                artifact_paths,
                producing_command=" ".join(sys.argv[1:]) or args.command,
                guard=guard,
            )
            print(f"updated report pointer: {pointer_path}")

        print(report.first_screen_markdown())
        print(f"report_markdown: {artifact_paths['markdown']}")
        print(f"report_json: {artifact_paths['json']}")
        print(f"lane_contract: {artifact_paths['contract']}")
        if (
            args.fail_on_not_ready
            and report.readiness_status
            != ReadinessStatus.READY_FOR_AH_OOF_DIAGNOSTIC_PROMPT
        ):
            return 3
        return 0
    except (ReadinessResolverError, SealedAccessError) as exc:
        print(f"readiness error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 — CLI boundary; fail closed.
        print(
            f"readiness internal error ({type(exc).__name__}): {exc}",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
