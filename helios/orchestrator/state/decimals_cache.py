# helios/orchestrator/state/decimals_cache.py
"""Decimals cache with batched RPC resolution.

Encapsulates on-chain mint decimals lookup with in-memory caching and
batched getMultipleAccounts calls for the orchestrator.

Also caches full mint account info for security checks (freeze authority,
mint authority, Token-2022 extensions, etc.) without additional RPC calls.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Tuple, Optional

from helios.providers.rpc_client import RpcClient
from helios.constants import HeliusRPC


logger = logging.getLogger(__name__)


class DecimalsCache:
    """In-memory cache for mint decimals with RPC fallback.

    Also stores full mint account info for security checks.

    Args:
        rpc: RpcClient used to call getMultipleAccounts.
        max_size: Maximum number of mint entries to retain.
    """

    def __init__(self, rpc: RpcClient, max_size: int = 10_000) -> None:
        self._rpc = rpc
        self._cache: Dict[str, int] = {}
        self._supply_cache: Dict[str, str] = {}  # Cache for token supply
        self._mint_info_cache: Dict[str, Dict[str, Any]] = {}  # Full mint account info
        self._max_size = max(1, int(max_size))
        self._lock = asyncio.Lock()

    def get_known_decimals(self, mints: List[str]) -> Dict[str, int]:
        """Return decimals for the provided mints if present in cache."""
        return {m: int(self._cache[m]) for m in mints if m in self._cache}

    async def get(self, mint: str) -> Optional[int]:
        """Get decimals for a single mint, fetching via RPC if not cached.

        Returns:
            int decimals if known or fetched successfully, otherwise None.
        """
        # Fast path: cache
        if mint in self._cache:
            return int(self._cache[mint])

        # Fallback: resolve via fill_missing
        try:
            result = await self.fill_missing([mint])
        except Exception:
            return None
        dec = result.get(mint)
        # fill_missing returns 0 for unknowns; normalise 0 to None
        if dec is None:
            return None
        return int(dec) if dec > 0 else None

    async def fill_missing(self, mints: List[str]) -> Dict[str, int]:
        """Resolve missing decimals via RPC (batched) and return full mapping.

        The result contains an entry for every requested mint; unknowns are
        returned with value 0. Failures do not poison the cache.
        """
        if not mints:
            return {}
        unique = list(dict.fromkeys(mints))
        missing = [m for m in unique if m not in self._cache]

        if missing:
            # Serialize concurrent fetch updates
            async with self._lock:
                # Recompute missing inside lock in case another waiter populated it
                missing = [m for m in unique if m not in self._cache]
                if missing:
                    await self._fetch_batch(missing)

        return {m: int(self._cache.get(m, 0) or 0) for m in unique}

    async def _fetch_batch(self, mints: List[str]) -> None:
        """Batched jsonParsed calls to resolve decimals for the given mints."""
        batch = int(getattr(HeliusRPC, "GET_MULTIPLE_ACCOUNTS_BATCH", 100))
        chunks: List[List[str]] = [
            mints[i : i + batch] for i in range(0, len(mints), batch)
        ]

        async def _process_chunk(
            chunk_mints: List[str],
        ) -> List[Tuple[str, int, str, Optional[Dict[str, Any]]]]:
            out: List[Tuple[str, int, str, Optional[Dict[str, Any]]]] = []
            try:
                resp = await self._rpc.get_multiple_accounts(
                    chunk_mints,
                    commitment="finalized",
                    encoding="jsonParsed",
                )
                vals = resp.get("value") if isinstance(resp, dict) else None
                if not isinstance(vals, list):
                    vals = []
                for mint, acc in zip(chunk_mints, vals):
                    dec = 0
                    supply = "0"
                    mint_info: Optional[Dict[str, Any]] = None
                    try:
                        if acc is not None:
                            # Store full account for security checks
                            mint_info = {
                                "owner": acc.get("owner", ""),
                                "parsed": acc.get("data", {}).get("parsed", {}),
                            }
                            info = mint_info["parsed"].get("info", {})
                            dec = int(info.get("decimals", 0))
                            supply = str(info.get("supply", "0"))
                    except Exception:
                        dec = 0
                        supply = "0"
                        mint_info = None
                    out.append((mint, max(0, int(dec)), supply, mint_info))
            except Exception as e:
                try:
                    logger.warning(f"decimals fetch chunk failed: {e}")
                except Exception:
                    pass
                # Do not cache failures; allow retry on next call
            return out

        results_nested = await asyncio.gather(
            *[_process_chunk(c) for c in chunks], return_exceptions=False
        )
        for results in results_nested:
            for mint, dec, supply, mint_info in results:
                self._update_cache(mint, dec)
                self._update_supply_cache(mint, supply)
                if mint_info is not None:
                    self._update_mint_info_cache(mint, mint_info)

    def _update_cache(self, mint: str, decimals: int) -> None:
        if len(self._cache) >= self._max_size and mint not in self._cache:
            try:
                # Evict oldest inserted (insertion-order eviction)
                self._cache.pop(next(iter(self._cache)))
            except StopIteration:
                pass
        self._cache[mint] = int(decimals)

    def _update_supply_cache(self, mint: str, supply: str) -> None:
        """Update the supply cache with eviction if needed."""
        if len(self._supply_cache) >= self._max_size and mint not in self._supply_cache:
            try:
                # Evict oldest inserted (insertion-order eviction)
                self._supply_cache.pop(next(iter(self._supply_cache)))
            except StopIteration:
                pass
        self._supply_cache[mint] = supply

    def _update_mint_info_cache(self, mint: str, mint_info: Dict[str, Any]) -> None:
        """Update the mint info cache with eviction if needed."""
        if (
            len(self._mint_info_cache) >= self._max_size
            and mint not in self._mint_info_cache
        ):
            try:
                # Evict oldest inserted (insertion-order eviction)
                self._mint_info_cache.pop(next(iter(self._mint_info_cache)))
            except StopIteration:
                pass
        self._mint_info_cache[mint] = mint_info

    def get_supply(self, mint: str) -> Optional[str]:
        """Get cached supply for a mint."""
        return self._supply_cache.get(mint)

    def get_mint_info(self, mint: str) -> Optional[Dict[str, Any]]:
        """Get full mint account info for security checks.

        Returns the cached jsonParsed mint account data containing:
        - owner: Program ID (TokenkegQ... for SPL, TokenzQ... for Token-2022)
        - parsed.info.freezeAuthority: Freeze authority pubkey or None
        - parsed.info.mintAuthority: Mint authority pubkey or None
        - parsed.info.extensions: List of Token-2022 extensions (if applicable)

        Returns:
            Cached mint info dict, or None if not cached.
        """
        return self._mint_info_cache.get(mint)

    async def ensure_mint_info(self, mint: str) -> Optional[Dict[str, Any]]:
        """Ensure mint info is in cache, fetching if necessary.

        This method is used by TokenSafetyChecker to ensure the mint info
        is available without making additional RPC calls if already cached.

        Returns:
            Mint info dict, or None if fetch failed.
        """
        if mint in self._mint_info_cache:
            return self._mint_info_cache[mint]

        # Trigger fetch via fill_missing (which populates mint_info_cache)
        await self.fill_missing([mint])
        return self._mint_info_cache.get(mint)
