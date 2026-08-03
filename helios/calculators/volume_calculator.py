# helios/calculators/volume_calculator.py
"""Swap volume aggregation calculator for 15-second and 24-hour rolling windows."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List
import logging

from helios.schemas.volume import (
    SwapTransaction,
    VolumeWindow,
    PoolVolumeState,
    SwapDirection,
)


class VolumeCalculator:
    """Calculate and aggregate swap volumes for 15s and 24h windows."""

    def __init__(self, config) -> None:
        self.config = config
        self.pool_states: Dict[str, PoolVolumeState] = {}
        self._logger = logging.getLogger(__name__)

    def process_swap(self, swap: SwapTransaction, current_time: datetime) -> None:
        if swap.volume_usd is None:
            try:
                self._logger.warning(
                    "UNPRICED_SWAP_NOT_AGGREGATED signature=%s pool=%s",
                    getattr(swap, "signature", None),
                    getattr(swap, "pool_id", None),
                )
            except Exception:
                pass
            return

        pool_id = swap.pool_id
        if pool_id not in self.pool_states:
            self.pool_states[pool_id] = PoolVolumeState(pool_id=pool_id)
        state = self.pool_states[pool_id]

        try:
            ts = swap.timestamp
            if ts.tzinfo is None or ts.tzinfo.utcoffset(ts) is None:
                ts = ts.replace(tzinfo=timezone.utc)
            state.last_swap_ts = ts
        except Exception:
            pass

        self._update_15s_window(state, swap, current_time)
        self._update_24h_window(state, swap)
        state.last_update = current_time

    def _update_15s_window(
        self, state: PoolVolumeState, swap: SwapTransaction, current_time: datetime
    ) -> None:
        window_start = self._align_to_15s(current_time)
        window_end = window_start + timedelta(seconds=15)

        if (
            not state.current_15s_window
            or state.current_15s_window.window_start != window_start
        ):
            # Rotate window; place existing into 24h ring buffer
            if state.current_15s_window:
                state.rolling_24h_buckets.append(state.current_15s_window)
                cutoff = current_time - timedelta(hours=24)
                state.rolling_24h_buckets = [
                    b for b in state.rolling_24h_buckets if b.window_start >= cutoff
                ]

            state.current_15s_window = VolumeWindow(
                pool_id=state.pool_id,
                window_start=window_start,
                window_end=window_end,
                window_type="15s",
            )
            # DEBUG-only observability for window anchors
            try:
                self._logger.debug(
                    f"VOLUME_WINDOW_ROTATE pool={state.pool_id} start={window_start.isoformat()} "
                    f"end={window_end.isoformat()} anchor_ts={current_time.isoformat()}"
                )
            except Exception:
                pass

        window = state.current_15s_window
        window.swap_count += 1
        window.swaps.append(swap)

        if swap.direction == SwapDirection.BASE_TO_QUOTE:
            window.volume_base_raw += swap.input_amount_raw
            window.sell_volume_usd += swap.volume_usd or Decimal(0)
        else:
            window.volume_quote_raw += swap.input_amount_raw
            window.buy_volume_usd += swap.volume_usd or Decimal(0)

        window.volume_usd += swap.volume_usd or Decimal(0)
        if swap.price_per_token is not None:
            window.closing_price = swap.price_per_token

        # Track unique traders based on trader_wallet metadata
        trader_wallet: str | None = getattr(swap, "trader_wallet", None)
        if trader_wallet:
            try:
                window.unique_trader_ids.add(trader_wallet)
                window.unique_traders = len(window.unique_trader_ids)
            except Exception:
                # Do not let unique trader tracking break volume aggregation
                pass

        # Track last swap in this window for reserve-based liquidity calculation
        try:
            pool_coin_after = getattr(swap, "pool_coin_after", None)
            pool_pc_after = getattr(swap, "pool_pc_after", None)
            if pool_coin_after is not None and pool_pc_after is not None:
                window.last_swap_in_window = {
                    "pool_coin_after": pool_coin_after,
                    "pool_pc_after": pool_pc_after,
                    "timestamp": current_time,
                }
        except Exception:
            pass

    def _update_24h_window(self, state: PoolVolumeState, swap: SwapTransaction) -> None:
        total_volume = Decimal(0)
        total_swaps = 0

        # Include current window's swaps in aggregation
        buckets: List[VolumeWindow] = []
        if state.current_15s_window:
            buckets.append(state.current_15s_window)
        buckets.extend(state.rolling_24h_buckets)

        for w in buckets:
            total_volume += w.volume_usd
            total_swaps += w.swap_count

        state.volume_24h_usd = total_volume
        state.swap_count_24h = total_swaps

    def get_current_volumes(self, pool_id: str) -> Dict[str, Any]:
        from decimal import Decimal as D

        if pool_id not in self.pool_states:
            return {
                "volume_15s_usd": D(0),
                "buy_volume_usd": D(0),
                "sell_volume_usd": D(0),
                "volume_24h_usd": D(0),
                "swap_count_15s": 0,
                "swap_count_24h": 0,
                "window_start": None,
                "window_end": None,
                "last_swap_ts": None,
            }
        state = self.pool_states[pool_id]
        win = state.current_15s_window
        return {
            "volume_15s_usd": win.volume_usd if win else D(0),
            "buy_volume_usd": win.buy_volume_usd if win else D(0),
            "sell_volume_usd": win.sell_volume_usd if win else D(0),
            "volume_24h_usd": state.volume_24h_usd,
            "swap_count_15s": win.swap_count if win else 0,
            "swap_count_24h": state.swap_count_24h,
            "window_start": win.window_start if win else None,
            "window_end": win.window_end if win else None,
            "last_swap_ts": state.last_swap_ts,
        }

    def remove_pool(self, pool_id: str) -> None:
        """Drop all in-memory volume state for a pool that is no longer monitored."""

        self.pool_states.pop(pool_id, None)

    def _align_to_15s(self, dt: datetime) -> datetime:
        # Note (ADR-079): swaps (including immediately post-inception) are assigned
        # to 15s-aligned windows only; we do not create per-pool partial windows.
        seconds = (dt.second // 15) * 15
        return dt.replace(second=seconds, microsecond=0)
