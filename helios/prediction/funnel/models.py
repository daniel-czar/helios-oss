"""Model-stage artifact and evaluator contracts for the decision funnel runner."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from typing import Literal, Protocol, TypeAlias, cast

from helios.prediction.funnel.contracts import (
    DecisionFunnelExecutionError,
    FunnelContext,
)
from helios.prediction.funnel.manifest import (
    ACTIVE_STATUS,
    DIAGNOSTIC_STATUS,
    DecisionFunnelManifest,
    ModelStageConfig,
)


ModelStageOutcome = Literal["buy", "no_buy", "abstain", "diagnostic", "error"]
ModelStageArtifactLoader: TypeAlias = Callable[[str, str], object]

VALID_MODEL_STAGE_OUTCOMES: frozenset[str] = frozenset(
    {"buy", "no_buy", "abstain", "diagnostic", "error"}
)
VALID_MODEL_ARTIFACT_KINDS: frozenset[str] = frozenset(
    {
        "decision_funnel_model_stage",
        "decision_funnel_model_package",
    }
)
SUPPORTED_EVALUATOR_KINDS: frozenset[str] = frozenset(
    {
        "fixture_static",
        "fixture_pool_map",
    }
)
MAX_MODEL_EMITTED_FIELDS = 16
MAX_MODEL_EMITTED_STRING_LENGTH = 256


class ModelStageArtifactValidationError(DecisionFunnelExecutionError):
    """Raised when a model-stage artifact violates the serving contract."""


class ModelStageEvaluationValidationError(DecisionFunnelExecutionError):
    """Raised when a model-stage evaluator emits an invalid result."""


@dataclass(frozen=True)
class ModelStageEvaluation:
    """Typed result emitted by one model or compatibility stage evaluator."""

    outcome: ModelStageOutcome
    reason: str
    score: Decimal | None = None
    emitted: Mapping[str, object] = field(default_factory=dict)
    buy_probability: Decimal | None = None
    entry_liquidity_usd: Decimal | None = None
    failure_code: str | None = None


class ModelStageEvaluator(Protocol):
    """Callable evaluator for one manifest-declared model stage."""

    def evaluate(
        self,
        context: FunnelContext,
        stage: ModelStageConfig,
    ) -> ModelStageEvaluation:
        """Evaluate one manifest-declared model stage."""


@dataclass(frozen=True)
class ServedModelStageArtifact:
    """Validated production model-stage artifact metadata."""

    model_id: str
    artifact_kind: str
    validation_status: str
    consumes: tuple[str, ...]
    output_fields: tuple[str, ...]
    buy_route: str | None
    no_buy_route: str | None
    evaluator_kind: str | None
    threshold_refs: tuple[str, ...]
    calibration_refs: tuple[str, ...]
    raw_manifest: Mapping[str, object]


@dataclass(frozen=True)
class FixtureCompatibilityStageEvaluator:
    """Fixture evaluator that maps legacy singleton prediction sets to outcomes."""

    evaluations_by_pool: Mapping[str, ModelStageEvaluation]
    default_evaluation: ModelStageEvaluation | None = None

    @classmethod
    def from_prediction_sets(
        cls,
        prediction_sets_by_pool: Mapping[str, Sequence[int]],
        *,
        buy_probability_by_pool: Mapping[str, object] | None = None,
        entry_liquidity_usd_by_pool: Mapping[str, object] | None = None,
    ) -> "FixtureCompatibilityStageEvaluator":
        """Build fixture evaluations from current `[1]` / `[0]` signals."""

        probabilities = buy_probability_by_pool or {}
        liquidities = entry_liquidity_usd_by_pool or {}
        evaluations: dict[str, ModelStageEvaluation] = {}
        for pool_address, prediction_set in prediction_sets_by_pool.items():
            prediction_set_list = list(prediction_set)
            if prediction_set_list == [1]:
                evaluations[pool_address] = ModelStageEvaluation(
                    outcome="buy",
                    reason="fixture_compatibility_buy",
                    score=_decimal_or_none(probabilities.get(pool_address)),
                    buy_probability=_decimal_or_none(probabilities.get(pool_address)),
                    entry_liquidity_usd=_decimal_or_none(liquidities.get(pool_address)),
                    emitted={"buy_prediction_set": [1]},
                )
            elif prediction_set_list == [0]:
                evaluations[pool_address] = ModelStageEvaluation(
                    outcome="no_buy",
                    reason="fixture_compatibility_no_buy",
                    score=_decimal_or_none(probabilities.get(pool_address)),
                    buy_probability=_decimal_or_none(probabilities.get(pool_address)),
                    entry_liquidity_usd=_decimal_or_none(liquidities.get(pool_address)),
                    emitted={"buy_prediction_set": [0]},
                )
            else:
                evaluations[pool_address] = ModelStageEvaluation(
                    outcome="error",
                    reason="unsupported_fixture_prediction_set",
                    failure_code="UnsupportedFixturePredictionSet",
                    emitted={"buy_prediction_set": prediction_set_list},
                )
        return cls(evaluations_by_pool=evaluations)

    def evaluate(
        self,
        context: FunnelContext,
        stage: ModelStageConfig,
    ) -> ModelStageEvaluation:
        """Return the configured fixture evaluation for the pool."""

        evaluation = self.evaluations_by_pool.get(context.pool_address)
        if evaluation is not None:
            return evaluation
        if self.default_evaluation is not None:
            return self.default_evaluation
        return ModelStageEvaluation(
            outcome="error",
            reason="fixture_compatibility_pool_missing",
            failure_code="FixtureCompatibilityPoolMissing",
            emitted={"stage_id": stage.model_id},
        )


@dataclass(frozen=True)
class ArtifactBackedFixtureModelEvaluator:
    """Artifact-backed fixture evaluator used to prove the registration seam."""

    artifact: ServedModelStageArtifact
    evaluations_by_pool: Mapping[str, ModelStageEvaluation]
    default_evaluation: ModelStageEvaluation | None = None

    def evaluate(
        self,
        context: FunnelContext,
        stage: ModelStageConfig,
    ) -> ModelStageEvaluation:
        """Return a validated fixture evaluation for the pool."""

        if stage.model_id != self.artifact.model_id:
            return ModelStageEvaluation(
                outcome="error",
                reason="model_stage_artifact_mismatch",
                failure_code="ModelStageArtifactMismatch",
                emitted={
                    "expected_model_id": stage.model_id,
                    "artifact_model_id": self.artifact.model_id,
                },
            )
        evaluation = self.evaluations_by_pool.get(context.pool_address)
        if evaluation is not None:
            return evaluation
        if self.default_evaluation is not None:
            return self.default_evaluation
        return ModelStageEvaluation(
            outcome="error",
            reason="fixture_model_pool_missing",
            failure_code="FixtureModelPoolMissing",
            emitted={"model_id": stage.model_id},
        )


@dataclass(frozen=True)
class UnsupportedModelStageEvaluator:
    """Fail-closed evaluator for validated but unsupported active artifacts."""

    artifact: ServedModelStageArtifact

    def evaluate(
        self,
        _context: FunnelContext,
        stage: ModelStageConfig,
    ) -> ModelStageEvaluation:
        """Return a typed retryable error instead of fabricating a terminal row."""

        return ModelStageEvaluation(
            outcome="error",
            reason="unsupported_model_stage_artifact_shape",
            failure_code="UnsupportedModelStageArtifactShape",
            emitted={
                "model_id": stage.model_id,
                "artifact_kind": self.artifact.artifact_kind,
                "evaluator_kind": self.artifact.evaluator_kind,
            },
        )


def build_model_stage_evaluators_from_manifest(
    manifest: DecisionFunnelManifest,
    *,
    artifact_loader: ModelStageArtifactLoader,
    include_diagnostic: bool = True,
) -> dict[str, ModelStageEvaluator]:
    """Load active model artifacts and register supported evaluator shells.

    Active artifacts are startup-critical. Diagnostic artifacts are best-effort
    and trace-only unless promoted to active in the manifest.
    """

    evaluators: dict[str, ModelStageEvaluator] = {}
    for model_stage in manifest.models:
        if model_stage.status == ACTIVE_STATUS:
            evaluators[model_stage.model_id] = _load_evaluator_for_stage(
                model_stage,
                artifact_loader=artifact_loader,
                required=True,
            )
            continue
        if model_stage.status != DIAGNOSTIC_STATUS or not include_diagnostic:
            continue
        if not model_stage.artifact_name or not model_stage.artifact_version:
            continue
        evaluator = _load_optional_diagnostic_evaluator(
            model_stage,
            artifact_loader=artifact_loader,
        )
        if evaluator is not None:
            evaluators[model_stage.model_id] = evaluator
    return evaluators


def validate_model_stage_artifact(
    model_stage: ModelStageConfig,
    payload: object,
) -> ServedModelStageArtifact:
    """Validate a registry-backed model-stage artifact contract."""

    raw = _require_mapping(payload, field_name="model_stage_artifact")
    artifact_kind = _required_str(raw, "artifact_kind", "model_stage_artifact")
    if artifact_kind not in VALID_MODEL_ARTIFACT_KINDS:
        raise ModelStageArtifactValidationError(
            f"Model artifact for {model_stage.model_id!r} has unsupported "
            f"artifact_kind {artifact_kind!r}."
        )
    validation_status = _required_validation_status(raw)
    if validation_status != "passed":
        raise ModelStageArtifactValidationError(
            f"Model artifact for {model_stage.model_id!r} has validation status "
            f"{validation_status!r}; active model stages require 'passed'."
        )
    _validate_model_id_alignment(model_stage, raw)
    consumes = _artifact_consumes(raw)
    if consumes != tuple(model_stage.consumes):
        raise ModelStageArtifactValidationError(
            f"Model artifact for {model_stage.model_id!r} declares consumes "
            f"{consumes!r}, expected {tuple(model_stage.consumes)!r}."
        )
    output_fields = _parse_output_fields(raw.get("output_fields"))
    _validate_terminal_routes(model_stage, raw)
    threshold_refs = _parse_optional_artifact_refs(
        _first_present(
            raw,
            (
                "threshold_refs",
                "threshold_artifact_refs",
                "threshold_ref",
                "threshold_artifact_ref",
            ),
        ),
        field_name="threshold_refs",
    )
    calibration_refs = _parse_optional_artifact_refs(
        _first_present(
            raw,
            (
                "calibration_refs",
                "calibration_artifact_refs",
                "calibration_ref",
                "calibration_artifact_ref",
            ),
        ),
        field_name="calibration_refs",
    )
    return ServedModelStageArtifact(
        model_id=model_stage.model_id,
        artifact_kind=artifact_kind,
        validation_status=validation_status,
        consumes=consumes,
        output_fields=output_fields,
        buy_route=model_stage.buy_route,
        no_buy_route=model_stage.no_buy_route,
        evaluator_kind=_optional_str(
            raw.get("evaluator_kind")
            or raw.get("model_evaluator_kind")
            or raw.get("serving_shape")
        ),
        threshold_refs=threshold_refs,
        calibration_refs=calibration_refs,
        raw_manifest=raw,
    )


def model_stage_evaluator_from_artifact(
    artifact: ServedModelStageArtifact,
) -> ModelStageEvaluator:
    """Create the supported evaluator shell for one validated artifact."""

    if artifact.evaluator_kind not in SUPPORTED_EVALUATOR_KINDS:
        return UnsupportedModelStageEvaluator(artifact)
    evaluations = _parse_fixture_evaluations(
        artifact.raw_manifest.get("fixture_evaluations")
        or artifact.raw_manifest.get("fixture_outputs_by_pool")
        or artifact.raw_manifest.get("evaluations_by_pool"),
        field_name="fixture_evaluations",
        stage_id=artifact.model_id,
    )
    default_evaluation = _parse_optional_evaluation(
        artifact.raw_manifest.get("default_evaluation")
        or artifact.raw_manifest.get("fixture_default"),
        field_name="default_evaluation",
        stage_id=artifact.model_id,
    )
    if not evaluations and default_evaluation is None:
        raise ModelStageArtifactValidationError(
            f"Supported fixture artifact for {artifact.model_id!r} must declare "
            "fixture_evaluations or default_evaluation."
        )
    return ArtifactBackedFixtureModelEvaluator(
        artifact=artifact,
        evaluations_by_pool=evaluations,
        default_evaluation=default_evaluation,
    )


def validate_model_stage_evaluation(
    evaluation: ModelStageEvaluation,
    *,
    stage_id: str,
) -> ModelStageEvaluation:
    """Validate and compact one model evaluator output before arbitration."""

    outcome = evaluation.outcome
    if outcome not in VALID_MODEL_STAGE_OUTCOMES:
        raise ModelStageEvaluationValidationError(
            f"Model stage {stage_id!r} emitted invalid outcome {outcome!r}."
        )
    if not isinstance(evaluation.reason, str) or not evaluation.reason:
        raise ModelStageEvaluationValidationError(
            f"Model stage {stage_id!r} must emit a non-empty reason."
        )
    score = _finite_decimal_or_none(
        evaluation.score,
        field_name=f"{stage_id}.score",
    )
    buy_probability = _finite_decimal_or_none(
        evaluation.buy_probability,
        field_name=f"{stage_id}.buy_probability",
    )
    entry_liquidity_usd = _finite_decimal_or_none(
        evaluation.entry_liquidity_usd,
        field_name=f"{stage_id}.entry_liquidity_usd",
    )
    emitted = compact_model_emitted_fields(evaluation.emitted)
    return replace(
        evaluation,
        outcome=outcome,
        score=score,
        buy_probability=buy_probability,
        entry_liquidity_usd=entry_liquidity_usd,
        emitted=emitted,
    )


def compact_model_emitted_fields(emitted: Mapping[str, object]) -> dict[str, object]:
    """Return compact JSON-safe model emissions for inline trace."""

    compact: dict[str, object] = {}
    omitted_count = 0
    for index, (key, value) in enumerate(emitted.items()):
        if index >= MAX_MODEL_EMITTED_FIELDS:
            omitted_count += 1
            continue
        if not isinstance(key, str) or not key:
            omitted_count += 1
            continue
        compact_value = _compact_scalar(value)
        if compact_value is _OMITTED:
            omitted_count += 1
            continue
        compact[key] = compact_value
    if omitted_count:
        compact["_omitted_non_compact_field_count"] = omitted_count
    return compact


def _load_evaluator_for_stage(
    model_stage: ModelStageConfig,
    *,
    artifact_loader: ModelStageArtifactLoader,
    required: bool,
) -> ModelStageEvaluator:
    """Load and validate one model-stage artifact."""

    if not model_stage.artifact_name or not model_stage.artifact_version:
        raise ModelStageArtifactValidationError(
            f"Model stage {model_stage.model_id!r} requires artifact refs."
        )
    try:
        payload = artifact_loader(
            model_stage.artifact_name, model_stage.artifact_version
        )
    except Exception as exc:
        if not required:
            raise
        raise ModelStageArtifactValidationError(
            "Failed to load active model artifact "
            f"{model_stage.artifact_name!r} v{model_stage.artifact_version!r} "
            f"for {model_stage.model_id!r}."
        ) from exc
    artifact = validate_model_stage_artifact(model_stage, payload)
    return model_stage_evaluator_from_artifact(artifact)


def _load_optional_diagnostic_evaluator(
    model_stage: ModelStageConfig,
    *,
    artifact_loader: ModelStageArtifactLoader,
) -> ModelStageEvaluator | None:
    """Best-effort diagnostic artifact loading."""

    try:
        return _load_evaluator_for_stage(
            model_stage,
            artifact_loader=artifact_loader,
            required=False,
        )
    except Exception:
        return None


def _decimal_or_none(value: object) -> Decimal | None:
    """Parse optional fixture numeric values as Decimal."""

    if value is None:
        return None
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid decimal fixture value: {value!r}") from exc
    if not parsed.is_finite():
        raise ValueError(f"Invalid non-finite decimal fixture value: {value!r}")
    return parsed


def _parse_fixture_evaluations(
    payload: object,
    *,
    field_name: str,
    stage_id: str,
) -> dict[str, ModelStageEvaluation]:
    """Parse artifact-declared fixture evaluations keyed by pool address."""

    if payload is None:
        return {}
    raw = _require_mapping(payload, field_name=field_name)
    evaluations: dict[str, ModelStageEvaluation] = {}
    for pool_address, raw_evaluation in raw.items():
        if not isinstance(pool_address, str) or not pool_address:
            raise ModelStageArtifactValidationError(
                f"{field_name} keys must be non-empty pool-address strings."
            )
        evaluations[pool_address] = _parse_evaluation(
            raw_evaluation,
            field_name=f"{field_name}[{pool_address!r}]",
            stage_id=stage_id,
        )
    return evaluations


def _parse_optional_evaluation(
    payload: object,
    *,
    field_name: str,
    stage_id: str,
) -> ModelStageEvaluation | None:
    """Parse an optional artifact-declared default evaluation."""

    if payload is None:
        return None
    return _parse_evaluation(payload, field_name=field_name, stage_id=stage_id)


def _parse_evaluation(
    payload: object,
    *,
    field_name: str,
    stage_id: str,
) -> ModelStageEvaluation:
    """Parse one artifact-declared fixture evaluation."""

    raw = _require_mapping(payload, field_name=field_name)
    evaluation = ModelStageEvaluation(
        outcome=cast(
            ModelStageOutcome,
            _required_str(raw, "outcome", field_name),
        ),
        reason=_required_str(raw, "reason", field_name),
        score=_finite_decimal_or_none(
            raw.get("score"), field_name=f"{field_name}.score"
        ),
        emitted=_optional_mapping(
            raw.get("emitted"), field_name=f"{field_name}.emitted"
        ),
        buy_probability=_finite_decimal_or_none(
            raw.get("buy_probability"),
            field_name=f"{field_name}.buy_probability",
        ),
        entry_liquidity_usd=_finite_decimal_or_none(
            raw.get("entry_liquidity_usd"),
            field_name=f"{field_name}.entry_liquidity_usd",
        ),
        failure_code=_optional_str(raw.get("failure_code")),
    )
    return validate_model_stage_evaluation(evaluation, stage_id=stage_id)


def _required_validation_status(raw: Mapping[str, object]) -> str:
    """Return the package/model validation status field."""

    status = _first_present(
        raw,
        (
            "validation_status",
            "model_validation_status",
            "package_validation_status",
        ),
    )
    if not isinstance(status, str) or not status:
        raise ModelStageArtifactValidationError(
            "model_stage_artifact.validation_status is required."
        )
    return status


def _validate_model_id_alignment(
    model_stage: ModelStageConfig,
    raw: Mapping[str, object],
) -> None:
    """Require artifact model/stage ids to align with manifest topology."""

    model_id = _optional_str(raw.get("model_id"))
    stage_id = _optional_str(raw.get("stage_id"))
    declared_ids = tuple(item for item in (model_id, stage_id) if item is not None)
    if not declared_ids:
        raise ModelStageArtifactValidationError(
            f"Model artifact for {model_stage.model_id!r} must declare model_id "
            "or stage_id."
        )
    for declared_id in declared_ids:
        if declared_id != model_stage.model_id:
            raise ModelStageArtifactValidationError(
                f"Model artifact id {declared_id!r} does not match manifest "
                f"model id {model_stage.model_id!r}."
            )


def _artifact_consumes(raw: Mapping[str, object]) -> tuple[str, ...]:
    """Return normalized model artifact input expectations."""

    consumes = raw.get("consumes")
    if consumes is not None:
        return _string_tuple(consumes, "consumes")
    feature_inputs = _string_tuple(raw.get("feature_inputs"), "feature_inputs")
    sidecar_inputs = tuple(
        item if item.startswith("sidecar.") else f"sidecar.{item}"
        for item in _string_tuple(raw.get("sidecar_inputs"), "sidecar_inputs")
    )
    return (*feature_inputs, *sidecar_inputs)


def _parse_output_fields(payload: object) -> tuple[str, ...]:
    """Parse and validate declared evaluator output fields."""

    if isinstance(payload, Mapping):
        fields = tuple(str(key) for key in payload if isinstance(key, str) and key)
    else:
        fields = _string_tuple(payload, "output_fields")
    if not fields:
        raise ModelStageArtifactValidationError(
            "Model artifact must declare output_fields."
        )
    if "outcome" not in fields:
        raise ModelStageArtifactValidationError(
            "Model artifact output_fields must include 'outcome'."
        )
    if "score" not in fields and "buy_probability" not in fields:
        raise ModelStageArtifactValidationError(
            "Model artifact output_fields must include 'score' or " "'buy_probability'."
        )
    _reject_duplicates(fields, field_name="output_fields")
    return fields


def _validate_terminal_routes(
    model_stage: ModelStageConfig,
    raw: Mapping[str, object],
) -> None:
    """Validate artifact terminal routes against manifest routes."""

    routes = _require_mapping(raw.get("terminal_routes"), field_name="terminal_routes")
    artifact_buy_route = _optional_str(routes.get("buy"))
    artifact_no_buy_route = _optional_str(routes.get("no_buy"))
    if artifact_buy_route != model_stage.buy_route:
        raise ModelStageArtifactValidationError(
            f"Model artifact buy route {artifact_buy_route!r} does not match "
            f"manifest route {model_stage.buy_route!r}."
        )
    if artifact_no_buy_route != model_stage.no_buy_route:
        raise ModelStageArtifactValidationError(
            f"Model artifact no_buy route {artifact_no_buy_route!r} does not "
            f"match manifest route {model_stage.no_buy_route!r}."
        )


def _parse_optional_artifact_refs(
    payload: object,
    *,
    field_name: str,
) -> tuple[str, ...]:
    """Validate optional threshold/calibration artifact refs."""

    if payload is None:
        return ()
    if isinstance(payload, str):
        if not payload:
            raise ModelStageArtifactValidationError(
                f"{field_name} must not contain empty refs."
            )
        return (payload,)
    if isinstance(payload, Mapping):
        return (_parse_artifact_ref_mapping(payload, field_name=field_name),)
    refs: list[str] = []
    for index, item in enumerate(_required_sequence(payload, field_name)):
        item_name = f"{field_name}[{index}]"
        if isinstance(item, str):
            if not item:
                raise ModelStageArtifactValidationError(
                    f"{item_name} must be a non-empty string."
                )
            refs.append(item)
            continue
        if isinstance(item, Mapping):
            refs.append(_parse_artifact_ref_mapping(item, field_name=item_name))
            continue
        raise ModelStageArtifactValidationError(
            f"{item_name} must be a string or artifact-ref mapping."
        )
    return tuple(refs)


def _parse_artifact_ref_mapping(
    payload: Mapping[object, object],
    *,
    field_name: str,
) -> str:
    """Return a compact validated artifact ref string."""

    artifact_name = _optional_str(payload.get("artifact_name"))
    artifact_version = _optional_str(payload.get("artifact_version"))
    artifact_id = _optional_str(payload.get("artifact_id") or payload.get("id"))
    if artifact_name is not None and artifact_version is not None:
        return f"{artifact_name}:{artifact_version}"
    if artifact_id is not None:
        return artifact_id
    raise ModelStageArtifactValidationError(
        f"{field_name} must declare artifact_name/artifact_version or artifact_id."
    )


def _first_present(
    payload: Mapping[str, object],
    keys: Sequence[str],
) -> object:
    """Return the first present key value, preserving falsey invalid values."""

    for key in keys:
        if key in payload:
            return payload[key]
    return None


def _finite_decimal_or_none(value: object, *, field_name: str) -> Decimal | None:
    """Parse a finite optional Decimal while preserving explicit zero values."""

    if value is None:
        return None
    if isinstance(value, bool):
        raise ModelStageEvaluationValidationError(
            f"{field_name} must be numeric, not boolean."
        )
    if isinstance(value, Decimal):
        parsed = value
    elif isinstance(value, int | str):
        try:
            parsed = Decimal(str(value))
        except (InvalidOperation, ValueError) as exc:
            raise ModelStageEvaluationValidationError(
                f"{field_name} must be a finite decimal value."
            ) from exc
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ModelStageEvaluationValidationError(f"{field_name} must be finite.")
        parsed = Decimal(str(value))
    else:
        raise ModelStageEvaluationValidationError(
            f"{field_name} must be a finite decimal value."
        )
    if not parsed.is_finite():
        raise ModelStageEvaluationValidationError(f"{field_name} must be finite.")
    return parsed


def _require_mapping(payload: object, *, field_name: str) -> Mapping[str, object]:
    """Return a string-keyed mapping or raise a model artifact error."""

    if not isinstance(payload, Mapping):
        raise ModelStageArtifactValidationError(f"{field_name} must be a mapping.")
    normalized: dict[str, object] = {}
    for key, value in payload.items():
        if not isinstance(key, str):
            raise ModelStageArtifactValidationError(
                f"{field_name} keys must be strings."
            )
        normalized[key] = value
    return normalized


def _optional_mapping(payload: object, *, field_name: str) -> Mapping[str, object]:
    """Return an optional string-keyed mapping."""

    if payload is None:
        return {}
    return _require_mapping(payload, field_name=field_name)


def _required_sequence(payload: object, field_name: str) -> tuple[object, ...]:
    """Return a required sequence that is not a string or mapping."""

    if isinstance(payload, str | bytes) or isinstance(payload, Mapping):
        raise ModelStageArtifactValidationError(f"{field_name} must be a sequence.")
    if not isinstance(payload, Sequence):
        raise ModelStageArtifactValidationError(f"{field_name} must be a sequence.")
    return tuple(payload)


def _string_tuple(payload: object, field_name: str) -> tuple[str, ...]:
    """Parse a sequence of non-empty strings."""

    if payload is None:
        return ()
    values: list[str] = []
    for index, value in enumerate(_required_sequence(payload, field_name)):
        if not isinstance(value, str) or not value:
            raise ModelStageArtifactValidationError(
                f"{field_name}[{index}] must be a non-empty string."
            )
        values.append(value)
    _reject_duplicates(tuple(values), field_name=field_name)
    return tuple(values)


def _required_str(
    payload: Mapping[str, object],
    key: str,
    field_name: str,
) -> str:
    """Return one required non-empty string field."""

    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise ModelStageArtifactValidationError(f"{field_name}.{key} is required.")
    return value


def _optional_str(value: object) -> str | None:
    """Return an optional non-empty string."""

    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ModelStageArtifactValidationError("Optional string fields must be set.")
    return value


def _reject_duplicates(values: Sequence[str], *, field_name: str) -> None:
    """Reject duplicate string values."""

    seen: set[str] = set()
    duplicates: set[str] = set()
    for value in values:
        if value in seen:
            duplicates.add(value)
        seen.add(value)
    if duplicates:
        raise ModelStageArtifactValidationError(
            f"{field_name} contains duplicate values: {sorted(duplicates)}."
        )


class _Omitted:
    """Sentinel for values that must not enter compact model trace."""


_OMITTED = _Omitted()


def _compact_scalar(value: object) -> object:
    """Return a compact JSON-safe scalar or an omission sentinel."""

    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return _OMITTED
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            return _OMITTED
        return str(value)
    if isinstance(value, str):
        if len(value) > MAX_MODEL_EMITTED_STRING_LENGTH:
            return _OMITTED
        return value
    return _OMITTED
