# helios/orchestrator/pipeline/stages/decimals_stage.py
"""DecimalsStage: resolve token decimals for sampled pools.

Combines DB-stored decimals with an in-memory + RPC fallback cache.
"""

from __future__ import annotations

import asyncio
import logging
from typing import List, Tuple, Dict

from helios.config import AppConfig
from helios.database.pipeline import PipelineDataAccess
from helios.orchestrator.state.decimals_cache import DecimalsCache
from helios.orchestrator.pipeline.interfaces import (
    Stage,
    StageManifest,
    CycleContext,
    RecoverableStageError,
)
from helios.utils.token_decimals import get_known_decimals


logger = logging.getLogger(__name__)


class DecimalsStage(Stage):
    """Resolve decimals for tokens used by sampled pools and update context."""

    def __init__(
        self, pipeline: PipelineDataAccess, cache: DecimalsCache, config: AppConfig
    ) -> None:
        self._pipeline = pipeline
        self._cache = cache
        self._config = config
        self._persistence_enabled = bool(
            getattr(config, "ENABLE_DECIMALS_PERSISTENCE", True)
        )

    @property
    def name(self) -> str:  # pragma: no cover - trivial accessor
        return "decimals"

    @property
    def manifest(self) -> StageManifest:  # pragma: no cover - trivial accessor
        return StageManifest(
            name=self.name,
            requires=["pools_sampled"],
            provides=["decimals_map"],
            critical=False,  # Consumers handle zeros; not fatal to cycle
        )

    async def process(self, ctx: CycleContext) -> CycleContext:
        try:
            # 1) Collect mints from sampled pools
            mints: List[str] = []
            for p in ctx.pools_sampled:
                if p.token1_address:
                    mints.append(p.token1_address)
                if p.token2_address:
                    mints.append(p.token2_address)
            if not mints:
                return ctx.with_updates(decimals_map={})
            # Deduplicate while preserving order
            mints = list(dict.fromkeys(mints))

            # 2) Fetch existing decimals from DB (best-effort)
            try:
                db_decimals: Dict[str, int] = self._pipeline.get_token_decimals_batch(
                    mints
                )
            except Exception:
                db_decimals = {}

            # 3) Resolve missing via cache/RPC
            needs_resolution = [
                m
                for m in mints
                if get_known_decimals(m) is None
                and int(db_decimals.get(m, 0) or 0) <= 0
            ]
            resolved_map: Dict[str, int] = {}
            if needs_resolution:
                resolved_map = await self._cache.fill_missing(needs_resolution)

            final_map: Dict[str, int] = {}
            newly_found: List[Tuple[str, int, str]] = []  # Changed to include supply
            for m in mints:
                known = get_known_decimals(m)
                if known is not None:
                    final_map[m] = int(known)
                    continue

                v_db = int(db_decimals.get(m, 0) or 0)
                if v_db > 0:
                    final_map[m] = v_db
                    continue

                r = int(resolved_map.get(m, 0) or 0)
                if r > 0:
                    final_map[m] = r
                    # Also get supply from cache
                    supply = self._cache.get_supply(m) or "0"
                    newly_found.append((m, r, supply))
                else:
                    final_map[m] = 0

            # 4) Async persistence of newly discovered decimals (best-effort)
            if self._persistence_enabled and newly_found:
                asyncio.create_task(self._persist_decimals(newly_found))

            return ctx.with_updates(decimals_map=final_map)
        except Exception as e:
            raise RecoverableStageError(f"Decimals resolution failed: {e}") from e

    async def _persist_decimals(self, updates: List[Tuple[str, int, str]]) -> None:
        """Persist decimals and supply for newly discovered tokens."""
        try:
            # Cap batch size defensively
            batch = updates[:500]
            count = await asyncio.to_thread(
                self._pipeline.update_token_decimals_and_supply_bulk, batch
            )
            if count > 0:
                try:
                    logger.info(f"DECIMALS_SUPPLY_UPSERT count={count}")
                except Exception:
                    pass
        except Exception as e:
            try:
                logger.warning(f"Async decimals and supply persistence failed: {e}")
            except Exception:
                pass
