"""In-process decision funnel runner scaffold."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from helios.prediction.funnel.adapters import prediction_result_from_funnel_outcome
from helios.prediction.funnel.arbitration import (
    SpecialistModelOutput,
    TieBreakEvaluation,
    TieBreakEvaluator,
    active_tie_break_config,
    sidecar_provenance_for_outputs,
    tie_break_stage_result,
)
from helios.prediction.funnel.contracts import (
    AUDIT_ONLY_QUEUE_DISPOSITION,
    DecisionFunnelAdapterError,
    DecisionFunnelExecutionError,
    DecisionFunnelRetryableNoDecisionError,
    DecisionOutcome,
    ExitPolicyRef,
    FunnelContext,
    FunnelExecutionOutcome,
    RetryableNoDecision,
    StageResult,
    TerminalDecision,
    TRADING_CLAIMABLE_QUEUE_DISPOSITION,
)
from helios.prediction.funnel.manifest import (
    ACTIVE_STATUS,
    DIAGNOSTIC_STATUS,
    DecisionFunnelManifest,
    ExitPolicyConfig,
    ModelStageConfig,
    StageSetConfig,
    TieBreakConfig,
    is_retryable_terminal_no_buy_route,
    parse_decision_funnel_manifest,
)
from helios.prediction.funnel.models import (
    ModelStageArtifactLoader,
    ModelStageEvaluation,
    ModelStageEvaluator,
    build_model_stage_evaluators_from_manifest,
    validate_model_stage_evaluation,
)
from helios.prediction.funnel.rules import (
    RuleEvaluation,
    RuleEvaluator,
    missing_active_hard_gate_rule_ids,
    rule_stage_result,
)
from helios.prediction.funnel.sidecars import (
    ServedSidecarProvider,
    SidecarArtifactLoader,
    SidecarOutputValidationError,
    SidecarPackageValidationError,
    SidecarStageInputProvider,
    SidecarStageInputs,
    SidecarUnavailableError,
)


def _raise_invalid_active_hard_gate_topology(
    manifest: DecisionFunnelManifest,
    rule_evaluators: Mapping[str, RuleEvaluator],
) -> None:
    """Raise when active hard-gate topology cannot execute safely."""

    for stage_set in manifest.stage_sets:
        if stage_set.status == ACTIVE_STATUS and stage_set.kind == "hard_gate":
            if not stage_set.enabled_rules:
                raise DecisionFunnelExecutionError(
                    "Active hard-gate stage sets must declare enabled_rules; "
                    f"stage set {stage_set.stage_id!r} is empty."
                )

    missing_rule_ids = missing_active_hard_gate_rule_ids(
        manifest,
        rule_evaluators,
    )
    if missing_rule_ids:
        raise DecisionFunnelExecutionError(
            "Active hard-gate rules require registered evaluators; "
            f"missing {len(missing_rule_ids)} rule evaluator(s)."
        )


@dataclass(frozen=True)
class DecisionFunnelRunner:
    """Owns decision_funnel_v1 execution behind the PredictionEngine facade."""

    manifest: DecisionFunnelManifest
    model_evaluators: Mapping[str, ModelStageEvaluator] = field(default_factory=dict)
    rule_evaluators: Mapping[str, RuleEvaluator] = field(default_factory=dict)
    tie_break_evaluators: Mapping[str, TieBreakEvaluator] = field(default_factory=dict)
    sidecar_provider: SidecarStageInputProvider | None = None

    def __post_init__(self) -> None:
        """Validate construction-time executable topology invariants."""

        _raise_invalid_active_hard_gate_topology(
            self.manifest,
            self.rule_evaluators,
        )

    @property
    def runtime_version(self) -> str:
        """Return the manifest runtime version used for retry-state keys."""

        return self.manifest.runtime_version

    @classmethod
    def from_manifest_payload(
        cls,
        payload: object,
        *,
        model_evaluators: Mapping[str, ModelStageEvaluator] | None = None,
        model_artifact_loader: ModelStageArtifactLoader | None = None,
        rule_evaluators: Mapping[str, RuleEvaluator] | None = None,
        tie_break_evaluators: Mapping[str, TieBreakEvaluator] | None = None,
        package_loader: SidecarArtifactLoader | None = None,
        sidecar_provider: SidecarStageInputProvider | None = None,
    ) -> "DecisionFunnelRunner":
        """Create a runner from a verified decision funnel manifest payload."""

        manifest = parse_decision_funnel_manifest(payload)
        registered_rule_evaluators = (
            {} if rule_evaluators is None else dict(rule_evaluators)
        )
        _raise_invalid_active_hard_gate_topology(
            manifest,
            registered_rule_evaluators,
        )
        registered_model_evaluators: dict[str, ModelStageEvaluator] = {}
        if model_artifact_loader is not None:
            registered_model_evaluators.update(
                build_model_stage_evaluators_from_manifest(
                    manifest,
                    artifact_loader=model_artifact_loader,
                )
            )
        if model_evaluators is not None:
            registered_model_evaluators.update(model_evaluators)
        if sidecar_provider is None and package_loader is not None:
            sidecar_provider = ServedSidecarProvider.from_manifest(
                manifest,
                package_loader=package_loader,
            )
        return cls(
            manifest=manifest,
            model_evaluators=registered_model_evaluators,
            rule_evaluators=registered_rule_evaluators,
            tie_break_evaluators=(
                {} if tie_break_evaluators is None else dict(tie_break_evaluators)
            ),
            sidecar_provider=sidecar_provider,
        )

    def generate_frontier_prediction(
        self,
        pool_address: str,
        main_token_address: str,
        creation_time: datetime,
    ) -> dict[str, Any]:
        """Generate one storage-facing frontier result through the funnel.

        Only injected compatibility/diagnostic stage evaluators execute in this
        slice. Unsupported active stages remain retryable no-decisions instead
        of fabricating durable no-buy rows.
        """

        context = FunnelContext(
            pool_address=pool_address,
            main_token_address=main_token_address,
            pool_created_at=_unix_seconds_or_none(creation_time),
            prediction_time=int(datetime.now(tz=timezone.utc).timestamp()),
            entry_liquidity_usd=None,
            base_features={},
        )
        outcome = self.execute(context)
        return self.to_prediction_result(
            outcome,
            pool_address=pool_address,
            main_token_address=main_token_address,
        )

    def execute(self, context: FunnelContext) -> FunnelExecutionOutcome:
        """Execute the manifest-defined funnel for one pool context."""

        hard_gate_result = self._execute_hard_gate_stage_sets(context)
        if isinstance(hard_gate_result, TerminalDecision | RetryableNoDecision):
            return hard_gate_result

        stage_results = list(hard_gate_result)
        stage_results.extend(self._execute_diagnostic_models(context))
        active_models = self._active_models_in_priority_order()
        if not active_models:
            return self._no_active_buying_stage(context, stage_results)

        active_outputs = self._evaluate_active_specialist_models(
            context=context,
            active_models=active_models,
        )
        if isinstance(active_outputs, TerminalDecision | RetryableNoDecision):
            return active_outputs
        stage_results.extend(output.stage_result for output in active_outputs)

        return self._resolve_specialist_arbitration(
            context=context,
            outputs=active_outputs,
            stage_results=stage_results,
        )

    def to_prediction_result(
        self,
        outcome: FunnelExecutionOutcome,
        *,
        pool_address: str,
        main_token_address: str,
        feature_hash_t15: str | None = None,
    ) -> dict[str, Any]:
        """Serialize a terminal outcome or raise for retryable no-decision."""

        if isinstance(outcome, TerminalDecision):
            outcome = self.durable_terminal_decision(outcome)
        return prediction_result_from_funnel_outcome(
            outcome,
            pool_address=pool_address,
            main_token_address=main_token_address,
            feature_hash_t15=feature_hash_t15,
        )

    def durable_terminal_decision(self, decision: TerminalDecision) -> TerminalDecision:
        """Return a durable terminal decision after type-level validation."""

        self._validate_terminal_decision_route(decision)
        return self._with_route_specific_exit_policy(decision)

    def retryable_no_decision(self, no_decision: RetryableNoDecision) -> None:
        """Raise a typed retryable no-decision exception for worker retry state."""

        raise DecisionFunnelRetryableNoDecisionError(no_decision.message)

    def _validate_terminal_decision_route(self, decision: TerminalDecision) -> None:
        """Ensure terminal decisions cannot bypass manifest route constraints."""

        if decision.outcome == "no_buy" and is_retryable_terminal_no_buy_route(
            decision.route_id
        ):
            raise DecisionFunnelAdapterError(
                "Retryable infrastructure/topology route must not be serialized "
                f"as terminal no-buy: {decision.route_id!r}."
            )

        if decision.outcome == "buy":
            allowed_routes = set(self.manifest.terminal_mapping.buy_routes)
            mapping_name = "terminal_mapping.buy_routes"
        else:
            allowed_routes = set(self.manifest.terminal_mapping.no_buy_routes)
            mapping_name = "terminal_mapping.no_buy_routes"

        if decision.route_id not in allowed_routes:
            raise DecisionFunnelAdapterError(
                f"Terminal decision route {decision.route_id!r} is not declared "
                f"in {mapping_name} for outcome {decision.outcome!r}."
            )

    def _with_route_specific_exit_policy(
        self,
        decision: TerminalDecision,
    ) -> TerminalDecision:
        """Attach the active resolved exit policy for mapped terminal buy routes."""

        if decision.outcome == "no_buy":
            if decision.exit_policy is not None:
                raise DecisionFunnelAdapterError(
                    "Terminal no-buy decisions must not carry route-specific "
                    "exit policy metadata."
                )
            return decision

        manifest_policy = self._active_exit_policy_for_buy_route(decision.route_id)
        if manifest_policy is None:
            if decision.exit_policy is not None:
                raise DecisionFunnelAdapterError(
                    "Terminal buy decision carried exit policy metadata for "
                    f"unmapped route {decision.route_id!r}."
                )
            return decision

        resolved_policy = _exit_policy_ref_from_config(manifest_policy)
        if decision.exit_policy is None:
            return replace(decision, exit_policy=resolved_policy)
        if decision.exit_policy != resolved_policy:
            raise DecisionFunnelAdapterError(
                "Terminal buy decision exit policy metadata does not match the "
                f"active manifest policy for route {decision.route_id!r}."
            )
        return decision

    def _active_exit_policy_for_buy_route(
        self,
        route_id: str,
    ) -> ExitPolicyConfig | None:
        """Return the active resolved exit policy mapped to a terminal buy route."""

        for policy in self.manifest.exit_policies:
            if policy.status != ACTIVE_STATUS:
                continue
            if policy.source == "existing_runtime_default":
                continue
            if route_id in policy.buy_routes:
                return policy
        return None

    def _execute_hard_gate_stage_sets(
        self,
        context: FunnelContext,
    ) -> tuple[StageResult, ...] | TerminalDecision | RetryableNoDecision:
        """Execute manifest-enabled hard-gate rules before active model stages."""

        stage_results: list[StageResult] = []
        for stage_set in self.manifest.stage_sets:
            if stage_set.kind != "hard_gate":
                continue
            if stage_set.status in {"inactive", "pending"}:
                continue
            if stage_set.status == DIAGNOSTIC_STATUS:
                stage_results.extend(
                    self._execute_diagnostic_hard_gate_stage_set(context, stage_set)
                )
                continue

            result = self._execute_active_hard_gate_stage_set(
                context=context,
                stage_set=stage_set,
                stage_results=stage_results,
            )
            if isinstance(result, TerminalDecision | RetryableNoDecision):
                return result
            stage_results.extend(result)
        return tuple(stage_results)

    def _execute_active_hard_gate_stage_set(
        self,
        *,
        context: FunnelContext,
        stage_set: StageSetConfig,
        stage_results: Sequence[StageResult],
    ) -> tuple[StageResult, ...] | TerminalDecision | RetryableNoDecision:
        """Execute one active hard-gate stage set in enabled-rule order."""

        local_results: list[StageResult] = []
        for rule_id in stage_set.enabled_rules:
            evaluator = self.rule_evaluators.get(rule_id)
            if evaluator is None:
                return RetryableNoDecision(
                    reason="active_rule_evaluator_unavailable",
                    failure_code="ActiveRuleEvaluatorUnavailable",
                    message=(
                        "No evaluator is registered for active decision funnel "
                        f"rule {rule_id!r} in stage set {stage_set.stage_id!r}."
                    ),
                )

            evaluation = self._evaluate_rule(
                context=context,
                stage_set=stage_set,
                rule_id=rule_id,
                evaluator=evaluator,
            )
            trace_result = rule_stage_result(
                rule_id=rule_id,
                stage_set=stage_set,
                evaluation=evaluation,
            )
            local_results.append(trace_result)

            if evaluation.outcome == "error":
                return RetryableNoDecision(
                    reason=evaluation.reason,
                    failure_code=evaluation.failure_code or "RuleEvaluationError",
                    message=(
                        "Decision funnel rule "
                        f"{rule_id!r} could not produce a durable gate result: "
                        f"{evaluation.reason}."
                    ),
                )
            if evaluation.outcome == "pass":
                continue

            return self._terminal_no_buy_from_rule_reject(
                context=context,
                stage_set=stage_set,
                evaluation=evaluation,
                stage_results=(*stage_results, *local_results),
            )
        return tuple(local_results)

    def _execute_diagnostic_hard_gate_stage_set(
        self,
        context: FunnelContext,
        stage_set: StageSetConfig,
    ) -> tuple[StageResult, ...]:
        """Execute diagnostic hard-gate rules as trace-only observations."""

        stage_results: list[StageResult] = []
        for rule_id in stage_set.enabled_rules:
            evaluator = self.rule_evaluators.get(rule_id)
            if evaluator is None:
                stage_results.append(
                    StageResult(
                        stage_id=rule_id,
                        status=DIAGNOSTIC_STATUS,
                        outcome="diagnostic",
                        reason="diagnostic_rule_evaluator_unavailable",
                        score=None,
                        emitted={
                            "rule_id": rule_id,
                            "stage_set_id": stage_set.stage_id,
                        },
                    )
                )
                continue

            evaluation = self._evaluate_rule(
                context=context,
                stage_set=stage_set,
                rule_id=rule_id,
                evaluator=evaluator,
            )
            stage_results.append(
                rule_stage_result(
                    rule_id=rule_id,
                    stage_set=stage_set,
                    evaluation=evaluation,
                    diagnostic=True,
                )
            )
        return tuple(stage_results)

    @staticmethod
    def _evaluate_rule(
        *,
        context: FunnelContext,
        stage_set: StageSetConfig,
        rule_id: str,
        evaluator: RuleEvaluator,
    ) -> RuleEvaluation:
        """Evaluate one rule while preserving retryable failure semantics."""

        try:
            return evaluator.evaluate(context, stage_set, rule_id)
        except Exception as exc:
            return RuleEvaluation(
                outcome="error",
                reason="active_rule_evaluator_error",
                failure_code=type(exc).__name__,
                emitted={"error_type": type(exc).__name__},
            )

    def _terminal_no_buy_from_rule_reject(
        self,
        *,
        context: FunnelContext,
        stage_set: StageSetConfig,
        evaluation: RuleEvaluation,
        stage_results: Sequence[StageResult],
    ) -> TerminalDecision | RetryableNoDecision:
        """Map a rule reject to terminal no-buy only when manifest-declared."""

        route_id = evaluation.route_id or stage_set.terminal_reject_route
        if route_id is None:
            return RetryableNoDecision(
                reason="hard_gate_reject_route_unmapped",
                failure_code="HardGateRejectRouteUnmapped",
                message=(
                    "Hard-gate rule reject did not declare a terminal no-buy "
                    f"route for stage set {stage_set.stage_id!r}."
                ),
            )
        if route_id not in set(
            self.manifest.terminal_mapping.no_buy_routes
        ) or is_retryable_terminal_no_buy_route(route_id):
            return RetryableNoDecision(
                reason="hard_gate_reject_route_unmapped",
                failure_code="HardGateRejectRouteUnmapped",
                message=(
                    "Hard-gate rule reject route "
                    f"{route_id!r} is not declared as a durable terminal no-buy."
                ),
            )
        return self.durable_terminal_decision(
            TerminalDecision(
                outcome="no_buy",
                durability="durable_terminal",
                queue_disposition=AUDIT_ONLY_QUEUE_DISPOSITION,
                route_id=route_id,
                reason=evaluation.reason,
                funnel_version=self.runtime_version,
                buy_prediction_set=[0],
                buy_probability=None,
                entry_liquidity_usd=context.entry_liquidity_usd,
                stage_results=tuple(stage_results),
            )
        )

    def _execute_diagnostic_models(
        self, context: FunnelContext
    ) -> Sequence[StageResult]:
        """Execute diagnostic model evaluators as trace-only stages."""

        stage_results: list[StageResult] = []
        for model_stage in self.manifest.models:
            if model_stage.status != DIAGNOSTIC_STATUS:
                continue
            evaluator = self.model_evaluators.get(model_stage.model_id)
            if evaluator is None:
                stage_results.append(
                    StageResult(
                        stage_id=model_stage.model_id,
                        status=DIAGNOSTIC_STATUS,
                        outcome="diagnostic",
                        reason="diagnostic_evaluator_unavailable",
                        score=None,
                    )
                )
                continue
            try:
                evaluation = validate_model_stage_evaluation(
                    evaluator.evaluate(context, model_stage),
                    stage_id=model_stage.model_id,
                )
            except Exception as exc:
                stage_results.append(
                    StageResult(
                        stage_id=model_stage.model_id,
                        status=DIAGNOSTIC_STATUS,
                        outcome="error",
                        reason="diagnostic_evaluator_error",
                        score=None,
                        emitted={"error_type": type(exc).__name__},
                    )
                )
                continue

            emitted = dict(evaluation.emitted)
            emitted["diagnostic_outcome"] = evaluation.outcome
            stage_results.append(
                StageResult(
                    stage_id=model_stage.model_id,
                    status=DIAGNOSTIC_STATUS,
                    outcome="diagnostic",
                    reason=evaluation.reason,
                    score=evaluation.score,
                    emitted=emitted,
                )
            )
        return tuple(stage_results)

    def _active_models_in_priority_order(self) -> tuple[ModelStageConfig, ...]:
        """Return active model stages in manifest arbitration order when present."""

        active_by_id = {
            model.model_id: model
            for model in self.manifest.models
            if model.status == ACTIVE_STATUS
        }
        ordered: list[ModelStageConfig] = []
        if self.manifest.arbitration is not None:
            for model_id in self.manifest.arbitration.priority:
                model = active_by_id.pop(model_id, None)
                if model is not None:
                    ordered.append(model)
        for model in self.manifest.models:
            if model.model_id in active_by_id:
                ordered.append(active_by_id.pop(model.model_id))
        return tuple(ordered)

    def _evaluate_active_specialist_models(
        self,
        *,
        context: FunnelContext,
        active_models: Sequence[ModelStageConfig],
    ) -> tuple[SpecialistModelOutput, ...] | TerminalDecision | RetryableNoDecision:
        """Evaluate active specialists before making one arbitration decision."""

        outputs: list[SpecialistModelOutput] = []
        for model_stage in active_models:
            evaluator = self.model_evaluators.get(model_stage.model_id)
            if evaluator is None:
                return RetryableNoDecision(
                    reason="active_stage_evaluator_unavailable",
                    failure_code="ActiveStageEvaluatorUnavailable",
                    message=(
                        "No evaluator is registered for active decision funnel "
                        f"stage {model_stage.model_id!r}."
                    ),
                )

            sidecar_inputs = self._collect_stage_sidecar_inputs(
                context,
                model_stage,
            )
            if isinstance(sidecar_inputs, TerminalDecision | RetryableNoDecision):
                return sidecar_inputs

            evaluation = self._evaluate_active_model_stage(
                context=sidecar_inputs.context,
                model_stage=model_stage,
                evaluator=evaluator,
            )
            stage_result = self._stage_result_from_evaluation(model_stage, evaluation)

            if evaluation.outcome == "error":
                return RetryableNoDecision(
                    reason=evaluation.reason,
                    failure_code=evaluation.failure_code or "StageEvaluationError",
                    message=(
                        "Decision funnel stage "
                        f"{model_stage.model_id!r} could not produce a durable "
                        f"terminal decision: {evaluation.reason}."
                    ),
                )

            outputs.append(
                SpecialistModelOutput(
                    model_stage=model_stage,
                    evaluation=evaluation,
                    stage_result=stage_result,
                    sidecar_inputs=sidecar_inputs,
                )
            )
        return tuple(outputs)

    def _resolve_specialist_arbitration(
        self,
        *,
        context: FunnelContext,
        outputs: Sequence[SpecialistModelOutput],
        stage_results: Sequence[StageResult],
    ) -> FunnelExecutionOutcome:
        """Resolve active specialist outputs through manifest arbitration."""

        tie_break = self._active_tie_break_config()
        buy_outputs = tuple(
            output
            for output in outputs
            if output.evaluation.outcome == "buy" and output.buy_route is not None
        )
        if tie_break is not None and buy_outputs:
            return self._resolve_tie_break_arbitration(
                context=context,
                tie_break=tie_break,
                outputs=outputs,
                stage_results=stage_results,
            )

        selected_output = self._first_buy_output_by_priority(outputs)
        if selected_output is not None:
            return self._terminal_decision_from_evaluation(
                context=context,
                model_stage=selected_output.model_stage,
                evaluation=selected_output.evaluation,
                outcome="buy",
                route_id=selected_output.model_stage.buy_route,
                stage_results=stage_results,
                sidecar_inputs=selected_output.sidecar_inputs,
            )

        return self._terminal_no_buy_after_specialist_arbitration(
            context=context,
            outputs=outputs,
            stage_results=stage_results,
        )

    def _resolve_tie_break_arbitration(
        self,
        *,
        context: FunnelContext,
        tie_break: TieBreakConfig,
        outputs: Sequence[SpecialistModelOutput],
        stage_results: Sequence[StageResult],
    ) -> FunnelExecutionOutcome:
        """Resolve active buy candidates with an injected tie-break evaluator."""

        tie_break_id = tie_break.tie_break_id
        evaluator = self.tie_break_evaluators.get(tie_break_id)
        if evaluator is None:
            return RetryableNoDecision(
                reason="active_tie_break_evaluator_unavailable",
                failure_code="ActiveTieBreakEvaluatorUnavailable",
                message=(
                    "No evaluator is registered for active decision funnel "
                    f"tie-break {tie_break_id!r}."
                ),
            )
        try:
            evaluation = evaluator.evaluate(context, outputs, tie_break)
        except Exception as exc:
            return RetryableNoDecision(
                reason="active_tie_break_evaluator_error",
                failure_code=type(exc).__name__,
                message=(
                    "Active decision funnel tie-break "
                    f"{tie_break_id!r} failed: {type(exc).__name__}."
                ),
            )

        selected_output = self._selected_tie_break_output(
            evaluation=evaluation,
            outputs=outputs,
        )
        if selected_output is None:
            return RetryableNoDecision(
                reason="active_tie_break_route_invalid",
                failure_code="ActiveTieBreakRouteInvalid",
                message=(
                    "Active decision funnel tie-break selected invalid route "
                    f"{evaluation.selected_route_id!r}."
                ),
            )

        trace_result = tie_break_stage_result(
            tie_break=tie_break,
            evaluation=evaluation,
            outputs=outputs,
        )
        return self._terminal_buy_from_tie_break(
            context=context,
            selected_output=selected_output,
            evaluation=evaluation,
            stage_results=(*stage_results, trace_result),
        )

    def _terminal_buy_from_tie_break(
        self,
        *,
        context: FunnelContext,
        selected_output: SpecialistModelOutput,
        evaluation: TieBreakEvaluation,
        stage_results: Sequence[StageResult],
    ) -> TerminalDecision | RetryableNoDecision:
        """Build a terminal buy from a validated tie-break selection."""

        route_id = evaluation.selected_route_id
        if not route_id:
            return RetryableNoDecision(
                reason="active_tie_break_route_invalid",
                failure_code="ActiveTieBreakRouteInvalid",
                message="Active decision funnel tie-break selected an empty route.",
            )
        decision = TerminalDecision(
            outcome="buy",
            durability="durable_terminal",
            queue_disposition=TRADING_CLAIMABLE_QUEUE_DISPOSITION,
            route_id=route_id,
            reason=evaluation.reason,
            funnel_version=self.runtime_version,
            buy_prediction_set=[1],
            buy_probability=_first_present_decimal(
                selected_output.evaluation.buy_probability,
                selected_output.evaluation.score,
            ),
            entry_liquidity_usd=_first_present_decimal(
                selected_output.evaluation.entry_liquidity_usd,
                context.entry_liquidity_usd,
            ),
            stage_results=tuple(stage_results),
            sidecar_provenance=selected_output.sidecar_inputs.provenance,
        )
        return self.durable_terminal_decision(decision)

    def _terminal_no_buy_after_specialist_arbitration(
        self,
        *,
        context: FunnelContext,
        outputs: Sequence[SpecialistModelOutput],
        stage_results: Sequence[StageResult],
    ) -> FunnelExecutionOutcome:
        """Resolve no-buy/abstain specialist outputs after all active models run."""

        route_id = self._first_declared_no_buy_route(
            ("all_active_specialists_abstain", "all_specialists_abstain")
        )
        if route_id is not None:
            return self.durable_terminal_decision(
                TerminalDecision(
                    outcome="no_buy",
                    durability="durable_terminal",
                    queue_disposition=AUDIT_ONLY_QUEUE_DISPOSITION,
                    route_id=route_id,
                    reason="all_active_specialists_abstain",
                    funnel_version=self.runtime_version,
                    buy_prediction_set=[0],
                    buy_probability=None,
                    entry_liquidity_usd=context.entry_liquidity_usd,
                    stage_results=tuple(stage_results),
                    sidecar_provenance=sidecar_provenance_for_outputs(outputs),
                )
            )

        if len(outputs) == 1 and outputs[0].evaluation.outcome == "no_buy":
            output = outputs[0]
            return self._terminal_decision_from_evaluation(
                context=context,
                model_stage=output.model_stage,
                evaluation=output.evaluation,
                outcome="no_buy",
                route_id=output.model_stage.no_buy_route,
                stage_results=stage_results,
                sidecar_inputs=output.sidecar_inputs,
            )

        return RetryableNoDecision(
            reason="all_active_stages_abstained_unmapped",
            failure_code="AllActiveStagesAbstainedUnmapped",
            message=(
                "No active specialist produced a buy and the manifest does not "
                "declare an aggregate abstain terminal route."
            ),
        )

    def _active_tie_break_config(self) -> TieBreakConfig | None:
        """Return active routing tie-break config when manifest-enabled."""

        if self.manifest.arbitration is None:
            return None
        return active_tie_break_config(self.manifest.arbitration.tie_break)

    @staticmethod
    def _first_buy_output_by_priority(
        outputs: Sequence[SpecialistModelOutput],
    ) -> SpecialistModelOutput | None:
        """Return the first active specialist buy in manifest priority order."""

        for output in outputs:
            if output.evaluation.outcome == "buy":
                return output
        return None

    def _selected_tie_break_output(
        self,
        *,
        evaluation: TieBreakEvaluation,
        outputs: Sequence[SpecialistModelOutput],
    ) -> SpecialistModelOutput | None:
        """Return the active buy output selected by a tie-break evaluator."""

        if (
            not evaluation.selected_route_id
            or evaluation.selected_route_id
            not in set(self.manifest.terminal_mapping.buy_routes)
            or is_retryable_terminal_no_buy_route(evaluation.selected_route_id)
        ):
            return None
        for output in outputs:
            if output.evaluation.outcome != "buy":
                continue
            if output.model_stage.buy_route != evaluation.selected_route_id:
                continue
            if (
                evaluation.selected_model_id is not None
                and output.model_stage.model_id != evaluation.selected_model_id
            ):
                return None
            return output
        return None

    def _evaluate_active_model_stage(
        self,
        *,
        context: FunnelContext,
        model_stage: ModelStageConfig,
        evaluator: ModelStageEvaluator,
    ) -> ModelStageEvaluation:
        """Evaluate an active stage while preserving retryable failure semantics."""

        try:
            return validate_model_stage_evaluation(
                evaluator.evaluate(context, model_stage),
                stage_id=model_stage.model_id,
            )
        except Exception as exc:
            return ModelStageEvaluation(
                outcome="error",
                reason="active_stage_evaluator_error",
                failure_code=type(exc).__name__,
                emitted={"error_type": type(exc).__name__},
            )

    @staticmethod
    def _stage_result_from_evaluation(
        model_stage: ModelStageConfig,
        evaluation: ModelStageEvaluation,
    ) -> StageResult:
        """Convert an evaluator result into compact trace output."""

        return StageResult(
            stage_id=model_stage.model_id,
            status=model_stage.status,
            outcome=evaluation.outcome,
            reason=evaluation.reason,
            score=evaluation.score,
            emitted=evaluation.emitted,
        )

    def _terminal_decision_from_evaluation(
        self,
        *,
        context: FunnelContext,
        model_stage: ModelStageConfig,
        evaluation: ModelStageEvaluation,
        outcome: DecisionOutcome,
        route_id: str | None,
        stage_results: Sequence[StageResult],
        sidecar_inputs: SidecarStageInputs,
    ) -> TerminalDecision | RetryableNoDecision:
        """Build a validated terminal decision from an active evaluator result."""

        if route_id is None:
            return RetryableNoDecision(
                reason="active_stage_route_unavailable",
                failure_code="ActiveStageRouteUnavailable",
                message=(
                    "Active decision funnel stage "
                    f"{model_stage.model_id!r} did not declare a {outcome} route."
                ),
            )
        if outcome == "buy":
            decision = TerminalDecision(
                outcome="buy",
                durability="durable_terminal",
                queue_disposition=TRADING_CLAIMABLE_QUEUE_DISPOSITION,
                route_id=route_id,
                reason=evaluation.reason,
                funnel_version=self.runtime_version,
                buy_prediction_set=[1],
                buy_probability=_first_present_decimal(
                    evaluation.buy_probability,
                    evaluation.score,
                ),
                entry_liquidity_usd=_first_present_decimal(
                    evaluation.entry_liquidity_usd,
                    context.entry_liquidity_usd,
                ),
                stage_results=tuple(stage_results),
                sidecar_provenance=sidecar_inputs.provenance,
            )
        else:
            decision = TerminalDecision(
                outcome="no_buy",
                durability="durable_terminal",
                queue_disposition=AUDIT_ONLY_QUEUE_DISPOSITION,
                route_id=route_id,
                reason=evaluation.reason,
                funnel_version=self.runtime_version,
                buy_prediction_set=[0],
                buy_probability=_first_present_decimal(
                    evaluation.buy_probability,
                    evaluation.score,
                ),
                entry_liquidity_usd=_first_present_decimal(
                    evaluation.entry_liquidity_usd,
                    context.entry_liquidity_usd,
                ),
                stage_results=tuple(stage_results),
                sidecar_provenance=sidecar_inputs.provenance,
            )
        return self.durable_terminal_decision(decision)

    def _collect_stage_sidecar_inputs(
        self,
        context: FunnelContext,
        model_stage: ModelStageConfig,
    ) -> SidecarStageInputs | TerminalDecision | RetryableNoDecision:
        """Collect sidecar outputs before active model-stage evaluation."""

        if not any(item.startswith("sidecar.") for item in model_stage.consumes):
            return SidecarStageInputs(context=context)
        if self.sidecar_provider is None:
            return RetryableNoDecision(
                reason="sidecar_provider_unavailable",
                failure_code="SidecarProviderUnavailable",
                message=(
                    "Active decision funnel stage "
                    f"{model_stage.model_id!r} consumes sidecars but no provider "
                    "is registered."
                ),
            )
        try:
            return self.sidecar_provider.collect_for_stage(context, model_stage)
        except SidecarUnavailableError as exc:
            terminal = self._terminal_no_buy_from_durable_sidecar_unavailable(
                context=context,
                exc=exc,
            )
            if terminal is not None:
                return terminal
            return RetryableNoDecision(
                reason=exc.reason,
                failure_code=exc.failure_code,
                message=exc.message,
            )
        except (SidecarPackageValidationError, SidecarOutputValidationError) as exc:
            return RetryableNoDecision(
                reason="sidecar_validation_failed",
                failure_code=type(exc).__name__,
                message=str(exc),
            )

    def _terminal_no_buy_from_durable_sidecar_unavailable(
        self,
        *,
        context: FunnelContext,
        exc: SidecarUnavailableError,
    ) -> TerminalDecision | None:
        """Map explicitly durable sidecar-domain unavailability to terminal no-buy."""

        if not exc.durable_terminal:
            return None
        route_id = self._first_declared_no_buy_route(
            (
                exc.terminal_reason or "",
                "required_sidecar_domain_unavailable",
                "sidecar_domain_unavailable",
            )
        )
        if route_id is None:
            return None
        return self.durable_terminal_decision(
            TerminalDecision(
                outcome="no_buy",
                durability="durable_terminal",
                queue_disposition=AUDIT_ONLY_QUEUE_DISPOSITION,
                route_id=route_id,
                reason=exc.reason,
                funnel_version=self.runtime_version,
                buy_prediction_set=[0],
                buy_probability=None,
                entry_liquidity_usd=context.entry_liquidity_usd,
            )
        )

    def _no_active_buying_stage(
        self,
        context: FunnelContext,
        stage_results: Sequence[StageResult],
    ) -> FunnelExecutionOutcome:
        """Return an explicit no-active-stage no-buy or retry without a fake [0]."""

        route_id = self._first_declared_no_buy_route(
            ("no_active_buying_stage", "all_active_specialists_abstain")
        )
        if route_id is None:
            return RetryableNoDecision(
                reason="no_active_buying_stage_unmapped",
                failure_code="NoActiveBuyingStageUnmapped",
                message=(
                    "Decision funnel manifest has no active model stage and does "
                    "not declare an explicit no-active-stage terminal route."
                ),
            )
        return self.durable_terminal_decision(
            TerminalDecision(
                outcome="no_buy",
                durability="durable_terminal",
                queue_disposition=AUDIT_ONLY_QUEUE_DISPOSITION,
                route_id=route_id,
                reason="no_active_buying_stage",
                funnel_version=self.runtime_version,
                buy_prediction_set=[0],
                buy_probability=None,
                entry_liquidity_usd=context.entry_liquidity_usd,
                stage_results=tuple(stage_results),
            )
        )

    def _all_active_stages_abstained(
        self,
        context: FunnelContext,
        stage_results: Sequence[StageResult],
    ) -> FunnelExecutionOutcome:
        """Return explicit abstain no-buy only when the manifest declares it."""

        route_id = self._first_declared_no_buy_route(
            ("all_active_specialists_abstain", "all_specialists_abstain")
        )
        if route_id is None:
            return RetryableNoDecision(
                reason="all_active_stages_abstained_unmapped",
                failure_code="AllActiveStagesAbstainedUnmapped",
                message=(
                    "All active decision funnel stages abstained and the manifest "
                    "does not declare an abstain terminal route."
                ),
            )
        return self.durable_terminal_decision(
            TerminalDecision(
                outcome="no_buy",
                durability="durable_terminal",
                queue_disposition=AUDIT_ONLY_QUEUE_DISPOSITION,
                route_id=route_id,
                reason="all_active_specialists_abstain",
                funnel_version=self.runtime_version,
                buy_prediction_set=[0],
                buy_probability=None,
                entry_liquidity_usd=context.entry_liquidity_usd,
                stage_results=tuple(stage_results),
            )
        )

    def _first_declared_no_buy_route(self, route_ids: Sequence[str]) -> str | None:
        """Return the first route id declared as a terminal no-buy route."""

        declared_routes = set(self.manifest.terminal_mapping.no_buy_routes)
        for route_id in route_ids:
            if route_id in declared_routes:
                return route_id
        return None


def _unix_seconds_or_none(timestamp: datetime | None) -> int | None:
    """Convert a datetime to UTC Unix seconds for funnel context construction."""

    if timestamp is None:
        return None
    normalized = timestamp
    if normalized.tzinfo is None:
        normalized = normalized.replace(tzinfo=timezone.utc)
    return int(normalized.timestamp())


def _exit_policy_ref_from_config(policy: ExitPolicyConfig) -> ExitPolicyRef:
    """Project a manifest exit policy to storage-facing resolved metadata."""

    return ExitPolicyRef(
        policy_id=policy.policy_id,
        policy_version=policy.policy_version,
        target_multiple=policy.target_multiple,
        max_hold_seconds=policy.max_hold_seconds,
    )


def decimal_or_none(value: object) -> Decimal | None:
    """Parse an optional Decimal value for future runner inputs."""

    if value is None:
        return None
    return Decimal(str(value))


def _first_present_decimal(*values: Decimal | None) -> Decimal | None:
    """Return the first explicitly present Decimal, preserving zero values."""

    for value in values:
        if value is not None:
            return value
    return None
