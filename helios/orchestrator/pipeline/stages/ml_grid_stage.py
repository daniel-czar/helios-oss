# helios/orchestrator/pipeline/stages/ml_grid_stage.py
"""MLGridStage: derive a canonical 15s ML grid row per pool per cycle.

This stage is intentionally non-critical. It writes derived rows into
`pool_grid_15s_ml` with dataset_id='live' for serving parity with backfill.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from helios.collectors.volume_collector import VolumeCollector
from helios.config import AppConfig
from helios.database.pipeline import PipelineDataAccess
from helios.orchestrator.pipeline.interfaces import CycleContext, Stage, StageManifest
from helios.schemas.volume import PoolVolumeState
from helios.utils.time_windows import window_15s_anchor


logger = logging.getLogger(__name__)


def _ensure_aware_utc(ts: datetime) -> datetime:
    if ts.tzinfo is None or ts.tzinfo.utcoffset(ts) is None:
        return ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


class MLGridStage(Stage):
    """Write derived per-cycle ML grid rows to Postgres."""

    def __init__(
        self,
        pipeline: PipelineDataAccess,
        config: AppConfig,
        volume_collector: Optional[VolumeCollector],
    ) -> None:
        self._pipeline = pipeline
        self._config = config
        self._volume = volume_collector

        self._created_time_cache: dict[str, datetime] = {}
        self._swap_warmup_done = False
        self._swap_warmup_failed = False

    @property
    def name(self) -> str:  # pragma: no cover - trivial accessor
        return "ml_grid"

    @property
    def manifest(self) -> StageManifest:  # pragma: no cover - trivial accessor
        return StageManifest(
            name=self.name,
            requires=["snapshots"],
            provides=[],
            critical=False,
        )

    async def _warm_last_swap_ts(self, pool_ids: list[str]) -> None:
        if self._swap_warmup_done or self._volume is None:
            self._swap_warmup_done = True
            return
        try:
            last_swap = await asyncio.to_thread(
                self._pipeline.get_last_swap_timestamps, pool_ids
            )
            for pid, ts in last_swap.items():
                try:
                    state = self._volume.calculator.pool_states.get(pid)
                    if state is None:
                        state = PoolVolumeState(pool_id=pid)
                        self._volume.calculator.pool_states[pid] = state
                    state.last_swap_ts = _ensure_aware_utc(ts)
                except Exception:
                    continue
            self._swap_warmup_done = True
        except Exception as e:
            self._swap_warmup_failed = True
            self._swap_warmup_done = True
            try:
                logger.warning("ML grid swap warm-up failed: %s", e)
            except Exception:  # pragma: no cover - defensive logger guard
                pass

    async def _get_created_times(self, pool_ids: list[str]) -> dict[str, datetime]:
        missing = [p for p in pool_ids if p not in self._created_time_cache]
        if missing:
            try:
                rows = await asyncio.to_thread(
                    self._pipeline.get_pool_created_times, missing
                )
                self._created_time_cache.update(rows)
            except Exception:
                pass
        return {
            pid: self._created_time_cache[pid]
            for pid in pool_ids
            if pid in self._created_time_cache
        }

    async def process(self, ctx: CycleContext) -> CycleContext:
        if not bool(getattr(self._config, "ENABLE_POOL_GRID_15S_ML", False)):
            return ctx

        if not ctx.snapshots:
            return ctx

        slot_time = _ensure_aware_utc(ctx.slot_time)
        window_start = window_15s_anchor(slot_time)
        grid_ts = window_start + timedelta(seconds=15)

        pool_ids = [
            pool_address
            for pool_address in (s.get("pool_address") for s in ctx.snapshots)
            if isinstance(pool_address, str) and pool_address
        ]
        created_times = await self._get_created_times(pool_ids)

        max_age_m = int(getattr(self._config, "LIVE_GRID_MAX_AGE_MINUTES", 120) or 120)
        retention_h = int(getattr(self._config, "LIVE_GRID_RETENTION_HOURS", 4) or 4)

        eligible: set[str] = set()
        for pid, created in created_times.items():
            try:
                age_m = (slot_time - _ensure_aware_utc(created)).total_seconds() / 60.0
            except Exception:
                continue
            if age_m <= max_age_m:
                eligible.add(pid)

        if not eligible:
            return ctx

        await self._warm_last_swap_ts(sorted(eligible))

        rows: list[dict[str, object]] = []
        for snap in ctx.snapshots:
            pool_id = snap.get("pool_address")
            if not pool_id or pool_id not in eligible:
                continue

            price_state = snap.get("token1_price_vs_token2")
            liquidity_usd = snap.get("liquidity_usd")

            tx_count_15s = int(snap.get("tx_count_15s") or 0)
            unique_traders_15s = int(snap.get("unique_traders_15s") or 0)

            # Volume/swap counts from the in-memory collector are the best available per-cycle signal.
            swap_count_15s = 0
            volume_15s_usd = Decimal(0)
            buy_volume_15s_usd = Decimal(0)
            sell_volume_15s_usd = Decimal(0)
            last_swap_ts = None
            quality_flags: dict[str, object] = {}

            if self._volume is not None:
                vols = self._volume.get_pool_volumes(pool_id)
                last_swap_ts = vols.get("last_swap_ts")

                vol_window_start = vols.get("window_start")
                if isinstance(vol_window_start, datetime):
                    vol_window_start = _ensure_aware_utc(vol_window_start)
                else:
                    vol_window_start = None

                # If the volume calculator window does not align to the current cycle window,
                # treat this cycle as no-swap for ML grid purposes.
                if vol_window_start is None or vol_window_start != window_start:
                    quality_flags["volume_window_mismatch"] = True
                else:
                    swap_count_15s = int(vols.get("swap_count_15s") or 0)
                    volume_15s_usd = Decimal(vols.get("volume_15s_usd") or 0)
                    buy_volume_15s_usd = Decimal(vols.get("buy_volume_usd") or 0)
                    sell_volume_15s_usd = Decimal(vols.get("sell_volume_usd") or 0)

            has_swap = bool(swap_count_15s > 0 or tx_count_15s > 0)
            if tx_count_15s > 0 and (
                swap_count_15s <= 0 or volume_15s_usd <= Decimal(0)
            ):
                quality_flags["priced_volume_available"] = False
                quality_flags["unpriced_activity"] = True
            else:
                quality_flags["priced_volume_available"] = True

            state_ts = snap.get("timestamp")
            if isinstance(state_ts, datetime):
                state_ts = _ensure_aware_utc(state_ts)
            else:
                state_ts = None

            seconds_since_last_swap = None
            if isinstance(last_swap_ts, datetime):
                try:
                    last_swap_ts = _ensure_aware_utc(last_swap_ts)
                    delta = (grid_ts - last_swap_ts).total_seconds()
                    seconds_since_last_swap = int(delta) if delta >= 0 else None
                except Exception:
                    seconds_since_last_swap = None

            seconds_since_last_state_update = None
            if isinstance(state_ts, datetime):
                try:
                    delta = (grid_ts - state_ts).total_seconds()
                    seconds_since_last_state_update = int(delta) if delta >= 0 else None
                except (
                    Exception
                ):  # pragma: no cover - defensive; state_ts already validated
                    seconds_since_last_state_update = None

            if self._swap_warmup_failed:
                quality_flags["restart_warmup"] = True
            elif last_swap_ts is None and self._volume is not None:
                quality_flags["last_swap_ts_unavailable"] = True

            rows.append(
                {
                    "dataset_id": "live",
                    "pool_id": pool_id,
                    "grid_ts": grid_ts,
                    "source_mode": "live_derived",
                    "has_swap": has_swap,
                    "is_imputed_no_swap": False,
                    "swap_count_15s": swap_count_15s,
                    "price_last_swap": None,
                    "price_state": price_state,
                    "price_source": "rpc_state",
                    "liquidity_usd": liquidity_usd,
                    "liquidity_source": "rpc_state",
                    "volume_15s_usd": volume_15s_usd,
                    "buy_volume_15s_usd": buy_volume_15s_usd,
                    "sell_volume_15s_usd": sell_volume_15s_usd,
                    "tx_count_15s": tx_count_15s,
                    "unique_traders_15s": unique_traders_15s,
                    "seconds_since_last_swap": seconds_since_last_swap,
                    "seconds_since_last_state_update": seconds_since_last_state_update,
                    "last_swap_ts": last_swap_ts,
                    "state_ts": state_ts,
                    "quality_flags": quality_flags,
                }
            )

        if not rows:  # pragma: no cover - defensive; eligible implies rows
            return ctx

        try:
            await asyncio.to_thread(self._pipeline.upsert_grid_batch, rows)
            try:
                logger.info(
                    "ML_GRID_WRITE count=%d grid_ts=%s cycle=%d",
                    len(rows),
                    grid_ts.isoformat(),
                    ctx.cycle_index,
                )
            except Exception:  # pragma: no cover - defensive logger guard
                pass
        except Exception as e:
            try:
                logger.warning("ML grid write failed (non-critical): %s", e)
            except Exception:  # pragma: no cover - defensive logger guard
                pass
            return ctx

        # Retention (best-effort, amortized)
        if ctx.cycle_index % 20 == 0:
            try:
                await asyncio.to_thread(
                    self._pipeline.delete_old_live_grid_rows,
                    retention_hours=retention_h,
                )
            except Exception:
                pass

        return ctx
