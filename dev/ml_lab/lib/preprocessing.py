"""Preprocessing contract and runtime helpers for ML lab feature handling."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import pandas as pd

from dev.ml_lab.lib.fingerprints import (
    normalize_semantic_payload,
    sha256_hex,
    stable_json_dumps,
)
from dev.ml_lab.lib.specs.features import PreprocessingPolicySpec


class PreprocessingContractError(ValueError):
    """Raised when a preprocessing contract is invalid for Run 3b."""


@dataclass(frozen=True)
class ResolvedPreprocessingContract:
    """Resolved preprocessing contract for one materialized feature frame."""

    contract: dict[str, object]
    fit_on_train_only: bool


@dataclass(frozen=True)
class PreparedPreprocessingState:
    """Prepared single-state preprocessing results for one stage runtime."""

    transformed_stage_frame: pd.DataFrame
    transformed_fit_frame: pd.DataFrame
    fitted_state: dict[str, object]
    preprocessing_state_fingerprint: str


def resolved_preprocessing_contract(
    policy: PreprocessingPolicySpec,
) -> ResolvedPreprocessingContract:
    """Return the preprocessing contract implied by one feature policy."""

    applied_steps: list[str] = []
    deferred_steps: list[str] = []

    if policy.imputation == "zero":
        applied_steps.append("zero_imputation")
    elif policy.imputation == "median":
        if not policy.fit_on_train_only:
            raise PreprocessingContractError(
                "median imputation requires fit_on_train_only=true"
            )
        deferred_steps.append("median_imputation")

    if policy.normalize:
        if not policy.fit_on_train_only:
            raise PreprocessingContractError(
                "normalization requires fit_on_train_only=true"
            )
        deferred_steps.append("normalization")

    contract = {
        "normalize": policy.normalize,
        "imputation": policy.imputation,
        "fit_on_train_only": policy.fit_on_train_only,
        "applied_steps": applied_steps,
        "deferred_steps": deferred_steps,
        "requires_train_only_fit": bool(deferred_steps),
        "applied_at_materialization": bool(applied_steps),
    }
    return ResolvedPreprocessingContract(
        contract=contract,
        fit_on_train_only=policy.fit_on_train_only,
    )


def apply_materialization_safe_preprocessing(
    frame: pd.DataFrame,
    *,
    feature_columns: list[str],
    policy: PreprocessingPolicySpec,
) -> tuple[pd.DataFrame, ResolvedPreprocessingContract]:
    """Apply only Run 3b-safe preprocessing and record deferred train-only state."""

    transformed = frame.copy()
    for column_name in feature_columns:
        transformed[column_name] = pd.to_numeric(
            transformed[column_name],
            errors="coerce",
        ).astype("float64")
    resolved_contract = resolved_preprocessing_contract(policy)
    applied_steps = resolved_contract.contract.get("applied_steps", [])
    if not isinstance(applied_steps, list):
        raise PreprocessingContractError("applied_steps must resolve to a list")

    if "zero_imputation" in applied_steps:
        transformed.loc[:, feature_columns] = transformed.loc[
            :, feature_columns
        ].fillna(0)

    return transformed, resolved_contract


def deferred_preprocessing_steps(
    contract: Mapping[str, object],
) -> tuple[str, ...]:
    """Return the deferred train-fit-only preprocessing steps for one contract."""

    raw_steps = contract.get("deferred_steps", [])
    if not isinstance(raw_steps, list):
        raise PreprocessingContractError("deferred_steps must resolve to a list")
    if not all(isinstance(step, str) for step in raw_steps):
        raise PreprocessingContractError("deferred_steps must contain only strings")
    return tuple(raw_steps)


def preprocessing_contract_requires_train_only_fit(
    contract: Mapping[str, object],
) -> bool:
    """Return whether the resolved contract still needs train-fit-only runtime work."""

    explicit_value = contract.get("requires_train_only_fit")
    if isinstance(explicit_value, bool):
        return explicit_value
    return bool(deferred_preprocessing_steps(contract))


def train_fit_only_preprocessing_contract(
    contract: Mapping[str, object],
) -> dict[str, object]:
    """Return only the preprocessing semantics owned by the stage runtime."""

    deferred_steps = list(deferred_preprocessing_steps(contract))
    return {
        "normalize": bool(contract.get("normalize", False)),
        "imputation": "median" if contract.get("imputation") == "median" else "none",
        "fit_on_train_only": True,
        "deferred_steps": deferred_steps,
        "requires_train_only_fit": bool(deferred_steps),
    }


def stable_split_order(
    split_names: Sequence[str],
    *,
    declared_split_order: Sequence[str] | None = None,
) -> list[str]:
    """Return split names in stable declared order with lexical fallback."""

    unique_names = {str(split_name) for split_name in split_names}
    declared_index = {
        str(split_name): index
        for index, split_name in enumerate(declared_split_order or ())
    }
    default_index = len(declared_index)
    return sorted(
        unique_names,
        key=lambda split_name: (
            declared_index.get(split_name, default_index),
            split_name,
        ),
    )


def materialization_preprocessing_spec_payload(
    contract: Mapping[str, object],
) -> dict[str, object]:
    """Return the preprocessing payload that actually affects feature-frame materialization."""

    return {
        "normalize": False,
        "imputation": "zero" if contract.get("imputation") == "zero" else "none",
        "fit_on_train_only": True,
    }


def columns_with_missing_summary(
    frame: pd.DataFrame,
    *,
    feature_columns: Sequence[str],
) -> dict[str, int] | None:
    """Return a truthful per-column missingness summary for the emitted payload."""

    missing_columns = sorted(set(feature_columns) - set(frame.columns))
    if missing_columns:
        raise PreprocessingContractError(
            f"feature frame is missing declared feature columns: {missing_columns}"
        )

    missing_counts = {
        column_name: int(frame[column_name].isna().sum())
        for column_name in feature_columns
        if int(frame[column_name].isna().sum()) > 0
    }
    return missing_counts or None


def _require_feature_columns(
    frame: pd.DataFrame,
    *,
    feature_columns: Sequence[str],
) -> None:
    """Require a frame to expose the declared feature columns."""

    missing_columns = sorted(set(feature_columns) - set(frame.columns))
    if missing_columns:
        raise PreprocessingContractError(
            f"frame is missing declared feature columns: {missing_columns}"
        )


def _missing_counts(
    frame: pd.DataFrame,
    *,
    feature_columns: Sequence[str],
) -> dict[str, int]:
    """Return non-zero missing counts for one feature slice."""

    _require_feature_columns(frame, feature_columns=feature_columns)
    return {
        column_name: int(frame[column_name].isna().sum())
        for column_name in feature_columns
        if int(frame[column_name].isna().sum()) > 0
    }


def _fitted_state_fingerprint(
    *,
    contract: Mapping[str, object],
    feature_columns: Sequence[str],
    fit_population_label: str,
    imputation_values: Mapping[str, float],
    normalization_means: Mapping[str, float],
    normalization_stds: Mapping[str, float],
    zero_variance_columns: Sequence[str],
    producer_code_fingerprint: str,
) -> str:
    """Return the stage-local fingerprint for one single-state runtime."""

    payload = {
        "fit_population_label": fit_population_label,
        "ordered_feature_columns": list(feature_columns),
        "producer_code_fingerprint": producer_code_fingerprint,
        "resolved_train_fit_only_preprocessing_contract": normalize_semantic_payload(
            train_fit_only_preprocessing_contract(contract)
        ),
        "learned_statistics": {
            "imputation_values": dict(sorted(imputation_values.items())),
            "normalization_means": dict(sorted(normalization_means.items())),
            "normalization_stds": dict(sorted(normalization_stds.items())),
            "zero_variance_columns": sorted(zero_variance_columns),
        },
    }
    return sha256_hex(stable_json_dumps(payload))


def fit_and_apply_preprocessing_state(
    stage_frame: pd.DataFrame,
    *,
    fit_frame: pd.DataFrame,
    feature_columns: list[str],
    contract: Mapping[str, object],
    fit_population_label: str,
    producer_code_fingerprint: str,
) -> PreparedPreprocessingState:
    """Fit one single-state preprocessing context and apply it to the stage frame."""

    _require_feature_columns(stage_frame, feature_columns=feature_columns)
    _require_feature_columns(fit_frame, feature_columns=feature_columns)

    transformed_stage_frame = stage_frame.copy()
    transformed_fit_frame = fit_frame.copy()
    columns_missing_before = _missing_counts(
        transformed_fit_frame,
        feature_columns=feature_columns,
    )

    policy_summary = train_fit_only_preprocessing_contract(contract)
    imputation_values: dict[str, float] = {}
    normalization_means: dict[str, float] = {}
    normalization_stds: dict[str, float] = {}
    zero_variance_columns: list[str] = []
    steps_applied: list[str] = []

    if contract.get("imputation") == "median":
        for column_name in feature_columns:
            fit_values = pd.to_numeric(
                transformed_fit_frame[column_name],
                errors="coerce",
            )
            non_null_values = fit_values.dropna()
            if non_null_values.empty:
                raise PreprocessingContractError(
                    "median imputation cannot fit an all-null train column "
                    f"('{column_name}')"
                )
            median_value = float(non_null_values.median())
            imputation_values[column_name] = median_value
            transformed_fit_frame.loc[:, column_name] = fit_values.fillna(median_value)
            transformed_stage_frame.loc[:, column_name] = pd.to_numeric(
                transformed_stage_frame[column_name],
                errors="coerce",
            ).fillna(median_value)
        steps_applied.append("median_imputation")

    if bool(contract.get("normalize", False)):
        for column_name in feature_columns:
            fit_values = pd.to_numeric(
                transformed_fit_frame[column_name],
                errors="coerce",
            )
            if fit_values.isna().any():
                raise PreprocessingContractError(
                    "normalization requires missing values to be resolved before fit "
                    f"for column '{column_name}'"
                )
            mean_value = float(fit_values.mean())
            std_value = float(fit_values.std(ddof=0))
            normalization_means[column_name] = mean_value
            normalization_stds[column_name] = std_value
            if std_value == 0.0:
                zero_variance_columns.append(column_name)
                transformed_fit_frame.loc[:, column_name] = 0.0
                transformed_stage_frame.loc[:, column_name] = 0.0
                continue
            transformed_fit_frame.loc[:, column_name] = (
                fit_values - mean_value
            ) / std_value
            transformed_stage_frame.loc[:, column_name] = (
                pd.to_numeric(
                    transformed_stage_frame[column_name],
                    errors="coerce",
                )
                - mean_value
            ) / std_value
        steps_applied.append("normalization")

    columns_missing_after = _missing_counts(
        transformed_fit_frame,
        feature_columns=feature_columns,
    )
    fitted_state = {
        "steps_applied": steps_applied,
        "fit_population_label": fit_population_label,
        "fit_row_count": int(len(fit_frame)),
        "feature_columns": list(feature_columns),
        "policy_summary": policy_summary,
        "columns_missing_before": columns_missing_before,
        "columns_missing_after": columns_missing_after,
        "imputation_values": dict(sorted(imputation_values.items())),
        "normalization_means": dict(sorted(normalization_means.items())),
        "normalization_stds": dict(sorted(normalization_stds.items())),
        "zero_variance_columns": sorted(zero_variance_columns),
    }
    preprocessing_state_fingerprint = _fitted_state_fingerprint(
        contract=contract,
        feature_columns=feature_columns,
        fit_population_label=fit_population_label,
        imputation_values=imputation_values,
        normalization_means=normalization_means,
        normalization_stds=normalization_stds,
        zero_variance_columns=zero_variance_columns,
        producer_code_fingerprint=producer_code_fingerprint,
    )
    return PreparedPreprocessingState(
        transformed_stage_frame=transformed_stage_frame,
        transformed_fit_frame=transformed_fit_frame,
        fitted_state=fitted_state,
        preprocessing_state_fingerprint=preprocessing_state_fingerprint,
    )


def _string_list_from_state(
    fitted_state: Mapping[str, object],
    *,
    key: str,
) -> list[str]:
    """Return one persisted string-list field or raise on malformed state."""

    raw_value = fitted_state.get(key, [])
    if not isinstance(raw_value, list) or not all(
        isinstance(item, str) for item in raw_value
    ):
        raise PreprocessingContractError(
            f"persisted preprocessing state field '{key}' must be a list[str]"
        )
    return list(raw_value)


def _int_from_state(
    fitted_state: Mapping[str, object],
    *,
    key: str,
) -> int:
    """Return one persisted integer field or raise on malformed state."""

    raw_value = fitted_state.get(key)
    if not isinstance(raw_value, int):
        raise PreprocessingContractError(
            f"persisted preprocessing state field '{key}' must be an int"
        )
    return raw_value


def _int_mapping_from_state(
    fitted_state: Mapping[str, object],
    *,
    key: str,
) -> dict[str, int]:
    """Return one persisted integer mapping or raise on malformed state."""

    raw_value = fitted_state.get(key, {})
    if not isinstance(raw_value, dict):
        raise PreprocessingContractError(
            f"persisted preprocessing state field '{key}' must be a dict"
        )
    converted: dict[str, int] = {}
    for item_key, item_value in raw_value.items():
        if not isinstance(item_key, str) or not isinstance(item_value, int):
            raise PreprocessingContractError(
                f"persisted preprocessing state field '{key}' must use str->int items"
            )
        converted[item_key] = item_value
    return converted


def _float_mapping_from_state(
    fitted_state: Mapping[str, object],
    *,
    key: str,
) -> dict[str, float]:
    """Return one persisted numeric mapping or raise on malformed state."""

    raw_value = fitted_state.get(key, {})
    if not isinstance(raw_value, dict):
        raise PreprocessingContractError(
            f"persisted preprocessing state field '{key}' must be a dict"
        )
    converted: dict[str, float] = {}
    for item_key, item_value in raw_value.items():
        if not isinstance(item_key, str):
            raise PreprocessingContractError(
                f"persisted preprocessing state field '{key}' must use string keys"
            )
        try:
            converted[item_key] = float(item_value)
        except (TypeError, ValueError) as exc:
            raise PreprocessingContractError(
                f"persisted preprocessing state field '{key}' must use numeric values"
            ) from exc
    return converted


def apply_fitted_preprocessing_state(
    stage_frame: pd.DataFrame,
    *,
    fit_frame: pd.DataFrame,
    feature_columns: list[str],
    contract: Mapping[str, object],
    fitted_state: Mapping[str, object],
    preprocessing_state_fingerprint: str,
) -> PreparedPreprocessingState:
    """Apply one persisted single-state preprocessing payload to stage data."""

    _require_feature_columns(stage_frame, feature_columns=feature_columns)
    _require_feature_columns(fit_frame, feature_columns=feature_columns)

    persisted_feature_columns = _string_list_from_state(
        fitted_state,
        key="feature_columns",
    )
    if persisted_feature_columns != list(feature_columns):
        raise PreprocessingContractError(
            "persisted preprocessing state feature_columns do not match the current "
            "stage feature columns"
        )

    raw_policy_summary = fitted_state.get("policy_summary", {})
    if not isinstance(raw_policy_summary, dict):
        raise PreprocessingContractError(
            "persisted preprocessing state policy_summary must be a dict"
        )
    expected_policy_summary = train_fit_only_preprocessing_contract(contract)
    if raw_policy_summary != expected_policy_summary:
        raise PreprocessingContractError(
            "persisted preprocessing state policy_summary does not match the "
            "current preprocessing contract"
        )

    imputation_values = _float_mapping_from_state(
        fitted_state,
        key="imputation_values",
    )
    normalization_means = _float_mapping_from_state(
        fitted_state,
        key="normalization_means",
    )
    normalization_stds = _float_mapping_from_state(
        fitted_state,
        key="normalization_stds",
    )
    zero_variance_columns = _string_list_from_state(
        fitted_state,
        key="zero_variance_columns",
    )

    transformed_stage_frame = stage_frame.copy()
    transformed_fit_frame = fit_frame.copy()

    if expected_policy_summary["imputation"] == "median":
        missing_imputation_columns = sorted(
            set(feature_columns) - set(imputation_values.keys())
        )
        if missing_imputation_columns:
            raise PreprocessingContractError(
                "persisted preprocessing state is missing imputation values for "
                f"columns {missing_imputation_columns}"
            )
        for column_name in feature_columns:
            median_value = imputation_values[column_name]
            transformed_fit_frame.loc[:, column_name] = pd.to_numeric(
                transformed_fit_frame[column_name],
                errors="coerce",
            ).fillna(median_value)
            transformed_stage_frame.loc[:, column_name] = pd.to_numeric(
                transformed_stage_frame[column_name],
                errors="coerce",
            ).fillna(median_value)

    if bool(expected_policy_summary["normalize"]):
        missing_mean_columns = sorted(
            set(feature_columns) - set(normalization_means.keys())
        )
        missing_std_columns = sorted(
            set(feature_columns) - set(normalization_stds.keys())
        )
        if missing_mean_columns or missing_std_columns:
            raise PreprocessingContractError(
                "persisted preprocessing state is missing normalization params for "
                f"columns {sorted(set(missing_mean_columns + missing_std_columns))}"
            )
        zero_variance_column_set = set(zero_variance_columns)
        for column_name in feature_columns:
            fit_values = pd.to_numeric(
                transformed_fit_frame[column_name],
                errors="coerce",
            )
            stage_values = pd.to_numeric(
                transformed_stage_frame[column_name],
                errors="coerce",
            )
            if fit_values.isna().any() or stage_values.isna().any():
                raise PreprocessingContractError(
                    "persisted normalization state cannot be applied while missing "
                    f"values remain in column '{column_name}'"
                )
            mean_value = normalization_means[column_name]
            std_value = normalization_stds[column_name]
            if column_name in zero_variance_column_set:
                transformed_fit_frame.loc[:, column_name] = 0.0
                transformed_stage_frame.loc[:, column_name] = 0.0
                continue
            if std_value == 0.0:
                raise PreprocessingContractError(
                    "persisted normalization state declared std=0.0 without marking "
                    f"column '{column_name}' as zero-variance"
                )
            transformed_fit_frame.loc[:, column_name] = (
                fit_values - mean_value
            ) / std_value
            transformed_stage_frame.loc[:, column_name] = (
                stage_values - mean_value
            ) / std_value

    return PreparedPreprocessingState(
        transformed_stage_frame=transformed_stage_frame,
        transformed_fit_frame=transformed_fit_frame,
        fitted_state=dict(fitted_state),
        preprocessing_state_fingerprint=preprocessing_state_fingerprint,
    )


def single_state_prediction_provenance(
    fitted_state: Mapping[str, object],
    *,
    preprocessing_state_fingerprint: str,
    produced_splits: Sequence[str],
    declared_split_order: Sequence[str] | None = None,
) -> dict[str, object]:
    """Return prediction-artifact provenance for one held-out-safe single state."""

    provenance = dict(fitted_state)
    provenance["preprocessing_state_fingerprint"] = preprocessing_state_fingerprint
    provenance["produced_partition_kind"] = "heldout_safe"
    provenance["produced_splits"] = stable_split_order(
        produced_splits,
        declared_split_order=declared_split_order,
    )
    return provenance


def oof_fold_prediction_provenance(
    fitted_state: Mapping[str, object],
    *,
    fold_index: int,
    preprocessing_state_fingerprint: str,
) -> dict[str, object]:
    """Return one fold-local preprocessing provenance entry for a unified OOF artifact."""

    return {
        "fold_index": int(fold_index),
        "fit_population_label": str(fitted_state["fit_population_label"]),
        "produced_split": "train",
        "produced_partition_kind": "train_oof",
        "preprocessing_state_fingerprint": preprocessing_state_fingerprint,
        "fit_row_count": _int_from_state(fitted_state, key="fit_row_count"),
        "columns_missing_before": _int_mapping_from_state(
            fitted_state,
            key="columns_missing_before",
        ),
        "columns_missing_after": _int_mapping_from_state(
            fitted_state,
            key="columns_missing_after",
        ),
        "zero_variance_columns": _string_list_from_state(
            fitted_state,
            key="zero_variance_columns",
        ),
    }


def heldout_safe_prediction_provenance(
    fitted_state: Mapping[str, object],
    *,
    preprocessing_state_fingerprint: str,
    produced_splits: Sequence[str],
    declared_split_order: Sequence[str] | None = None,
) -> dict[str, object]:
    """Return the full-train held-out-safe provenance entry for unified OOF output."""

    return {
        "fit_population_label": str(fitted_state["fit_population_label"]),
        "produced_splits": stable_split_order(
            produced_splits,
            declared_split_order=declared_split_order,
        ),
        "produced_partition_kind": "heldout_safe",
        "preprocessing_state_fingerprint": preprocessing_state_fingerprint,
        "fit_row_count": _int_from_state(fitted_state, key="fit_row_count"),
        "columns_missing_before": _int_mapping_from_state(
            fitted_state,
            key="columns_missing_before",
        ),
        "columns_missing_after": _int_mapping_from_state(
            fitted_state,
            key="columns_missing_after",
        ),
        "zero_variance_columns": _string_list_from_state(
            fitted_state,
            key="zero_variance_columns",
        ),
    }


def oof_unified_prediction_provenance(
    *,
    partition_safety_by_split: Mapping[str, str],
    oof_fold_preprocessing_states: Sequence[Mapping[str, object]],
    heldout_safe_preprocessing_state: Mapping[str, object],
) -> dict[str, object]:
    """Return the unified provenance payload for an OOF prediction artifact."""

    return {
        "kind": "oof_unified_v1",
        "partition_safety_by_split": dict(sorted(partition_safety_by_split.items())),
        "oof_fold_preprocessing_states": [
            dict(state)
            for state in sorted(
                oof_fold_preprocessing_states,
                key=lambda state: _int_from_state(state, key="fold_index"),
            )
        ],
        "heldout_safe_preprocessing_state": dict(heldout_safe_preprocessing_state),
    }


def oof_unified_preprocessing_state_fingerprint(
    *,
    contract: Mapping[str, object],
    feature_columns: Sequence[str],
    oof_fold_preprocessing_states: Sequence[Mapping[str, object]],
    heldout_safe_preprocessing_state: Mapping[str, object],
    producer_code_fingerprint: str,
) -> str:
    """Return the artifact-level preprocessing fingerprint for one unified OOF artifact."""

    payload = {
        "kind": "oof_unified_v1",
        "ordered_feature_columns": list(feature_columns),
        "preprocessing_producer_code_fingerprint": producer_code_fingerprint,
        "resolved_train_fit_only_preprocessing_contract": normalize_semantic_payload(
            train_fit_only_preprocessing_contract(contract)
        ),
        "oof_fold_preprocessing_states": [
            normalize_semantic_payload(dict(state))
            for state in sorted(
                oof_fold_preprocessing_states,
                key=lambda state: _int_from_state(state, key="fold_index"),
            )
        ],
        "heldout_safe_preprocessing_state": normalize_semantic_payload(
            dict(heldout_safe_preprocessing_state)
        ),
    }
    return sha256_hex(stable_json_dumps(payload))


def scaffold_preprocessing_provenance(
    contract: Mapping[str, object],
    *,
    columns_with_missing: Mapping[str, int] | None,
) -> dict[str, object]:
    """Return the Run A preprocessing provenance scaffold for manifests."""

    requires_train_only_fit = preprocessing_contract_requires_train_only_fit(contract)
    return {
        "status": (
            "deferred_train_fit_unimplemented"
            if requires_train_only_fit
            else "not_required"
        ),
        "requires_train_only_fit": requires_train_only_fit,
        "deferred_steps": list(deferred_preprocessing_steps(contract)),
        "columns_with_missing": dict(columns_with_missing or {}),
    }


def partition_safety_by_split(
    split_prediction_roles: Mapping[str, str],
) -> dict[str, str]:
    """Return honest split-safety labels for the emitted prediction roles."""

    safety_by_split: dict[str, str] = {}
    for split_name, prediction_role in sorted(split_prediction_roles.items()):
        if prediction_role == "train_oof":
            safety_by_split[split_name] = "oof_safe"
        elif prediction_role.endswith("_heldout"):
            safety_by_split[split_name] = "heldout_safe"
        else:
            safety_by_split[split_name] = "in_sample_only"
    return safety_by_split
