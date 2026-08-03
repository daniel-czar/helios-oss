"""Focused tests for Phase 5 reporting surfaces."""

from __future__ import annotations

import json
from pathlib import Path

from dev.ml_lab.lib.pipeline_executor import execute_pipeline_spec
from tests.ml_lab.pipeline_test_helpers import (
    build_pipeline_fixture,
    materialize_pipeline_inputs,
)


def _set_fixture_feature_preprocessing_to_median(fixture) -> None:
    """Restore the aligned median-imputation contract for report-focused runs."""

    fixture.bootstrap.feature_spec_path.write_text(
        fixture.bootstrap.feature_spec_path.read_text(encoding="utf-8").replace(
            "  imputation: none",
            "  imputation: median",
            1,
        ),
        encoding="utf-8",
    )


def test_pipeline_reports_include_stage_metrics_end_to_end_and_denominators(
    tmp_path: Path,
) -> None:
    """Pipeline reports should expose denominator-aware Phase 5 sections."""

    fixture = build_pipeline_fixture(tmp_path)
    _set_fixture_feature_preprocessing_to_median(fixture)
    materialize_pipeline_inputs(fixture)

    oof_pipeline = fixture.oof_pipeline_path
    oof_pipeline.write_text(
        oof_pipeline.read_text(encoding="utf-8").replace(
            "    policy:\n"
            "      type: threshold\n"
            "      input_head:\n"
            "        stage_id: scam_stage\n"
            "        head_id: scam_screen\n"
            "      field: primary_value\n"
            "      lt: 1.1",
            "    policy:\n"
            "      type: top_k\n"
            "      input_head:\n"
            "        stage_id: scam_stage\n"
            "        head_id: scam_screen\n"
            "      field: primary_value\n"
            "      k: 1",
        ),
        encoding="utf-8",
    )

    result = execute_pipeline_spec(
        fixture.oof_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    metrics_payload = json.loads(result.metrics_path.read_text(encoding="utf-8"))
    assert "scam_stage" in metrics_payload["stage_reports"]
    assert "buy_stage" in metrics_payload["stage_reports"]
    assert "scam_gate" in metrics_payload["decision_reports"]
    preprocessing_summaries = metrics_payload["preprocessing_summaries"]
    assert "scam_stage" in preprocessing_summaries
    assert "buy_stage" in preprocessing_summaries
    buy_preprocessing_summary = preprocessing_summaries["buy_stage"]
    assert (
        buy_preprocessing_summary["preprocessing_provenance_kind"] == "single_state_v1"
    )
    assert buy_preprocessing_summary["fit_population_label"] == "train"
    assert isinstance(buy_preprocessing_summary["fit_row_count"], int)
    assert buy_preprocessing_summary["fit_row_count"] > 0
    assert buy_preprocessing_summary["preprocessing_state_fingerprint"]
    scam_preprocessing_summary = preprocessing_summaries["scam_stage"]
    assert (
        scam_preprocessing_summary["preprocessing_provenance_kind"] == "oof_unified_v1"
    )
    assert (
        scam_preprocessing_summary["partition_safety_by_split"]["train"] == "oof_safe"
    )
    assert scam_preprocessing_summary["heldout_safe_state"]["fit_population_label"] == (
        "full_train_heldout_safe"
    )
    assert "missing_counts_before" in scam_preprocessing_summary["heldout_safe_state"]
    assert scam_preprocessing_summary["fold_local_states"]
    assert scam_preprocessing_summary["fold_local_states"][0][
        "fit_population_label"
    ] == ("fold_0_fit")
    pipeline_report = metrics_payload["pipeline_report"]
    assert pipeline_report["dataset_note"]
    assert pipeline_report["final_stage_report"]["stage_id"] == "buy_stage"
    final_policy_summary = pipeline_report["final_policy_summary"]
    assert final_policy_summary["final_stage_id"] == "buy_stage"
    assert final_policy_summary["filtered_cohort_caveat"]
    assert "train" in final_policy_summary["cohort_flow"]

    summary_markdown = result.summary_path.read_text(encoding="utf-8")
    assert "Preprocessing Summary" in summary_markdown
    assert "fold_local_states" in summary_markdown
    assert "heldout_safe_state" in summary_markdown

    report_markdown = result.pipeline_report_path.read_text(encoding="utf-8")
    assert "Dataset note" in report_markdown
    assert "Preprocessing Summary" in report_markdown
    assert "Stage Reports" in report_markdown
    assert "Denominator Changes" in report_markdown
    assert "Final Policy Summary" in report_markdown
    assert "End-To-End Summary" in report_markdown


def test_single_stage_pipeline_reports_include_preprocessing_summary(
    tmp_path: Path,
) -> None:
    """Single-stage runs should expose the aligned preprocessing summary surface."""

    fixture = build_pipeline_fixture(tmp_path)
    _set_fixture_feature_preprocessing_to_median(fixture)
    materialize_pipeline_inputs(fixture)

    result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    metrics_payload = json.loads(result.metrics_path.read_text(encoding="utf-8"))
    preprocessing_summaries = metrics_payload["preprocessing_summaries"]
    buy_summary = preprocessing_summaries["buy_stage"]
    assert buy_summary["preprocessing_provenance_kind"] == "single_state_v1"
    assert buy_summary["resolved_preprocessing_policy"]["imputation"] == "median"
    assert buy_summary["fit_population_label"] == "train"
    assert buy_summary["fit_row_count"] > 0
    assert buy_summary["preprocessing_state_fingerprint"]
    assert buy_summary["produced_partition_kind"] == "heldout_safe"
    assert buy_summary["produced_splits"]
    assert "missing_counts_before" in buy_summary

    summary_markdown = result.summary_path.read_text(encoding="utf-8")
    report_markdown = result.pipeline_report_path.read_text(encoding="utf-8")
    assert "Preprocessing Summary" in summary_markdown
    assert "Preprocessing Summary" in report_markdown
    assert "resolved_preprocessing_policy" in summary_markdown
    assert "resolved_preprocessing_policy" in report_markdown


def test_oof_pipeline_reports_include_unified_preprocessing_lineage(
    tmp_path: Path,
) -> None:
    """OOF runs should make fold-local and held-out-safe preprocessing readable."""

    fixture = build_pipeline_fixture(tmp_path)
    _set_fixture_feature_preprocessing_to_median(fixture)
    materialize_pipeline_inputs(fixture)

    oof_pipeline = fixture.oof_pipeline_path
    oof_pipeline.write_text(
        oof_pipeline.read_text(encoding="utf-8").replace(
            "    policy:\n"
            "      type: threshold\n"
            "      input_head:\n"
            "        stage_id: scam_stage\n"
            "        head_id: scam_screen\n"
            "      field: primary_value\n"
            "      lt: 1.1",
            "    policy:\n"
            "      type: top_k\n"
            "      input_head:\n"
            "        stage_id: scam_stage\n"
            "        head_id: scam_screen\n"
            "      field: primary_value\n"
            "      k: 1",
        ),
        encoding="utf-8",
    )

    result = execute_pipeline_spec(
        fixture.oof_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    metrics_payload = json.loads(result.metrics_path.read_text(encoding="utf-8"))
    preprocessing_summaries = metrics_payload["preprocessing_summaries"]
    scam_summary = preprocessing_summaries["scam_stage"]
    assert scam_summary["preprocessing_provenance_kind"] == "oof_unified_v1"
    assert scam_summary["partition_safety_by_split"]["train"] == "oof_safe"
    assert scam_summary["fold_local_states"]
    assert scam_summary["heldout_safe_state"]
    assert scam_summary["heldout_safe_state"]["fit_population_label"] == (
        "full_train_heldout_safe"
    )
    assert scam_summary["preprocessing_state_fingerprint"]

    summary_markdown = result.summary_path.read_text(encoding="utf-8")
    report_markdown = result.pipeline_report_path.read_text(encoding="utf-8")
    assert "Preprocessing Summary" in summary_markdown
    assert "Preprocessing Summary" in report_markdown
    assert "fold_local_states" in summary_markdown
    assert "heldout_safe_state" in report_markdown
