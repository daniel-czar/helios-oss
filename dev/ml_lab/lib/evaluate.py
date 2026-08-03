"""Phase 5 evaluation helpers for stage-local and pipeline-level reporting."""

from __future__ import annotations

import json
from typing import Mapping

import pandas as pd
from sklearn.metrics import average_precision_score, f1_score, log_loss, roc_auc_score

from dev.ml_lab.lib.manifests import PredictionArtifactManifest
from dev.ml_lab.lib.specs.pipelines import PipelineSpec
from dev.ml_lab.lib.specs.stages import PipelineEvaluatorSpec
from dev.ml_lab.lib.specs.tasks import TaskSpec
from dev.ml_lab.lib.tasks import (
    positive_class_rate,
    resolved_label_view_id,
    target_series,
    top_k_cutoff,
)


DATASET_NOTE = (
    "> **Dataset note:** This evaluation uses an intentionally enriched dataset.\n"
    "> Class prevalence does not reflect live population rates. Probabilities are\n"
    "> in-slice scores. Do not interpret them as production base-rate estimates\n"
    "> without an explicit rebasing assumption."
)


class EvaluationError(ValueError):
    """Raised when evaluation contracts cannot be executed cleanly."""


def _probability_vector(payload_json: str) -> list[float] | None:
    """Extract the probability vector stored in an aux payload."""

    if not payload_json:
        return None
    payload = json.loads(payload_json)
    probabilities = payload.get("probabilities")
    if not isinstance(probabilities, list):
        return None
    return [float(value) for value in probabilities]


def _prediction_target_frame(
    prediction_frame: pd.DataFrame,
    *,
    task: TaskSpec,
    label_frames_by_id: Mapping[str, pd.DataFrame],
    pipeline_default_label_view_id: str | None,
) -> pd.DataFrame:
    """Join one prediction head frame to its label view when available."""

    label_view_id = resolved_label_view_id(
        task,
        pipeline_default_label_view_id=pipeline_default_label_view_id,
    )
    if label_view_id is None:
        return prediction_frame.copy()
    label_frame = label_frames_by_id.get(label_view_id)
    if label_frame is None:
        return prediction_frame.copy()
    label_subset = label_frame.drop_duplicates(subset=["pool_address"]).copy()
    merged = prediction_frame.merge(label_subset, on="pool_address", how="left")
    merged["__target"] = target_series(task, merged)
    return merged


def _binary_metrics(frame: pd.DataFrame) -> tuple[dict[str, float], list[str]]:
    """Return binary metrics for one labeled prediction frame."""

    metric_values: dict[str, float] = {}
    unavailable: list[str] = []
    labeled = frame.loc[frame["__target"].notna()].copy()
    if labeled.empty:
        return metric_values, ["average_precision", "roc_auc", "top_k_precision"]
    target = pd.to_numeric(labeled["__target"], errors="coerce")
    score = pd.to_numeric(labeled["primary_value"], errors="coerce")
    if target.nunique(dropna=True) >= 2:
        metric_values["average_precision"] = float(
            average_precision_score(target, score)
        )
        metric_values["roc_auc"] = float(roc_auc_score(target, score))
    else:
        unavailable.extend(["average_precision", "roc_auc"])
    k = top_k_cutoff(len(labeled))
    top_rows = labeled.sort_values("primary_value", ascending=False).head(k)
    top_target = pd.to_numeric(top_rows["__target"], errors="coerce").dropna()
    if not top_target.empty:
        metric_values["top_k_precision"] = float(top_target.mean())
    else:
        unavailable.append("top_k_precision")
    return metric_values, unavailable


def _confusion_metrics(
    frame: pd.DataFrame, *, threshold: float = 0.5
) -> dict[str, int] | None:
    """Return binary confusion counts for one labeled prediction frame."""

    if "__target" not in frame.columns or "primary_value" not in frame.columns:
        return None
    labeled = frame.loc[frame["__target"].notna(), ["__target", "primary_value"]]
    if labeled.empty:
        return None
    target = pd.to_numeric(labeled["__target"], errors="coerce")
    score = pd.to_numeric(labeled["primary_value"], errors="coerce")
    valid_mask = target.notna() & score.notna()
    if not valid_mask.any():
        return None
    actual_positive = target.loc[valid_mask].astype(int) == 1
    predicted_positive = score.loc[valid_mask] >= threshold
    return {
        "tp": int((predicted_positive & actual_positive).sum()),
        "fp": int((predicted_positive & ~actual_positive).sum()),
        "fn": int((~predicted_positive & actual_positive).sum()),
        "tn": int((~predicted_positive & ~actual_positive).sum()),
    }


def _multiclass_metrics(frame: pd.DataFrame) -> tuple[dict[str, float], list[str]]:
    """Return multiclass metrics for one labeled prediction frame."""

    metric_values: dict[str, float] = {}
    unavailable: list[str] = []
    labeled = frame.loc[frame["__target"].notna()].copy()
    if labeled.empty:
        return metric_values, ["macro_f1", "log_loss"]
    target = pd.to_numeric(labeled["__target"], errors="coerce").astype(int)
    predicted = pd.to_numeric(labeled["predicted_label"], errors="coerce").astype(int)
    if target.nunique(dropna=True) >= 2:
        metric_values["macro_f1"] = float(f1_score(target, predicted, average="macro"))
    else:
        unavailable.append("macro_f1")
    try:
        probability_vectors = (
            labeled["aux_payload_json"].fillna("").map(_probability_vector)
        )
        if probability_vectors.notna().all():
            stacked = pd.DataFrame(probability_vectors.tolist()).to_numpy()
            metric_values["log_loss"] = float(log_loss(target, stacked))
        else:
            unavailable.append("log_loss")
    except ValueError:
        unavailable.append("log_loss")
    return metric_values, unavailable


def _anomaly_metrics(frame: pd.DataFrame) -> tuple[dict[str, float], list[str]]:
    """Return anomaly-sidecar metrics using scam-flag enrichment when available."""

    metric_values: dict[str, float] = {}
    unavailable: list[str] = []
    reference_column = None
    if "__target" in frame.columns and frame["__target"].notna().any():
        reference_column = "__target"
    elif "scam_flag" in frame.columns:
        reference_column = "scam_flag"
    if reference_column is None:
        return metric_values, ["review_yield", "enrichment_at_k"]
    labeled = pd.to_numeric(frame[reference_column], errors="coerce").dropna()
    if labeled.empty:
        return metric_values, ["review_yield", "enrichment_at_k"]
    k = top_k_cutoff(len(frame))
    top_rows = frame.sort_values("primary_value", ascending=False).head(k)
    top_reference = pd.to_numeric(top_rows[reference_column], errors="coerce").dropna()
    if top_reference.empty:
        return metric_values, ["review_yield", "enrichment_at_k"]
    review_yield = float(top_reference.mean())
    metric_values["review_yield"] = review_yield
    overall_rate = float(labeled.mean())
    if overall_rate > 0:
        metric_values["enrichment_at_k"] = review_yield / overall_rate
    else:
        unavailable.append("enrichment_at_k")
    return metric_values, unavailable


def _economics_metrics(frame: pd.DataFrame) -> dict[str, float]:
    """Return simple realized-multiple economics when the label exists."""

    if "r_realizable" not in frame.columns:
        return {}
    realized = pd.to_numeric(frame["r_realizable"], errors="coerce").dropna()
    if realized.empty:
        return {}
    return {
        "mean_r_realizable": float(realized.mean()),
        "median_r_realizable": float(realized.median()),
        "hit_rate_ge_2x": float((realized >= 2.0).mean()),
    }


def _conformal_metrics(frame: pd.DataFrame) -> dict[str, float]:
    """Return simple conformal-set metrics when prediction sets are present."""

    prediction_sets = frame["prediction_set"].dropna()
    if prediction_sets.empty:
        return {}
    parsed_sets = prediction_sets.map(json.loads)
    set_sizes = [len(prediction_set) for prediction_set in parsed_sets]
    set_count = len(set_sizes)
    metrics = {
        "mean_prediction_set_size": float(sum(set_sizes) / set_count),
        "singleton_rate": float(
            sum(1 for set_size in set_sizes if set_size == 1) / set_count
        ),
        "empty_rate": float(
            sum(1 for set_size in set_sizes if set_size == 0) / set_count
        ),
    }
    if "__target" in frame.columns:
        coverage_hits: list[int] = []
        target_lookup = frame.loc[prediction_sets.index, "__target"]
        for target, prediction_set in zip(
            pd.to_numeric(target_lookup, errors="coerce").tolist(),
            parsed_sets.tolist(),
            strict=True,
        ):
            if target is None or pd.isna(target):
                continue
            coverage_hits.append(
                int(int(target) in [int(value) for value in prediction_set])
            )
        if coverage_hits:
            metrics["empirical_coverage"] = float(
                sum(coverage_hits) / len(coverage_hits)
            )
    return metrics


def _int_mapping(value: object) -> dict[str, int] | None:
    """Return one normalized string-to-int mapping when the input is valid."""

    if not isinstance(value, dict):
        return None
    normalized: dict[str, int] = {}
    for key, raw_value in value.items():
        if not isinstance(key, str) or not isinstance(raw_value, int):
            return None
        normalized[key] = raw_value
    return normalized


def _string_list(value: object) -> list[str] | None:
    """Return one normalized string list when the input is valid."""

    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return None
    return [str(item) for item in value]


def _fold_sort_key(state: Mapping[str, object]) -> int:
    """Return a stable fold sort key for one preprocessing summary state."""

    fold_index = state.get("fold_index")
    if isinstance(fold_index, int):
        return fold_index
    return -1


def _preprocessing_state_summary(
    state: object,
) -> dict[str, object] | None:
    """Return a normalized preprocessing-state summary for one runtime state."""

    if not isinstance(state, dict):
        return None
    columns_missing_before = _int_mapping(state.get("columns_missing_before"))
    columns_missing_after = _int_mapping(state.get("columns_missing_after"))
    zero_variance_columns = _string_list(state.get("zero_variance_columns"))
    summary: dict[str, object] = {
        "fit_population_label": state.get("fit_population_label"),
        "fit_row_count": state.get("fit_row_count"),
        "preprocessing_state_fingerprint": state.get("preprocessing_state_fingerprint"),
        "missing_counts_before": columns_missing_before,
        "missing_counts_after": columns_missing_after,
        "zero_variance_columns": zero_variance_columns,
    }
    if isinstance(state.get("fold_index"), int):
        summary["fold_index"] = state["fold_index"]
    produced_partition_kind = state.get("produced_partition_kind")
    if isinstance(produced_partition_kind, str):
        summary["produced_partition_kind"] = produced_partition_kind
    produced_split = state.get("produced_split")
    if isinstance(produced_split, str):
        summary["produced_split"] = produced_split
    produced_splits = _string_list(state.get("produced_splits"))
    if produced_splits is not None:
        summary["produced_splits"] = produced_splits
    return summary


def preprocessing_summary_from_prediction_manifest(
    prediction_manifest: PredictionArtifactManifest | None,
) -> dict[str, object] | None:
    """Return the normalized preprocessing summary for one prediction artifact."""

    if prediction_manifest is None:
        return None
    preprocessing_provenance = prediction_manifest.preprocessing_provenance
    if not isinstance(preprocessing_provenance, dict) or not preprocessing_provenance:
        return None

    summary: dict[str, object] = {
        "preprocessing_provenance_kind": prediction_manifest.preprocessing_provenance_kind,
        "resolved_preprocessing_policy": dict(
            prediction_manifest.preprocessing_contract
        ),
        "preprocessing_state_fingerprint": (
            prediction_manifest.preprocessing_state_fingerprint
        ),
        "partition_safety_by_split": (
            dict(prediction_manifest.partition_safety_by_split)
            if prediction_manifest.partition_safety_by_split
            else None
        ),
    }

    provenance_kind = prediction_manifest.preprocessing_provenance_kind
    if provenance_kind == "oof_unified_v1":
        heldout_safe_state = _preprocessing_state_summary(
            preprocessing_provenance.get("heldout_safe_preprocessing_state")
        )
        fold_local_states = [
            state
            for state in (
                _preprocessing_state_summary(raw_state)
                for raw_state in preprocessing_provenance.get(
                    "oof_fold_preprocessing_states", []
                )
            )
            if state is not None
        ]
        summary["heldout_safe_state"] = heldout_safe_state
        summary["fold_local_states"] = sorted(
            fold_local_states,
            key=_fold_sort_key,
        )
        return summary

    state_summary = _preprocessing_state_summary(preprocessing_provenance)
    if state_summary is not None:
        summary.update(state_summary)
    summary["produced_partition_kind"] = preprocessing_provenance.get(
        "produced_partition_kind"
    )
    summary["produced_splits"] = _string_list(
        preprocessing_provenance.get("produced_splits")
    )
    return summary


def _relational_state_summary(
    state: object,
) -> dict[str, object] | None:
    """Return a normalized relational-state summary for one runtime state."""

    if not isinstance(state, dict):
        return None
    summary: dict[str, object] = {
        "fit_population_label": state.get("fit_population_label"),
        "fit_row_count": state.get("fit_row_count"),
        "relational_state_fingerprint": state.get("relational_state_fingerprint"),
        "transform_states": state.get("transform_states"),
    }
    if isinstance(state.get("fold_index"), int):
        summary["fold_index"] = state["fold_index"]
    produced_partition_kind = state.get("produced_partition_kind")
    if isinstance(produced_partition_kind, str):
        summary["produced_partition_kind"] = produced_partition_kind
    produced_split = state.get("produced_split")
    if isinstance(produced_split, str):
        summary["produced_split"] = produced_split
    produced_splits = _string_list(state.get("produced_splits"))
    if produced_splits is not None:
        summary["produced_splits"] = produced_splits
    return summary


def relational_summary_from_prediction_manifest(
    prediction_manifest: PredictionArtifactManifest | None,
) -> dict[str, object] | None:
    """Return the normalized relational summary for one prediction artifact."""

    if prediction_manifest is None:
        return None
    relational_provenance = prediction_manifest.relational_provenance
    if not isinstance(relational_provenance, dict) or not relational_provenance:
        return None

    summary: dict[str, object] = {
        "relational_provenance_kind": prediction_manifest.relational_provenance_kind,
        "resolved_relational_contract": list(prediction_manifest.relational_contract),
        "relational_state_fingerprint": prediction_manifest.relational_state_fingerprint,
        "partition_safety_by_split": (
            dict(prediction_manifest.partition_safety_by_split)
            if prediction_manifest.partition_safety_by_split
            else None
        ),
    }

    provenance_kind = prediction_manifest.relational_provenance_kind
    if provenance_kind == "oof_unified_v1":
        heldout_safe_state = _relational_state_summary(
            relational_provenance.get("heldout_safe_relational_state")
        )
        fold_local_states = [
            state
            for state in (
                _relational_state_summary(raw_state)
                for raw_state in relational_provenance.get(
                    "oof_fold_relational_states", []
                )
            )
            if state is not None
        ]
        summary["heldout_safe_state"] = heldout_safe_state
        summary["fold_local_states"] = sorted(
            fold_local_states,
            key=_fold_sort_key,
        )
        return summary

    state_summary = _relational_state_summary(relational_provenance)
    if state_summary is not None:
        summary.update(state_summary)
    return summary


def _per_split_reports(
    prediction_frame: pd.DataFrame,
    *,
    task: TaskSpec,
    label_frames_by_id: Mapping[str, pd.DataFrame],
    pipeline_default_label_view_id: str | None,
) -> dict[str, object]:
    """Return per-split reporting for one prediction head."""

    joined = _prediction_target_frame(
        prediction_frame,
        task=task,
        label_frames_by_id=label_frames_by_id,
        pipeline_default_label_view_id=pipeline_default_label_view_id,
    )
    split_reports: dict[str, object] = {}
    for split_name, split_frame in joined.groupby("split", sort=True):
        report: dict[str, object] = {
            "row_count": int(len(split_frame)),
            "prediction_roles": (
                sorted(
                    set(split_frame["prediction_role"].dropna().astype(str).tolist())
                )
                if "prediction_role" in split_frame.columns
                else []
            ),
            "label_positive_rate": (
                positive_class_rate(split_frame["__target"])
                if "__target" in split_frame.columns
                else None
            ),
            "economics": _economics_metrics(split_frame),
            "conformal": _conformal_metrics(split_frame),
        }
        if task.default_output_kind == "binary_score":
            metric_values, unavailable = _binary_metrics(split_frame)
            confusion = _confusion_metrics(split_frame)
            if confusion is not None:
                report["confusion"] = confusion
        elif task.default_output_kind == "multiclass_distribution":
            metric_values, unavailable = _multiclass_metrics(split_frame)
        elif task.default_output_kind == "anomaly_score":
            metric_values, unavailable = _anomaly_metrics(split_frame)
        else:
            metric_values = {}
            unavailable = list(task.evaluation_metrics)
        report["metrics"] = metric_values
        report["unavailable_metrics"] = sorted(set(unavailable))
        split_reports[str(split_name)] = report
    return split_reports


def default_stage_local_report(
    *,
    stage_id: str,
    prediction_frame: pd.DataFrame,
    tasks_by_head: Mapping[str, TaskSpec],
    label_frames_by_id: Mapping[str, pd.DataFrame],
    pipeline_default_label_view_id: str | None,
    prediction_manifest: PredictionArtifactManifest | None = None,
    training_provenance: Mapping[str, object] | None = None,
    relational_sidecar_summaries: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Build the mandatory default stage-local report for a predictive stage."""

    report: dict[str, object] = {
        "stage_id": stage_id,
        "row_count": int(len(prediction_frame)),
        "split_counts": {
            str(split_name): int(count)
            for split_name, count in prediction_frame["split"]
            .value_counts()
            .sort_index()
            .items()
        },
        "training_provenance": dict(training_provenance or {}),
        "calibration_provenance": (
            prediction_manifest.calibration_provenance
            if prediction_manifest is not None
            else None
        ),
        "conformal_provenance": (
            prediction_manifest.conformal_provenance
            if prediction_manifest is not None
            else None
        ),
        "preprocessing_summary": preprocessing_summary_from_prediction_manifest(
            prediction_manifest
        ),
    }
    relational_summary = relational_summary_from_prediction_manifest(
        prediction_manifest
    )
    if relational_summary is not None or relational_sidecar_summaries:
        report["relational_summary"] = {
            **(relational_summary or {}),
            "sidecars": (
                dict(relational_sidecar_summaries)
                if relational_sidecar_summaries
                else {}
            ),
        }
    head_reports: dict[str, object] = {}
    for head_id, task in tasks_by_head.items():
        head_frame = prediction_frame.loc[prediction_frame["head_id"] == head_id].copy()
        warnings: list[str] = []
        if task.prevalence_interpretation == "enriched_dataset":
            warnings.append("enriched_dataset_probabilities_are_not_live_base_rates")
        if task.default_output_kind == "anomaly_score":
            warnings.append("anomaly_scores_are_not_calibrated_probabilities")
        head_reports[head_id] = {
            "task_id": task.task_id,
            "output_kind": task.default_output_kind,
            "framing": task.framing,
            "warnings": warnings,
            "per_split": _per_split_reports(
                head_frame,
                task=task,
                label_frames_by_id=label_frames_by_id,
                pipeline_default_label_view_id=pipeline_default_label_view_id,
            ),
        }
    report["heads"] = head_reports
    return report


def decision_boundary_report(
    *,
    decision_stage_id: str,
    decision_frame: pd.DataFrame,
) -> dict[str, object]:
    """Summarize denominator changes at one decision boundary."""

    per_split: dict[str, object] = {}
    for split_name, split_frame in decision_frame.groupby("split", sort=True):
        input_count = int(len(split_frame))
        selected_count = int(split_frame["selected"].astype(bool).sum())
        per_split[str(split_name)] = {
            "input_count": input_count,
            "selected_count": selected_count,
            "rejected_count": input_count - selected_count,
            "pass_through_rate": (
                float(selected_count / input_count) if input_count else 0.0
            ),
        }
    source_stage_id = (
        str(decision_frame["source_stage_id"].iloc[0])
        if "source_stage_id" in decision_frame.columns and not decision_frame.empty
        else None
    )
    source_head_id = (
        str(decision_frame["source_head_id"].iloc[0])
        if "source_head_id" in decision_frame.columns and not decision_frame.empty
        else None
    )
    return {
        "decision_stage_id": decision_stage_id,
        "source_stage_id": source_stage_id,
        "source_head_id": source_head_id,
        "per_split": per_split,
    }


def run_stage_evaluator(
    stage_evaluator_id: str,
    *,
    prediction_stage_report: Mapping[str, object],
) -> dict[str, object]:
    """Return a stable stage-evaluator snapshot payload."""

    return {
        "node_id": stage_evaluator_id,
        "stage_report_snapshot": dict(prediction_stage_report),
    }


def _final_target_dependency(
    evaluator: PipelineEvaluatorSpec,
    *,
    prediction_stage_ids: set[str],
    decision_stage_ids: set[str],
) -> str | None:
    """Return the most operator-relevant final dependency for one evaluator."""

    for dependency_id in reversed(evaluator.depends_on):
        if dependency_id in prediction_stage_ids or dependency_id in decision_stage_ids:
            return dependency_id
    return None


def _head_reports(report: object) -> list[dict[str, object]]:
    """Return normalized head reports from one stage report payload."""

    if not isinstance(report, dict):
        return []
    heads = report.get("heads", {})
    if not isinstance(heads, dict):
        return []
    return [
        head_report for head_report in heads.values() if isinstance(head_report, dict)
    ]


def _warnings(head_report: Mapping[str, object]) -> list[str]:
    """Return normalized warning strings for one head report."""

    warnings = head_report.get("warnings", [])
    if not isinstance(warnings, list):
        return []
    return [warning for warning in warnings if isinstance(warning, str)]


def _stage_per_split_counts(
    stage_report: Mapping[str, object] | None,
) -> dict[str, int]:
    """Return consistent per-split cohort counts from a stage report."""

    if not isinstance(stage_report, dict):
        return {}
    heads = stage_report.get("heads", {})
    if not isinstance(heads, dict):
        return {}
    split_counts: dict[str, set[int]] = {}
    for head_report in heads.values():
        if not isinstance(head_report, dict):
            continue
        per_split = head_report.get("per_split", {})
        if not isinstance(per_split, dict):
            continue
        for split_name, split_report in per_split.items():
            if not isinstance(split_report, dict):
                continue
            row_count = split_report.get("row_count")
            if isinstance(row_count, int):
                split_counts.setdefault(str(split_name), set()).add(row_count)
    return {
        split_name: counts.pop()
        for split_name, counts in split_counts.items()
        if len(counts) == 1
    }


def _starting_denominator_counts(
    *,
    decision_reports: Mapping[str, Mapping[str, object]],
    final_stage_report: Mapping[str, object] | None,
    final_decision_report: Mapping[str, object] | None,
) -> dict[str, int]:
    """Return the pre-filter denominator counts for the final policy view."""

    for decision_report in decision_reports.values():
        per_split = decision_report.get("per_split", {})
        if not isinstance(per_split, dict):
            continue
        counts: dict[str, int] = {}
        for split_name, split_report in per_split.items():
            if not isinstance(split_report, dict):
                continue
            input_count = split_report.get("input_count")
            if isinstance(input_count, int):
                counts[str(split_name)] = input_count
        if counts:
            return counts
    if isinstance(final_decision_report, dict):
        per_split = final_decision_report.get("per_split", {})
        if isinstance(per_split, dict):
            counts = {
                str(split_name): int(split_report["input_count"])
                for split_name, split_report in per_split.items()
                if isinstance(split_report, dict)
                and isinstance(split_report.get("input_count"), int)
            }
            if counts:
                return counts
    return _stage_per_split_counts(final_stage_report)


def _final_population_counts(
    *,
    final_stage_report: Mapping[str, object] | None,
    final_decision_report: Mapping[str, object] | None,
) -> dict[str, int]:
    """Return the final selected/surviving cohort counts for reporting."""

    if isinstance(final_decision_report, dict):
        per_split = final_decision_report.get("per_split", {})
        if isinstance(per_split, dict):
            counts = {
                str(split_name): int(split_report["selected_count"])
                for split_name, split_report in per_split.items()
                if isinstance(split_report, dict)
                and isinstance(split_report.get("selected_count"), int)
            }
            if counts:
                return counts
    return _stage_per_split_counts(final_stage_report)


def _final_head_metrics(
    stage_report: Mapping[str, object] | None,
) -> dict[str, object]:
    """Return concise per-head summaries for the final predictive stage."""

    if not isinstance(stage_report, dict):
        return {}
    heads = stage_report.get("heads", {})
    if not isinstance(heads, dict):
        return {}
    summaries: dict[str, object] = {}
    for head_id, head_report in heads.items():
        if not isinstance(head_report, dict):
            continue
        summaries[str(head_id)] = {
            "task_id": head_report.get("task_id"),
            "output_kind": head_report.get("output_kind"),
            "warnings": head_report.get("warnings"),
            "per_split": head_report.get("per_split"),
        }
    return summaries


def _final_policy_summary(
    *,
    final_dependency: str | None,
    final_stage_report: Mapping[str, object] | None,
    final_decision_report: Mapping[str, object] | None,
    decision_reports: Mapping[str, Mapping[str, object]],
) -> dict[str, object] | None:
    """Build one explicit end-to-end/final-policy summary block."""

    starting_denominator = _starting_denominator_counts(
        decision_reports=decision_reports,
        final_stage_report=final_stage_report,
        final_decision_report=final_decision_report,
    )
    final_population = _final_population_counts(
        final_stage_report=final_stage_report,
        final_decision_report=final_decision_report,
    )
    final_head_metrics = _final_head_metrics(final_stage_report)
    if (
        final_dependency is None
        and not starting_denominator
        and not final_population
        and not final_head_metrics
        and not final_decision_report
    ):
        return None

    split_names = sorted(set(starting_denominator) | set(final_population))
    cohort_flow: dict[str, object] = {}
    for split_name in split_names:
        start_count = starting_denominator.get(split_name)
        final_count = final_population.get(split_name)
        cohort_flow[split_name] = {
            "starting_denominator": start_count,
            "final_population_count": final_count,
            "overall_pass_through_rate": (
                float(final_count / start_count)
                if isinstance(start_count, int)
                and start_count > 0
                and isinstance(final_count, int)
                else None
            ),
        }

    return {
        "final_dependency_id": final_dependency,
        "final_stage_id": (
            final_stage_report.get("stage_id")
            if isinstance(final_stage_report, dict)
            else None
        ),
        "final_decision_stage_id": (
            final_decision_report.get("decision_stage_id")
            if isinstance(final_decision_report, dict)
            else None
        ),
        "decision_boundaries": {
            stage_id: report.get("per_split")
            for stage_id, report in decision_reports.items()
        },
        "cohort_flow": cohort_flow,
        "filtered_cohort_caveat": (
            "Final-policy metrics are computed on the surviving cohort after "
            "upstream filtering; use the boundary counts above to interpret "
            "denominator shifts."
            if decision_reports
            else None
        ),
        "final_head_metrics": final_head_metrics,
    }


def run_pipeline_evaluator(
    evaluator: PipelineEvaluatorSpec,
    *,
    pipeline: PipelineSpec,
    stage_reports: Mapping[str, Mapping[str, object]],
    decision_reports: Mapping[str, Mapping[str, object]],
) -> dict[str, object]:
    """Build the pipeline-level Phase 5 report payload."""

    final_dependency = _final_target_dependency(
        evaluator,
        prediction_stage_ids=set(stage_reports),
        decision_stage_ids=set(decision_reports),
    )
    final_stage_report = (
        dict(stage_reports[final_dependency])
        if final_dependency is not None and final_dependency in stage_reports
        else None
    )
    final_decision_report = (
        dict(decision_reports[final_dependency])
        if final_dependency is not None and final_dependency in decision_reports
        else None
    )
    anomaly_sidecars = {
        stage_id: report
        for stage_id, report in stage_reports.items()
        if any(
            head_report.get("output_kind") == "anomaly_score"
            for head_report in _head_reports(report)
        )
    }
    include_dataset_note = any(
        "enriched_dataset_probabilities_are_not_live_base_rates"
        in _warnings(head_report)
        for report in stage_reports.values()
        for head_report in _head_reports(report)
    )
    return {
        "node_id": evaluator.id,
        "pipeline_id": pipeline.pipeline_id,
        "report_policy": evaluator.report_policy.model_dump(
            mode="json", exclude_none=True
        ),
        "dataset_note": DATASET_NOTE if include_dataset_note else None,
        "stage_reports": dict(stage_reports),
        "decision_reports": dict(decision_reports),
        "anomaly_sidecars": anomaly_sidecars,
        "final_dependency_id": final_dependency,
        "final_stage_report": final_stage_report,
        "final_decision_report": final_decision_report,
        "final_policy_summary": _final_policy_summary(
            final_dependency=final_dependency,
            final_stage_report=final_stage_report,
            final_decision_report=final_decision_report,
            decision_reports=decision_reports,
        ),
    }
