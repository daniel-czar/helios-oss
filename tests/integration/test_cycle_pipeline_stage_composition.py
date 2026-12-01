"""
Integration tests for CyclePipeline stage composition.

Unit tests (test_cycle_pipeline.py) cover the executor with synthetic stubs.
These tests wire up *real* stage implementations with mocked I/O to verify:

1. Context propagation: fields written by upstream stages are readable downstream.
2. Fault degradation: a non-critical stage failure produces degraded but valid
   context that later stages can still consume.
3. Stage dependency contracts: manifest requires/provides form a valid DAG.
4. Multi-fault accumulation: several non-critical failures accumulate warnings
   without aborting.
5. Critical abort halts cleanly: early critical failure prevents data-corrupting
   partial writes.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest

from helios.orchestrator.pipeline.cycle_pipeline import CyclePipeline
from helios.orchestrator.pipeline.interfaces import (
    CycleContext,
    StageManifest,
)
from helios.orchestrator.pipeline.stages.sync_stage import SyncStateStage
from helios.orchestrator.pipeline.stages.tx_drain_stage import TxDrainStage
from helios.orchestrator.pipeline.stages.pool_fetch_stage import PoolFetchStage
from helios.orchestrator.pipeline.stages.filter_stage import FilterStage
from helios.orchestrator.pipeline.stages.decimals_stage import DecimalsStage
from helios.orchestrator.pipeline.stages.persistence_stage import PersistenceStage
from helios.orchestrator.pipeline.stages.ops_metrics_stage import OpsMetricsStage
from helios.orchestrator.pipeline.stages.side_collector_sync_stage import (
    SideCollectorSyncStage,
)
from helios.orchestrator.state.cycle_state import CycleState
from helios.constants import WSOL_MINT_ADDRESS, USDC_MINT_ADDRESS
from helios.utils.time_windows import window_15s_anchor

pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------
# Shared test constants
# ---------------------------------------------------------------------------

_POOL_A = "PoolAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
_POOL_B = "PoolBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
_TOKEN_BASE = "BaseMintAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
_TOKEN_QUOTE = USDC_MINT_ADDRESS
_SLOT = 300_000_000
_SLOT_TIME = datetime(2026, 4, 16, 12, 0, 0, tzinfo=timezone.utc)

_POOL_ROW_A: Dict[str, Any] = {
    "pool_address": _POOL_A,
    "program_id": "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
    "token1_address": _TOKEN_BASE,
    "token1_account": "VaultBase1AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    "token2_address": _TOKEN_QUOTE,
    "token2_account": "VaultQuote1AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    "status": "ACTIVE",
    "is_reference_pool": False,
}

_POOL_ROW_B: Dict[str, Any] = {
    "pool_address": _POOL_B,
    "program_id": "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
    "token1_address": WSOL_MINT_ADDRESS,
    "token1_account": "VaultBase2AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    "token2_address": _TOKEN_QUOTE,
    "token2_account": "VaultQuote2AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    "status": "EARLY_COOLDOWN",
    "is_reference_pool": True,
}


# ---------------------------------------------------------------------------
# Stub stage: replaces SnapshotStage (too coupled to RPC/decoders)
# ---------------------------------------------------------------------------


class _StubSnapshotStage:
    """Produces realistic snapshot rows without RPC or decoder I/O."""

    def __init__(self, price: Decimal = Decimal("0.00012")) -> None:
        self._price = price

    @property
    def name(self) -> str:
        return "snapshot"

    @property
    def manifest(self) -> StageManifest:
        return StageManifest(
            name=self.name,
            requires=["pools_sampled", "decimals_map", "slot"],
            provides=["snapshots"],
            critical=False,
        )

    async def process(self, ctx: CycleContext) -> CycleContext:
        rows: List[Dict[str, Any]] = []
        for p in ctx.pools_sampled:
            rows.append(
                {
                    "pool_address": p.pool_address,
                    "timestamp": ctx.slot_time,
                    "token1_price_vs_token2": self._price,
                    "liquidity_usd": Decimal("25000"),
                    "slot": ctx.slot,
                    "tx_count_15s": ctx.tx_counts.get(p.pool_address, 0),
                    "unique_traders_15s": 0,
                }
            )
        return ctx.with_updates(snapshots=rows)


# ---------------------------------------------------------------------------
# Helpers to build mocked dependencies
# ---------------------------------------------------------------------------


def _make_slot_tracker() -> MagicMock:
    tracker = MagicMock()
    sync = SimpleNamespace(
        latest_slot=_SLOT,
        latest_timestamp=_SLOT_TIME,
        estimated_slot_duration_ms=400.0,
        is_synced=True,
        lag_slots=2,
        last_update=_SLOT_TIME,
    )
    tracker.update_sync_state = AsyncMock(return_value=sync)
    tracker.get_slot_time = AsyncMock(return_value=_SLOT_TIME)
    return tracker


def _make_tx_counter(
    pool_counts: Optional[Dict[str, int]] = None,
) -> MagicMock:
    counter = MagicMock()
    counter.get_stats = MagicMock(return_value={"monitored_pools": 2})

    buckets: List[Any] = []
    if pool_counts:
        for pid, cnt in pool_counts.items():
            buckets.append(SimpleNamespace(pool_id=pid, tx_count=cnt))

    # Return buckets once, then empty (to stop drain loop)
    counter.get_completed_buckets = AsyncMock(side_effect=[buckets, []])
    return counter


def _make_pipeline_dal(
    pool_rows: Optional[List[Dict[str, Any]]] = None,
) -> MagicMock:
    dal = MagicMock()
    dal.get_pools_by_status = MagicMock(return_value=pool_rows or [])
    dal.get_token_decimals_batch = MagicMock(return_value={})
    dal.store_pool_timeseries_batch = MagicMock(return_value=None)
    dal.set_pipeline_state_value = MagicMock(return_value=None)
    dal.update_pools_last_collection_ts = MagicMock(return_value=None)
    dal.get_pipeline_state_value = MagicMock(return_value=None)
    dal.update_token_decimals_and_supply_bulk = MagicMock(return_value=0)
    return dal


def _make_config(**overrides: Any) -> SimpleNamespace:
    defaults: Dict[str, Any] = {
        "MONITOR_ONLY_ALLOWED_QUOTES": True,
        "ALLOWED_MONITOR_QUOTE_TOKENS": [USDC_MINT_ADDRESS],
        "ENABLE_PER_STATUS_SAMPLING": True,
        "SAMPLE_EARLY_EVERY_N": 4,
        "SAMPLE_LATE_EVERY_M": 20,
        "ENABLE_DECIMALS_PERSISTENCE": False,
        "DRYRUN_PIPELINE": False,
        "ENABLE_NOTIFICATIONS": False,
        "NOTIFICATION_INTERVAL": 120,
        "ENABLE_CYCLE_INDEX_PERSISTENCE": False,
        "PERSIST_TRADER_WINDOWS": False,
        "SIDE_COLLECTOR_SYNC_CONCURRENCY": 5,
        "SIDE_COLLECTOR_SYNC_ADD_CAP": 50,
        "SIDE_COLLECTOR_SYNC_REMOVE_CAP": 50,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _make_decimals_cache(
    known: Optional[Dict[str, int]] = None,
) -> MagicMock:
    cache = MagicMock()
    cache.fill_missing = AsyncMock(return_value=known or {})
    cache.get_supply = MagicMock(return_value="1000000000")
    return cache


def _make_cycle_state(pipeline_dal: Any, config: Any) -> CycleState:
    cs = CycleState(pipeline_dal, config, persist_interval=100)
    cs._index = 0
    return cs


def _make_volume_collector() -> MagicMock:
    vol = MagicMock()
    vol.get_pool_volumes = MagicMock(
        return_value={
            "volume_15s_usd": Decimal("120"),
            "buy_volume_usd": Decimal("80"),
            "sell_volume_usd": Decimal("40"),
            "volume_24h_usd": Decimal("55000"),
            "swap_count_24h": 1200,
            "swap_count_15s": 3,
            # The calculator's current window is the cycle's window.
            "window_start": window_15s_anchor(_SLOT_TIME),
        }
    )
    vol.add_pool = AsyncMock()
    vol.remove_pool = AsyncMock()
    vol.flush_persistence = AsyncMock()
    return vol


def _make_trader_collector() -> MagicMock:
    tc = MagicMock()
    tc.get_trader_counts = MagicMock(
        return_value={"unique_traders_15s": 2, "unique_traders_24h": 85}
    )
    tc.add_pool = AsyncMock()
    tc.remove_pool = AsyncMock()
    tc.flush_persistence = AsyncMock()
    return tc


# ---------------------------------------------------------------------------
# Pipeline builder
# ---------------------------------------------------------------------------


def _build_pipeline(
    *,
    pool_rows: Optional[List[Dict[str, Any]]] = None,
    tx_counts: Optional[Dict[str, int]] = None,
    decimals_known: Optional[Dict[str, int]] = None,
    config_overrides: Optional[Dict[str, Any]] = None,
    slot_tracker: Optional[MagicMock] = None,
    inject_stages: Optional[Dict[str, Any]] = None,
    skip_stages: Optional[set[str]] = None,
) -> tuple[CyclePipeline, Dict[str, Any]]:
    """Build a realistic stage chain with mocked I/O.

    Returns (pipeline, deps_dict) so tests can inspect/assert on mocked deps.
    """
    cfg = _make_config(**(config_overrides or {}))
    tracker = slot_tracker or _make_slot_tracker()
    tx_counter = _make_tx_counter(tx_counts)
    dal = _make_pipeline_dal(pool_rows)
    dec_cache = _make_decimals_cache(decimals_known)
    cycle_state = _make_cycle_state(dal, cfg)
    vol_col = _make_volume_collector()
    trader_col = _make_trader_collector()

    skip = skip_stages or set()

    stages: List[Any] = []
    if "sync_state" not in skip:
        stages.append(SyncStateStage(tracker))
    if "tx_drain" not in skip:
        stages.append(TxDrainStage(tx_counter))
    if "pool_fetch" not in skip:
        stages.append(PoolFetchStage(dal, cfg))
    if "side_collector_sync" not in skip:
        stages.append(
            SideCollectorSyncStage(
                cfg,
                tx_counter=tx_counter,
                volume_collector=vol_col,
                unique_trader_collector=trader_col,
            )
        )
    if "filter" not in skip:
        stages.append(FilterStage(cfg, cycle_state))
    if "decimals" not in skip:
        stages.append(DecimalsStage(dal, dec_cache, cfg))
    if "snapshot" not in skip:
        stages.append(
            inject_stages.get("snapshot", _StubSnapshotStage())
            if inject_stages
            else _StubSnapshotStage()
        )
    if "persistence" not in skip:
        stages.append(PersistenceStage(dal, cfg, vol_col, trader_col))
    if "ops_metrics" not in skip:
        stages.append(OpsMetricsStage(dal, cfg, cycle_state))

    deps = {
        "config": cfg,
        "slot_tracker": tracker,
        "tx_counter": tx_counter,
        "pipeline_dal": dal,
        "decimals_cache": dec_cache,
        "cycle_state": cycle_state,
        "volume_collector": vol_col,
        "trader_collector": trader_col,
    }
    return CyclePipeline(stages), deps


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_full_pipeline_happy_path_context_propagation() -> None:
    """All stages run in order; downstream stages see upstream outputs."""
    pipe, deps = _build_pipeline(
        pool_rows=[_POOL_ROW_A, _POOL_ROW_B],
        tx_counts={_POOL_A: 5},
        decimals_known={_TOKEN_BASE: 9},
    )

    ctx = await pipe.execute(CycleContext())

    # sync_state populated slot
    assert ctx.slot == _SLOT
    assert ctx.slot_time == _SLOT_TIME

    # pool_fetch populated pools_monitored (quote whitelist keeps both)
    assert len(ctx.pools_monitored) == 2

    # filter populated pools_sampled (ACTIVE always sampled; reference always sampled)
    assert len(ctx.pools_sampled) >= 1
    sampled_addrs = {p.pool_address for p in ctx.pools_sampled}
    assert _POOL_A in sampled_addrs  # ACTIVE → always sampled

    # decimals populated decimals_map
    assert _TOKEN_BASE in ctx.decimals_map

    # snapshot produced rows
    assert len(ctx.snapshots) >= 1
    snap = next(s for s in ctx.snapshots if s["pool_address"] == _POOL_A)
    assert snap["slot"] == _SLOT
    assert snap["timestamp"] == _SLOT_TIME
    # tx_counts from tx_drain propagated through to snapshot
    assert snap["tx_count_15s"] == 5

    # persistence called store_pool_timeseries_batch
    deps["pipeline_dal"].store_pool_timeseries_batch.assert_called_once()

    # ops_metrics updated heartbeat
    deps["pipeline_dal"].set_pipeline_state_value.assert_called()

    # Audit trail has entries for all stages
    stage_names = [name for name, _ in ctx.audit_trail]
    assert "sync_state" in stage_names
    assert "persistence" in stage_names
    assert "ops_metrics" in stage_names

    # No warnings on happy path
    assert ctx.warnings == []


@pytest.mark.asyncio
async def test_persistence_enriches_snapshots_from_side_collectors() -> None:
    """PersistenceStage merges volume/trader data into snapshots before writing."""
    pipe, deps = _build_pipeline(
        pool_rows=[_POOL_ROW_A],
        tx_counts={_POOL_A: 2},
    )

    await pipe.execute(CycleContext())

    # Verify store_pool_timeseries_batch was called
    call_args = deps["pipeline_dal"].store_pool_timeseries_batch.call_args
    persisted_rows = call_args[0][0]
    row = persisted_rows[0]

    # Volume collector data was merged
    assert row["volume_15s_usd"] == Decimal("120")
    assert row["buy_volume_15s_usd"] == Decimal("80")
    assert row["sell_volume_15s_usd"] == Decimal("40")
    assert row["volume_24h"] == Decimal("55000")

    # Trader collector data was merged
    assert row["unique_traders_15s"] == 2
    assert row["unique_traders_24h"] == 85


@pytest.mark.asyncio
async def test_tx_drain_failure_degrades_gracefully() -> None:
    """TxDrain is non-critical; failure yields empty tx_counts, cycle continues."""
    broken_counter = MagicMock()
    broken_counter.get_stats = MagicMock(side_effect=RuntimeError("counter down"))

    pipe, deps = _build_pipeline(
        pool_rows=[_POOL_ROW_A],
    )
    # Replace the TxDrainStage's counter with the broken one
    for stage in pipe.stages:
        if stage.name == "tx_drain":
            stage._tx = broken_counter
            break

    ctx = await pipe.execute(CycleContext())

    # Pipeline continued despite tx_drain failure
    assert len(ctx.snapshots) >= 1
    assert any("[tx_drain]" in w for w in ctx.warnings)
    # tx_counts context field is empty (drain failed)
    assert ctx.tx_counts == {}
    # PersistenceStage still enriches tx_count_15s from volume collector's
    # swap_count_15s as a secondary source — degraded, not zeroed
    snap = ctx.snapshots[0]
    assert snap["tx_count_15s"] == 3  # from volume collector fallback


@pytest.mark.asyncio
async def test_pool_fetch_abort_no_pools_halts_cleanly() -> None:
    """StageAbort from pool_fetch (no pools) stops the cycle without errors."""
    pipe, deps = _build_pipeline(pool_rows=[])  # No pools in DB

    ctx = await pipe.execute(CycleContext())

    # Pipeline aborted at pool_fetch
    assert ctx.pools_monitored == []
    assert ctx.snapshots == []
    # Persistence was NOT called (no data to write)
    deps["pipeline_dal"].store_pool_timeseries_batch.assert_not_called()
    # No warnings (StageAbort is a controlled exit, not a warning)
    assert ctx.warnings == []


@pytest.mark.asyncio
async def test_pool_fetch_whitelist_filters_all_aborts_cleanly() -> None:
    """If quote whitelist filters out every pool, cycle aborts gracefully."""
    mismatched_pool = dict(_POOL_ROW_A)
    # Both sides are non-whitelisted tokens → filtered out
    mismatched_pool["token2_address"] = _TOKEN_BASE

    pipe, _ = _build_pipeline(pool_rows=[mismatched_pool])

    ctx = await pipe.execute(CycleContext())

    assert ctx.pools_monitored == []
    assert ctx.snapshots == []


@pytest.mark.asyncio
async def test_decimals_failure_degrades_gracefully() -> None:
    """Decimals is non-critical; failure adds warning, snapshot still runs."""
    broken_cache = MagicMock()
    broken_cache.fill_missing = AsyncMock(side_effect=RuntimeError("cache down"))

    pipe, deps = _build_pipeline(pool_rows=[_POOL_ROW_A])
    # Sabotage decimals cache AND DB lookup to force the RecoverableStageError
    for stage in pipe.stages:
        if stage.name == "decimals":
            stage._cache = broken_cache
            stage._pipeline.get_token_decimals_batch = MagicMock(
                side_effect=RuntimeError("db down")
            )
            break

    ctx = await pipe.execute(CycleContext())

    # Decimals failure recorded as warning
    assert any("[decimals]" in w for w in ctx.warnings)
    # Pipeline continued — snapshot still produced rows
    assert len(ctx.snapshots) >= 1
    # decimals_map is empty but snapshot stage doesn't crash
    assert ctx.decimals_map == {}


@pytest.mark.asyncio
async def test_persistence_failure_does_not_block_ops_metrics() -> None:
    """Persistence is non-critical; DB write failure lets ops_metrics still run."""
    pipe, deps = _build_pipeline(pool_rows=[_POOL_ROW_A])
    deps["pipeline_dal"].store_pool_timeseries_batch = MagicMock(
        side_effect=RuntimeError("DB write failed")
    )

    ctx = await pipe.execute(CycleContext())

    # Persistence failure recorded as warning
    assert any("[persistence]" in w for w in ctx.warnings)
    # ops_metrics still ran (heartbeat update called)
    deps["pipeline_dal"].set_pipeline_state_value.assert_called()
    # Audit trail includes ops_metrics
    assert "ops_metrics" in [name for name, _ in ctx.audit_trail]


@pytest.mark.asyncio
async def test_sync_state_critical_failure_aborts_entire_cycle() -> None:
    """SyncState is critical; failure stops the pipeline before any data work."""
    broken_tracker = MagicMock()
    broken_tracker.update_sync_state = AsyncMock(
        side_effect=RuntimeError("RPC unreachable")
    )

    pipe, deps = _build_pipeline(
        pool_rows=[_POOL_ROW_A],
        slot_tracker=broken_tracker,
    )

    ctx = await pipe.execute(CycleContext())

    # No stages after sync_state ran
    assert ctx.slot == 0  # Default, never updated
    assert ctx.pools_monitored == []
    assert ctx.snapshots == []
    deps["pipeline_dal"].store_pool_timeseries_batch.assert_not_called()


@pytest.mark.asyncio
async def test_multiple_noncritical_failures_accumulate_warnings() -> None:
    """Multiple non-critical stage failures accumulate warnings without aborting."""
    pipe, deps = _build_pipeline(pool_rows=[_POOL_ROW_A])

    # Sabotage tx_drain
    for stage in pipe.stages:
        if stage.name == "tx_drain":
            stage._tx.get_stats = MagicMock(side_effect=RuntimeError("counter down"))
            break

    # Sabotage decimals
    for stage in pipe.stages:
        if stage.name == "decimals":
            stage._cache = MagicMock()
            stage._cache.fill_missing = AsyncMock(
                side_effect=RuntimeError("cache down")
            )
            stage._pipeline.get_token_decimals_batch = MagicMock(
                side_effect=RuntimeError("db down")
            )
            break

    # Sabotage persistence
    deps["pipeline_dal"].store_pool_timeseries_batch = MagicMock(
        side_effect=RuntimeError("persist down")
    )

    ctx = await pipe.execute(CycleContext())

    # All three failures recorded
    warning_sources = [w.split("]")[0].lstrip("[") for w in ctx.warnings]
    assert "tx_drain" in warning_sources
    assert "decimals" in warning_sources
    assert "persistence" in warning_sources

    # ops_metrics still ran despite upstream failures
    assert "ops_metrics" in [name for name, _ in ctx.audit_trail]


@pytest.mark.asyncio
async def test_ws_fatal_flag_set_midpipeline_aborts_remaining_stages() -> None:
    """If a stage sets ws_fatal on context, subsequent stages do not execute."""

    class _FatalInjectStage:
        """Simulates a stage that detects a fatal WS condition."""

        @property
        def name(self) -> str:
            return "fatal_injector"

        @property
        def manifest(self) -> StageManifest:
            return StageManifest(name=self.name, critical=False)

        async def process(self, ctx: CycleContext) -> CycleContext:
            return ctx.with_updates(ws_fatal=True)

    tracker_stage = _StubSnapshotStage()  # Acts as a canary
    pipe = CyclePipeline([_FatalInjectStage(), tracker_stage])
    ctx = await pipe.execute(CycleContext())

    assert ctx.ws_fatal is True
    # Audit trail has fatal_injector but NOT the canary
    stage_names = [name for name, _ in ctx.audit_trail]
    assert "fatal_injector" in stage_names
    assert "snapshot" not in stage_names


@pytest.mark.asyncio
async def test_filter_stage_exception_falls_back_to_sample_all() -> None:
    """FilterStage catches its own errors and falls back to sampling all pools."""
    pipe, deps = _build_pipeline(
        pool_rows=[_POOL_ROW_A, _POOL_ROW_B],
    )

    # Break the cycle_state to cause FilterStage internal error
    for stage in pipe.stages:
        if stage.name == "filter":
            stage._cycle_state = MagicMock()
            stage._cycle_state.current = property(
                lambda self: (_ for _ in ()).throw(RuntimeError("broken"))
            )
            break

    ctx = await pipe.execute(CycleContext())

    # Filter fell back to sample-all: pools_sampled == pools_monitored
    assert len(ctx.pools_sampled) == len(ctx.pools_monitored)
    assert len(ctx.pools_sampled) == 2


@pytest.mark.asyncio
async def test_side_collector_sync_adds_discovered_pools() -> None:
    """SideCollectorSyncStage subscribes collectors to monitored pools."""
    pipe, deps = _build_pipeline(
        pool_rows=[_POOL_ROW_A],
        skip_stages={"snapshot", "persistence", "ops_metrics", "decimals", "filter"},
    )

    await pipe.execute(CycleContext())

    # Volume collector was asked to add pool A
    deps["volume_collector"].add_pool.assert_awaited()
    add_call_args = deps["volume_collector"].add_pool.call_args
    assert add_call_args[0][0] == _POOL_A

    # Trader collector was asked to add pool A
    deps["trader_collector"].add_pool.assert_awaited()


@pytest.mark.asyncio
async def test_persistence_dry_run_skips_db_write() -> None:
    """When DRYRUN_PIPELINE is True, PersistenceStage does not write to DB."""
    pipe, deps = _build_pipeline(
        pool_rows=[_POOL_ROW_A],
        config_overrides={"DRYRUN_PIPELINE": True},
    )

    ctx = await pipe.execute(CycleContext())

    # Snapshots were produced
    assert len(ctx.snapshots) >= 1
    # But store was NOT called
    deps["pipeline_dal"].store_pool_timeseries_batch.assert_not_called()


@pytest.mark.asyncio
async def test_stage_manifest_dependency_chain_is_valid() -> None:
    """Every stage's `requires` are provided by an earlier stage in the chain."""
    pipe, _ = _build_pipeline(pool_rows=[_POOL_ROW_A])

    provided_so_far: set[str] = set()
    for stage in pipe.stages:
        manifest = stage.manifest
        missing = set(manifest.requires) - provided_so_far
        assert missing == set(), (
            f"Stage '{manifest.name}' requires {missing} "
            f"but only {provided_so_far} available from earlier stages"
        )
        provided_so_far.update(manifest.provides)


@pytest.mark.asyncio
async def test_cycle_index_advances_after_ops_metrics() -> None:
    """OpsMetricsStage advances the cycle index via CycleState.next()."""
    pipe, deps = _build_pipeline(pool_rows=[_POOL_ROW_A])
    cs = deps["cycle_state"]
    initial = cs.current

    await pipe.execute(CycleContext())

    assert cs.current == initial + 1


@pytest.mark.asyncio
async def test_empty_snapshots_skip_persistence_enrichment() -> None:
    """When snapshot stage produces no rows, persistence skips enrichment and write."""

    class _EmptySnapshotStage:
        @property
        def name(self) -> str:
            return "snapshot"

        @property
        def manifest(self) -> StageManifest:
            return StageManifest(
                name=self.name,
                requires=["pools_sampled", "decimals_map", "slot"],
                provides=["snapshots"],
                critical=False,
            )

        async def process(self, ctx: CycleContext) -> CycleContext:
            return ctx.with_updates(snapshots=[])

    pipe, deps = _build_pipeline(
        pool_rows=[_POOL_ROW_A],
        inject_stages={"snapshot": _EmptySnapshotStage()},
    )

    ctx = await pipe.execute(CycleContext())

    assert ctx.snapshots == []
    deps["pipeline_dal"].store_pool_timeseries_batch.assert_not_called()
    # ops_metrics still ran
    assert "ops_metrics" in [name for name, _ in ctx.audit_trail]


@pytest.mark.asyncio
async def test_pool_fetch_db_error_raises_critical_and_aborts() -> None:
    """PoolFetchStage wraps unexpected DB errors as CriticalStageError."""
    pipe, deps = _build_pipeline(pool_rows=[_POOL_ROW_A])
    # Sabotage the DB call to raise an unexpected error
    deps["pipeline_dal"].get_pools_by_status = MagicMock(
        side_effect=ConnectionError("DB connection lost")
    )

    ctx = await pipe.execute(CycleContext())

    # Critical error from pool_fetch aborted the cycle
    assert ctx.pools_monitored == []
    assert ctx.snapshots == []
    deps["pipeline_dal"].store_pool_timeseries_batch.assert_not_called()


@pytest.mark.asyncio
async def test_context_immutability_between_stages() -> None:
    """Stages return new context instances; original context is not mutated."""
    original = CycleContext(cycle_index=42)
    pipe, _ = _build_pipeline(pool_rows=[_POOL_ROW_A])

    result = await pipe.execute(original)

    # Original context should be unchanged
    assert original.slot == 0
    assert original.pools_monitored == []
    assert original.snapshots == []
    assert original.audit_trail == []

    # Result has updated values
    assert result.slot == _SLOT
    assert len(result.snapshots) >= 1
    assert len(result.audit_trail) > 0
    # cycle_index carried through
    assert result.cycle_index == 42


@pytest.mark.asyncio
async def test_sampling_skips_early_cooldown_on_wrong_cycle() -> None:
    """EARLY_COOLDOWN pools are skipped when cycle_index % SAMPLE_EARLY_EVERY_N != 0."""
    pipe, deps = _build_pipeline(
        pool_rows=[_POOL_ROW_B],  # EARLY_COOLDOWN reference=True
        config_overrides={"SAMPLE_EARLY_EVERY_N": 4},
    )
    # Set cycle_state to index 1 (not divisible by 4)
    deps["cycle_state"]._index = 1

    ctx = await pipe.execute(CycleContext())

    # Reference pools are always sampled regardless of cooldown status
    # But a non-reference EARLY_COOLDOWN pool at cycle_index=1 would be skipped
    # Pool B is a reference pool, so it should still be sampled
    sampled_addrs = {p.pool_address for p in ctx.pools_sampled}
    assert _POOL_B in sampled_addrs


@pytest.mark.asyncio
async def test_nonreference_early_cooldown_skipped_off_cycle() -> None:
    """Non-reference EARLY_COOLDOWN pool is skipped on non-matching cycle index."""
    early_non_ref = dict(_POOL_ROW_B)
    early_non_ref["is_reference_pool"] = False

    pipe, deps = _build_pipeline(
        pool_rows=[_POOL_ROW_A, early_non_ref],  # ACTIVE + EARLY non-ref
        config_overrides={"SAMPLE_EARLY_EVERY_N": 4},
    )
    # cycle_index 1 → not divisible by 4 → EARLY skipped
    deps["cycle_state"]._index = 1

    ctx = await pipe.execute(CycleContext())

    sampled_addrs = {p.pool_address for p in ctx.pools_sampled}
    assert _POOL_A in sampled_addrs  # ACTIVE always sampled
    assert _POOL_B not in sampled_addrs  # EARLY non-ref skipped
