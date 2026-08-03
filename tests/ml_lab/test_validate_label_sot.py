"""Tests for the label SOT payload validator."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from dev.ml_lab.lib.label_sot_validation import validate_label_sot_frame
from dev.ml_lab.scripts.validate_label_sot import main as validate_label_sot_main


def _full_sot_frame() -> pd.DataFrame:
    """Return a minimal valid full-SOT fixture."""

    return pd.DataFrame(
        [
            {
                "pool_address": "pool_ad",
                "source_pull": "AD",
                "dataset_id": "fresh_pumpswap_pull_ad_v1",
                "split_role": "train_build",
                "label_class": "red",
                "survived_g0g1": "yes",
                "survived_post_g0g1_full_cascade": "yes",
                "post_notouch_survivor": "no",
                "r_realizable_60s_at_3min": 1.5,
                "r_realizable_60s_at_3min_valid": "yes",
                "target_all_null": "no",
                "target_any_valid": "yes",
                "label_basis": "fixture",
            },
            {
                "pool_address": "pool_h",
                "source_pull": "H",
                "dataset_id": "fresh_pumpswap_pull_h_v1",
                "split_role": "train_build",
                "label_class": "green",
                "survived_g0g1": "no",
                "survived_post_g0g1_full_cascade": "no",
                "post_notouch_survivor": "no",
                "r_realizable_60s_at_3min": None,
                "r_realizable_60s_at_3min_valid": "no",
                "target_all_null": "yes",
                "target_any_valid": "no",
                "label_basis": "fixture",
            },
        ]
    )


def test_full_sot_profile_passes_and_reports_base_rates() -> None:
    """The strict final-SOT profile should pass canonical columns."""

    summary = validate_label_sot_frame(
        _full_sot_frame(),
        path=None,
        profile="full_sot",
        expected_n=2,
        expected_unique_pools=2,
    )

    assert summary.status == "pass"
    assert summary.label_counts == {"red": 1, "green": 1, "gray": 0, "unsure": 0}
    assert summary.label_rates["red"] == 0.5
    assert summary.source_pull_counts == {"AD": 1, "H": 1}
    assert summary.target_valid_count == 1
    assert summary.canonical_row_fingerprint is not None


def test_full_sot_profile_rejects_alias_columns() -> None:
    """The final profile should not accept working-file alias columns."""

    frame = _full_sot_frame().rename(
        columns={
            "source_pull": "pull",
            "label_class": "label",
            "r_realizable_60s_at_3min": "r_realizable_t3",
        }
    )

    summary = validate_label_sot_frame(frame, path=None, profile="full_sot")

    assert summary.status == "fail"
    codes = {issue.code for issue in summary.issues}
    assert "ALIAS_COLUMN_IN_FULL_SOT" in codes
    assert "REQUIRED_COLUMN_MISSING" in codes


def test_full_sot_profile_rejects_extra_columns() -> None:
    """The final profile should be an exact canonical schema."""

    frame = _full_sot_frame()
    frame["review_note"] = "not allowed in final SOT"

    summary = validate_label_sot_frame(frame, path=None, profile="full_sot")

    assert summary.status == "fail"
    assert "EXTRA_COLUMN_IN_FULL_SOT" in {issue.code for issue in summary.issues}


def test_full_sot_profile_rejects_non_exact_label_values() -> None:
    """The final profile should not silently normalize labels."""

    frame = _full_sot_frame()
    frame.loc[0, "label_class"] = "RED"

    summary = validate_label_sot_frame(frame, path=None, profile="full_sot")

    assert summary.status == "fail"
    assert "LABEL_CLASS_INVALID" in {issue.code for issue in summary.issues}
    assert summary.label_counts["red"] == 0


def test_full_sot_profile_rejects_null_and_unknown_source_fields() -> None:
    """The final profile should fail closed on source identity drift."""

    frame = _full_sot_frame()
    frame.loc[0, "dataset_id"] = None
    frame.loc[1, "source_pull"] = "K"

    summary = validate_label_sot_frame(frame, path=None, profile="full_sot")

    codes = {issue.code for issue in summary.issues}
    assert summary.status == "fail"
    assert "FULL_SOT_SOURCE_FIELD_INVALID" in codes
    assert "SOURCE_PULL_INVALID_FOR_FULL_SOT" in codes


def test_full_sot_profile_rejects_target_validity_mismatch() -> None:
    """The final profile should reject T3 value/validity contradictions."""

    frame = _full_sot_frame()
    frame.loc[0, "r_realizable_60s_at_3min"] = None
    frame.loc[0, "r_realizable_60s_at_3min_valid"] = "yes"

    summary = validate_label_sot_frame(frame, path=None, profile="full_sot")

    assert summary.status == "fail"
    assert "TARGET_VALIDITY_MISMATCH" in {issue.code for issue in summary.issues}


def test_full_sot_profile_rejects_target_flag_conflicts() -> None:
    """The final profile should reject impossible target-valid flag pairs."""

    frame = _full_sot_frame()
    frame.loc[0, "target_any_valid"] = "yes"
    frame.loc[0, "target_all_null"] = "yes"

    summary = validate_label_sot_frame(frame, path=None, profile="full_sot")

    assert summary.status == "fail"
    assert "TARGET_ANY_VALID_ALL_NULL_CONFLICT" in {
        issue.code for issue in summary.issues
    }


def test_working_profile_accepts_alias_columns_with_warnings() -> None:
    """Working files can use short aliases but still get base-rate summaries."""

    frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "pull": "AD",
                "label": "red",
                "r_realizable_t3": 2.0,
                "r_realizable_t3_valid": "yes",
            },
            {
                "pool_address": "pool_b",
                "pull": "E",
                "label": "gray",
                "r_realizable_t3": None,
                "r_realizable_t3_valid": "no",
            },
        ]
    )

    summary = validate_label_sot_frame(frame, path=None, profile="working")

    assert summary.status == "pass"
    assert summary.warning_count == 4
    assert summary.label_counts["red"] == 1
    assert summary.label_counts["gray"] == 1
    assert summary.source_pull_counts == {"AD": 1, "E": 1}
    assert summary.target_valid_count == 1


def test_working_profile_normalizes_label_case_with_warning() -> None:
    """Working files can be normalized, but the warning must be visible."""

    frame = pd.DataFrame(
        [
            {"pool_address": "pool_a", "label": " RED "},
            {"pool_address": "pool_b", "label": "emerald"},
        ]
    )

    summary = validate_label_sot_frame(frame, path=None, profile="working")

    assert summary.status == "pass"
    assert summary.label_counts["red"] == 1
    assert summary.label_counts["green"] == 1
    assert "LABEL_CLASS_NORMALIZED" in {issue.code for issue in summary.issues}


def test_working_profile_rejects_label_alias_conflict() -> None:
    """Conflicting label aliases should not pass in working files."""

    frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "label": "green",
                "display_color": "red",
            }
        ]
    )

    summary = validate_label_sot_frame(frame, path=None, profile="working")

    assert summary.status == "fail"
    assert "LABEL_CLASS_ALIAS_CONFLICT" in {issue.code for issue in summary.issues}


def test_working_profile_rejects_pull_i_j_boundary_violations() -> None:
    """Working files can be short, but not vague about Pull I/J boundaries."""

    frame = pd.DataFrame(
        [
            {"pool_address": "pool_i", "pull": "I", "label": "red"},
            {"pool_address": "pool_j", "pull": "J", "label": "green"},
        ]
    )

    summary = validate_label_sot_frame(frame, path=None, profile="working")

    assert summary.status == "fail"
    codes = {issue.code for issue in summary.issues}
    assert "PULL_I_SPLIT_ROLE_REQUIRED" in codes
    assert "PULL_J_LABELS_PRESENT" in codes


def test_working_profile_rejects_source_pull_alias_conflict() -> None:
    """Conflicting source aliases should not hide sealed-pull rows."""

    frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_j",
                "source_pull": "H",
                "pull": "J",
                "label": "green",
            }
        ]
    )

    summary = validate_label_sot_frame(frame, path=None, profile="working")

    assert summary.status == "fail"
    assert "SOURCE_PULL_ALIAS_CONFLICT" in {issue.code for issue in summary.issues}


def test_rider_profile_rejects_bad_pull_i_split() -> None:
    """Rider files should preserve the Pull I dev-validation boundary."""

    frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_i",
                "source_pull": "I",
                "split_role": "train_build",
                "stage2_buyside_model_label": "negative_red_price_manipulated",
            }
        ]
    )

    summary = validate_label_sot_frame(frame, path=None, profile="rider")

    assert summary.status == "fail"
    assert "PULL_I_SPLIT_ROLE_INVALID" in {issue.code for issue in summary.issues}


def test_rider_profile_rejects_display_color_model_label_conflict() -> None:
    """Rider rich labels should not hide display/model contradictions."""

    frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "stage2_buyside_display_color": "red",
                "stage2_buyside_model_label": "positive_organic_desirable_winner",
            }
        ]
    )

    summary = validate_label_sot_frame(frame, path=None, profile="rider")

    assert summary.status == "fail"
    assert "DISPLAY_COLOR_MODEL_LABEL_CONFLICT" in {
        issue.code for issue in summary.issues
    }


def test_rider_profile_rejects_label_alias_model_label_conflict() -> None:
    """Rider label aliases should not contradict model-derived labels."""

    frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "label": "red",
                "stage2_buyside_model_label": "positive_organic_desirable_winner",
            }
        ]
    )

    summary = validate_label_sot_frame(frame, path=None, profile="rider")

    assert summary.status == "fail"
    assert "LABEL_CLASS_ALIAS_CONFLICT" in {issue.code for issue in summary.issues}


def test_rider_profile_derives_four_class_labels_from_stage2_model_label() -> None:
    """Riders can use the rich Stage 2 model-label vocabulary."""

    frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_a",
                "stage2_buyside_model_label": "positive_organic_desirable_winner",
            },
            {
                "pool_address": "pool_b",
                "stage2_buyside_model_label": "negative_rugpull_only",
            },
            {
                "pool_address": "pool_c",
                "stage2_buyside_model_label": "unsure_review_anchor",
            },
        ]
    )

    summary = validate_label_sot_frame(frame, path=None, profile="rider")

    assert summary.status == "pass"
    assert summary.label_counts == {"red": 1, "green": 1, "gray": 0, "unsure": 1}
    assert {issue.code for issue in summary.issues} == {"RICH_LABEL_DERIVED"}


def _reviewed_entrypoint_frame() -> pd.DataFrame:
    """Return a minimal valid reviewed-entrypoint fixture."""

    return pd.DataFrame(
        [
            {
                "pool_address": "pool_h",
                "source_pull": "H",
                "split_role": "train_build",
                "manual_reviewed": True,
                "manual_reviewer": "reviewer_1",
                "manual_review_status": "reviewed",
                "manual_reviewed_at": "2026-06-11",
                "stage2_buyside_display_color": "emerald",
                "stage2_buyside_model_label": "positive_organic_desirable_winner",
                "stage2_buyside_label_derivation": "reviewer_label_preserved",
                "r_realizable_60s_at_3min_valid": True,
            },
            {
                "pool_address": "pool_i",
                "source_pull": "I",
                "split_role": "dev_validation",
                "manual_reviewed": True,
                "manual_reviewer": "reviewer_1",
                "manual_review_status": "reviewed",
                "manual_reviewed_at": "2026-06-11",
                "stage2_buyside_display_color": "red",
                "stage2_buyside_model_label": "negative_red_price_manipulated",
                "stage2_buyside_label_derivation": "reviewer_label_preserved",
                "r_realizable_60s_at_3min_valid": False,
            },
        ]
    )


def test_reviewed_entrypoint_profile_requires_complete_review_metadata() -> None:
    """Reviewed entrypoints should not pass as four-column fake files."""

    frame = _reviewed_entrypoint_frame().drop(
        columns=["manual_reviewer", "manual_reviewed_at"]
    )

    summary = validate_label_sot_frame(frame, path=None, profile="reviewed_entrypoint")

    assert summary.status == "fail"
    assert "REQUIRED_COLUMN_MISSING" in {issue.code for issue in summary.issues}


def test_reviewed_entrypoint_profile_rejects_label_class_conflicts() -> None:
    """An explicit label_class cannot contradict the rich Stage 2 model label."""

    frame = _reviewed_entrypoint_frame()
    frame["label_class"] = ["red", "red"]

    summary = validate_label_sot_frame(frame, path=None, profile="reviewed_entrypoint")

    assert summary.status == "fail"
    assert "RICH_LABEL_CLASS_CONFLICT" in {issue.code for issue in summary.issues}


def test_reviewed_entrypoint_profile_requires_one_reviewer_identity() -> None:
    """A reviewed entrypoint must identify one consistent reviewer."""

    frame = _reviewed_entrypoint_frame()
    frame.loc[1, "manual_reviewer"] = "reviewer_2"

    summary = validate_label_sot_frame(frame, path=None, profile="reviewed_entrypoint")

    assert summary.status == "fail"
    assert "REVIEWED_ENTRYPOINT_REVIEWER_INVALID" in {
        issue.code for issue in summary.issues
    }


def test_reviewed_entrypoint_profile_counts_boolean_target_valid_values() -> None:
    """Target-valid counts should work for bool-backed reviewed entrypoint columns."""

    summary = validate_label_sot_frame(
        _reviewed_entrypoint_frame(),
        path=None,
        profile="reviewed_entrypoint",
    )

    assert summary.status == "pass"
    assert summary.target_valid_count == 1


def test_reviewed_entrypoint_profile_rejects_bad_status_date_and_color() -> None:
    """Reviewed entrypoints should not pass contradictory provenance fields."""

    frame = _reviewed_entrypoint_frame()
    frame.loc[0, "manual_review_status"] = "unreviewed"
    frame.loc[0, "manual_reviewed_at"] = "not-a-date"
    frame.loc[0, "stage2_buyside_display_color"] = "red"

    summary = validate_label_sot_frame(frame, path=None, profile="reviewed_entrypoint")

    assert summary.status == "fail"
    codes = {issue.code for issue in summary.issues}
    assert "REVIEWED_ENTRYPOINT_STATUS_INVALID" in codes
    assert "REVIEWED_ENTRYPOINT_REVIEWED_AT_INVALID" in codes
    assert "DISPLAY_COLOR_MODEL_LABEL_CONFLICT" in codes


def test_reviewed_entrypoint_profile_rejects_bad_derivation_and_source_identity() -> (
    None
):
    """Reviewed entrypoints should fail closed on fake derivation/source fields."""

    frame = _reviewed_entrypoint_frame()
    frame["source_split"] = ["J", "I"]
    frame["dataset_pull_id"] = [
        "fresh_pumpswap_pull_j_v1",
        "fresh_pumpswap_pull_i_v1",
    ]
    frame.loc[0, "stage2_buyside_label_derivation"] = "agent_fabricated"

    summary = validate_label_sot_frame(frame, path=None, profile="reviewed_entrypoint")

    assert summary.status == "fail"
    codes = {issue.code for issue in summary.issues}
    assert "SOURCE_PULL_ALIAS_CONFLICT" in codes
    assert "DATASET_PULL_ID_SOURCE_PULL_MISMATCH" in codes
    assert "STAGE2_LABEL_DERIVATION_INVALID" in codes


def test_reviewed_entrypoint_rejects_pull_j_and_bad_pull_i_split() -> None:
    """Reviewed-entrypoint profile should protect Pull I/J boundaries."""

    frame = pd.DataFrame(
        [
            {
                "pool_address": "pool_i",
                "source_pull": "I",
                "split_role": "train_build",
                "manual_reviewed": True,
                "manual_reviewer": "reviewer_1",
                "manual_review_status": "reviewed",
                "manual_reviewed_at": "2026-06-11",
                "stage2_buyside_display_color": "red",
                "stage2_buyside_model_label": "negative_red_price_manipulated",
                "stage2_buyside_label_derivation": "reviewer_label_preserved",
            },
            {
                "pool_address": "pool_j",
                "source_pull": "J",
                "split_role": "dev_validation",
                "manual_reviewed": True,
                "manual_reviewer": "reviewer_1",
                "manual_review_status": "reviewed",
                "manual_reviewed_at": "2026-06-11",
                "stage2_buyside_display_color": "green",
                "stage2_buyside_model_label": "organic_nonwinner_or_weak",
                "stage2_buyside_label_derivation": "reviewer_label_preserved",
            },
        ]
    )

    summary = validate_label_sot_frame(frame, path=None, profile="reviewed_entrypoint")

    assert summary.status == "fail"
    codes = {issue.code for issue in summary.issues}
    assert "PULL_J_LABELS_PRESENT" in codes
    assert "PULL_I_SPLIT_ROLE_INVALID" in codes


def test_cli_writes_summary_json(tmp_path: Path) -> None:
    """The CLI should emit a machine-readable validation summary."""

    input_path = tmp_path / "labels.csv"
    summary_path = tmp_path / "summary.json"
    _full_sot_frame().to_csv(input_path, index=False)

    exit_code = validate_label_sot_main(
        [
            str(input_path),
            "--profile",
            "full_sot",
            "--expected-n",
            "2",
            "--summary-json",
            str(summary_path),
        ]
    )

    payload = json.loads(summary_path.read_text(encoding="utf-8"))
    assert exit_code == 0
    assert payload["status"] == "pass"
    assert payload["label_counts"]["red"] == 1


def test_cli_returns_one_on_lint_failure(tmp_path: Path) -> None:
    """Lint failures should use exit code 1."""

    input_path = tmp_path / "labels.csv"
    frame = _full_sot_frame()
    frame.loc[0, "label_class"] = "RED"
    frame.to_csv(input_path, index=False)

    exit_code = validate_label_sot_main([str(input_path), "--profile", "full_sot"])

    assert exit_code == 1


def test_cli_returns_two_on_summary_write_failure(tmp_path: Path) -> None:
    """Summary write failures should use the runtime-error exit code."""

    input_path = tmp_path / "labels.csv"
    _full_sot_frame().to_csv(input_path, index=False)
    summary_path = tmp_path / "summary-directory"
    summary_path.mkdir()

    exit_code = validate_label_sot_main(
        [
            str(input_path),
            "--profile",
            "full_sot",
            "--summary-json",
            str(summary_path),
        ]
    )

    assert exit_code == 2
