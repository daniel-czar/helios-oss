"""Activation verification for the decision funnel runtime bundle."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final

from helios.prediction.funnel.contracts import DecisionFunnelExecutionError
from helios.prediction.funnel.manifest import (
    ACTIVE_STATUS,
    DIAGNOSTIC_STATUS,
    DecisionFunnelManifest,
    parse_decision_funnel_manifest,
)
from helios.prediction.funnel.models import build_model_stage_evaluators_from_manifest
from helios.prediction.funnel.rules import (
    RuleEvaluator,
    missing_active_hard_gate_rule_ids,
)
from helios.prediction.funnel.sidecars import ServedSidecarProvider


DecisionFunnelArtifactLoader = Callable[[str, str], object]

DECISION_FUNNEL_TOPOLOGY_COMPONENTS: Final[frozenset[str]] = frozenset(
    {
        "active_hard_gate_stage_sets",
        "active_hard_gate_rules",
        "active_specialist_models",
        "active_required_sidecars",
        "diagnostic_sidecars",
        "terminal_buy_routes",
        "terminal_no_buy_routes",
        "active_tie_breaks",
        "active_exit_policies",
        "loaded_model_artifacts",
        "loaded_sidecar_packages",
    }
)
_CHECKSUM_PATTERN: Final[re.Pattern[str]] = re.compile(r"\b[0-9a-fA-F]{64}\b")
_QUOTED_VALUE_PATTERN: Final[re.Pattern[str]] = re.compile(r"'[^']+'|\"[^\"]+\"")
_PATH_PATTERN: Final[re.Pattern[str]] = re.compile(r"(?<!\w)/(?:[^\s:;]+/)*[^\s:;]+")


@dataclass(frozen=True)
class DecisionFunnelTopologySummary:
    """Compact low-cardinality summary of the active decision funnel topology."""

    runtime_family: str
    runtime_version: str
    active_hard_gate_stage_sets: int
    active_hard_gate_rules: int
    active_specialist_models: int
    active_required_sidecars: int
    diagnostic_sidecars: int
    terminal_buy_routes: int
    terminal_no_buy_routes: int
    active_tie_breaks: int
    active_exit_policies: int
    loaded_model_artifacts: int
    loaded_sidecar_packages: int

    def metric_components(self) -> Mapping[str, int]:
        """Return closed-set metric component counts."""

        return {
            "active_hard_gate_stage_sets": self.active_hard_gate_stage_sets,
            "active_hard_gate_rules": self.active_hard_gate_rules,
            "active_specialist_models": self.active_specialist_models,
            "active_required_sidecars": self.active_required_sidecars,
            "diagnostic_sidecars": self.diagnostic_sidecars,
            "terminal_buy_routes": self.terminal_buy_routes,
            "terminal_no_buy_routes": self.terminal_no_buy_routes,
            "active_tie_breaks": self.active_tie_breaks,
            "active_exit_policies": self.active_exit_policies,
            "loaded_model_artifacts": self.loaded_model_artifacts,
            "loaded_sidecar_packages": self.loaded_sidecar_packages,
        }

    def compact_log_line(self) -> str:
        """Return a bounded startup/operator summary without topology ids."""

        counts = " ".join(
            f"{component}={count}"
            for component, count in self.metric_components().items()
        )
        return (
            f"runtime_family={self.runtime_family} "
            f"runtime_version={self.runtime_version} {counts}"
        )


@dataclass(frozen=True)
class DecisionFunnelActivationVerification:
    """Activation verification result for one decision_funnel_v1 bundle."""

    summary: DecisionFunnelTopologySummary | None
    issues: tuple[str, ...]

    @property
    def ok(self) -> bool:
        """Return whether activation verification completed without issues."""

        return not self.issues


def verify_decision_funnel_activation(
    manifest_payload: object,
    *,
    artifact_loader: DecisionFunnelArtifactLoader,
    rule_evaluators: Mapping[str, RuleEvaluator] | None = None,
) -> DecisionFunnelActivationVerification:
    """Verify that an active decision funnel topology can be activated.

    The same manifest parser, sidecar validator, and model-stage artifact
    validator used by runtime startup are used here. Pending/inactive topology
    entries remain placeholders and are not loaded.
    """

    try:
        manifest = parse_decision_funnel_manifest(manifest_payload)
    except Exception as exc:
        return DecisionFunnelActivationVerification(
            summary=None,
            issues=(_compact_issue("manifest", exc),),
        )

    topology_issues = _activation_topology_issues(
        manifest,
        rule_evaluators={} if rule_evaluators is None else rule_evaluators,
    )
    if topology_issues:
        return DecisionFunnelActivationVerification(
            summary=_summary_for_manifest(
                manifest,
                loaded_model_artifacts=0,
                loaded_sidecar_packages=0,
            ),
            issues=topology_issues,
        )

    loaded_sidecar_packages = 0
    loaded_model_artifacts = 0
    issues: list[str] = []

    try:
        sidecar_provider = ServedSidecarProvider.from_manifest(
            manifest,
            package_loader=artifact_loader,
        )
        loaded_sidecar_packages = len(sidecar_provider.packages_by_sidecar_id)
    except DecisionFunnelExecutionError as exc:
        issues.append(_compact_issue("sidecar package", exc))
    except Exception as exc:
        issues.append(_compact_issue("sidecar package", exc))

    try:
        model_evaluators = build_model_stage_evaluators_from_manifest(
            manifest,
            artifact_loader=artifact_loader,
        )
        loaded_model_artifacts = len(model_evaluators)
    except DecisionFunnelExecutionError as exc:
        issues.append(_compact_issue("model artifact", exc))
    except Exception as exc:
        issues.append(_compact_issue("model artifact", exc))

    return DecisionFunnelActivationVerification(
        summary=_summary_for_manifest(
            manifest,
            loaded_model_artifacts=loaded_model_artifacts,
            loaded_sidecar_packages=loaded_sidecar_packages,
        ),
        issues=tuple(issues),
    )


def _summary_for_manifest(
    manifest: DecisionFunnelManifest,
    *,
    loaded_model_artifacts: int,
    loaded_sidecar_packages: int,
) -> DecisionFunnelTopologySummary:
    """Build a compact topology summary from a parsed manifest."""

    active_hard_gate_stage_sets = tuple(
        stage_set
        for stage_set in manifest.stage_sets
        if stage_set.status == ACTIVE_STATUS and stage_set.kind == "hard_gate"
    )
    active_required_sidecars = tuple(
        sidecar
        for sidecar in manifest.sidecars
        if sidecar.status == ACTIVE_STATUS and sidecar.required_for
    )
    active_tie_breaks = 0
    if (
        manifest.arbitration is not None
        and manifest.arbitration.tie_break is not None
        and manifest.arbitration.tie_break.status == ACTIVE_STATUS
    ):
        active_tie_breaks = 1
    return DecisionFunnelTopologySummary(
        runtime_family=manifest.runtime_family,
        runtime_version=manifest.runtime_version,
        active_hard_gate_stage_sets=len(active_hard_gate_stage_sets),
        active_hard_gate_rules=sum(
            len(stage_set.enabled_rules) for stage_set in active_hard_gate_stage_sets
        ),
        active_specialist_models=sum(
            1 for model in manifest.models if model.status == ACTIVE_STATUS
        ),
        active_required_sidecars=len(active_required_sidecars),
        diagnostic_sidecars=sum(
            1 for sidecar in manifest.sidecars if sidecar.status == DIAGNOSTIC_STATUS
        ),
        terminal_buy_routes=len(manifest.terminal_mapping.buy_routes),
        terminal_no_buy_routes=len(manifest.terminal_mapping.no_buy_routes),
        active_tie_breaks=active_tie_breaks,
        active_exit_policies=sum(
            1 for policy in manifest.exit_policies if policy.status == ACTIVE_STATUS
        ),
        loaded_model_artifacts=loaded_model_artifacts,
        loaded_sidecar_packages=loaded_sidecar_packages,
    )


def _activation_topology_issues(
    manifest: DecisionFunnelManifest,
    *,
    rule_evaluators: Mapping[str, RuleEvaluator],
) -> tuple[str, ...]:
    """Return activation-only topology issues not owned by schema parsing."""

    issues: list[str] = []
    for index, stage_set in enumerate(manifest.stage_sets):
        if stage_set.status != ACTIVE_STATUS:
            continue
        if stage_set.kind != "hard_gate":
            issues.append(
                "Active stage_sets entries must be hard_gate stage sets; "
                f"entry {index} has kind {stage_set.kind!r}."
            )
        elif not stage_set.enabled_rules:
            issues.append(
                f"Active hard-gate stage set entry {index} must declare enabled_rules."
            )

    missing_rule_ids = missing_active_hard_gate_rule_ids(manifest, rule_evaluators)
    if missing_rule_ids:
        issues.append(
            "Active hard-gate rules require registered evaluators; "
            f"missing {len(missing_rule_ids)} rule evaluator(s)."
        )

    active_models = tuple(
        model for model in manifest.models if model.status == ACTIVE_STATUS
    )
    if active_models and manifest.arbitration is None:
        issues.append("Active specialist models require an arbitration declaration.")
    elif (
        active_models
        and manifest.arbitration is not None
        and manifest.arbitration.status != ACTIVE_STATUS
    ):
        issues.append("Active specialist models require active arbitration.")

    active_model_ids = {model.model_id for model in active_models}
    if active_model_ids and manifest.arbitration is not None:
        prioritized = set(manifest.arbitration.priority)
        missing = active_model_ids.difference(prioritized)
        if missing:
            issues.append(
                "Active arbitration priority must include every active specialist "
                f"model; missing {len(missing)} active model(s)."
            )

    return tuple(issues)


def _compact_issue(scope: str, exc: Exception) -> str:
    """Return a concise issue string without checksums or raw trace payloads."""

    message = str(exc) or exc.__class__.__name__
    message = _CHECKSUM_PATTERN.sub("<checksum>", message)
    message = _PATH_PATTERN.sub("<path>", message)
    message = _QUOTED_VALUE_PATTERN.sub("<id>", message)
    return f"{scope}: {message}"
