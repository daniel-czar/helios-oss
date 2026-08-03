"""Typed contracts for ML-lab readiness reports.

This module defines the closed readiness vocabulary from
``dev/ml_lab/catalog/ml_lab_readiness_procedure.md`` plus the dataclasses
used to assemble a machine-readable readiness report. The vocabulary is
deliberately closed: new positive top-level statuses must not be invented
here; pull workflows use ``phase_status`` semantics instead.
"""

from __future__ import annotations

import enum
import hashlib
import json
from dataclasses import dataclass, field
from typing import TypeAlias

JsonScalar: TypeAlias = str | int | float | bool | None
JsonValue: TypeAlias = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]


class ReadinessStatus(enum.StrEnum):
    """Closed top-level readiness status vocabulary."""

    READY_FOR_AH_OOF_DIAGNOSTIC_PROMPT = "ready_for_ah_oof_diagnostic_prompt"
    BLOCKED = "blocked"
    STALE = "stale"
    LOCAL_ONLY = "local_only"


class ReadinessBasis(enum.StrEnum):
    """Basis qualifier for the emitted readiness status."""

    CANON_CLEAN_CHECKOUT = "canon_clean_checkout"
    BLOCKED = "blocked"
    STALE_POINTER = "stale_pointer"
    LOCAL_ONLY = "local_only"


class BlockerCode(enum.StrEnum):
    """Closed blocker-code vocabulary from the readiness procedure."""

    NONE = "none"
    DIRTY_CURRENT_POINTER = "dirty_current_pointer"
    FULL_TARGET_SURFACE_MISSING = "full_target_surface_missing"
    TARGET_LINEAGE_MISSING = "target_lineage_missing"
    SPLIT_BOUNDARY_VIOLATION = "split_boundary_violation"
    LABEL_SOT_INVALID = "label_sot_invalid"
    FEATURE_CONTRACT_INVALID = "feature_contract_invalid"
    FOLD_CONTRACT_INVALID = "fold_contract_invalid"
    PULL_J_ACCESS_VIOLATION = "pull_j_access_violation"
    PULL_PLAN_INCOMPLETE = "pull_plan_incomplete"
    PULL_CLOSEOUT_INVALID = "pull_closeout_invalid"
    ARTIFACT_FAMILY_SCOPE_VIOLATION = "artifact_family_scope_violation"
    UNKNOWN_REQUIRED_INPUT = "unknown_required_input"


class PhaseStatus(enum.StrEnum):
    """Per-phase status vocabulary for the model-bundle readiness DAG."""

    PASS = "pass"
    BLOCKED = "blocked"
    NOT_APPLICABLE = "not_applicable"
    NOT_REQUESTED = "not_requested"
    LOCAL_ONLY = "local_only"
    STALE = "stale"


class PhaseName(enum.StrEnum):
    """Model-bundle readiness DAG phases."""

    CURRENT_POINTERS_RESOLVED = "current_pointers_resolved"
    LABELS_READY = "labels_ready"
    TARGET_COMPATIBLE = "target_compatible"
    FEATURES_READY = "features_ready"
    DENOMINATOR_AND_FOLDS_READY = "denominator_and_folds_ready"
    PROMPT_CONTRACT_READY = "prompt_contract_ready"


PHASE_ORDER: tuple[PhaseName, ...] = (
    PhaseName.CURRENT_POINTERS_RESOLVED,
    PhaseName.LABELS_READY,
    PhaseName.TARGET_COMPATIBLE,
    PhaseName.FEATURES_READY,
    PhaseName.DENOMINATOR_AND_FOLDS_READY,
    PhaseName.PROMPT_CONTRACT_READY,
)


@dataclass(frozen=True)
class CheckResult:
    """One concrete fail-closed check inside a phase."""

    check_id: str
    status: str
    expected: JsonValue = None
    observed: JsonValue = None
    detail: str = ""

    def as_dict(self) -> dict[str, JsonValue]:
        """Return a JSON-compatible check payload."""

        return {
            "check_id": self.check_id,
            "status": self.status,
            "expected": self.expected,
            "observed": self.observed,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class PhaseResult:
    """Status of one model-bundle readiness phase."""

    phase: PhaseName
    status: PhaseStatus
    blocker_code: BlockerCode = BlockerCode.NONE
    detail: str = ""
    checks: tuple[CheckResult, ...] = field(default_factory=tuple)

    @property
    def failed_checks(self) -> tuple[CheckResult, ...]:
        """Return the checks that failed in this phase."""

        return tuple(check for check in self.checks if check.status == "fail")

    def as_dict(self) -> dict[str, JsonValue]:
        """Return a JSON-compatible phase payload."""

        return {
            "phase": str(self.phase),
            "status": str(self.status),
            "blocker_code": str(self.blocker_code),
            "detail": self.detail,
            "checks": [check.as_dict() for check in self.checks],
        }


@dataclass(frozen=True)
class RepoPathState:
    """Git working-tree state for one repo-scoped current pointer path."""

    path: str
    state: str

    def as_dict(self) -> dict[str, JsonValue]:
        """Return a JSON-compatible repo-state payload."""

        return {"path": self.path, "state": self.state}


@dataclass(frozen=True)
class PayloadProof:
    """Live identity proof for one lane-critical payload."""

    pointer_id: str
    payload_path: str
    sha256: str | None = None
    rows: int | None = None
    extra: dict[str, JsonValue] = field(default_factory=dict)

    def as_dict(self) -> dict[str, JsonValue]:
        """Return a JSON-compatible payload proof."""

        return {
            "pointer_id": self.pointer_id,
            "payload_path": self.payload_path,
            "sha256": self.sha256,
            "rows": self.rows,
            "extra": dict(self.extra),
        }


@dataclass(frozen=True)
class DenominatorCell:
    """One pairwise denominator reconciliation between two surfaces."""

    left_id: str
    right_id: str
    left_count: int
    right_count: int
    intersection: int
    left_only: int
    right_only: int
    named_exclusion_reason: str

    def as_dict(self) -> dict[str, JsonValue]:
        """Return a JSON-compatible denominator cell."""

        return {
            "left_id": self.left_id,
            "right_id": self.right_id,
            "left_count": self.left_count,
            "right_count": self.right_count,
            "intersection": self.intersection,
            "left_only": self.left_only,
            "right_only": self.right_only,
            "named_exclusion_reason": self.named_exclusion_reason,
        }


@dataclass(frozen=True)
class StaleReferenceFinding:
    """One stale or forbidden reference found in a prompt or run root."""

    token: str
    line_number: int
    line_text: str
    reason: str

    def as_dict(self) -> dict[str, JsonValue]:
        """Return a JSON-compatible finding payload."""

        return {
            "token": self.token,
            "line_number": self.line_number,
            "line_text": self.line_text,
            "reason": self.reason,
        }


@dataclass
class ReadinessReport:
    """Full machine-readable readiness report for one family/scope."""

    family: str
    scope: str
    generated_at_utc: str
    readiness_status: ReadinessStatus
    readiness_basis: ReadinessBasis
    blocker_code: BlockerCode
    one_line_blocker: str
    contract_snapshot_id: str
    next_safe_command: str
    current_pointers: dict[str, JsonValue] = field(default_factory=dict)
    phase_statuses: list[PhaseResult] = field(default_factory=list)
    split_boundaries: dict[str, str] = field(default_factory=dict)
    authorized_actions: list[str] = field(default_factory=list)
    forbidden_actions: list[str] = field(default_factory=list)
    repo_state: list[RepoPathState] = field(default_factory=list)
    live_payload_checks: list[PayloadProof] = field(default_factory=list)
    validation_results: dict[str, JsonValue] = field(default_factory=dict)
    stale_pointer_warnings: list[str] = field(default_factory=list)
    blocked_reasons: list[str] = field(default_factory=list)
    denominator_matrix: list[DenominatorCell] = field(default_factory=list)
    next_actions: list[str] = field(default_factory=list)
    prompt_contract_block: str = ""
    access_audit: dict[str, JsonValue] = field(default_factory=dict)

    def as_dict(self) -> dict[str, JsonValue]:
        """Return the JSON payload for the report artifact."""

        return {
            "family": self.family,
            "scope": self.scope,
            "generated_at_utc": self.generated_at_utc,
            "readiness_status": str(self.readiness_status),
            "readiness_basis": str(self.readiness_basis),
            "blocker_code": str(self.blocker_code),
            "one_line_blocker": self.one_line_blocker,
            "contract_snapshot_id": self.contract_snapshot_id,
            "next_safe_command": self.next_safe_command,
            "current_pointers": dict(self.current_pointers),
            "phase_statuses": [phase.as_dict() for phase in self.phase_statuses],
            "split_boundaries": dict(self.split_boundaries),
            "authorized_actions": list(self.authorized_actions),
            "forbidden_actions": list(self.forbidden_actions),
            "repo_state": [state.as_dict() for state in self.repo_state],
            "live_payload_checks": [
                proof.as_dict() for proof in self.live_payload_checks
            ],
            "validation_results": dict(self.validation_results),
            "stale_pointer_warnings": list(self.stale_pointer_warnings),
            "blocked_reasons": list(self.blocked_reasons),
            "denominator_matrix": [cell.as_dict() for cell in self.denominator_matrix],
            "next_actions": list(self.next_actions),
            "prompt_contract_block": self.prompt_contract_block,
            "access_audit": dict(self.access_audit),
        }

    def first_screen_markdown(self) -> str:
        """Render the fresh-instance first screen in the blueprint shape."""

        lines = [
            f"readiness_status: {self.readiness_status}",
            f"blocker_code: {self.blocker_code}",
            f"one_line_blocker: {self.one_line_blocker or 'none'}",
            f"contract_snapshot_id: {self.contract_snapshot_id}",
            f"next_safe_command: {self.next_safe_command}",
            "authorized_actions:",
        ]
        lines.extend(f"- {action}" for action in self.authorized_actions)
        lines.append("forbidden_actions:")
        lines.extend(f"- {action}" for action in self.forbidden_actions)
        lines.append("")
        lines.append("paste_ready_lane_contract:")
        lines.append(self.prompt_contract_block.rstrip("\n"))
        return "\n".join(lines) + "\n"

    def full_markdown(self) -> str:
        """Render the full human-readable readiness report."""

        sections = [
            f"# ML Lab Readiness Report — {self.family} / {self.scope}",
            "",
            f"Generated at: {self.generated_at_utc}",
            "",
            "## First Screen",
            "",
            "```text",
            self.first_screen_markdown().rstrip("\n"),
            "```",
            "",
            "## Phase Statuses",
            "",
            "| Phase | Status | Blocker | Detail |",
            "|---|---|---|---|",
        ]
        for phase in self.phase_statuses:
            sections.append(
                f"| {phase.phase} | {phase.status} | {phase.blocker_code} "
                f"| {phase.detail or '-'} |"
            )
        sections.extend(["", "## Repo State", ""])
        if self.repo_state:
            sections.append("| Path | State |")
            sections.append("|---|---|")
            sections.extend(
                f"| {state.path} | {state.state} |" for state in self.repo_state
            )
        else:
            sections.append("No repo-scoped pointer paths evaluated.")
        sections.extend(["", "## Denominator Matrix", ""])
        if self.denominator_matrix:
            sections.append(
                "| Left | Right | Left n | Right n | Intersection "
                "| Left only | Right only | Named exclusion |"
            )
            sections.append("|---|---|---|---|---|---|---|---|")
            for cell in self.denominator_matrix:
                sections.append(
                    f"| {cell.left_id} | {cell.right_id} | {cell.left_count} "
                    f"| {cell.right_count} | {cell.intersection} "
                    f"| {cell.left_only} | {cell.right_only} "
                    f"| {cell.named_exclusion_reason} |"
                )
        else:
            sections.append("No denominator cells computed.")
        sections.extend(["", "## Stale Pointer Warnings", ""])
        if self.stale_pointer_warnings:
            sections.extend(f"- {warning}" for warning in self.stale_pointer_warnings)
        else:
            sections.append("None.")
        sections.extend(["", "## Blocked Reasons", ""])
        if self.blocked_reasons:
            sections.extend(f"- {reason}" for reason in self.blocked_reasons)
        else:
            sections.append("None.")
        sections.extend(["", "## Access Audit", ""])
        sections.append("```json")
        sections.append(json.dumps(self.access_audit, indent=2, sort_keys=True))
        sections.append("```")
        sections.append("")
        return "\n".join(sections)


def canonical_json(value: JsonValue) -> str:
    """Serialize a JSON value deterministically for fingerprinting."""

    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def jsonify(value: object) -> JsonValue:
    """Coerce arbitrary YAML-derived data into a JSON-compatible value.

    YAML can yield non-JSON scalars (e.g. ``datetime.date`` from unquoted
    dates); those are stringified so contract snapshot hashing is total
    over any catalog content instead of failing at runtime.

    Args:
        value: Arbitrary parsed YAML/JSON data.

    Returns:
        JsonValue: A structurally equivalent JSON-compatible value.
    """

    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(key): jsonify(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonify(item) for item in value]
    return str(value)


def contract_snapshot_id(components: dict[str, JsonValue]) -> str:
    """Compute a 16-hex contract snapshot id over identity components.

    Args:
        components: Pointer ids, payload hashes, fingerprints, and catalog
            file hashes that define the current contract.

    Returns:
        str: First 16 hex characters of the SHA-256 over canonical JSON.
    """

    digest = hashlib.sha256(canonical_json(components).encode("utf-8"))
    return digest.hexdigest()[:16]


def schema_fingerprint(columns: list[tuple[str, str]]) -> str:
    """Compute a schema fingerprint over ordered (name, type) pairs.

    The fingerprint is order-sensitive so column reorders are detected.

    Args:
        columns: Ordered (column_name, type_string) pairs.

    Returns:
        str: Full SHA-256 hex digest of the canonical schema JSON.
    """

    payload: list[JsonValue] = [[name, dtype] for name, dtype in columns]
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
