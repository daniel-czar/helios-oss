"""Payload validation for ML-lab label SOT CSV and Parquet artifacts."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, TypeAlias

import pandas as pd

LabelSotProfile: TypeAlias = Literal[
    "full_sot",
    "working",
    "rider",
    "reviewed_entrypoint",
]
IssueSeverity: TypeAlias = Literal["error", "warning"]
JsonScalar: TypeAlias = str | int | float | bool | None
JsonValue: TypeAlias = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]

LABEL_CLASSES: tuple[str, ...] = ("red", "green", "gray", "unsure")
YES_NO_VALUES: frozenset[str] = frozenset({"yes", "no"})

FULL_SOT_REQUIRED_COLUMNS: tuple[str, ...] = (
    "pool_address",
    "source_pull",
    "dataset_id",
    "split_role",
    "label_class",
    "survived_g0g1",
    "survived_post_g0g1_full_cascade",
    "post_notouch_survivor",
    "r_realizable_60s_at_3min",
    "r_realizable_60s_at_3min_valid",
    "target_all_null",
    "target_any_valid",
    "label_basis",
)
WORKING_MINIMUM_COLUMNS: tuple[str, ...] = ("pool_address", "label_class")
RIDER_MINIMUM_COLUMNS: tuple[str, ...] = ("pool_address", "label_class")
REVIEWED_ENTRYPOINT_REQUIRED_COLUMNS: tuple[str, ...] = (
    "pool_address",
    "split_role",
    "source_pull",
    "manual_reviewed",
    "manual_reviewer",
    "manual_review_status",
    "manual_reviewed_at",
    "stage2_buyside_display_color",
    "stage2_buyside_model_label",
    "stage2_buyside_label_derivation",
)

ALIAS_COLUMNS: dict[str, tuple[str, ...]] = {
    "source_pull": ("pull", "source_split"),
    "label_class": ("label", "display_color", "stage2_buyside_display_color"),
    "r_realizable_60s_at_3min": ("r_realizable_t3",),
    "r_realizable_60s_at_3min_valid": ("r_realizable_t3_valid",),
}

MODEL_LABEL_TO_CLASS: dict[str, str] = {
    "positive_organic_desirable_winner": "green",
    "organic_nonwinner_or_weak": "green",
    "negative_red_price_manipulated": "red",
    "negative_rugpull_only": "red",
    "unsure_review_anchor": "unsure",
}
LABEL_SYNONYM_TO_CLASS: dict[str, str] = {
    "emerald": "green",
    "gold": "unsure",
    "grey": "gray",
    "unreviewed": "gray",
    "unlabelled": "gray",
    "unlabeled": "gray",
    "scam": "red",
    "rugpull": "red",
    "price_manipulated": "red",
    "manipulated": "red",
    "organic": "green",
}
REVIEWED_STATUS_VALUES: frozenset[str] = frozenset(
    {
        "reviewed",
        "reviewed_from_operator_notes",
        "reviewed_from_tail_review",
        "reviewed_from_false_no_touch_review",
    }
)
REVIEWED_LABEL_DERIVATION_VALUES: frozenset[str] = frozenset(
    {
        "reviewer_label_preserved",
        "derived_from_reviewer_label_and_declared_target",
        "reviewer_import_with_declared_target",
    }
)

SOURCE_PULL_TO_DATASET_ID: dict[str, str] = {
    "AD": "fresh_pumpswap_pull_ad_v1",
    "E": "fresh_pumpswap_pull_e_v1",
    "F": "fresh_pumpswap_pull_f_v1",
    "G": "fresh_pumpswap_pull_g_v1",
    "H": "fresh_pumpswap_pull_h_v1",
    "I": "fresh_pumpswap_pull_i_v1",
    "J": "fresh_pumpswap_pull_j_v1",
}
FULL_SOT_ALLOWED_SOURCE_PULLS: frozenset[str] = frozenset({"AD", "E", "F", "G", "H"})


@dataclass(frozen=True)
class LabelSotIssue:
    """One payload validation issue."""

    severity: IssueSeverity
    code: str
    message: str
    column: str | None = None

    def as_dict(self) -> dict[str, JsonValue]:
        """Return a JSON-compatible issue payload."""

        payload: dict[str, JsonValue] = {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
        }
        if self.column is not None:
            payload["column"] = self.column
        return payload


@dataclass(frozen=True)
class LabelSotSummary:
    """Compact validation summary for one label payload."""

    path: str
    profile: LabelSotProfile
    status: Literal["pass", "fail"]
    n_rows: int
    n_unique_pools: int
    label_column: str | None
    label_counts: dict[str, int]
    label_rates: dict[str, float]
    source_pull_counts: dict[str, int]
    target_valid_count: int | None
    canonical_row_fingerprint: str | None
    columns: tuple[str, ...]
    normalized_columns: tuple[str, ...]
    required_columns_missing: tuple[str, ...]
    issues: tuple[LabelSotIssue, ...] = field(default_factory=tuple)

    @property
    def error_count(self) -> int:
        """Return the number of error issues."""

        return sum(1 for issue in self.issues if issue.severity == "error")

    @property
    def warning_count(self) -> int:
        """Return the number of warning issues."""

        return sum(1 for issue in self.issues if issue.severity == "warning")

    def as_dict(self) -> dict[str, object]:
        """Return a JSON-compatible summary payload."""

        return {
            "path": self.path,
            "profile": self.profile,
            "status": self.status,
            "n_rows": self.n_rows,
            "n_unique_pools": self.n_unique_pools,
            "label_column": self.label_column,
            "label_counts": self.label_counts,
            "label_rates": self.label_rates,
            "source_pull_counts": self.source_pull_counts,
            "target_valid_count": self.target_valid_count,
            "canonical_row_fingerprint": self.canonical_row_fingerprint,
            "columns": list(self.columns),
            "normalized_columns": list(self.normalized_columns),
            "required_columns_missing": list(self.required_columns_missing),
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "issues": [issue.as_dict() for issue in self.issues],
        }


class LabelSotValidationError(ValueError):
    """Raised when a label SOT file cannot be loaded or validated."""


def file_sha256(path: Path) -> str:
    """Return the SHA-256 digest for one file."""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_label_sot_frame(path: Path) -> pd.DataFrame:
    """Read a CSV or Parquet label payload.

    Args:
        path: CSV or Parquet path to read.

    Returns:
        pd.DataFrame: Loaded payload.

    Raises:
        LabelSotValidationError: If the suffix is unsupported.
    """

    suffix = path.suffix.lower()
    if suffix == ".csv":
        return pd.read_csv(path)
    if suffix == ".parquet":
        return pd.read_parquet(path)
    raise LabelSotValidationError(
        f"unsupported label SOT file type {suffix!r}; expected .csv or .parquet"
    )


def validate_label_sot_file(
    path: Path,
    *,
    profile: LabelSotProfile,
    expected_n: int | None = None,
    expected_unique_pools: int | None = None,
) -> LabelSotSummary:
    """Validate one CSV or Parquet payload and return a compact summary."""

    frame = read_label_sot_frame(path)
    return validate_label_sot_frame(
        frame,
        path=path,
        profile=profile,
        expected_n=expected_n,
        expected_unique_pools=expected_unique_pools,
    )


def validate_label_sot_frame(
    frame: pd.DataFrame,
    *,
    path: Path | None,
    profile: LabelSotProfile,
    expected_n: int | None = None,
    expected_unique_pools: int | None = None,
) -> LabelSotSummary:
    """Validate one in-memory label payload and return a compact summary."""

    original_columns = tuple(str(column) for column in frame.columns)
    normalized = frame.copy()
    normalized.columns = [str(column) for column in normalized.columns]
    issues: list[LabelSotIssue] = []

    if profile in {"rider", "reviewed_entrypoint"}:
        normalized, label_issues = _derive_label_class_from_rich_labels(normalized)
        issues.extend(label_issues)
    if profile == "full_sot":
        issues.extend(_full_sot_alias_issues(normalized))
        issues.extend(_full_sot_column_issues(normalized))
    else:
        normalized, alias_issues = _apply_aliases(normalized)
        issues.extend(alias_issues)
        normalized, label_normalization_issues = _normalize_label_class_for_non_final(
            normalized
        )
        issues.extend(label_normalization_issues)

    required_columns = _required_columns_for_profile(profile)
    missing_required = tuple(
        column for column in required_columns if column not in normalized.columns
    )
    for column in missing_required:
        severity: IssueSeverity = (
            "warning"
            if profile == "working" and column not in WORKING_MINIMUM_COLUMNS
            else "error"
        )
        issues.append(
            LabelSotIssue(
                severity,
                "REQUIRED_COLUMN_MISSING",
                f"required column {column!r} is missing",
                column,
            )
        )

    issues.extend(_validate_pool_addresses(normalized))
    issues.extend(
        _validate_expected_counts(normalized, expected_n, expected_unique_pools)
    )
    issues.extend(_validate_label_domain(normalized, profile))
    issues.extend(_validate_profile_specific_fields(normalized, profile))

    label_counts = _value_counts(normalized, "label_class", LABEL_CLASSES)
    n_rows = int(len(normalized))
    label_rates = {
        label: (count / n_rows if n_rows else 0.0)
        for label, count in label_counts.items()
    }
    source_pull_counts = _value_counts(normalized, "source_pull")
    target_valid_count = _target_valid_count(normalized)
    row_fingerprint = (
        canonical_row_fingerprint(normalized) if not _has_error(issues) else None
    )
    status: Literal["pass", "fail"] = "fail" if _has_error(issues) else "pass"
    return LabelSotSummary(
        path=str(path) if path is not None else "<dataframe>",
        profile=profile,
        status=status,
        n_rows=n_rows,
        n_unique_pools=_unique_pool_count(normalized),
        label_column="label_class" if "label_class" in normalized.columns else None,
        label_counts=label_counts,
        label_rates=label_rates,
        source_pull_counts=source_pull_counts,
        target_valid_count=target_valid_count,
        canonical_row_fingerprint=row_fingerprint,
        columns=original_columns,
        normalized_columns=tuple(str(column) for column in normalized.columns),
        required_columns_missing=missing_required,
        issues=tuple(issues),
    )


def normalize_label_sot_frame(
    frame: pd.DataFrame, *, profile: LabelSotProfile
) -> pd.DataFrame:
    """Return a copy with profile-supported aliases normalized.

    This helper is for artifact materialization. It does not validate the result;
    callers should run :func:`validate_label_sot_frame` after final shaping.
    """

    normalized = frame.copy()
    normalized.columns = [str(column) for column in normalized.columns]
    if profile != "full_sot":
        normalized, _ = _apply_aliases(normalized)
    if profile in {"rider", "reviewed_entrypoint"}:
        normalized, _ = _derive_label_class_from_rich_labels(normalized)
    return normalized


def canonical_row_fingerprint(frame: pd.DataFrame) -> str:
    """Return a row-order-independent semantic fingerprint for a dataframe."""

    ordered_columns = sorted(str(column) for column in frame.columns)
    if "pool_address" in frame.columns:
        ordered = frame.sort_values(["pool_address"], kind="mergesort")
    else:
        ordered = frame.sort_values(ordered_columns, kind="mergesort")
    records = [
        {column: _json_safe_value(row[column]) for column in ordered_columns}
        for row in ordered.loc[:, ordered_columns].to_dict(orient="records")
    ]
    payload = json.dumps(records, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _required_columns_for_profile(profile: LabelSotProfile) -> tuple[str, ...]:
    if profile == "full_sot":
        return FULL_SOT_REQUIRED_COLUMNS
    if profile == "working":
        return WORKING_MINIMUM_COLUMNS
    if profile == "rider":
        return RIDER_MINIMUM_COLUMNS
    return REVIEWED_ENTRYPOINT_REQUIRED_COLUMNS


def _apply_aliases(frame: pd.DataFrame) -> tuple[pd.DataFrame, list[LabelSotIssue]]:
    normalized = frame.copy()
    issues: list[LabelSotIssue] = []
    for canonical_column, aliases in ALIAS_COLUMNS.items():
        if canonical_column in normalized.columns:
            issues.extend(
                _alias_conflict_issues(
                    normalized,
                    canonical_column=canonical_column,
                    aliases=aliases,
                )
            )
            continue
        present_aliases = [alias for alias in aliases if alias in normalized.columns]
        if not present_aliases:
            continue
        alias = present_aliases[0]
        normalized[canonical_column] = normalized[alias]
        issues.extend(
            _alias_conflict_issues(
                normalized,
                canonical_column=canonical_column,
                aliases=aliases,
            )
        )
        issues.append(
            LabelSotIssue(
                "warning",
                "ALIAS_COLUMN_USED",
                f"accepted alias {alias!r} as {canonical_column!r}",
                alias,
            )
        )
    return normalized, issues


def _alias_conflict_issues(
    frame: pd.DataFrame,
    *,
    canonical_column: str,
    aliases: tuple[str, ...],
) -> list[LabelSotIssue]:
    if canonical_column not in {"source_pull", "label_class"}:
        return []

    issues: list[LabelSotIssue] = []
    canonical_values = _normalized_alias_comparison_values(
        canonical_column,
        frame[canonical_column],
    )
    for alias in aliases:
        if alias not in frame.columns:
            continue
        alias_values = _normalized_alias_comparison_values(
            canonical_column,
            frame[alias],
        )
        mismatch = (
            canonical_values.notna()
            & alias_values.notna()
            & canonical_values.ne(alias_values)
        )
        if mismatch.any():
            code = (
                "SOURCE_PULL_ALIAS_CONFLICT"
                if canonical_column == "source_pull"
                else "LABEL_CLASS_ALIAS_CONFLICT"
            )
            issues.append(
                LabelSotIssue(
                    "error",
                    code,
                    f"{alias!r} conflicts with canonical {canonical_column}",
                    alias,
                )
            )
    return issues


def _normalized_alias_comparison_values(
    canonical_column: str,
    values: pd.Series,
) -> pd.Series:
    comparable = values.astype("string").str.strip()
    if canonical_column == "label_class":
        comparable = comparable.str.lower().map(
            lambda value: LABEL_SYNONYM_TO_CLASS.get(value, value)
        )
    return comparable


def _full_sot_alias_issues(frame: pd.DataFrame) -> list[LabelSotIssue]:
    issues: list[LabelSotIssue] = []
    for canonical_column, aliases in ALIAS_COLUMNS.items():
        for alias in aliases:
            if alias in frame.columns:
                issues.append(
                    LabelSotIssue(
                        "error",
                        "ALIAS_COLUMN_IN_FULL_SOT",
                        f"full_sot must use {canonical_column!r}, not alias {alias!r}",
                        alias,
                    )
                )
    return issues


def _full_sot_column_issues(frame: pd.DataFrame) -> list[LabelSotIssue]:
    allowed_columns = set(FULL_SOT_REQUIRED_COLUMNS)
    extra_columns = sorted(set(frame.columns) - allowed_columns)
    return [
        LabelSotIssue(
            "error",
            "EXTRA_COLUMN_IN_FULL_SOT",
            f"full_sot has non-canonical extra column {column!r}",
            column,
        )
        for column in extra_columns
    ]


def _derive_label_class_from_rich_labels(
    frame: pd.DataFrame,
) -> tuple[pd.DataFrame, list[LabelSotIssue]]:
    if "stage2_buyside_model_label" not in frame.columns:
        return frame, []

    normalized = frame.copy()
    rich_labels = normalized["stage2_buyside_model_label"].astype("string")
    derived = rich_labels.map(MODEL_LABEL_TO_CLASS)
    if "label_class" in normalized.columns:
        existing = normalized["label_class"].astype("string").str.strip().str.lower()
        existing = existing.map(lambda value: LABEL_SYNONYM_TO_CLASS.get(value, value))
        mismatch = existing.notna() & derived.notna() & existing.ne(derived)
        if mismatch.any():
            return (
                normalized,
                [
                    LabelSotIssue(
                        "error",
                        "RICH_LABEL_CLASS_CONFLICT",
                        "label_class conflicts with stage2_buyside_model_label-derived class",
                        "label_class",
                    )
                ],
            )
        normalized["label_class"] = existing
        return normalized, []

    normalized["label_class"] = derived
    return (
        normalized,
        [
            LabelSotIssue(
                "warning",
                "RICH_LABEL_DERIVED",
                "derived label_class from stage2_buyside_model_label",
                "stage2_buyside_model_label",
            )
        ],
    )


def _normalize_label_class_for_non_final(
    frame: pd.DataFrame,
) -> tuple[pd.DataFrame, list[LabelSotIssue]]:
    if "label_class" not in frame.columns:
        return frame, []
    normalized = frame.copy()
    original = normalized["label_class"].astype("string")
    stripped_lower = original.str.strip().str.lower()
    canonical = stripped_lower.map(
        lambda value: LABEL_SYNONYM_TO_CLASS.get(value, value)
    )
    changed_mask = original.notna() & original.ne(canonical)
    normalized["label_class"] = canonical
    issues: list[LabelSotIssue] = []
    if changed_mask.any():
        changed_values = sorted(original.loc[changed_mask].dropna().unique().tolist())
        issues.append(
            LabelSotIssue(
                "warning",
                "LABEL_CLASS_NORMALIZED",
                f"normalized label_class values to four-class label domain: {changed_values}",
                "label_class",
            )
        )
    return normalized, issues


def _validate_pool_addresses(frame: pd.DataFrame) -> list[LabelSotIssue]:
    if "pool_address" not in frame.columns:
        return [
            LabelSotIssue(
                "error",
                "POOL_ADDRESS_MISSING",
                "payload is missing pool_address",
                "pool_address",
            )
        ]
    issues: list[LabelSotIssue] = []
    pool_addresses = frame["pool_address"].astype("string")
    if pool_addresses.isna().any():
        issues.append(
            LabelSotIssue(
                "error",
                "POOL_ADDRESS_NULL",
                "pool_address contains null values",
                "pool_address",
            )
        )
    if pool_addresses.fillna("").str.strip().eq("").any():
        issues.append(
            LabelSotIssue(
                "error",
                "POOL_ADDRESS_BLANK",
                "pool_address contains blank values",
                "pool_address",
            )
        )
    if pool_addresses.duplicated(keep=False).any():
        duplicate_count = int(pool_addresses.duplicated(keep=False).sum())
        issues.append(
            LabelSotIssue(
                "error",
                "POOL_ADDRESS_DUPLICATE",
                f"pool_address contains duplicate rows ({duplicate_count} duplicated row occurrences)",
                "pool_address",
            )
        )
    return issues


def _validate_expected_counts(
    frame: pd.DataFrame,
    expected_n: int | None,
    expected_unique_pools: int | None,
) -> list[LabelSotIssue]:
    issues: list[LabelSotIssue] = []
    if expected_n is not None and int(len(frame)) != expected_n:
        issues.append(
            LabelSotIssue(
                "error",
                "EXPECTED_N_MISMATCH",
                f"expected {expected_n} rows, found {int(len(frame))}",
            )
        )
    if expected_unique_pools is not None:
        actual_unique = _unique_pool_count(frame)
        if actual_unique != expected_unique_pools:
            issues.append(
                LabelSotIssue(
                    "error",
                    "EXPECTED_UNIQUE_POOL_MISMATCH",
                    f"expected {expected_unique_pools} unique pools, found {actual_unique}",
                    "pool_address",
                )
            )
    return issues


def _validate_label_domain(
    frame: pd.DataFrame, profile: LabelSotProfile
) -> list[LabelSotIssue]:
    if "label_class" not in frame.columns:
        return [
            LabelSotIssue(
                "error",
                "LABEL_CLASS_MISSING",
                "payload is missing label_class",
                "label_class",
            )
        ]
    labels = frame["label_class"].astype("string")
    comparable_labels = (
        labels if profile == "full_sot" else labels.str.strip().str.lower()
    )
    invalid = sorted(
        str(value)
        for value in comparable_labels.dropna().unique().tolist()
        if value not in LABEL_CLASSES
    )
    issues: list[LabelSotIssue] = []
    if labels.isna().any():
        issues.append(
            LabelSotIssue(
                "error",
                "LABEL_CLASS_NULL",
                "label_class contains null values",
                "label_class",
            )
        )
    if invalid:
        issues.append(
            LabelSotIssue(
                "error",
                "LABEL_CLASS_INVALID",
                f"label_class contains values outside {LABEL_CLASSES}: {invalid}",
                "label_class",
            )
        )
    return issues


def _validate_profile_specific_fields(
    frame: pd.DataFrame,
    profile: LabelSotProfile,
) -> list[LabelSotIssue]:
    issues: list[LabelSotIssue] = []
    if profile == "full_sot":
        issues.extend(_validate_yes_no_columns(frame, FULL_SOT_REQUIRED_COLUMNS))
        issues.extend(_validate_full_sot_target(frame))
        issues.extend(_validate_split_and_dataset(frame))
        return issues
    if profile in {"working", "rider"}:
        issues.extend(_validate_non_final_source_boundaries(frame))
        if profile == "rider":
            issues.extend(_validate_display_color_model_label_consistency(frame))
    if profile == "reviewed_entrypoint":
        issues.extend(_validate_reviewed_entrypoint(frame))
    return issues


def _validate_yes_no_columns(
    frame: pd.DataFrame,
    required_columns: tuple[str, ...],
) -> list[LabelSotIssue]:
    columns = (
        "survived_g0g1",
        "survived_post_g0g1_full_cascade",
        "post_notouch_survivor",
        "r_realizable_60s_at_3min_valid",
        "target_all_null",
        "target_any_valid",
    )
    issues: list[LabelSotIssue] = []
    for column in columns:
        if column not in frame.columns:
            continue
        values = frame[column].astype("string")
        invalid = sorted(
            str(value)
            for value in values.dropna().unique().tolist()
            if value not in YES_NO_VALUES
        )
        if values.isna().any() or invalid:
            issues.append(
                LabelSotIssue(
                    "error",
                    "YES_NO_COLUMN_INVALID",
                    f"{column} must contain only yes/no values",
                    column,
                )
            )
    for column in required_columns:
        if column.endswith("_valid") and column not in frame.columns:
            issues.append(
                LabelSotIssue(
                    "error",
                    "VALIDITY_COLUMN_MISSING",
                    f"required validity column {column!r} is missing",
                    column,
                )
            )
    return issues


def _validate_full_sot_target(frame: pd.DataFrame) -> list[LabelSotIssue]:
    target_column = "r_realizable_60s_at_3min"
    valid_column = "r_realizable_60s_at_3min_valid"
    any_valid_column = "target_any_valid"
    all_null_column = "target_all_null"
    if target_column not in frame.columns:
        return []
    converted = pd.to_numeric(frame[target_column], errors="coerce")
    invalid_non_null = frame[target_column].notna() & converted.isna()
    issues: list[LabelSotIssue] = []
    if invalid_non_null.any():
        issues.append(
            LabelSotIssue(
                "error",
                "TARGET_COLUMN_NON_NUMERIC",
                f"{target_column} contains non-numeric non-null values",
                target_column,
            )
        )
    if valid_column in frame.columns:
        target_present = converted.notna()
        target_marked_valid = frame[valid_column].astype("string").eq("yes")
        if target_present.ne(target_marked_valid).any():
            issues.append(
                LabelSotIssue(
                    "error",
                    "TARGET_VALIDITY_MISMATCH",
                    f"{valid_column} must be yes exactly when {target_column} is present",
                    valid_column,
                )
            )
    if {valid_column, any_valid_column}.issubset(frame.columns):
        target_marked_valid = frame[valid_column].astype("string").eq("yes")
        any_valid = frame[any_valid_column].astype("string").eq("yes")
        if (target_marked_valid & ~any_valid).any():
            issues.append(
                LabelSotIssue(
                    "error",
                    "T3_TARGET_VALID_WITHOUT_ANY_TARGET_VALID",
                    f"{any_valid_column} must be yes when {valid_column} is yes",
                    any_valid_column,
                )
            )
    if {any_valid_column, all_null_column}.issubset(frame.columns):
        any_valid = frame[any_valid_column].astype("string").eq("yes")
        all_null = frame[all_null_column].astype("string").eq("yes")
        if any_valid.eq(all_null).any():
            issues.append(
                LabelSotIssue(
                    "error",
                    "TARGET_ANY_VALID_ALL_NULL_CONFLICT",
                    f"{any_valid_column} and {all_null_column} must be complementary",
                    any_valid_column,
                )
            )
    return issues


def _validate_non_final_source_boundaries(frame: pd.DataFrame) -> list[LabelSotIssue]:
    """Guard holdout boundaries for shortened working/rider payloads."""

    if "source_pull" not in frame.columns:
        return []

    pulls = frame["source_pull"].astype("string").str.strip()
    observed_pulls = set(pulls.dropna().unique().tolist())
    issues: list[LabelSotIssue] = []
    unknown = sorted(observed_pulls - set(SOURCE_PULL_TO_DATASET_ID))
    if unknown:
        issues.append(
            LabelSotIssue(
                "error",
                "SOURCE_PULL_INVALID",
                f"payload contains unknown source_pull values: {unknown}",
                "source_pull",
            )
        )
    if "J" in observed_pulls:
        issues.append(
            LabelSotIssue(
                "error",
                "PULL_J_LABELS_PRESENT",
                "Pull J labels are sealed and must not appear in label working/rider payloads",
                "source_pull",
            )
        )
    if "I" in observed_pulls:
        if "split_role" not in frame.columns:
            issues.append(
                LabelSotIssue(
                    "error",
                    "PULL_I_SPLIT_ROLE_REQUIRED",
                    "Pull I rows require split_role=dev_validation in label working/rider payloads",
                    "split_role",
                )
            )
        else:
            pull_i_splits = set(
                frame.loc[pulls.eq("I"), "split_role"]
                .astype("string")
                .str.strip()
                .dropna()
                .unique()
                .tolist()
            )
            if pull_i_splits != {"dev_validation"}:
                issues.append(
                    LabelSotIssue(
                        "error",
                        "PULL_I_SPLIT_ROLE_INVALID",
                        f"Pull I rows must be dev_validation only, found {sorted(pull_i_splits)}",
                        "split_role",
                    )
                )
    return issues


def _validate_split_and_dataset(frame: pd.DataFrame) -> list[LabelSotIssue]:
    issues: list[LabelSotIssue] = []
    for column in ("source_pull", "dataset_id", "split_role", "label_basis"):
        if column not in frame.columns:
            continue
        values = frame[column].astype("string")
        if values.isna().any() or values.str.strip().eq("").any():
            issues.append(
                LabelSotIssue(
                    "error",
                    "FULL_SOT_SOURCE_FIELD_INVALID",
                    f"{column} must be non-null and non-blank in full_sot",
                    column,
                )
            )
    if "split_role" in frame.columns:
        split_roles = set(
            frame["split_role"].astype("string").dropna().unique().tolist()
        )
        if split_roles != {"train_build"}:
            issues.append(
                LabelSotIssue(
                    "error",
                    "SPLIT_ROLE_INVALID_FOR_FULL_SOT",
                    f"full_sot split_role must be train_build only, found {sorted(split_roles)}",
                    "split_role",
                )
            )
    if "source_pull" in frame.columns and "dataset_id" in frame.columns:
        pulls = frame["source_pull"].astype("string")
        dataset_ids = frame["dataset_id"].astype("string")
        observed_pulls = set(pulls.dropna().unique().tolist())
        unknown_or_disallowed = sorted(observed_pulls - FULL_SOT_ALLOWED_SOURCE_PULLS)
        if unknown_or_disallowed:
            issues.append(
                LabelSotIssue(
                    "error",
                    "SOURCE_PULL_INVALID_FOR_FULL_SOT",
                    f"full_sot source_pull must be A-H train/build only, found {unknown_or_disallowed}",
                    "source_pull",
                )
            )
        for source_pull in sorted(FULL_SOT_ALLOWED_SOURCE_PULLS):
            expected_dataset_id = SOURCE_PULL_TO_DATASET_ID[source_pull]
            mask = pulls.eq(source_pull)
            if not mask.any():
                continue
            invalid = sorted(
                dataset_ids.loc[mask & ~dataset_ids.eq(expected_dataset_id)]
                .dropna()
                .unique()
                .tolist()
            )
            if invalid:
                issues.append(
                    LabelSotIssue(
                        "error",
                        "DATASET_ID_SOURCE_PULL_MISMATCH",
                        f"source_pull {source_pull} expects dataset_id {expected_dataset_id}, found {invalid}",
                        "dataset_id",
                    )
                )
    return issues


def _validate_reviewed_entrypoint(frame: pd.DataFrame) -> list[LabelSotIssue]:
    issues: list[LabelSotIssue] = []
    for column in REVIEWED_ENTRYPOINT_REQUIRED_COLUMNS:
        if column not in frame.columns:
            continue
        values = frame[column]
        if values.isna().any():
            issues.append(
                LabelSotIssue(
                    "error",
                    "REVIEWED_PROVENANCE_FIELD_NULL",
                    f"{column} contains null values",
                    column,
                )
            )
        if values.astype("string").str.strip().eq("").any():
            issues.append(
                LabelSotIssue(
                    "error",
                    "REVIEWED_PROVENANCE_FIELD_BLANK",
                    f"{column} contains blank values",
                    column,
                )
            )
    if "manual_reviewed" in frame.columns:
        reviewed_values = _truthy_mask(frame["manual_reviewed"])
        if not reviewed_values.all():
            issues.append(
                LabelSotIssue(
                    "error",
                    "REVIEWED_ENTRYPOINT_UNREVIEWED_ROWS",
                    "reviewed_entrypoint contains rows where manual_reviewed is not true",
                    "manual_reviewed",
                )
            )
    if "manual_reviewer" in frame.columns:
        reviewers = set(frame["manual_reviewer"].astype("string").dropna().unique())
        if len(reviewers) != 1:
            issues.append(
                LabelSotIssue(
                    "error",
                    "REVIEWED_ENTRYPOINT_REVIEWER_INVALID",
                    "reviewed_entrypoint must use exactly one nonblank reviewer "
                    f"identifier, found {sorted(reviewers)}",
                    "manual_reviewer",
                )
            )
    if "manual_review_status" in frame.columns:
        statuses = frame["manual_review_status"].astype("string").str.strip()
        invalid = sorted(
            str(value)
            for value in statuses.dropna().unique().tolist()
            if value not in REVIEWED_STATUS_VALUES
        )
        if invalid:
            issues.append(
                LabelSotIssue(
                    "error",
                    "REVIEWED_ENTRYPOINT_STATUS_INVALID",
                    f"manual_review_status contains invalid values: {invalid}",
                    "manual_review_status",
                )
            )
    if "stage2_buyside_label_derivation" in frame.columns:
        derivations = (
            frame["stage2_buyside_label_derivation"].astype("string").str.strip()
        )
        invalid = sorted(
            str(value)
            for value in derivations.dropna().unique().tolist()
            if value not in REVIEWED_LABEL_DERIVATION_VALUES
        )
        if invalid:
            issues.append(
                LabelSotIssue(
                    "error",
                    "STAGE2_LABEL_DERIVATION_INVALID",
                    f"stage2_buyside_label_derivation contains invalid values: {invalid}",
                    "stage2_buyside_label_derivation",
                )
            )
    if "manual_reviewed_at" in frame.columns:
        reviewed_at = pd.to_datetime(
            frame["manual_reviewed_at"],
            errors="coerce",
            format="mixed",
        )
        if reviewed_at.isna().any():
            issues.append(
                LabelSotIssue(
                    "error",
                    "REVIEWED_ENTRYPOINT_REVIEWED_AT_INVALID",
                    "manual_reviewed_at contains unparsable date values",
                    "manual_reviewed_at",
                )
            )
    if "stage2_buyside_model_label" in frame.columns:
        labels = frame["stage2_buyside_model_label"].astype("string")
        invalid = sorted(
            str(value)
            for value in labels.dropna().unique().tolist()
            if value not in MODEL_LABEL_TO_CLASS
        )
        if labels.isna().any() or invalid:
            issues.append(
                LabelSotIssue(
                    "error",
                    "STAGE2_MODEL_LABEL_INVALID",
                    f"stage2_buyside_model_label contains invalid values: {invalid}",
                    "stage2_buyside_model_label",
                )
            )
    issues.extend(_validate_display_color_model_label_consistency(frame))
    if "source_pull" in frame.columns:
        pulls = set(frame["source_pull"].astype("string").dropna().unique().tolist())
        unknown = sorted(pulls - set(SOURCE_PULL_TO_DATASET_ID))
        if unknown:
            issues.append(
                LabelSotIssue(
                    "error",
                    "REVIEWED_SOURCE_PULL_INVALID",
                    f"reviewed_entrypoint contains unknown source_pull values: {unknown}",
                    "source_pull",
                )
            )
        if "J" in pulls:
            issues.append(
                LabelSotIssue(
                    "error",
                    "PULL_J_LABELS_PRESENT",
                    "reviewed entrypoint must not contain Pull J labels",
                    "source_pull",
                )
            )
    if {"source_pull", "dataset_pull_id"}.issubset(frame.columns):
        source_pull_values = frame["source_pull"].astype("string").str.strip()
        dataset_pull_ids = frame["dataset_pull_id"].astype("string").str.strip()
        for source_pull, expected_dataset_id in SOURCE_PULL_TO_DATASET_ID.items():
            mask = source_pull_values.eq(source_pull)
            if not mask.any():
                continue
            invalid = sorted(
                dataset_pull_ids.loc[mask & ~dataset_pull_ids.eq(expected_dataset_id)]
                .dropna()
                .unique()
                .tolist()
            )
            if invalid:
                issues.append(
                    LabelSotIssue(
                        "error",
                        "DATASET_PULL_ID_SOURCE_PULL_MISMATCH",
                        f"source_pull {source_pull} expects dataset_pull_id {expected_dataset_id}, found {invalid}",
                        "dataset_pull_id",
                    )
                )
    if {"source_pull", "split_role"}.issubset(frame.columns):
        pull_i_splits = set(
            frame.loc[
                frame["source_pull"].astype("string").eq("I"),
                "split_role",
            ]
            .astype("string")
            .dropna()
            .unique()
            .tolist()
        )
        if pull_i_splits and pull_i_splits != {"dev_validation"}:
            issues.append(
                LabelSotIssue(
                    "error",
                    "PULL_I_SPLIT_ROLE_INVALID",
                    f"Pull I rows must be dev_validation only, found {sorted(pull_i_splits)}",
                    "split_role",
                )
            )
        non_i_mask = ~frame["source_pull"].astype("string").eq("I")
        non_i_splits = set(
            frame.loc[non_i_mask, "split_role"]
            .astype("string")
            .dropna()
            .unique()
            .tolist()
        )
        if non_i_splits and non_i_splits != {"train_build"}:
            issues.append(
                LabelSotIssue(
                    "error",
                    "TRAIN_BUILD_SPLIT_ROLE_INVALID",
                    f"Non-Pull-I reviewed rows must be train_build only, found {sorted(non_i_splits)}",
                    "split_role",
                )
            )
    return issues


def _validate_display_color_model_label_consistency(
    frame: pd.DataFrame,
) -> list[LabelSotIssue]:
    if not {"stage2_buyside_display_color", "stage2_buyside_model_label"}.issubset(
        frame.columns
    ):
        return []

    display_classes = (
        frame["stage2_buyside_display_color"]
        .astype("string")
        .str.strip()
        .str.lower()
        .map(lambda value: LABEL_SYNONYM_TO_CLASS.get(value, value))
    )
    model_classes = (
        frame["stage2_buyside_model_label"].astype("string").map(MODEL_LABEL_TO_CLASS)
    )
    mismatch = (
        display_classes.notna()
        & model_classes.notna()
        & display_classes.ne(model_classes)
    )
    if not mismatch.any():
        return []
    return [
        LabelSotIssue(
            "error",
            "DISPLAY_COLOR_MODEL_LABEL_CONFLICT",
            "stage2_buyside_display_color conflicts with stage2_buyside_model_label-derived class",
            "stage2_buyside_display_color",
        )
    ]


def _target_valid_count(frame: pd.DataFrame) -> int | None:
    valid_column = "r_realizable_60s_at_3min_valid"
    target_column = "r_realizable_60s_at_3min"
    if valid_column in frame.columns:
        return int(_truthy_mask(frame[valid_column]).sum())
    if target_column in frame.columns:
        return int(frame[target_column].notna().sum())
    return None


def _truthy_mask(series: pd.Series) -> pd.Series:
    """Return a boolean mask for true/yes/1 values."""

    if pd.api.types.is_bool_dtype(series):
        return series.fillna(False).astype(bool)
    values = series.astype("string").str.strip().str.lower()
    return values.isin({"yes", "true", "1"})


def _value_counts(
    frame: pd.DataFrame,
    column: str,
    expected_values: tuple[str, ...] | None = None,
) -> dict[str, int]:
    if column not in frame.columns:
        return {}
    counts = {
        str(key): int(value)
        for key, value in frame[column]
        .astype("string")
        .value_counts()
        .sort_index()
        .items()
    }
    if expected_values is None:
        return counts
    return {value: counts.get(value, 0) for value in expected_values}


def _unique_pool_count(frame: pd.DataFrame) -> int:
    if "pool_address" not in frame.columns:
        return 0
    return int(frame["pool_address"].astype("string").nunique(dropna=True))


def _has_error(issues: list[LabelSotIssue]) -> bool:
    return any(issue.severity == "error" for issue in issues)


def _json_safe_value(value: object) -> JsonValue:
    if value is None:
        return None
    if pd.isna(value):
        return None
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)
