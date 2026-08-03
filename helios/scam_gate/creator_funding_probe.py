"""Creator-funding probe engine for evidence-only WS2 runs.

The probe walks inbound/upstream SOL transfers from a pool creator wallet and
returns normalized evidence rows for the WS1 creator-funding DAL. It never
mutates pool state.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol, cast

from helios.constants import SOL_TRANSFER_MINTS
from helios.providers.helius_client import WalletIdentityResponse
from helios.scam_gate.creator_funding_types import (
    CreatorFundingEdge,
    CreatorFundingPolicyConfig,
    CreatorFundingProbeConfig,
    CreatorFundingProbeJob,
    CreatorFundingProbeResult,
    CreatorFundingRiskTier,
    CreatorFundingRunStatus,
)
from helios.scam_gate.transfer_providers import (
    NormalizedWalletTransfer,
    WalletApiTransferClient,
    WalletApiTransferProvider,
    WalletTransferProvider,
)


logger = logging.getLogger(__name__)

V1_MAX_HOPS = 2
PROBE_META_VERSION = 1


class CreatorFundingWalletClient(Protocol):
    """Wallet identity subset required by the creator-funding probe."""

    async def get_wallet_identities(
        self,
        addresses: Sequence[str],
    ) -> dict[str, WalletIdentityResponse | None]:
        """Return identity metadata keyed by input wallet."""


class CreatorFundingBlacklistLookup(Protocol):
    """Blacklist lookup subset required by the creator-funding probe."""

    async def get_blacklist_wallet_source_seeds(
        self,
        *,
        blacklist_version: str,
        wallets: Sequence[str],
    ) -> dict[str, str]:
        """Return matched wallets mapped to their source seed wallet."""


@dataclass(frozen=True)
class CreatorFundingProbeOutput:
    """Result plus edge rows produced by one probe.

    Args:
        result: DAL-ready probe result.
        edges: DAL-ready normalized edge evidence.
    """

    result: CreatorFundingProbeResult
    edges: tuple[CreatorFundingEdge, ...]


@dataclass(frozen=True)
class NormalizedCreatorFundingTransfer:
    """Normalized inbound SOL transfer relative to the scanned wallet.

    Args:
        observed_wallet: Wallet whose transfer history produced the row.
        from_wallet: Funding wallet.
        to_wallet: Funded wallet.
        counterparty_wallet: Funding wallet relative to the observed wallet.
        amount_lamports: Raw lamport amount.
        signature: Transaction signature.
        slot: Transaction slot, when available.
        block_time: Transaction block time.
        mint: Transfer mint.
        symbol: Transfer symbol.
    """

    observed_wallet: str
    from_wallet: str
    to_wallet: str
    counterparty_wallet: str
    amount_lamports: int
    signature: str | None
    slot: int | None
    block_time: datetime
    mint: str | None
    symbol: str | None


@dataclass(frozen=True)
class _LaunchBoundary:
    launch_time: datetime
    coverage_start_time: datetime
    timestamp_source: str


@dataclass(frozen=True)
class _TransferNormalization:
    transfer: NormalizedCreatorFundingTransfer | None
    filter_reason: (
        Literal[
            "below_threshold",
            "invalid",
            "non_sol",
            "outbound",
            "outside_lookback",
            "post_launch",
        ]
        | None
    ) = None


@dataclass
class _WalletScanResult:
    wallet: str
    transfers: list[NormalizedCreatorFundingTransfer] = field(default_factory=list)
    pages_fetched: int = 0
    raw_transfer_count: int = 0
    threshold_filtered_count: int = 0
    non_sol_filtered_count: int = 0
    invalid_filtered_count: int = 0
    outbound_filtered_count: int = 0
    post_launch_filtered_count: int = 0
    outside_lookback_filtered_count: int = 0
    oldest_seen_block_time: datetime | None = None
    newest_seen_block_time: datetime | None = None
    coverage_complete: bool = False
    provider_partial: bool = False
    budget_exhausted: bool = False
    completion_reason: str = "not_started"
    transfer_backend: str = ""
    server_side_amount_filter_applied: bool = False
    transfer_retention_window_days: int | None = None


@dataclass(frozen=True)
class _ServiceClassification:
    statuses: dict[str, bool]
    complete: bool
    failed_wallets: tuple[str, ...]


@dataclass
class _EvidenceAccumulator:
    edges: list[CreatorFundingEdge] = field(default_factory=list)
    direct_hit: bool = False
    multi_hop_hit: bool = False
    service_wallet_path: bool = False
    matched_wallet: str | None = None
    source_seed_wallet: str | None = None
    min_hop_distance: int | None = None
    max_observed_amount_lamports: int | None = None
    material_edge_signature: str | None = None
    material_edge_slot: int | None = None
    material_edge_block_time: datetime | None = None
    action_direct_edge_is_service: bool = False
    budget_skipped_wallets: list[str] = field(default_factory=list)


class CreatorFundingProbeEngine:
    """Run one bounded creator-funding probe.

    Args:
        wallet_client: Helius Wallet API compatible client.
        blacklist_lookup: DAL/protocol for active blacklist membership checks.
        probe_config: Traversal and provider budgets.
        policy_config: Active evidence contract identity.
        static_service_wallets: Static service/exchange wallet taxonomy.
    """

    def __init__(
        self,
        *,
        wallet_client: CreatorFundingWalletClient,
        blacklist_lookup: CreatorFundingBlacklistLookup,
        probe_config: CreatorFundingProbeConfig,
        policy_config: CreatorFundingPolicyConfig,
        static_service_wallets: Sequence[str] = (),
        transfer_provider: WalletTransferProvider | None = None,
    ) -> None:
        """Initialize the probe engine."""
        self._wallet_client = wallet_client
        self._transfer_provider = transfer_provider or WalletApiTransferProvider(
            cast(WalletApiTransferClient, wallet_client)
        )
        if self._transfer_provider.backend != probe_config.transfer_backend:
            raise ValueError(
                "transfer_provider backend does not match probe config "
                f"({self._transfer_provider.backend} != "
                f"{probe_config.transfer_backend})"
            )
        self._blacklist_lookup = blacklist_lookup
        self._probe_config = probe_config
        self._policy_config = policy_config
        self._static_service_wallets = {
            wallet.strip() for wallet in static_service_wallets if wallet.strip()
        }

    async def probe_job(
        self,
        job: CreatorFundingProbeJob,
    ) -> CreatorFundingProbeOutput:
        """Probe one claimed job and return DAL-ready evidence.

        Args:
            job: Claimed creator-funding probe job.

        Returns:
            Probe result and normalized edge evidence.
        """
        started_at = datetime.now(tz=UTC)
        launch_boundary = _resolve_launch_boundary(
            job=job,
            lookback_seconds=self._probe_config.pre_launch_lookback_seconds,
        )
        max_hops = min(max(0, self._probe_config.max_hops), V1_MAX_HOPS)
        scan_results: dict[str, _WalletScanResult] = {}
        scanned_wallets: set[str] = set()
        budget_exhausted = False

        creator_wallet = job["creator_wallet"]
        creator_scan = await self._scan_wallet(
            wallet=creator_wallet,
            launch_boundary=launch_boundary,
        )
        scan_results[creator_wallet] = creator_scan
        scanned_wallets.add(creator_wallet)

        direct_counterparties = _dedupe_wallets(
            transfer.counterparty_wallet for transfer in creator_scan.transfers
        )
        direct_blacklist_matches = await self._lookup_blacklist(direct_counterparties)
        direct_classification = await self._classify_service_wallets(
            direct_counterparties
        )

        accumulator = _EvidenceAccumulator()
        direct_transfers_by_intermediary: dict[
            str, list[NormalizedCreatorFundingTransfer]
        ] = defaultdict(list)

        for transfer in creator_scan.transfers:
            counterparty = transfer.counterparty_wallet
            is_service_wallet = direct_classification.statuses.get(counterparty, False)
            matched_source_seed = direct_blacklist_matches.get(counterparty)
            if is_service_wallet:
                accumulator.service_wallet_path = True
                self._append_edge(
                    accumulator=accumulator,
                    path_id=f"path-{len(accumulator.edges) + 1}",
                    path_index=0,
                    transfer=transfer,
                    creator_wallet=creator_wallet,
                    pivot_wallet=creator_wallet,
                    hop_distance=1,
                    is_service_wallet=True,
                    matched_source_seed=matched_source_seed,
                )
            if matched_source_seed is not None:
                accumulator.direct_hit = True
                self._record_positive_match(
                    accumulator=accumulator,
                    transfer=transfer,
                    matched_wallet=counterparty,
                    source_seed_wallet=matched_source_seed,
                    hop_distance=1,
                    is_service_wallet=is_service_wallet,
                )
                if not is_service_wallet:
                    self._append_edge(
                        accumulator=accumulator,
                        path_id=f"path-{len(accumulator.edges) + 1}",
                        path_index=0,
                        transfer=transfer,
                        creator_wallet=creator_wallet,
                        pivot_wallet=creator_wallet,
                        hop_distance=1,
                        is_service_wallet=False,
                        matched_source_seed=matched_source_seed,
                    )
                continue
            if max_hops >= 2 and not is_service_wallet:
                direct_transfers_by_intermediary[counterparty].append(transfer)

        if max_hops >= 2:
            budget_exhausted = await self._probe_two_hop_paths(
                accumulator=accumulator,
                direct_transfers_by_intermediary=direct_transfers_by_intermediary,
                creator_wallet=creator_wallet,
                launch_boundary=launch_boundary,
                scan_results=scan_results,
                scanned_wallets=scanned_wallets,
            )

        all_wallets_for_classification = _dedupe_wallets(
            edge["counterparty_wallet"] for edge in accumulator.edges
        )
        final_classification = await self._classify_service_wallets(
            all_wallets_for_classification
        )
        self._patch_edge_service_flags(
            accumulator=accumulator,
            classification=final_classification,
        )

        provider_partial = any(
            scan.provider_partial for scan in scan_results.values()
        ) or (not direct_classification.complete and accumulator.direct_hit)
        if _classification_failure_affects_action_path(
            classification=final_classification,
            accumulator=accumulator,
        ):
            provider_partial = True
        budget_exhausted = (
            budget_exhausted
            or any(scan.budget_exhausted for scan in scan_results.values())
            or len(scanned_wallets) > self._probe_config.max_wallets_per_probe
        )
        service_wallet_classification_complete = (
            direct_classification.complete and final_classification.complete
        )
        probe_coverage_complete = (
            all(scan.coverage_complete for scan in scan_results.values())
            and service_wallet_classification_complete
            and not provider_partial
            and not budget_exhausted
        )

        run_status = _classify_run_status(
            budget_exhausted=budget_exhausted,
            provider_partial=provider_partial,
            coverage_complete=probe_coverage_complete,
            service_wallet_classification_complete=(
                service_wallet_classification_complete
            ),
        )
        policy_action_ready = _is_policy_action_ready(
            run_status=run_status,
            accumulator=accumulator,
            service_wallet_classification_complete=(
                service_wallet_classification_complete
            ),
            provider_partial=provider_partial,
            budget_exhausted=budget_exhausted,
        )
        risk_tier = _classify_risk_tier(
            run_status=run_status,
            accumulator=accumulator,
            policy_action_ready=policy_action_ready,
        )

        finished_at = datetime.now(tz=UTC)
        result = _build_probe_result(
            job=job,
            policy_config=self._policy_config,
            launch_boundary=launch_boundary,
            accumulator=accumulator,
            scan_results=scan_results,
            started_at=started_at,
            finished_at=finished_at,
            run_status=run_status,
            risk_tier=risk_tier,
            policy_action_ready=policy_action_ready,
            provider_partial=provider_partial,
            budget_exhausted=budget_exhausted,
            probe_coverage_complete=probe_coverage_complete,
            service_wallet_classification_complete=(
                service_wallet_classification_complete
            ),
            identity_failed_wallets=_dedupe_wallets(
                tuple(direct_classification.failed_wallets)
                + tuple(final_classification.failed_wallets)
            ),
            max_hops_effective=max_hops,
        )
        logger.info(
            "Creator-funding probe completed pool=%s creator=%s status=%s tier=%s "
            "direct_hit=%s two_hop_hit=%s action_ready=%s partial=%s budget=%s",
            job["pool_address"],
            creator_wallet,
            run_status,
            risk_tier,
            accumulator.direct_hit,
            accumulator.multi_hop_hit,
            policy_action_ready,
            provider_partial,
            budget_exhausted,
        )
        return CreatorFundingProbeOutput(
            result=result,
            edges=tuple(accumulator.edges),
        )

    async def _probe_two_hop_paths(
        self,
        *,
        accumulator: _EvidenceAccumulator,
        direct_transfers_by_intermediary: Mapping[
            str, list[NormalizedCreatorFundingTransfer]
        ],
        creator_wallet: str,
        launch_boundary: _LaunchBoundary,
        scan_results: dict[str, _WalletScanResult],
        scanned_wallets: set[str],
    ) -> bool:
        budget_exhausted = False
        remaining_wallet_budget = self._probe_config.max_wallets_per_probe - len(
            scanned_wallets
        )
        intermediaries = _dedupe_wallets(direct_transfers_by_intermediary.keys())
        if remaining_wallet_budget < len(intermediaries):
            budget_exhausted = True
            scan_limit = max(0, remaining_wallet_budget)
            accumulator.budget_skipped_wallets.extend(intermediaries[scan_limit:])
            intermediaries = intermediaries[:scan_limit]

        for intermediary in intermediaries:
            scan = await self._scan_wallet(
                wallet=intermediary,
                launch_boundary=launch_boundary,
            )
            scan_results[intermediary] = scan
            scanned_wallets.add(intermediary)
            upstream_counterparties = _dedupe_wallets(
                transfer.counterparty_wallet for transfer in scan.transfers
            )
            upstream_matches = await self._lookup_blacklist(upstream_counterparties)
            upstream_classification = await self._classify_service_wallets(
                upstream_counterparties
            )

            for direct_transfer in direct_transfers_by_intermediary[intermediary]:
                for upstream_transfer in scan.transfers:
                    if upstream_transfer.block_time > direct_transfer.block_time:
                        continue
                    source_seed_wallet = upstream_matches.get(
                        upstream_transfer.counterparty_wallet
                    )
                    if source_seed_wallet is None:
                        continue
                    accumulator.multi_hop_hit = True
                    source_is_service = upstream_classification.statuses.get(
                        upstream_transfer.counterparty_wallet, False
                    )
                    if source_is_service:
                        accumulator.service_wallet_path = True
                    self._record_positive_match(
                        accumulator=accumulator,
                        transfer=upstream_transfer,
                        matched_wallet=upstream_transfer.counterparty_wallet,
                        source_seed_wallet=source_seed_wallet,
                        hop_distance=2,
                        is_service_wallet=source_is_service,
                    )
                    path_id = f"path-{len(accumulator.edges) + 1}"
                    self._append_edge(
                        accumulator=accumulator,
                        path_id=path_id,
                        path_index=0,
                        transfer=direct_transfer,
                        creator_wallet=creator_wallet,
                        pivot_wallet=creator_wallet,
                        hop_distance=1,
                        is_service_wallet=False,
                        matched_source_seed=None,
                    )
                    self._append_edge(
                        accumulator=accumulator,
                        path_id=path_id,
                        path_index=1,
                        transfer=upstream_transfer,
                        creator_wallet=creator_wallet,
                        pivot_wallet=intermediary,
                        hop_distance=2,
                        is_service_wallet=source_is_service,
                        matched_source_seed=source_seed_wallet,
                    )
        return budget_exhausted

    async def _scan_wallet(
        self,
        *,
        wallet: str,
        launch_boundary: _LaunchBoundary,
    ) -> _WalletScanResult:
        result = _WalletScanResult(wallet=wallet)
        cursor: str | None = None
        seen_cursors: set[str] = set()

        while result.pages_fetched < self._probe_config.max_transfer_pages:
            try:
                page = await self._transfer_provider.fetch_transfers(
                    wallet,
                    limit=self._probe_config.transfer_page_size,
                    cursor=cursor,
                    min_lamports=self._probe_config.min_lamports,
                    direction="in",
                    block_time_gte=int(launch_boundary.coverage_start_time.timestamp()),
                    block_time_lt=int(launch_boundary.launch_time.timestamp()),
                )
            except Exception as exc:
                result.provider_partial = True
                result.completion_reason = f"transfer_fetch_failed:{type(exc).__name__}"
                return result

            result.pages_fetched += 1
            result.transfer_backend = page["backend"]
            result.server_side_amount_filter_applied = page[
                "server_side_amount_filter_applied"
            ]
            result.transfer_retention_window_days = page[
                "transfer_retention_window_days"
            ]
            if not page["pagination_valid"]:
                result.provider_partial = True
                result.completion_reason = "provider_truncated_invalid_pagination"
                return result

            rows = page["data"]
            result.raw_transfer_count += page["raw_rows"]
            result.invalid_filtered_count += page["invalid_rows"]
            for row in rows:
                block_time = _extract_transfer_block_time(row)
                if block_time is not None:
                    result.oldest_seen_block_time = _min_datetime(
                        result.oldest_seen_block_time,
                        block_time,
                    )
                    result.newest_seen_block_time = _max_datetime(
                        result.newest_seen_block_time,
                        block_time,
                    )
                normalized = _normalize_provider_transfer(
                    transfer=row,
                    wallet=wallet,
                    launch_boundary=launch_boundary,
                    min_lamports=self._probe_config.min_lamports,
                )
                if normalized.transfer is not None:
                    if len(result.transfers) >= self._probe_config.max_edges_per_wallet:
                        result.budget_exhausted = True
                        continue
                    result.transfers.append(normalized.transfer)
                    continue
                if normalized.filter_reason == "below_threshold":
                    result.threshold_filtered_count += 1
                elif normalized.filter_reason == "non_sol":
                    result.non_sol_filtered_count += 1
                elif normalized.filter_reason == "outbound":
                    result.outbound_filtered_count += 1
                elif normalized.filter_reason == "post_launch":
                    result.post_launch_filtered_count += 1
                elif normalized.filter_reason == "outside_lookback":
                    result.outside_lookback_filtered_count += 1
                else:
                    result.invalid_filtered_count += 1

            if _has_covered_start_boundary(result, launch_boundary):
                result.coverage_complete = True
                result.completion_reason = "covered_lookback_start"
                return result

            if not page["has_more"]:
                result.coverage_complete = True
                result.completion_reason = "provider_exhausted"
                return result

            next_cursor = page.get("next_cursor")
            if not isinstance(next_cursor, str) or not next_cursor.strip():
                result.provider_partial = True
                result.completion_reason = "provider_truncated_missing_cursor"
                return result
            if next_cursor in seen_cursors:
                result.provider_partial = True
                result.completion_reason = "provider_truncated_repeated_cursor"
                return result
            seen_cursors.add(next_cursor)
            cursor = next_cursor

        if not result.coverage_complete:
            result.budget_exhausted = True
            result.completion_reason = "max_transfer_pages"
        return result

    async def _lookup_blacklist(
        self,
        wallets: Sequence[str],
    ) -> dict[str, str]:
        normalized_wallets = _dedupe_wallets(wallets)
        if not normalized_wallets:
            return {}
        return await self._blacklist_lookup.get_blacklist_wallet_source_seeds(
            blacklist_version=self._policy_config.blacklist_version,
            wallets=normalized_wallets,
        )

    async def _classify_service_wallets(
        self,
        wallets: Sequence[str],
    ) -> _ServiceClassification:
        normalized_wallets = _dedupe_wallets(wallets)
        if not normalized_wallets:
            return _ServiceClassification(statuses={}, complete=True, failed_wallets=())

        statuses: dict[str, bool] = {}
        lookup_wallets: list[str] = []
        for wallet in normalized_wallets:
            if wallet in self._static_service_wallets:
                statuses[wallet] = True
            else:
                lookup_wallets.append(wallet)
        if not lookup_wallets:
            return _ServiceClassification(
                statuses=statuses,
                complete=True,
                failed_wallets=(),
            )

        try:
            identities = await self._wallet_client.get_wallet_identities(lookup_wallets)
        except Exception:
            for wallet in lookup_wallets:
                statuses[wallet] = False
            return _ServiceClassification(
                statuses=statuses,
                complete=False,
                failed_wallets=tuple(lookup_wallets),
            )

        for wallet in lookup_wallets:
            statuses[wallet] = _identity_is_service_wallet(identities.get(wallet))
        return _ServiceClassification(
            statuses=statuses,
            complete=True,
            failed_wallets=(),
        )

    def _record_positive_match(
        self,
        *,
        accumulator: _EvidenceAccumulator,
        transfer: NormalizedCreatorFundingTransfer,
        matched_wallet: str,
        source_seed_wallet: str,
        hop_distance: int,
        is_service_wallet: bool,
    ) -> None:
        if hop_distance == 1 and not is_service_wallet:
            if (
                accumulator.min_hop_distance != 1
                or accumulator.max_observed_amount_lamports is None
                or transfer.amount_lamports > accumulator.max_observed_amount_lamports
            ):
                accumulator.matched_wallet = matched_wallet
                accumulator.source_seed_wallet = source_seed_wallet
                accumulator.min_hop_distance = 1
                accumulator.max_observed_amount_lamports = transfer.amount_lamports
                accumulator.material_edge_signature = transfer.signature
                accumulator.material_edge_slot = transfer.slot
                accumulator.material_edge_block_time = transfer.block_time
            return

        if accumulator.min_hop_distance == 1:
            return

        if accumulator.matched_wallet is None or (
            accumulator.min_hop_distance is not None
            and hop_distance < accumulator.min_hop_distance
        ):
            accumulator.matched_wallet = matched_wallet
            accumulator.source_seed_wallet = source_seed_wallet
            accumulator.min_hop_distance = hop_distance
        if (
            accumulator.max_observed_amount_lamports is None
            or transfer.amount_lamports > accumulator.max_observed_amount_lamports
        ):
            accumulator.max_observed_amount_lamports = transfer.amount_lamports
        if hop_distance == 1 and not is_service_wallet:
            accumulator.material_edge_signature = transfer.signature
            accumulator.material_edge_slot = transfer.slot
            accumulator.material_edge_block_time = transfer.block_time
        if hop_distance == 1 and is_service_wallet:
            accumulator.action_direct_edge_is_service = True

    def _append_edge(
        self,
        *,
        accumulator: _EvidenceAccumulator,
        path_id: str,
        path_index: int,
        transfer: NormalizedCreatorFundingTransfer,
        creator_wallet: str,
        pivot_wallet: str,
        hop_distance: int,
        is_service_wallet: bool,
        matched_source_seed: str | None,
    ) -> None:
        accumulator.edges.append(
            {
                "edge_index": len(accumulator.edges),
                "path_id": path_id,
                "path_index": path_index,
                "observed_wallet": transfer.observed_wallet,
                "pivot_wallet": pivot_wallet,
                "from_wallet": transfer.from_wallet,
                "to_wallet": transfer.to_wallet,
                "counterparty_wallet": transfer.counterparty_wallet,
                "direction_relative_to_creator": "inbound",
                "graph_direction": "inbound_upstream",
                "hop_distance": hop_distance,
                "amount_lamports": transfer.amount_lamports,
                "signature": transfer.signature,
                "slot": transfer.slot,
                "block_time": transfer.block_time,
                "mint": transfer.mint,
                "symbol": transfer.symbol,
                "is_service_wallet": is_service_wallet,
                "matched_blacklist_wallet": matched_source_seed is not None,
                "matched_source_seed_wallet": matched_source_seed,
                "edge_meta": {
                    "creator_wallet": creator_wallet,
                    "evidence_mode": "creator_funding_ws2",
                },
            }
        )

    def _patch_edge_service_flags(
        self,
        *,
        accumulator: _EvidenceAccumulator,
        classification: _ServiceClassification,
    ) -> None:
        for edge in accumulator.edges:
            wallet = edge["counterparty_wallet"]
            if classification.statuses.get(wallet, False):
                edge["is_service_wallet"] = True
                accumulator.service_wallet_path = True


def build_failed_probe_output(
    *,
    job: CreatorFundingProbeJob,
    policy_config: CreatorFundingPolicyConfig,
    probe_config: CreatorFundingProbeConfig,
    started_at: datetime,
    error: str,
) -> CreatorFundingProbeOutput:
    """Return a failed, unknown-tier output after a probe exception.

    Args:
        job: Claimed job that failed.
        policy_config: Active policy identity.
        probe_config: Probe config used for launch lookback.
        started_at: Probe start timestamp.
        error: Redacted failure message.

    Returns:
        Failed result and no edges.
    """
    launch_boundary = _resolve_launch_boundary(
        job=job,
        lookback_seconds=probe_config.pre_launch_lookback_seconds,
    )
    finished_at = datetime.now(tz=UTC)
    result: CreatorFundingProbeResult = {
        "job_id": job["job_id"],
        "pool_address": job["pool_address"],
        "creator_wallet": job["creator_wallet"],
        "blacklist_version": policy_config.blacklist_version,
        "blacklist_snapshot_hash": policy_config.blacklist_snapshot_hash,
        "trigger_contract_version": policy_config.trigger_contract_version,
        "probe_contract_version": policy_config.probe_contract_version,
        "policy_contract_version": policy_config.policy_contract_version,
        "service_wallet_set_version": policy_config.service_wallet_set_version,
        "attempt_number": job["attempt_count"],
        "run_status": "failed",
        "risk_tier": "unknown",
        "policy_action_ready": False,
        "action_reason": error[:500],
        "direct_inbound_blacklist_hit": False,
        "multi_hop_inbound_blacklist_hit": False,
        "service_wallet_path": False,
        "service_wallet_classification_complete": False,
        "provider_partial": True,
        "budget_exhausted": False,
        "probe_coverage_complete": False,
        "pre_launch_only": True,
        "coverage_start_time": launch_boundary.coverage_start_time,
        "coverage_end_time": launch_boundary.launch_time,
        "pages_fetched": 0,
        "wallets_scanned": 0,
        "skipped_wallet_count": 1,
        "started_at": started_at,
        "finished_at": finished_at,
        "meta": {
            "probe_meta_version": PROBE_META_VERSION,
            "timestamp_source": launch_boundary.timestamp_source,
            "error": error[:500],
            "metrics_mode": "logs_only_ws2",
        },
    }
    return CreatorFundingProbeOutput(result=result, edges=())


def _build_probe_result(
    *,
    job: CreatorFundingProbeJob,
    policy_config: CreatorFundingPolicyConfig,
    launch_boundary: _LaunchBoundary,
    accumulator: _EvidenceAccumulator,
    scan_results: Mapping[str, _WalletScanResult],
    started_at: datetime,
    finished_at: datetime,
    run_status: CreatorFundingRunStatus,
    risk_tier: CreatorFundingRiskTier,
    policy_action_ready: bool,
    provider_partial: bool,
    budget_exhausted: bool,
    probe_coverage_complete: bool,
    service_wallet_classification_complete: bool,
    identity_failed_wallets: Sequence[str],
    max_hops_effective: int,
) -> CreatorFundingProbeResult:
    oldest_seen = _min_datetime(
        *[
            scan.oldest_seen_block_time
            for scan in scan_results.values()
            if scan.oldest_seen_block_time is not None
        ]
    )
    newest_seen = _max_datetime(
        *[
            scan.newest_seen_block_time
            for scan in scan_results.values()
            if scan.newest_seen_block_time is not None
        ]
    )
    positive_evidence = accumulator.direct_hit or accumulator.multi_hop_hit
    if policy_action_ready:
        action_reason = "direct_prelaunch_inbound_blacklist"
    elif positive_evidence:
        action_reason = "not_action_ready"
    else:
        action_reason = "none"
    result: CreatorFundingProbeResult = {
        "job_id": job["job_id"],
        "pool_address": job["pool_address"],
        "creator_wallet": job["creator_wallet"],
        "blacklist_version": policy_config.blacklist_version,
        "blacklist_snapshot_hash": policy_config.blacklist_snapshot_hash,
        "trigger_contract_version": policy_config.trigger_contract_version,
        "probe_contract_version": policy_config.probe_contract_version,
        "policy_contract_version": policy_config.policy_contract_version,
        "service_wallet_set_version": policy_config.service_wallet_set_version,
        "attempt_number": job["attempt_count"],
        "run_status": run_status,
        "risk_tier": risk_tier,
        "policy_action_ready": policy_action_ready,
        "action_reason": action_reason,
        "direct_inbound_blacklist_hit": accumulator.direct_hit,
        "multi_hop_inbound_blacklist_hit": accumulator.multi_hop_hit,
        "service_wallet_path": accumulator.service_wallet_path,
        "service_wallet_classification_complete": (
            service_wallet_classification_complete
        ),
        "provider_partial": provider_partial,
        "budget_exhausted": budget_exhausted,
        "probe_coverage_complete": probe_coverage_complete,
        "pre_launch_only": True,
        "matched_wallet": accumulator.matched_wallet,
        "source_seed_wallet": accumulator.source_seed_wallet,
        "min_hop_distance": accumulator.min_hop_distance,
        "max_observed_amount_lamports": accumulator.max_observed_amount_lamports,
        "material_edge_signature": accumulator.material_edge_signature,
        "material_edge_slot": accumulator.material_edge_slot,
        "material_edge_block_time": accumulator.material_edge_block_time,
        "coverage_start_time": launch_boundary.coverage_start_time,
        "coverage_end_time": launch_boundary.launch_time,
        "oldest_seen_block_time": oldest_seen,
        "newest_seen_block_time": newest_seen,
        "pages_fetched": sum(scan.pages_fetched for scan in scan_results.values()),
        "wallets_scanned": len(scan_results),
        "skipped_wallet_count": sum(
            1 for scan in scan_results.values() if scan.provider_partial
        )
        + len(accumulator.budget_skipped_wallets),
        "started_at": started_at,
        "finished_at": finished_at,
        "meta": {
            "probe_meta_version": PROBE_META_VERSION,
            "timestamp_source": launch_boundary.timestamp_source,
            "coverage_by_wallet": {
                wallet: _scan_meta(scan) for wallet, scan in scan_results.items()
            },
            "identity_failed_wallets": list(identity_failed_wallets),
            "budget_skipped_wallets": list(accumulator.budget_skipped_wallets),
            "max_hops_effective": max_hops_effective,
            "metrics_mode": "logs_only_ws2",
        },
    }
    return result


def _classify_run_status(
    *,
    budget_exhausted: bool,
    provider_partial: bool,
    coverage_complete: bool,
    service_wallet_classification_complete: bool,
) -> CreatorFundingRunStatus:
    if budget_exhausted:
        return "budget_exhausted"
    if (
        provider_partial
        or not coverage_complete
        or not service_wallet_classification_complete
    ):
        return "partial"
    return "completed"


def _classify_risk_tier(
    *,
    run_status: CreatorFundingRunStatus,
    accumulator: _EvidenceAccumulator,
    policy_action_ready: bool,
) -> CreatorFundingRiskTier:
    if run_status != "completed":
        return "unknown"
    if policy_action_ready:
        return "critical"
    if accumulator.direct_hit:
        return "high"
    if accumulator.multi_hop_hit:
        return "medium"
    if accumulator.service_wallet_path:
        return "low"
    return "none"


def _is_policy_action_ready(
    *,
    run_status: CreatorFundingRunStatus,
    accumulator: _EvidenceAccumulator,
    service_wallet_classification_complete: bool,
    provider_partial: bool,
    budget_exhausted: bool,
) -> bool:
    return (
        run_status == "completed"
        and accumulator.direct_hit
        and not accumulator.service_wallet_path
        and service_wallet_classification_complete
        and not provider_partial
        and not budget_exhausted
        and accumulator.matched_wallet is not None
        and accumulator.min_hop_distance == 1
        and accumulator.max_observed_amount_lamports is not None
        and accumulator.material_edge_signature is not None
        and accumulator.material_edge_slot is not None
        and accumulator.material_edge_block_time is not None
    )


def _classification_failure_affects_action_path(
    *,
    classification: _ServiceClassification,
    accumulator: _EvidenceAccumulator,
) -> bool:
    if classification.complete or not accumulator.direct_hit:
        return False
    failed_wallets = set(classification.failed_wallets)
    if (
        accumulator.min_hop_distance == 1
        and accumulator.matched_wallet in failed_wallets
    ):
        return True
    return any(
        edge["hop_distance"] == 1
        and edge["matched_blacklist_wallet"]
        and edge["counterparty_wallet"] in failed_wallets
        for edge in accumulator.edges
    )


def _normalize_provider_transfer(
    *,
    transfer: NormalizedWalletTransfer,
    wallet: str,
    launch_boundary: _LaunchBoundary,
    min_lamports: int,
) -> _TransferNormalization:
    direction = transfer["direction"]
    if direction == "out":
        return _TransferNormalization(transfer=None, filter_reason="outbound")
    if direction != "in":
        return _TransferNormalization(transfer=None, filter_reason="invalid")

    counterparty = transfer["counterparty"].strip()
    if not counterparty or counterparty == wallet:
        return _TransferNormalization(transfer=None, filter_reason="invalid")

    mint = _optional_str(transfer.get("mint"))
    symbol = _optional_str(transfer.get("symbol"))
    if mint not in SOL_TRANSFER_MINTS:
        return _TransferNormalization(transfer=None, filter_reason="non_sol")

    try:
        amount_lamports = int(transfer["amountRaw"])
    except ValueError:
        return _TransferNormalization(transfer=None, filter_reason="invalid")
    if amount_lamports < min_lamports:
        return _TransferNormalization(transfer=None, filter_reason="below_threshold")

    block_time = _extract_transfer_block_time(transfer)
    if block_time is None:
        return _TransferNormalization(transfer=None, filter_reason="invalid")
    if block_time >= launch_boundary.launch_time:
        return _TransferNormalization(transfer=None, filter_reason="post_launch")
    if block_time < launch_boundary.coverage_start_time:
        return _TransferNormalization(transfer=None, filter_reason="outside_lookback")

    return _TransferNormalization(
        transfer=NormalizedCreatorFundingTransfer(
            observed_wallet=wallet,
            from_wallet=counterparty,
            to_wallet=wallet,
            counterparty_wallet=counterparty,
            amount_lamports=amount_lamports,
            signature=transfer["signature"],
            slot=transfer["slot"],
            block_time=block_time,
            mint=mint,
            symbol=symbol,
        ),
        filter_reason=None,
    )


def _resolve_launch_boundary(
    *,
    job: CreatorFundingProbeJob,
    lookback_seconds: int,
) -> _LaunchBoundary:
    trigger_meta = job.get("trigger_meta") or {}
    launch_time = _parse_datetime(trigger_meta.get("launch_time"))
    timestamp_source = "trigger_meta.launch_time"
    if launch_time is None:
        launch_time = _parse_datetime(trigger_meta.get("discovered_at"))
        timestamp_source = "trigger_meta.discovered_at"
    if launch_time is None:
        launch_time = _ensure_utc(job["created_at"])
        timestamp_source = "creator_funding_probe_jobs.created_at"
    bounded_lookback_seconds = max(1, int(lookback_seconds))
    return _LaunchBoundary(
        launch_time=launch_time,
        coverage_start_time=launch_time - timedelta(seconds=bounded_lookback_seconds),
        timestamp_source=str(trigger_meta.get("timestamp_source") or timestamp_source),
    )


def _extract_transfer_block_time(
    transfer: NormalizedWalletTransfer,
) -> datetime | None:
    timestamp = transfer["timestamp"]
    try:
        unix_seconds = int(str(timestamp).strip())
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(unix_seconds, tz=UTC)


def _has_covered_start_boundary(
    scan: _WalletScanResult,
    launch_boundary: _LaunchBoundary,
) -> bool:
    return (
        scan.oldest_seen_block_time is not None
        and scan.oldest_seen_block_time <= launch_boundary.coverage_start_time
    )


def _identity_is_service_wallet(identity: WalletIdentityResponse | None) -> bool:
    if identity is None:
        return False
    text_values: list[str] = []
    for field_name in ("type", "category", "name"):
        value = identity.get(field_name)
        if isinstance(value, str):
            text_values.append(value.lower())
    tags = identity.get("tags", [])
    if isinstance(tags, list):
        text_values.extend(str(tag).lower() for tag in tags)
    service_markers = (
        "centralized exchange",
        "exchange",
        "cex",
        "service",
        "router",
        "custody",
        "custodian",
        "market maker",
    )
    return any(marker in value for value in text_values for marker in service_markers)


def _scan_meta(scan: _WalletScanResult) -> dict[str, object]:
    return {
        "pages_fetched": scan.pages_fetched,
        "raw_transfer_count": scan.raw_transfer_count,
        "qualifying_transfer_count": len(scan.transfers),
        "threshold_filtered_count": scan.threshold_filtered_count,
        "non_sol_filtered_count": scan.non_sol_filtered_count,
        "invalid_filtered_count": scan.invalid_filtered_count,
        "outbound_filtered_count": scan.outbound_filtered_count,
        "post_launch_filtered_count": scan.post_launch_filtered_count,
        "outside_lookback_filtered_count": scan.outside_lookback_filtered_count,
        "coverage_complete": scan.coverage_complete,
        "provider_partial": scan.provider_partial,
        "budget_exhausted": scan.budget_exhausted,
        "completion_reason": scan.completion_reason,
        "transfer_backend": scan.transfer_backend,
        "server_side_amount_filter_applied": scan.server_side_amount_filter_applied,
        "transfer_retention_window_days": scan.transfer_retention_window_days,
        "oldest_seen_block_time": _datetime_to_iso(scan.oldest_seen_block_time),
        "newest_seen_block_time": _datetime_to_iso(scan.newest_seen_block_time),
    }


def _dedupe_wallets(wallets: Iterable[object] | object) -> tuple[str, ...]:
    seen: set[str] = set()
    ordered: list[str] = []
    if not isinstance(wallets, Iterable) or isinstance(wallets, str):
        return ()
    for wallet in wallets:
        cleaned = str(wallet).strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        ordered.append(cleaned)
    return tuple(ordered)


def _parse_datetime(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return _ensure_utc(value)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        normalized = value.strip().replace("Z", "+00:00")
        return _ensure_utc(datetime.fromisoformat(normalized))
    except ValueError:
        return None


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(str(value).strip())
    except ValueError:
        return None


def _datetime_to_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return _ensure_utc(value).isoformat()


def _min_datetime(*values: datetime | None) -> datetime | None:
    present = [value for value in values if value is not None]
    if not present:
        return None
    return min(present)


def _max_datetime(*values: datetime | None) -> datetime | None:
    present = [value for value in values if value is not None]
    if not present:
        return None
    return max(present)
