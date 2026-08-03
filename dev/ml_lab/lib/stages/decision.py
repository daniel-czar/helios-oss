"""Decision-stage execution for the Phase 4 pipeline executor."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import pandas as pd

from dev.ml_lab.lib.artifacts import read_manifest, write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    build_producer_manifest,
    read_parquet,
    utc_now_iso,
    write_parquet_dataframe,
)
from dev.ml_lab.lib.cache import artifact_id_from_fingerprint
from dev.ml_lab.lib.fingerprints import (
    SemanticFingerprintInput,
    normalize_semantic_payload,
    semantic_fingerprint,
)
from dev.ml_lab.lib.manifests import (
    DecisionArtifactManifest,
    PredictionArtifactManifest,
    UpstreamArtifactRef,
)
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    decision_artifact_data_path,
    decision_artifact_manifest_path,
)
from dev.ml_lab.lib.specs.decisions import (
    BudgetPolicySpec,
    RulePolicySpec,
    ThresholdPolicySpec,
    TopKPolicySpec,
)
from dev.ml_lab.lib.specs.pipelines import PipelineSpec
from dev.ml_lab.lib.specs.stages import DecisionStageSpec
from dev.ml_lab.lib.types import ArtifactReuseStatus

_RULE_CLAUSE_PATTERN = re.compile(
    r"^\s*(?P<field>[A-Za-z_][A-Za-z0-9_]*)\s*(?P<op>>=|<=|==|!=|>|<)\s*(?P<value>-?\d+(?:\.\d+)?)\s*$"
)


class DecisionStageExecutionError(ValueError):
    """Raised when a decision stage cannot execute cleanly."""


@dataclass(frozen=True)
class DecisionStageResult:
    """Execution result for one decision stage."""

    decision_manifest: DecisionArtifactManifest
    decision_materialization_status: ArtifactReuseStatus
    decision_frame: pd.DataFrame


def selected_pool_addresses(decision_frame: pd.DataFrame) -> set[str]:
    """Return the selected population for a reusable decision artifact."""

    if "selected" not in decision_frame.columns:
        raise DecisionStageExecutionError(
            "decision artifact is missing the 'selected' column"
        )
    return set(
        decision_frame.loc[decision_frame["selected"].astype(bool), "pool_address"]
        .astype(str)
        .tolist()
    )


def _intersect_selected_population(
    prediction_frame: pd.DataFrame,
    upstream_decision_frames: Sequence[pd.DataFrame],
) -> pd.DataFrame:
    """Restrict a prediction artifact to the surviving upstream decision population."""

    if not upstream_decision_frames:
        return prediction_frame.copy()
    surviving = selected_pool_addresses(upstream_decision_frames[0])
    for frame in upstream_decision_frames[1:]:
        surviving = surviving & selected_pool_addresses(frame)
    return prediction_frame.loc[
        prediction_frame["pool_address"].astype(str).isin(surviving)
    ].copy()


def _field_series(frame: pd.DataFrame, field_name: str) -> pd.Series:
    """Return one decision field as a numeric series when possible."""

    if field_name not in frame.columns:
        raise DecisionStageExecutionError(
            f"decision policy references missing field '{field_name}'"
        )
    return pd.to_numeric(frame[field_name], errors="coerce")


def _apply_threshold_policy(
    frame: pd.DataFrame,
    policy: ThresholdPolicySpec,
) -> tuple[pd.Series, str]:
    """Return the selected-mask for a threshold policy."""

    values = _field_series(frame, policy.field)
    selected = pd.Series([True] * len(frame), index=frame.index)
    contract_parts: list[str] = []
    if policy.ge is not None:
        selected &= values >= policy.ge
        contract_parts.append(f"{policy.field} >= {policy.ge}")
    if policy.gt is not None:
        selected &= values > policy.gt
        contract_parts.append(f"{policy.field} > {policy.gt}")
    if policy.le is not None:
        selected &= values <= policy.le
        contract_parts.append(f"{policy.field} <= {policy.le}")
    if policy.lt is not None:
        selected &= values < policy.lt
        contract_parts.append(f"{policy.field} < {policy.lt}")
    return selected.fillna(False), " and ".join(contract_parts)


def _apply_top_k_policy(
    frame: pd.DataFrame,
    policy: TopKPolicySpec,
) -> tuple[pd.Series, str]:
    """Return the selected-mask for a top-k policy."""

    values = _field_series(frame, policy.field)
    selected = pd.Series(False, index=frame.index)
    for _, split_frame in frame.assign(__decision_value=values).groupby(
        "split", sort=True
    ):
        chosen = split_frame.sort_values(
            "__decision_value",
            ascending=False,
            kind="mergesort",
        ).head(policy.k)
        selected.loc[chosen.index] = True
    return selected, f"top_k(field={policy.field}, k={policy.k})"


def _apply_budget_policy(
    frame: pd.DataFrame,
    policy: BudgetPolicySpec,
) -> tuple[pd.Series, str]:
    """Return the selected-mask for a budget policy."""

    values = _field_series(frame, policy.field)
    selected = pd.Series(False, index=frame.index)
    for _, split_frame in frame.assign(__decision_value=values).groupby(
        "split", sort=True
    ):
        ordered = split_frame.sort_values(
            "__decision_value",
            ascending=False,
            kind="mergesort",
        )
        running_total = 0.0
        for row_index, row in ordered.iterrows():
            value = float(row["__decision_value"])
            if pd.isna(value):
                continue
            if running_total + value > policy.budget_limit:
                continue
            running_total += value
            selected.loc[row_index] = True
    return (
        selected,
        f"budget(field={policy.field}, budget_limit={policy.budget_limit})",
    )


def _apply_rule_policy(
    frame: pd.DataFrame,
    policy: RulePolicySpec,
) -> tuple[pd.Series, str]:
    """Return the selected-mask for a narrow explicit rule policy."""

    clauses = [clause.strip() for clause in policy.expression.split(" and ")]
    if not clauses:
        raise DecisionStageExecutionError("rule policy expression cannot be empty")
    selected = pd.Series([True] * len(frame), index=frame.index)
    for clause in clauses:
        match = _RULE_CLAUSE_PATTERN.match(clause)
        if match is None:
            raise DecisionStageExecutionError(
                f"unsupported rule clause {clause!r}; Phase 4 only supports simple comparisons joined by 'and'"
            )
        field_name = match.group("field")
        operator = match.group("op")
        threshold = float(match.group("value"))
        values = _field_series(frame, field_name)
        if operator == ">=":
            selected &= values >= threshold
        elif operator == ">":
            selected &= values > threshold
        elif operator == "<=":
            selected &= values <= threshold
        elif operator == "<":
            selected &= values < threshold
        elif operator == "==":
            selected &= values == threshold
        elif operator == "!=":
            selected &= values != threshold
        else:  # pragma: no cover - regex already constrains this.
            raise DecisionStageExecutionError(f"unsupported rule operator '{operator}'")
    return selected.fillna(False), policy.expression


def _read_decision_manifest(path: Path) -> DecisionArtifactManifest | None:
    """Read an existing decision manifest when it already exists."""

    if not path.exists():
        return None
    manifest = read_manifest(path)
    if not isinstance(manifest, DecisionArtifactManifest):
        raise DecisionStageExecutionError(f"{path}: expected a decision manifest")
    return manifest


def run_decision_stage(
    stage: DecisionStageSpec,
    *,
    pipeline: PipelineSpec,
    source_prediction_manifest: PredictionArtifactManifest,
    source_prediction_frame: pd.DataFrame,
    upstream_decision_manifests: Sequence[DecisionArtifactManifest],
    upstream_decision_frames: Sequence[pd.DataFrame],
    run_id: str,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> DecisionStageResult:
    """Execute one reusable decision stage."""

    filtered_prediction_frame = _intersect_selected_population(
        source_prediction_frame,
        upstream_decision_frames,
    )
    policy = stage.policy
    if filtered_prediction_frame.empty:
        raise DecisionStageExecutionError(
            f"decision stage '{stage.id}' resolved to zero upstream prediction rows"
        )

    matching_head_frame = filtered_prediction_frame.loc[
        filtered_prediction_frame["head_id"] == policy.input_head.head_id
    ].copy()
    if matching_head_frame.empty:
        raise DecisionStageExecutionError(
            f"decision stage '{stage.id}' could not resolve head '{policy.input_head.head_id}'"
        )

    if isinstance(policy, ThresholdPolicySpec):
        selected_mask, contract = _apply_threshold_policy(matching_head_frame, policy)
    elif isinstance(policy, TopKPolicySpec):
        selected_mask, contract = _apply_top_k_policy(matching_head_frame, policy)
    elif isinstance(policy, BudgetPolicySpec):
        selected_mask, contract = _apply_budget_policy(matching_head_frame, policy)
    elif isinstance(policy, RulePolicySpec):
        selected_mask, contract = _apply_rule_policy(matching_head_frame, policy)
    else:  # pragma: no cover - the discriminated union already constrains this.
        raise DecisionStageExecutionError(
            f"unsupported decision policy type '{policy.type}'"
        )

    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=REPO_ROOT / "dev" / "ml_lab" / "scripts" / "run_pipeline.py",
        producer_module_paths=(
            Path(__file__),
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "cache.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "manifests.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "paths.py",
        ),
        repo_root=REPO_ROOT,
    )

    upstream_fingerprints = {
        "prediction": source_prediction_manifest.artifact_fingerprint,
        **{
            f"decision:{manifest.stage_id}": manifest.artifact_fingerprint
            for manifest in upstream_decision_manifests
        },
    }
    decision_fingerprint = semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(
                stage.model_dump(mode="json", exclude_none=True)
            ),
            upstream_artifact_fingerprints=upstream_fingerprints,
            execution_parameters={
                "input_stage_id": policy.input_head.stage_id,
                "input_head_id": policy.input_head.head_id,
                "row_count": int(len(matching_head_frame)),
                "selected_count": int(selected_mask.sum()),
            },
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )
    decision_artifact_id = artifact_id_from_fingerprint(
        "decision",
        stage_id=stage.id,
        fingerprint=decision_fingerprint,
    )
    manifest_path = decision_artifact_manifest_path(
        decision_artifact_id,
        ml_lab_root=ml_lab_root,
    )
    decision_manifest = _read_decision_manifest(manifest_path)
    if decision_manifest is None:
        decision_frame = matching_head_frame.loc[
            :,
            [
                "pool_address",
                "split",
                "stage_id",
                "head_id",
                "task_id",
                "output_kind",
                "primary_value",
                "predicted_label",
            ],
        ].copy()
        decision_frame.rename(
            columns={
                "stage_id": "source_stage_id",
                "head_id": "source_head_id",
            },
            inplace=True,
        )
        decision_frame.insert(0, "decision_stage_id", stage.id)
        decision_frame["selected"] = selected_mask.astype(bool).tolist()
        decision_frame["source_run_id"] = run_id
        decision_frame["source_export_id"] = pipeline.export_id
        decision_frame["artifact_fingerprint"] = decision_fingerprint
        write_parquet_dataframe(
            decision_frame,
            decision_artifact_data_path(
                decision_artifact_id,
                ml_lab_root=ml_lab_root,
            ),
        )
        decision_manifest = DecisionArtifactManifest(
            dataset_id=pipeline.dataset_id,
            export_id=pipeline.export_id,
            decision_artifact_id=decision_artifact_id,
            source_run_id=run_id,
            stage_id=stage.id,
            source_prediction_artifact_id=source_prediction_manifest.prediction_artifact_id,
            source_head_id=policy.input_head.head_id,
            decision_policy_type=policy.type,
            selected_population_contract=contract,
            upstream_artifacts=tuple(
                [
                    UpstreamArtifactRef(
                        artifact_kind=source_prediction_manifest.artifact_kind,
                        artifact_id=source_prediction_manifest.prediction_artifact_id,
                        artifact_fingerprint=source_prediction_manifest.artifact_fingerprint,
                    ),
                    *[
                        UpstreamArtifactRef(
                            artifact_kind=manifest.artifact_kind,
                            artifact_id=manifest.decision_artifact_id,
                            artifact_fingerprint=manifest.artifact_fingerprint,
                        )
                        for manifest in upstream_decision_manifests
                    ],
                ]
            ),
            row_count=int(len(decision_frame)),
            produced_at_utc=utc_now_iso(),
            artifact_fingerprint=decision_fingerprint,
            producer=producer,
            producer_git_sha=producer_git_sha,
        )
        write_manifest(decision_manifest, manifest_path)
        decision_status: ArtifactReuseStatus = "built"
    else:
        decision_status = "reused"
        decision_frame = read_parquet(
            decision_artifact_data_path(
                decision_artifact_id,
                ml_lab_root=ml_lab_root,
            )
        )

    return DecisionStageResult(
        decision_manifest=decision_manifest,
        decision_materialization_status=decision_status,
        decision_frame=decision_frame,
    )
