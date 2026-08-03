"""Typed contracts for creator-funding risk evidence.

These types define the WS1 schema/DAL boundary. Runtime graph traversal and
policy scoring live in later workstreams.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, NotRequired, TypedDict

from helios.scam_gate.transfer_providers import TransferBackend


CreatorFundingJobStatus = Literal[
    "queued",
    "running",
    "succeeded",
    "failed",
    "skipped",
    "cancelled",
]
CreatorFundingRunStatus = Literal[
    "completed",
    "partial",
    "budget_exhausted",
    "failed",
    "skipped",
]
CreatorFundingRiskTier = Literal[
    "unknown",
    "none",
    "low",
    "medium",
    "high",
    "critical",
]
CreatorFundingActionReason = Literal[
    "direct_prelaunch_inbound_blacklist",
    "two_hop_inbound_blacklist",
    "not_action_ready",
    "none",
]
CreatorFundingGraphDirection = Literal[
    "inbound_upstream",
    "outbound_downstream",
    "context",
]
CreatorFundingEdgeDirection = Literal["inbound", "outbound"]
CreatorFundingEvaluationKind = Literal["probe_run", "policy_reeval"]
BlacklistSnapshotStatus = Literal["active", "retired", "superseded", "quarantined"]


INCOMPLETE_CREATOR_FUNDING_RUN_STATUSES: frozenset[CreatorFundingRunStatus] = frozenset(
    {"partial", "budget_exhausted", "failed", "skipped"}
)


@dataclass(frozen=True)
class CreatorFundingProbeConfig:
    """Budget and traversal controls for a creator-funding probe.

    Args:
        max_hops: Maximum upstream hop depth.
        max_wallets_per_probe: Maximum wallets scanned per probe.
        max_edges_per_wallet: Maximum qualifying transfer edges per scanned wallet.
        max_transfer_pages: Maximum provider pages fetched per wallet.
        transfer_page_size: Provider page size.
        transfer_backend: Transfer-history backend.
        wallet_api_rps: Wallet API request rate limit.
        max_concurrency: Maximum concurrent wallet scans.
        min_lamports: Minimum SOL lamports to keep as material evidence.
        pre_launch_lookback_seconds: Lookback window before pool launch/open time.
    """

    max_hops: int
    max_wallets_per_probe: int
    max_edges_per_wallet: int
    max_transfer_pages: int
    transfer_page_size: int
    transfer_backend: TransferBackend
    wallet_api_rps: Decimal
    max_concurrency: int
    min_lamports: int
    pre_launch_lookback_seconds: int


@dataclass(frozen=True)
class CreatorFundingPolicyConfig:
    """Versioned policy identity and action flags for persisted evidence.

    Args:
        blacklist_version: Active blacklist version.
        blacklist_snapshot_hash: Active immutable blacklist snapshot hash.
        trigger_contract_version: Candidate-selection contract version.
        probe_contract_version: Graph probe semantics version.
        policy_contract_version: Tier/action mapping version.
        service_wallet_set_version: Service-wallet taxonomy version.
        action_enabled: Whether reaper action is enabled.
        prediction_guard_enabled: Whether persisted-evidence prediction guard is enabled.
    """

    blacklist_version: str
    blacklist_snapshot_hash: str
    trigger_contract_version: str
    probe_contract_version: str
    policy_contract_version: str
    service_wallet_set_version: str
    action_enabled: bool
    prediction_guard_enabled: bool


class BlacklistSnapshotManifest(TypedDict):
    """Active blacklist snapshot manifest row."""

    blacklist_version: str
    blacklist_snapshot_hash: str
    hash_algorithm: str
    member_count: int
    provenance_count: int
    source_seed_count: int
    built_at: datetime
    builder_contract_version: str
    source_artifact_uri: str | None
    source_artifact_hash: str | None
    status: BlacklistSnapshotStatus
    created_at: datetime


class CreatorFundingTriggerCandidate(TypedDict):
    """Post-discovery candidate ready to enqueue for creator-funding probing."""

    pool_address: str
    creator_wallet: str
    discovered_at: datetime
    program_id: str
    trigger_reason: str
    trigger_meta: dict[str, object]
    priority: int
    init_base_amount: NotRequired[int | None]
    init_quote_amount: NotRequired[int | None]
    validation_status: NotRequired[str | None]
    init_tx: NotRequired[str | None]


class CreatorFundingProbeJob(TypedDict):
    """Durable creator-funding probe job row."""

    job_id: int
    pool_address: str
    creator_wallet: str
    blacklist_version: str
    blacklist_snapshot_hash: str
    probe_contract_version: str
    trigger_contract_version: str
    service_wallet_set_version: str
    trigger_reason: str
    trigger_meta: dict[str, object] | None
    priority: int
    job_status: CreatorFundingJobStatus
    attempt_count: int
    max_attempts: int
    locked_by: str | None
    locked_at: datetime | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None


class CreatorFundingProbeResult(TypedDict):
    """Input contract for one persisted creator-funding risk result."""

    pool_address: str
    creator_wallet: str
    blacklist_version: str
    blacklist_snapshot_hash: str
    trigger_contract_version: str
    probe_contract_version: str
    policy_contract_version: str
    service_wallet_set_version: str
    attempt_number: int
    run_status: CreatorFundingRunStatus
    risk_tier: CreatorFundingRiskTier
    blacklist_member_count: NotRequired[int | None]
    blacklist_source_count: NotRequired[int | None]
    blacklist_built_at: NotRequired[datetime | None]
    job_id: NotRequired[int | None]
    decision_sequence: NotRequired[int]
    evaluation_kind: NotRequired[CreatorFundingEvaluationKind]
    policy_action_ready: NotRequired[bool]
    action_reason: NotRequired[str | None]
    direct_inbound_blacklist_hit: NotRequired[bool]
    multi_hop_inbound_blacklist_hit: NotRequired[bool]
    service_wallet_path: NotRequired[bool]
    service_wallet_classification_complete: NotRequired[bool]
    provider_partial: NotRequired[bool]
    budget_exhausted: NotRequired[bool]
    probe_coverage_complete: NotRequired[bool]
    pre_launch_only: NotRequired[bool]
    matched_wallet: NotRequired[str | None]
    source_seed_wallet: NotRequired[str | None]
    min_hop_distance: NotRequired[int | None]
    max_observed_amount_lamports: NotRequired[int | None]
    material_edge_signature: NotRequired[str | None]
    material_edge_slot: NotRequired[int | None]
    material_edge_block_time: NotRequired[datetime | None]
    coverage_start_time: NotRequired[datetime | None]
    coverage_end_time: NotRequired[datetime | None]
    oldest_seen_block_time: NotRequired[datetime | None]
    newest_seen_block_time: NotRequired[datetime | None]
    pages_fetched: NotRequired[int]
    wallets_scanned: NotRequired[int]
    skipped_wallet_count: NotRequired[int]
    started_at: NotRequired[datetime | None]
    finished_at: NotRequired[datetime | None]
    meta: NotRequired[dict[str, object] | None]


class CreatorFundingStoredResult(CreatorFundingProbeResult):
    """Persisted creator-funding result row."""

    result_id: int
    is_current: bool


class CreatorFundingEdge(TypedDict):
    """Edge-level proof attached to a creator-funding result."""

    edge_index: int
    path_id: str
    path_index: int
    observed_wallet: str
    pivot_wallet: str
    from_wallet: str
    to_wallet: str
    counterparty_wallet: str
    direction_relative_to_creator: CreatorFundingEdgeDirection
    graph_direction: CreatorFundingGraphDirection
    hop_distance: int
    amount_lamports: NotRequired[int | None]
    signature: NotRequired[str | None]
    slot: NotRequired[int | None]
    block_time: NotRequired[datetime | None]
    mint: NotRequired[str | None]
    symbol: NotRequired[str | None]
    is_service_wallet: NotRequired[bool]
    matched_blacklist_wallet: NotRequired[bool]
    matched_source_seed_wallet: NotRequired[str | None]
    edge_meta: NotRequired[dict[str, object] | None]


class CreatorFundingStoredEdge(CreatorFundingEdge):
    """Persisted edge row."""

    edge_id: int
    result_id: int


class CreatorFundingPolicyActionReadyResult(TypedDict):
    """Current result eligible for later reaper live-eligibility checks."""

    result_id: int
    job_id: int | None
    pool_address: str
    creator_wallet: str
    blacklist_version: str
    blacklist_snapshot_hash: str
    trigger_contract_version: str
    probe_contract_version: str
    policy_contract_version: str
    service_wallet_set_version: str
    risk_tier: CreatorFundingRiskTier
    action_reason: str | None
    matched_wallet: str
    source_seed_wallet: str | None
    min_hop_distance: int
    max_observed_amount_lamports: int
    material_edge_signature: str
    material_edge_slot: int
    material_edge_block_time: datetime
    finished_at: datetime
