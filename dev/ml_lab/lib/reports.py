"""Markdown report rendering for Phase 5 ML lab runs."""

from __future__ import annotations

import json
from typing import Mapping


def _json_block(payload: object) -> str:
    """Render one payload as a fenced JSON block."""

    return "```json\n" + json.dumps(payload, indent=2, sort_keys=True) + "\n```\n"


def _preprocessing_summary_section(
    preprocessing_summaries: Mapping[str, object],
) -> str:
    """Render the preprocessing-summary section for one run."""

    if not preprocessing_summaries:
        return ""
    lines = ["## Preprocessing Summary\n\n"]
    for stage_id, summary in preprocessing_summaries.items():
        lines.append(f"### {stage_id}\n\n")
        lines.append(_json_block(summary))
        lines.append("\n")
    return "".join(lines)


def render_run_summary(
    *,
    run_id: str,
    pipeline_id: str,
    consumed_count: int,
    produced_count: int,
    preprocessing_summaries: Mapping[str, object],
) -> str:
    """Render the thin run-summary markdown surface."""

    lines = [
        "# Run Summary\n\n",
        f"- Run ID: `{run_id}`\n",
        f"- Pipeline ID: `{pipeline_id}`\n",
        f"- Consumed artifacts: `{consumed_count}`\n",
        f"- Produced artifacts: `{produced_count}`\n",
    ]
    preprocessing_section = _preprocessing_summary_section(preprocessing_summaries)
    if preprocessing_section:
        lines.append("\n")
        lines.append(preprocessing_section)
    return "".join(lines)


def render_pipeline_report(
    *,
    pipeline_id: str,
    stage_reports: Mapping[str, object],
    decision_reports: Mapping[str, object],
    pipeline_report: Mapping[str, object] | None,
    preprocessing_summaries: Mapping[str, object],
) -> str:
    """Render one pipeline report as concise operator-facing markdown."""

    lines = ["# Pipeline Report\n\n", f"- Pipeline ID: `{pipeline_id}`\n\n"]
    dataset_note = pipeline_report.get("dataset_note") if pipeline_report else None
    if isinstance(dataset_note, str) and dataset_note:
        lines.append(dataset_note + "\n\n")

    preprocessing_section = _preprocessing_summary_section(preprocessing_summaries)
    if preprocessing_section:
        lines.append(preprocessing_section)
        lines.append("\n")

    lines.append("## Stage Reports\n\n")
    for stage_id, report in stage_reports.items():
        lines.append(f"### {stage_id}\n\n")
        lines.append(_json_block(report))
        lines.append("\n")

    if decision_reports:
        lines.append("## Denominator Changes\n\n")
        for decision_stage_id, report in decision_reports.items():
            lines.append(f"### {decision_stage_id}\n\n")
            lines.append(_json_block(report))
            lines.append("\n")

    final_policy_summary = (
        pipeline_report.get("final_policy_summary") if pipeline_report else None
    )
    if isinstance(final_policy_summary, dict) and final_policy_summary:
        lines.append("## Final Policy Summary\n\n")
        lines.append(_json_block(final_policy_summary))
        lines.append("\n")

    if pipeline_report is not None:
        lines.append("## End-To-End Summary\n\n")
        lines.append(_json_block(pipeline_report))
        lines.append("\n")

    return "".join(lines)
