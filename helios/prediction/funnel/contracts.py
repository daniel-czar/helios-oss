"""Typed runtime contracts for the decision funnel scaffold."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal, TypeAlias

from helios.utils.frontier_runtime_contract import FrontierRuntimeContractError


DecisionOutcome: TypeAlias = Literal["buy", "no_buy"]
DecisionDurability: TypeAlias = Literal[
    "durable_terminal",
    "retryable_no_decision",
]
QueueDisposition: TypeAlias = Literal["trading_claimable", "audit_only"]
StageStatus: TypeAlias = Literal["active", "inactive", "pending", "diagnostic"]
StageOutcome: TypeAlias = Literal[
    "pass",
    "reject",
    "buy",
    "no_buy",
    "abstain",
    "diagnostic",
    "error",
]
SidecarFailBehavior: TypeAlias = Literal[
    "fail_closed",
    "retryable_no_decision",
    "optional_abstain",
    "diagnostic_only",
]
TerminalReason: TypeAlias = str

TRADING_CLAIMABLE_QUEUE_DISPOSITION: QueueDisposition = "trading_claimable"
AUDIT_ONLY_QUEUE_DISPOSITION: QueueDisposition = "audit_only"


class DecisionFunnelManifestError(FrontierRuntimeContractError):
    """Raised when a decision funnel manifest violates the runtime contract."""


class DecisionFunnelExecutionError(Exception):
    """Base exception for decision funnel execution failures."""


class DecisionFunnelRetryableNoDecisionError(DecisionFunnelExecutionError):
    """Raised when the funnel should retry without writing a terminal row."""


class DecisionFunnelExecutionNotImplementedError(NotImplementedError):
    """Raised while full stage execution is intentionally not implemented."""


class DecisionFunnelAdapterError(ValueError):
    """Raised when funnel output cannot be projected to storage."""


@dataclass(frozen=True)
class FunnelContext:
    """Inputs passed to one in-process decision funnel execution."""

    pool_address: str
    main_token_address: str | None
    pool_created_at: int | None
    prediction_time: int
    entry_liquidity_usd: Decimal | None
    base_features: Mapping[str, object]


@dataclass(frozen=True)
class StageResult:
    """Compact trace result for a decision funnel stage."""

    stage_id: str
    status: StageStatus
    outcome: StageOutcome
    reason: str
    score: Decimal | None
    emitted: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class SidecarProvenance:
    """Provenance for one served sidecar payload used by the funnel."""

    sidecar_id: str
    package_id: str
    recipe_id: str
    state_id: str | None
    frame_id: str | None
    payload_fingerprint: str
    materialization_mode: str
    package_fingerprint: str | None = None
    state_fingerprint: str | None = None
    frame_fingerprint: str | None = None


@dataclass(frozen=True)
class ExitPolicyRef:
    """Resolved exit policy metadata attached to a terminal decision."""

    policy_id: str
    policy_version: str | None
    target_multiple: Decimal | None
    max_hold_seconds: int | None


@dataclass(frozen=True)
class TerminalDecision:
    """Durable terminal funnel decision that can be stored in the outbox."""

    outcome: DecisionOutcome
    durability: Literal["durable_terminal"]
    queue_disposition: QueueDisposition
    route_id: str
    reason: TerminalReason
    funnel_version: str
    buy_prediction_set: list[int]
    buy_probability: Decimal | None
    entry_liquidity_usd: Decimal | None
    stage_results: Sequence[StageResult] = field(default_factory=tuple)
    sidecar_provenance: Sequence[SidecarProvenance] = field(default_factory=tuple)
    exit_policy: ExitPolicyRef | None = None

    def __post_init__(self) -> None:
        """Fail early if storage-facing terminal semantics drift."""

        if self.outcome == "buy":
            expected_prediction_set = [1]
            expected_queue_disposition = TRADING_CLAIMABLE_QUEUE_DISPOSITION
        else:
            expected_prediction_set = [0]
            expected_queue_disposition = AUDIT_ONLY_QUEUE_DISPOSITION

        if self.buy_prediction_set != expected_prediction_set:
            raise DecisionFunnelAdapterError(
                "Terminal decision prediction set does not match outcome "
                f"{self.outcome!r}: expected {expected_prediction_set!r}, "
                f"got {self.buy_prediction_set!r}."
            )
        if self.queue_disposition != expected_queue_disposition:
            raise DecisionFunnelAdapterError(
                "Terminal decision queue disposition does not match outcome "
                f"{self.outcome!r}: expected {expected_queue_disposition!r}, "
                f"got {self.queue_disposition!r}."
            )
        if not self.route_id:
            raise DecisionFunnelAdapterError("Terminal decision route_id is required.")
        if not self.reason:
            raise DecisionFunnelAdapterError("Terminal decision reason is required.")
        if not self.funnel_version:
            raise DecisionFunnelAdapterError(
                "Terminal decision funnel_version is required."
            )
        if self.outcome == "no_buy" and self.exit_policy is not None:
            raise DecisionFunnelAdapterError(
                "Terminal no-buy decisions must not carry route-specific "
                "exit policy metadata."
            )


@dataclass(frozen=True)
class RetryableNoDecision:
    """Non-terminal funnel result that must be retried instead of stored."""

    reason: str
    failure_code: str
    message: str
    retry_after_seconds: int | None = None
    durability: Literal["retryable_no_decision"] = "retryable_no_decision"


FunnelExecutionOutcome: TypeAlias = TerminalDecision | RetryableNoDecision
