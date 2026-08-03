"""Unit tests for `helios.orchestrator.pipeline.stages.ml_grid_stage`."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict
from unittest.mock import MagicMock, create_autospec

import pytest

from helios.collectors.pool_snapshotter import PoolSnapshotter
from helios.constants import WSOL_MINT_ADDRESS
from helios.orchestrator.pipeline.interfaces import CycleContext, PoolRecord
from helios.orchestrator.pipeline.stages.snapshot_stage import SnapshotStage
from helios.orchestrator.state.decoder_probe_cache import DecoderProbeCache
from helios.providers.rpc_client import RpcClient
from helios.orchestrator.pipeline.stages.ml_grid_stage import (
    MLGridStage,
    _ensure_aware_utc,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

UTC = timezone.utc

# A fixed slot_time aligned to a 15-second boundary for deterministic tests.
SLOT_TIME = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)
WINDOW_START = SLOT_TIME  # 12:00:00 is already on a 15s boundary
GRID_TS = WINDOW_START + timedelta(seconds=15)  # 12:00:15

# Pool created 10 minutes ago — well within default max_age_m=120.
CREATED_RECENT = SLOT_TIME - timedelta(minutes=10)

# Pool created 3 hours ago — outside default max_age_m=120.
CREATED_OLD = SLOT_TIME - timedelta(hours=3)


def _make_config(
    *,
    enabled: bool = True,
    max_age: int = 120,
    retention: int = 4,
) -> MagicMock:
    cfg = MagicMock()
    cfg.ENABLE_POOL_GRID_15S_ML = enabled
    cfg.LIVE_GRID_MAX_AGE_MINUTES = max_age
    cfg.LIVE_GRID_RETENTION_HOURS = retention
    return cfg


def _make_pipeline(
    *,
    created_times: dict[str, datetime] | None = None,
    last_swap_ts: dict[str, datetime] | None = None,
) -> MagicMock:
    dal = MagicMock()
    dal.get_pool_created_times.return_value = created_times or {}
    dal.get_last_swap_timestamps.return_value = last_swap_ts or {}
    dal.upsert_grid_batch.return_value = True
    dal.delete_old_live_grid_rows.return_value = 0
    return dal


def _make_volume_collector(
    volumes: dict[str, Dict[str, Any]] | None = None,
) -> MagicMock:
    vc = MagicMock()
    vc.calculator = MagicMock()
    vc.calculator.pool_states = {}
    volumes = volumes or {}
    vc.get_pool_volumes.side_effect = lambda pid: volumes.get(
        pid,
        {
            "volume_15s_usd": Decimal(0),
            "buy_volume_usd": Decimal(0),
            "sell_volume_usd": Decimal(0),
            "swap_count_15s": 0,
            "window_start": None,
            "last_swap_ts": None,
        },
    )
    return vc


def _snap(
    pool_address: str,
    *,
    price: Decimal | None = Decimal("1.5"),
    liquidity: Decimal | None = Decimal("50000"),
    tx_count: int = 3,
    unique_traders: int = 2,
    timestamp: datetime | None = None,
) -> dict[str, Any]:
    return {
        "pool_address": pool_address,
        "token1_price_vs_token2": price,
        "liquidity_usd": liquidity,
        "tx_count_15s": tx_count,
        "unique_traders_15s": unique_traders,
        "timestamp": timestamp or SLOT_TIME,
    }


def _ctx(
    snapshots: list[dict[str, Any]] | None = None,
    *,
    cycle_index: int = 1,
    slot_time: datetime | None = None,
) -> CycleContext:
    return CycleContext(
        snapshots=snapshots or [],
        cycle_index=cycle_index,
        slot_time=slot_time or SLOT_TIME,
    )


# ---------------------------------------------------------------------------
# _ensure_aware_utc
# ---------------------------------------------------------------------------


class TestEnsureAwareUtc:
    def test_naive_datetime_becomes_utc(self) -> None:
        naive = datetime(2026, 1, 1, 12, 0, 0)
        result = _ensure_aware_utc(naive)
        assert result.tzinfo == UTC

    def test_utc_datetime_unchanged(self) -> None:
        aware = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
        assert _ensure_aware_utc(aware) == aware

    def test_non_utc_timezone_converted(self) -> None:
        est = timezone(timedelta(hours=-5))
        dt = datetime(2026, 1, 1, 12, 0, 0, tzinfo=est)
        result = _ensure_aware_utc(dt)
        assert result.tzinfo == UTC
        assert result.hour == 17  # 12 EST = 17 UTC


# ---------------------------------------------------------------------------
# Feature flag / early exits
# ---------------------------------------------------------------------------


class TestFeatureFlagAndEarlyExits:
    @pytest.mark.asyncio
    async def test_disabled_flag_returns_ctx_unchanged(self) -> None:
        stage = MLGridStage(
            pipeline=_make_pipeline(),
            config=_make_config(enabled=False),
            volume_collector=None,
        )
        ctx = _ctx(snapshots=[_snap("POOL_A")])
        result = await stage.process(ctx)
        assert result is ctx

    @pytest.mark.asyncio
    async def test_empty_snapshots_returns_ctx_unchanged(self) -> None:
        stage = MLGridStage(
            pipeline=_make_pipeline(),
            config=_make_config(),
            volume_collector=None,
        )
        ctx = _ctx(snapshots=[])
        result = await stage.process(ctx)
        assert result is ctx

    @pytest.mark.asyncio
    async def test_no_eligible_pools_returns_ctx_unchanged(self) -> None:
        """All pools too old → no rows built."""
        stage = MLGridStage(
            pipeline=_make_pipeline(created_times={"OLD": CREATED_OLD}),
            config=_make_config(),
            volume_collector=None,
        )
        ctx = _ctx(snapshots=[_snap("OLD")])
        result = await stage.process(ctx)
        assert result is ctx


# ---------------------------------------------------------------------------
# Happy path — single pool, no volume collector
# ---------------------------------------------------------------------------


class TestHappyPathNoVolume:
    @pytest.mark.asyncio
    async def test_writes_grid_row_with_correct_fields(self) -> None:
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        ctx = _ctx(snapshots=[_snap("P1")])
        result = await stage.process(ctx)

        dal.upsert_grid_batch.assert_called_once()
        rows = dal.upsert_grid_batch.call_args[0][0]
        assert len(rows) == 1

        row = rows[0]
        assert row["dataset_id"] == "live"
        assert row["pool_id"] == "P1"
        assert row["grid_ts"] == GRID_TS
        assert row["source_mode"] == "live_derived"
        assert row["has_swap"] is True
        assert row["is_imputed_no_swap"] is False
        assert row["swap_count_15s"] == 0
        assert row["volume_15s_usd"] == Decimal(0)
        assert row["buy_volume_15s_usd"] == Decimal(0)
        assert row["sell_volume_15s_usd"] == Decimal(0)
        assert row["tx_count_15s"] == 3
        assert row["quality_flags"]["priced_volume_available"] is False
        assert row["quality_flags"]["unpriced_activity"] is True
        assert row["unique_traders_15s"] == 2
        assert row["price_state"] == Decimal("1.5")
        assert row["liquidity_usd"] == Decimal("50000")
        assert row["price_source"] == "rpc_state"
        assert row["liquidity_source"] == "rpc_state"
        assert result is ctx

    @pytest.mark.asyncio
    async def test_price_state_unchanged_when_resolved_liquidity_flag_toggles(
        self, monkeypatch, mock_app_config
    ) -> None:
        """Phase-1 liquidity cutover must not change downstream dense-frame price_state."""
        import helios.orchestrator.pipeline.stages.snapshot_stage as snapshot_stage_module

        def _raise_metrics(*_args, **_kwargs) -> None:
            raise RuntimeError("metrics disabled for unit tests")

        monkeypatch.setattr(snapshot_stage_module, "init_metrics", _raise_metrics)

        rpc = create_autospec(RpcClient, instance=True, spec_set=True)
        snapshotter = create_autospec(PoolSnapshotter, instance=True, spec_set=True)
        probe_cache = create_autospec(DecoderProbeCache, instance=True, spec_set=True)
        price_oracle = MagicMock()
        price_oracle.get_canary.return_value = (Decimal("100"),)

        pool = PoolRecord(
            pool_address="P1",
            program_id="Program111",
            token1_address=WSOL_MINT_ADDRESS,
            token1_account="vault1",
            token2_address="TokenMain111",
            token2_account="vault2",
            status="ACTIVE",
            settlement_mint=WSOL_MINT_ADDRESS,
            settlement_side="token1",
            pair_role_version=1,
        )
        snap = {
            "slot": 1,
            "base_reserve": Decimal("2"),
            "quote_reserve": Decimal("100"),
            "price": Decimal("50"),
            "tvl_quote": Decimal("200"),
            "tx_count_15s": 3,
        }

        mock_app_config.SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT = False
        legacy_stage = SnapshotStage(
            config=mock_app_config,
            rpc=rpc,
            snapshotter=snapshotter,
            probe_cache=probe_cache,
            price_oracle=price_oracle,
        )
        legacy_row = legacy_stage._to_timeseries_row(pool, snap, SLOT_TIME)

        mock_app_config.SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT = True
        resolved_stage = SnapshotStage(
            config=mock_app_config,
            rpc=rpc,
            snapshotter=snapshotter,
            probe_cache=probe_cache,
            price_oracle=price_oracle,
        )
        resolved_row = resolved_stage._to_timeseries_row(pool, snap, SLOT_TIME)

        legacy_dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        resolved_dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        legacy_grid = MLGridStage(
            pipeline=legacy_dal,
            config=_make_config(),
            volume_collector=None,
        )
        resolved_grid = MLGridStage(
            pipeline=resolved_dal,
            config=_make_config(),
            volume_collector=None,
        )

        await legacy_grid.process(_ctx(snapshots=[legacy_row]))
        await resolved_grid.process(_ctx(snapshots=[resolved_row]))

        legacy_price_state = legacy_dal.upsert_grid_batch.call_args[0][0][0][
            "price_state"
        ]
        resolved_price_state = resolved_dal.upsert_grid_batch.call_args[0][0][0][
            "price_state"
        ]

        assert legacy_row["liquidity_usd"] is None
        assert resolved_row["liquidity_usd"] == Decimal("400")
        assert legacy_price_state == Decimal("50")
        assert resolved_price_state == Decimal("50")


# ---------------------------------------------------------------------------
# Happy path — with volume collector (aligned window)
# ---------------------------------------------------------------------------


class TestHappyPathWithVolume:
    @pytest.mark.asyncio
    async def test_aligned_volume_window_populates_swap_fields(self) -> None:
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        vols = {
            "P1": {
                "volume_15s_usd": Decimal("100.5"),
                "buy_volume_usd": Decimal("60"),
                "sell_volume_usd": Decimal("40.5"),
                "swap_count_15s": 5,
                "window_start": WINDOW_START,
                "last_swap_ts": SLOT_TIME - timedelta(seconds=3),
            }
        }
        vc = _make_volume_collector(vols)
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=vc)

        await stage.process(_ctx(snapshots=[_snap("P1")]))

        rows = dal.upsert_grid_batch.call_args[0][0]
        row = rows[0]
        assert row["has_swap"] is True
        assert row["swap_count_15s"] == 5
        assert row["volume_15s_usd"] == Decimal("100.5")
        assert row["buy_volume_15s_usd"] == Decimal("60")
        assert row["sell_volume_15s_usd"] == Decimal("40.5")
        assert row["seconds_since_last_swap"] is not None
        assert row["quality_flags"] == {"priced_volume_available": True}

    @pytest.mark.asyncio
    async def test_misaligned_volume_window_zeroes_volume(self) -> None:
        """Volume window from a different cycle → treated as no-swap."""
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        different_window = WINDOW_START - timedelta(seconds=15)
        vols = {
            "P1": {
                "volume_15s_usd": Decimal("999"),
                "buy_volume_usd": Decimal("999"),
                "sell_volume_usd": Decimal("999"),
                "swap_count_15s": 10,
                "window_start": different_window,
                "last_swap_ts": None,
            }
        }
        vc = _make_volume_collector(vols)
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=vc)

        await stage.process(_ctx(snapshots=[_snap("P1")]))

        rows = dal.upsert_grid_batch.call_args[0][0]
        row = rows[0]
        assert row["swap_count_15s"] == 0
        assert row["has_swap"] is True
        assert row["volume_15s_usd"] == Decimal(0)
        assert row["quality_flags"]["volume_window_mismatch"] is True
        assert row["quality_flags"]["priced_volume_available"] is False
        assert row["quality_flags"]["unpriced_activity"] is True


# ---------------------------------------------------------------------------
# Swap warm-up
# ---------------------------------------------------------------------------


class TestSwapWarmup:
    @pytest.mark.asyncio
    async def test_warmup_populates_pool_state_last_swap_ts(self) -> None:
        swap_ts = SLOT_TIME - timedelta(minutes=2)
        dal = _make_pipeline(
            created_times={"P1": CREATED_RECENT},
            last_swap_ts={"P1": swap_ts},
        )
        vc = _make_volume_collector()
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=vc)

        await stage.process(_ctx(snapshots=[_snap("P1")]))

        # Warmup should have set last_swap_ts on the pool state.
        state = vc.calculator.pool_states["P1"]
        assert state.last_swap_ts == swap_ts.replace(tzinfo=UTC)

    @pytest.mark.asyncio
    async def test_warmup_runs_only_once(self) -> None:
        dal = _make_pipeline(
            created_times={"P1": CREATED_RECENT},
            last_swap_ts={},
        )
        vc = _make_volume_collector()
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=vc)

        await stage.process(_ctx(snapshots=[_snap("P1")]))
        await stage.process(_ctx(snapshots=[_snap("P1")]))

        # get_last_swap_timestamps called exactly once even across two cycles.
        assert dal.get_last_swap_timestamps.call_count == 1

    @pytest.mark.asyncio
    async def test_warmup_skipped_when_no_volume_collector(self) -> None:
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        await stage.process(_ctx(snapshots=[_snap("P1")]))

        dal.get_last_swap_timestamps.assert_not_called()

    @pytest.mark.asyncio
    async def test_pre_set_warmup_failed_flag_writes_restart_quality_flag(self) -> None:
        """Directly pre-set _swap_warmup_failed to exercise quality_flags branch
        without asyncio.to_thread (which confuses coverage.py line tracking).
        """
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        vc = _make_volume_collector()
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=vc)
        stage._swap_warmup_failed = True
        stage._swap_warmup_done = True

        await stage.process(_ctx(snapshots=[_snap("P1")]))

        rows = dal.upsert_grid_batch.call_args[0][0]
        assert rows[0]["quality_flags"]["restart_warmup"] is True

    @pytest.mark.asyncio
    async def test_warmup_failure_sets_quality_flag(self) -> None:
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        dal.get_last_swap_timestamps.side_effect = RuntimeError("db down")
        vc = _make_volume_collector()
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=vc)

        await stage.process(_ctx(snapshots=[_snap("P1")]))

        rows = dal.upsert_grid_batch.call_args[0][0]
        assert rows[0]["quality_flags"]["restart_warmup"] is True
        assert stage._swap_warmup_failed is True


# ---------------------------------------------------------------------------
# Created-time cache
# ---------------------------------------------------------------------------


class TestCreatedTimeCache:
    @pytest.mark.asyncio
    async def test_caches_created_times_across_cycles(self) -> None:
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        await stage.process(_ctx(snapshots=[_snap("P1")]))
        await stage.process(_ctx(snapshots=[_snap("P1")]))

        # Second cycle should not re-fetch P1.
        assert dal.get_pool_created_times.call_count == 1

    @pytest.mark.asyncio
    async def test_fetches_only_missing_pools(self) -> None:
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        # First cycle caches P1.
        await stage.process(_ctx(snapshots=[_snap("P1")]))

        # Second cycle adds P2 — should only fetch P2.
        dal.get_pool_created_times.return_value = {"P2": CREATED_RECENT}
        await stage.process(_ctx(snapshots=[_snap("P1"), _snap("P2")]))

        second_call_args = dal.get_pool_created_times.call_args[0][0]
        assert second_call_args == ["P2"]

    @pytest.mark.asyncio
    async def test_db_failure_returns_partial_cache(self) -> None:
        """If the DB fetch fails, pools already cached are still eligible."""
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        await stage.process(_ctx(snapshots=[_snap("P1")]))

        # DB fails on second call, but P1 is cached.
        dal.get_pool_created_times.side_effect = RuntimeError("db err")
        await stage.process(_ctx(snapshots=[_snap("P1"), _snap("P2")]))

        # P1 row still written, P2 silently skipped.
        rows = dal.upsert_grid_batch.call_args[0][0]
        assert len(rows) == 1
        assert rows[0]["pool_id"] == "P1"


# ---------------------------------------------------------------------------
# Retention cleanup
# ---------------------------------------------------------------------------


class TestRetention:
    @pytest.mark.asyncio
    async def test_retention_runs_on_cycle_divisible_by_20(self) -> None:
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        await stage.process(_ctx(snapshots=[_snap("P1")], cycle_index=20))

        dal.delete_old_live_grid_rows.assert_called_once_with(retention_hours=4)

    @pytest.mark.asyncio
    async def test_retention_skipped_on_non_divisible_cycle(self) -> None:
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        await stage.process(_ctx(snapshots=[_snap("P1")], cycle_index=7))

        dal.delete_old_live_grid_rows.assert_not_called()

    @pytest.mark.asyncio
    async def test_retention_failure_does_not_raise(self) -> None:
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        dal.delete_old_live_grid_rows.side_effect = RuntimeError("timeout")
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        # Should not raise.
        await stage.process(_ctx(snapshots=[_snap("P1")], cycle_index=0))


# ---------------------------------------------------------------------------
# Upsert failure (non-critical)
# ---------------------------------------------------------------------------


class TestUpsertFailure:
    @pytest.mark.asyncio
    async def test_upsert_failure_returns_ctx_without_raising(self) -> None:
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        dal.upsert_grid_batch.side_effect = RuntimeError("write failed")
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        ctx = _ctx(snapshots=[_snap("P1")])
        result = await stage.process(ctx)
        assert result is ctx

    @pytest.mark.asyncio
    async def test_upsert_failure_skips_retention(self) -> None:
        """If the write fails, retention should never run."""
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        dal.upsert_grid_batch.side_effect = RuntimeError("write failed")
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        await stage.process(_ctx(snapshots=[_snap("P1")], cycle_index=0))

        dal.delete_old_live_grid_rows.assert_not_called()


# ---------------------------------------------------------------------------
# Boring edge cases
# ---------------------------------------------------------------------------


class TestBoringEdgeCases:
    @pytest.mark.asyncio
    async def test_snapshot_missing_pool_address_key(self) -> None:
        """Snapshot dict without pool_address → silently skipped."""
        dal = _make_pipeline(created_times={})
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        snap_no_addr: dict[str, Any] = {"token1_price_vs_token2": Decimal("1")}
        ctx = _ctx(snapshots=[snap_no_addr])
        result = await stage.process(ctx)
        assert result is ctx

    @pytest.mark.asyncio
    async def test_snapshot_with_empty_string_pool_address(self) -> None:
        """Empty string pool_address → skipped by the `pool_address` filter."""
        dal = _make_pipeline(created_times={})
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        ctx = _ctx(snapshots=[_snap("")])
        result = await stage.process(ctx)
        assert result is ctx

    @pytest.mark.asyncio
    async def test_snapshot_with_none_pool_address(self) -> None:
        dal = _make_pipeline(created_times={})
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        snap: dict[str, Any] = {
            "pool_address": None,
            "token1_price_vs_token2": Decimal("1"),
        }
        ctx = _ctx(snapshots=[snap])
        result = await stage.process(ctx)
        assert result is ctx

    @pytest.mark.asyncio
    async def test_pool_at_exact_max_age_boundary(self) -> None:
        """Pool age == max_age_m → eligible (<=)."""
        exactly_at_limit = SLOT_TIME - timedelta(minutes=120)
        dal = _make_pipeline(created_times={"P1": exactly_at_limit})
        stage = MLGridStage(
            pipeline=dal, config=_make_config(max_age=120), volume_collector=None
        )

        await stage.process(_ctx(snapshots=[_snap("P1")]))

        dal.upsert_grid_batch.assert_called_once()
        rows = dal.upsert_grid_batch.call_args[0][0]
        assert len(rows) == 1

    @pytest.mark.asyncio
    async def test_pool_one_second_past_max_age(self) -> None:
        """Pool age just over max_age_m → ineligible."""
        one_past = SLOT_TIME - timedelta(minutes=120, seconds=1)
        dal = _make_pipeline(created_times={"P1": one_past})
        stage = MLGridStage(
            pipeline=dal, config=_make_config(max_age=120), volume_collector=None
        )

        ctx = _ctx(snapshots=[_snap("P1")])
        result = await stage.process(ctx)
        assert result is ctx
        dal.upsert_grid_batch.assert_not_called()

    @pytest.mark.asyncio
    async def test_none_tx_count_and_unique_traders_default_to_zero(self) -> None:
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        snap: dict[str, Any] = {
            "pool_address": "P1",
            "token1_price_vs_token2": None,
            "liquidity_usd": None,
            "tx_count_15s": None,
            "unique_traders_15s": None,
            "timestamp": SLOT_TIME,
        }
        await stage.process(_ctx(snapshots=[snap]))

        rows = dal.upsert_grid_batch.call_args[0][0]
        assert rows[0]["tx_count_15s"] == 0
        assert rows[0]["unique_traders_15s"] == 0

    @pytest.mark.asyncio
    async def test_non_datetime_snapshot_timestamp(self) -> None:
        """If timestamp is a string instead of datetime, state_ts → None."""
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        snap = _snap("P1", timestamp=None)
        snap["timestamp"] = "2026-01-15T12:00:00"  # string, not datetime
        await stage.process(_ctx(snapshots=[snap]))

        rows = dal.upsert_grid_batch.call_args[0][0]
        assert rows[0]["state_ts"] is None
        assert rows[0]["seconds_since_last_state_update"] is None

    @pytest.mark.asyncio
    async def test_multiple_pools_mixed_eligibility(self) -> None:
        """Mix of eligible and ineligible pools — only eligible ones written."""
        dal = _make_pipeline(
            created_times={
                "P1": CREATED_RECENT,
                "P2": CREATED_OLD,
                "P3": CREATED_RECENT,
            }
        )
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        snaps = [_snap("P1"), _snap("P2"), _snap("P3")]
        await stage.process(_ctx(snapshots=snaps))

        rows = dal.upsert_grid_batch.call_args[0][0]
        pool_ids = {r["pool_id"] for r in rows}
        assert pool_ids == {"P1", "P3"}

    @pytest.mark.asyncio
    async def test_naive_slot_time_handled_correctly(self) -> None:
        """Naive slot_time on ctx should be treated as UTC."""
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        naive_slot = datetime(2026, 1, 15, 12, 0, 0)  # no tzinfo
        ctx = _ctx(snapshots=[_snap("P1")], slot_time=naive_slot)
        await stage.process(ctx)

        rows = dal.upsert_grid_batch.call_args[0][0]
        assert rows[0]["grid_ts"].tzinfo is not None


# ---------------------------------------------------------------------------
# Poison-pill edge cases
# ---------------------------------------------------------------------------


class _PoisonDatetime(datetime):
    """A datetime subclass that raises on timezone operations.

    Passes isinstance(_, datetime) but explodes during _ensure_aware_utc,
    simulating corrupt data from an external source.
    """

    def replace(self, **kwargs):  # type: ignore[override]
        raise OverflowError("poison datetime")

    def astimezone(self, tz=None):
        raise OverflowError("poison datetime")


class TestPoisonPills:
    @pytest.mark.asyncio
    async def test_last_swap_ts_in_future_yields_none_seconds(self) -> None:
        """last_swap_ts after grid_ts → delta is negative → None."""
        future_swap = GRID_TS + timedelta(seconds=10)
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        vols = {
            "P1": {
                "volume_15s_usd": Decimal("10"),
                "buy_volume_usd": Decimal("5"),
                "sell_volume_usd": Decimal("5"),
                "swap_count_15s": 1,
                "window_start": WINDOW_START,
                "last_swap_ts": future_swap,
            }
        }
        vc = _make_volume_collector(vols)
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=vc)

        await stage.process(_ctx(snapshots=[_snap("P1")]))

        rows = dal.upsert_grid_batch.call_args[0][0]
        assert rows[0]["seconds_since_last_swap"] is None

    @pytest.mark.asyncio
    async def test_state_ts_in_future_yields_none_seconds(self) -> None:
        """Snapshot timestamp after grid_ts → negative delta → None."""
        future_ts = GRID_TS + timedelta(seconds=5)
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        await stage.process(_ctx(snapshots=[_snap("P1", timestamp=future_ts)]))

        rows = dal.upsert_grid_batch.call_args[0][0]
        assert rows[0]["seconds_since_last_state_update"] is None

    @pytest.mark.asyncio
    async def test_volume_window_start_is_non_datetime(self) -> None:
        """window_start is a string → treated as None → mismatch flag."""
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        vols = {
            "P1": {
                "volume_15s_usd": Decimal("50"),
                "buy_volume_usd": Decimal("30"),
                "sell_volume_usd": Decimal("20"),
                "swap_count_15s": 3,
                "window_start": "2026-01-15T12:00:00",  # string, not datetime
                "last_swap_ts": None,
            }
        }
        vc = _make_volume_collector(vols)
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=vc)

        await stage.process(_ctx(snapshots=[_snap("P1")]))

        rows = dal.upsert_grid_batch.call_args[0][0]
        assert rows[0]["quality_flags"]["volume_window_mismatch"] is True
        assert rows[0]["swap_count_15s"] == 0

    @pytest.mark.asyncio
    async def test_warmup_per_pool_exception_skips_that_pool_only(self) -> None:
        """If setting last_swap_ts on one pool raises, other pools still warm up."""
        bad_ts = MagicMock()
        bad_ts.tzinfo = UTC
        bad_ts.utcoffset.return_value = timedelta(0)
        bad_ts.astimezone.side_effect = OverflowError("bad datetime")

        good_ts = SLOT_TIME - timedelta(minutes=1)
        dal = _make_pipeline(
            created_times={"P1": CREATED_RECENT, "P2": CREATED_RECENT},
            last_swap_ts={"P1": bad_ts, "P2": good_ts},
        )
        vc = _make_volume_collector()
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=vc)

        await stage.process(_ctx(snapshots=[_snap("P1"), _snap("P2")]))

        # P2's state should still be warmed up.
        assert "P2" in vc.calculator.pool_states
        state_p2 = vc.calculator.pool_states["P2"]
        assert state_p2.last_swap_ts == good_ts.replace(tzinfo=UTC)

    @pytest.mark.asyncio
    async def test_quality_flag_last_swap_ts_unavailable(self) -> None:
        """Volume collector present, no swap in window, no last_swap_ts → flag set."""
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        vols = {
            "P1": {
                "volume_15s_usd": Decimal(0),
                "buy_volume_usd": Decimal(0),
                "sell_volume_usd": Decimal(0),
                "swap_count_15s": 0,
                "window_start": None,
                "last_swap_ts": None,
            }
        }
        vc = _make_volume_collector(vols)
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=vc)

        await stage.process(_ctx(snapshots=[_snap("P1")]))

        rows = dal.upsert_grid_batch.call_args[0][0]
        assert rows[0]["quality_flags"]["last_swap_ts_unavailable"] is True

    @pytest.mark.asyncio
    async def test_config_max_age_none_defaults_to_120(self) -> None:
        """If LIVE_GRID_MAX_AGE_MINUTES is None, fallback to 120."""
        cfg = _make_config()
        cfg.LIVE_GRID_MAX_AGE_MINUTES = None
        pool_at_119 = SLOT_TIME - timedelta(minutes=119)
        dal = _make_pipeline(created_times={"P1": pool_at_119})
        stage = MLGridStage(pipeline=dal, config=cfg, volume_collector=None)

        await stage.process(_ctx(snapshots=[_snap("P1")]))

        dal.upsert_grid_batch.assert_called_once()

    @pytest.mark.asyncio
    async def test_config_retention_none_defaults_to_4(self) -> None:
        """If LIVE_GRID_RETENTION_HOURS is None, fallback to 4."""
        cfg = _make_config()
        cfg.LIVE_GRID_RETENTION_HOURS = None
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        stage = MLGridStage(pipeline=dal, config=cfg, volume_collector=None)

        await stage.process(_ctx(snapshots=[_snap("P1")], cycle_index=0))

        dal.delete_old_live_grid_rows.assert_called_once_with(retention_hours=4)

    @pytest.mark.asyncio
    async def test_non_integer_pool_address_in_snapshot(self) -> None:
        """pool_address that is an int (not str) → skipped by isinstance check."""
        dal = _make_pipeline(created_times={})
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        snap: dict[str, Any] = {
            "pool_address": 12345,
            "token1_price_vs_token2": Decimal("1"),
            "timestamp": SLOT_TIME,
        }
        ctx = _ctx(snapshots=[snap])
        result = await stage.process(ctx)
        assert result is ctx

    @pytest.mark.asyncio
    async def test_cycle_index_zero_triggers_retention(self) -> None:
        """cycle_index=0 is divisible by 20 → retention runs."""
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        await stage.process(_ctx(snapshots=[_snap("P1")], cycle_index=0))

        dal.delete_old_live_grid_rows.assert_called_once()

    @pytest.mark.asyncio
    async def test_warmup_creates_pool_state_if_missing(self) -> None:
        """Warmup for a pool not yet in pool_states should create a new PoolVolumeState."""
        swap_ts = SLOT_TIME - timedelta(minutes=5)
        dal = _make_pipeline(
            created_times={"NEW_POOL": CREATED_RECENT},
            last_swap_ts={"NEW_POOL": swap_ts},
        )
        vc = _make_volume_collector()
        assert "NEW_POOL" not in vc.calculator.pool_states

        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=vc)
        await stage.process(_ctx(snapshots=[_snap("NEW_POOL")]))

        assert "NEW_POOL" in vc.calculator.pool_states
        assert vc.calculator.pool_states["NEW_POOL"].pool_id == "NEW_POOL"

    @pytest.mark.asyncio
    async def test_seconds_since_last_swap_truncated_to_int(self) -> None:
        """Fractional seconds → truncated to int, not rounded."""
        # last_swap_ts 2.7 seconds before grid_ts → seconds_since_last_swap = 2
        last_swap = GRID_TS - timedelta(seconds=2, milliseconds=700)
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        vols = {
            "P1": {
                "volume_15s_usd": Decimal("10"),
                "buy_volume_usd": Decimal("5"),
                "sell_volume_usd": Decimal("5"),
                "swap_count_15s": 1,
                "window_start": WINDOW_START,
                "last_swap_ts": last_swap,
            }
        }
        vc = _make_volume_collector(vols)
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=vc)

        await stage.process(_ctx(snapshots=[_snap("P1")]))

        rows = dal.upsert_grid_batch.call_args[0][0]
        assert rows[0]["seconds_since_last_swap"] == 2

    @pytest.mark.asyncio
    async def test_corrupt_created_time_in_cache_skips_pool(self) -> None:
        """Non-datetime in created_time_cache → age calculation fails → pool skipped."""
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        # Inject a corrupt value directly into the cache.
        stage._created_time_cache["P_BAD"] = "not-a-datetime"  # type: ignore[assignment]
        stage._created_time_cache["P1"] = CREATED_RECENT

        ctx = _ctx(snapshots=[_snap("P_BAD"), _snap("P1")])
        await stage.process(ctx)

        # P_BAD silently skipped, P1 still processed.
        rows = dal.upsert_grid_batch.call_args[0][0]
        pool_ids = {r["pool_id"] for r in rows}
        assert pool_ids == {"P1"}

    @pytest.mark.asyncio
    async def test_poison_last_swap_ts_caught_gracefully(self) -> None:
        """A datetime that raises during tz conversion → seconds_since_last_swap = None."""
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        poison_ts = _PoisonDatetime(2026, 1, 15, 11, 59, 50)
        vols = {
            "P1": {
                "volume_15s_usd": Decimal(0),
                "buy_volume_usd": Decimal(0),
                "sell_volume_usd": Decimal(0),
                "swap_count_15s": 0,
                "window_start": None,
                "last_swap_ts": poison_ts,
            }
        }
        vc = _make_volume_collector(vols)
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=vc)

        await stage.process(_ctx(snapshots=[_snap("P1")]))

        rows = dal.upsert_grid_batch.call_args[0][0]
        assert rows[0]["seconds_since_last_swap"] is None

    @pytest.mark.asyncio
    async def test_slot_time_mid_window_floors_correctly(self) -> None:
        """slot_time at :07 → window_start at :00 → grid_ts at :15."""
        mid_window = datetime(2026, 1, 15, 12, 0, 7, tzinfo=UTC)
        dal = _make_pipeline(created_times={"P1": CREATED_RECENT})
        stage = MLGridStage(pipeline=dal, config=_make_config(), volume_collector=None)

        await stage.process(_ctx(snapshots=[_snap("P1")], slot_time=mid_window))

        rows = dal.upsert_grid_batch.call_args[0][0]
        assert rows[0]["grid_ts"] == datetime(2026, 1, 15, 12, 0, 15, tzinfo=UTC)
