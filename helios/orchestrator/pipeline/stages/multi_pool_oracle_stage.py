"""MultiPoolOracleStage: derive SOL/USD from a committee of on-chain pools.

This stage aggregates SOL/USD prices from a fixed multi-protocol committee:
- 2x Raydium SOL/USDC pools
- 1x Meteora SOL/USDC pool
- 1x Orca SOL/USDC pool
- 1x chosen Raydium WSOL/USD1 pool

All committee pools must be SOL/direct-USD pairs. No peg validation or special
USD1 handling is performed here; direct-USD mints are treated uniformly.

Aggregation:
- Enforces snapshot freshness per pool
- Handles both SOL/direct-USD and direct-USD/SOL orientations
- Aggregates via median + outlier rejection
- Updates PriceOracle canary and emits Prometheus metrics

No RPC or DB I/O is performed here; the stage runs purely on `ctx.snapshots`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional

from helios.monitoring.metrics_oracle import (
    sol_usd_oracle_price,
    sol_usd_oracle_confidence,
    sol_usd_oracle_timestamp_seconds,
    sol_usd_oracle_pools_used_count,
    sol_usd_oracle_pool_active,
    sol_usd_oracle_pool_used_total,
    sol_usd_oracle_pool_excluded_total,
)
from helios.orchestrator.pipeline.interfaces import (
    Stage,
    StageManifest,
    CycleContext,
    PoolRecord,
)
from helios.pricing.sol_usd_committee import (
    CONF_HIGH,
    CONF_LOW,
    CONF_MEDIUM,
    CONF_NONE,
    ORACLE_COMMITTEE_EXPECTATION_BY_POOL,
    OracleResult,
    SolUsdCommitteeSnapshot,
    compute_sol_usd_oracle,
)
from helios.trading.price_oracle import PriceOracle


logger = logging.getLogger(__name__)


def _log_best_effort(
    log_call: Callable[..., object], message: str, *args: object, **kwargs: object
) -> None:
    try:
        log_call(message, *args, **kwargs)
    except Exception:
        pass


class MultiPoolOracleStage(Stage):
    """Update PriceOracle canary using a multi-pool SOL/direct-USD oracle."""

    def __init__(
        self,
        oracle: Optional[PriceOracle],
        committee_pools: List[PoolRecord],
        config: Any,
    ) -> None:
        self._oracle = oracle
        # Map pool_address -> PoolRecord for quick lookup
        self._committee: Dict[str, PoolRecord] = {
            p.pool_address: p for p in committee_pools
        }
        self._config = config

    @property
    def name(self) -> str:  # pragma: no cover - trivial accessor
        return "multi_pool_sol_usd_oracle"

    @property
    def manifest(self) -> StageManifest:  # pragma: no cover - trivial accessor
        return StageManifest(
            name=self.name,
            requires=["snapshots"],
            provides=[],
            critical=False,
        )

    async def process(self, ctx: CycleContext) -> CycleContext:
        if self._oracle is None or not self._committee or not ctx.snapshots:
            try:
                cycle_ts = ctx.slot_time or ctx.cycle_start_time
                if cycle_ts.tzinfo is None:
                    cycle_ts = cycle_ts.replace(tzinfo=timezone.utc)
                self._emit_metrics(
                    OracleResult(
                        price=None,
                        confidence=CONF_NONE,
                        timestamp=cycle_ts,
                        pools_used=[],
                        pools_excluded={},
                    )
                )
            except Exception:
                pass
            return ctx
        try:
            result = self._compute_oracle(ctx)
            self._emit_metrics(result)
            if result.price is not None:
                try:
                    self._oracle.update_canary(
                        result.price,
                        result.timestamp,
                        confidence=result.confidence,
                        pools_used=result.pools_used,
                    )
                except Exception as e:
                    # Do not fail the stage on canary update issues.
                    _log_best_effort(
                        logger.debug, "PriceOracle.update_canary failed: %s", e
                    )
        except Exception as e:  # pragma: no cover - defensive
            _log_best_effort(
                logger.error, "MultiPoolOracleStage failed: %s", e, exc_info=True
            )
            try:
                ctx = ctx.add_warning(self.name, str(e))
            except Exception:
                pass
        return ctx

    def _compute_oracle(self, ctx: CycleContext) -> OracleResult:
        """Compute SOL/USD price from multi-protocol committee.

        All committee pools must be SOL/direct-USD pairs. This stage keeps the
        current freshness, outlier rejection, and confidence semantics while
        generalizing pair handling beyond SOL/USDC-only assumptions.
        """
        # Use slot_time as the anchor for age calculations; fall back to cycle_start_time.
        cycle_ts = ctx.slot_time or ctx.cycle_start_time
        if cycle_ts.tzinfo is None:
            cycle_ts = cycle_ts.replace(tzinfo=timezone.utc)

        freshness_seconds = int(
            getattr(self._config, "ORACLE_POOL_FRESHNESS_SECONDS", 60)
        )
        max_outlier_dev = Decimal(str(self._config.MAX_ORACLE_OUTLIER_DEVIATION))
        max_pair_dev = Decimal(str(self._config.MAX_ORACLE_POOL_DEVIATION))

        committee_snapshots: list[SolUsdCommitteeSnapshot] = []

        for snap in ctx.snapshots:
            pool_address = snap.get("pool_address")
            if not isinstance(pool_address, str):
                continue
            pool = self._committee.get(pool_address)
            if pool is None:
                continue
            expectation = ORACLE_COMMITTEE_EXPECTATION_BY_POOL.get(pool_address)

            committee_snapshots.append(
                SolUsdCommitteeSnapshot(
                    pool_address=pool_address,
                    token1_address=(
                        expectation.token1_address
                        if expectation is not None
                        else pool.token1_address
                    ),
                    token2_address=(
                        expectation.token2_address
                        if expectation is not None
                        else pool.token2_address
                    ),
                    token1_price_vs_token2=(
                        snap.get("token1_price_vs_token2")
                        if isinstance(snap.get("token1_price_vs_token2"), Decimal)
                        else None
                    ),
                    timestamp=(
                        snap.get("timestamp")
                        if isinstance(snap.get("timestamp"), datetime)
                        else None
                    ),
                )
            )
        return compute_sol_usd_oracle(
            committee_snapshots,
            cycle_ts,
            freshness_seconds=freshness_seconds,
            max_outlier_dev=max_outlier_dev,
            max_pair_dev=max_pair_dev,
        )

    @staticmethod
    def _emit_confidence_metric(confidence: str) -> None:
        try:
            for level in (CONF_HIGH, CONF_MEDIUM, CONF_LOW, CONF_NONE):
                value = 1.0 if confidence == level else 0.0
                sol_usd_oracle_confidence.labels(level=level).set(value)
        except Exception:
            # Metrics must never raise in hot path.
            pass

    def _emit_metrics(self, result: OracleResult) -> None:
        # Price gauge
        try:
            if result.price is not None:
                sol_usd_oracle_price.set(float(result.price))
        except Exception:
            pass

        # Current-state gauges
        try:
            if result.price is not None:
                sol_usd_oracle_timestamp_seconds.set(result.timestamp.timestamp())
            sol_usd_oracle_pools_used_count.set(float(len(result.pools_used)))
            active_pools = set(result.pools_used) if result.price is not None else set()
            for pool_address in self._committee:
                value = 1.0 if pool_address in active_pools else 0.0
                sol_usd_oracle_pool_active.labels(pool=pool_address).set(value)
        except Exception:
            pass

        # Confidence gauge
        self._emit_confidence_metric(result.confidence)

        # Per-pool usage counters
        try:
            for addr in result.pools_used:
                sol_usd_oracle_pool_used_total.labels(pool=addr).inc()
        except Exception:
            pass

        # Per-pool exclusion counters
        try:
            for addr, reason in result.pools_excluded.items():
                sol_usd_oracle_pool_excluded_total.labels(
                    pool=addr, reason=reason
                ).inc()
        except Exception:
            pass
