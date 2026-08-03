# helios/orchestrator/rpc_pipeline_orchestrator.py
"""RPC pipeline orchestrator for real-time data collection.

Coordinates 15-second wall-clock-aligned cycles for pool discovery, state
snapshots, volume tracking, and persistence using Helius RPC/WebSocket.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Callable, Optional, List, Dict, Any

from helios.config import AppConfig
from helios.config import SOLANA_ADDRESS_PATTERN
from helios.constants import (
    HeliusRPC,
    ORACLE_COMMITTEE_POOLS,
    RAYDIUM_V4_PROGRAM_DEFAULT,
    RAYDIUM_CLMM_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    METEORA_DAMM_V2_PROGRAM_DEFAULT,
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
)
from helios.database.core import DbCore
from helios.database.pipeline import PipelineDataAccess
from helios.database.reaper import ReaperDataAccess
from helios.utils.time_windows import seconds_until_next_boundary
from helios.utils.price_liquidity import PriceImpl

# Providers & Collectors
from helios.providers.helius_client import HeliusClient, HeliusConfig
from helios.providers.ws_connection_manager import WebSocketConnectionManager
from helios.providers.pool_log_mux import PoolLogMux
from helios.providers.slot_tracker import SlotTracker
from helios.providers.rpc_client import RpcClient
from helios.providers.shared_get_transaction_service import (
    SharedGetTransactionService,
    resolve_shared_get_transaction_settings,
)
from helios.collectors.tx_counter import TransactionCounter
from helios.collectors.pool_discovery import PoolDiscoveryCollector
from helios.collectors.pool_snapshotter import PoolSnapshotter
from helios.trading.price_oracle import PriceOracle
from helios.lifecycle_module import process_pool_lifecycle_transitions
from helios.workers.reaper import PoolReaper
from helios.workers.pool_labeller import PoolLabeller

# Monitoring
from helios.monitoring.metrics_ws import WebSocketMetrics
from helios.monitoring.metrics_get_transaction import SharedGetTransactionMetrics
from helios.monitoring.metrics_base import (
    CounterMetricProtocol,
    GaugeMetricProtocol,
    init_metrics,
)

# Pipeline Architecture
from helios.orchestrator.pipeline.interfaces import PoolRecord, CycleContext
from helios.orchestrator.pipeline.cycle_pipeline import CyclePipeline
from helios.orchestrator.state.cycle_state import CycleState
from helios.orchestrator.state.decoder_probe_cache import DecoderProbeCache
from helios.orchestrator.state.decimals_cache import DecimalsCache
from helios.orchestrator.pipeline.stages import (
    SyncStateStage,
    TxDrainStage,
    PoolFetchStage,
    SideCollectorSyncStage,
)
from helios.orchestrator.pipeline.stages.filter_stage import FilterStage
from helios.orchestrator.pipeline.stages.decimals_stage import DecimalsStage
from helios.orchestrator.pipeline.stages.snapshot_stage import SnapshotStage
from helios.orchestrator.pipeline.stages.persistence_stage import PersistenceStage
from helios.orchestrator.pipeline.stages.ml_grid_stage import MLGridStage
from helios.orchestrator.pipeline.stages.discovery_stage import DiscoveryStage
from helios.orchestrator.pipeline.stages.multi_pool_oracle_stage import (
    MultiPoolOracleStage,
)
from helios.orchestrator.pipeline.stages.ops_metrics_stage import OpsMetricsStage


logger = logging.getLogger(__name__)


def _log_best_effort(
    log_call: Callable[..., object], message: str, *args: object, **kwargs: object
) -> None:
    try:
        log_call(message, *args, **kwargs)
    except Exception:
        pass


def _record_metric_best_effort(
    description: str, metric_call: Callable[[], None]
) -> None:
    """Execute an optional metric update without affecting orchestrator flow."""
    try:
        metric_call()
    except Exception as metric_exc:
        _log_best_effort(
            logger.warning, "Failed to record %s metric: %s", description, metric_exc
        )


class _VolumeStub:
    """Placeholder volume module for PoolSnapshotter.

    Returns zero volume for 15s windows. This is used to satisfy the
    PoolSnapshotter interface without coupling the orchestrator's snapshot
    path to the VolumeCollector. Actual volume attribution is attached in
    the PersistenceStage from the VolumeCollector state.
    """

    def from_swaps(self, swaps: List[Dict[str, Any]], quote_mint: str) -> Decimal:
        return Decimal(0)


class RpcPipelineOrchestrator:
    """
    Coordinates RPC collectors every 15 seconds and writes snapshots.

    Uses a staged pipeline (CyclePipeline):
      - State Managers (CycleState, DecoderProbeCache, DecimalsCache)
      - Stages (Discovery, SyncState, TxDrain, PoolFetch, Filter, Decimals, Snapshot, Persistence, Canary, Ops)
      - Background tasks (Lifecycle, SOL/USD canary guard)
    """

    def __init__(
        self,
        config: AppConfig,
        pipeline: PipelineDataAccess,
        core: DbCore,
        reaper_dal: ReaperDataAccess,
    ) -> None:
        self.config = config
        self.pipeline = pipeline
        self.core = core
        self.reaper_dal = reaper_dal

        metrics_enabled = bool(getattr(config, "METRICS_ENABLED", True))
        _metrics_factory: Any | None = None
        try:
            _metrics_factory = init_metrics("rpc", enabled=metrics_enabled)
            init_metrics("token_age", enabled=metrics_enabled)
            init_metrics("sol_usd_oracle", enabled=metrics_enabled)
        except Exception:
            _metrics_factory = None

        # Helius + RPC
        self._helius = HeliusClient(
            HeliusConfig(
                api_key=config.HELIUS_API_KEY or "",
                rpc_url=config.HELIUS_RPC_URL,
                wss_url=config.HELIUS_WSS_URL,
                enhanced_api_base=config.HELIUS_ENHANCED_API_BASE,
                timeout_seconds=HeliusRPC.RPC_TIMEOUT_SECONDS,
            )
        )
        self._rpc: RpcClient = self._helius.rpc

        # Optional metrics for websocket and shared getTransaction observability.
        try:
            _ws_metrics = (
                WebSocketMetrics(_metrics_factory)
                if _metrics_factory is not None
                else None
            )
        except Exception:
            _ws_metrics = None
        try:
            _shared_get_transaction_metrics = (
                SharedGetTransactionMetrics(_metrics_factory)
                if _metrics_factory is not None
                else None
            )
        except Exception:
            _shared_get_transaction_metrics = None

        self._ws_fatal: bool = False
        self._fatal_shutdown_reason: str = "WS fatal disconnect"
        self._enhanced_discovery_expected: bool = False
        self._enhanced_discovery_self_heal_attempts: int = 0
        self._ws_side_collector_sharding_enabled = bool(
            getattr(config, "ENABLE_WS_SIDE_COLLECTOR_SHARDING", False)
        )
        self._ws = WebSocketConnectionManager(
            url=self._helius.get_websocket_url(),
            config=self.config,
            metrics=_ws_metrics,
            on_fatal_disconnect=lambda: self._handle_ws_fatal(),
        )
        self._ws_side_collector_shards: list[WebSocketConnectionManager] = []
        if self._ws_side_collector_sharding_enabled:

            def _handle_side_collector_ws_fatal() -> None:
                self._handle_ws_fatal()

            shard_count = int(getattr(config, "WS_SIDE_COLLECTOR_SHARD_COUNT", 2))
            physical_log_cap = int(
                getattr(config, "WS_SIDE_COLLECTOR_PHYSICAL_CAP_PER_SHARD", 900)
            )
            self._ws_side_collector_shards = [
                WebSocketConnectionManager(
                    url=self._helius.get_websocket_url(),
                    config=self.config,
                    metrics=None,
                    on_fatal_disconnect=_handle_side_collector_ws_fatal,
                )
                for _ in range(shard_count)
            ]
            self._pool_log_mux = PoolLogMux.from_shards(
                self._ws_side_collector_shards,
                physical_log_cap_per_shard=physical_log_cap,
                metrics=_ws_metrics,
            )
        else:
            self._pool_log_mux = PoolLogMux(self._ws, metrics=_ws_metrics)

        # State managers
        self._cycle_state = CycleState(pipeline, config)
        self._probe_cache = DecoderProbeCache(
            ttl_seconds=config.DECODER_PROBE_TTL_SECONDS,
            max_size=getattr(config, "PROBE_CACHE_MAX_SIZE", 10000),
        )
        self._decimals_cache = DecimalsCache(
            self._rpc, max_size=getattr(config, "DECIMALS_CACHE_MAX_SIZE", 10000)
        )

        # Collectors
        self._slots = SlotTracker(self._rpc)
        self._tx = TransactionCounter(
            self._pool_log_mux, interval_seconds=HeliusRPC.PIPELINE_INTERVAL_SECONDS
        )
        shared_get_transaction_settings = resolve_shared_get_transaction_settings(
            self.config
        )
        self._shared_get_transaction = SharedGetTransactionService(
            self._rpc,
            concurrency_limit=shared_get_transaction_settings.concurrency_limit,
            success_ttl_seconds=shared_get_transaction_settings.success_ttl_seconds,
            cache_max_entries=shared_get_transaction_settings.cache_max_entries,
            metrics=_shared_get_transaction_metrics,
        )

        # Volume + Oracle
        self._price_oracle: Optional[PriceOracle] = None
        self._volume_collector = None
        if getattr(config, "ENABLE_VOLUME_TRACKING", True):
            try:
                from helios.collectors.volume_collector import VolumeCollector

                self._price_oracle = PriceOracle(self.config)
                self._volume_collector = VolumeCollector(
                    self._pool_log_mux,
                    self._rpc,
                    self.config,
                    self._price_oracle,
                    logger=None,
                    pipeline=self.pipeline,
                    transaction_fetcher=self._shared_get_transaction,
                )
            except Exception:
                # Ensure oracle exists even if volume init fails
                try:
                    self._price_oracle = self._price_oracle or PriceOracle(self.config)
                except Exception:
                    pass
        else:
            try:
                self._price_oracle = PriceOracle(self.config)
            except Exception:
                pass

        # Unique traders
        self._unique_traders = None
        if getattr(config, "ENABLE_UNIQUE_TRADERS", True):
            try:
                from helios.collectors.unique_trader_collector import (
                    UniqueTraderCollector,
                )

                self._unique_traders = UniqueTraderCollector(
                    self._pool_log_mux,
                    self._rpc,
                    self.config,
                    pipeline=self.pipeline,
                    logger=None,
                    transaction_fetcher=self._shared_get_transaction,
                )
            except Exception:
                self._unique_traders = None

        # Discovery (enhanced + basic)
        self._discovery: Optional[PoolDiscoveryCollector] = None
        self._discovery_enhanced = None

        # Compose merged program list from per‑AMM flags
        programs: List[str] = []
        self._validate_and_append_program(
            programs,
            getattr(self.config, "ENABLE_DISCOVERY_RAYDIUM_V4", False),
            RAYDIUM_V4_PROGRAM_DEFAULT,
            "Raydium V4",
        )
        self._validate_and_append_program(
            programs,
            getattr(self.config, "ENABLE_DISCOVERY_RAYDIUM_CLMM", False),
            RAYDIUM_CLMM_PROGRAM_DEFAULT,
            "Raydium CLMM",
        )
        self._validate_and_append_program(
            programs,
            getattr(self.config, "ENABLE_DISCOVERY_RAYDIUM_CPMM", False),
            RAYDIUM_CPMM_PROGRAM_DEFAULT,
            "Raydium CPMM",
        )
        self._validate_and_append_program(
            programs,
            getattr(self.config, "ENABLE_DISCOVERY_METEORA_DAMM_V2", False),
            METEORA_DAMM_V2_PROGRAM_DEFAULT,
            "Meteora DAMM V2",
        )
        self._validate_and_append_program(
            programs,
            getattr(self.config, "ENABLE_DISCOVERY_PUMPSWAP_AMM", False),
            PUMPSWAP_AMM_PROGRAM_DEFAULT,
            "Pump.fun AMM",
        )

        if programs:
            self._discovery = PoolDiscoveryCollector(
                self._ws,
                self._rpc,
                self._slots,
                programs,
                dedup_ttl_seconds=HeliusRPC.DISCOVERY_DEDUP_TTL_SECONDS,
            )
        else:
            # No discovery enabled - all per-AMM flags are disabled
            _log_best_effort(
                logger.info,
                "Pool discovery disabled - no AMM programs configured for discovery",
            )
            self._discovery = None

        # Enhanced discovery (multi‑AMM, log‑based)
        enhanced_registry: Dict[str, str] = {}
        # Raydium V4 (default: follow POOL_DISCOVERY_ENABLE for backward compatibility)
        if getattr(
            config,
            "ENABLE_ENHANCED_DISCOVERY_RAYDIUM_V4",
            getattr(config, "POOL_DISCOVERY_ENABLE", False),
        ):
            enhanced_registry[RAYDIUM_V4_PROGRAM_DEFAULT] = "raydium_v4"
        # Raydium CLMM (disabled by default)
        if getattr(config, "ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CLMM", False):
            enhanced_registry[RAYDIUM_CLMM_PROGRAM_DEFAULT] = "raydium_clmm"
        # Raydium CPMM (disabled by default)
        if getattr(config, "ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CPMM", False):
            enhanced_registry[RAYDIUM_CPMM_PROGRAM_DEFAULT] = "raydium_cpmm"
        # Meteora DAMM v2 (disabled by default)
        if getattr(config, "ENABLE_ENHANCED_DISCOVERY_METEORA_DAMM_V2", False):
            enhanced_registry[METEORA_DAMM_V2_PROGRAM_DEFAULT] = "meteora_damm_v2"
        # Pump.fun AMM (disabled by default)
        if getattr(config, "ENABLE_ENHANCED_DISCOVERY_PUMPSWAP_AMM", False):
            enhanced_registry[PUMPSWAP_AMM_PROGRAM_DEFAULT] = "pumpswap"

        self._enhanced_discovery_expected = bool(
            getattr(config, "POOL_DISCOVERY_ENABLE", False) and enhanced_registry
        )
        if self._enhanced_discovery_expected:
            try:
                from helios.collectors.pool_discovery_enhanced import (
                    EnhancedPoolDiscoveryCollector,
                )

                self._discovery_enhanced = EnhancedPoolDiscoveryCollector(
                    self._ws,
                    self._rpc,
                    self._slots,
                    self.pipeline,
                    config,
                    enhanced_registry,
                    logger=logger,
                )
            except Exception as e:
                _log_best_effort(
                    logger.warning,
                    "Enhanced discovery unavailable: %s",
                    type(e).__name__,
                )

        # Startup logs for operational clarity
        try:
            if programs:
                logger.info("Basic discovery enabled for programs: %s", programs)
            if self._discovery_enhanced:
                logger.info(
                    "Enhanced discovery enabled for programs: %s",
                    list(enhanced_registry.keys()),
                )
            # Dedup warnings when both basic and enhanced are enabled for the same program.
            if self._discovery_enhanced:
                if getattr(
                    self.config, "ENABLE_DISCOVERY_RAYDIUM_V4", False
                ) and getattr(
                    self.config,
                    "ENABLE_ENHANCED_DISCOVERY_RAYDIUM_V4",
                    getattr(self.config, "POOL_DISCOVERY_ENABLE", False),
                ):
                    logger.warning(
                        "Both Enhanced and basic discovery enabled for Raydium V4. "
                        "Consider ENABLE_DISCOVERY_RAYDIUM_V4=false to avoid duplicate subscriptions."
                    )
                if getattr(
                    self.config, "ENABLE_DISCOVERY_PUMPSWAP_AMM", False
                ) and getattr(
                    self.config, "ENABLE_ENHANCED_DISCOVERY_PUMPSWAP_AMM", False
                ):
                    logger.warning(
                        "Both Enhanced and basic discovery enabled for Pump.fun AMM. "
                        "Consider ENABLE_DISCOVERY_PUMPSWAP_AMM=false to avoid duplicate subscriptions."
                    )
                if getattr(
                    self.config, "ENABLE_DISCOVERY_RAYDIUM_CLMM", False
                ) and getattr(
                    self.config, "ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CLMM", False
                ):
                    logger.warning(
                        "Both Enhanced and basic discovery enabled for Raydium CLMM. "
                        "Consider ENABLE_DISCOVERY_RAYDIUM_CLMM=false to avoid duplicate subscriptions."
                    )
                if getattr(
                    self.config, "ENABLE_DISCOVERY_RAYDIUM_CPMM", False
                ) and getattr(
                    self.config, "ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CPMM", False
                ):
                    logger.warning(
                        "Both Enhanced and basic discovery enabled for Raydium CPMM. "
                        "Consider ENABLE_DISCOVERY_RAYDIUM_CPMM=false to avoid duplicate subscriptions."
                    )
        except Exception:
            pass

        # Snapshotter
        self._snap = PoolSnapshotter(
            self._rpc, PriceImpl(), _VolumeStub(), config=self.config, logger=None
        )

        # Reaper (Undertaker)
        self._reaper = PoolReaper(self.reaper_dal, self.config)

        # Labeller (Heuristic detection)
        self._labeller = PoolLabeller(
            pipeline=self.pipeline,
            config=self.config,
            price_oracle=self._price_oracle,  # For USD conversions
        )

        # Reference pool (resolved in start)
        self._reference_pool: Optional[PoolRecord] = None
        # SOL/USD oracle committee pools (resolved in start)
        self._oracle_committee: List[PoolRecord] = []

        # Background tasks
        self._running = False
        self._reaper_task: Optional[asyncio.Task[None]] = None
        self._labeller_task: Optional[asyncio.Task[None]] = None
        self._lifecycle_task: Optional[asyncio.Task[None]] = None
        self._ops_guard_task: Optional[asyncio.Task[None]] = None

        # Ops guard state
        self._breach_start_time: Optional[float] = None
        self._recovery_start_time: Optional[float] = None
        self._guard_active: bool = False

        # Ops metrics (best-effort)
        self._g_divergence: GaugeMetricProtocol | None
        self._c_unavailable: CounterMetricProtocol | None
        self._c_guard_would: CounterMetricProtocol | None
        self._g_guard_active: GaugeMetricProtocol | None
        try:
            fac = init_metrics("rpc")
            self._g_divergence = fac.mk_gauge(
                "helios_sol_usd_divergence_pct", "Divergence pct"
            )
            self._c_unavailable = fac.mk_counter(
                "helios_sol_usd_unavailable_total", "Price unavailable"
            )
            self._c_guard_would = fac.mk_counter(
                "helios_canary_guard_would_trigger_total", "Dry run trigger"
            )
            self._g_guard_active = fac.mk_gauge(
                "helios_canary_guard_active", "Guard active"
            )
        except Exception:
            self._g_divergence = None
            self._c_unavailable = None
            self._c_guard_would = None
            self._g_guard_active = None

        # Pipeline (lazy)
        self._pipeline: Optional[CyclePipeline] = None

    def _validate_and_append_program(
        self, programs: List[str], enabled: bool, program_id: str, name: str
    ) -> None:
        """Append program ID to discovery list if enabled and base58-valid."""
        if not enabled:
            return
        pid = (program_id or "").strip()
        if not pid or not SOLANA_ADDRESS_PATTERN.match(pid):
            _log_best_effort(
                logger.warning, "Invalid %s program ID, skipping: %s", name, pid
            )
            return
        programs.append(pid)

    def _build_pipeline(self) -> CyclePipeline:
        """Construct the ordered pipeline stages."""
        return CyclePipeline(
            [
                SyncStateStage(self._slots),
                TxDrainStage(self._tx),
                DiscoveryStage(self.pipeline, self._discovery),
                PoolFetchStage(self.pipeline, self.config),
                SideCollectorSyncStage(
                    self.config,
                    tx_counter=self._tx,
                    volume_collector=self._volume_collector,
                    unique_trader_collector=self._unique_traders,
                ),
                FilterStage(self.config, self._cycle_state),
                DecimalsStage(self.pipeline, self._decimals_cache, self.config),
                SnapshotStage(
                    self.config,
                    self._rpc,
                    self._snap,
                    self._probe_cache,
                    price_oracle=self._price_oracle,
                ),
                PersistenceStage(
                    self.pipeline,
                    self.config,
                    self._volume_collector,
                    self._unique_traders,
                ),
                MLGridStage(self.pipeline, self.config, self._volume_collector),
                MultiPoolOracleStage(
                    self._price_oracle,
                    self._oracle_committee,
                    self.config,
                ),
                OpsMetricsStage(self.pipeline, self.config, self._cycle_state),
            ]
        )

    async def start(self) -> None:
        # Helius & state
        await self._helius.__aenter__()
        await self._cycle_state.initialize()

        # Start collectors
        await self._ws.connect()
        if self._ws_side_collector_sharding_enabled:
            await self._pool_log_mux.connect()
        await self._slots.initialize()
        await self._tx.start()
        if self._discovery_enhanced:
            await self._discovery_enhanced.start()
        if self._discovery:
            await self._discovery.start()
        if self._volume_collector:
            await self._volume_collector.start()
        if self._unique_traders:
            await self._unique_traders.start()

        self._running = True

        # Reference pool and oracle committee verification (optional)
        try:
            refs = self.pipeline.get_pools_by_status(
                ["ACTIVE", "LATE_COOLDOWN"], exclude_reference=False
            )
            found = next((r for r in refs if r.get("is_reference_pool")), None)
            if found:
                self._reference_pool = PoolRecord(
                    pool_address=found["pool_address"],
                    program_id=found.get("program_id") or "",
                    token1_address=found.get("token1_address") or "",
                    token1_account=found.get("token1_account") or "",
                    token2_address=found.get("token2_address") or "",
                    token2_account=found.get("token2_account") or "",
                    status=found.get("status") or "ACTIVE",
                    is_reference_pool=True,
                    main_token_mint=found.get("main_token_mint"),
                    settlement_mint=found.get("settlement_mint"),
                    main_token_side=found.get("main_token_side"),
                    settlement_side=found.get("settlement_side"),
                    pair_role_version=int(found.get("pair_role_version", 0) or 0),
                    base_mint=found.get("base_mint"),
                    quote_mint=found.get("quote_mint"),
                )
                _log_best_effort(
                    logger.info,
                    f"Reference pool verified: {self._reference_pool.pool_address}",
                )
            else:
                _log_best_effort(
                    logger.error, "CRITICAL: No reference pool configured in DB"
                )

            # Resolve oracle committee pools from current reference/active set.
            rows_by_addr = {}
            for row in refs or []:
                addr = row.get("pool_address")
                if isinstance(addr, str):
                    rows_by_addr[addr] = row
            self._oracle_committee = []
            missing_committee_pools: list[str] = []
            for addr in ORACLE_COMMITTEE_POOLS:
                committee_row = rows_by_addr.get(addr)
                if committee_row is None:
                    missing_committee_pools.append(addr)
                    continue
                try:
                    rec = PoolRecord(
                        pool_address=addr,
                        program_id=committee_row.get("program_id") or "",
                        token1_address=committee_row.get("token1_address") or "",
                        token1_account=committee_row.get("token1_account") or "",
                        token2_address=committee_row.get("token2_address") or "",
                        token2_account=committee_row.get("token2_account") or "",
                        status=committee_row.get("status") or "ACTIVE",
                        is_reference_pool=bool(committee_row.get("is_reference_pool")),
                        main_token_mint=committee_row.get("main_token_mint"),
                        settlement_mint=committee_row.get("settlement_mint"),
                        main_token_side=committee_row.get("main_token_side"),
                        settlement_side=committee_row.get("settlement_side"),
                        pair_role_version=int(
                            committee_row.get("pair_role_version", 0) or 0
                        ),
                        base_mint=committee_row.get("base_mint"),
                        quote_mint=committee_row.get("quote_mint"),
                    )
                    self._oracle_committee.append(rec)
                except Exception:
                    missing_committee_pools.append(addr)
                    continue

            if not self._oracle_committee:
                _log_best_effort(
                    logger.warning,
                    "Multi-pool SOL/USD oracle committee pools not resolved from DB; "
                    "oracle will degrade gracefully until pools are present.",
                )
            else:
                _log_best_effort(
                    logger.info,
                    "Resolved SOL/USD oracle committee from DB (%s/%s): %s",
                    len(self._oracle_committee),
                    len(ORACLE_COMMITTEE_POOLS),
                    ", ".join(pool.pool_address for pool in self._oracle_committee),
                )
                if missing_committee_pools:
                    _log_best_effort(
                        logger.warning,
                        "Some ORACLE_COMMITTEE_POOLS were not resolved from DB: %s",
                        ", ".join(missing_committee_pools),
                    )
        except Exception as e:
            _log_best_effort(logger.warning, f"Reference pool verification failed: {e}")

        # Build pipeline
        self._pipeline = self._build_pipeline()

        # Background tasks
        if self.config.ENABLE_LIFECYCLE_PROCESSOR:
            self._lifecycle_task = asyncio.create_task(self._run_lifecycle_processor())
            _log_best_effort(logger.info, "Lifecycle processor started")
        if getattr(self.config, "REAPER_ENABLED", True):
            self._reaper_task = asyncio.create_task(self._run_reaper_loop())
            _log_best_effort(logger.info, "Pool reaper (undertaker) started")
        if self.config.LABELLER_ENABLED:
            # Use async start method for labeller
            await self._labeller.start()
            _log_best_effort(logger.info, "Pool labeller started")
        if getattr(self.config, "ENABLE_SOL_USD_CANARY", True) and self._reference_pool:
            self._ops_guard_task = asyncio.create_task(self._run_ops_guard_loop())
            _log_best_effort(logger.info, "SOL/USD canary ops loop started")

    async def stop(self) -> None:
        self._running = False
        try:
            await self._cycle_state.persist_if_needed()
        except Exception:
            pass
        if self._lifecycle_task:
            self._lifecycle_task.cancel()
        if self._reaper_task:
            self._reaper_task.cancel()
        if self._labeller:
            await self._labeller.stop()
        if self._ops_guard_task:
            self._ops_guard_task.cancel()
        await self._tx.stop()
        if self._discovery_enhanced:
            await self._discovery_enhanced.stop()
        if self._discovery:
            await self._discovery.stop()
        if self._volume_collector:
            await self._volume_collector.stop()
        if self._unique_traders:
            await self._unique_traders.stop()
        if self._ws_side_collector_sharding_enabled:
            await self._pool_log_mux.close()
        await self._ws.close()
        await self._helius.close()

    def _enhanced_discovery_health_kwargs(self) -> Dict[str, Any]:
        config = getattr(self, "config", None)
        return {
            "stale_event_seconds": float(
                getattr(config, "ENHANCED_DISCOVERY_STALE_EVENT_SECONDS", 900)
            ),
            "startup_grace_seconds": float(
                getattr(config, "ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS", 300)
            ),
            "max_queue_size": int(
                getattr(config, "ENHANCED_DISCOVERY_MAX_QUEUE_SIZE", 5000)
            ),
        }

    async def _restart_enhanced_discovery(self, *, reason: str) -> None:
        collector = self._discovery_enhanced
        if collector is None:
            return
        restart = getattr(collector, "restart", None)
        if callable(restart):
            await restart(reason=reason)
            return
        stop = getattr(collector, "stop", None)
        start = getattr(collector, "start", None)
        if callable(stop):
            await stop()
        if callable(start):
            await start()

    async def _attempt_enhanced_discovery_self_heal(self, *, reason: str) -> bool:
        _log_best_effort(
            logger.warning,
            "ENHANCED_DISCOVERY_SELF_HEAL_START reason=%s attempt=%s",
            reason,
            self._enhanced_discovery_self_heal_attempts,
        )
        handoff = getattr(self._ws, "force_reconnect_handoff", None)
        if callable(handoff):
            try:
                handoff_ok = await handoff(reason=f"enhanced_discovery_{reason}")
                _log_best_effort(
                    logger.warning,
                    "ENHANCED_DISCOVERY_WS_HANDOFF_RESULT reason=%s ok=%s",
                    reason,
                    handoff_ok,
                )
                if not handoff_ok and self._ws_fatal:
                    self._fatal_shutdown_reason = (
                        "WS fatal disconnect during enhanced discovery self-heal"
                    )
                    return False
            except Exception as e:
                _log_best_effort(
                    logger.error,
                    "ENHANCED_DISCOVERY_WS_HANDOFF_FAILED reason=%s error=%s",
                    reason,
                    e,
                    exc_info=True,
                )
        try:
            await self._restart_enhanced_discovery(reason=reason)
        except Exception as e:
            _log_best_effort(
                logger.error,
                "ENHANCED_DISCOVERY_RESTART_FAILED reason=%s error=%s",
                reason,
                e,
                exc_info=True,
            )
            return False

        collector = self._discovery_enhanced
        get_health = getattr(collector, "get_health", None)
        if not callable(get_health):
            return True
        try:
            post_health = get_health(**self._enhanced_discovery_health_kwargs())
        except Exception as e:
            _log_best_effort(
                logger.error,
                "ENHANCED_DISCOVERY_POST_RESTART_HEALTH_FAILED reason=%s error=%s",
                reason,
                e,
                exc_info=True,
            )
            return False
        if bool(getattr(post_health, "is_healthy", False)):
            _log_best_effort(
                logger.warning,
                "ENHANCED_DISCOVERY_SELF_HEAL_COMPLETE reason=%s details=%s",
                reason,
                getattr(post_health, "details", {}),
            )
            return True
        _log_best_effort(
            logger.critical,
            "ENHANCED_DISCOVERY_SELF_HEAL_UNHEALTHY reason=%s post_reason=%s details=%s",
            reason,
            getattr(post_health, "reason", "unknown"),
            getattr(post_health, "details", {}),
        )
        return False

    async def _check_enhanced_discovery_health(self) -> bool:
        """Return True when the orchestrator should fail closed for restart."""

        config = getattr(self, "config", None)
        if not bool(getattr(config, "ENABLE_ENHANCED_DISCOVERY_HEALTHCHECK", True)):
            return False
        collector = getattr(self, "_discovery_enhanced", None)
        get_health = getattr(collector, "get_health", None)
        if collector is None:
            if bool(getattr(self, "_enhanced_discovery_expected", False)):
                self._fatal_shutdown_reason = "Enhanced discovery collector missing"
                _log_best_effort(
                    logger.critical,
                    "ENHANCED_DISCOVERY_MISSING: expected enhanced collector is absent",
                )
                return True
            return False
        if not callable(get_health):
            if bool(getattr(self, "_enhanced_discovery_expected", False)):
                self._fatal_shutdown_reason = "Enhanced discovery healthcheck missing"
                _log_best_effort(
                    logger.critical,
                    "ENHANCED_DISCOVERY_HEALTHCHECK_MISSING",
                )
                return True
            return False

        try:
            health = get_health(**self._enhanced_discovery_health_kwargs())
        except Exception as e:
            _log_best_effort(
                logger.error,
                "ENHANCED_DISCOVERY_HEALTHCHECK_FAILED error=%s",
                e,
                exc_info=True,
            )
            self._fatal_shutdown_reason = "Enhanced discovery healthcheck failed"
            return True

        if bool(getattr(health, "is_healthy", False)):
            if str(getattr(health, "reason", "ok")) != "startup_grace":
                self._enhanced_discovery_self_heal_attempts = 0
            return False

        reason = str(getattr(health, "reason", "unknown"))
        details = getattr(health, "details", {})
        _log_best_effort(
            logger.error,
            "ENHANCED_DISCOVERY_UNHEALTHY reason=%s details=%s",
            reason,
            details,
        )

        max_self_heal_attempts = int(
            getattr(config, "ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS", 1)
        )
        self_heal_attempts = int(
            getattr(self, "_enhanced_discovery_self_heal_attempts", 0)
        )
        if self_heal_attempts < max_self_heal_attempts:
            self._enhanced_discovery_self_heal_attempts = self_heal_attempts + 1
            healed = await self._attempt_enhanced_discovery_self_heal(reason=reason)
            if healed:
                return False

        if bool(getattr(self, "_ws_fatal", False)):
            return True

        self._fatal_shutdown_reason = f"Enhanced discovery unhealthy: {reason}"
        return True

    async def run(self) -> None:
        """Run continuous 15-second cycles until cancelled."""
        await self._start_with_retry()
        fatal_shutdown = False
        try:
            delay = seconds_until_next_boundary(
                datetime.now(timezone.utc), HeliusRPC.PIPELINE_INTERVAL_SECONDS
            )
            await asyncio.sleep(delay)
            while self._running:
                try:
                    if self._ws_fatal:
                        _log_best_effort(
                            logger.critical,
                            "WS_FATAL_DISCONNECT: stopping orchestrator",
                        )
                        self._fatal_shutdown_reason = "WS fatal disconnect"
                        fatal_shutdown = True
                        break
                    if await self._check_enhanced_discovery_health():
                        _log_best_effort(
                            logger.critical,
                            "ENHANCED_DISCOVERY_FATAL: stopping orchestrator reason=%s",
                            self._fatal_shutdown_reason,
                        )
                        fatal_shutdown = True
                        break
                    if self._ws_fatal:
                        _log_best_effort(
                            logger.critical,
                            "WS_FATAL_DISCONNECT: stopping orchestrator after healthcheck",
                        )
                        self._fatal_shutdown_reason = "WS fatal disconnect"
                        fatal_shutdown = True
                        break
                    if self._pipeline:
                        ctx = CycleContext(
                            cycle_index=self._cycle_state.current,
                            ws_fatal=self._ws_fatal,
                        )
                        await self._pipeline.execute(ctx)
                except Exception as e:
                    _log_best_effort(
                        logger.error, f"Pipeline cycle error: {e}", exc_info=True
                    )
                delay = seconds_until_next_boundary(
                    datetime.now(timezone.utc), HeliusRPC.PIPELINE_INTERVAL_SECONDS
                )
                await asyncio.sleep(delay)
        finally:
            await self.stop()
        if fatal_shutdown:
            raise RuntimeError(
                f"{self._fatal_shutdown_reason}; orchestrator stopped for restart"
            )

    def _handle_ws_fatal(self) -> None:
        self._ws_fatal = True
        self._fatal_shutdown_reason = "WS fatal disconnect"

    async def _start_with_retry(self, max_attempts: int = 5) -> None:
        attempt = 0
        while attempt < max_attempts:
            try:
                await self.start()
                return
            except Exception as e:
                try:
                    await self.stop()
                except Exception:
                    pass
                attempt += 1
                delay = min(2**attempt, 32)
                _log_best_effort(
                    logger.warning,
                    f"Start attempt {attempt} failed: {e}. Retrying in {delay}s",
                    exc_info=True,
                )
                await asyncio.sleep(delay)
        raise RuntimeError("Orchestrator failed to start after retries")

    # Background tasks
    async def _run_lifecycle_processor(self) -> None:
        """Periodic lifecycle processor loop (runs alongside 15s cycles)."""
        while self._running:
            try:
                # Exclude reference pools
                try:
                    rows = self.pipeline.get_pools_by_status(
                        ["ACTIVE", "LATE_COOLDOWN"], exclude_reference=False
                    )
                    skip = {
                        addr
                        for r in (rows or [])
                        if r.get("is_reference_pool")
                        for addr in [r.get("pool_address")]
                        if isinstance(addr, str) and addr
                    }
                except Exception:
                    skip = set()
                await self._run_lifecycle_once(skip_addrs=skip)
            except Exception as e:
                _log_best_effort(logger.error, f"Lifecycle processor error: {e}")
            delay = int(getattr(self.config, "LIFECYCLE_INTERVAL_SECONDS", 60))
            await asyncio.sleep(delay)

    async def _run_lifecycle_once(self, skip_addrs: set[str]) -> None:
        class _LifecycleDbAdapter:
            def __init__(self, dal, skip):
                self.pipeline = dal
                self._skip = skip

            def get_pools_by_status(self, statuses, exclude_reference=False):
                rows = self.pipeline.get_pools_by_status(
                    statuses, exclude_reference=True
                )
                if not self._skip:
                    return rows
                return [
                    r for r in (rows or []) if r.get("pool_address") not in self._skip
                ]

            def __getattr__(self, name):
                return getattr(self.pipeline, name)

        adapter = _LifecycleDbAdapter(self.pipeline, skip_addrs)
        # process_pool_lifecycle_transitions is async and handles blocking DB
        # operations internally via asyncio.to_thread - await it directly.
        await process_pool_lifecycle_transitions(
            adapter,
            self.config,
            datetime.now(timezone.utc),
        )

    async def _run_reaper_loop(self) -> None:
        """Periodic pool reaper loop."""
        interval = int(getattr(self.config, "REAPER_INTERVAL_SECONDS", 300))
        while self._running:
            try:
                await self._reaper.execute_cycle()
            except asyncio.CancelledError:
                break
            except Exception as e:
                _log_best_effort(logger.error, f"Reaper loop error: {e}")
            await asyncio.sleep(interval)

    async def _run_ops_guard_loop(self) -> None:
        """Background ops loop for SOL/USD oracle state persistence and guard."""
        interval = int(getattr(self.config, "REFPRICE_SNAPSHOT_INTERVAL_SECONDS", 60))
        while self._running:
            start_time = time.time()
            try:
                if not self._price_oracle:
                    await asyncio.sleep(5)
                    continue
                now = datetime.now(timezone.utc)
                canary_info = self._price_oracle.get_canary_with_confidence()
                if canary_info:
                    canary, canary_ts, confidence, pools_used = canary_info
                    ts_use = canary_ts or now
                    # Persist oracle state to pipeline_state for ops/audit.
                    await asyncio.to_thread(
                        self.pipeline.set_pipeline_state_value,
                        "sol_usd_oracle_price",
                        str(canary),
                        ts_use,
                    )
                    await asyncio.to_thread(
                        self.pipeline.set_pipeline_state_value,
                        "sol_usd_oracle_timestamp",
                        ts_use.isoformat(),
                        now,
                    )
                    if confidence:
                        await asyncio.to_thread(
                            self.pipeline.set_pipeline_state_value,
                            "sol_usd_oracle_confidence",
                            confidence,
                            now,
                        )
                    if pools_used is not None:
                        import json

                        await asyncio.to_thread(
                            self.pipeline.set_pipeline_state_value,
                            "sol_usd_oracle_pools_used",
                            json.dumps(list(pools_used)),
                            now,
                        )
                    # Divergence metric is no longer meaningful without an external source;
                    # set to 0 when oracle price is present.
                    divergence_metric = self._g_divergence
                    if divergence_metric is not None:
                        metric = divergence_metric

                        def _reset_divergence() -> None:
                            metric.set(0.0)

                        _record_metric_best_effort(
                            "ops_guard divergence_reset",
                            _reset_divergence,
                        )
                else:
                    # No oracle price available for this interval.
                    unavailable_counter = self._c_unavailable
                    if unavailable_counter is not None:
                        counter = unavailable_counter

                        def _increment_unavailable() -> None:
                            counter.inc()

                        _record_metric_best_effort(
                            "ops_guard unavailable",
                            _increment_unavailable,
                        )
                    divergence_metric = self._g_divergence
                    if divergence_metric is not None:
                        metric = divergence_metric

                        def _reset_divergence() -> None:
                            metric.set(0.0)

                        _record_metric_best_effort(
                            "ops_guard divergence_reset",
                            _reset_divergence,
                        )

                # With the multi-pool oracle as the sole source of truth, the
                # divergence-based pause guard becomes a no-op. Ensure guard
                # state/metrics are reset.
                self._breach_start_time = None
                self._recovery_start_time = None
                guard_active_metric = self._g_guard_active
                if guard_active_metric is not None:
                    metric = guard_active_metric

                    def _reset_guard_active() -> None:
                        metric.set(0)

                    _record_metric_best_effort(
                        "ops_guard active_reset",
                        _reset_guard_active,
                    )
                self._guard_active = False

                elapsed = time.time() - start_time
                await asyncio.sleep(max(0.0, interval - elapsed))
            except Exception as e:
                _log_best_effort(logger.error, f"Ops guard loop error: {e}")
                await asyncio.sleep(5)

    async def _set_pause_state(self, paused: bool, diff: float, now: datetime) -> None:
        import json

        payload = {
            "paused": paused,
            "reason": "sol_usd_divergence",
            "set_at": now.isoformat(),
            "details": f"Diff {diff:.2%}",
        }
        await asyncio.to_thread(
            self.pipeline.set_pipeline_state_value,
            "trading:paused",
            json.dumps(payload),
            now,
        )
        guard_active_metric = self._g_guard_active
        if guard_active_metric is not None:
            metric = guard_active_metric

            def _set_guard_active() -> None:
                metric.set(1 if paused else 0)

            _record_metric_best_effort(
                "pause_state active",
                _set_guard_active,
            )
