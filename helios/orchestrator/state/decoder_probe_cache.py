# helios/orchestrator/state/decoder_probe_cache.py
"""Decoder probe cache with TTL and bounded size (LRU-like eviction).

Avoids repeated RPC parsing attempts for pools with unsupported program/layout.
Only UNSUPPORTED entries suppress probing via TTL; SUPPORTED entries allow probing.
"""

from __future__ import annotations

import time
from typing import Dict, Optional, TypedDict, Literal


class ProbeResult(TypedDict):
    """Cache entry shape for decoder probe results."""

    status: Literal["SUPPORTED", "UNSUPPORTED"]
    ts: float  # seconds since epoch


class DecoderProbeCache:
    """Cache managing decoder probe outcomes with TTL and size limits.

    Args:
        ttl_seconds: Time‑to‑live in seconds applied to UNSUPPORTED entries.
        max_size: Maximum number of entries to retain (default: 10_000).
    """

    def __init__(self, ttl_seconds: int, max_size: int = 10_000) -> None:
        self._cache: Dict[str, ProbeResult] = {}
        self._ttl = max(0, int(ttl_seconds))
        self._max_size = max(1, int(max_size))

    def should_probe(self, pool_id: str) -> bool:
        """Return True if a probe (RPC fetch/parse) should be attempted.

        Behavior:
        - If TTL <= 0, always probe.
        - If no entry, probe.
        - If entry is UNSUPPORTED and not expired, skip probing.
        - Otherwise, probe.
        """
        if self._ttl <= 0:
            return True
        entry = self._cache.get(pool_id)
        if not entry:
            return True
        if entry["status"] == "UNSUPPORTED":
            age = time.time() - float(entry.get("ts", 0.0) or 0.0)
            if age < self._ttl:
                return False
        return True

    def update(self, pool_id: str, is_supported: bool) -> None:
        """Record a probe result (SUPPORTED/UNSUPPORTED) for a pool.

        Maintains a simple insertion‑order eviction when the cache is full and a new key
        arrives. Python dict preserves insertion order in 3.7+.
        """
        status: Literal["SUPPORTED", "UNSUPPORTED"] = (
            "SUPPORTED" if is_supported else "UNSUPPORTED"
        )
        if len(self._cache) >= self._max_size and pool_id not in self._cache:
            try:
                self._cache.pop(next(iter(self._cache)))
            except StopIteration:
                pass
        self._cache[pool_id] = {"status": status, "ts": time.time()}

    def mark_supported(self, pool_id: str) -> None:
        """Mark a pool as SUPPORTED (does not suppress future probes)."""
        self.update(pool_id, True)

    def mark_unsupported(self, pool_id: str) -> None:
        """Mark a pool as UNSUPPORTED (suppresses probes within TTL)."""
        self.update(pool_id, False)

    def get_status(self, pool_id: str) -> Optional[str]:
        """Return cached status (SUPPORTED/UNSUPPORTED) if present, else None.

        TTL is not enforced here — use for diagnostics only.
        """
        entry = self._cache.get(pool_id)
        return entry["status"] if entry else None

    def purge_expired(self) -> int:
        """Remove expired UNSUPPORTED entries; return number removed.

        SUPPORTED entries are not TTL‑considered; they can be evicted by size
        pressure only.
        """
        if self._ttl <= 0 or not self._cache:
            return 0
        now = time.time()
        to_delete = [
            k
            for k, v in self._cache.items()
            if v["status"] == "UNSUPPORTED"
            and (now - float(v.get("ts", 0.0) or 0.0)) >= self._ttl
        ]
        for k in to_delete:
            self._cache.pop(k, None)
        return len(to_delete)
