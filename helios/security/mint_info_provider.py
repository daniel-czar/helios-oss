# helios/security/mint_info_provider.py
"""Mint info provider for security checks in the trading service.

Fetches and caches full mint account info (including freeze authority,
mint authority, and Token-2022 extensions) for security checks.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, TYPE_CHECKING

from helios.trading.executor.rpc_pool import RpcClientPool

if TYPE_CHECKING:
    from solana.rpc.async_api import AsyncClient

logger = logging.getLogger(__name__)


class _RetryableMissingMintInfoError(RuntimeError):
    """Raised when one endpoint returns an empty mint-account response."""


def _response_value(response: object) -> object | None:
    """Return the RPC `value` field across object and mapping response shapes."""
    value = getattr(response, "value", None)
    if value is None and isinstance(response, dict):
        value = response.get("value")
    return value


def _log_best_effort(
    logger_obj: logging.Logger, method_name: str, message: str
) -> None:
    """Emit a log message without letting logger failures alter return behavior."""

    try:
        method = getattr(logger_obj, method_name)
        method(message)
    except Exception:
        pass


class MintInfoProvider:
    """Provides mint account info for security checks.

    This class fetches and caches the jsonParsed mint account data needed
    for contract-level security checks. It's designed for use in the
    trading service where we don't have access to the orchestrator's
    DecimalsCache.
    """

    def __init__(
        self,
        rpc_client: "AsyncClient | RpcClientPool",
        max_size: int = 5000,
    ) -> None:
        """Initialize MintInfoProvider.

        Args:
            rpc_client: Solana RPC client or pool for fetching account info.
            max_size: Maximum number of entries to cache.
        """
        self._rpc = rpc_client
        self._cache: dict[str, dict[str, Any]] = {}
        self._max_size = max(1, int(max_size))
        self._lock = asyncio.Lock()

    def get_mint_info(self, mint: str) -> dict[str, Any] | None:
        """Get cached mint info (synchronous, cache-only).

        Returns:
            Cached mint info dict, or None if not cached.
        """
        return self._cache.get(mint)

    async def ensure_mint_info(self, mint: str) -> dict[str, Any] | None:
        """Ensure mint info is available, fetching if necessary.

        Args:
            mint: Token mint address.

        Returns:
            Mint info dict containing:
            - owner: Program ID (SPL Token or Token-2022)
            - parsed.info.freezeAuthority: Freeze authority or None
            - parsed.info.mintAuthority: Mint authority or None
            - parsed.info.extensions: Token-2022 extensions (if applicable)
        """
        if mint in self._cache:
            return self._cache[mint]

        async with self._lock:
            # Double-check after acquiring lock
            if mint in self._cache:
                return self._cache[mint]

            try:
                mint_info = await self._fetch_mint_info(mint)
                if mint_info is not None:
                    self._update_cache(mint, mint_info)
                return mint_info
            except Exception as e:
                _log_best_effort(
                    logger, "warning", f"Failed to fetch mint info for {mint}: {e}"
                )
                return None

    async def _rpc_read(
        self,
        reader: Callable[["AsyncClient"], Awaitable[object]],
        *,
        operation_name: str,
        retry_on_empty_value: bool = False,
    ) -> object:
        """Execute an RPC read directly or via pool failover."""
        if isinstance(self._rpc, RpcClientPool):

            async def _pool_reader(client: "AsyncClient") -> object:
                response = await reader(client)
                if retry_on_empty_value and _response_value(response) is None:
                    raise _RetryableMissingMintInfoError(
                        f"{operation_name} returned no value"
                    )
                return response

            return await self._rpc.read_with_failover(
                _pool_reader,
                operation_name=operation_name,
            )
        return await reader(self._rpc)

    async def _fetch_mint_info(self, mint: str) -> dict[str, Any] | None:
        """Fetch mint account info via RPC."""
        try:
            from solders.pubkey import Pubkey

            mint_pubkey = Pubkey.from_string(mint)
            response = await self._rpc_read(
                lambda client: client.get_account_info_json_parsed(
                    mint_pubkey,
                    commitment="finalized",
                ),
                operation_name=f"security mint info fetch for {mint}",
                retry_on_empty_value=True,
            )

            # Handle both old and new solana-py response formats
            if hasattr(response, "value"):
                value = response.value
            elif isinstance(response, dict):
                value = response.get("value")
            else:
                value = None

            if value is None:
                _log_best_effort(logger, "warning", f"Mint account not found: {mint}")
                return None

            # Extract owner and parsed data
            owner = str(getattr(value, "owner", None) or "")
            if not owner and isinstance(value, dict):
                owner = str(value.get("owner", ""))

            # Get parsed data
            data = getattr(value, "data", None)
            if data is None and isinstance(value, dict):
                data = value.get("data", {})

            parsed = {}
            if data is not None and hasattr(data, "parsed"):
                parsed = data.parsed
            elif isinstance(data, dict):
                parsed = data.get("parsed", {})

            # Convert parsed to dict if it's a structured object
            if hasattr(parsed, "__dict__"):
                parsed = self._convert_to_dict(parsed)
            elif not isinstance(parsed, dict):
                parsed = {}

            return {
                "owner": owner,
                "parsed": parsed,
            }

        except Exception as e:
            _log_best_effort(
                logger, "error", f"RPC error fetching mint info for {mint}: {e}"
            )
            return None

    def _convert_to_dict(self, obj: Any) -> Any:
        """Convert a structured object to a dictionary recursively."""
        if isinstance(obj, dict):
            return {k: self._convert_to_dict(v) for k, v in obj.items()}
        elif hasattr(obj, "__dict__"):
            return {k: self._convert_to_dict(v) for k, v in vars(obj).items()}
        elif isinstance(obj, (list, tuple)):
            return [self._convert_to_dict(item) for item in obj]
        else:
            return obj

    def _update_cache(self, mint: str, mint_info: dict[str, Any]) -> None:
        """Update cache with eviction if needed."""
        if len(self._cache) >= self._max_size and mint not in self._cache:
            try:
                # Evict oldest inserted
                self._cache.pop(next(iter(self._cache)))
            except StopIteration:
                pass
        self._cache[mint] = mint_info

    def clear_cache(self) -> None:
        """Clear the cache."""
        self._cache.clear()


__all__ = ["MintInfoProvider"]
