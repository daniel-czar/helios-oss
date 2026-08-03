# helios/orchestrator/state/cycle_state.py
"""Cycle index state manager for modulo-based sampling.

Encapsulates loading/persisting the monotonic cycle index used by the
orchestrator to avoid synchronized sampling after restarts.
"""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Any


logger = logging.getLogger(__name__)


class CycleState:
    """Manage the orchestrator's cycle index with optional persistence.

    Args:
        pipeline: PipelineDataAccess (sync) exposing get_pipeline_state_value/set_pipeline_state_value.
        config: AppConfig for flags and sampling parameters.
        key: Pipeline state key to store the index under (default: "rpc:cycle_index").
        persist_interval: Persist every N cycles (default: 10).
        wrap_threshold: Wrap index to keep values bounded (default: 1_000_000).
    """

    def __init__(
        self,
        pipeline: Any,
        config: Any,
        *,
        key: str = "rpc:cycle_index",
        persist_interval: int = 10,
        wrap_threshold: int = 1_000_000,
    ) -> None:
        self._pipeline = pipeline
        self._config = config
        self._key = key
        self._persist_interval = max(1, int(persist_interval))
        self._wrap_threshold = max(1000, int(wrap_threshold))
        self._index: int = 0
        self._last_persisted: int = -1

    async def initialize(self) -> None:
        """Load index from DB or seed a randomized starting value.

        When `ENABLE_CYCLE_INDEX_PERSISTENCE` is false, always seed randomly.
        """
        if not bool(getattr(self._config, "ENABLE_CYCLE_INDEX_PERSISTENCE", True)):
            self._seed_random()
            return
        try:
            val = await asyncio.to_thread(
                self._pipeline.get_pipeline_state_value, self._key
            )
            loaded = None
            if val is not None:
                try:
                    loaded = int(str(val))
                except Exception:
                    loaded = None
            if isinstance(loaded, int):
                self._index = max(0, loaded)
                try:
                    logger.info(f"cycle index restored: {self._index}")
                except Exception:
                    pass
            else:
                self._seed_random()
        except Exception as e:
            try:
                logger.warning(f"cycle index load failed: {e}")
            except Exception:
                pass
            self._seed_random()

    def _seed_random(self) -> None:
        """Seed a random starting index using late sampling modulus as upper bound."""
        try:
            max_m = max(1, int(getattr(self._config, "SAMPLE_LATE_EVERY_M", 20)))
        except Exception:
            max_m = 20
        self._index = random.randint(0, max_m - 1)
        try:
            logger.info(f"cycle index initialized: {self._index}")
        except Exception:
            pass

    def next(self) -> int:
        """Advance and return the cycle index, wrapping conservatively if needed.

        Note: when the index exceeds `wrap_threshold`, it is reduced by modulo 1000
        to avoid unbounded growth. This can slightly change modulo sampling
        alignment at very large run counts. Since the index is persisted every
        `persist_interval` cycles, wrap events are rare and considered acceptable.
        """
        self._index += 1
        if self._index > self._wrap_threshold:
            self._index = self._index % 1000
        return self._index

    @property
    def current(self) -> int:
        """Return current cycle index."""
        return self._index

    async def persist_if_needed(self) -> None:
        """Persist the index every `persist_interval` cycles if flag enabled."""
        if not bool(getattr(self._config, "ENABLE_CYCLE_INDEX_PERSISTENCE", True)):
            return
        if (self._index % self._persist_interval) != 0:
            return
        if self._index == self._last_persisted:
            return
        try:
            await asyncio.to_thread(
                self._pipeline.set_pipeline_state_value,
                self._key,
                str(self._index),
            )
            self._last_persisted = self._index
        except Exception as e:
            try:
                logger.debug(f"cycle index persist failed: {e}")
            except Exception:
                pass
