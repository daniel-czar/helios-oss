"""Fail-closed phase checks for the ML-lab readiness layer.

Composes existing validators (label SOT payload validation, catalog/spec
validators run by the CLI) with live payload identity checks into the
model-bundle readiness DAG phases:

``current_pointers_resolved -> labels_ready -> target_compatible ->
features_ready -> denominator_and_folds_ready -> prompt_contract_ready``

Every filesystem access goes through the :class:`SealedPathGuard` so Pull J
row-level data can never be touched by readiness code.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

from dev.ml_lab.lib.label_sot_validation import (
    LabelSotProfile,
    LabelSotSummary,
    read_label_sot_frame,
    validate_label_sot_frame,
)
from dev.ml_lab.lib.readiness_contracts import (
    BlockerCode,
    CheckResult,
    DenominatorCell,
    JsonValue,
    PayloadProof,
    PhaseName,
    PhaseResult,
    PhaseStatus,
    StaleReferenceFinding,
    schema_fingerprint,
)
from dev.ml_lab.lib.readiness_resolver import (
    CurrentPointers,
    PointerEntry,
    RegistryIndex,
    SealedPathGuard,
    reconcile_pointer,
)

DEFAULT_FORBIDDEN_TRAINABLE_PREFIXES: tuple[str, ...] = (
    "r_realizable_",
    "target_",
    "label_",
    "route__",
    "survived_",
    "post_notouch",
    "manual_review",
    "stage2_buyside_",
)
DEFAULT_FORBIDDEN_TRAINABLE_COLUMNS: tuple[str, ...] = (
    "source_pull",
    "dataset_id",
    "split_role",
    "label_class",
    "label_basis",
)
ALLOWED_LANE_STATUSES: frozenset[str] = frozenset(
    {
        "contract_clean_pass",
        "diagnostic_only",
        "blocked",
        "conditional",
        "failed_review",
    }
)
ALLOWED_LANE_REVIEW_STATUSES: frozenset[str] = frozenset({"pass", "pass_after_fix"})
# (boundary fragment, human label, canonical proof field names). Boundary
# proof requires one canonical field present and clean; the violation scan
# additionally covers every case-normalized key carrying the fragment as a
# whole token, so `Pull_J_reads` is inspected while `pull_jobs` neither
# proves nor passes for Pull J.
ACCESS_AUDIT_BOUNDARIES: tuple[tuple[str, str, frozenset[str]], ...] = (
    (
        "pull_j",
        "Pull J row-level access",
        frozenset(
            {
                "no_pull_j_row_level_reads",
                "pull_j_row_level_reads",
                "no_pull_j_row_level_access",
                "pull_j_row_level_access",
            }
        ),
    ),
    (
        "pull_i",
        "Pull I training/scoring",
        frozenset(
            {
                "no_pull_i_training_or_scoring",
                "pull_i_training_or_scoring",
            }
        ),
    ),
)
_ACCESS_AUDIT_TOKEN_PATTERNS: dict[str, re.Pattern[str]] = {
    fragment: re.compile(rf"(?:^|[^a-z0-9]){re.escape(fragment)}(?![a-z0-9])")
    for fragment, _label, _proof_keys in ACCESS_AUDIT_BOUNDARIES
}


@dataclass
class ReadinessContext:
    """Mutable working state shared between phase checks."""

    guard: SealedPathGuard
    repo_root: Path
    label_summary: LabelSotSummary | None = None
    label_frame: pd.DataFrame | None = None
    label_manifest: dict[str, JsonValue] = field(default_factory=dict)
    feature_pools: set[str] = field(default_factory=set)
    fold_pools: set[str] = field(default_factory=set)
    reviewed_frame: pd.DataFrame | None = None
    payload_proofs: list[PayloadProof] = field(default_factory=list)
    stale_warnings: list[str] = field(default_factory=list)


def guarded_sha256(guard: SealedPathGuard, path: Path) -> str:
    """Compute a SHA-256 digest through the sealed-path guard."""

    digest = hashlib.sha256()
    with guard.ensure_allowed(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def guarded_parquet_schema(
    guard: SealedPathGuard,
    path: Path,
) -> tuple[list[tuple[str, str]], int]:
    """Read a parquet schema and row count without materializing rows."""

    parquet_file = pq.ParquetFile(guard.ensure_allowed(path))
    pairs = [
        (name, str(parquet_file.schema_arrow.field(name).type))
        for name in parquet_file.schema_arrow.names
    ]
    return pairs, parquet_file.metadata.num_rows


def resolve_pointers_phase(
    pointers: CurrentPointers,
    registry: RegistryIndex,
    *,
    family: str,
    scope: str,
    required_pointer_ids: tuple[str, ...] = (),
    optional_pointer_ids: tuple[str, ...] = (),
) -> PhaseResult:
    """Resolve and reconcile current pointers against the registries.

    Args:
        pointers: Loaded current pointer registry.
        registry: Loaded catalog registry index.
        family: Pointer family being resolved.
        scope: Readiness scope being resolved.
        required_pointer_ids: Pointer ids the downstream phases consume;
            each must exist and be selected by the family/scope filter so a
            mistyped family or scope cannot silently exempt a consumed
            pointer from reconciliation.
        optional_pointer_ids: Pointer ids that may be absent, but must be
            inside the family/scope selection when present.

    Returns:
        PhaseResult: The pointer-resolution phase result.
    """

    checks: list[CheckResult] = []
    selected = pointers.for_family_scope(family, scope)
    selected_ids = {pointer.pointer_id for pointer in selected}
    checks.append(
        CheckResult(
            check_id="family_scope_pointers_present",
            status="pass" if selected else "fail",
            expected=f"{family}/{scope}",
            observed=len(selected),
            detail="at least one pointer must exist for the requested scope",
        )
    )
    for pointer_id in required_pointer_ids:
        if pointer_id not in pointers.entries:
            checks.append(
                CheckResult(
                    check_id=f"{pointer_id}__pointer_present",
                    status="fail",
                    expected=pointer_id,
                    observed=None,
                    detail="a consumed current pointer is missing entirely",
                )
            )
            continue
        checks.append(
            CheckResult(
                check_id=f"{pointer_id}__in_family_scope",
                status="pass" if pointer_id in selected_ids else "fail",
                expected=f"{family}/{scope}",
                observed=pointer_id in selected_ids,
                detail=(
                    "a consumed pointer must sit inside the reconciled "
                    "family/scope selection; a mistyped family or scope "
                    "would otherwise skip its reconciliation"
                ),
            )
        )
    for pointer_id in optional_pointer_ids:
        if pointer_id in pointers.entries:
            checks.append(
                CheckResult(
                    check_id=f"{pointer_id}__in_family_scope",
                    status="pass" if pointer_id in selected_ids else "fail",
                    expected=f"{family}/{scope}",
                    observed=pointer_id in selected_ids,
                    detail=(
                        "an optional pointer must sit inside the reconciled "
                        "family/scope selection when present"
                    ),
                )
            )
    stale_observed = False
    for pointer in selected:
        for check in reconcile_pointer(pointer, registry):
            checks.append(check)
            if check.status == "fail" and check.check_id.endswith("__not_superseded"):
                stale_observed = True

    hard_failed = [
        check
        for check in checks
        if check.status == "fail" and not check.check_id.endswith("__not_superseded")
    ]
    if hard_failed:
        return PhaseResult(
            phase=PhaseName.CURRENT_POINTERS_RESOLVED,
            status=PhaseStatus.BLOCKED,
            blocker_code=BlockerCode.UNKNOWN_REQUIRED_INPUT,
            detail=hard_failed[0].detail or hard_failed[0].check_id,
            checks=tuple(checks),
        )
    if stale_observed:
        return PhaseResult(
            phase=PhaseName.CURRENT_POINTERS_RESOLVED,
            status=PhaseStatus.STALE,
            blocker_code=BlockerCode.NONE,
            detail="a current pointer references a superseded surface",
            checks=tuple(checks),
        )
    return PhaseResult(
        phase=PhaseName.CURRENT_POINTERS_RESOLVED,
        status=PhaseStatus.PASS,
        detail=f"{len(selected)} pointers reconciled against registries",
        checks=tuple(checks),
    )


def labels_phase(
    label_pointer: PointerEntry,
    reviewed_pointer: PointerEntry,
    context: ReadinessContext,
) -> PhaseResult:
    """Run live label SOT and reviewed-provenance payload checks."""

    checks: list[CheckResult] = []
    guard = context.guard

    payload_path = _absolute(
        context.repo_root, label_pointer.required_path("labels_parquet")
    )
    if not guard.exists(payload_path):
        return _missing_artifact_phase(
            PhaseName.LABELS_READY,
            f"label SOT payload missing: {payload_path}",
            checks,
        )

    frame = read_label_sot_frame(guard.ensure_allowed(payload_path))
    profile = _label_profile(label_pointer.semantic_str("validation_profile"))
    summary = validate_label_sot_frame(
        frame,
        path=payload_path,
        profile=profile,
        expected_n=label_pointer.count_int("expected_rows"),
        expected_unique_pools=label_pointer.count_int("expected_unique_pools"),
    )
    context.label_summary = summary
    context.label_frame = frame
    checks.append(
        CheckResult(
            check_id="label_sot_payload_validation",
            status="pass" if summary.status == "pass" else "fail",
            expected="pass",
            observed=summary.status,
            detail="; ".join(
                issue.message for issue in summary.issues if issue.severity == "error"
            )[:500],
        )
    )

    pinned_fingerprint = label_pointer.semantic_str("canonical_row_fingerprint")
    checks.append(
        CheckResult(
            check_id="label_sot_row_fingerprint",
            status=(
                "pass"
                if pinned_fingerprint is not None
                and summary.canonical_row_fingerprint == pinned_fingerprint
                else "fail"
            ),
            expected=pinned_fingerprint,
            observed=summary.canonical_row_fingerprint,
            detail="canonical row fingerprint must match the pinned contract",
        )
    )

    payload_sha = guarded_sha256(guard, payload_path)
    pinned_sha = label_pointer.semantic_str("parquet_sha256")
    checks.append(
        CheckResult(
            check_id="label_sot_parquet_sha256",
            status="pass" if payload_sha == pinned_sha else "fail",
            expected=pinned_sha,
            observed=payload_sha,
            detail="payload hash must match the pinned contract",
        )
    )

    schema_pairs, _rows = guarded_parquet_schema(guard, payload_path)
    live_schema_fingerprint = schema_fingerprint(schema_pairs)
    pinned_schema = label_pointer.semantic_str("schema_fingerprint")
    checks.append(
        CheckResult(
            check_id="label_sot_schema_fingerprint",
            status="pass" if live_schema_fingerprint == pinned_schema else "fail",
            expected=pinned_schema,
            observed=live_schema_fingerprint,
            detail="ordered column schema must match the pinned contract",
        )
    )

    expected_source_counts = label_pointer.counts.get("expected_source_counts")
    if isinstance(expected_source_counts, dict):
        pinned_source_counts = {
            str(key): value for key, value in expected_source_counts.items()
        }
        checks.append(
            CheckResult(
                check_id="label_sot_source_pull_counts",
                status=(
                    "pass"
                    if dict(summary.source_pull_counts) == pinned_source_counts
                    else "fail"
                ),
                expected=pinned_source_counts,
                observed=dict(summary.source_pull_counts),
                detail="per-pull row counts must match the pinned contract",
            )
        )
    expected_target_valid = label_pointer.count_int("expected_target_valid_count")
    if expected_target_valid is not None:
        checks.append(
            CheckResult(
                check_id="label_sot_target_valid_count",
                status=(
                    "pass"
                    if summary.target_valid_count == expected_target_valid
                    else "fail"
                ),
                expected=expected_target_valid,
                observed=summary.target_valid_count,
                detail="target-valid count must match the pinned contract",
            )
        )

    manifest_path = label_pointer.path_for("manifest_json")
    if manifest_path is None:
        checks.append(
            CheckResult(
                check_id="label_sot_manifest_pinned",
                status="fail",
                expected="manifest_json path kind on the label SOT pointer",
                observed=None,
                detail=(
                    "the label SOT pointer must pin its manifest so artifact "
                    "identity reconciliation cannot be skipped"
                ),
            )
        )
    else:
        manifest_abs = _absolute(context.repo_root, manifest_path)
        if guard.exists(manifest_abs):
            manifest = json.loads(guard.read_text(manifest_abs))
            context.label_manifest = manifest
            artifact_id = label_pointer.semantic_str("artifact_id")
            checks.append(
                CheckResult(
                    check_id="label_sot_manifest_artifact_id",
                    status=(
                        "pass" if manifest.get("artifact_id") == artifact_id else "fail"
                    ),
                    expected=artifact_id,
                    observed=manifest.get("artifact_id"),
                    detail="manifest artifact id must match the pointer",
                )
            )
            checks.append(
                CheckResult(
                    check_id="label_sot_manifest_fingerprint",
                    status=(
                        "pass"
                        if manifest.get("canonical_row_fingerprint")
                        == summary.canonical_row_fingerprint
                        else "fail"
                    ),
                    expected=manifest.get("canonical_row_fingerprint"),
                    observed=summary.canonical_row_fingerprint,
                    detail="manifest fingerprint must match the live payload",
                )
            )
        else:
            checks.append(
                CheckResult(
                    check_id="label_sot_manifest_exists",
                    status="fail",
                    expected=str(manifest_abs),
                    observed=None,
                    detail="label SOT manifest is required beside the payload",
                )
            )

    context.payload_proofs.append(
        PayloadProof(
            pointer_id=label_pointer.pointer_id,
            payload_path=str(payload_path),
            sha256=payload_sha,
            rows=summary.n_rows,
            extra={
                "unique_pools": summary.n_unique_pools,
                "label_counts": dict(summary.label_counts),
                "label_rates": dict(summary.label_rates),
                "source_pull_counts": dict(summary.source_pull_counts),
                "target_valid_count": summary.target_valid_count,
                "canonical_row_fingerprint": summary.canonical_row_fingerprint,
                "schema_fingerprint": live_schema_fingerprint,
            },
        )
    )

    checks.extend(_reviewed_provenance_checks(reviewed_pointer, context))

    failed = [check for check in checks if check.status == "fail"]
    if failed:
        return PhaseResult(
            phase=PhaseName.LABELS_READY,
            status=PhaseStatus.BLOCKED,
            blocker_code=BlockerCode.LABEL_SOT_INVALID,
            detail=failed[0].detail or failed[0].check_id,
            checks=tuple(checks),
        )
    return PhaseResult(
        phase=PhaseName.LABELS_READY,
        status=PhaseStatus.PASS,
        detail=(
            f"label SOT verified: {summary.n_rows} rows, "
            f"{summary.n_unique_pools} unique pools"
        ),
        checks=tuple(checks),
    )


def target_phase(
    embedded_pointer: PointerEntry,
    full_target_pointer: PointerEntry | None,
    context: ReadinessContext,
) -> PhaseResult:
    """Check the embedded T+3 pointer and any pinned full target surface."""

    checks: list[CheckResult] = []
    summary = context.label_summary
    frame = context.label_frame
    if summary is None or frame is None:
        return _missing_artifact_phase(
            PhaseName.TARGET_COMPATIBLE,
            "labels phase did not produce a validated label SOT",
            checks,
        )

    target_column = embedded_pointer.semantic_str("target_column") or ""
    validity_column = embedded_pointer.semantic_str("validity_column") or ""
    for column in (target_column, validity_column):
        checks.append(
            CheckResult(
                check_id=f"embedded_target_column_present__{column}",
                status="pass" if column in frame.columns else "fail",
                expected=column,
                observed=sorted(str(c) for c in frame.columns),
                detail="embedded target columns must exist in the label SOT",
            )
        )

    pinned_valid = embedded_pointer.count_int("target_valid_count")
    checks.append(
        CheckResult(
            check_id="embedded_target_valid_count",
            status=(
                "pass"
                if pinned_valid is not None
                and summary.target_valid_count == pinned_valid
                else "fail"
            ),
            expected=pinned_valid,
            observed=summary.target_valid_count,
            detail=(
                "live target-valid count must match the pinned contract; "
                "an unpinned count fails closed"
            ),
        )
    )

    blocker = BlockerCode.NONE
    if full_target_pointer is None or (
        full_target_pointer.semantics.get("pinned") is False
    ):
        checks.append(
            CheckResult(
                check_id="full_target_surface_pinned",
                status="pass",
                expected="not_required_for_embedded_audit_scope",
                observed="not_pinned",
                detail=(
                    "no standalone target surface is pinned; lanes needing "
                    "supervised training against the embedded target or a "
                    "standalone/multi-horizon target surface are blocked "
                    "with blocker_code=full_target_surface_missing"
                ),
            )
        )
    else:
        target_checks, blocker = _pinned_target_surface_checks(
            full_target_pointer, context
        )
        checks.extend(target_checks)

    failed = [check for check in checks if check.status == "fail"]
    if failed:
        return PhaseResult(
            phase=PhaseName.TARGET_COMPATIBLE,
            status=PhaseStatus.BLOCKED,
            blocker_code=(
                blocker
                if blocker != BlockerCode.NONE
                else BlockerCode.TARGET_LINEAGE_MISSING
            ),
            detail=failed[0].detail or failed[0].check_id,
            checks=tuple(checks),
        )
    return PhaseResult(
        phase=PhaseName.TARGET_COMPATIBLE,
        status=PhaseStatus.PASS,
        detail="embedded T+3 audit pointer verified; allowed use is "
        "SOT-local audit and denominator accounting only",
        checks=tuple(checks),
    )


def features_phase(
    feature_pointer: PointerEntry,
    context: ReadinessContext,
) -> PhaseResult:
    """Run live feature model-input schema, allowlist, and hash checks."""

    checks: list[CheckResult] = []
    guard = context.guard

    model_input_path = _absolute(
        context.repo_root, feature_pointer.required_path("model_input_ah_parquet")
    )
    allowlist_path = _absolute(
        context.repo_root, feature_pointer.required_path("allowlist_csv")
    )
    for label, path in (
        ("feature model input", model_input_path),
        ("feature allowlist", allowlist_path),
    ):
        if not guard.exists(path):
            return _missing_artifact_phase(
                PhaseName.FEATURES_READY,
                f"{label} missing: {path}",
                checks,
            )

    schema_pairs, live_rows = guarded_parquet_schema(guard, model_input_path)
    expected_rows = feature_pointer.count_int("expected_rows")
    checks.append(
        CheckResult(
            check_id="feature_model_input_rows",
            status="pass" if live_rows == expected_rows else "fail",
            expected=expected_rows,
            observed=live_rows,
            detail="model input row count must match the pinned contract",
        )
    )

    join_key = feature_pointer.semantic_str("join_key") or "pool_address"
    live_columns = [name for name, _dtype in schema_pairs]
    checks.append(
        CheckResult(
            check_id="feature_join_key_present",
            status="pass" if join_key in live_columns else "fail",
            expected=join_key,
            observed=live_columns[:5],
            detail="join key must be present in the model input",
        )
    )

    allowlist_frame = pd.read_csv(guard.ensure_allowed(allowlist_path))
    if "feature_column" not in allowlist_frame.columns:
        return _missing_artifact_phase(
            PhaseName.FEATURES_READY,
            "feature allowlist is missing the feature_column column",
            checks,
            blocker_code=BlockerCode.FEATURE_CONTRACT_INVALID,
        )
    allowlist_columns = [
        str(value) for value in allowlist_frame["feature_column"].tolist()
    ]
    trainable_live = [name for name in live_columns if name != join_key]
    missing = sorted(set(allowlist_columns) - set(trainable_live))
    extra = sorted(set(trainable_live) - set(allowlist_columns))
    checks.append(
        CheckResult(
            check_id="feature_allowlist_exact_match",
            status="pass" if not missing and not extra else "fail",
            expected=len(allowlist_columns),
            observed={
                "live_trainable": len(trainable_live),
                "missing_from_live": missing[:10],
                "extra_in_live": extra[:10],
            },
            detail="trainable columns must exactly match the allowlist",
        )
    )

    expected_trainable = feature_pointer.count_int("expected_trainable_columns")
    checks.append(
        CheckResult(
            check_id="feature_allowlist_count",
            status=("pass" if len(allowlist_columns) == expected_trainable else "fail"),
            expected=expected_trainable,
            observed=len(allowlist_columns),
            detail="allowlist column count must match the pinned contract",
        )
    )

    forbidden_columns = set(
        feature_pointer.semantic_list("forbidden_trainable_columns")
        or DEFAULT_FORBIDDEN_TRAINABLE_COLUMNS
    )
    forbidden_prefixes = tuple(
        feature_pointer.semantic_list("forbidden_trainable_column_prefixes")
        or DEFAULT_FORBIDDEN_TRAINABLE_PREFIXES
    )
    leakage_hits = sorted(
        name
        for name in trainable_live
        if name in forbidden_columns or name.startswith(forbidden_prefixes)
    )
    checks.append(
        CheckResult(
            check_id="feature_no_forbidden_trainable_columns",
            status="pass" if not leakage_hits else "fail",
            expected=[],
            observed=leakage_hits[:10],
            detail=(
                "model input must not carry SOT/target/review/route/source "
                "metadata as trainable columns"
            ),
        )
    )

    live_input_sha = guarded_sha256(guard, model_input_path)
    pinned_input_sha = feature_pointer.semantic_str("model_input_sha256")
    checks.append(
        CheckResult(
            check_id="feature_model_input_sha256",
            status="pass" if live_input_sha == pinned_input_sha else "fail",
            expected=pinned_input_sha,
            observed=live_input_sha,
            detail="model input hash must match the pinned contract",
        )
    )
    live_allowlist_sha = guarded_sha256(guard, allowlist_path)
    pinned_allowlist_sha = feature_pointer.semantic_str("allowlist_sha256")
    checks.append(
        CheckResult(
            check_id="feature_allowlist_sha256",
            status="pass" if live_allowlist_sha == pinned_allowlist_sha else "fail",
            expected=pinned_allowlist_sha,
            observed=live_allowlist_sha,
            detail="allowlist hash must match the pinned contract",
        )
    )

    pool_table = pq.read_table(
        guard.ensure_allowed(model_input_path), columns=[join_key]
    )
    context.feature_pools = set(pool_table.column(join_key).to_pylist())

    context.payload_proofs.append(
        PayloadProof(
            pointer_id=feature_pointer.pointer_id,
            payload_path=str(model_input_path),
            sha256=live_input_sha,
            rows=live_rows,
            extra={
                "trainable_columns": len(trainable_live),
                "allowlist_sha256": live_allowlist_sha,
                "join_key": join_key,
            },
        )
    )

    failed = [check for check in checks if check.status == "fail"]
    if failed:
        return PhaseResult(
            phase=PhaseName.FEATURES_READY,
            status=PhaseStatus.BLOCKED,
            blocker_code=BlockerCode.FEATURE_CONTRACT_INVALID,
            detail=failed[0].detail or failed[0].check_id,
            checks=tuple(checks),
        )
    return PhaseResult(
        phase=PhaseName.FEATURES_READY,
        status=PhaseStatus.PASS,
        detail=(
            f"feature model input verified: {live_rows} rows, "
            f"{len(trainable_live)} trainable columns"
        ),
        checks=tuple(checks),
    )


def folds_phase(
    fold_pointer: PointerEntry,
    context: ReadinessContext,
) -> PhaseResult:
    """Run live fold-map and denominator compatibility checks."""

    checks: list[CheckResult] = []
    guard = context.guard
    frame = context.label_frame
    if frame is None:
        return _missing_artifact_phase(
            PhaseName.DENOMINATOR_AND_FOLDS_READY,
            "labels phase did not produce a validated label SOT",
            checks,
        )

    fold_path = _absolute(
        context.repo_root, fold_pointer.required_path("fold_map_parquet")
    )
    if not guard.exists(fold_path):
        return _missing_artifact_phase(
            PhaseName.DENOMINATOR_AND_FOLDS_READY,
            f"fold map missing: {fold_path}",
            checks,
        )

    fold_frame = pd.read_parquet(guard.ensure_allowed(fold_path))
    if "pool_address" not in fold_frame.columns:
        return _missing_artifact_phase(
            PhaseName.DENOMINATOR_AND_FOLDS_READY,
            "fold map is missing the pool_address join column",
            checks,
            blocker_code=BlockerCode.FOLD_CONTRACT_INVALID,
        )
    expected_rows = fold_pointer.count_int("expected_rows")
    checks.append(
        CheckResult(
            check_id="fold_map_rows",
            status="pass" if len(fold_frame) == expected_rows else "fail",
            expected=expected_rows,
            observed=len(fold_frame),
            detail="fold map row count must match the pinned contract",
        )
    )

    expected_folds = fold_pointer.count_int("expected_fold_count")
    observed_folds = (
        int(fold_frame["fold_id"].nunique()) if "fold_id" in fold_frame.columns else 0
    )
    checks.append(
        CheckResult(
            check_id="fold_map_fold_count",
            status="pass" if observed_folds == expected_folds else "fail",
            expected=expected_folds,
            observed=observed_folds,
            detail="fold count must match the pinned contract",
        )
    )

    expected_policy = fold_pointer.semantic_str("fold_policy_id")
    observed_policies = (
        sorted(fold_frame["fold_policy_id"].astype("string").unique().tolist())
        if "fold_policy_id" in fold_frame.columns
        else []
    )
    checks.append(
        CheckResult(
            check_id="fold_map_policy_id",
            status=("pass" if observed_policies == [expected_policy] else "fail"),
            expected=expected_policy,
            observed=observed_policies,
            detail="fold policy id must match the pinned contract",
        )
    )

    denominator_rule = fold_pointer.semantic_str("denominator_route_column")
    if denominator_rule is not None:
        if denominator_rule in fold_frame.columns:
            all_survivors = bool(fold_frame[denominator_rule].all())
            checks.append(
                CheckResult(
                    check_id="fold_map_denominator_route_flag",
                    status="pass" if all_survivors else "fail",
                    expected=True,
                    observed=all_survivors,
                    detail="every fold row must satisfy the denominator route rule",
                )
            )
        else:
            checks.append(
                CheckResult(
                    check_id="fold_map_denominator_route_flag",
                    status="fail",
                    expected=denominator_rule,
                    observed=sorted(str(c) for c in fold_frame.columns),
                    detail=(
                        "the pinned denominator route column is absent from "
                        "the fold map; the route rule cannot be skipped"
                    ),
                )
            )

    fold_pools = set(fold_frame["pool_address"].astype("string").tolist())
    context.fold_pools = fold_pools
    duplicate_pools = len(fold_frame) - len(fold_pools)
    checks.append(
        CheckResult(
            check_id="fold_map_unique_pools",
            status="pass" if duplicate_pools == 0 else "fail",
            expected=0,
            observed=duplicate_pools,
            detail="fold map pools must be unique",
        )
    )

    sot_route_column = fold_pointer.semantic_str("sot_route_column")
    if sot_route_column is not None:
        if sot_route_column in frame.columns:
            sot_universe = set(
                frame.loc[
                    frame[sot_route_column].astype("string").str.lower() == "yes",
                    "pool_address",
                ]
                .astype("string")
                .tolist()
            )
            outside = sorted(fold_pools - sot_universe)
            checks.append(
                CheckResult(
                    check_id="fold_pools_subset_of_sot_route_universe",
                    status="pass" if not outside else "fail",
                    expected=0,
                    observed=len(outside),
                    detail=(
                        "fold pools must be a subset of the label SOT "
                        f"{sot_route_column}=yes universe"
                    ),
                )
            )
            checks.append(
                CheckResult(
                    check_id="fold_denominator_equals_sot_route_universe",
                    status="pass" if len(sot_universe) == len(fold_pools) else "fail",
                    expected=len(sot_universe),
                    observed=len(fold_pools),
                    detail="fold denominator must equal the SOT route universe",
                )
            )
        else:
            checks.append(
                CheckResult(
                    check_id="fold_pools_subset_of_sot_route_universe",
                    status="fail",
                    expected=sot_route_column,
                    observed=sorted(str(c) for c in frame.columns),
                    detail=(
                        "the pinned SOT route column is absent from the "
                        "label SOT; the denominator lock cannot be skipped"
                    ),
                )
            )

    live_sha = guarded_sha256(guard, fold_path)
    pinned_sha = fold_pointer.semantic_str("fold_map_sha256")
    checks.append(
        CheckResult(
            check_id="fold_map_sha256",
            status="pass" if live_sha == pinned_sha else "fail",
            expected=pinned_sha,
            observed=live_sha,
            detail="fold map hash must match the pinned contract",
        )
    )

    context.payload_proofs.append(
        PayloadProof(
            pointer_id=fold_pointer.pointer_id,
            payload_path=str(fold_path),
            sha256=live_sha,
            rows=len(fold_frame),
            extra={
                "fold_count": observed_folds,
                "fold_policy_id": expected_policy,
            },
        )
    )

    failed = [check for check in checks if check.status == "fail"]
    if failed:
        return PhaseResult(
            phase=PhaseName.DENOMINATOR_AND_FOLDS_READY,
            status=PhaseStatus.BLOCKED,
            blocker_code=BlockerCode.FOLD_CONTRACT_INVALID,
            detail=failed[0].detail or failed[0].check_id,
            checks=tuple(checks),
        )
    return PhaseResult(
        phase=PhaseName.DENOMINATOR_AND_FOLDS_READY,
        status=PhaseStatus.PASS,
        detail=(
            f"fold scaffold verified: {len(fold_frame)} rows, "
            f"{observed_folds} folds"
        ),
        checks=tuple(checks),
    )


def build_denominator_matrix(
    context: ReadinessContext,
) -> tuple[list[DenominatorCell], list[CheckResult]]:
    """Build pairwise intersections/anti-joins for the lane universe."""

    cells: list[DenominatorCell] = []
    checks: list[CheckResult] = []
    frame = context.label_frame
    if frame is None:
        return cells, checks
    sot_pools = set(frame["pool_address"].astype("string").tolist())

    if context.feature_pools:
        cells.append(
            _cell(
                "label_sot",
                "feature_model_input",
                sot_pools,
                context.feature_pools,
                "none_expected",
            )
        )
        checks.append(
            CheckResult(
                check_id="denominator_sot_equals_feature_input",
                status=("pass" if sot_pools == context.feature_pools else "fail"),
                expected=len(sot_pools),
                observed=len(context.feature_pools),
                detail="label SOT and feature input must cover the same pools",
            )
        )

    if context.fold_pools:
        outside = context.fold_pools - sot_pools
        cells.append(
            _cell(
                "label_sot",
                "fold_map",
                sot_pools,
                context.fold_pools,
                "not_post_notouch_survivor",
            )
        )
        checks.append(
            CheckResult(
                check_id="denominator_fold_subset_of_sot",
                status="pass" if not outside else "fail",
                expected=0,
                observed=len(outside),
                detail="fold pools must be a subset of the label SOT",
            )
        )

    reviewed = context.reviewed_frame
    if reviewed is not None:
        train_build_pools = set(
            reviewed.loc[
                reviewed["split_role"].astype("string") == "train_build",
                "pool_address",
            ]
            .astype("string")
            .tolist()
        )
        dev_validation_pools = set(
            reviewed.loc[
                reviewed["split_role"].astype("string") == "dev_validation",
                "pool_address",
            ]
            .astype("string")
            .tolist()
        )
        cells.append(
            _cell(
                "label_sot",
                "reviewed_train_build_anchors",
                sot_pools,
                train_build_pools,
                "reviewed_anchor_only",
            )
        )
        checks.append(
            CheckResult(
                check_id="denominator_reviewed_anchors_subset_of_sot",
                status=("pass" if train_build_pools <= sot_pools else "fail"),
                expected=0,
                observed=len(train_build_pools - sot_pools),
                detail="reviewed train-build anchors must be inside the SOT",
            )
        )
        cells.append(
            _cell(
                "label_sot",
                "pull_i_dev_validation_reviewed",
                sot_pools,
                dev_validation_pools,
                "pull_i_dev_validation_excluded_from_ah_oof",
            )
        )
        checks.append(
            CheckResult(
                check_id="denominator_pull_i_disjoint_from_sot",
                status=("pass" if not (dev_validation_pools & sot_pools) else "fail"),
                expected=0,
                observed=len(dev_validation_pools & sot_pools),
                detail="Pull I dev-validation pools must not appear in the SOT",
            )
        )
    return cells, checks


def compose_split_boundaries(pointers: CurrentPointers) -> dict[str, str]:
    """Render split boundaries from the dataset-roles pointer."""

    roles = pointers.get("current_ptr_stage2_buyside_dataset_roles")
    if roles is None:
        return {}
    boundaries: dict[str, str] = {}
    for role_key, description in (
        ("accepted_training_canon", "accepted training canon"),
        ("modelling_sot_source_only", "modelling SOT source only"),
        ("dev_validation", "dev-validation only; no A-H training/scoring"),
        ("sealed", "sealed; no row-level access"),
    ):
        for dataset_id in roles.semantic_list(role_key):
            boundaries[dataset_id] = description
    return boundaries


def check_prompt_text(
    text: str,
    registry: RegistryIndex,
) -> list[StaleReferenceFinding]:
    """Scan prompt or working-memory text for stale pointer references."""

    findings: list[StaleReferenceFinding] = []
    stale_tokens = registry.stale_surface_tokens()
    for line_number, line in enumerate(text.splitlines(), start=1):
        for token, reason in stale_tokens.items():
            if token and token in line:
                findings.append(
                    StaleReferenceFinding(
                        token=token,
                        line_number=line_number,
                        line_text=line.strip()[:200],
                        reason=reason,
                    )
                )
    return findings


def check_run_root(
    run_root: Path,
    guard: SealedPathGuard,
    *,
    current_label_fingerprint: str | None,
) -> list[StaleReferenceFinding]:
    """Validate a prior lane run root as a readiness dependency."""

    findings: list[StaleReferenceFinding] = []

    def finding(token: str, reason: str, line_text: str = "") -> None:
        findings.append(
            StaleReferenceFinding(
                token=token,
                line_number=0,
                line_text=line_text or str(run_root),
                reason=reason,
            )
        )

    manifest_path = run_root / "lane_run_manifest.json"
    if not guard.exists(manifest_path):
        finding("lane_run_manifest.json", "lane run manifest is missing")
        return findings
    manifest = json.loads(guard.read_text(manifest_path))

    if manifest.get("status") != "complete":
        finding(
            "status",
            f"lane manifest status must be 'complete', found "
            f"{manifest.get('status')!r}",
        )
    lane_status = manifest.get("lane_status")
    if lane_status not in ALLOWED_LANE_STATUSES:
        finding(
            "lane_status",
            f"lane_status {lane_status!r} is not in the allowed lane status "
            "vocabulary",
        )
    elif lane_status != "contract_clean_pass":
        finding(
            "lane_status",
            f"lane_status {lane_status!r} may be used as interpretive "
            "evidence only, not fed into current candidates",
        )
    review_status = manifest.get("adversarial_review_status")
    if review_status not in ALLOWED_LANE_REVIEW_STATUSES:
        finding(
            "adversarial_review_status",
            f"adversarial review status {review_status!r} must be pass or "
            "pass_after_fix",
        )
    if manifest.get("readiness_basis") == "local_only":
        finding(
            "readiness_basis",
            "lane was produced from a local_only readiness pass; it is not "
            "canon evidence",
        )

    validation_path = run_root / "validation_summary.json"
    if not guard.exists(validation_path):
        finding("validation_summary.json", "validation summary is missing")
    else:
        validation = json.loads(guard.read_text(validation_path))
        status = validation.get("overall_status") or validation.get("status")
        if status not in {"pass", "passed"}:
            finding(
                "validation_summary",
                f"validation summary status must pass, found {status!r}",
            )

    for token, reason in _access_audit_findings(run_root, guard, manifest):
        finding(token, reason)

    declared_fingerprint = manifest.get("label_sot_row_fingerprint")
    if (
        current_label_fingerprint is not None
        and isinstance(declared_fingerprint, str)
        and declared_fingerprint != current_label_fingerprint
    ):
        finding(
            "label_sot_row_fingerprint",
            "lane input label SOT fingerprint does not match the current "
            "label SOT; pin or rerun against current canon",
        )
    return findings


def _audit_value_proves_clean(key: str, value: object) -> bool | None:
    """Classify one boundary-relevant access-audit value.

    Args:
        key: Audit field name; a ``no_`` prefix flips the polarity.
        value: Raw audit value for that field.

    Returns:
        bool | None: ``True`` when the value affirmatively proves zero
        forbidden access, ``False`` when it records forbidden access, and
        ``None`` when the shape is unrecognized — which fails closed at
        the caller.
    """

    negated = key.startswith("no_")
    if isinstance(value, bool):
        return value if negated else not value
    if isinstance(value, int):
        return None if negated else value == 0
    if isinstance(value, list):
        return None if negated else len(value) == 0
    return None


def _access_audit_findings(
    run_root: Path,
    guard: SealedPathGuard,
    manifest: dict[str, JsonValue],
) -> list[tuple[str, str]]:
    """Strictly verify a lane's access audit; fail closed on any doubt.

    Every top-level Pull J / Pull I field across ``access_audit.json``
    and the manifest's ``access_audit`` mapping must explicitly prove
    zero forbidden access (``no_*`` fields ``True``; count/flag fields
    ``0`` / ``False`` / empty list). Keys are case-normalized and matched
    on whole ``pull_j`` / ``pull_i`` tokens, so ``Pull_J_reads`` is
    inspected while a coincidental ``pull_jobs`` is ignored. Each
    boundary must be affirmatively proven by a canonical field from
    :data:`ACCESS_AUDIT_BOUNDARIES`; a present-but-violating,
    unrecognized, non-canonical-only, or silent audit is a finding, never
    proof. The audit is a flat self-attested contract: a nested mapping
    under a boundary-relevant key is rejected as an unrecognized shape
    rather than traversed, and values under non-boundary keys are out of
    contract entirely.

    Args:
        run_root: Lane run root being validated.
        guard: Sealed-path guard for the audit file read.
        manifest: Parsed lane run manifest.

    Returns:
        list[tuple[str, str]]: ``(token, reason)`` findings.
    """

    sources: list[tuple[str, object]] = []
    audit_path = run_root / "access_audit.json"
    if guard.exists(audit_path):
        try:
            sources.append(
                ("access_audit.json", json.loads(guard.read_text(audit_path)))
            )
        except json.JSONDecodeError as exc:
            return [("access_audit", f"access_audit.json is not valid JSON: {exc}")]
    manifest_audit = manifest.get("access_audit")
    if manifest_audit is not None:
        sources.append(("lane_run_manifest.json:access_audit", manifest_audit))
    if not sources:
        return [
            (
                "access_audit",
                "lane must prove no forbidden Pull I/J access via an " "access audit",
            )
        ]

    findings: list[tuple[str, str]] = []
    proven = {
        fragment: False for fragment, _label, _proof_keys in ACCESS_AUDIT_BOUNDARIES
    }
    for source_name, raw_audit in sources:
        if not isinstance(raw_audit, dict):
            findings.append(
                (
                    "access_audit",
                    f"{source_name} must be a mapping of audit fields, "
                    f"found {type(raw_audit).__name__}; the audit fails "
                    "closed",
                )
            )
            continue
        for raw_key, value in raw_audit.items():
            key = str(raw_key)
            normalized_key = key.lower()
            matched = [
                (fragment, label, proof_keys)
                for fragment, label, proof_keys in ACCESS_AUDIT_BOUNDARIES
                if _ACCESS_AUDIT_TOKEN_PATTERNS[fragment].search(normalized_key)
            ]
            if not matched:
                continue
            clean = _audit_value_proves_clean(normalized_key, value)
            if clean is None:
                findings.append(
                    (
                        key,
                        f"{source_name} audit field {key!r} has an "
                        f"unrecognized shape ({value!r}); the audit fails "
                        "closed",
                    )
                )
            elif not clean:
                labels = " and ".join(label for _fragment, label, _keys in matched)
                findings.append(
                    (
                        key,
                        f"{source_name} audit field {key!r} records "
                        f"forbidden {labels} ({value!r})",
                    )
                )
            else:
                for fragment, _label, proof_keys in matched:
                    if normalized_key in proof_keys:
                        proven[fragment] = True
    for fragment, label, proof_keys in ACCESS_AUDIT_BOUNDARIES:
        if not proven[fragment]:
            findings.append(
                (
                    "access_audit",
                    f"access audit does not affirmatively prove zero "
                    f"{label}; one of the canonical fields "
                    f"{sorted(proof_keys)} must be present and clean",
                )
            )
    return findings


def _reviewed_provenance_checks(
    reviewed_pointer: PointerEntry,
    context: ReadinessContext,
) -> list[CheckResult]:
    """Run live reviewed-label provenance checks."""

    checks: list[CheckResult] = []
    guard = context.guard
    payload_path = _absolute(
        context.repo_root, reviewed_pointer.required_path("labels_parquet")
    )
    if not guard.exists(payload_path):
        checks.append(
            CheckResult(
                check_id="reviewed_provenance_exists",
                status="fail",
                expected=str(payload_path),
                observed=None,
                detail="reviewed-label provenance payload is missing",
            )
        )
        return checks

    required_columns = ["pool_address", "split_role", "source_pull"]
    available_columns = pq.ParquetFile(
        guard.ensure_allowed(payload_path)
    ).schema_arrow.names
    missing_columns = sorted(set(required_columns) - set(available_columns))
    if missing_columns:
        checks.append(
            CheckResult(
                check_id="reviewed_provenance_required_columns",
                status="fail",
                expected=required_columns,
                observed=missing_columns,
                detail="reviewed entrypoint is missing required columns",
            )
        )
        return checks

    reviewed = pd.read_parquet(
        guard.ensure_allowed(payload_path),
        columns=required_columns,
    )
    context.reviewed_frame = reviewed
    expected_reviewed_rows = reviewed_pointer.count_int("expected_rows")
    if expected_reviewed_rows is not None:
        checks.append(
            CheckResult(
                check_id="reviewed_provenance_rows",
                status="pass" if len(reviewed) == expected_reviewed_rows else "fail",
                expected=expected_reviewed_rows,
                observed=int(len(reviewed)),
                detail="reviewed entrypoint row count must match the contract",
            )
        )
    split_counts = {
        str(key): int(value)
        for key, value in reviewed.groupby("split_role").size().items()
    }
    expected_train_build = reviewed_pointer.count_int("train_build_rows")
    expected_dev_validation = reviewed_pointer.count_int("pull_i_dev_validation_rows")
    checks.append(
        CheckResult(
            check_id="reviewed_split_role_counts",
            status=(
                "pass"
                if split_counts.get("train_build") == expected_train_build
                and split_counts.get("dev_validation") == expected_dev_validation
                else "fail"
            ),
            expected={
                "train_build": expected_train_build,
                "dev_validation": expected_dev_validation,
            },
            observed=split_counts,
            detail="reviewed entrypoint split_role counts must match contract",
        )
    )

    observed_pulls = sorted(reviewed["source_pull"].astype("string").unique().tolist())
    checks.append(
        CheckResult(
            check_id="reviewed_no_pull_j_rows",
            status="fail" if "J" in observed_pulls else "pass",
            expected="no J rows",
            observed=observed_pulls,
            detail="reviewed entrypoint must not contain Pull J rows",
        )
    )

    payload_sha = guarded_sha256(guard, payload_path)
    pinned_sha = reviewed_pointer.semantic_str("parquet_sha256")
    checks.append(
        CheckResult(
            check_id="reviewed_provenance_sha256",
            status="pass" if payload_sha == pinned_sha else "fail",
            expected=pinned_sha,
            observed=payload_sha,
            detail="reviewed provenance hash must match the pinned contract",
        )
    )
    context.payload_proofs.append(
        PayloadProof(
            pointer_id=reviewed_pointer.pointer_id,
            payload_path=str(payload_path),
            sha256=payload_sha,
            rows=int(len(reviewed)),
            extra={"split_role_counts": dict(split_counts)},
        )
    )
    return checks


def _pinned_target_surface_checks(
    target_pointer: PointerEntry,
    context: ReadinessContext,
) -> tuple[list[CheckResult], BlockerCode]:
    """Check one pinned standalone target surface for lineage and access."""

    checks: list[CheckResult] = []
    blocker = BlockerCode.NONE

    declared_artifact = target_pointer.semantic_str("declared_label_sot_artifact_id")
    declared_fingerprint = target_pointer.semantic_str("declared_label_sot_fingerprint")
    manifest = context.label_manifest
    current_artifact = manifest.get("artifact_id")
    current_fingerprint = manifest.get("canonical_row_fingerprint")
    lineage_ok = (
        declared_artifact is not None
        and declared_fingerprint is not None
        and declared_artifact == current_artifact
        and declared_fingerprint == current_fingerprint
    )
    checks.append(
        CheckResult(
            check_id="target_surface_lineage_compatible",
            status="pass" if lineage_ok else "fail",
            expected={
                "artifact_id": (
                    current_artifact if isinstance(current_artifact, str) else None
                ),
                "fingerprint": (
                    current_fingerprint
                    if isinstance(current_fingerprint, str)
                    else None
                ),
            },
            observed={
                "artifact_id": declared_artifact,
                "fingerprint": declared_fingerprint,
            },
            detail=(
                "target surface must declare lineage against the current "
                "label SOT artifact id and fingerprint"
            ),
        )
    )
    if not lineage_ok:
        blocker = BlockerCode.TARGET_LINEAGE_MISSING

    source_splits = target_pointer.semantic_list("source_splits")
    if "J" in source_splits:
        checks.append(
            CheckResult(
                check_id="target_surface_no_pull_j",
                status="fail",
                expected="no J split",
                observed=source_splits,
                detail="target surfaces must never include Pull J",
            )
        )
        blocker = BlockerCode.SPLIT_BOUNDARY_VIOLATION
    mixed_with_pull_i = "I" in source_splits
    ah_only_slice = target_pointer.semantics.get("ah_only_slice") is True
    predicate_proof = target_pointer.semantic_str("predicate_pushed_proof")
    if mixed_with_pull_i and not ah_only_slice and predicate_proof is None:
        checks.append(
            CheckResult(
                check_id="target_surface_mixed_access_safety",
                status="fail",
                expected="ah_only_slice or predicate_pushed_proof",
                observed=source_splits,
                detail=(
                    "mixed A-H/Pull I target surfaces are blocked without an "
                    "A-H-only slice or a predicate-pushed read proof"
                ),
            )
        )
        if blocker == BlockerCode.NONE:
            blocker = BlockerCode.FULL_TARGET_SURFACE_MISSING
    return checks, blocker


def _cell(
    left_id: str,
    right_id: str,
    left: set[str],
    right: set[str],
    named_exclusion_reason: str,
) -> DenominatorCell:
    """Build one denominator matrix cell from two pool sets."""

    return DenominatorCell(
        left_id=left_id,
        right_id=right_id,
        left_count=len(left),
        right_count=len(right),
        intersection=len(left & right),
        left_only=len(left - right),
        right_only=len(right - left),
        named_exclusion_reason=named_exclusion_reason,
    )


def _missing_artifact_phase(
    phase: PhaseName,
    detail: str,
    checks: list[CheckResult],
    *,
    blocker_code: BlockerCode = BlockerCode.UNKNOWN_REQUIRED_INPUT,
) -> PhaseResult:
    """Return a blocked phase for a missing or malformed required artifact."""

    checks.append(
        CheckResult(
            check_id="required_artifact_present",
            status="fail",
            expected="present",
            observed=None,
            detail=detail,
        )
    )
    return PhaseResult(
        phase=phase,
        status=PhaseStatus.BLOCKED,
        blocker_code=blocker_code,
        detail=detail,
        checks=tuple(checks),
    )


def _label_profile(raw_profile: str | None) -> LabelSotProfile:
    """Validate and narrow a configured label validation profile."""

    if raw_profile in ("full_sot", "working", "rider", "reviewed_entrypoint"):
        return raw_profile
    return "full_sot"


def _absolute(repo_root: Path, path: Path) -> Path:
    """Absolutize a repo-relative path against the repository root."""

    return path if path.is_absolute() else repo_root / path
