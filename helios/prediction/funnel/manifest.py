"""Manifest parsing and validation for the decision funnel runtime."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, TypeAlias, cast

from helios.prediction.funnel.contracts import (
    DecisionFunnelManifestError,
    SidecarFailBehavior,
    StageStatus,
)
from helios.utils.frontier_runtime_contract import DECISION_FUNNEL_V1_RUNTIME_FAMILY


StageKind: TypeAlias = Literal["hard_gate", "model", "arbitration", "diagnostic"]
TieBreakStatus: TypeAlias = StageStatus

ACTIVE_STATUS: StageStatus = "active"
DIAGNOSTIC_STATUS: StageStatus = "diagnostic"
VALID_STAGE_KINDS: frozenset[str] = frozenset(
    {"hard_gate", "model", "arbitration", "diagnostic"}
)
REQUIRED_SIDECAR_FAIL_BEHAVIORS: frozenset[str] = frozenset(
    {"fail_closed", "retryable_no_decision"}
)
VALID_SIDECAR_FAIL_BEHAVIORS: frozenset[str] = frozenset(
    {"fail_closed", "retryable_no_decision", "optional_abstain", "diagnostic_only"}
)
RETRYABLE_TERMINAL_NO_BUY_ROUTE_IDS: frozenset[str] = frozenset(
    {
        "active_artifact_unavailable",
        "artifact_unavailable",
        "artifact_missing",
        "corrupt_artifact",
        "db_unavailable",
        "infrastructure_failure",
        "infrastructure_unavailable",
        "network_unavailable",
        "package_unavailable",
        "sidecar_package_unavailable",
        "topology_unavailable",
        "transient_sidecar_unavailable",
    }
)
RETRYABLE_TERMINAL_NO_BUY_ROUTE_FRAGMENTS: tuple[str, ...] = (
    "retryable",
    "infrastructure",
    "topology",
    "artifact_unavailable",
    "artifact_missing",
    "package_unavailable",
    "network_unavailable",
    "db_unavailable",
    "transient",
)


@dataclass(frozen=True)
class StageSetConfig:
    """Manifest configuration for a rule/stage set."""

    stage_id: str
    kind: StageKind
    status: StageStatus
    enabled_rules: tuple[str, ...] = field(default_factory=tuple)
    terminal_reject_route: str | None = None


@dataclass(frozen=True)
class SidecarConfig:
    """Manifest configuration for one served sidecar package."""

    sidecar_id: str
    status: StageStatus
    package_artifact_name: str | None
    package_artifact_version: str | None
    mode: str | None
    required_for: tuple[str, ...]
    fail_behavior: SidecarFailBehavior | None
    output_columns: tuple[str, ...]


@dataclass(frozen=True)
class ModelStageConfig:
    """Manifest configuration for one specialist model stage."""

    model_id: str
    status: StageStatus
    artifact_name: str | None
    artifact_version: str | None
    consumes: tuple[str, ...]
    buy_route: str | None
    no_buy_route: str | None


@dataclass(frozen=True)
class TieBreakConfig:
    """Manifest configuration for the optional routing tie-break."""

    tie_break_id: str
    status: TieBreakStatus


@dataclass(frozen=True)
class ArbitrationConfig:
    """Manifest configuration for specialist arbitration."""

    status: StageStatus
    priority: tuple[str, ...]
    tie_break: TieBreakConfig | None


@dataclass(frozen=True)
class TerminalRouteMapping:
    """Live terminal route ids mapped to storage-facing outcomes."""

    buy_routes: tuple[str, ...]
    no_buy_routes: tuple[str, ...]


@dataclass(frozen=True)
class ExitPolicyConfig:
    """Manifest configuration for a resolved or future exit policy."""

    policy_id: str
    status: StageStatus
    source: str | None
    policy_version: str | None
    target_multiple: Decimal | None
    max_hold_seconds: int | None
    buy_routes: tuple[str, ...]


@dataclass(frozen=True)
class DecisionFunnelManifest:
    """Typed decision_funnel_v1 manifest after validation."""

    runtime_family: Literal["decision_funnel_v1"]
    runtime_version: str
    stage_sets: tuple[StageSetConfig, ...]
    sidecars: tuple[SidecarConfig, ...]
    models: tuple[ModelStageConfig, ...]
    arbitration: ArbitrationConfig | None
    terminal_mapping: TerminalRouteMapping
    exit_policies: tuple[ExitPolicyConfig, ...]
    raw_manifest: Mapping[str, Any]


def validate_decision_funnel_manifest_identity(
    payload: object,
) -> Mapping[str, Any]:
    """Validate a decision funnel manifest and return the source mapping."""

    manifest = parse_decision_funnel_manifest(payload)
    return manifest.raw_manifest


def parse_decision_funnel_manifest(payload: object) -> DecisionFunnelManifest:
    """Parse and validate a decision_funnel_v1 manifest payload."""

    raw_manifest = _require_mapping(payload, field_name="root")
    runtime_family = raw_manifest.get("runtime_family")
    if runtime_family != DECISION_FUNNEL_V1_RUNTIME_FAMILY:
        raise DecisionFunnelManifestError(
            "Decision funnel manifest runtime_family must be "
            f"{DECISION_FUNNEL_V1_RUNTIME_FAMILY!r}, got {runtime_family!r}."
        )
    runtime_version = _required_non_empty_str(
        raw_manifest,
        "runtime_version",
        field_name="root",
    )
    stage_sets = tuple(
        _parse_stage_set(item, field_name=f"stage_sets[{index}]")
        for index, item in enumerate(
            _optional_mapping_sequence(raw_manifest.get("stage_sets"), "stage_sets")
        )
    )
    sidecars = tuple(
        _parse_sidecar(item, field_name=f"sidecars[{index}]")
        for index, item in enumerate(
            _optional_mapping_sequence(raw_manifest.get("sidecars"), "sidecars")
        )
    )
    models = tuple(
        _parse_model(item, field_name=f"models[{index}]")
        for index, item in enumerate(
            _optional_mapping_sequence(raw_manifest.get("models"), "models")
        )
    )
    arbitration = _parse_arbitration(raw_manifest.get("arbitration"))
    terminal_mapping = _parse_terminal_mapping(raw_manifest.get("terminal_mapping"))
    exit_policies = tuple(
        _parse_exit_policy(item, field_name=f"exit_policies[{index}]")
        for index, item in enumerate(
            _optional_mapping_sequence(
                raw_manifest.get("exit_policies"),
                "exit_policies",
            )
        )
    )

    manifest = DecisionFunnelManifest(
        runtime_family=DECISION_FUNNEL_V1_RUNTIME_FAMILY,
        runtime_version=runtime_version,
        stage_sets=stage_sets,
        sidecars=sidecars,
        models=models,
        arbitration=arbitration,
        terminal_mapping=terminal_mapping,
        exit_policies=exit_policies,
        raw_manifest=raw_manifest,
    )
    _validate_unique_ids(manifest)
    _validate_active_artifact_refs(manifest)
    _validate_required_sidecars(manifest)
    _validate_terminal_mapping(manifest)
    _validate_stage_set_terminal_routes(manifest)
    _validate_model_terminal_routes(manifest)
    _validate_arbitration(manifest)
    _validate_exit_policies(manifest)
    return manifest


def _parse_stage_set(payload: Mapping[str, Any], *, field_name: str) -> StageSetConfig:
    """Parse one stage-set manifest item."""

    return StageSetConfig(
        stage_id=_required_non_empty_str(payload, "id", field_name=field_name),
        kind=_parse_stage_kind(payload.get("kind"), field_name=field_name),
        status=_parse_stage_status(payload.get("status"), field_name=field_name),
        enabled_rules=_string_tuple(payload.get("enabled_rules"), field_name),
        terminal_reject_route=_parse_stage_set_terminal_reject_route(
            payload,
            field_name=field_name,
        ),
    )


def _parse_stage_set_terminal_reject_route(
    payload: Mapping[str, Any],
    *,
    field_name: str,
) -> str | None:
    """Parse the optional terminal no-buy route for hard-gate rejects."""

    direct_route = _optional_non_empty_str(payload.get("reject_route"))
    routes = payload.get("terminal_routes")
    if routes is None:
        return direct_route
    route_mapping = _require_mapping(
        routes,
        field_name=f"{field_name}.terminal_routes",
    )
    mapped_route = _optional_non_empty_str(
        route_mapping.get("reject") or route_mapping.get("no_buy")
    )
    if direct_route is not None and mapped_route is not None:
        if direct_route != mapped_route:
            raise DecisionFunnelManifestError(
                f"{field_name} declares conflicting hard-gate reject routes: "
                f"{direct_route!r} and {mapped_route!r}."
            )
    return direct_route or mapped_route


def _parse_sidecar(payload: Mapping[str, Any], *, field_name: str) -> SidecarConfig:
    """Parse one sidecar manifest item."""

    package_artifact_name = _optional_non_empty_str(
        payload.get("package_artifact_name") or payload.get("artifact_name")
    )
    package_artifact_version = _optional_non_empty_str(
        payload.get("package_artifact_version") or payload.get("artifact_version")
    )
    fail_behavior = _optional_sidecar_fail_behavior(
        payload.get("fail_behavior"),
        field_name=field_name,
    )
    return SidecarConfig(
        sidecar_id=_required_non_empty_str(payload, "id", field_name=field_name),
        status=_parse_stage_status(payload.get("status"), field_name=field_name),
        package_artifact_name=package_artifact_name,
        package_artifact_version=package_artifact_version,
        mode=_optional_non_empty_str(payload.get("mode")),
        required_for=_string_tuple(payload.get("required_for"), field_name),
        fail_behavior=fail_behavior,
        output_columns=_string_tuple(payload.get("output_columns"), field_name),
    )


def _parse_model(payload: Mapping[str, Any], *, field_name: str) -> ModelStageConfig:
    """Parse one model-stage manifest item."""

    routes = payload.get("terminal_routes")
    route_mapping: Mapping[str, Any]
    if routes is None:
        route_mapping = {}
    else:
        route_mapping = _require_mapping(
            routes,
            field_name=f"{field_name}.terminal_routes",
        )
    return ModelStageConfig(
        model_id=_required_non_empty_str(payload, "id", field_name=field_name),
        status=_parse_stage_status(payload.get("status"), field_name=field_name),
        artifact_name=_optional_non_empty_str(payload.get("artifact_name")),
        artifact_version=_optional_non_empty_str(payload.get("artifact_version")),
        consumes=_string_tuple(payload.get("consumes"), field_name),
        buy_route=_optional_non_empty_str(route_mapping.get("buy")),
        no_buy_route=_optional_non_empty_str(route_mapping.get("no_buy")),
    )


def _parse_arbitration(payload: object) -> ArbitrationConfig | None:
    """Parse arbitration config when present."""

    if payload is None:
        return None
    raw = _require_mapping(payload, field_name="arbitration")
    tie_break_payload = raw.get("tie_break")
    tie_break: TieBreakConfig | None = None
    if tie_break_payload is not None:
        tie_break_raw = _require_mapping(
            tie_break_payload,
            field_name="arbitration.tie_break",
        )
        tie_break = TieBreakConfig(
            tie_break_id=_required_non_empty_str(
                tie_break_raw,
                "id",
                field_name="arbitration.tie_break",
            ),
            status=_parse_stage_status(
                tie_break_raw.get("status"),
                field_name="arbitration.tie_break",
            ),
        )
    return ArbitrationConfig(
        status=_parse_stage_status(raw.get("status"), field_name="arbitration"),
        priority=_string_tuple(raw.get("priority"), "arbitration"),
        tie_break=tie_break,
    )


def _parse_terminal_mapping(payload: object) -> TerminalRouteMapping:
    """Parse storage-facing terminal route mapping."""

    if payload is None:
        return TerminalRouteMapping(buy_routes=(), no_buy_routes=())
    raw = _require_mapping(payload, field_name="terminal_mapping")
    return TerminalRouteMapping(
        buy_routes=_string_tuple(raw.get("buy_routes"), "terminal_mapping"),
        no_buy_routes=_string_tuple(raw.get("no_buy_routes"), "terminal_mapping"),
    )


def _parse_exit_policy(
    payload: Mapping[str, Any],
    *,
    field_name: str,
) -> ExitPolicyConfig:
    """Parse one exit policy manifest item."""

    return ExitPolicyConfig(
        policy_id=_required_non_empty_str(payload, "id", field_name=field_name),
        status=_parse_stage_status(payload.get("status"), field_name=field_name),
        source=_optional_non_empty_str(payload.get("source")),
        policy_version=_optional_non_empty_str(payload.get("policy_version")),
        target_multiple=_optional_decimal(payload.get("target_multiple"), field_name),
        max_hold_seconds=_optional_positive_int(
            payload.get("max_hold_seconds"),
            field_name=field_name,
        ),
        buy_routes=_parse_exit_policy_buy_routes(payload, field_name=field_name),
    )


def _parse_exit_policy_buy_routes(
    payload: Mapping[str, Any],
    *,
    field_name: str,
) -> tuple[str, ...]:
    """Parse explicit buy-route links for a route-specific exit policy."""

    direct_routes = _string_tuple(payload.get("buy_routes"), f"{field_name}.buy_routes")
    terminal_routes = payload.get("terminal_routes")
    if terminal_routes is None:
        return direct_routes

    route_mapping = _require_mapping(
        terminal_routes,
        field_name=f"{field_name}.terminal_routes",
    )
    mapped_routes = _string_tuple(
        route_mapping.get("buy"),
        f"{field_name}.terminal_routes.buy",
    )
    if direct_routes and mapped_routes and direct_routes != mapped_routes:
        raise DecisionFunnelManifestError(
            f"{field_name} declares conflicting buy route mappings."
        )
    return direct_routes or mapped_routes


def _validate_unique_ids(manifest: DecisionFunnelManifest) -> None:
    """Reject duplicate ids across stage/model/sidecar topology entries."""

    ids: list[tuple[str, str]] = [
        *[(stage.stage_id, "stage_set") for stage in manifest.stage_sets],
        *[(sidecar.sidecar_id, "sidecar") for sidecar in manifest.sidecars],
        *[(model.model_id, "model") for model in manifest.models],
    ]
    seen: dict[str, str] = {}
    for item_id, item_kind in ids:
        previous_kind = seen.get(item_id)
        if previous_kind is not None:
            raise DecisionFunnelManifestError(
                "Duplicate decision funnel manifest id "
                f"{item_id!r} across {previous_kind} and {item_kind}."
            )
        seen[item_id] = item_kind


def _validate_active_artifact_refs(manifest: DecisionFunnelManifest) -> None:
    """Validate artifacts for active models and active sidecars."""

    for model in manifest.models:
        if model.status != ACTIVE_STATUS:
            continue
        if not model.artifact_name or not model.artifact_version:
            raise DecisionFunnelManifestError(
                f"Active model {model.model_id!r} requires artifact_name and "
                "artifact_version."
            )
        if not model.buy_route or not model.no_buy_route:
            raise DecisionFunnelManifestError(
                f"Active model {model.model_id!r} requires buy and no_buy "
                "terminal_routes."
            )

    for sidecar in manifest.sidecars:
        if sidecar.status != ACTIVE_STATUS:
            continue
        if not sidecar.package_artifact_name or not sidecar.package_artifact_version:
            raise DecisionFunnelManifestError(
                f"Active sidecar {sidecar.sidecar_id!r} requires package artifact "
                "name and version."
            )


def _validate_required_sidecars(manifest: DecisionFunnelManifest) -> None:
    """Validate active consumers do not rely on inactive sidecars."""

    sidecars_by_id = {sidecar.sidecar_id: sidecar for sidecar in manifest.sidecars}
    for sidecar in manifest.sidecars:
        if sidecar.required_for and sidecar.fail_behavior is None:
            raise DecisionFunnelManifestError(
                f"Required sidecar {sidecar.sidecar_id!r} must declare "
                "fail_behavior."
            )
        if (
            sidecar.required_for
            and sidecar.fail_behavior not in REQUIRED_SIDECAR_FAIL_BEHAVIORS
        ):
            raise DecisionFunnelManifestError(
                f"Required sidecar {sidecar.sidecar_id!r} has invalid "
                f"fail_behavior {sidecar.fail_behavior!r}."
            )

    for model in manifest.models:
        if model.status != ACTIVE_STATUS:
            continue
        for sidecar_id in _consumed_sidecar_ids(model.consumes):
            consumed_sidecar = sidecars_by_id.get(sidecar_id)
            if consumed_sidecar is None:
                raise DecisionFunnelManifestError(
                    f"Active model {model.model_id!r} consumes unknown sidecar "
                    f"{sidecar_id!r}."
                )
            if consumed_sidecar.status != ACTIVE_STATUS:
                raise DecisionFunnelManifestError(
                    f"Active model {model.model_id!r} consumes sidecar "
                    f"{sidecar_id!r} with status {consumed_sidecar.status!r}; "
                    "required sidecars for active stages must be active."
                )

    active_tie_break_id = _active_tie_break_id(manifest)
    if active_tie_break_id is None:
        return
    for sidecar in manifest.sidecars:
        if active_tie_break_id not in sidecar.required_for:
            continue
        if sidecar.status != ACTIVE_STATUS:
            raise DecisionFunnelManifestError(
                f"Active tie-break {active_tie_break_id!r} requires sidecar "
                f"{sidecar.sidecar_id!r} with status {sidecar.status!r}; required "
                "sidecars for active stages must be active."
            )


def _validate_terminal_mapping(manifest: DecisionFunnelManifest) -> None:
    """Validate live terminal route mappings and status eligibility."""

    buy_routes = set(manifest.terminal_mapping.buy_routes)
    no_buy_routes = set(manifest.terminal_mapping.no_buy_routes)
    overlap = buy_routes.intersection(no_buy_routes)
    if overlap:
        raise DecisionFunnelManifestError(
            f"Terminal routes cannot map to both buy and no-buy: {sorted(overlap)}."
        )
    _validate_no_duplicate_values(
        manifest.terminal_mapping.buy_routes,
        field_name="terminal_mapping.buy_routes",
    )
    _validate_no_duplicate_values(
        manifest.terminal_mapping.no_buy_routes,
        field_name="terminal_mapping.no_buy_routes",
    )

    for route_id in manifest.terminal_mapping.no_buy_routes:
        if is_retryable_terminal_no_buy_route(route_id):
            raise DecisionFunnelManifestError(
                "Terminal no-buy routes must not represent retryable "
                f"infrastructure/topology unavailability: {route_id!r}."
            )

    for model in manifest.models:
        if model.status == ACTIVE_STATUS:
            if model.buy_route not in buy_routes:
                raise DecisionFunnelManifestError(
                    f"Active model {model.model_id!r} buy route "
                    f"{model.buy_route!r} is not listed in terminal_mapping.buy_routes."
                )
            if model.no_buy_route not in no_buy_routes:
                raise DecisionFunnelManifestError(
                    f"Active model {model.model_id!r} no-buy route "
                    f"{model.no_buy_route!r} is not listed in "
                    "terminal_mapping.no_buy_routes."
                )
            continue

        if model.status in {"inactive", "pending", DIAGNOSTIC_STATUS}:
            if model.buy_route is not None and model.buy_route in buy_routes:
                raise DecisionFunnelManifestError(
                    f"{model.status} model {model.model_id!r} cannot contribute "
                    f"live buy route {model.buy_route!r}."
                )
            if model.no_buy_route is not None and model.no_buy_route in no_buy_routes:
                raise DecisionFunnelManifestError(
                    f"{model.status} model {model.model_id!r} cannot contribute "
                    f"live no-buy route {model.no_buy_route!r}."
                )


def _validate_stage_set_terminal_routes(manifest: DecisionFunnelManifest) -> None:
    """Validate hard-gate stage-set reject routes against terminal mapping."""

    no_buy_routes = set(manifest.terminal_mapping.no_buy_routes)
    for stage_set in manifest.stage_sets:
        reject_route = stage_set.terminal_reject_route
        if stage_set.kind != "hard_gate" or reject_route is None:
            continue
        if is_retryable_terminal_no_buy_route(reject_route):
            raise DecisionFunnelManifestError(
                "Hard-gate terminal reject route must not represent retryable "
                f"infrastructure/topology unavailability: {reject_route!r}."
            )
        if stage_set.status == ACTIVE_STATUS:
            if reject_route not in no_buy_routes:
                raise DecisionFunnelManifestError(
                    f"Active hard-gate stage set {stage_set.stage_id!r} reject "
                    f"route {reject_route!r} is not listed in "
                    "terminal_mapping.no_buy_routes."
                )
            continue
        if reject_route in no_buy_routes:
            raise DecisionFunnelManifestError(
                f"{stage_set.status} hard-gate stage set {stage_set.stage_id!r} "
                f"cannot contribute live no-buy route {reject_route!r}."
            )


def _validate_model_terminal_routes(manifest: DecisionFunnelManifest) -> None:
    """Validate model route ownership for live buy mappings."""

    route_owners: dict[str, str] = {}
    active_buy_routes: set[str] = set()
    for model in manifest.models:
        for route_id in (model.buy_route, model.no_buy_route):
            if route_id is None:
                continue
            previous_owner = route_owners.get(route_id)
            if previous_owner is not None:
                raise DecisionFunnelManifestError(
                    f"Duplicate model terminal route {route_id!r} declared by "
                    f"{previous_owner!r} and {model.model_id!r}."
                )
            route_owners[route_id] = model.model_id
        if model.status == ACTIVE_STATUS and model.buy_route is not None:
            active_buy_routes.add(model.buy_route)

    orphan_buy_routes = set(manifest.terminal_mapping.buy_routes).difference(
        active_buy_routes
    )
    if orphan_buy_routes:
        raise DecisionFunnelManifestError(
            "Live buy routes must be owned by active model stages; unmapped "
            f"routes: {sorted(orphan_buy_routes)}."
        )


def _validate_arbitration(manifest: DecisionFunnelManifest) -> None:
    """Validate arbitration references without requiring pending artifacts."""

    if manifest.arbitration is None:
        return
    model_ids = {model.model_id for model in manifest.models}
    for model_id in manifest.arbitration.priority:
        if model_id not in model_ids:
            raise DecisionFunnelManifestError(
                f"Arbitration priority references unknown model {model_id!r}."
            )
    if (
        manifest.arbitration.status == ACTIVE_STATUS
        and not manifest.arbitration.priority
    ):
        raise DecisionFunnelManifestError(
            "Active arbitration requires a non-empty priority list."
        )
    tie_break = manifest.arbitration.tie_break
    if tie_break is None:
        return
    if (
        tie_break.status == ACTIVE_STATUS
        and manifest.arbitration.status != ACTIVE_STATUS
    ):
        raise DecisionFunnelManifestError(
            "Active tie-break requires active arbitration."
        )
    if tie_break.status == ACTIVE_STATUS and not tie_break.tie_break_id:
        raise DecisionFunnelManifestError("Active tie-break requires an id.")


def _validate_exit_policies(manifest: DecisionFunnelManifest) -> None:
    """Reject active unresolved route-specific exit policies."""

    _validate_no_duplicate_values(
        tuple(policy.policy_id for policy in manifest.exit_policies),
        field_name="exit_policies.id",
    )
    terminal_buy_routes = set(manifest.terminal_mapping.buy_routes)
    exit_policy_by_buy_route: dict[str, str] = {}
    for policy in manifest.exit_policies:
        if policy.status != ACTIVE_STATUS:
            continue
        if policy.source == "existing_runtime_default":
            if policy.buy_routes:
                raise DecisionFunnelManifestError(
                    "source='existing_runtime_default' exit policy "
                    f"{policy.policy_id!r} must not declare buy_routes; it preserves "
                    "runtime defaults rather than route-specific behavior."
                )
            if (
                policy.target_multiple is not None
                or policy.max_hold_seconds is not None
            ):
                raise DecisionFunnelManifestError(
                    "source='existing_runtime_default' exit policy "
                    f"{policy.policy_id!r} must not declare resolved exit fields."
                )
            continue
        if policy.target_multiple is None and policy.max_hold_seconds is None:
            raise DecisionFunnelManifestError(
                f"Active exit policy {policy.policy_id!r} is unresolved; "
                "declare source='existing_runtime_default' or resolved exit fields."
            )
        if policy.target_multiple is not None and policy.target_multiple <= 0:
            raise DecisionFunnelManifestError(
                f"Active exit policy {policy.policy_id!r} target_multiple must be "
                "positive."
            )
        if policy.max_hold_seconds is not None and policy.max_hold_seconds % 3600 != 0:
            raise DecisionFunnelManifestError(
                f"Active exit policy {policy.policy_id!r} max_hold_seconds must "
                "convert exactly to positive whole hours for open_positions."
            )
        if not policy.buy_routes:
            raise DecisionFunnelManifestError(
                f"Active exit policy {policy.policy_id!r} must declare buy_routes "
                "for explicit route-specific activation."
            )
        for route_id in policy.buy_routes:
            if route_id not in terminal_buy_routes:
                raise DecisionFunnelManifestError(
                    f"Active exit policy {policy.policy_id!r} maps route "
                    f"{route_id!r}, which is not declared in "
                    "terminal_mapping.buy_routes."
                )
            existing_policy_id = exit_policy_by_buy_route.get(route_id)
            if existing_policy_id is not None:
                raise DecisionFunnelManifestError(
                    f"Terminal buy route {route_id!r} is mapped by multiple active "
                    f"exit policies: {existing_policy_id!r} and "
                    f"{policy.policy_id!r}."
                )
            exit_policy_by_buy_route[route_id] = policy.policy_id


def _active_tie_break_id(manifest: DecisionFunnelManifest) -> str | None:
    """Return the active tie-break id if the manifest declares one."""

    if manifest.arbitration is None or manifest.arbitration.tie_break is None:
        return None
    if manifest.arbitration.tie_break.status != ACTIVE_STATUS:
        return None
    return manifest.arbitration.tie_break.tie_break_id


def _consumed_sidecar_ids(consumes: Sequence[str]) -> tuple[str, ...]:
    """Extract sidecar ids from model consumes entries."""

    ids: list[str] = []
    for item in consumes:
        if item.startswith("sidecar."):
            ids.append(item.removeprefix("sidecar."))
    return tuple(ids)


def is_retryable_terminal_no_buy_route(route_id: str) -> bool:
    """Return whether a no-buy route id represents retryable unavailability."""

    normalized = route_id.strip().lower()
    if normalized in RETRYABLE_TERMINAL_NO_BUY_ROUTE_IDS:
        return True
    return any(
        fragment in normalized for fragment in RETRYABLE_TERMINAL_NO_BUY_ROUTE_FRAGMENTS
    )


def _require_mapping(payload: object, *, field_name: str) -> Mapping[str, Any]:
    """Return a mapping payload or raise a manifest error."""

    if not isinstance(payload, Mapping):
        raise DecisionFunnelManifestError(
            f"Expected object for {field_name}, got {type(payload).__name__}."
        )
    return cast(Mapping[str, Any], payload)


def _optional_mapping_sequence(
    payload: object,
    field_name: str,
) -> tuple[Mapping[str, Any], ...]:
    """Parse an optional list of object payloads."""

    if payload is None:
        return ()
    if not isinstance(payload, Sequence) or isinstance(payload, (str, bytes)):
        raise DecisionFunnelManifestError(
            f"Expected list for {field_name}, got {type(payload).__name__}."
        )
    mappings: list[Mapping[str, Any]] = []
    for index, item in enumerate(payload):
        mappings.append(_require_mapping(item, field_name=f"{field_name}[{index}]"))
    return tuple(mappings)


def _required_non_empty_str(
    payload: Mapping[str, Any],
    key: str,
    *,
    field_name: str,
) -> str:
    """Read a required non-empty string field."""

    parsed = _optional_non_empty_str(payload.get(key))
    if parsed is None:
        raise DecisionFunnelManifestError(
            f"Missing required non-empty string field {field_name}.{key}."
        )
    return parsed


def _optional_non_empty_str(payload: object) -> str | None:
    """Return a stripped string or None for absent/empty values."""

    if payload is None:
        return None
    if not isinstance(payload, str):
        raise DecisionFunnelManifestError(
            f"Expected string value, got {type(payload).__name__}."
        )
    value = payload.strip()
    return value or None


def _parse_stage_status(payload: object, *, field_name: str) -> StageStatus:
    """Parse one active/inactive/pending/diagnostic status."""

    value = _optional_non_empty_str(payload)
    if value not in {"active", "inactive", "pending", "diagnostic"}:
        raise DecisionFunnelManifestError(
            f"Invalid status for {field_name}: {payload!r}; expected active, "
            "inactive, pending, or diagnostic."
        )
    return cast(StageStatus, value)


def _parse_stage_kind(payload: object, *, field_name: str) -> StageKind:
    """Parse one closed-set stage kind."""

    value = _optional_non_empty_str(payload) or "hard_gate"
    if value not in VALID_STAGE_KINDS:
        raise DecisionFunnelManifestError(
            f"Invalid stage kind for {field_name}: {payload!r}; expected one of "
            f"{sorted(VALID_STAGE_KINDS)}."
        )
    return cast(StageKind, value)


def _optional_sidecar_fail_behavior(
    payload: object,
    *,
    field_name: str,
) -> SidecarFailBehavior | None:
    """Parse one optional sidecar fail behavior."""

    value = _optional_non_empty_str(payload)
    if value is None:
        return None
    if value not in VALID_SIDECAR_FAIL_BEHAVIORS:
        raise DecisionFunnelManifestError(
            f"Invalid fail_behavior for {field_name}: {payload!r}."
        )
    return cast(SidecarFailBehavior, value)


def _string_tuple(payload: object, field_name: str) -> tuple[str, ...]:
    """Parse an optional list of non-empty strings."""

    if payload is None:
        return ()
    if not isinstance(payload, Sequence) or isinstance(payload, (str, bytes)):
        raise DecisionFunnelManifestError(
            f"Expected string list for {field_name}, got {type(payload).__name__}."
        )
    values: list[str] = []
    for item in payload:
        parsed = _optional_non_empty_str(item)
        if parsed is None:
            raise DecisionFunnelManifestError(
                f"Expected non-empty string in {field_name}."
            )
        values.append(parsed)
    return tuple(values)


def _optional_decimal(payload: object, field_name: str) -> Decimal | None:
    """Parse an optional finite Decimal field."""

    if payload is None:
        return None
    try:
        parsed = Decimal(str(payload))
    except (InvalidOperation, ValueError) as exc:
        raise DecisionFunnelManifestError(
            f"Invalid decimal value for {field_name}: {payload!r}."
        ) from exc
    if not parsed.is_finite():
        raise DecisionFunnelManifestError(
            f"Invalid non-finite decimal value for {field_name}: {payload!r}."
        )
    return parsed


def _optional_positive_int(payload: object, *, field_name: str) -> int | None:
    """Parse an optional positive integer field."""

    if payload is None:
        return None
    try:
        parsed = int(str(payload))
    except ValueError as exc:
        raise DecisionFunnelManifestError(
            f"Invalid integer value for {field_name}: {payload!r}."
        ) from exc
    if parsed <= 0:
        raise DecisionFunnelManifestError(
            f"Expected positive integer value for {field_name}, got {payload!r}."
        )
    return parsed


def _validate_no_duplicate_values(values: Sequence[str], *, field_name: str) -> None:
    """Reject duplicate values in one manifest list."""

    seen: set[str] = set()
    for value in values:
        if value in seen:
            raise DecisionFunnelManifestError(
                f"Duplicate value {value!r} in {field_name}."
            )
        seen.add(value)
