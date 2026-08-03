# helios/validation/report.py
"""Validation harness reporting."""

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional, List, Dict, Any


@dataclass
class PhaseValidation:
    """Validation results for a single phase."""

    phase_name: str
    passed: bool
    checks_performed: int
    checks_passed: int
    issues: List[str] = field(default_factory=list)
    duration_seconds: Optional[float] = None


@dataclass
class EnhancedValidationResult:
    """Enhanced result with detailed phase validations."""

    # Basic counters (from original ValidationResult)
    success: bool
    pools_processed: int
    backfill_success: int
    backfill_failed: int
    predictions_generated: int
    buy_signals: int
    rejections: int
    rejection_reasons: Dict[str, int] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)

    # Enhanced fields
    phase_validations: List[PhaseValidation] = field(default_factory=list)
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    total_duration_seconds: Optional[float] = None
    config_flags: Dict[str, Any] = field(default_factory=dict)

    # Detailed pool results
    pool_results: List[Dict[str, Any]] = field(default_factory=list)


def generate_console_report(result: EnhancedValidationResult) -> str:
    """Generate formatted console report with detailed validation results.

    Args:
        result: The enhanced validation result to format

    Returns:
        Formatted string for console output
    """
    lines = [
        "",
        "=" * 80,
        "VALIDATION HARNESS REPORT",
        f"Generated: {result.end_time.isoformat() if result.end_time else datetime.utcnow().isoformat()}Z",
        "=" * 80,
        "",
        "CONFIGURATION",
        "-" * 40,
    ]

    # Show config flags
    if result.config_flags:
        for flag, value in result.config_flags.items():
            lines.append(f"  {flag}: {value}")
    else:
        lines.append("  No configuration flags recorded")
    lines.append("")

    # Summary section
    lines.extend(
        [
            "SUMMARY",
            "-" * 40,
            f"  Pools processed:       {result.pools_processed}",
            f"  Backfill success:      {result.backfill_success}",
            f"  Backfill failed:       {result.backfill_failed}",
            f"  Predictions generated: {result.predictions_generated}",
            f"  Buy signals:           {result.buy_signals}",
            f"  Rejections:            {result.rejections}",
            "",
        ]
    )

    # Phase validations
    if result.phase_validations:
        lines.extend(
            [
                "PHASE VALIDATIONS",
                "-" * 40,
            ]
        )
        for phase in result.phase_validations:
            status_icon = "✅" if phase.passed else "❌"
            lines.append(
                f"  {status_icon} {phase.phase_name}: "
                f"{phase.checks_passed}/{phase.checks_performed} checks passed"
            )
            if phase.duration_seconds:
                lines.append(f"      Duration: {phase.duration_seconds:.1f}s")
            if phase.issues:
                lines.append("      Issues:")
                for issue in phase.issues[:5]:  # Limit to first 5 issues
                    lines.append(f"        • {issue}")
                if len(phase.issues) > 5:
                    lines.append(f"        ... and {len(phase.issues) - 5} more")
        lines.append("")

    # Rejection breakdown
    if result.rejection_reasons:
        lines.extend(
            [
                "REJECTION BREAKDOWN",
                "-" * 40,
            ]
        )
        # Sort by count descending
        for reason, count in sorted(
            result.rejection_reasons.items(), key=lambda x: -x[1]
        ):
            percentage = (
                (count / result.rejections * 100) if result.rejections > 0 else 0
            )
            lines.append(f"  {reason}: {count} ({percentage:.1f}%)")
        lines.append("")

    # Pool-level details (if available)
    if result.pool_results and len(result.pool_results) <= 10:
        lines.extend(
            [
                "POOL DETAILS",
                "-" * 40,
            ]
        )
        for pool in result.pool_results[:10]:
            lines.append(f"  {pool.get('pool_address', 'unknown')[:8]}...")
            if "backfill_status" in pool:
                lines.append(f"    Backfill: {pool['backfill_status']}")
            if "timeseries_count" in pool:
                lines.append(f"    Timeseries: {pool['timeseries_count']} records")
            if "prediction_status" in pool:
                lines.append(f"    Prediction: {pool['prediction_status']}")
            if "buy_probability" in pool:
                buy_probability = pool["buy_probability"]
                buy_probability_text = (
                    "n/a" if buy_probability is None else f"{buy_probability:.3f}"
                )
                lines.append(f"    Buy prob: {buy_probability_text}")
            if "trading_decision" in pool:
                lines.append(f"    Decision: {pool['trading_decision']}")
        lines.append("")

    # Errors section
    if result.errors:
        lines.extend(
            [
                "ERRORS",
                "-" * 40,
            ]
        )
        for error in result.errors[:10]:  # Limit to first 10 errors
            lines.append(f"  • {error}")
        if len(result.errors) > 10:
            lines.append(f"  ... and {len(result.errors) - 10} more")
        lines.append("")

    # Overall status
    overall_status = "✅ PASSED" if result.success else "❌ FAILED"
    lines.extend(
        [
            "OVERALL STATUS",
            "-" * 40,
            f"  {overall_status}",
        ]
    )

    if result.total_duration_seconds:
        lines.append(f"  Total duration: {result.total_duration_seconds:.1f} seconds")

    # Validation criteria summary
    lines.extend(
        [
            "",
            "VALIDATION CRITERIA",
            "-" * 40,
        ]
    )

    criteria_met = []
    criteria_failed = []

    # Check AC-1: All pools have timeseries
    if result.pools_processed > 0:
        if result.backfill_success == result.pools_processed:
            criteria_met.append("AC-1: All pools have timeseries data")
        else:
            criteria_failed.append(
                f"AC-1: Only {result.backfill_success}/{result.pools_processed} pools have timeseries"
            )

    # Check AC-2: Predictions generated for eligible pools
    if result.predictions_generated > 0:
        criteria_met.append(
            f"AC-2: Generated {result.predictions_generated} predictions"
        )
    else:
        criteria_failed.append("AC-2: No predictions generated")

    # Check AC-3: Trading decisions logged
    total_decisions = result.buy_signals + result.rejections
    if total_decisions > 0:
        criteria_met.append(f"AC-3: {total_decisions} trading decisions logged")
    else:
        criteria_failed.append("AC-3: No trading decisions logged")

    for criterion in criteria_met:
        lines.append(f"  ✅ {criterion}")
    for criterion in criteria_failed:
        lines.append(f"  ❌ {criterion}")

    lines.extend(["", "=" * 80, ""])

    return "\n".join(lines)


def write_json_report(
    result: EnhancedValidationResult, path: Path, include_pool_details: bool = True
) -> None:
    """Write detailed JSON report to file.

    Args:
        result: The validation result to write
        path: Output path for the JSON file
        include_pool_details: Whether to include per-pool details
    """
    report = {
        "metadata": {
            "generated_at": datetime.utcnow().isoformat() + "Z",
            "report_version": "1.0.0",
            "start_time": result.start_time.isoformat() if result.start_time else None,
            "end_time": result.end_time.isoformat() if result.end_time else None,
            "total_duration_seconds": result.total_duration_seconds,
            "prediction_mode": (
                "legacy_exit_enabled"
                if result.config_flags.get("ENABLE_EXIT_MODEL_PREDICTIONS")
                else "frontier_only"
            ),
        },
        "configuration": result.config_flags,
        "summary": {
            "overall_success": result.success,
            "pools_processed": result.pools_processed,
            "backfill_success": result.backfill_success,
            "backfill_failed": result.backfill_failed,
            "predictions_generated": result.predictions_generated,
            "buy_signals": result.buy_signals,
            "rejections": result.rejections,
        },
        "phase_validations": [
            {
                "phase": phase.phase_name,
                "passed": phase.passed,
                "checks_performed": phase.checks_performed,
                "checks_passed": phase.checks_passed,
                "duration_seconds": phase.duration_seconds,
                "issues": phase.issues,
            }
            for phase in result.phase_validations
        ],
        "rejection_breakdown": result.rejection_reasons,
        "errors": result.errors,
    }

    if include_pool_details and result.pool_results:
        report["pool_details"] = result.pool_results

    # Add validation criteria results
    criteria_results = []

    if result.pools_processed > 0:
        criteria_results.append(
            {
                "id": "AC-1",
                "description": "All pools have timeseries data",
                "passed": result.backfill_success == result.pools_processed,
                "actual": f"{result.backfill_success}/{result.pools_processed}",
            }
        )

    criteria_results.append(
        {
            "id": "AC-2",
            "description": "Predictions generated for eligible pools",
            "passed": result.predictions_generated > 0,
            "actual": result.predictions_generated,
        }
    )

    criteria_results.append(
        {
            "id": "AC-3",
            "description": "Trading decisions logged",
            "passed": (result.buy_signals + result.rejections) > 0,
            "actual": result.buy_signals + result.rejections,
        }
    )

    report["validation_criteria"] = criteria_results

    with open(path, "w") as f:
        json.dump(report, f, indent=2, default=str)


def compare_with_golden(
    result: EnhancedValidationResult, golden_path: Path
) -> Dict[str, Any]:
    """Compare validation result with a golden reference file.

    This is a placeholder for future enhancement to support
    golden file comparisons for regression testing.

    Args:
        result: The validation result to compare
        golden_path: Path to the golden reference file

    Returns:
        Comparison results dictionary
    """
    # Placeholder for future implementation
    # This would load the golden file and compare key metrics
    return {
        "implemented": False,
        "message": "Golden file comparison deferred to future enhancement post-ML-retrain",
    }
