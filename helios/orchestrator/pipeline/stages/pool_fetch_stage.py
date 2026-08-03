# helios/orchestrator/pipeline/stages/pool_fetch_stage.py
"""PoolFetchStage: fetch monitored pools from DB and apply quote filters.

Critical stage that populates ctx.pools_monitored with PoolRecord entries.
"""

from __future__ import annotations

import logging
from typing import List, Set

from helios.config import AppConfig
from helios.database.pipeline import PipelineDataAccess
from helios.orchestrator.pipeline.interfaces import (
    Stage,
    StageManifest,
    CycleContext,
    CriticalStageError,
    StageAbort,
    PoolRecord,
)


logger = logging.getLogger(__name__)


class PoolFetchStage(Stage):
    """Fetch pools to monitor and apply quote token whitelist filter."""

    def __init__(self, pipeline: PipelineDataAccess, config: AppConfig) -> None:
        self._pipeline = pipeline
        self._config = config
        self._filter_enabled = bool(
            getattr(config, "MONITOR_ONLY_ALLOWED_QUOTES", True)
        )
        self._allowed_quotes: Set[str] = set(
            getattr(config, "ALLOWED_MONITOR_QUOTE_TOKENS", [])
        )
        self._pool_allowlist: Set[str] = set(
            getattr(config, "MONITOR_POOL_ADDRESS_ALLOWLIST", [])
        )

    @property
    def name(self) -> str:  # pragma: no cover - trivial accessor
        return "pool_fetch"

    @property
    def manifest(self) -> StageManifest:  # pragma: no cover - trivial accessor
        return StageManifest(
            name=self.name,
            requires=[],
            provides=["pools_monitored"],
            critical=True,
        )

    async def process(self, ctx: CycleContext) -> CycleContext:
        try:
            # 1) Fetch from DB (ACTIVE, EARLY, LATE) including reference pools
            rows = self._pipeline.get_pools_by_status(
                ["ACTIVE", "EARLY_COOLDOWN", "LATE_COOLDOWN"], exclude_reference=False
            )
            if not rows:
                raise StageAbort("No pools found in DB to monitor")

            # 2) Map to immutable PoolRecord
            pools: List[PoolRecord] = []
            for r in rows:
                pools.append(
                    PoolRecord(
                        pool_address=r.get("pool_address", ""),
                        program_id=r.get("program_id") or "",
                        token1_address=r.get("token1_address") or "",
                        token1_account=r.get("token1_account") or "",
                        token2_address=r.get("token2_address") or "",
                        token2_account=r.get("token2_account") or "",
                        status=r.get("status") or "ACTIVE",
                        is_reference_pool=bool(r.get("is_reference_pool", False)),
                        main_token_mint=r.get("main_token_mint"),
                        settlement_mint=r.get("settlement_mint"),
                        main_token_side=r.get("main_token_side"),
                        settlement_side=r.get("settlement_side"),
                        pair_role_version=int(r.get("pair_role_version", 0) or 0),
                        base_mint=r.get("base_mint"),
                        quote_mint=r.get("quote_mint"),
                    )
                )

            # 3) Apply quote whitelist (business rule)
            pools_allowed = pools
            if self._pool_allowlist:
                allowlist = self._pool_allowlist
                pools_allowed = [
                    p
                    for p in pools_allowed
                    if p.is_reference_pool or p.pool_address in allowlist
                ]
            if self._filter_enabled and self._allowed_quotes:
                allowed = self._allowed_quotes

                def _is_eligible(p: PoolRecord) -> bool:
                    """Return True when the pool should survive ordinary quote filtering.

                    Explicit reference/oracle pools are infrastructure inputs and must
                    survive even when both sides are allow-listed base currencies.
                    Ordinary monitored pools keep the ADR-103 XOR rule.
                    """
                    if p.is_reference_pool:
                        return True

                    t1 = p.token1_address or ""
                    t2 = p.token2_address or ""
                    in1 = t1 in allowed
                    in2 = t2 in allowed
                    # XOR: include only memecoin↔base-currency pools, exclude base↔base
                    # and memecoin↔memecoin pairs.
                    return in1 ^ in2

                pools_allowed = [p for p in pools_allowed if _is_eligible(p)]
                # Optional: log counts sparingly elsewhere; keep stage quiet

            if not pools_allowed:
                raise StageAbort("All pools filtered out by quote whitelist")

            return ctx.with_updates(pools_monitored=pools_allowed)
        except StageAbort:
            raise
        except Exception as e:
            raise CriticalStageError(f"Failed to fetch monitored pools: {e}") from e
