"""Offline scam-blacklist builder for Workstream B."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import os
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_DOWN
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Literal, Optional, Protocol, Sequence, cast

from helios.constants import SOL_TRANSFER_MINTS
from helios.providers.helius_client import (
    WalletIdentityResponse,
)
from helios.scam_gate.cex_wallets import (
    load_static_exchange_wallets as load_static_exchange_wallet_snapshots,
)
from helios.scam_gate.transfer_providers import (
    GET_TRANSFERS_BY_ADDRESS_RETENTION_DAYS,
    TransferBackend,
    WalletApiTransferClient,
    WalletApiTransferProvider,
    WalletTransferProvider,
    build_transfer_query_filters,
    parse_transfer_backend,
)

if TYPE_CHECKING:
    from helios.scam_gate.storage import BlacklistStorageWriteResult


PropagationDirection = Literal["seed", "upstream", "downstream"]
BuildRunStatus = Literal["completed", "budget_exhausted"]
TransferEdgeStatus = Literal[
    "expanded",
    "known_pruned",
    "exchange_terminated",
    "hop_limit_terminal",
]
ProgressEvent = Literal[
    "run_started",
    "resumed",
    "seed_started",
    "seed_completed",
    "wallet_processed",
    "wallet_skipped",
    "checkpoint_written",
    "budget_hit",
    "run_completed",
]

LAMPORTS_PER_SOL = Decimal("1000000000")
CHECKPOINT_FORMAT_VERSION = 1
SEED_COLUMNS = ("wallet_address", "address", "wallet", "seed_wallet")
PROVENANCE_DIRECTION_PRIORITY: dict[PropagationDirection, int] = {
    "seed": 0,
    "upstream": 1,
    "downstream": 2,
}


@dataclass(frozen=True)
class ScamBlacklistBuilderConfig:
    """Configuration for the offline blacklist builder.

    Args:
        blacklist_version: Version string to stamp onto all output rows.
        max_hops: Maximum number of graph hops to follow from each seed wallet.
        min_sol: Minimum SOL transfer threshold for propagation.
        transfer_backend: Transfer-history backend for graph expansion.
        max_transfer_pages: Maximum Wallet API transfer pages to fetch per wallet.
        transfer_page_size: Transfer page size requested from Helius.
        max_total_wallets: Optional hard stop for total blacklist wallet count.
        max_wallets_per_seed: Optional hard stop for one seed's blacklist size.
        max_edges_per_wallet: Optional cap on qualifying counterparties to follow
            from a single wallet after filtering and de-duplication.
        skip_known_wallet_expansion: Whether wallets from the known-wallet set
            should be included for audit/provenance but not expanded downstream.
    """

    blacklist_version: str
    max_hops: int
    min_sol: Decimal
    transfer_backend: TransferBackend = "wallet-api"
    max_transfer_pages: int = 20
    transfer_page_size: int = 100
    max_total_wallets: int | None = None
    max_wallets_per_seed: int | None = None
    max_edges_per_wallet: int | None = None
    skip_known_wallet_expansion: bool = False

    def __post_init__(self) -> None:
        """Validate the builder configuration."""
        if not self.blacklist_version.strip():
            raise ValueError("blacklist_version must not be empty")
        if self.max_hops < 0:
            raise ValueError("max_hops must be >= 0")
        if self.min_sol <= 0:
            raise ValueError("min_sol must be > 0")
        parse_transfer_backend(self.transfer_backend)
        if self.max_transfer_pages <= 0:
            raise ValueError("max_transfer_pages must be > 0")
        if not 1 <= self.transfer_page_size <= 100:
            raise ValueError("transfer_page_size must be between 1 and 100")
        if self.max_total_wallets is not None and self.max_total_wallets <= 0:
            raise ValueError("max_total_wallets must be > 0 when provided")
        if self.max_wallets_per_seed is not None and self.max_wallets_per_seed <= 0:
            raise ValueError("max_wallets_per_seed must be > 0 when provided")
        if self.max_edges_per_wallet is not None and self.max_edges_per_wallet <= 0:
            raise ValueError("max_edges_per_wallet must be > 0 when provided")

    @property
    def min_lamports(self) -> int:
        """Return the configured SOL threshold in lamports."""
        return int((self.min_sol * LAMPORTS_PER_SOL).to_integral_value(ROUND_DOWN))

    @property
    def transfer_query_filters(self) -> dict[str, object]:
        """Return the effective transfer-query filter contract."""
        return build_transfer_query_filters(
            backend=self.transfer_backend,
            min_lamports=self.min_lamports,
            direction="any",
        )


@dataclass(frozen=True)
class ScamBlacklistRuntimeConfig:
    """Runtime-only controls for long-running blacklist builds."""

    checkpoint_path: Path | None = None
    resume_from: Path | None = None
    checkpoint_interval_seconds: int = 30
    progress_callback: Callable[["BlacklistProgressSnapshot"], None] | None = None

    def __post_init__(self) -> None:
        """Validate runtime-only configuration."""
        if self.checkpoint_interval_seconds <= 0:
            raise ValueError("checkpoint_interval_seconds must be > 0")


@dataclass(frozen=True)
class BlacklistProvenanceRow:
    """One provenance row for the blacklist output tables.

    Args:
        wallet_address: Wallet included in the blacklist.
        source_seed_wallet: Seed wallet from which this wallet was reached.
        hop_distance: Minimum hop distance from the seed.
        propagation_direction: How the wallet was first reached.
    """

    wallet_address: str
    source_seed_wallet: str
    hop_distance: int
    propagation_direction: PropagationDirection


@dataclass(frozen=True)
class BlacklistTransferEdgeRow:
    """One accepted transfer edge used by the offline blacklist traversal.

    Args:
        source_seed_wallet: Seed wallet whose traversal observed the edge.
        expanded_wallet: Wallet whose transfers were fetched and expanded.
        expanded_wallet_hop: Hop distance of `expanded_wallet` from the seed.
        counterparty_wallet: Counterparty reached by the transfer edge.
        counterparty_hop: Hop distance assigned to the counterparty.
        propagation_direction: Traversal direction from the expanded wallet.
        transfer_direction_relative_to_expanded_wallet: Raw transfer direction
            from the expanded wallet's perspective.
        funds_from_wallet: Wallet that sent funds in the observed transfer.
        funds_to_wallet: Wallet that received funds in the observed transfer.
        amount_raw: Raw token amount from the provider row.
        decimals: Token decimals from the provider row.
        mint: Token mint from the provider row.
        signature: Transaction signature when available.
        slot: Slot when available.
        timestamp: Unix timestamp when available.
        backend: Transfer-history backend that produced the row.
        edge_status: How traversal handled the counterparty.
        counterparty_exchange: Whether the counterparty terminated as exchange.
    """

    source_seed_wallet: str
    expanded_wallet: str
    expanded_wallet_hop: int
    counterparty_wallet: str
    counterparty_hop: int
    propagation_direction: Literal["upstream", "downstream"]
    transfer_direction_relative_to_expanded_wallet: Literal["in", "out"]
    funds_from_wallet: str
    funds_to_wallet: str
    amount_raw: str
    decimals: int
    mint: str
    signature: str | None
    slot: int | None
    timestamp: int | None
    backend: TransferBackend
    edge_status: TransferEdgeStatus
    counterparty_exchange: bool


@dataclass(frozen=True)
class SeedBuildStats:
    """Per-seed traversal summary for operator tuning."""

    seed_wallet: str
    blacklist_wallets: int
    exchange_terminations: int
    transfers_examined: int
    qualifying_sol_transfers: int
    threshold_filtered_transfers: int
    non_sol_filtered_transfers: int
    invalid_filtered_transfers: int
    pages_fetched: int
    max_queue_depth: int
    edges_trimmed_by_wallet_cap: int
    transfer_fetch_failures: int
    known_wallet_expansion_prunes: int = 0


@dataclass(frozen=True)
class HopGrowthStat:
    """Per-hop aggregate graph expansion summary."""

    hop_distance: int
    discovered_wallets: int
    exchange_terminations: int


@dataclass(frozen=True)
class BlacklistBudgetStop:
    """Details about a clean stop caused by a hard run budget."""

    budget_name: Literal["max_total_wallets", "max_wallets_per_seed"]
    limit: int
    observed: int
    seed_wallet: str
    wallet_address: str
    hop_distance: int


@dataclass(frozen=True)
class BlacklistProgressSnapshot:
    """A best-effort console progress snapshot for long-running builds."""

    event: ProgressEvent
    message: str
    current_seed: str | None
    current_seed_number: int
    total_seeds: int
    current_wallet: str | None
    current_hop: int | None
    queue_depth: int
    current_seed_wallets: int
    total_blacklist_wallets: int
    exchange_terminations: int
    transfers_examined: int
    qualifying_sol_transfers: int
    threshold_filtered_transfers: int
    non_sol_filtered_transfers: int
    invalid_filtered_transfers: int
    pages_fetched: int
    edges_trimmed_by_wallet_cap: int
    transfer_fetch_failures: int
    checkpoints_written: int
    elapsed_seconds: float
    run_status: BuildRunStatus | Literal["running"]
    checkpoint_path: str | None = None
    last_checkpoint_age_seconds: float | None = None
    transfer_backend: TransferBackend = "wallet-api"
    server_side_amount_filter_applied: bool = False
    transfer_retention_window_days: int | None = None
    known_wallet_expansion_prunes: int = 0


@dataclass(frozen=True)
class BlacklistBuildResult:
    """The deterministic output of one blacklist build.

    Args:
        blacklist_version: Version applied to all output rows.
        seed_wallets: Seed wallets consumed from the CSV input.
        blacklist_wallets: Unique wallets to insert into `scam_blacklist`.
        provenance_rows: Rows to insert into `scam_blacklist_provenance`.
        transfer_edge_rows: Transfer edges accepted by offline traversal for
            graph/audit exports.
        static_exchange_wallets: Static exchange-wallet set loaded from TOML.
        discovered_exchange_wallets: Exchange wallets identified during the run.
        exchange_terminations: Number of branches terminated at an exchange.
        transfers_examined: Raw transfer rows fetched from Helius.
        qualifying_sol_transfers: SOL transfer rows that met the threshold.
        identity_lookup_failures: Wallet-identity lookup failures encountered
            during exchange classification.
        pages_fetched: Wallet-transfer pages fetched from Helius.
        threshold_filtered_transfers: Rows filtered out because they were below
            the configured SOL threshold.
        non_sol_filtered_transfers: Rows filtered out because they were not SOL.
        invalid_filtered_transfers: Rows filtered out due to malformed or
            unusable transfer shapes.
        edges_trimmed_by_wallet_cap: Qualifying edges dropped by the per-wallet
            edge cap, when configured.
        transfer_fetch_failures: Wallet-transfer fetch failures that were
            skipped so the run could continue.
        seed_stats: Per-seed traversal summaries.
        hop_growth: Aggregate per-hop growth statistics.
        run_status: Whether the build completed or stopped at a hard budget.
        budget_stop: Optional details about the hard budget that stopped the run.
        resumed_from_checkpoint: Whether this build resumed from a checkpoint.
        checkpoint_path: Checkpoint file used/written for this run, if any.
        checkpoints_written: Number of checkpoint writes performed.
        transfer_backend: Transfer-history backend used for graph expansion.
        server_side_amount_filter_applied: Whether amount filtering was pushed
            to the Helius backend.
        transfer_retention_window_days: Provider retention window when known.
        skip_known_wallet_expansion: Whether known-wallet expansion pruning was
            active for the run.
        known_wallets_count: Number of known wallets loaded for pruning.
        known_wallets_hash: Deterministic hash of the known-wallet set.
        known_wallet_expansion_prunes: Number of known-wallet expansions pruned.
    """

    blacklist_version: str
    seed_wallets: tuple[str, ...]
    blacklist_wallets: tuple[str, ...]
    provenance_rows: tuple[BlacklistProvenanceRow, ...]
    static_exchange_wallets: tuple[str, ...]
    discovered_exchange_wallets: tuple[str, ...]
    exchange_terminations: int
    transfers_examined: int
    qualifying_sol_transfers: int
    identity_lookup_failures: int
    transfer_edge_rows: tuple[BlacklistTransferEdgeRow, ...] = ()
    pages_fetched: int = 0
    threshold_filtered_transfers: int = 0
    non_sol_filtered_transfers: int = 0
    invalid_filtered_transfers: int = 0
    edges_trimmed_by_wallet_cap: int = 0
    transfer_fetch_failures: int = 0
    seed_stats: tuple[SeedBuildStats, ...] = ()
    hop_growth: tuple[HopGrowthStat, ...] = ()
    run_status: BuildRunStatus = "completed"
    budget_stop: Optional[BlacklistBudgetStop] = None
    resumed_from_checkpoint: bool = False
    checkpoint_path: str | None = None
    checkpoints_written: int = 0
    transfer_backend: TransferBackend = "wallet-api"
    server_side_amount_filter_applied: bool = False
    transfer_retention_window_days: int | None = None
    transfer_query_filters: dict[str, object] = field(default_factory=dict)
    skip_known_wallet_expansion: bool = False
    known_wallets_count: int = 0
    known_wallets_hash: str = ""
    known_wallet_expansion_prunes: int = 0


@dataclass(frozen=True)
class BlacklistRunResult:
    """The build result plus optional write outcome."""

    build_result: BlacklistBuildResult
    wrote_to_db: bool
    write_result: Optional["BlacklistStorageWriteResult"] = None
    db_write_skipped_reason: str | None = None


class WalletIdentityLookupError(RuntimeError):
    """Raised when exchange termination cannot be decided safely."""


@dataclass(frozen=True)
class _TraversalState:
    wallet_address: str
    hop_distance: int


@dataclass(frozen=True)
class _ResolvedTransfer:
    counterparty: str
    propagation_direction: Literal["upstream", "downstream"]
    transfer_direction_relative_to_expanded_wallet: Literal["in", "out"]
    funds_from_wallet: str
    funds_to_wallet: str
    amount_raw: str
    decimals: int
    mint: str
    signature: str | None
    slot: int | None
    timestamp: int | None
    backend: TransferBackend


@dataclass(frozen=True)
class _TransferResolution:
    transfer: _ResolvedTransfer | None
    filter_reason: Literal["non_sol", "below_threshold", "invalid"] | None = None


@dataclass(frozen=True)
class _FetchedWalletTransfers:
    transfers: tuple[_ResolvedTransfer, ...]
    raw_transfer_count: int
    qualifying_transfer_count: int
    threshold_filtered_transfer_count: int
    non_sol_filtered_transfer_count: int
    invalid_filtered_transfer_count: int
    pages_fetched: int


EMPTY_FETCHED_WALLET_TRANSFERS = _FetchedWalletTransfers(
    transfers=(),
    raw_transfer_count=0,
    qualifying_transfer_count=0,
    threshold_filtered_transfer_count=0,
    non_sol_filtered_transfer_count=0,
    invalid_filtered_transfer_count=0,
    pages_fetched=0,
)


@dataclass
class _MutableSeedStats:
    blacklist_wallets: int = 0
    exchange_terminations: int = 0
    transfers_examined: int = 0
    qualifying_sol_transfers: int = 0
    threshold_filtered_transfers: int = 0
    non_sol_filtered_transfers: int = 0
    invalid_filtered_transfers: int = 0
    pages_fetched: int = 0
    max_queue_depth: int = 0
    edges_trimmed_by_wallet_cap: int = 0
    transfer_fetch_failures: int = 0
    known_wallet_expansion_prunes: int = 0


@dataclass
class _MutableHopGrowthStat:
    discovered_wallets: int = 0
    exchange_terminations: int = 0


@dataclass
class _MutableRunState:
    seed_wallets: tuple[str, ...]
    current_seed_index: int = 0
    current_seed_wallet: str | None = None
    current_seed_queue: deque[_TraversalState] = field(default_factory=deque)
    current_seed_visited_wallets: set[str] = field(default_factory=set)
    blacklist_wallets: set[str] = field(default_factory=set)
    provenance_rows: dict[tuple[str, str], BlacklistProvenanceRow] = field(
        default_factory=dict
    )
    transfer_edge_rows: list[BlacklistTransferEdgeRow] = field(default_factory=list)
    exchange_wallets_seen: set[str] = field(default_factory=set)
    exchange_terminations: int = 0
    transfers_examined: int = 0
    qualifying_sol_transfers: int = 0
    threshold_filtered_transfers: int = 0
    non_sol_filtered_transfers: int = 0
    invalid_filtered_transfers: int = 0
    pages_fetched: int = 0
    edges_trimmed_by_wallet_cap: int = 0
    transfer_fetch_failures: int = 0
    seed_stats: dict[str, _MutableSeedStats] = field(default_factory=dict)
    hop_growth: dict[int, _MutableHopGrowthStat] = field(default_factory=dict)
    skipped_transfer_wallets: set[str] = field(default_factory=set)
    known_wallet_expansion_prunes: int = 0
    checkpoints_written: int = 0
    resumed_from_checkpoint: bool = False
    run_status: BuildRunStatus | Literal["running"] = "running"
    budget_stop: BlacklistBudgetStop | None = None
    last_checkpoint_monotonic: float | None = None


class WalletGraphClient(Protocol):
    """Protocol for the Helius identity helpers required by the builder."""

    async def get_wallet_identity(
        self,
        address: str,
    ) -> Optional[WalletIdentityResponse]:
        """Return wallet identity metadata or `None` when no identity exists."""

    async def get_wallet_identities(
        self,
        addresses: Sequence[str],
    ) -> dict[str, Optional[WalletIdentityResponse]]:
        """Return wallet identity metadata keyed by input address."""


class BlacklistStorageProtocol(Protocol):
    """Protocol for the DB writer used by the runner."""

    def write_blacklist_version(
        self,
        *,
        blacklist_version: str,
        memberships: Sequence[str],
        provenance_rows: Sequence[BlacklistProvenanceRow],
        replace_existing: bool,
    ) -> "BlacklistStorageWriteResult":
        """Persist one version of the blacklist."""


class ScamBlacklistBuilder:
    """Build a versioned blacklist from seed wallets and Helius wallet data."""

    def __init__(
        self,
        client: WalletGraphClient,
        config: ScamBlacklistBuilderConfig,
        *,
        static_exchange_wallets: Optional[Iterable[str]] = None,
        known_wallets: Optional[Iterable[str]] = None,
        transfer_provider: WalletTransferProvider | None = None,
    ) -> None:
        """Initialize the blacklist builder."""
        self._client = client
        self._config = config
        self._transfer_provider = transfer_provider or WalletApiTransferProvider(
            cast(WalletApiTransferClient, client)
        )
        if self._transfer_provider.backend != config.transfer_backend:
            raise ValueError(
                "transfer_provider backend does not match builder config "
                f"({self._transfer_provider.backend} != {config.transfer_backend})"
            )
        self._static_exchange_wallets = {
            wallet.strip()
            for wallet in (static_exchange_wallets or [])
            if wallet.strip()
        }
        self._known_wallets = {
            wallet.strip() for wallet in (known_wallets or []) if wallet.strip()
        }
        if self._known_wallets and not self._config.skip_known_wallet_expansion:
            raise ValueError("known_wallets require skip_known_wallet_expansion=True")
        if self._config.skip_known_wallet_expansion and not self._known_wallets:
            raise ValueError(
                "skip_known_wallet_expansion requires at least one known wallet"
            )
        self._known_wallets_hash = _hash_wallets(self._known_wallets)
        self._dynamic_exchange_wallets: set[str] = set()
        self._identity_cache: dict[str, bool] = {}
        self._transfer_cache: dict[str, _FetchedWalletTransfers] = {}
        self._skipped_transfer_wallets: set[str] = set()
        self._identity_lookup_failures = 0

    async def build_from_csv(
        self,
        seeds_path: Path,
        *,
        runtime: ScamBlacklistRuntimeConfig | None = None,
    ) -> BlacklistBuildResult:
        """Load seed wallets from CSV and build the blacklist."""
        seeds = load_seed_wallets(seeds_path)
        return await self.build_from_wallets(seeds, runtime=runtime)

    async def build_from_wallets(
        self,
        seed_wallets: Sequence[str],
        *,
        runtime: ScamBlacklistRuntimeConfig | None = None,
    ) -> BlacklistBuildResult:
        """Build a deterministic blacklist from seed wallets."""
        normalized_seeds = _dedupe_preserve_order(seed_wallets)
        if not normalized_seeds:
            raise ValueError("At least one seed wallet is required")

        self._dynamic_exchange_wallets = set()
        self._identity_cache = {}
        self._transfer_cache = {}
        self._skipped_transfer_wallets = set()
        self._identity_lookup_failures = 0

        runtime_config = runtime or ScamBlacklistRuntimeConfig()
        checkpoint_path = runtime_config.checkpoint_path or runtime_config.resume_from
        start_monotonic = time.monotonic()
        state = self._initialize_run_state(
            tuple(normalized_seeds),
            runtime_config,
        )
        in_flight_wallet: _TraversalState | None = None

        self._emit_progress(
            state=state,
            runtime=runtime_config,
            start_monotonic=start_monotonic,
            checkpoint_path=checkpoint_path,
            event="resumed" if state.resumed_from_checkpoint else "run_started",
            message=(
                "Resumed blacklist build from checkpoint"
                if state.resumed_from_checkpoint
                else "Started blacklist build"
            ),
        )

        try:
            while state.current_seed_index < len(state.seed_wallets) or (
                state.current_seed_wallet is not None
            ):
                if state.current_seed_wallet is None:
                    seed_wallet = state.seed_wallets[state.current_seed_index]
                    self._start_seed(state, seed_wallet)
                    self._emit_progress(
                        state=state,
                        runtime=runtime_config,
                        start_monotonic=start_monotonic,
                        checkpoint_path=checkpoint_path,
                        event="seed_started",
                        message=(
                            "Started seed "
                            f"{state.current_seed_index + 1}/{len(state.seed_wallets)} "
                            f"{seed_wallet}"
                        ),
                    )

                current_seed_wallet = state.current_seed_wallet
                if current_seed_wallet is None:
                    continue
                current_seed_stats = state.seed_stats[current_seed_wallet]

                while state.current_seed_queue:
                    current = state.current_seed_queue.popleft()
                    in_flight_wallet = current
                    if current.hop_distance >= self._config.max_hops:
                        in_flight_wallet = None
                        continue
                    if self._should_prune_known_wallet(current.wallet_address):
                        self._record_known_wallet_expansion_prune(
                            state=state,
                            seed_stats=current_seed_stats,
                        )
                        self._emit_progress(
                            state=state,
                            runtime=runtime_config,
                            start_monotonic=start_monotonic,
                            checkpoint_path=checkpoint_path,
                            event="wallet_processed",
                            message=(
                                "Pruned known wallet expansion "
                                f"{current.wallet_address} at hop "
                                f"{current.hop_distance}"
                            ),
                            current_wallet=current.wallet_address,
                            current_hop=current.hop_distance,
                        )
                        self._maybe_write_checkpoint(
                            state=state,
                            runtime=runtime_config,
                            checkpoint_path=checkpoint_path,
                            force=False,
                            start_monotonic=start_monotonic,
                        )
                        in_flight_wallet = None
                        continue

                    wallet_fetch_was_cached = (
                        current.wallet_address in self._transfer_cache
                    )
                    try:
                        wallet_transfers = await self._fetch_wallet_transfers(
                            current.wallet_address
                        )
                    except Exception as exc:
                        self._record_transfer_fetch_failure(
                            state=state,
                            seed_stats=current_seed_stats,
                            wallet_address=current.wallet_address,
                        )
                        self._emit_progress(
                            state=state,
                            runtime=runtime_config,
                            start_monotonic=start_monotonic,
                            checkpoint_path=checkpoint_path,
                            event="wallet_skipped",
                            message=(
                                "Skipped wallet "
                                f"{current.wallet_address} at hop "
                                f"{current.hop_distance} after transfer fetch failed: "
                                f"{type(exc).__name__}: {exc}"
                            ),
                            current_wallet=current.wallet_address,
                            current_hop=current.hop_distance,
                        )
                        self._maybe_write_checkpoint(
                            state=state,
                            runtime=runtime_config,
                            checkpoint_path=checkpoint_path,
                            force=True,
                            start_monotonic=start_monotonic,
                        )
                        in_flight_wallet = None
                        continue
                    self._record_wallet_fetch_metrics(
                        state=state,
                        seed_stats=current_seed_stats,
                        wallet_transfers=wallet_transfers,
                        was_cached=wallet_fetch_was_cached,
                    )

                    transfers_to_process = wallet_transfers.transfers
                    if self._config.max_edges_per_wallet is not None:
                        transfers_to_process = self._apply_wallet_edge_budget(
                            state=state,
                            seed_stats=current_seed_stats,
                            transfers=transfers_to_process,
                        )

                    candidate_counterparties = [
                        transfer.counterparty
                        for transfer in transfers_to_process
                        if transfer.counterparty
                        and transfer.counterparty != current.wallet_address
                        and transfer.counterparty
                        not in state.current_seed_visited_wallets
                    ]
                    identity_counterparties = [
                        counterparty
                        for counterparty in candidate_counterparties
                        if (
                            counterparty in self._static_exchange_wallets
                            or not self._should_prune_known_wallet(counterparty)
                        )
                    ]
                    counterparty_exchange_status = await self._classify_counterparties(
                        identity_counterparties
                    )

                    for transfer in transfers_to_process:
                        counterparty = transfer.counterparty
                        if not counterparty or counterparty == current.wallet_address:
                            continue
                        if counterparty in state.current_seed_visited_wallets:
                            continue

                        next_hop = current.hop_distance + 1
                        state.current_seed_visited_wallets.add(counterparty)
                        if counterparty_exchange_status.get(counterparty, False):
                            self._record_transfer_edge(
                                state=state,
                                source_seed_wallet=current_seed_wallet,
                                expanded_wallet=current.wallet_address,
                                expanded_wallet_hop=current.hop_distance,
                                transfer=transfer,
                                counterparty_hop=next_hop,
                                edge_status="exchange_terminated",
                                counterparty_exchange=True,
                            )
                            state.exchange_wallets_seen.add(counterparty)
                            state.exchange_terminations += 1
                            current_seed_stats.exchange_terminations += 1
                            hop_stat = state.hop_growth.setdefault(
                                next_hop,
                                _MutableHopGrowthStat(),
                            )
                            hop_stat.exchange_terminations += 1
                            continue

                        state.blacklist_wallets.add(counterparty)
                        current_seed_stats.blacklist_wallets += 1
                        hop_stat = state.hop_growth.setdefault(
                            next_hop,
                            _MutableHopGrowthStat(),
                        )
                        hop_stat.discovered_wallets += 1
                        _record_provenance(
                            provenance_rows=state.provenance_rows,
                            wallet_address=counterparty,
                            source_seed_wallet=current_seed_wallet,
                            hop_distance=next_hop,
                            propagation_direction=transfer.propagation_direction,
                        )
                        if self._should_prune_known_wallet(counterparty):
                            self._record_transfer_edge(
                                state=state,
                                source_seed_wallet=current_seed_wallet,
                                expanded_wallet=current.wallet_address,
                                expanded_wallet_hop=current.hop_distance,
                                transfer=transfer,
                                counterparty_hop=next_hop,
                                edge_status="known_pruned",
                                counterparty_exchange=False,
                            )
                            self._record_known_wallet_expansion_prune(
                                state=state,
                                seed_stats=current_seed_stats,
                            )
                            continue
                        edge_status: TransferEdgeStatus = (
                            "hop_limit_terminal"
                            if next_hop >= self._config.max_hops
                            else "expanded"
                        )
                        self._record_transfer_edge(
                            state=state,
                            source_seed_wallet=current_seed_wallet,
                            expanded_wallet=current.wallet_address,
                            expanded_wallet_hop=current.hop_distance,
                            transfer=transfer,
                            counterparty_hop=next_hop,
                            edge_status=edge_status,
                            counterparty_exchange=False,
                        )
                        state.current_seed_queue.append(
                            _TraversalState(
                                wallet_address=counterparty,
                                hop_distance=next_hop,
                            )
                        )

                    current_seed_stats.max_queue_depth = max(
                        current_seed_stats.max_queue_depth,
                        len(state.current_seed_queue),
                    )
                    self._emit_progress(
                        state=state,
                        runtime=runtime_config,
                        start_monotonic=start_monotonic,
                        checkpoint_path=checkpoint_path,
                        event="wallet_processed",
                        message=(
                            "Processed wallet "
                            f"{current.wallet_address} at hop {current.hop_distance}"
                        ),
                        current_wallet=current.wallet_address,
                        current_hop=current.hop_distance,
                    )

                    budget_stop = self._check_safe_boundary_budgets(
                        state=state,
                        seed_wallet=current_seed_wallet,
                        wallet_address=current.wallet_address,
                        hop_distance=current.hop_distance,
                    )
                    if budget_stop is not None:
                        state.run_status = "budget_exhausted"
                        state.budget_stop = budget_stop
                        self._emit_progress(
                            state=state,
                            runtime=runtime_config,
                            start_monotonic=start_monotonic,
                            checkpoint_path=checkpoint_path,
                            event="budget_hit",
                            message=(
                                "Stopped at hard budget "
                                f"{budget_stop.budget_name}={budget_stop.limit} "
                                f"(observed={budget_stop.observed})"
                            ),
                            current_wallet=current.wallet_address,
                            current_hop=current.hop_distance,
                        )
                        self._maybe_write_checkpoint(
                            state=state,
                            runtime=runtime_config,
                            checkpoint_path=checkpoint_path,
                            force=True,
                            start_monotonic=start_monotonic,
                        )
                        return self._finalize_result(
                            state=state,
                            checkpoint_path=checkpoint_path,
                        )

                    self._maybe_write_checkpoint(
                        state=state,
                        runtime=runtime_config,
                        checkpoint_path=checkpoint_path,
                        force=False,
                        start_monotonic=start_monotonic,
                    )
                    in_flight_wallet = None

                self._emit_progress(
                    state=state,
                    runtime=runtime_config,
                    start_monotonic=start_monotonic,
                    checkpoint_path=checkpoint_path,
                    event="seed_completed",
                    message=(
                        "Completed seed "
                        f"{state.current_seed_index + 1}/{len(state.seed_wallets)} "
                        f"{current_seed_wallet}"
                    ),
                )
                state.current_seed_index += 1
                state.current_seed_wallet = None
                state.current_seed_queue = deque()
                state.current_seed_visited_wallets = set()
                self._maybe_write_checkpoint(
                    state=state,
                    runtime=runtime_config,
                    checkpoint_path=checkpoint_path,
                    force=False,
                    start_monotonic=start_monotonic,
                )
        except (KeyboardInterrupt, asyncio.CancelledError):
            if in_flight_wallet is not None:
                state.current_seed_queue.appendleft(in_flight_wallet)
            self._maybe_write_checkpoint(
                state=state,
                runtime=runtime_config,
                checkpoint_path=checkpoint_path,
                force=True,
                start_monotonic=start_monotonic,
            )
            raise

        state.run_status = "completed"
        self._maybe_write_checkpoint(
            state=state,
            runtime=runtime_config,
            checkpoint_path=checkpoint_path,
            force=checkpoint_path is not None,
            start_monotonic=start_monotonic,
        )
        result = self._finalize_result(
            state=state,
            checkpoint_path=checkpoint_path,
        )
        self._emit_progress(
            state=state,
            runtime=runtime_config,
            start_monotonic=start_monotonic,
            checkpoint_path=checkpoint_path,
            event="run_completed",
            message="Completed blacklist build",
        )
        return result

    async def _classify_counterparties(
        self,
        counterparties: Sequence[str],
    ) -> dict[str, bool]:
        """Return exchange classifications for candidate counterparties."""
        statuses: dict[str, bool] = {}
        uncached_wallets: list[str] = []

        for wallet_address in _dedupe_preserve_order(counterparties):
            if wallet_address in self._static_exchange_wallets:
                statuses[wallet_address] = True
                continue
            cached = self._identity_cache.get(wallet_address)
            if cached is not None:
                statuses[wallet_address] = cached
                continue
            uncached_wallets.append(wallet_address)

        for batch in _chunked(uncached_wallets, 100):
            try:
                identities = await self._client.get_wallet_identities(batch)
            except Exception as exc:
                identities = await self._lookup_wallet_identities_with_fallback(
                    batch,
                    batch_error=exc,
                )

            for wallet_address in batch:
                identity = identities.get(wallet_address)
                is_exchange = _identity_is_exchange(identity)
                self._identity_cache[wallet_address] = is_exchange
                statuses[wallet_address] = is_exchange
                if is_exchange:
                    self._dynamic_exchange_wallets.add(wallet_address)

        return statuses

    async def _lookup_wallet_identities_with_fallback(
        self,
        wallet_addresses: Sequence[str],
        *,
        batch_error: Exception,
    ) -> dict[str, Optional[WalletIdentityResponse]]:
        """Retry a failed batch as smaller shards before using single lookups."""
        if len(wallet_addresses) <= 1:
            return await self._lookup_wallet_identities_individually(
                wallet_addresses,
                batch_error=batch_error,
            )

        midpoint = max(1, len(wallet_addresses) // 2)
        identities: dict[str, Optional[WalletIdentityResponse]] = {}
        for shard in (wallet_addresses[:midpoint], wallet_addresses[midpoint:]):
            if not shard:
                continue
            try:
                identities.update(await self._client.get_wallet_identities(shard))
            except Exception as exc:
                identities.update(
                    await self._lookup_wallet_identities_with_fallback(
                        shard,
                        batch_error=exc,
                    )
                )
        return identities

    async def _lookup_wallet_identities_individually(
        self,
        wallet_addresses: Sequence[str],
        *,
        batch_error: Exception,
    ) -> dict[str, Optional[WalletIdentityResponse]]:
        """Fall back to per-wallet identity lookups after shard retries fail."""
        identities: dict[str, Optional[WalletIdentityResponse]] = {}
        for wallet_address in wallet_addresses:
            try:
                identities[wallet_address] = await self._client.get_wallet_identity(
                    wallet_address
                )
            except Exception as exc:
                self._identity_lookup_failures += 1
                raise WalletIdentityLookupError(
                    "Failed to look up wallet identity for "
                    f"{wallet_address} after batch lookup failed with "
                    f"{type(batch_error).__name__}; "
                    "refusing to continue an unsafe branch."
                ) from exc
        return identities

    async def _fetch_wallet_transfers(
        self,
        wallet_address: str,
    ) -> _FetchedWalletTransfers:
        """Fetch and filter wallet transfers to relevant SOL edges."""
        cached = self._transfer_cache.get(wallet_address)
        if cached is not None:
            return cached
        if wallet_address in self._skipped_transfer_wallets:
            return EMPTY_FETCHED_WALLET_TRANSFERS

        cursor: Optional[str] = None
        page_count = 0
        raw_transfer_count = 0
        preferred_transfers_by_counterparty: dict[str, _ResolvedTransfer] = {}
        qualifying_transfer_count = 0
        threshold_filtered_transfer_count = 0
        non_sol_filtered_transfer_count = 0
        invalid_filtered_transfer_count = 0
        seen_cursors: set[str] = set()

        while page_count < self._config.max_transfer_pages:
            page = await self._transfer_provider.fetch_transfers(
                wallet_address,
                limit=self._config.transfer_page_size,
                cursor=cursor,
                min_lamports=self._config.min_lamports,
                direction="any",
            )
            page_count += 1

            if not page["pagination_valid"]:
                raise RuntimeError("Transfer provider returned invalid pagination")

            rows = page["data"]
            raw_transfer_count += page["raw_rows"]
            invalid_filtered_transfer_count += page["invalid_rows"]
            for row in rows:
                resolution = _resolve_transfer(
                    row=row,
                    wallet_address=wallet_address,
                    min_lamports=self._config.min_lamports,
                )
                if resolution.transfer is not None:
                    transfer = resolution.transfer
                    existing = preferred_transfers_by_counterparty.get(
                        transfer.counterparty
                    )
                    if existing is None or (
                        PROVENANCE_DIRECTION_PRIORITY[transfer.propagation_direction]
                        < PROVENANCE_DIRECTION_PRIORITY[existing.propagation_direction]
                    ):
                        preferred_transfers_by_counterparty[transfer.counterparty] = (
                            transfer
                        )
                    qualifying_transfer_count += 1
                    continue
                if resolution.filter_reason == "below_threshold":
                    threshold_filtered_transfer_count += 1
                elif resolution.filter_reason == "non_sol":
                    non_sol_filtered_transfer_count += 1
                else:
                    invalid_filtered_transfer_count += 1

            if not page["has_more"]:
                break
            if (
                self._config.max_edges_per_wallet is not None
                and len(preferred_transfers_by_counterparty)
                >= self._config.max_edges_per_wallet
            ):
                break
            next_cursor = page.get("next_cursor")
            if not isinstance(next_cursor, str) or not next_cursor.strip():
                raise RuntimeError("Transfer provider returned missing cursor")
            if next_cursor in seen_cursors:
                raise RuntimeError("Transfer provider returned repeated cursor")
            seen_cursors.add(next_cursor)
            cursor = next_cursor

        result = _FetchedWalletTransfers(
            transfers=tuple(
                sorted(
                    preferred_transfers_by_counterparty.values(),
                    key=lambda transfer: (
                        transfer.counterparty,
                        PROVENANCE_DIRECTION_PRIORITY[transfer.propagation_direction],
                    ),
                )
            ),
            raw_transfer_count=raw_transfer_count,
            qualifying_transfer_count=qualifying_transfer_count,
            threshold_filtered_transfer_count=threshold_filtered_transfer_count,
            non_sol_filtered_transfer_count=non_sol_filtered_transfer_count,
            invalid_filtered_transfer_count=invalid_filtered_transfer_count,
            pages_fetched=page_count,
        )
        self._transfer_cache[wallet_address] = result
        return result

    def _initialize_run_state(
        self,
        normalized_seeds: tuple[str, ...],
        runtime: ScamBlacklistRuntimeConfig,
    ) -> _MutableRunState:
        """Return a fresh run state or resume from checkpoint."""
        if runtime.resume_from is None:
            return _MutableRunState(seed_wallets=normalized_seeds)
        return self._load_checkpoint(runtime.resume_from, normalized_seeds)

    def _load_checkpoint(
        self,
        path: Path,
        normalized_seeds: tuple[str, ...],
    ) -> _MutableRunState:
        """Load a previously written checkpoint."""
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"Checkpoint payload must be a JSON object: {path}")
        if int(payload.get("format_version", 0)) != CHECKPOINT_FORMAT_VERSION:
            raise ValueError(
                "Unsupported blacklist checkpoint format version: "
                f"{payload.get('format_version')}"
            )

        payload_seed_wallets = tuple(
            str(item).strip()
            for item in payload.get("seed_wallets", [])
            if str(item).strip()
        )
        if payload_seed_wallets != normalized_seeds:
            raise ValueError("Checkpoint seed wallets do not match the provided CSV")
        self._validate_checkpoint_builder_config(payload, path)

        payload_run_status = str(payload.get("run_status", "")).strip().lower()
        if payload_run_status == "completed":
            raise ValueError(f"Checkpoint already represents a completed run: {path}")

        state = _MutableRunState(
            seed_wallets=normalized_seeds,
            current_seed_index=int(payload.get("current_seed_index", 0)),
            current_seed_wallet=_optional_str(payload.get("current_seed_wallet")),
            current_seed_queue=deque(
                [
                    _TraversalState(
                        wallet_address=str(item["wallet_address"]).strip(),
                        hop_distance=int(item["hop_distance"]),
                    )
                    for item in payload.get("current_seed_queue", [])
                    if isinstance(item, dict)
                ]
            ),
            current_seed_visited_wallets={
                str(item).strip()
                for item in payload.get("current_seed_visited_wallets", [])
                if str(item).strip()
            },
            blacklist_wallets={
                str(item).strip()
                for item in payload.get("blacklist_wallets", [])
                if str(item).strip()
            },
            provenance_rows={
                (row.wallet_address, row.source_seed_wallet): row
                for row in _deserialize_provenance_rows(payload.get("provenance_rows"))
            },
            transfer_edge_rows=_deserialize_transfer_edge_rows(
                payload.get("transfer_edge_rows")
            ),
            exchange_wallets_seen={
                str(item).strip()
                for item in payload.get("exchange_wallets_seen", [])
                if str(item).strip()
            },
            exchange_terminations=int(payload.get("exchange_terminations", 0)),
            transfers_examined=int(payload.get("transfers_examined", 0)),
            qualifying_sol_transfers=int(payload.get("qualifying_sol_transfers", 0)),
            threshold_filtered_transfers=int(
                payload.get("threshold_filtered_transfers", 0)
            ),
            non_sol_filtered_transfers=int(
                payload.get("non_sol_filtered_transfers", 0)
            ),
            invalid_filtered_transfers=int(
                payload.get("invalid_filtered_transfers", 0)
            ),
            pages_fetched=int(payload.get("pages_fetched", 0)),
            edges_trimmed_by_wallet_cap=int(
                payload.get("edges_trimmed_by_wallet_cap", 0)
            ),
            transfer_fetch_failures=int(payload.get("transfer_fetch_failures", 0)),
            known_wallet_expansion_prunes=int(
                payload.get("known_wallet_expansion_prunes", 0)
            ),
            seed_stats=_deserialize_seed_stats(payload.get("seed_stats")),
            hop_growth=_deserialize_hop_growth(payload.get("hop_growth")),
            skipped_transfer_wallets={
                str(item).strip()
                for item in payload.get("skipped_transfer_wallets", [])
                if str(item).strip()
            },
            checkpoints_written=int(payload.get("checkpoints_written", 0)),
            resumed_from_checkpoint=True,
            run_status="running",
            budget_stop=None,
            last_checkpoint_monotonic=time.monotonic(),
        )
        if isinstance(payload.get("identity_cache"), dict):
            self._identity_cache = {
                str(wallet_address).strip(): bool(is_exchange)
                for wallet_address, is_exchange in payload["identity_cache"].items()
                if str(wallet_address).strip()
            }
        self._skipped_transfer_wallets = set(state.skipped_transfer_wallets)
        return state

    def _validate_checkpoint_builder_config(
        self,
        payload: dict[str, object],
        path: Path,
    ) -> None:
        """Ensure the resume checkpoint matches this builder's traversal contract."""
        builder_config = payload.get("builder_config", {})
        if not isinstance(builder_config, dict):
            raise ValueError(f"Checkpoint builder_config must be an object: {path}")
        expected = {
            "blacklist_version": self._config.blacklist_version,
            "max_hops": self._config.max_hops,
            "min_sol": str(self._config.min_sol),
            "transfer_backend": self._config.transfer_backend,
            "max_transfer_pages": self._config.max_transfer_pages,
            "transfer_page_size": self._config.transfer_page_size,
            "transfer_query_filters": self._config.transfer_query_filters,
            "skip_known_wallet_expansion": (self._config.skip_known_wallet_expansion),
            "known_wallets_count": len(self._known_wallets),
            "known_wallets_hash": self._known_wallets_hash,
        }
        actual_backend = parse_transfer_backend(
            builder_config.get("transfer_backend", "wallet-api")
        )
        raw_transfer_query_filters = builder_config.get("transfer_query_filters", {})
        transfer_query_filters = (
            raw_transfer_query_filters
            if isinstance(raw_transfer_query_filters, dict)
            else {}
        )
        actual = {
            "blacklist_version": str(builder_config.get("blacklist_version", "")),
            "max_hops": int(builder_config.get("max_hops", -1)),
            "min_sol": str(builder_config.get("min_sol", "")),
            "transfer_backend": actual_backend,
            "max_transfer_pages": int(builder_config.get("max_transfer_pages", -1)),
            "transfer_page_size": int(builder_config.get("transfer_page_size", -1)),
            "transfer_query_filters": transfer_query_filters,
            "skip_known_wallet_expansion": bool(
                builder_config.get("skip_known_wallet_expansion", False)
            ),
            "known_wallets_count": int(builder_config.get("known_wallets_count", 0)),
            "known_wallets_hash": str(builder_config.get("known_wallets_hash", "")),
        }
        if actual != expected:
            raise ValueError(
                "Checkpoint traversal config does not match the active builder config"
            )

    def _start_seed(
        self,
        state: _MutableRunState,
        seed_wallet: str,
    ) -> None:
        """Initialize traversal state for a new seed wallet."""
        state.current_seed_wallet = seed_wallet
        state.current_seed_queue = deque(
            [_TraversalState(wallet_address=seed_wallet, hop_distance=0)]
        )
        state.current_seed_visited_wallets = {seed_wallet}
        state.blacklist_wallets.add(seed_wallet)
        state.provenance_rows[(seed_wallet, seed_wallet)] = BlacklistProvenanceRow(
            wallet_address=seed_wallet,
            source_seed_wallet=seed_wallet,
            hop_distance=0,
            propagation_direction="seed",
        )
        seed_stats = state.seed_stats.setdefault(seed_wallet, _MutableSeedStats())
        if seed_stats.blacklist_wallets == 0:
            seed_stats.blacklist_wallets = 1
        seed_stats.max_queue_depth = max(seed_stats.max_queue_depth, 1)

    def _record_wallet_fetch_metrics(
        self,
        *,
        state: _MutableRunState,
        seed_stats: _MutableSeedStats,
        wallet_transfers: _FetchedWalletTransfers,
        was_cached: bool,
    ) -> None:
        """Accumulate transfer-fetch metrics at global and per-seed scope."""
        if was_cached:
            return
        state.transfers_examined += wallet_transfers.raw_transfer_count
        state.qualifying_sol_transfers += wallet_transfers.qualifying_transfer_count
        state.threshold_filtered_transfers += (
            wallet_transfers.threshold_filtered_transfer_count
        )
        state.non_sol_filtered_transfers += (
            wallet_transfers.non_sol_filtered_transfer_count
        )
        state.invalid_filtered_transfers += (
            wallet_transfers.invalid_filtered_transfer_count
        )
        state.pages_fetched += wallet_transfers.pages_fetched

        seed_stats.transfers_examined += wallet_transfers.raw_transfer_count
        seed_stats.qualifying_sol_transfers += (
            wallet_transfers.qualifying_transfer_count
        )
        seed_stats.threshold_filtered_transfers += (
            wallet_transfers.threshold_filtered_transfer_count
        )
        seed_stats.non_sol_filtered_transfers += (
            wallet_transfers.non_sol_filtered_transfer_count
        )
        seed_stats.invalid_filtered_transfers += (
            wallet_transfers.invalid_filtered_transfer_count
        )
        seed_stats.pages_fetched += wallet_transfers.pages_fetched

    def _record_transfer_fetch_failure(
        self,
        *,
        state: _MutableRunState,
        seed_stats: _MutableSeedStats,
        wallet_address: str,
    ) -> None:
        """Record one wallet-transfer fetch failure and mark the wallet as skipped."""
        if wallet_address in state.skipped_transfer_wallets:
            return
        state.skipped_transfer_wallets.add(wallet_address)
        state.transfer_fetch_failures += 1
        seed_stats.transfer_fetch_failures += 1
        self._skipped_transfer_wallets.add(wallet_address)

    def _should_prune_known_wallet(self, wallet_address: str) -> bool:
        """Return whether this wallet should be recorded but not expanded."""
        return (
            self._config.skip_known_wallet_expansion
            and wallet_address in self._known_wallets
        )

    def _record_known_wallet_expansion_prune(
        self,
        *,
        state: _MutableRunState,
        seed_stats: _MutableSeedStats,
    ) -> None:
        """Record one known-wallet expansion prune."""
        state.known_wallet_expansion_prunes += 1
        seed_stats.known_wallet_expansion_prunes += 1

    def _record_transfer_edge(
        self,
        *,
        state: _MutableRunState,
        source_seed_wallet: str,
        expanded_wallet: str,
        expanded_wallet_hop: int,
        transfer: _ResolvedTransfer,
        counterparty_hop: int,
        edge_status: TransferEdgeStatus,
        counterparty_exchange: bool,
    ) -> None:
        """Record one accepted traversal transfer edge."""
        state.transfer_edge_rows.append(
            BlacklistTransferEdgeRow(
                source_seed_wallet=source_seed_wallet,
                expanded_wallet=expanded_wallet,
                expanded_wallet_hop=expanded_wallet_hop,
                counterparty_wallet=transfer.counterparty,
                counterparty_hop=counterparty_hop,
                propagation_direction=transfer.propagation_direction,
                transfer_direction_relative_to_expanded_wallet=(
                    transfer.transfer_direction_relative_to_expanded_wallet
                ),
                funds_from_wallet=transfer.funds_from_wallet,
                funds_to_wallet=transfer.funds_to_wallet,
                amount_raw=transfer.amount_raw,
                decimals=transfer.decimals,
                mint=transfer.mint,
                signature=transfer.signature,
                slot=transfer.slot,
                timestamp=transfer.timestamp,
                backend=transfer.backend,
                edge_status=edge_status,
                counterparty_exchange=counterparty_exchange,
            )
        )

    def _apply_wallet_edge_budget(
        self,
        *,
        state: _MutableRunState,
        seed_stats: _MutableSeedStats,
        transfers: tuple[_ResolvedTransfer, ...],
    ) -> tuple[_ResolvedTransfer, ...]:
        """Apply the per-wallet edge cap, if configured."""
        limit = self._config.max_edges_per_wallet
        if limit is None or len(transfers) <= limit:
            return transfers
        trimmed_count = len(transfers) - limit
        state.edges_trimmed_by_wallet_cap += trimmed_count
        seed_stats.edges_trimmed_by_wallet_cap += trimmed_count
        return transfers[:limit]

    def _check_safe_boundary_budgets(
        self,
        *,
        state: _MutableRunState,
        seed_wallet: str,
        wallet_address: str,
        hop_distance: int,
    ) -> BlacklistBudgetStop | None:
        """Return a hard-stop budget signal at a safe traversal boundary."""
        if (
            self._config.max_total_wallets is not None
            and len(state.blacklist_wallets) >= self._config.max_total_wallets
        ):
            return BlacklistBudgetStop(
                budget_name="max_total_wallets",
                limit=self._config.max_total_wallets,
                observed=len(state.blacklist_wallets),
                seed_wallet=seed_wallet,
                wallet_address=wallet_address,
                hop_distance=hop_distance,
            )
        seed_stats = state.seed_stats.get(seed_wallet)
        if (
            seed_stats is not None
            and self._config.max_wallets_per_seed is not None
            and seed_stats.blacklist_wallets >= self._config.max_wallets_per_seed
        ):
            return BlacklistBudgetStop(
                budget_name="max_wallets_per_seed",
                limit=self._config.max_wallets_per_seed,
                observed=seed_stats.blacklist_wallets,
                seed_wallet=seed_wallet,
                wallet_address=wallet_address,
                hop_distance=hop_distance,
            )
        return None

    def _maybe_write_checkpoint(
        self,
        *,
        state: _MutableRunState,
        runtime: ScamBlacklistRuntimeConfig,
        checkpoint_path: Path | None,
        force: bool,
        start_monotonic: float,
    ) -> None:
        """Persist a checkpoint when enabled and due."""
        if checkpoint_path is None:
            return
        now = time.monotonic()
        if not force and state.last_checkpoint_monotonic is not None:
            if (
                now - state.last_checkpoint_monotonic
                < runtime.checkpoint_interval_seconds
            ):
                return

        payload = {
            "format_version": CHECKPOINT_FORMAT_VERSION,
            "builder_config": {
                "blacklist_version": self._config.blacklist_version,
                "max_hops": self._config.max_hops,
                "min_sol": str(self._config.min_sol),
                "transfer_backend": self._config.transfer_backend,
                "max_transfer_pages": self._config.max_transfer_pages,
                "transfer_page_size": self._config.transfer_page_size,
                "transfer_query_filters": self._config.transfer_query_filters,
                "skip_known_wallet_expansion": (
                    self._config.skip_known_wallet_expansion
                ),
                "known_wallets_count": len(self._known_wallets),
                "known_wallets_hash": self._known_wallets_hash,
            },
            "seed_wallets": list(state.seed_wallets),
            "current_seed_index": state.current_seed_index,
            "current_seed_wallet": state.current_seed_wallet,
            "current_seed_queue": [
                {
                    "wallet_address": item.wallet_address,
                    "hop_distance": item.hop_distance,
                }
                for item in state.current_seed_queue
            ],
            "current_seed_visited_wallets": sorted(state.current_seed_visited_wallets),
            "blacklist_wallets": sorted(state.blacklist_wallets),
            "provenance_rows": [
                {
                    "wallet_address": row.wallet_address,
                    "source_seed_wallet": row.source_seed_wallet,
                    "hop_distance": row.hop_distance,
                    "propagation_direction": row.propagation_direction,
                }
                for row in sorted(
                    state.provenance_rows.values(),
                    key=lambda row: (
                        row.wallet_address,
                        row.source_seed_wallet,
                        row.hop_distance,
                        row.propagation_direction,
                    ),
                )
            ],
            "transfer_edge_rows": [
                _serialize_transfer_edge_row(row)
                for row in _sort_transfer_edge_rows(state.transfer_edge_rows)
            ],
            "exchange_wallets_seen": sorted(state.exchange_wallets_seen),
            "exchange_terminations": state.exchange_terminations,
            "transfers_examined": state.transfers_examined,
            "qualifying_sol_transfers": state.qualifying_sol_transfers,
            "threshold_filtered_transfers": state.threshold_filtered_transfers,
            "non_sol_filtered_transfers": state.non_sol_filtered_transfers,
            "invalid_filtered_transfers": state.invalid_filtered_transfers,
            "pages_fetched": state.pages_fetched,
            "edges_trimmed_by_wallet_cap": state.edges_trimmed_by_wallet_cap,
            "transfer_fetch_failures": state.transfer_fetch_failures,
            "known_wallet_expansion_prunes": state.known_wallet_expansion_prunes,
            "transfer_backend": self._config.transfer_backend,
            "server_side_amount_filter_applied": (
                self._config.transfer_backend == "get-transfers-by-address"
            ),
            "transfer_retention_window_days": (
                GET_TRANSFERS_BY_ADDRESS_RETENTION_DAYS
                if self._config.transfer_backend == "get-transfers-by-address"
                else None
            ),
            "transfer_query_filters": self._config.transfer_query_filters,
            "seed_stats": {
                seed_wallet: {
                    "blacklist_wallets": seed_stats.blacklist_wallets,
                    "exchange_terminations": seed_stats.exchange_terminations,
                    "transfers_examined": seed_stats.transfers_examined,
                    "qualifying_sol_transfers": seed_stats.qualifying_sol_transfers,
                    "threshold_filtered_transfers": (
                        seed_stats.threshold_filtered_transfers
                    ),
                    "non_sol_filtered_transfers": seed_stats.non_sol_filtered_transfers,
                    "invalid_filtered_transfers": seed_stats.invalid_filtered_transfers,
                    "pages_fetched": seed_stats.pages_fetched,
                    "max_queue_depth": seed_stats.max_queue_depth,
                    "edges_trimmed_by_wallet_cap": (
                        seed_stats.edges_trimmed_by_wallet_cap
                    ),
                    "transfer_fetch_failures": (seed_stats.transfer_fetch_failures),
                    "known_wallet_expansion_prunes": (
                        seed_stats.known_wallet_expansion_prunes
                    ),
                }
                for seed_wallet, seed_stats in state.seed_stats.items()
            },
            "hop_growth": {
                str(hop_distance): {
                    "discovered_wallets": hop_stats.discovered_wallets,
                    "exchange_terminations": hop_stats.exchange_terminations,
                }
                for hop_distance, hop_stats in sorted(state.hop_growth.items())
            },
            "run_status": state.run_status,
            "budget_stop": (
                {
                    "budget_name": state.budget_stop.budget_name,
                    "limit": state.budget_stop.limit,
                    "observed": state.budget_stop.observed,
                    "seed_wallet": state.budget_stop.seed_wallet,
                    "wallet_address": state.budget_stop.wallet_address,
                    "hop_distance": state.budget_stop.hop_distance,
                }
                if state.budget_stop is not None
                else None
            ),
            "checkpoints_written": state.checkpoints_written + 1,
            "resumed_from_checkpoint": state.resumed_from_checkpoint,
            "skipped_transfer_wallets": sorted(state.skipped_transfer_wallets),
            "identity_cache": {
                wallet_address: is_exchange
                for wallet_address, is_exchange in self._identity_cache.items()
            },
        }
        checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        temp_checkpoint_path = checkpoint_path.with_name(
            f".{checkpoint_path.name}.{os.getpid()}.tmp"
        )
        temp_checkpoint_path.write_text(
            json.dumps(payload, separators=(",", ":")),
            encoding="utf-8",
        )
        os.replace(temp_checkpoint_path, checkpoint_path)
        state.checkpoints_written += 1
        state.last_checkpoint_monotonic = now
        self._emit_progress(
            state=state,
            runtime=runtime,
            start_monotonic=start_monotonic,
            checkpoint_path=checkpoint_path,
            event="checkpoint_written",
            message=f"Wrote checkpoint to {checkpoint_path}",
        )

    def _emit_progress(
        self,
        *,
        state: _MutableRunState,
        runtime: ScamBlacklistRuntimeConfig,
        start_monotonic: float,
        checkpoint_path: Path | None,
        event: ProgressEvent,
        message: str,
        current_wallet: str | None = None,
        current_hop: int | None = None,
    ) -> None:
        """Emit a best-effort progress callback when configured."""
        if runtime.progress_callback is None:
            return
        snapshot = self._build_progress_snapshot(
            state=state,
            start_monotonic=start_monotonic,
            checkpoint_path=checkpoint_path,
            event=event,
            message=message,
            current_wallet=current_wallet,
            current_hop=current_hop,
        )
        try:
            runtime.progress_callback(snapshot)
        except Exception:
            pass

    def _build_progress_snapshot(
        self,
        *,
        state: _MutableRunState,
        start_monotonic: float,
        checkpoint_path: Path | None,
        event: ProgressEvent,
        message: str,
        current_wallet: str | None = None,
        current_hop: int | None = None,
    ) -> BlacklistProgressSnapshot:
        """Return the current progress snapshot for console monitoring."""
        current_seed = state.current_seed_wallet
        current_seed_stats = (
            state.seed_stats.get(current_seed) if current_seed is not None else None
        )
        last_checkpoint_age_seconds: float | None = None
        if state.last_checkpoint_monotonic is not None:
            last_checkpoint_age_seconds = max(
                0.0,
                time.monotonic() - state.last_checkpoint_monotonic,
            )
        return BlacklistProgressSnapshot(
            event=event,
            message=message,
            current_seed=current_seed,
            current_seed_number=(
                state.current_seed_index + 1 if current_seed is not None else 0
            ),
            total_seeds=len(state.seed_wallets),
            current_wallet=current_wallet,
            current_hop=current_hop,
            queue_depth=len(state.current_seed_queue),
            current_seed_wallets=(
                current_seed_stats.blacklist_wallets if current_seed_stats else 0
            ),
            total_blacklist_wallets=len(state.blacklist_wallets),
            exchange_terminations=state.exchange_terminations,
            transfers_examined=state.transfers_examined,
            qualifying_sol_transfers=state.qualifying_sol_transfers,
            threshold_filtered_transfers=state.threshold_filtered_transfers,
            non_sol_filtered_transfers=state.non_sol_filtered_transfers,
            invalid_filtered_transfers=state.invalid_filtered_transfers,
            pages_fetched=state.pages_fetched,
            edges_trimmed_by_wallet_cap=state.edges_trimmed_by_wallet_cap,
            transfer_fetch_failures=state.transfer_fetch_failures,
            checkpoints_written=state.checkpoints_written,
            elapsed_seconds=max(0.0, time.monotonic() - start_monotonic),
            run_status=state.run_status,
            checkpoint_path=(
                str(checkpoint_path) if checkpoint_path is not None else None
            ),
            last_checkpoint_age_seconds=last_checkpoint_age_seconds,
            transfer_backend=self._config.transfer_backend,
            server_side_amount_filter_applied=(
                self._config.transfer_backend == "get-transfers-by-address"
            ),
            transfer_retention_window_days=(
                GET_TRANSFERS_BY_ADDRESS_RETENTION_DAYS
                if self._config.transfer_backend == "get-transfers-by-address"
                else None
            ),
            known_wallet_expansion_prunes=state.known_wallet_expansion_prunes,
        )

    def _finalize_result(
        self,
        *,
        state: _MutableRunState,
        checkpoint_path: Path | None,
    ) -> BlacklistBuildResult:
        """Freeze the mutable run state into the deterministic build result."""
        sorted_blacklist_wallets = tuple(sorted(state.blacklist_wallets))
        sorted_provenance_rows = tuple(
            sorted(
                state.provenance_rows.values(),
                key=lambda row: (
                    row.wallet_address,
                    row.source_seed_wallet,
                    row.hop_distance,
                    row.propagation_direction,
                ),
            )
        )
        sorted_transfer_edge_rows = tuple(
            _sort_transfer_edge_rows(state.transfer_edge_rows)
        )
        seed_stats = tuple(
            SeedBuildStats(
                seed_wallet=seed_wallet,
                blacklist_wallets=stats.blacklist_wallets,
                exchange_terminations=stats.exchange_terminations,
                transfers_examined=stats.transfers_examined,
                qualifying_sol_transfers=stats.qualifying_sol_transfers,
                threshold_filtered_transfers=stats.threshold_filtered_transfers,
                non_sol_filtered_transfers=stats.non_sol_filtered_transfers,
                invalid_filtered_transfers=stats.invalid_filtered_transfers,
                pages_fetched=stats.pages_fetched,
                max_queue_depth=stats.max_queue_depth,
                edges_trimmed_by_wallet_cap=stats.edges_trimmed_by_wallet_cap,
                transfer_fetch_failures=stats.transfer_fetch_failures,
                known_wallet_expansion_prunes=(stats.known_wallet_expansion_prunes),
            )
            for seed_wallet in state.seed_wallets
            if (stats := state.seed_stats.get(seed_wallet)) is not None
        )
        hop_growth = tuple(
            HopGrowthStat(
                hop_distance=hop_distance,
                discovered_wallets=hop_stats.discovered_wallets,
                exchange_terminations=hop_stats.exchange_terminations,
            )
            for hop_distance, hop_stats in sorted(state.hop_growth.items())
        )
        run_status: BuildRunStatus = (
            "budget_exhausted"
            if state.run_status == "budget_exhausted"
            else "completed"
        )
        return BlacklistBuildResult(
            blacklist_version=self._config.blacklist_version,
            seed_wallets=state.seed_wallets,
            blacklist_wallets=sorted_blacklist_wallets,
            provenance_rows=sorted_provenance_rows,
            transfer_edge_rows=sorted_transfer_edge_rows,
            static_exchange_wallets=tuple(sorted(self._static_exchange_wallets)),
            discovered_exchange_wallets=tuple(sorted(state.exchange_wallets_seen)),
            exchange_terminations=state.exchange_terminations,
            transfers_examined=state.transfers_examined,
            qualifying_sol_transfers=state.qualifying_sol_transfers,
            identity_lookup_failures=self._identity_lookup_failures,
            pages_fetched=state.pages_fetched,
            threshold_filtered_transfers=state.threshold_filtered_transfers,
            non_sol_filtered_transfers=state.non_sol_filtered_transfers,
            invalid_filtered_transfers=state.invalid_filtered_transfers,
            edges_trimmed_by_wallet_cap=state.edges_trimmed_by_wallet_cap,
            transfer_fetch_failures=state.transfer_fetch_failures,
            seed_stats=seed_stats,
            hop_growth=hop_growth,
            run_status=run_status,
            budget_stop=state.budget_stop,
            resumed_from_checkpoint=state.resumed_from_checkpoint,
            checkpoint_path=(
                str(checkpoint_path) if checkpoint_path is not None else None
            ),
            checkpoints_written=state.checkpoints_written,
            transfer_backend=self._config.transfer_backend,
            server_side_amount_filter_applied=(
                self._config.transfer_backend == "get-transfers-by-address"
            ),
            transfer_retention_window_days=(
                GET_TRANSFERS_BY_ADDRESS_RETENTION_DAYS
                if self._config.transfer_backend == "get-transfers-by-address"
                else None
            ),
            transfer_query_filters=self._config.transfer_query_filters,
            skip_known_wallet_expansion=self._config.skip_known_wallet_expansion,
            known_wallets_count=len(self._known_wallets),
            known_wallets_hash=self._known_wallets_hash,
            known_wallet_expansion_prunes=state.known_wallet_expansion_prunes,
        )


class ScamBlacklistRunner:
    """Run the blacklist builder with optional DB persistence."""

    def __init__(
        self,
        builder: ScamBlacklistBuilder,
        *,
        storage: Optional[BlacklistStorageProtocol] = None,
    ) -> None:
        """Initialize the runner."""
        self._builder = builder
        self._storage = storage

    async def run(
        self,
        *,
        seeds_path: Path,
        dry_run: bool,
        replace_version: bool,
        runtime: ScamBlacklistRuntimeConfig | None = None,
    ) -> BlacklistRunResult:
        """Build the blacklist and optionally persist the result."""
        build_result = await self._builder.build_from_csv(seeds_path, runtime=runtime)
        if dry_run:
            return BlacklistRunResult(
                build_result=build_result,
                wrote_to_db=False,
                write_result=None,
            )
        if build_result.run_status != "completed":
            return BlacklistRunResult(
                build_result=build_result,
                wrote_to_db=False,
                write_result=None,
                db_write_skipped_reason="partial_build",
            )
        if self._storage is None:
            raise RuntimeError("DB storage is required when dry_run is False")
        write_result = self._storage.write_blacklist_version(
            blacklist_version=build_result.blacklist_version,
            memberships=build_result.blacklist_wallets,
            provenance_rows=build_result.provenance_rows,
            replace_existing=replace_version,
        )
        return BlacklistRunResult(
            build_result=build_result,
            wrote_to_db=True,
            write_result=write_result,
        )


def load_seed_wallets(path: Path) -> list[str]:
    """Load seed wallets from a CSV file."""
    raw = path.read_text(encoding="utf-8").splitlines()
    if not raw:
        raise ValueError(f"Seed CSV is empty: {path}")

    preferred_column = _find_seed_column(raw)
    if preferred_column is not None:
        dict_reader = csv.DictReader(raw)
        wallets = [
            str(row.get(preferred_column, "")).strip()
            for row in dict_reader
            if str(row.get(preferred_column, "")).strip()
        ]
    else:
        csv_reader = csv.reader(raw)
        wallets = [row[0].strip() for row in csv_reader if row and row[0].strip()]

    deduped = _dedupe_preserve_order(wallets)
    if not deduped:
        raise ValueError(f"No seed wallets found in CSV: {path}")
    return deduped


def load_known_wallets(paths: Path | Sequence[Path]) -> list[str]:
    """Load and de-duplicate known wallets from one or more CSV files."""
    raw_paths = (paths,) if isinstance(paths, Path) else tuple(paths)
    wallets: list[str] = []
    for path in raw_paths:
        wallets.extend(load_seed_wallets(path))
    return _dedupe_preserve_order(wallets)


def load_static_exchange_wallets(paths: Path | Sequence[Path]) -> set[str]:
    """Load one or more static exchange-wallet snapshots from TOML."""
    return load_static_exchange_wallet_snapshots(paths)


def _dedupe_preserve_order(values: Sequence[str]) -> list[str]:
    """Return values in first-seen order without duplicates."""
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        cleaned = value.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        out.append(cleaned)
    return out


def _chunked(values: Sequence[str], chunk_size: int) -> list[list[str]]:
    """Split values into deterministic chunks."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be > 0")
    return [
        list(values[index : index + chunk_size])
        for index in range(0, len(values), chunk_size)
    ]


def _find_seed_column(lines: Sequence[str]) -> Optional[str]:
    """Return the preferred seed-wallet column name when a header exists."""
    reader = csv.DictReader(lines)
    if reader.fieldnames is None:
        return None
    lowered_to_original = {name.strip().lower(): name for name in reader.fieldnames}
    for column in SEED_COLUMNS:
        original = lowered_to_original.get(column)
        if original is not None:
            return original
    return None


def _record_provenance(
    *,
    provenance_rows: dict[tuple[str, str], BlacklistProvenanceRow],
    wallet_address: str,
    source_seed_wallet: str,
    hop_distance: int,
    propagation_direction: PropagationDirection,
) -> None:
    """Record the best provenance row for a wallet/seed pair."""
    key = (wallet_address, source_seed_wallet)
    existing = provenance_rows.get(key)
    if existing is None:
        provenance_rows[key] = BlacklistProvenanceRow(
            wallet_address=wallet_address,
            source_seed_wallet=source_seed_wallet,
            hop_distance=hop_distance,
            propagation_direction=propagation_direction,
        )
        return
    if hop_distance < existing.hop_distance or (
        hop_distance == existing.hop_distance
        and PROVENANCE_DIRECTION_PRIORITY[propagation_direction]
        < PROVENANCE_DIRECTION_PRIORITY[existing.propagation_direction]
    ):
        provenance_rows[key] = BlacklistProvenanceRow(
            wallet_address=wallet_address,
            source_seed_wallet=source_seed_wallet,
            hop_distance=hop_distance,
            propagation_direction=propagation_direction,
        )


def _collapse_transfers(
    transfers: Sequence[_ResolvedTransfer],
) -> list[_ResolvedTransfer]:
    """Return one deterministic edge per counterparty."""
    preferred_by_counterparty: dict[str, _ResolvedTransfer] = {}
    for transfer in transfers:
        existing = preferred_by_counterparty.get(transfer.counterparty)
        if existing is None or (
            PROVENANCE_DIRECTION_PRIORITY[transfer.propagation_direction]
            < PROVENANCE_DIRECTION_PRIORITY[existing.propagation_direction]
        ):
            preferred_by_counterparty[transfer.counterparty] = transfer
    return sorted(
        preferred_by_counterparty.values(),
        key=lambda transfer: (
            transfer.counterparty,
            PROVENANCE_DIRECTION_PRIORITY[transfer.propagation_direction],
        ),
    )


def _deserialize_provenance_rows(value: object) -> list[BlacklistProvenanceRow]:
    """Return provenance rows from a checkpoint payload."""
    if not isinstance(value, list):
        return []
    rows: list[BlacklistProvenanceRow] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        rows.append(
            BlacklistProvenanceRow(
                wallet_address=str(item.get("wallet_address", "")).strip(),
                source_seed_wallet=str(item.get("source_seed_wallet", "")).strip(),
                hop_distance=int(item.get("hop_distance", 0)),
                propagation_direction=cast_propagation_direction(
                    item.get("propagation_direction")
                ),
            )
        )
    return rows


def _sort_transfer_edge_rows(
    rows: Sequence[BlacklistTransferEdgeRow],
) -> list[BlacklistTransferEdgeRow]:
    """Return transfer-edge rows in deterministic export order."""
    deduped: dict[tuple[object, ...], BlacklistTransferEdgeRow] = {}
    for row in rows:
        deduped.setdefault(_transfer_edge_key(row), row)
    return sorted(
        deduped.values(),
        key=lambda row: (
            row.source_seed_wallet,
            row.expanded_wallet_hop,
            row.expanded_wallet,
            row.counterparty_hop,
            row.counterparty_wallet,
            row.propagation_direction,
            row.signature or "",
            row.amount_raw,
            row.edge_status,
        ),
    )


def _transfer_edge_key(row: BlacklistTransferEdgeRow) -> tuple[object, ...]:
    """Return the stable identity key for a transfer-edge row."""
    return (
        row.source_seed_wallet,
        row.expanded_wallet,
        row.expanded_wallet_hop,
        row.counterparty_wallet,
        row.counterparty_hop,
        row.propagation_direction,
        row.transfer_direction_relative_to_expanded_wallet,
        row.funds_from_wallet,
        row.funds_to_wallet,
        row.amount_raw,
        row.decimals,
        row.mint,
        row.signature,
        row.slot,
        row.timestamp,
        row.backend,
        row.edge_status,
        row.counterparty_exchange,
    )


def _serialize_transfer_edge_row(row: BlacklistTransferEdgeRow) -> dict[str, object]:
    """Return a JSON-serializable transfer-edge row."""
    return {
        "source_seed_wallet": row.source_seed_wallet,
        "expanded_wallet": row.expanded_wallet,
        "expanded_wallet_hop": row.expanded_wallet_hop,
        "counterparty_wallet": row.counterparty_wallet,
        "counterparty_hop": row.counterparty_hop,
        "propagation_direction": row.propagation_direction,
        "transfer_direction_relative_to_expanded_wallet": (
            row.transfer_direction_relative_to_expanded_wallet
        ),
        "funds_from_wallet": row.funds_from_wallet,
        "funds_to_wallet": row.funds_to_wallet,
        "amount_raw": row.amount_raw,
        "decimals": row.decimals,
        "mint": row.mint,
        "signature": row.signature,
        "slot": row.slot,
        "timestamp": row.timestamp,
        "backend": row.backend,
        "edge_status": row.edge_status,
        "counterparty_exchange": row.counterparty_exchange,
    }


def _deserialize_transfer_edge_rows(
    value: object,
) -> list[BlacklistTransferEdgeRow]:
    """Return transfer-edge rows from a checkpoint payload."""
    if not isinstance(value, list):
        return []
    rows: list[BlacklistTransferEdgeRow] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        rows.append(
            BlacklistTransferEdgeRow(
                source_seed_wallet=str(item.get("source_seed_wallet", "")).strip(),
                expanded_wallet=str(item.get("expanded_wallet", "")).strip(),
                expanded_wallet_hop=int(item.get("expanded_wallet_hop", 0)),
                counterparty_wallet=str(item.get("counterparty_wallet", "")).strip(),
                counterparty_hop=int(item.get("counterparty_hop", 0)),
                propagation_direction=cast_transfer_edge_propagation_direction(
                    item.get("propagation_direction")
                ),
                transfer_direction_relative_to_expanded_wallet=(
                    cast_transfer_direction_relative_to_expanded_wallet(
                        item.get("transfer_direction_relative_to_expanded_wallet")
                    )
                ),
                funds_from_wallet=str(item.get("funds_from_wallet", "")).strip(),
                funds_to_wallet=str(item.get("funds_to_wallet", "")).strip(),
                amount_raw=str(item.get("amount_raw", "")).strip(),
                decimals=int(item.get("decimals", 0)),
                mint=str(item.get("mint", "")).strip(),
                signature=_optional_payload_str(item.get("signature")),
                slot=_optional_payload_int(item.get("slot")),
                timestamp=_optional_payload_int(item.get("timestamp")),
                backend=parse_transfer_backend(str(item.get("backend", "wallet-api"))),
                edge_status=cast_transfer_edge_status(item.get("edge_status")),
                counterparty_exchange=bool(item.get("counterparty_exchange", False)),
            )
        )
    return rows


def _deserialize_seed_stats(value: object) -> dict[str, _MutableSeedStats]:
    """Return per-seed stats from a checkpoint payload."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, _MutableSeedStats] = {}
    for seed_wallet, raw_stats in value.items():
        if not isinstance(raw_stats, dict):
            continue
        out[str(seed_wallet)] = _MutableSeedStats(
            blacklist_wallets=int(raw_stats.get("blacklist_wallets", 0)),
            exchange_terminations=int(raw_stats.get("exchange_terminations", 0)),
            transfers_examined=int(raw_stats.get("transfers_examined", 0)),
            qualifying_sol_transfers=int(raw_stats.get("qualifying_sol_transfers", 0)),
            threshold_filtered_transfers=int(
                raw_stats.get("threshold_filtered_transfers", 0)
            ),
            non_sol_filtered_transfers=int(
                raw_stats.get("non_sol_filtered_transfers", 0)
            ),
            invalid_filtered_transfers=int(
                raw_stats.get("invalid_filtered_transfers", 0)
            ),
            pages_fetched=int(raw_stats.get("pages_fetched", 0)),
            max_queue_depth=int(raw_stats.get("max_queue_depth", 0)),
            edges_trimmed_by_wallet_cap=int(
                raw_stats.get("edges_trimmed_by_wallet_cap", 0)
            ),
            transfer_fetch_failures=int(raw_stats.get("transfer_fetch_failures", 0)),
            known_wallet_expansion_prunes=int(
                raw_stats.get("known_wallet_expansion_prunes", 0)
            ),
        )
    return out


def _hash_wallets(wallets: Iterable[str]) -> str:
    """Return a deterministic hash for a wallet set."""
    normalized = sorted({wallet.strip() for wallet in wallets if wallet.strip()})
    if not normalized:
        return ""
    digest = hashlib.sha256()
    for wallet in normalized:
        digest.update(wallet.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _deserialize_hop_growth(value: object) -> dict[int, _MutableHopGrowthStat]:
    """Return per-hop stats from a checkpoint payload."""
    if not isinstance(value, dict):
        return {}
    out: dict[int, _MutableHopGrowthStat] = {}
    for raw_hop, raw_stats in value.items():
        if not isinstance(raw_stats, dict):
            continue
        out[int(raw_hop)] = _MutableHopGrowthStat(
            discovered_wallets=int(raw_stats.get("discovered_wallets", 0)),
            exchange_terminations=int(raw_stats.get("exchange_terminations", 0)),
        )
    return out


def _identity_is_exchange(identity: Optional[WalletIdentityResponse]) -> bool:
    """Return whether a wallet identity should terminate propagation."""
    if identity is None:
        return False
    identity_type = str(identity.get("type", "")).strip().lower()
    category = str(identity.get("category", "")).strip().lower()
    return identity_type == "exchange" or category == "centralized exchange"


def _resolve_transfer(
    *,
    row: object,
    wallet_address: str,
    min_lamports: int,
) -> _TransferResolution:
    """Return a qualifying SOL transfer edge or a filter reason."""
    if not isinstance(row, dict):
        return _TransferResolution(transfer=None, filter_reason="invalid")

    direction = str(row.get("direction", "")).strip().lower()
    counterparty = str(row.get("counterparty", "")).strip()
    mint = str(row.get("mint", "")).strip()
    symbol = str(row.get("symbol", "")).strip().upper()
    amount_raw_value = str(row.get("amountRaw", "")).strip()
    signature = _optional_payload_str(row.get("signature"))
    if not counterparty or counterparty == wallet_address:
        return _TransferResolution(transfer=None, filter_reason="invalid")
    if direction not in {"in", "out"}:
        return _TransferResolution(transfer=None, filter_reason="invalid")
    if mint not in SOL_TRANSFER_MINTS and symbol != "SOL":
        return _TransferResolution(transfer=None, filter_reason="non_sol")

    try:
        amount_raw = int(amount_raw_value)
    except ValueError:
        return _TransferResolution(transfer=None, filter_reason="invalid")
    if amount_raw < min_lamports:
        return _TransferResolution(transfer=None, filter_reason="below_threshold")
    try:
        decimals = int(row.get("decimals", 0))
        slot = _optional_payload_int(row.get("slot"))
        timestamp = _optional_payload_int(row.get("timestamp"))
        backend = parse_transfer_backend(str(row.get("backend", "wallet-api")))
    except ValueError:
        return _TransferResolution(transfer=None, filter_reason="invalid")

    propagation_direction: Literal["upstream", "downstream"]
    propagation_direction = "upstream" if direction == "in" else "downstream"
    funds_from_wallet = counterparty if direction == "in" else wallet_address
    funds_to_wallet = wallet_address if direction == "in" else counterparty
    return _TransferResolution(
        transfer=_ResolvedTransfer(
            counterparty=counterparty,
            propagation_direction=propagation_direction,
            transfer_direction_relative_to_expanded_wallet=cast(
                Literal["in", "out"],
                direction,
            ),
            funds_from_wallet=funds_from_wallet,
            funds_to_wallet=funds_to_wallet,
            amount_raw=amount_raw_value,
            decimals=decimals,
            mint=mint,
            signature=signature,
            slot=slot,
            timestamp=timestamp,
            backend=backend,
        ),
        filter_reason=None,
    )


def _optional_payload_str(value: object) -> str | None:
    """Return a stripped optional payload string."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_payload_int(value: object) -> int | None:
    """Return a parsed optional payload integer."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return int(text)


def _optional_str(value: object) -> str | None:
    """Return a stripped string or None."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def cast_propagation_direction(value: object) -> PropagationDirection:
    """Return a validated propagation direction from untyped checkpoint payloads."""
    normalized = str(value).strip().lower()
    if normalized == "seed":
        return "seed"
    if normalized == "upstream":
        return "upstream"
    if normalized == "downstream":
        return "downstream"
    raise ValueError(f"Invalid propagation direction: {value}")


def cast_transfer_direction_relative_to_expanded_wallet(
    value: object,
) -> Literal["in", "out"]:
    """Return a validated transfer direction from the expanded wallet view."""
    normalized = str(value).strip().lower()
    if normalized == "in":
        return "in"
    if normalized == "out":
        return "out"
    raise ValueError(
        "Invalid transfer_direction_relative_to_expanded_wallet: " f"{value}"
    )


def cast_transfer_edge_propagation_direction(
    value: object,
) -> Literal["upstream", "downstream"]:
    """Return a transfer-edge propagation direction."""
    normalized = cast_propagation_direction(value)
    if normalized == "upstream":
        return "upstream"
    if normalized == "downstream":
        return "downstream"
    raise ValueError(f"Invalid transfer-edge propagation direction: {value}")


def cast_transfer_edge_status(value: object) -> TransferEdgeStatus:
    """Return a validated transfer-edge status from untyped payloads."""
    normalized = str(value).strip().lower()
    if normalized == "expanded":
        return "expanded"
    if normalized == "known_pruned":
        return "known_pruned"
    if normalized == "exchange_terminated":
        return "exchange_terminated"
    if normalized == "hop_limit_terminal":
        return "hop_limit_terminal"
    raise ValueError(f"Invalid transfer edge status: {value}")
