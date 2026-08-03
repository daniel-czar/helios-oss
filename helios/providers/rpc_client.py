# helios/providers/rpc_client.py
"""Thin, typed JSON-RPC client for Solana HTTP endpoints.

Provides a minimal async client for interacting with Solana RPC endpoints
(Helius, Chainstack, Triton, etc.) with support for common operations like
getMultipleAccounts and getProgramAccounts.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Literal, Optional

import aiohttp
import logging
import time
from json import JSONDecodeError

rpc_latency: Any = None
RPC_METHODS: set[str] = set()
RETRYABLE_RPC_ERROR_CODES: set[int] = {429, -32005}
RETRYABLE_RPC_ERROR_MESSAGE_FRAGMENTS: tuple[str, ...] = (
    "rate limit",
    "too many requests",
    "temporarily unavailable",
    "overloaded",
    "timed out",
    "timeout",
    "try again",
)

# Conditional metrics import (optional dependency pattern)
try:
    from helios.monitoring.metrics_rpc import (
        RPC_METHODS as _RPC_METHODS,
        rpc_latency as _rpc_latency,
    )

    rpc_latency = _rpc_latency
    RPC_METHODS = _RPC_METHODS
except Exception:  # pragma: no cover - metrics optional at import time
    pass


def _is_retryable_rpc_error_payload(error: object) -> bool:
    """Return whether a JSON-RPC error payload is likely transport/provider transient."""

    if not isinstance(error, dict):
        return False

    code = error.get("code")
    if isinstance(code, int) and code in RETRYABLE_RPC_ERROR_CODES:
        return True

    message = error.get("message")
    if not isinstance(message, str):
        return False

    message_lower = message.lower()
    return any(
        fragment in message_lower for fragment in RETRYABLE_RPC_ERROR_MESSAGE_FRAGMENTS
    )


class RpcResponseError(RuntimeError):
    """Typed JSON-RPC error carrying retryability hints for callers."""

    def __init__(self, method: str, error: object, *, retryable: bool) -> None:
        self.method = method
        self.error = error
        self.retryable = retryable
        self.code: int | None = None
        self.rpc_message: str | None = None

        if isinstance(error, dict):
            raw_code = error.get("code")
            if isinstance(raw_code, int):
                self.code = raw_code
            raw_message = error.get("message")
            if isinstance(raw_message, str):
                self.rpc_message = raw_message

        message = self.rpc_message or str(error)
        super().__init__(f"RPC error for {method}: {message}")


class RpcClient:
    """Thin, typed JSON‑RPC client for Solana HTTP endpoints.

    Suitable for Helius, Chainstack, Triton, or any RFC‑compatible Solana RPC.

    Key ideas for devs switching from Solscan:
      • This talks directly to a Solana RPC endpoint over HTTP.
      • We call canonical methods like `getMultipleAccounts` and `getProgramAccounts`.
      • Responses are returned as dicts mirroring the RPC's raw 'result' payloads so you can
        compare them to docs/explorer output 1:1.

    Lifecycle:
        async with RpcClient(endpoint) as rpc:
            out = await rpc.get_multiple_accounts([...])

    Dependencies:
        aiohttp  (pip install aiohttp)
    """

    def __init__(
        self,
        endpoint: str,
        *,
        session: Optional[aiohttp.ClientSession] = None,
        timeout: float = 20.0,
        user_agent: str = "helios-rpc/0.2",
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> None:
        self.endpoint = endpoint
        self._session = session
        self._own_session = session is None
        self._timeout = timeout
        self._id = 0
        self._headers = {"Content-Type": "application/json", "User-Agent": user_agent}
        if extra_headers:
            self._headers.update(extra_headers or {})
        self._logger = logging.getLogger(__name__)
        # Lightweight request/retry accounting for stress tests / operational debugging.
        # These are best-effort counters (not persisted) and are safe to ignore.
        self._stats: Dict[str, Any] = {
            "rpc_calls_total": 0,  # logical calls (one per RpcClient._rpc invocation)
            "http_requests_total": 0,  # actual HTTP POST attempts (includes retries)
            "http_retries_total": 0,  # retry attempts (http_requests_total - rpc_calls_total when retried)
            "http_status_counts": {},  # status_code -> count
            "rpc_error_total": 0,  # JSON-RPC responses containing an 'error' field
            "json_parse_retry_total": 0,  # retries due to JSON parse errors
            "network_retry_total": 0,  # retries due to transient network/timeouts
        }

    def get_stats(self) -> Dict[str, Any]:
        """Return a best-effort copy of internal RPC call statistics."""
        try:
            status_counts = dict(self._stats.get("http_status_counts") or {})
        except Exception:
            status_counts = {}
        return {
            "rpc_calls_total": int(self._stats.get("rpc_calls_total") or 0),
            "http_requests_total": int(self._stats.get("http_requests_total") or 0),
            "http_retries_total": int(self._stats.get("http_retries_total") or 0),
            "http_status_counts": status_counts,
            "rpc_error_total": int(self._stats.get("rpc_error_total") or 0),
            "json_parse_retry_total": int(
                self._stats.get("json_parse_retry_total") or 0
            ),
            "network_retry_total": int(self._stats.get("network_retry_total") or 0),
        }

    def _log_retry_warning(self, message: str) -> None:
        """Emit retry warnings without letting logger failures alter retry flow."""

        try:
            if self._logger:
                self._logger.warning(message)
        except Exception:
            pass

    async def __aenter__(self) -> "RpcClient":
        if self._session is None:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self._timeout)
            )
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    async def close(self) -> None:
        """Close the underlying HTTP session if we created it."""

        if self._own_session and self._session is not None:
            await self._session.close()
            self._session = None

    async def _rpc(self, method: str, params: Any) -> Any:
        """Low‑level JSON‑RPC call.

        Args:
            method: RPC method name.
            params: Positional argument list or dict (per Solana RPC spec).

        Returns:
            The `result` field of the JSON‑RPC response.

        Raises:
            RuntimeError: if the HTTP call fails or RPC returns an 'error'.
        """
        if self._session is None:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self._timeout)
            )

        try:
            self._stats["rpc_calls_total"] = (
                int(self._stats.get("rpc_calls_total") or 0) + 1
            )
        except Exception:
            pass

        self._id += 1
        payload = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
        t0 = time.perf_counter()

        # Simple bounded retry for transient errors and rate limits
        max_attempts = 3
        base_delay = 0.5  # seconds
        retryable_status = {429, 502, 503, 504}

        attempt = 0
        last_err: Optional[Exception] = None
        while attempt < max_attempts:
            attempt += 1
            try:
                assert self._session is not None
                try:
                    self._stats["http_requests_total"] = (
                        int(self._stats.get("http_requests_total") or 0) + 1
                    )
                except Exception:
                    pass
                async with self._session.post(
                    self.endpoint,
                    json=payload,
                    headers=self._headers,
                    timeout=self._timeout,
                ) as resp:
                    # Raise for non-2xx
                    try:
                        resp.raise_for_status()
                    except aiohttp.ClientResponseError as cre:
                        try:
                            sc = int(cre.status)
                            status_counts = self._stats.get("http_status_counts")
                            if isinstance(status_counts, dict):
                                status_counts[sc] = int(status_counts.get(sc) or 0) + 1
                        except Exception:
                            pass
                        if cre.status in retryable_status and attempt < max_attempts:
                            # backoff then retry
                            delay = min(base_delay * (2 ** (attempt - 1)), 5.0)
                            try:
                                self._stats["http_retries_total"] = (
                                    int(self._stats.get("http_retries_total") or 0) + 1
                                )
                            except Exception:
                                pass
                            self._log_retry_warning(
                                f"RPC retry {attempt}/{max_attempts} for {method} status={cre.status}"
                            )
                            await asyncio.sleep(delay)
                            last_err = cre
                            continue
                        raise

                    # Parse JSON (content_type may differ between providers)
                    try:
                        data = await resp.json(content_type=None)
                    except (JSONDecodeError, aiohttp.ContentTypeError) as jde:
                        if attempt < max_attempts:
                            delay = min(base_delay * (2 ** (attempt - 1)), 5.0)
                            try:
                                self._stats["http_retries_total"] = (
                                    int(self._stats.get("http_retries_total") or 0) + 1
                                )
                                self._stats["json_parse_retry_total"] = (
                                    int(self._stats.get("json_parse_retry_total") or 0)
                                    + 1
                                )
                            except Exception:
                                pass
                            self._log_retry_warning(
                                f"RPC retry {attempt}/{max_attempts} for {method} json-parse"
                            )
                            await asyncio.sleep(delay)
                            last_err = jde
                            continue
                        raise

                if "error" in data:
                    retryable_rpc_error = _is_retryable_rpc_error_payload(data["error"])
                    try:
                        self._stats["rpc_error_total"] = (
                            int(self._stats.get("rpc_error_total") or 0) + 1
                        )
                    except Exception:
                        pass
                    rpc_error = RpcResponseError(
                        method,
                        data["error"],
                        retryable=retryable_rpc_error,
                    )
                    if retryable_rpc_error and attempt < max_attempts:
                        delay = min(base_delay * (2 ** (attempt - 1)), 5.0)
                        try:
                            self._stats["http_retries_total"] = (
                                int(self._stats.get("http_retries_total") or 0) + 1
                            )
                        except Exception:
                            pass
                        self._log_retry_warning(
                            f"RPC retry {attempt}/{max_attempts} for {method} rpc-error code={rpc_error.code}"
                        )
                        await asyncio.sleep(delay)
                        last_err = rpc_error
                        continue
                    try:
                        if rpc_latency is not None:
                            m = method if method in RPC_METHODS else "other"
                            rpc_latency.labels(method=m).observe(
                                max(0.0, time.perf_counter() - t0)
                            )
                    except Exception:
                        pass
                    raise rpc_error
                result = data.get("result")
                try:
                    if rpc_latency is not None:
                        m = method if method in RPC_METHODS else "other"
                        rpc_latency.labels(method=m).observe(
                            max(0.0, time.perf_counter() - t0)
                        )
                except Exception:
                    pass
                return result

            except (
                aiohttp.ClientConnectorError,
                aiohttp.ServerDisconnectedError,
                aiohttp.ClientOSError,
                asyncio.TimeoutError,
            ) as ce:
                if attempt < max_attempts:
                    delay = min(base_delay * (2 ** (attempt - 1)), 5.0)
                    try:
                        self._stats["http_retries_total"] = (
                            int(self._stats.get("http_retries_total") or 0) + 1
                        )
                        self._stats["network_retry_total"] = (
                            int(self._stats.get("network_retry_total") or 0) + 1
                        )
                    except Exception:
                        pass
                    self._log_retry_warning(
                        f"RPC retry {attempt}/{max_attempts} for {method} due to {type(ce).__name__}"
                    )
                    await asyncio.sleep(delay)
                    last_err = ce
                    continue
                raise
            except Exception:
                # Non-retryable or unknown; re-raise immediately
                raise

        # If loop exits unexpectedly, raise last error or generic
        if last_err:
            try:
                if rpc_latency is not None:
                    m = method if method in RPC_METHODS else "other"
                    rpc_latency.labels(method=m).observe(
                        max(0.0, time.perf_counter() - t0)
                    )
            except Exception:
                pass
            raise last_err
        raise RuntimeError(
            f"RPC call failed for {method} after {max_attempts} attempts"
        )

    # -----------------------------
    # Convenience RPC wrappers
    # -----------------------------

    async def get_multiple_accounts(
        self,
        pubkeys: List[str],
        *,
        commitment: Literal["processed", "confirmed", "finalized"] = "finalized",
        min_context_slot: Optional[int] = None,
        encoding: Literal["base64", "jsonParsed"] = "base64",
    ) -> Dict[str, Any]:
        """Batch fetch account states.

        Args:
            pubkeys: List of base58 account addresses.
            commitment: RPC commitment level (finalized recommended for snapshots).
            min_context_slot: Only process if the node has data for at least this slot.
            encoding: 'base64' is compact and fast; 'jsonParsed' is larger.

        Returns:
            Dictionary with 'context' (slot) and 'value' list of account infos.

        RPC:
            getMultipleAccounts(pubkeys, {encoding, commitment, minContextSlot})
        """
        opts: Dict[str, Any] = {"encoding": encoding, "commitment": commitment}
        if min_context_slot is not None:
            opts["minContextSlot"] = min_context_slot
        return await self._rpc("getMultipleAccounts", [pubkeys, opts])

    async def get_program_accounts(
        self,
        program_id: str,
        *,
        filters: List[Dict[str, Any]],
        data_slice: Optional[Dict[str, int]] = None,
        commitment: Literal["processed", "confirmed", "finalized"] = "finalized",
        encoding: Literal["base64", "jsonParsed"] = "base64",
    ) -> List[Dict[str, Any]]:
        """List accounts owned by a program, with server‑side filters.

        Common usage (holders baseline):
            filters=[{"memcmp": {"offset": 0, "bytes": mint_b58}}]

        Args:
            program_id: Base58 program address (e.g., Token program).
            filters: RPC‑side filters (memcmp, dataSize, etc.).
            data_slice: Optional server‑side slice (e.g., first 165 bytes for SPL Token account).
            commitment: RPC commitment level.
            encoding: 'base64' or 'jsonParsed'.

        Returns:
            List of objects with 'pubkey' and 'account'.

        RPC:
            getProgramAccounts(program_id, {encoding, commitment, filters, dataSlice})
        """
        cfg: Dict[str, Any] = {
            "encoding": encoding,
            "commitment": commitment,
            "filters": filters,
        }
        if data_slice:
            cfg["dataSlice"] = data_slice
        return await self._rpc("getProgramAccounts", [program_id, cfg])

    async def call(self, method: str, params: Any) -> Any:
        """Generic JSON-RPC call passthrough.

        Exposes low-level access for methods without a dedicated wrapper.
        """
        return await self._rpc(method, params)
