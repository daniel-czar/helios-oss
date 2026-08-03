"""
Unit tests for `helios.validation.report`.

Covers console formatting, JSON serialization, and placeholder comparison behavior.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from helios.validation.report import (
    EnhancedValidationResult,
    PhaseValidation,
    compare_with_golden,
    generate_console_report,
    write_json_report,
)


class TestGenerateConsoleReport:
    def test_generate_console_report_happy_path_includes_sections_and_criteria_met(
        self,
    ):
        """Formats a readable report and marks all AC criteria as met when counts align."""
        end_time = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        result = EnhancedValidationResult(
            success=True,
            pools_processed=2,
            backfill_success=2,
            backfill_failed=0,
            predictions_generated=1,
            buy_signals=1,
            rejections=0,
            rejection_reasons={},
            errors=[],
            phase_validations=[
                PhaseValidation(
                    phase_name="Backfill",
                    passed=True,
                    checks_performed=2,
                    checks_passed=2,
                    issues=[],
                    duration_seconds=1.23,
                )
            ],
            start_time=datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
            end_time=end_time,
            total_duration_seconds=12.34,
            config_flags={
                "skip_backfill": False,
                "skip_trading": False,
                "ENABLE_EXIT_MODEL_PREDICTIONS": False,
            },
            pool_results=[
                {
                    "pool_address": "PoolAddress0000000000000000000000000000001",
                    "backfill_status": "ok",
                    "timeseries_count": 123,
                    "prediction_status": "generated",
                    "buy_probability": 0.25,
                    "trading_decision": "buy",
                }
            ],
        )

        report = generate_console_report(result)

        assert "VALIDATION HARNESS REPORT" in report
        assert "CONFIGURATION" in report
        assert "SUMMARY" in report
        assert "PHASE VALIDATIONS" in report
        assert "POOL DETAILS" in report
        assert "OVERALL STATUS" in report
        assert "✅ PASSED" in report
        assert "ENABLE_EXIT_MODEL_PREDICTIONS: False" in report

        assert "Pools processed:" in report
        assert "Predictions generated:" in report
        assert "✅ Backfill: 2/2 checks passed" in report
        assert "Duration: 1.2s" in report

        assert "✅ AC-1: All pools have timeseries data" in report
        assert "✅ AC-2: Generated 1 predictions" in report
        assert "✅ AC-3: 1 trading decisions logged" in report

        assert "Generated:" in report
        assert end_time.isoformat() in report

    def test_generate_console_report_includes_phase_issues_and_rejection_breakdown(
        self,
    ):
        """Includes phase issue details (with truncation) and rejection breakdown percentages."""
        result = EnhancedValidationResult(
            success=False,
            pools_processed=1,
            backfill_success=1,
            backfill_failed=0,
            predictions_generated=1,
            buy_signals=0,
            rejections=10,
            rejection_reasons={"reason_a": 7, "reason_b": 3},
            errors=[],
            phase_validations=[
                PhaseValidation(
                    phase_name="Backfill",
                    passed=False,
                    checks_performed=7,
                    checks_passed=5,
                    issues=[f"issue_{i}" for i in range(7)],
                )
            ],
        )

        report = generate_console_report(result)

        assert "Issues:" in report
        assert "• issue_0" in report
        assert "• issue_4" in report
        assert "... and 2 more" in report

        assert "REJECTION BREAKDOWN" in report
        assert "reason_a: 7 (70.0%)" in report
        assert "reason_b: 3 (30.0%)" in report

    def test_generate_console_report_failure_path_includes_criteria_failures(self):
        """Flags AC criteria failures when backfill/prediction/decision counts are insufficient."""
        result = EnhancedValidationResult(
            success=False,
            pools_processed=3,
            backfill_success=2,
            backfill_failed=1,
            predictions_generated=0,
            buy_signals=0,
            rejections=0,
            rejection_reasons={},
            errors=["Something went wrong"],
        )

        report = generate_console_report(result)

        assert "❌ FAILED" in report
        assert "ERRORS" in report
        assert "• Something went wrong" in report

        assert "❌ AC-1: Only 2/3 pools have timeseries" in report
        assert "❌ AC-2: No predictions generated" in report
        assert "❌ AC-3: No trading decisions logged" in report


class TestWriteJsonReport:
    def test_write_json_report_writes_expected_structure_and_respects_pool_details_toggle(
        self, tmp_path: Path
    ):
        """Writes stable JSON structure and optionally includes per-pool details."""
        path_without_details = tmp_path / "report_without_details.json"
        path_with_details = tmp_path / "report_with_details.json"

        start_time = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        end_time = datetime(2025, 1, 1, 0, 1, 0, tzinfo=timezone.utc)
        result = EnhancedValidationResult(
            success=True,
            pools_processed=1,
            backfill_success=1,
            backfill_failed=0,
            predictions_generated=1,
            buy_signals=1,
            rejections=1,
            rejection_reasons={"too_risky": 1},
            errors=[],
            phase_validations=[
                PhaseValidation("Backfill", True, 1, 1),
                PhaseValidation("Predictions", True, 1, 1),
            ],
            start_time=start_time,
            end_time=end_time,
            total_duration_seconds=60.0,
            config_flags={"skip_trading": True, "ENABLE_EXIT_MODEL_PREDICTIONS": True},
            pool_results=[{"pool_address": "PoolA", "buy_probability": 0.5}],
        )

        write_json_report(result, path_without_details, include_pool_details=False)
        payload = json.loads(path_without_details.read_text())

        assert payload["metadata"]["report_version"] == "1.0.0"
        assert payload["metadata"]["prediction_mode"] == "legacy_exit_enabled"
        assert payload["metadata"]["start_time"] == start_time.isoformat()
        assert payload["metadata"]["end_time"] == end_time.isoformat()
        assert payload["summary"]["pools_processed"] == 1
        assert payload["summary"]["predictions_generated"] == 1
        assert payload["rejection_breakdown"] == {"too_risky": 1}
        assert "pool_details" not in payload

        write_json_report(result, path_with_details, include_pool_details=True)
        payload = json.loads(path_with_details.read_text())
        assert payload["pool_details"] == [
            {"pool_address": "PoolA", "buy_probability": 0.5}
        ]

    def test_write_json_report_defaults_prediction_mode_to_frontier_only(
        self, tmp_path: Path
    ):
        """Writes frontier-only metadata when exit-model predictions are disabled."""
        path = tmp_path / "frontier_only_report.json"

        result = EnhancedValidationResult(
            success=True,
            pools_processed=1,
            backfill_success=1,
            backfill_failed=0,
            predictions_generated=1,
            buy_signals=0,
            rejections=1,
            rejection_reasons={"too_risky": 1},
            errors=[],
            phase_validations=[PhaseValidation("Predictions", True, 1, 1)],
            config_flags={
                "skip_trading": False,
                "ENABLE_EXIT_MODEL_PREDICTIONS": False,
            },
        )

        write_json_report(result, path, include_pool_details=False)
        payload = json.loads(path.read_text())

        assert payload["metadata"]["prediction_mode"] == "frontier_only"


class TestCompareWithGolden:
    def test_compare_with_golden_returns_placeholder_payload(self, tmp_path: Path):
        """Returns a placeholder response indicating the feature is not implemented."""
        result = EnhancedValidationResult(
            success=True,
            pools_processed=0,
            backfill_success=0,
            backfill_failed=0,
            predictions_generated=0,
            buy_signals=0,
            rejections=0,
        )

        comparison = compare_with_golden(result, tmp_path / "golden.json")

        assert comparison["implemented"] is False
        assert "Golden file comparison deferred" in comparison["message"]
