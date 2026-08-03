# helios/providers/slot_tracker.py
"""Solana slot tracker for monitoring chain state and synchronization.

Tracks the latest confirmed slot and provides chain synchronization state
for coordinating data collection with on-chain finality.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Deque, Optional, Tuple

from helios.constants import HeliusRPC
from helios.providers.rpc_client import RpcClient


@dataclass(frozen=True)
class SlotInfo:
    slot: int
    timestamp: datetime
    block_time: Optional[int]
    parent_slot: Optional[int]
    block_height: Optional[int]


@dataclass
class SyncState:
    latest_slot: int
    latest_timestamp: datetime
    estimated_slot_duration_ms: float
    is_synced: bool
    lag_slots: int
    last_update: datetime


class SlotTracker:
    """Tracks Solana slots and maps them to wall-clock timestamps.

    - Maintains rolling estimate of slot duration using recent performance samples.
    - Provides slot->time and time->slot helpers with caching.
    - Tracks sync state vs the node's tip (processed vs finalized).
    """

    def __init__(self, rpc_client: RpcClient) -> None:
        self._rpc = rpc_client
        self._cache: "OrderedDict[int, SlotInfo]" = OrderedDict()
        self._cache_limit = HeliusRPC.SLOT_CACHE_SIZE
        self._dur_samples: Deque[float] = deque(maxlen=100)
        self._slot_ms: float = 400.0  # default ~400ms per slot
        self._latest_slot: int = 0
        self._latest_ts: datetime = datetime.now(timezone.utc)
        self._lock = asyncio.Lock()

    @staticmethod
    def _require_positive_slot(value: Any, *, commitment: str) -> int:
        """Coerce one RPC slot response or raise on semantically empty payloads."""

        try:
            slot = int(value)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(
                f"RPC getSlot({commitment}) returned invalid slot: {value!r}"
            ) from exc
        if slot <= 0:
            raise RuntimeError(
                f"RPC getSlot({commitment}) returned non-positive slot: {slot}"
            )
        return slot

    async def initialize(self) -> None:
        """Bootstrap tracker with recent slot and performance sample."""
        # Get finalized and processed slots for initial lag
        fin = await self._rpc.call("getSlot", [{"commitment": "finalized"}])
        pro = await self._rpc.call("getSlot", [{"commitment": "processed"}])
        latest = self._require_positive_slot(fin, commitment="finalized")
        processed = self._require_positive_slot(pro, commitment="processed")
        self._require_ordered_slots(latest, processed)
        self._latest_slot = latest
        self._latest_ts = datetime.now(timezone.utc)

        # Try to derive slot duration from recent performance samples
        try:
            samples = await self._rpc.call("getRecentPerformanceSamples", [1])
            if samples and isinstance(samples, list) and samples[0].get("numSlots"):
                n = max(1, int(samples[0]["numSlots"]))
                secs = float(samples[0].get("samplePeriodSecs", 1))
                self._slot_ms = (secs / n) * 1000.0
                self._dur_samples.append(self._slot_ms)
        except Exception:
            # Keep default if RPC doesn't support/permitted
            pass

        # Optionally prewarm cache with latest slot time
        try:
            bt = await self._rpc.call("getBlockTime", [latest])
            ts = datetime.fromtimestamp(bt, tz=timezone.utc) if bt else self._latest_ts
            self._cache_set(
                latest,
                SlotInfo(
                    slot=latest,
                    timestamp=ts,
                    block_time=bt,
                    parent_slot=None,
                    block_height=None,
                ),
            )
        except Exception:
            pass

    async def update_sync_state(self) -> SyncState:
        """Update current sync state using processed vs finalized slot."""
        fin = await self._rpc.call("getSlot", [{"commitment": "finalized"}])
        pro = await self._rpc.call("getSlot", [{"commitment": "processed"}])
        latest = self._require_positive_slot(fin, commitment="finalized")
        processed = self._require_positive_slot(pro, commitment="processed")
        self._require_ordered_slots(latest, processed)
        lag = processed - latest
        self._latest_slot = latest
        self._latest_ts = datetime.now(timezone.utc)
        est = self._slot_ms if self._dur_samples else self._slot_ms
        return SyncState(
            latest_slot=latest,
            latest_timestamp=self._latest_ts,
            estimated_slot_duration_ms=est,
            is_synced=lag <= HeliusRPC.MAX_SLOT_LAG,
            lag_slots=lag,
            last_update=self._latest_ts,
        )

    @staticmethod
    def _require_ordered_slots(latest_finalized: int, latest_processed: int) -> None:
        if latest_processed < latest_finalized:
            raise RuntimeError(
                "RPC getSlot returned processed slot behind finalized slot: "
                f"processed={latest_processed} finalized={latest_finalized}"
            )

    async def get_slot_time(self, slot: int) -> Optional[datetime]:
        """Return timestamp for slot; consult cache then RPC (getBlockTime/getBlock)."""
        if slot in self._cache:
            return self._cache[slot].timestamp

        # Prefer getBlockTime for efficiency
        try:
            bt = await self._rpc.call("getBlockTime", [slot])
            if bt is not None:
                ts = datetime.fromtimestamp(bt, tz=timezone.utc)
                self._cache_set(
                    slot,
                    SlotInfo(
                        slot=slot,
                        timestamp=ts,
                        block_time=bt,
                        parent_slot=None,
                        block_height=None,
                    ),
                )
                return ts
        except Exception:
            pass

        # Fallback to getBlock (may be heavier)
        try:
            blk = await self._rpc.call(
                "getBlock", [slot, {"transactionDetails": "none"}]
            )
            bt = blk.get("blockTime") if isinstance(blk, dict) else None
            if bt is not None:
                ts = datetime.fromtimestamp(bt, tz=timezone.utc)
                self._cache_set(
                    slot,
                    SlotInfo(
                        slot=slot,
                        timestamp=ts,
                        block_time=bt,
                        parent_slot=None,
                        block_height=(
                            blk.get("blockHeight") if isinstance(blk, dict) else None
                        ),
                    ),
                )
                return ts
        except Exception:
            pass

        return None

    async def get_slot_range_for_time(
        self, start_time: datetime, end_time: datetime
    ) -> Tuple[int, int]:
        """Estimate slot range covering [start_time, end_time]."""
        s = self.estimate_slot_for_time(start_time)
        e = self.estimate_slot_for_time(end_time)
        if e < s:
            s, e = e, s
        return int(s), int(e)

    def estimate_slot_for_time(self, target_time: datetime) -> int:
        """Linear interpolation from latest known slot using average slot duration."""
        if target_time.tzinfo is None:
            target_time = target_time.replace(tzinfo=timezone.utc)
        dt_ms = (target_time - self._latest_ts).total_seconds() * 1000.0
        return max(0, int(round(self._latest_slot + dt_ms / max(1.0, self._slot_ms))))

    async def wait_for_slot(self, target_slot: int) -> None:
        """Poll getSlot(processed) until target_slot is reached or passed."""
        while True:
            cur = await self._rpc.call("getSlot", [{"commitment": "processed"}])
            if self._require_positive_slot(cur, commitment="processed") >= target_slot:
                return
            await asyncio.sleep(0.4)

    # -------------- internals --------------
    def _cache_set(self, slot: int, info: SlotInfo) -> None:
        self._cache[slot] = info
        self._cache.move_to_end(slot)
        while len(self._cache) > self._cache_limit:
            self._cache.popitem(last=False)
