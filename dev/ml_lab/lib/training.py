"""Phase 5 training-policy execution and prediction provenance helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import pandas as pd
from sklearn.model_selection import GroupKFold

try:
    from sklearn.model_selection import StratifiedGroupKFold
except ImportError:  # pragma: no cover - older sklearn fallback.
    StratifiedGroupKFold = None

from dev.ml_lab.lib.calibration import CalibrationError, apply_calibration
from dev.ml_lab.lib.conformal import ConformalError, apply_conformal
from dev.ml_lab.lib.models import (
    HeadPredictionOutput,
    ModelExecutionError,
    fit_model_bundle_from_frame,
    predict_heads,
)
from dev.ml_lab.lib.relational_runtime import (
    PreparedRelationalRuntimeState,
    RelationalRuntimeError,
    RelationalSidecarFrame,
    apply_fitted_relational_runtime_features,
    fit_and_apply_relational_runtime_features,
    fitted_relational_states_payload,
    heldout_safe_relational_provenance,
    load_fitted_relational_states,
    model_relational_provenance,
    oof_fold_relational_provenance,
    oof_unified_relational_provenance,
    oof_unified_relational_state_fingerprint,
    single_state_prediction_relational_provenance,
)
from dev.ml_lab.lib.preprocessing import (
    PreparedPreprocessingState,
    PreprocessingContractError,
    apply_fitted_preprocessing_state,
    fit_and_apply_preprocessing_state,
    heldout_safe_prediction_provenance,
    oof_fold_prediction_provenance,
    oof_unified_prediction_provenance,
    oof_unified_preprocessing_state_fingerprint,
    partition_safety_by_split,
    single_state_prediction_provenance,
    stable_split_order,
)
from dev.ml_lab.lib.specs.common import PredictionHeadSpec, TrainingPolicySpec
from dev.ml_lab.lib.specs.models import ModelSpec
from dev.ml_lab.lib.specs.relational import RelationalRuntimeFeatureSpec
from dev.ml_lab.lib.specs.tasks import TaskSpec
from dev.ml_lab.lib.tasks import target_series, training_mask


class TrainingExecutionError(ValueError):
    """Raised when Phase 5 training-policy execution cannot complete cleanly."""


@dataclass(frozen=True)
class StageTrainingArtifacts:
    """Prediction outputs plus provenance for one training-policy run."""

    model_bundle: dict[str, Any]
    prediction_frame: pd.DataFrame
    partition_row_counts: dict[str, int]
    partition_file_names: dict[str, str]
    split_prediction_roles: dict[str, str]
    training_provenance: dict[str, object]
    preprocessing_state_fingerprint: str | None = None
    prediction_preprocessing_state_fingerprint: str | None = None
    model_preprocessing_provenance: dict[str, object] = field(default_factory=dict)
    prediction_preprocessing_provenance: dict[str, object] = field(default_factory=dict)
    prediction_preprocessing_provenance_kind: str | None = None
    oof_fold_preprocessing_states: tuple[dict[str, object], ...] = field(
        default_factory=tuple
    )
    heldout_safe_preprocessing_state: dict[str, object] | None = None
    calibration_provenance: dict[str, object] | None = None
    conformal_provenance: dict[str, object] | None = None
    prepared_preprocessing_state: PreparedPreprocessingState | None = None
    relational_state_fingerprint: str | None = None
    prediction_relational_state_fingerprint: str | None = None
    model_relational_provenance: dict[str, object] = field(default_factory=dict)
    prediction_relational_provenance: dict[str, object] = field(default_factory=dict)
    prediction_relational_provenance_kind: str | None = None
    oof_fold_relational_states: tuple[dict[str, object], ...] = field(
        default_factory=tuple
    )
    heldout_safe_relational_state: dict[str, object] | None = None
    prepared_relational_runtime_state: PreparedRelationalRuntimeState | None = None
    relational_audit_frame: pd.DataFrame | None = None
    relational_sidecar_frames: tuple[RelationalSidecarFrame, ...] = field(
        default_factory=tuple
    )


def _prediction_rows(
    prediction_frame_source: pd.DataFrame,
    *,
    output_heads: Sequence[PredictionHeadSpec],
    prediction_outputs: Mapping[str, HeadPredictionOutput],
    prediction_role: str,
    fold_index: int | None,
) -> pd.DataFrame:
    """Build one canonical prediction frame slice for a partition role."""

    rows: list[dict[str, object]] = []
    reset_frame = prediction_frame_source.reset_index(drop=True)
    if reset_frame.empty:
        return pd.DataFrame(
            columns=[
                "pool_address",
                "split",
                "head_id",
                "task_id",
                "output_kind",
                "primary_value",
                "predicted_label",
                "aux_payload_json",
                "prediction_set",
                "prediction_role",
                "fold_index",
            ]
        )
    for output_head in output_heads:
        head_output = prediction_outputs[output_head.head_id]
        for row_index, row in reset_frame.iterrows():
            rows.append(
                {
                    "pool_address": str(row["pool_address"]),
                    "split": str(row["split"]),
                    "head_id": output_head.head_id,
                    "task_id": output_head.task_id,
                    "output_kind": output_head.output_kind,
                    "primary_value": float(head_output.primary_values[row_index]),
                    "predicted_label": head_output.predicted_labels[row_index],
                    "aux_payload_json": head_output.aux_payload_json[row_index],
                    "prediction_set": head_output.prediction_sets[row_index],
                    "prediction_role": prediction_role,
                    "fold_index": fold_index,
                }
            )
    return pd.DataFrame(
        rows,
        columns=[
            "pool_address",
            "split",
            "head_id",
            "task_id",
            "output_kind",
            "primary_value",
            "predicted_label",
            "aux_payload_json",
            "prediction_set",
            "prediction_role",
            "fold_index",
        ],
    )


def _prediction_role_for_split(
    split_name: str,
    *,
    training_mode: str,
) -> str:
    """Return the provenance role label for one split."""

    if split_name == "train":
        return "train_oof" if training_mode == "oof_kfold" else "train_full_fit"
    return f"{split_name}_heldout"


def _sample_weighting_declaration(policy: TrainingPolicySpec) -> dict[str, object]:
    """Return the stage-local sample weighting declaration for provenance."""

    return policy.sample_weighting.model_dump(mode="json", exclude_none=True)


def _sample_weighting_provenance_from_bundle(
    model_bundle: Mapping[str, Any],
) -> dict[str, object]:
    """Return per-head sample-weighting provenance persisted in a model bundle."""

    raw = model_bundle.get("sample_weighting_by_head")
    if not isinstance(raw, dict):
        return {}
    return {
        str(head_id): dict(provenance)
        for head_id, provenance in raw.items()
        if isinstance(provenance, dict)
    }


def _full_fit_relational_audit_frame(
    transformed_stage_frame: pd.DataFrame,
    *,
    relational_state_fingerprint: str,
    fit_population_label: str,
) -> pd.DataFrame:
    """Return the honest relational audit frame for one full-fit stage."""

    audit_frame = transformed_stage_frame.copy()
    audit_frame["prediction_role"] = audit_frame["split"].map(
        lambda split_name: _prediction_role_for_split(
            str(split_name), training_mode="full_fit"
        )
    )
    audit_frame["fold_index"] = pd.Series(
        [pd.NA] * len(audit_frame),
        index=audit_frame.index,
        dtype="Int64",
    )
    audit_frame["relational_state_fingerprint"] = relational_state_fingerprint
    audit_frame["relational_fit_population_label"] = fit_population_label
    return audit_frame


def _relational_audit_metadata(
    prepared_runtime: PreparedRelationalRuntimeState,
) -> tuple[str, str]:
    """Return the shared state key and fit-population label for one audit slice."""

    if prepared_runtime.relational_state_fingerprint is None:
        raise TrainingExecutionError(
            "relational audit rows require a relational_state_fingerprint"
        )
    fit_population_labels = {
        state.fit_population_label for state in prepared_runtime.fitted_states
    }
    if len(fit_population_labels) != 1:
        raise TrainingExecutionError(
            "relational audit rows require one shared fit population label"
        )
    return (
        prepared_runtime.relational_state_fingerprint,
        next(iter(fit_population_labels)),
    )


def _annotate_relational_sidecar_frames(
    prepared_runtime: PreparedRelationalRuntimeState,
    *,
    allowed_pool_addresses: set[str] | None = None,
    training_mode: str | None = None,
    fixed_prediction_role: str | None = None,
    fold_index: int | None = None,
) -> tuple[RelationalSidecarFrame, ...]:
    """Attach provenance columns to runtime sidecar frames for one execution slice."""

    if not prepared_runtime.sidecar_frames:
        return tuple()
    if training_mode is None and fixed_prediction_role is None:
        raise TrainingExecutionError(
            "relational sidecar annotation requires a prediction role contract"
        )

    relational_state_fingerprint, fit_population_label = _relational_audit_metadata(
        prepared_runtime
    )
    annotated_frames: list[RelationalSidecarFrame] = []
    for sidecar_frame in prepared_runtime.sidecar_frames:
        frame = sidecar_frame.frame.copy()
        if allowed_pool_addresses is not None:
            frame = frame.loc[
                frame["pool_address"].astype(str).isin(allowed_pool_addresses)
            ].copy()
        if frame.empty:
            continue

        if fixed_prediction_role is not None:
            frame["prediction_role"] = fixed_prediction_role
        else:
            assert training_mode is not None
            frame["prediction_role"] = frame["split"].map(
                lambda split_name: _prediction_role_for_split(
                    str(split_name), training_mode=training_mode
                )
            )
        frame["fold_index"] = pd.Series(
            [fold_index if fold_index is not None else pd.NA] * len(frame),
            index=frame.index,
            dtype="Int64",
        )
        frame["relational_state_fingerprint"] = relational_state_fingerprint
        frame["relational_fit_population_label"] = fit_population_label

        sort_columns = [
            column_name
            for column_name in ("split", "pool_address", "neighbor_rank")
            if column_name in frame.columns
        ]
        if sort_columns:
            frame = frame.sort_values(
                sort_columns,
                ascending=[True] * len(sort_columns),
                kind="mergesort",
            )
        annotated_frames.append(
            RelationalSidecarFrame(
                transform_id=sidecar_frame.transform_id,
                method=sidecar_frame.method,
                frame=frame.reset_index(drop=True),
            )
        )
    return tuple(annotated_frames)


def _fit_frame(stage_frame: pd.DataFrame) -> pd.DataFrame:
    """Return the rows used for fitting."""

    fit_mask = training_mask(stage_frame)
    fit_frame = stage_frame.loc[fit_mask].copy()
    if fit_frame.empty:
        raise TrainingExecutionError("training policy resolved to zero fit rows")
    return fit_frame


def _supervised_tasks_without_labels(
    tasks_by_head: Mapping[str, TaskSpec],
    fit_frame: pd.DataFrame,
) -> tuple[str, ...]:
    """Return supervised task IDs that resolve to zero labeled rows."""

    missing: list[str] = []
    for task in tasks_by_head.values():
        if task.supervision_mode == "unsupervised":
            continue
        train_target = target_series(task, fit_frame)
        if train_target is None or not train_target.notna().any():
            missing.append(task.task_id)
    return tuple(sorted(set(missing)))


def prepare_full_fit_runtime(
    *,
    stage_frame: pd.DataFrame,
    feature_columns: list[str],
    preprocessing_contract: Mapping[str, object],
    producer_code_fingerprint: str,
) -> PreparedPreprocessingState:
    """Prepare the single-state preprocessing runtime for a full-fit stage."""

    fit_frame = _fit_frame(stage_frame)
    return fit_and_apply_preprocessing_state(
        stage_frame,
        fit_frame=fit_frame,
        feature_columns=feature_columns,
        contract=preprocessing_contract,
        fit_population_label="train",
        producer_code_fingerprint=producer_code_fingerprint,
    )


def _fold_iterator(
    train_frame: pd.DataFrame,
    *,
    policy: TrainingPolicySpec,
) -> list[tuple[pd.Index, pd.Index]]:
    """Return deterministic grouped folds for OOF execution."""

    if policy.group_key not in train_frame.columns:
        raise TrainingExecutionError(
            f"training policy group_key '{policy.group_key}' is missing from the stage frame"
        )
    groups = train_frame[policy.group_key].astype(str)
    unique_group_count = int(groups.nunique(dropna=False))
    if policy.n_splits is None:
        raise TrainingExecutionError("oof_kfold training requires n_splits")
    if unique_group_count < policy.n_splits:
        raise TrainingExecutionError(
            f"oof_kfold needs at least {policy.n_splits} unique groups, found {unique_group_count}"
        )

    if policy.stratify_field is not None:
        if policy.stratify_field not in train_frame.columns:
            raise TrainingExecutionError(
                f"training policy stratify_field '{policy.stratify_field}' is missing from the stage frame"
            )
        if StratifiedGroupKFold is None:
            raise TrainingExecutionError(
                "stratified grouped OOF execution requires sklearn StratifiedGroupKFold support"
            )
        splitter = StratifiedGroupKFold(
            n_splits=policy.n_splits,
            shuffle=False,
        )
        stratify = train_frame[policy.stratify_field]
        split_iter = splitter.split(train_frame, stratify, groups)
    else:
        splitter = GroupKFold(n_splits=policy.n_splits)
        split_iter = splitter.split(train_frame, groups=groups)

    folds: list[tuple[pd.Index, pd.Index]] = []
    for fit_indices, holdout_indices in split_iter:
        folds.append(
            (
                train_frame.index.take(fit_indices),
                train_frame.index.take(holdout_indices),
            )
        )
    return folds


def _full_fit_predictions(
    *,
    model_spec: ModelSpec,
    tasks_by_head: Mapping[str, TaskSpec],
    stage_frame: pd.DataFrame,
    feature_columns: list[str],
    output_heads: Sequence[PredictionHeadSpec],
    training_policy: TrainingPolicySpec,
    preprocessing_contract: Mapping[str, object],
    relational_runtime_features: Sequence[RelationalRuntimeFeatureSpec] | None,
    producer_code_fingerprint: str,
    declared_split_order: Sequence[str] | None = None,
    prepared_full_fit_runtime: PreparedPreprocessingState | None = None,
    prepared_full_fit_relational_runtime: PreparedRelationalRuntimeState | None = None,
    reusable_model_bundle: Mapping[str, Any] | None = None,
    preprocessing_only: bool = False,
) -> StageTrainingArtifacts:
    """Fit once on the train partition and predict every split."""

    relational_specs = list(relational_runtime_features or [])
    relational_runtime: PreparedRelationalRuntimeState | None = None
    runtime_feature_columns = list(feature_columns)

    if reusable_model_bundle is not None:
        model_bundle = dict(reusable_model_bundle)
        raw_fitted_state = model_bundle.get("preprocessing_state")
        if not isinstance(raw_fitted_state, dict):
            raise TrainingExecutionError(
                "cached full_fit model bundle is missing preprocessing_state"
            )
        raw_preprocessing_fingerprint = model_bundle.get(
            "preprocessing_state_fingerprint"
        )
        if not isinstance(raw_preprocessing_fingerprint, str) or not (
            raw_preprocessing_fingerprint
        ):
            raise TrainingExecutionError(
                "cached full_fit model bundle is missing preprocessing_state_fingerprint"
            )
        prepared_runtime = apply_fitted_preprocessing_state(
            stage_frame,
            fit_frame=_fit_frame(stage_frame),
            feature_columns=feature_columns,
            contract=preprocessing_contract,
            fitted_state=raw_fitted_state,
            preprocessing_state_fingerprint=raw_preprocessing_fingerprint,
        )
        if relational_specs:
            raw_relational_states = model_bundle.get("relational_runtime_states")
            if not isinstance(raw_relational_states, list):
                raise TrainingExecutionError(
                    "cached full_fit model bundle is missing relational_runtime_states"
                )
            raw_relational_fingerprint = model_bundle.get(
                "relational_state_fingerprint"
            )
            if not isinstance(raw_relational_fingerprint, str) or not (
                raw_relational_fingerprint
            ):
                raise TrainingExecutionError(
                    "cached full_fit model bundle is missing relational_state_fingerprint"
                )
            relational_runtime = apply_fitted_relational_runtime_features(
                prepared_runtime.transformed_stage_frame,
                fitted_states=load_fitted_relational_states(raw_relational_states),
                feature_columns=feature_columns,
                producer_code_fingerprint=producer_code_fingerprint,
                tasks_by_head=tasks_by_head,
            )
            if (
                relational_runtime.relational_state_fingerprint
                != raw_relational_fingerprint
            ):
                raise TrainingExecutionError(
                    "cached full_fit model bundle relational fingerprint does not "
                    "match its persisted fitted states"
                )
            runtime_feature_columns = list(relational_runtime.stage_feature_columns)
    else:
        model_bundle = {}
        prepared_runtime = prepared_full_fit_runtime or prepare_full_fit_runtime(
            stage_frame=stage_frame,
            feature_columns=feature_columns,
            preprocessing_contract=preprocessing_contract,
            producer_code_fingerprint=producer_code_fingerprint,
        )
        if relational_specs:
            relational_runtime = (
                prepared_full_fit_relational_runtime
                or fit_and_apply_relational_runtime_features(
                    prepared_runtime.transformed_stage_frame,
                    fit_frame=prepared_runtime.transformed_fit_frame,
                    feature_columns=feature_columns,
                    transform_specs=relational_specs,
                    fit_population_label="train",
                    producer_code_fingerprint=producer_code_fingerprint,
                    tasks_by_head=tasks_by_head,
                )
            )
            runtime_feature_columns = list(relational_runtime.stage_feature_columns)
    transformed_fit_frame = (
        relational_runtime.transformed_fit_frame
        if relational_runtime is not None
        and relational_runtime.transformed_fit_frame is not None
        else prepared_runtime.transformed_fit_frame
    )
    transformed_stage_frame = (
        relational_runtime.transformed_stage_frame
        if relational_runtime is not None
        else prepared_runtime.transformed_stage_frame
    )
    relational_audit_metadata: tuple[str, str] | None = None
    if relational_runtime is not None:
        relational_audit_metadata = _relational_audit_metadata(relational_runtime)
    relational_audit_frame = (
        _full_fit_relational_audit_frame(
            transformed_stage_frame,
            relational_state_fingerprint=relational_audit_metadata[0],
            fit_population_label=relational_audit_metadata[1],
        )
        if relational_audit_metadata is not None
        else None
    )
    relational_sidecar_frames = (
        _annotate_relational_sidecar_frames(
            relational_runtime,
            training_mode="full_fit",
        )
        if relational_runtime is not None
        else tuple()
    )
    heldout_stage_frame = transformed_stage_frame.loc[
        transformed_stage_frame["split"] != "train"
    ].copy()
    produced_splits = stable_split_order(
        heldout_stage_frame["split"].astype(str).unique(),
        declared_split_order=declared_split_order,
    )
    training_provenance = {
        "mode": "full_fit",
        "fit_row_count": int(len(transformed_fit_frame)),
        "final_refit_enabled": bool(training_policy.final_refit),
        "canonical_prediction_splits": produced_splits,
        "prediction_roles_by_split": {
            str(split_name): _prediction_role_for_split(
                str(split_name), training_mode="full_fit"
            )
            for split_name in produced_splits
        },
    }
    if preprocessing_only:
        return StageTrainingArtifacts(
            model_bundle={},
            prediction_frame=pd.DataFrame(),
            partition_row_counts={},
            partition_file_names={},
            split_prediction_roles={},
            training_provenance=training_provenance,
            preprocessing_state_fingerprint=(
                prepared_runtime.preprocessing_state_fingerprint
            ),
            prediction_preprocessing_state_fingerprint=(
                prepared_runtime.preprocessing_state_fingerprint
            ),
            model_preprocessing_provenance=dict(prepared_runtime.fitted_state),
            prediction_preprocessing_provenance=single_state_prediction_provenance(
                prepared_runtime.fitted_state,
                preprocessing_state_fingerprint=(
                    prepared_runtime.preprocessing_state_fingerprint
                ),
                produced_splits=produced_splits,
                declared_split_order=declared_split_order,
            ),
            prediction_preprocessing_provenance_kind="single_state_v1",
            prepared_preprocessing_state=prepared_runtime,
            relational_state_fingerprint=(
                relational_runtime.relational_state_fingerprint
                if relational_runtime is not None
                else None
            ),
            prediction_relational_state_fingerprint=(
                relational_runtime.relational_state_fingerprint
                if relational_runtime is not None
                else None
            ),
            model_relational_provenance=(
                model_relational_provenance(relational_runtime.fitted_states)
                if relational_runtime is not None
                else {}
            ),
            prediction_relational_provenance=(
                single_state_prediction_relational_provenance(
                    relational_runtime.fitted_states,
                    relational_state_fingerprint=(
                        relational_runtime.relational_state_fingerprint
                    ),
                    produced_splits=produced_splits,
                    declared_split_order=declared_split_order,
                )
                if relational_runtime is not None
                and relational_runtime.relational_state_fingerprint is not None
                else {}
            ),
            prediction_relational_provenance_kind=(
                "single_state_v1" if relational_runtime is not None else None
            ),
            prepared_relational_runtime_state=relational_runtime,
            relational_audit_frame=relational_audit_frame,
            relational_sidecar_frames=relational_sidecar_frames,
        )
    if reusable_model_bundle is None:
        model_bundle = fit_model_bundle_from_frame(
            model_spec=model_spec,
            tasks_by_head=dict(tasks_by_head),
            fit_frame=transformed_fit_frame,
            feature_columns=runtime_feature_columns,
            sample_weighting=training_policy.sample_weighting,
        )
        model_bundle["preprocessing_state"] = dict(prepared_runtime.fitted_state)
        model_bundle["preprocessing_state_fingerprint"] = (
            prepared_runtime.preprocessing_state_fingerprint
        )
        if relational_runtime is not None:
            model_bundle["relational_runtime_states"] = list(
                fitted_relational_states_payload(relational_runtime.fitted_states)
            )
            model_bundle["relational_state_fingerprint"] = (
                relational_runtime.relational_state_fingerprint
            )
    if heldout_stage_frame.empty:
        frame = _prediction_rows(
            heldout_stage_frame,
            output_heads=output_heads,
            prediction_outputs={},
            prediction_role="heldout",
            fold_index=None,
        )
    else:
        outputs = predict_heads(
            bundle=model_bundle,
            tasks_by_head=dict(tasks_by_head),
            stage_frame=heldout_stage_frame,
            feature_columns=runtime_feature_columns,
        )
        frame = _prediction_rows(
            heldout_stage_frame,
            output_heads=output_heads,
            prediction_outputs=outputs,
            prediction_role="heldout",
            fold_index=None,
        )
    if not frame.empty:
        frame["prediction_role"] = frame["split"].map(
            lambda split_name: _prediction_role_for_split(
                str(split_name), training_mode="full_fit"
            )
        )
    if training_policy.sample_weighting.mode != "none":
        training_provenance["sample_weighting"] = {
            "declaration": _sample_weighting_declaration(training_policy),
            "by_head": _sample_weighting_provenance_from_bundle(model_bundle),
        }
    return StageTrainingArtifacts(
        model_bundle=model_bundle,
        prediction_frame=frame,
        partition_row_counts={},
        partition_file_names={},
        split_prediction_roles={},
        training_provenance=training_provenance,
        preprocessing_state_fingerprint=(
            prepared_runtime.preprocessing_state_fingerprint
        ),
        prediction_preprocessing_state_fingerprint=(
            prepared_runtime.preprocessing_state_fingerprint
        ),
        model_preprocessing_provenance=dict(prepared_runtime.fitted_state),
        prediction_preprocessing_provenance=single_state_prediction_provenance(
            prepared_runtime.fitted_state,
            preprocessing_state_fingerprint=(
                prepared_runtime.preprocessing_state_fingerprint
            ),
            produced_splits=produced_splits,
            declared_split_order=declared_split_order,
        ),
        prediction_preprocessing_provenance_kind="single_state_v1",
        prepared_preprocessing_state=prepared_runtime,
        relational_state_fingerprint=(
            relational_runtime.relational_state_fingerprint
            if relational_runtime is not None
            else None
        ),
        prediction_relational_state_fingerprint=(
            relational_runtime.relational_state_fingerprint
            if relational_runtime is not None
            else None
        ),
        model_relational_provenance=(
            model_relational_provenance(relational_runtime.fitted_states)
            if relational_runtime is not None
            else {}
        ),
        prediction_relational_provenance=(
            single_state_prediction_relational_provenance(
                relational_runtime.fitted_states,
                relational_state_fingerprint=(
                    relational_runtime.relational_state_fingerprint
                ),
                produced_splits=produced_splits,
                declared_split_order=declared_split_order,
            )
            if relational_runtime is not None
            and relational_runtime.relational_state_fingerprint is not None
            else {}
        ),
        prediction_relational_provenance_kind=(
            "single_state_v1" if relational_runtime is not None else None
        ),
        prepared_relational_runtime_state=relational_runtime,
        relational_audit_frame=relational_audit_frame,
        relational_sidecar_frames=relational_sidecar_frames,
    )


def _oof_predictions(
    *,
    model_spec: ModelSpec,
    tasks_by_head: Mapping[str, TaskSpec],
    stage_frame: pd.DataFrame,
    feature_columns: list[str],
    output_heads: Sequence[PredictionHeadSpec],
    training_policy: TrainingPolicySpec,
    preprocessing_contract: Mapping[str, object],
    relational_runtime_features: Sequence[RelationalRuntimeFeatureSpec] | None,
    producer_code_fingerprint: str,
    declared_split_order: Sequence[str] | None = None,
    preprocessing_only: bool = False,
) -> StageTrainingArtifacts:
    """Fit grouped OOF models for train rows and a final model for held-out rows."""

    fit_frame = _fit_frame(stage_frame)
    train_frame = fit_frame.loc[fit_frame["split"] == "train"].copy()
    if train_frame.empty:
        raise TrainingExecutionError(
            "oof_kfold training requires an explicit train split"
        )

    fold_frames: list[pd.DataFrame] = []
    relational_audit_frames: list[pd.DataFrame] = []
    relational_sidecar_frames: list[RelationalSidecarFrame] = []
    fold_preprocessing_states: list[dict[str, object]] = []
    fold_relational_states: list[dict[str, object]] = []
    fold_sample_weighting: list[dict[str, object]] = []
    degraded_oof_folds: list[dict[str, object]] = []
    relational_specs = list(relational_runtime_features or [])
    folds = _fold_iterator(train_frame, policy=training_policy)
    for fold_number, (fold_fit_index, fold_holdout_index) in enumerate(folds):
        fold_fit_frame = train_frame.loc[fold_fit_index].copy()
        fold_holdout_frame = train_frame.loc[fold_holdout_index].copy()
        if fold_fit_frame.empty or fold_holdout_frame.empty:
            raise TrainingExecutionError(
                f"oof_kfold fold {fold_number} resolved to an empty fit or holdout slice"
            )
        fold_runtime = fit_and_apply_preprocessing_state(
            pd.concat([fold_fit_frame, fold_holdout_frame], axis=0),
            fit_frame=fold_fit_frame,
            feature_columns=feature_columns,
            contract=preprocessing_contract,
            fit_population_label=f"fold_{fold_number}_fit",
            producer_code_fingerprint=producer_code_fingerprint,
        )
        fold_preprocessing_states.append(
            oof_fold_prediction_provenance(
                fold_runtime.fitted_state,
                fold_index=fold_number,
                preprocessing_state_fingerprint=(
                    fold_runtime.preprocessing_state_fingerprint
                ),
            )
        )
        fold_relational_runtime: PreparedRelationalRuntimeState | None = None
        fold_feature_columns = list(feature_columns)
        if relational_specs:
            fold_relational_runtime = fit_and_apply_relational_runtime_features(
                fold_runtime.transformed_stage_frame,
                fit_frame=fold_runtime.transformed_fit_frame,
                feature_columns=feature_columns,
                transform_specs=relational_specs,
                fit_population_label=f"fold_{fold_number}_fit",
                producer_code_fingerprint=producer_code_fingerprint,
                tasks_by_head=tasks_by_head,
            )
            if fold_relational_runtime.relational_state_fingerprint is None:
                raise TrainingExecutionError(
                    "fold-local relational runtime did not return a fingerprint"
                )
            fold_relational_states.append(
                oof_fold_relational_provenance(
                    fold_relational_runtime.fitted_states,
                    fold_index=fold_number,
                    relational_state_fingerprint=(
                        fold_relational_runtime.relational_state_fingerprint
                    ),
                )
            )
            fold_feature_columns = list(fold_relational_runtime.stage_feature_columns)
        if not preprocessing_only:
            fold_bundle_fit_frame = (
                fold_relational_runtime.transformed_fit_frame
                if fold_relational_runtime is not None
                and fold_relational_runtime.transformed_fit_frame is not None
                else fold_runtime.transformed_fit_frame
            )
            zero_label_tasks = _supervised_tasks_without_labels(
                tasks_by_head,
                fold_bundle_fit_frame,
            )
            if zero_label_tasks:
                fallback_fit_frame_source = (
                    fold_relational_runtime.transformed_stage_frame
                    if fold_relational_runtime is not None
                    else fold_runtime.transformed_stage_frame
                )
                fold_bundle_fit_frame = fallback_fit_frame_source.loc[
                    train_frame.index
                ].copy()
                unresolved_zero_label_tasks = _supervised_tasks_without_labels(
                    tasks_by_head,
                    fold_bundle_fit_frame,
                )
                if unresolved_zero_label_tasks:
                    raise TrainingExecutionError(
                        "oof_kfold fold "
                        f"{fold_number} could not resolve labeled fit rows for tasks: "
                        f"{', '.join(unresolved_zero_label_tasks)}"
                    )
                degraded_oof_folds.append(
                    {
                        "fold_index": fold_number,
                        "reason": "zero_labeled_fold_fit",
                        "task_ids": list(zero_label_tasks),
                        "fallback_fit_population": "full_train_with_fold_local_state",
                    }
                )
            fold_bundle = fit_model_bundle_from_frame(
                model_spec=model_spec,
                tasks_by_head=dict(tasks_by_head),
                fit_frame=fold_bundle_fit_frame,
                feature_columns=fold_feature_columns,
                sample_weighting=training_policy.sample_weighting,
            )
            if training_policy.sample_weighting.mode != "none":
                fold_sample_weighting.append(
                    {
                        "fold_index": fold_number,
                        "by_head": _sample_weighting_provenance_from_bundle(
                            fold_bundle
                        ),
                    }
                )
            transformed_holdout_frame_source = (
                fold_relational_runtime.transformed_stage_frame
                if fold_relational_runtime is not None
                else fold_runtime.transformed_stage_frame
            )
            transformed_holdout_frame = transformed_holdout_frame_source.loc[
                fold_holdout_frame.index
            ].copy()
            if fold_relational_runtime is not None:
                fold_audit_frame = transformed_holdout_frame.copy()
                fold_audit_frame["prediction_role"] = "train_oof"
                fold_audit_frame["fold_index"] = pd.Series(
                    [fold_number] * len(fold_audit_frame),
                    index=fold_audit_frame.index,
                    dtype="Int64",
                )
                (
                    fold_relational_state_fingerprint,
                    fold_fit_population_label,
                ) = _relational_audit_metadata(fold_relational_runtime)
                fold_audit_frame["relational_state_fingerprint"] = (
                    fold_relational_state_fingerprint
                )
                fold_audit_frame["relational_fit_population_label"] = (
                    fold_fit_population_label
                )
                relational_audit_frames.append(fold_audit_frame)
                relational_sidecar_frames.extend(
                    _annotate_relational_sidecar_frames(
                        fold_relational_runtime,
                        allowed_pool_addresses=set(
                            fold_holdout_frame["pool_address"].astype(str).tolist()
                        ),
                        fixed_prediction_role="train_oof",
                        fold_index=fold_number,
                    )
                )
            fold_outputs = predict_heads(
                bundle=fold_bundle,
                tasks_by_head=dict(tasks_by_head),
                stage_frame=transformed_holdout_frame,
                feature_columns=fold_feature_columns,
            )
            fold_frames.append(
                _prediction_rows(
                    transformed_holdout_frame,
                    output_heads=output_heads,
                    prediction_outputs=fold_outputs,
                    prediction_role="train_oof",
                    fold_index=fold_number,
                )
            )

    heldout_safe_runtime = fit_and_apply_preprocessing_state(
        stage_frame,
        fit_frame=fit_frame,
        feature_columns=feature_columns,
        contract=preprocessing_contract,
        fit_population_label="full_train_heldout_safe",
        producer_code_fingerprint=producer_code_fingerprint,
    )
    heldout_safe_relational_runtime: PreparedRelationalRuntimeState | None = None
    heldout_feature_columns = list(feature_columns)
    if relational_specs:
        heldout_safe_relational_runtime = fit_and_apply_relational_runtime_features(
            heldout_safe_runtime.transformed_stage_frame,
            fit_frame=heldout_safe_runtime.transformed_fit_frame,
            feature_columns=feature_columns,
            transform_specs=relational_specs,
            fit_population_label="full_train_heldout_safe",
            producer_code_fingerprint=producer_code_fingerprint,
            tasks_by_head=tasks_by_head,
        )
        heldout_feature_columns = list(
            heldout_safe_relational_runtime.stage_feature_columns
        )
    heldout_runtime_stage_frame = (
        heldout_safe_relational_runtime.transformed_stage_frame
        if heldout_safe_relational_runtime is not None
        else heldout_safe_runtime.transformed_stage_frame
    )
    non_train = heldout_runtime_stage_frame.loc[
        heldout_runtime_stage_frame["split"] != "train"
    ].copy()
    produced_splits = stable_split_order(
        non_train["split"].astype(str).unique(),
        declared_split_order=declared_split_order,
    )
    split_prediction_roles = {
        "train": "train_oof",
        **{
            str(split_name): _prediction_role_for_split(
                str(split_name), training_mode="oof_kfold"
            )
            for split_name in produced_splits
        },
    }
    heldout_safe_preprocessing_state = heldout_safe_prediction_provenance(
        heldout_safe_runtime.fitted_state,
        preprocessing_state_fingerprint=(
            heldout_safe_runtime.preprocessing_state_fingerprint
        ),
        produced_splits=produced_splits,
        declared_split_order=declared_split_order,
    )
    heldout_safe_relational_state: dict[str, object] | None = None
    unified_prediction_relational_provenance: dict[str, object] = {}
    unified_relational_state_fingerprint: str | None = None
    if heldout_safe_relational_runtime is not None:
        if heldout_safe_relational_runtime.relational_state_fingerprint is None:
            raise TrainingExecutionError(
                "heldout-safe relational runtime did not return a fingerprint"
            )
        heldout_safe_relational_state = heldout_safe_relational_provenance(
            heldout_safe_relational_runtime.fitted_states,
            relational_state_fingerprint=(
                heldout_safe_relational_runtime.relational_state_fingerprint
            ),
            produced_splits=produced_splits,
            declared_split_order=declared_split_order,
        )
        unified_prediction_relational_provenance = oof_unified_relational_provenance(
            partition_safety_by_split=partition_safety_by_split(split_prediction_roles),
            oof_fold_relational_states=fold_relational_states,
            heldout_safe_relational_state=heldout_safe_relational_state,
        )
        unified_relational_state_fingerprint = oof_unified_relational_state_fingerprint(
            transform_specs=relational_specs,
            oof_fold_relational_states=fold_relational_states,
            heldout_safe_relational_state=heldout_safe_relational_state,
            producer_code_fingerprint=producer_code_fingerprint,
        )
    unified_prediction_provenance = oof_unified_prediction_provenance(
        partition_safety_by_split=partition_safety_by_split(split_prediction_roles),
        oof_fold_preprocessing_states=fold_preprocessing_states,
        heldout_safe_preprocessing_state=heldout_safe_preprocessing_state,
    )
    unified_preprocessing_state_fingerprint = (
        oof_unified_preprocessing_state_fingerprint(
            contract=preprocessing_contract,
            feature_columns=feature_columns,
            oof_fold_preprocessing_states=fold_preprocessing_states,
            heldout_safe_preprocessing_state=heldout_safe_preprocessing_state,
            producer_code_fingerprint=producer_code_fingerprint,
        )
    )
    training_provenance = {
        "mode": "oof_kfold",
        "fit_row_count": int(len(fit_frame)),
        "train_row_count": int(len(train_frame)),
        "n_splits": training_policy.n_splits,
        "group_key": training_policy.group_key,
        "final_refit_enabled": bool(training_policy.final_refit),
        "heldout_prediction_splits": produced_splits,
        "prediction_roles_by_split": split_prediction_roles,
    }
    if degraded_oof_folds:
        training_provenance["degraded_oof_folds"] = degraded_oof_folds
    if preprocessing_only:
        return StageTrainingArtifacts(
            model_bundle={},
            prediction_frame=pd.DataFrame(),
            partition_row_counts={},
            partition_file_names={},
            split_prediction_roles={},
            training_provenance=training_provenance,
            preprocessing_state_fingerprint=(
                heldout_safe_runtime.preprocessing_state_fingerprint
            ),
            prediction_preprocessing_state_fingerprint=(
                unified_preprocessing_state_fingerprint
            ),
            model_preprocessing_provenance=dict(heldout_safe_runtime.fitted_state),
            prediction_preprocessing_provenance=unified_prediction_provenance,
            prediction_preprocessing_provenance_kind="oof_unified_v1",
            oof_fold_preprocessing_states=tuple(fold_preprocessing_states),
            heldout_safe_preprocessing_state=heldout_safe_preprocessing_state,
            relational_state_fingerprint=(
                heldout_safe_relational_runtime.relational_state_fingerprint
                if heldout_safe_relational_runtime is not None
                else None
            ),
            prediction_relational_state_fingerprint=unified_relational_state_fingerprint,
            model_relational_provenance=(
                model_relational_provenance(
                    heldout_safe_relational_runtime.fitted_states
                )
                if heldout_safe_relational_runtime is not None
                else {}
            ),
            prediction_relational_provenance=unified_prediction_relational_provenance,
            prediction_relational_provenance_kind=(
                "oof_unified_v1"
                if heldout_safe_relational_runtime is not None
                else None
            ),
            oof_fold_relational_states=tuple(fold_relational_states),
            heldout_safe_relational_state=heldout_safe_relational_state,
            relational_audit_frame=None,
            relational_sidecar_frames=tuple(relational_sidecar_frames),
        )

    heldout_bundle = fit_model_bundle_from_frame(
        model_spec=model_spec,
        tasks_by_head=dict(tasks_by_head),
        fit_frame=(
            heldout_safe_relational_runtime.transformed_fit_frame
            if heldout_safe_relational_runtime is not None
            and heldout_safe_relational_runtime.transformed_fit_frame is not None
            else heldout_safe_runtime.transformed_fit_frame
        ),
        feature_columns=heldout_feature_columns,
        sample_weighting=training_policy.sample_weighting,
    )
    if training_policy.sample_weighting.mode != "none":
        training_provenance["sample_weighting"] = {
            "declaration": _sample_weighting_declaration(training_policy),
            "folds": fold_sample_weighting,
            "heldout_safe_by_head": _sample_weighting_provenance_from_bundle(
                heldout_bundle
            ),
        }
    heldout_frames: list[pd.DataFrame] = []
    if not non_train.empty:
        if heldout_safe_relational_runtime is not None:
            heldout_audit_frame = non_train.copy()
            heldout_audit_frame["prediction_role"] = heldout_audit_frame["split"].map(
                lambda split_name: _prediction_role_for_split(
                    str(split_name), training_mode="oof_kfold"
                )
            )
            heldout_audit_frame["fold_index"] = pd.Series(
                [pd.NA] * len(heldout_audit_frame),
                index=heldout_audit_frame.index,
                dtype="Int64",
            )
            (
                heldout_relational_state_fingerprint,
                heldout_fit_population_label,
            ) = _relational_audit_metadata(heldout_safe_relational_runtime)
            heldout_audit_frame["relational_state_fingerprint"] = (
                heldout_relational_state_fingerprint
            )
            heldout_audit_frame["relational_fit_population_label"] = (
                heldout_fit_population_label
            )
            relational_audit_frames.append(heldout_audit_frame)
            relational_sidecar_frames.extend(
                _annotate_relational_sidecar_frames(
                    heldout_safe_relational_runtime,
                    allowed_pool_addresses=set(
                        non_train["pool_address"].astype(str).tolist()
                    ),
                    training_mode="oof_kfold",
                )
            )
        heldout_outputs = predict_heads(
            bundle=heldout_bundle,
            tasks_by_head=dict(tasks_by_head),
            stage_frame=non_train,
            feature_columns=heldout_feature_columns,
        )
        heldout_frame = _prediction_rows(
            non_train,
            output_heads=output_heads,
            prediction_outputs=heldout_outputs,
            prediction_role="heldout",
            fold_index=None,
        )
        heldout_frame["prediction_role"] = heldout_frame["split"].map(
            lambda split_name: _prediction_role_for_split(
                str(split_name), training_mode="oof_kfold"
            )
        )
        heldout_frames.append(heldout_frame)

    prediction_frame = pd.concat([*fold_frames, *heldout_frames], ignore_index=True)
    prediction_frame = prediction_frame.sort_values(
        ["split", "pool_address", "head_id"],
        ascending=[True, True, True],
        kind="mergesort",
    ).reset_index(drop=True)
    relational_audit_frame = (
        pd.concat(relational_audit_frames, ignore_index=True, sort=False)
        .sort_values(
            ["split", "pool_address"],
            ascending=[True, True],
            kind="mergesort",
        )
        .reset_index(drop=True)
        if relational_audit_frames
        else None
    )
    model_bundle: dict[str, Any] = {}
    if training_policy.final_refit:
        model_bundle = dict(heldout_bundle)
        model_bundle["preprocessing_state"] = dict(heldout_safe_runtime.fitted_state)
        model_bundle["preprocessing_state_fingerprint"] = (
            heldout_safe_runtime.preprocessing_state_fingerprint
        )
        if heldout_safe_relational_runtime is not None:
            model_bundle["relational_runtime_states"] = list(
                fitted_relational_states_payload(
                    heldout_safe_relational_runtime.fitted_states
                )
            )
            model_bundle["relational_state_fingerprint"] = (
                heldout_safe_relational_runtime.relational_state_fingerprint
            )

    return StageTrainingArtifacts(
        model_bundle=model_bundle,
        prediction_frame=prediction_frame,
        partition_row_counts={},
        partition_file_names={},
        split_prediction_roles={},
        training_provenance=training_provenance,
        preprocessing_state_fingerprint=(
            heldout_safe_runtime.preprocessing_state_fingerprint
        ),
        prediction_preprocessing_state_fingerprint=(
            unified_preprocessing_state_fingerprint
        ),
        model_preprocessing_provenance=dict(heldout_safe_runtime.fitted_state),
        prediction_preprocessing_provenance=unified_prediction_provenance,
        prediction_preprocessing_provenance_kind="oof_unified_v1",
        oof_fold_preprocessing_states=tuple(fold_preprocessing_states),
        heldout_safe_preprocessing_state=heldout_safe_preprocessing_state,
        relational_state_fingerprint=(
            heldout_safe_relational_runtime.relational_state_fingerprint
            if heldout_safe_relational_runtime is not None
            else None
        ),
        prediction_relational_state_fingerprint=unified_relational_state_fingerprint,
        model_relational_provenance=(
            model_relational_provenance(heldout_safe_relational_runtime.fitted_states)
            if heldout_safe_relational_runtime is not None
            else {}
        ),
        prediction_relational_provenance=unified_prediction_relational_provenance,
        prediction_relational_provenance_kind=(
            "oof_unified_v1" if heldout_safe_relational_runtime is not None else None
        ),
        oof_fold_relational_states=tuple(fold_relational_states),
        heldout_safe_relational_state=heldout_safe_relational_state,
        relational_audit_frame=relational_audit_frame,
        relational_sidecar_frames=tuple(relational_sidecar_frames),
    )


def _partition_outputs(
    prediction_frame: pd.DataFrame,
) -> tuple[dict[str, int], dict[str, str], dict[str, str]]:
    """Return stable partition row counts and file names."""

    partition_row_counts: dict[str, int] = {}
    partition_file_names: dict[str, str] = {}
    split_prediction_roles: dict[str, str] = {}
    for prediction_role, role_frame in prediction_frame.groupby(
        "prediction_role", sort=True
    ):
        partition_row_counts[str(prediction_role)] = int(len(role_frame))
        partition_file_names[str(prediction_role)] = f"{prediction_role}.parquet"
    for split_name, split_frame in prediction_frame.groupby("split", sort=True):
        unique_roles = sorted(split_frame["prediction_role"].astype(str).unique())
        if len(unique_roles) == 1:
            split_prediction_roles[str(split_name)] = unique_roles[0]
    return partition_row_counts, partition_file_names, split_prediction_roles


def execute_training_policy(
    *,
    model_spec: ModelSpec,
    tasks_by_head: Mapping[str, TaskSpec],
    stage_frame: pd.DataFrame,
    feature_columns: list[str],
    output_heads: Sequence[PredictionHeadSpec],
    training_policy: TrainingPolicySpec,
    preprocessing_contract: Mapping[str, object],
    producer_code_fingerprint: str,
    relational_runtime_features: Sequence[RelationalRuntimeFeatureSpec] | None = None,
    declared_split_order: Sequence[str] | None = None,
    prepared_full_fit_runtime: PreparedPreprocessingState | None = None,
    prepared_full_fit_relational_runtime: PreparedRelationalRuntimeState | None = None,
    reusable_model_bundle: Mapping[str, Any] | None = None,
    preprocessing_only: bool = False,
) -> StageTrainingArtifacts:
    """Execute the declared training policy and return provenance-rich outputs."""

    try:
        if training_policy.mode == "full_fit":
            stage_training_artifacts = _full_fit_predictions(
                model_spec=model_spec,
                tasks_by_head=tasks_by_head,
                stage_frame=stage_frame,
                feature_columns=feature_columns,
                output_heads=output_heads,
                training_policy=training_policy,
                preprocessing_contract=preprocessing_contract,
                relational_runtime_features=relational_runtime_features,
                producer_code_fingerprint=producer_code_fingerprint,
                declared_split_order=declared_split_order,
                prepared_full_fit_runtime=prepared_full_fit_runtime,
                prepared_full_fit_relational_runtime=(
                    prepared_full_fit_relational_runtime
                ),
                reusable_model_bundle=reusable_model_bundle,
                preprocessing_only=preprocessing_only,
            )
        elif training_policy.mode == "oof_kfold":
            stage_training_artifacts = _oof_predictions(
                model_spec=model_spec,
                tasks_by_head=tasks_by_head,
                stage_frame=stage_frame,
                feature_columns=feature_columns,
                output_heads=output_heads,
                training_policy=training_policy,
                preprocessing_contract=preprocessing_contract,
                relational_runtime_features=relational_runtime_features,
                producer_code_fingerprint=producer_code_fingerprint,
                declared_split_order=declared_split_order,
                preprocessing_only=preprocessing_only,
            )
        else:  # pragma: no cover - the spec union constrains the mode.
            raise TrainingExecutionError(
                f"unsupported training mode '{training_policy.mode}'"
            )
    except (
        ModelExecutionError,
        PreprocessingContractError,
        RelationalRuntimeError,
    ) as exc:
        raise TrainingExecutionError(str(exc)) from exc

    if preprocessing_only:
        return stage_training_artifacts

    calibration_provenance: dict[str, object] | None = None
    prediction_frame = stage_training_artifacts.prediction_frame
    if model_spec.calibration is not None:
        try:
            calibration_result = apply_calibration(
                prediction_frame,
                calibration_spec=model_spec.calibration,
                tasks_by_head=tasks_by_head,
                stage_frame=stage_frame,
                training_mode=training_policy.mode,
            )
        except CalibrationError as exc:
            raise TrainingExecutionError(str(exc)) from exc
        prediction_frame = calibration_result.prediction_frame
        calibration_provenance = calibration_result.provenance

    conformal_provenance: dict[str, object] | None = None
    if model_spec.conformal is not None:
        try:
            conformal_result = apply_conformal(
                prediction_frame,
                conformal_spec=model_spec.conformal,
                tasks_by_head=tasks_by_head,
                stage_frame=stage_frame,
                training_mode=training_policy.mode,
            )
        except ConformalError as exc:
            raise TrainingExecutionError(str(exc)) from exc
        prediction_frame = conformal_result.prediction_frame
        conformal_provenance = conformal_result.provenance

    partition_row_counts, partition_file_names, split_prediction_roles = (
        _partition_outputs(prediction_frame)
    )
    return StageTrainingArtifacts(
        model_bundle=stage_training_artifacts.model_bundle,
        prediction_frame=prediction_frame,
        partition_row_counts=partition_row_counts,
        partition_file_names=partition_file_names,
        split_prediction_roles=split_prediction_roles,
        training_provenance=stage_training_artifacts.training_provenance,
        preprocessing_state_fingerprint=(
            stage_training_artifacts.preprocessing_state_fingerprint
        ),
        prediction_preprocessing_state_fingerprint=(
            stage_training_artifacts.prediction_preprocessing_state_fingerprint
        ),
        model_preprocessing_provenance=(
            stage_training_artifacts.model_preprocessing_provenance
        ),
        prediction_preprocessing_provenance=(
            stage_training_artifacts.prediction_preprocessing_provenance
        ),
        prediction_preprocessing_provenance_kind=(
            stage_training_artifacts.prediction_preprocessing_provenance_kind
        ),
        oof_fold_preprocessing_states=(
            stage_training_artifacts.oof_fold_preprocessing_states
        ),
        heldout_safe_preprocessing_state=(
            stage_training_artifacts.heldout_safe_preprocessing_state
        ),
        calibration_provenance=calibration_provenance,
        conformal_provenance=conformal_provenance,
        prepared_preprocessing_state=(
            stage_training_artifacts.prepared_preprocessing_state
        ),
        relational_state_fingerprint=(
            stage_training_artifacts.relational_state_fingerprint
        ),
        prediction_relational_state_fingerprint=(
            stage_training_artifacts.prediction_relational_state_fingerprint
        ),
        model_relational_provenance=(
            stage_training_artifacts.model_relational_provenance
        ),
        prediction_relational_provenance=(
            stage_training_artifacts.prediction_relational_provenance
        ),
        prediction_relational_provenance_kind=(
            stage_training_artifacts.prediction_relational_provenance_kind
        ),
        oof_fold_relational_states=(
            stage_training_artifacts.oof_fold_relational_states
        ),
        heldout_safe_relational_state=(
            stage_training_artifacts.heldout_safe_relational_state
        ),
        prepared_relational_runtime_state=(
            stage_training_artifacts.prepared_relational_runtime_state
        ),
        relational_audit_frame=stage_training_artifacts.relational_audit_frame,
        relational_sidecar_frames=stage_training_artifacts.relational_sidecar_frames,
    )
