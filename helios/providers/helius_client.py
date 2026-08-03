# helios/providers/helius_client.py
"""Helius-specific RPC client with rate limiting and enhanced API support.

Extends the base RPC client with Helius-specific features including rate
limiting, enhanced API endpoints, and proper API key handling.
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass
from enum import Enum
from typing import (
    Any,
    Dict,
    List,
    Literal,
    NotRequired,
    Optional,
    Sequence,
    TypedDict,
    cast,
)
from urllib.parse import urlencode, urlparse, urlunparse, parse_qsl

import aiohttp

from helios.constants import HeliusRPC
from helios.providers.rpc_client import RpcClient


class HeliusEndpoint(Enum):
    RPC = "rpc"
    ENHANCED = "enhanced"


RETRYABLE_HTTP_STATUSES: set[int] = {408, 429, 500, 502, 503, 504}


@dataclass
class RateLimitConfig:
    requests_per_second: int = HeliusRPC.RPC_RATE_LIMIT
    burst_size: int = HeliusRPC.RPC_RATE_LIMIT
    enhanced_api_credits_per_second: int = 100


@dataclass
class HeliusConfig:
    api_key: str
    rpc_url: str = HeliusRPC.MAINNET_RPC
    wss_url: str = HeliusRPC.MAINNET_WSS
    enhanced_api_base: str = HeliusRPC.ENHANCED_API_BASE
    wallet_api_base: str = "https://api.helius.xyz"
    rate_limits: Optional[RateLimitConfig] = None
    max_retries: int = 3
    timeout_seconds: int = 30
    use_compression: bool = True


def _with_api_key(url: str, api_key: str) -> str:
    """Append api-key query parameter to a URL if not present."""
    parsed = urlparse(url)
    q = dict(parse_qsl(parsed.query))
    if "api-key" not in q and api_key:
        q["api-key"] = api_key
    new_query = urlencode(q)
    return urlunparse(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            parsed.params,
            new_query,
            parsed.fragment,
        )
    )


def redact_url(url: str) -> str:
    """Return a copy of the URL with sensitive URL credentials redacted.

    Currently masks userinfo and removes 'api-key' if present. Extend as needed.
    """
    try:
        parsed = urlparse(url)
        q = dict(parse_qsl(parsed.query))
        if "api-key" in q:
            q["api-key"] = "***"
        new_query = urlencode(q)
        netloc = parsed.netloc
        if "@" in netloc:
            netloc = f"***@{netloc.rsplit('@', 1)[1]}"
        return urlunparse(
            (
                parsed.scheme,
                netloc,
                parsed.path,
                parsed.params,
                new_query,
                parsed.fragment,
            )
        )
    except Exception:
        # Best-effort; return input if parsing fails
        return url


def _retry_delay_seconds(attempt: int) -> float:
    """Return exponential backoff with light jitter per Helius guidance."""
    base_delay = min(30.0, float(2**attempt))
    return base_delay * (0.75 + random.random() * 0.5)


class HeliusEnhancedAPIError(RuntimeError):
    """Raised for Helius Enhanced API HTTP errors with redacted URL context."""

    def __init__(self, *, status: int, method: str, url: str, message: str) -> None:
        super().__init__(f"{status} {message} ({method} {url})")
        self.status = int(status)
        self.method = str(method)
        self.url = str(url)
        self.message = str(message)


class BlockTimeFilter(TypedDict, total=False):
    gte: int
    lt: int
    lte: int


class TransactionsForAddressFilters(TypedDict, total=False):
    blockTime: BlockTimeFilter
    status: Literal["succeeded", "failed"]


class GetTransactionsForAddressParams(TypedDict, total=False):
    transactionDetails: Literal["signatures", "full"]
    sortOrder: Literal["asc", "desc"]
    limit: int
    filters: TransactionsForAddressFilters
    paginationToken: str


class TransferComparisonFilter(TypedDict, total=False):
    gt: int
    gte: int
    lt: int
    lte: int


class TransfersByAddressFilters(TypedDict, total=False):
    amount: TransferComparisonFilter
    blockTime: TransferComparisonFilter
    slot: TransferComparisonFilter


GetTransfersByAddressParams = TypedDict(
    "GetTransfersByAddressParams",
    {
        "with": str,
        "direction": Literal["in", "out", "any"],
        "mint": str,
        "solMode": Literal["merged", "separate"],
        "filters": TransfersByAddressFilters,
        "limit": int,
        "paginationToken": str,
        "commitment": Literal["finalized", "confirmed"],
        "sortOrder": Literal["asc", "desc"],
    },
    total=False,
)


class GetTransfersByAddressRecord(TypedDict, total=False):
    signature: str
    slot: int
    blockTime: int
    type: str
    fromUserAccount: str
    toUserAccount: str
    fromTokenAccount: str
    toTokenAccount: str
    mint: str
    amount: str
    decimals: int
    uiAmount: str
    feeAmount: str
    feeUiAmount: str
    confirmationStatus: str
    transactionIdx: int
    instructionIdx: int
    innerInstructionIdx: int


class GetTransfersByAddressResult(TypedDict, total=False):
    data: List[GetTransfersByAddressRecord]
    paginationToken: str


class WalletIdentityResponse(TypedDict, total=False):
    address: Optional[str]
    type: str
    name: str
    category: str
    tags: List[str]
    inputDomain: str
    unresolved: bool


class WalletTransferRecord(TypedDict):
    signature: str
    timestamp: int
    direction: Literal["in", "out"]
    counterparty: str
    mint: str
    amountRaw: str
    decimals: int
    slot: NotRequired[int]
    amount: NotRequired[float]
    symbol: NotRequired[str]


class WalletTransferPagination(TypedDict, total=False):
    hasMore: bool
    nextCursor: str


class WalletTransfersResponse(TypedDict, total=False):
    data: List[WalletTransferRecord]
    pagination: WalletTransferPagination


class HeliusClient:
    """Unified client for Helius RPC and Enhanced API.

    - Wraps RpcClient for standard JSON-RPC methods.
    - Provides aiohttp session for Enhanced API endpoints with basic rate limiting.
    - Builds authenticated URLs via `api-key` query parameter.
    """

    def __init__(self, config: HeliusConfig) -> None:
        self._cfg = config
        self._rl = config.rate_limits or RateLimitConfig()

        # Authenticated endpoints
        rpc_endpoint = _with_api_key(config.rpc_url, config.api_key)
        self._wss_url = _with_api_key(config.wss_url, config.api_key)
        # Store the *base* Enhanced API URL without query params; append api-key after
        # joining the endpoint path to avoid malformed URLs like ".../v0?api-key=.../transactions".
        self._enhanced_base = config.enhanced_api_base
        self._wallet_api_base = config.wallet_api_base

        # Underlying RPC client (with auth via URL query param)
        self._rpc_client = RpcClient(
            rpc_endpoint, timeout=float(config.timeout_seconds)
        )

        # Enhanced API HTTP session
        self._session: Optional[aiohttp.ClientSession] = None

        # Simple rate/credit accounting
        self._rpc_lock = asyncio.Lock()
        self._last_rpc_time = 0.0
        self._enh_lock = asyncio.Lock()
        self._last_enh_time = 0.0
        self._credits_used = 0
        self._historical_rpc_credits_used = 0
        self._closed = False

    async def __aenter__(self) -> "HeliusClient":
        if self._session is None:
            timeout = aiohttp.ClientTimeout(total=self._cfg.timeout_seconds)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    async def close(self) -> None:
        # Close Enhanced API HTTP session
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None

        # Close underlying RPC client session
        try:
            if hasattr(self._rpc_client, "close"):
                await self._rpc_client.close()
        except Exception:
            # Best-effort; avoid raising on shutdown
            pass

        self._closed = True

    # -----------------------------
    # Basic rate limiting helpers
    # -----------------------------
    async def _pace(self, endpoint: HeliusEndpoint, credits: int = 1) -> None:
        """Coarse rate limiter: spaces requests by endpoint family."""
        loop = asyncio.get_running_loop()
        if endpoint is HeliusEndpoint.RPC:
            async with self._rpc_lock:
                now = loop.time()
                min_interval = 1.0 / max(1, self._rl.requests_per_second)
                delta = now - self._last_rpc_time
                if delta < min_interval:
                    await asyncio.sleep(min_interval - delta)
                self._last_rpc_time = loop.time()
        else:
            async with self._enh_lock:
                now = loop.time()
                min_interval = 1.0 / max(1, self._rl.enhanced_api_credits_per_second)
                delta = now - self._last_enh_time
                if delta < min_interval:
                    await asyncio.sleep(min_interval - delta)
                self._last_enh_time = loop.time()
                self._credits_used += max(1, credits)

    def get_credit_usage(self) -> Dict[str, Any]:
        return {
            "enhanced_api_credits_used": self._credits_used,
            "historical_rpc_credits_used": self._historical_rpc_credits_used,
            "rpc_credits_used": self._historical_rpc_credits_used,
            "total_credits_used": (
                self._credits_used + self._historical_rpc_credits_used
            ),
        }

    def get_websocket_url(self) -> str:
        return self._wss_url

    @property
    def rpc(self) -> RpcClient:
        """Public accessor for the underlying RpcClient."""
        return self._rpc_client

    # -----------------------------
    # Standard RPC passthrough
    # -----------------------------
    async def get_multiple_accounts(
        self, pubkeys: List[str], **kwargs
    ) -> Dict[str, Any]:
        await self._pace(HeliusEndpoint.RPC)
        return await self._rpc_client.get_multiple_accounts(pubkeys, **kwargs)

    async def get_program_accounts(
        self, program_id: str, **kwargs
    ) -> List[Dict[str, Any]]:
        await self._pace(HeliusEndpoint.RPC)
        return await self._rpc_client.get_program_accounts(program_id, **kwargs)

    async def get_transactions_for_address(
        self, address: str, params: GetTransactionsForAddressParams
    ) -> Dict[str, Any]:
        """Helius RPC extension: getTransactionsForAddress.

        Args:
            address: The address to query.
            params: RPC params dict (paginationToken, filters, etc).

        Returns:
            Raw `result` dict from the RPC response.
        """
        await self._pace(HeliusEndpoint.RPC)
        res = await self._rpc_client.call(
            "getTransactionsForAddress", [address, params]
        )
        if not isinstance(res, dict):
            raise RuntimeError("Unexpected getTransactionsForAddress response shape")
        return res

    async def get_transfers_by_address(
        self,
        address: str,
        params: GetTransfersByAddressParams | None = None,
    ) -> GetTransfersByAddressResult:
        """Helius RPC extension: getTransfersByAddress.

        Args:
            address: Owner wallet address to query; do not pass an ATA.
            params: Optional filter, sort, and pagination config.

        Returns:
            Parsed transfer-history page returned by Helius.

        Raises:
            RuntimeError: If Helius returns an unexpected response shape.
        """
        await self._pace(HeliusEndpoint.RPC)
        self._historical_rpc_credits_used += 10
        res = await self._rpc_client.call(
            "getTransfersByAddress",
            [address, params or {}],
        )
        if not isinstance(res, dict):
            raise RuntimeError("Unexpected getTransfersByAddress response shape")
        return cast(GetTransfersByAddressResult, res)

    # -----------------------------
    # Hybrid helpers
    # -----------------------------
    async def get_slot_timestamps(self, slots: List[int]) -> Dict[int, Optional[int]]:
        """Attempt batch via Enhanced API; fallback to RPC getBlockTime per slot."""

        # TODO: Implement enhanced batch if such endpoint exists; for now use RPC fallback
        async def _one(s: int) -> tuple[int, Optional[int]]:
            try:
                await self._pace(HeliusEndpoint.RPC)
                ts = await self._rpc_client.call("getBlockTime", [s])
                return s, ts
            except Exception:
                return s, None

        pairs = await asyncio.gather(*[_one(s) for s in slots])
        return {s: t for s, t in pairs}

    async def get_signatures_for_address(
        self, address: str, limit: int = 1000, **kwargs
    ) -> List[str]:
        """Use Enhanced API if available; fallback to RPC getSignaturesForAddress."""
        # Fallback to RPC
        await self._pace(HeliusEndpoint.RPC)
        cfg = {"limit": limit}
        cfg.update(kwargs)
        res = await self._rpc_client.call("getSignaturesForAddress", [address, cfg])
        return [
            signature
            for it in (res or [])
            if isinstance(it, dict)
            for signature in [it.get("signature")]
            if isinstance(signature, str) and signature
        ]

    # -----------------------------
    # Enhanced API methods
    # -----------------------------
    async def get_parsed_transactions(
        self, signatures: List[str], commitment: str = "finalized"
    ) -> List[Dict[str, Any]]:
        """Enhanced API: batch parse transactions.

        Note: Currently unused by the RPC pipeline – retained for future features
        (e.g., faster volume/trader parsing via Enhanced API). Safe to keep idle.
        """
        payload = {"transactions": signatures, "commitment": commitment}
        return await self._enhanced_request(
            "POST", "/transactions", json=payload, credits=max(1, len(signatures))
        )

    async def get_token_holders(
        self, mint: str, limit: int = 100, offset: int = 0
    ) -> Dict[str, Any]:
        """Enhanced API: fetch token holders.

        Note: Currently unused by the RPC pipeline – retained for future features.
        """
        params = {"limit": limit, "offset": offset}
        path = f"/tokens/{mint}/holders"
        return await self._enhanced_request("GET", path, params=params, credits=2)

    async def get_transaction_history(
        self,
        address: str,
        before: Optional[str] = None,
        limit: int = 100,
        tx_type: Optional[str] = None,
        *,
        gte_time: Optional[int] = None,
        lte_time: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Enhanced API: get address transaction history.

        Args:
            address: The address to query.
            before: Optional signature cursor for pagination.
            limit: Max number of results to return (Enhanced API max is 100).
            tx_type: Optional Enhanced API `type` filter (e.g. "SWAP").
            gte_time: Optional Unix seconds lower bound (inclusive).
            lte_time: Optional Unix seconds upper bound (inclusive).
        """
        params: Dict[str, Any] = {"limit": limit}
        if before:
            # Helius docs and behavior are inconsistent across environments:
            # some examples use `before`, others use `before-signature`. Sending
            # both avoids pagination stalls when one is ignored server-side.
            params["before"] = before
            params["before-signature"] = before
        if tx_type:
            params["type"] = tx_type
        if gte_time is not None:
            params["gte-time"] = int(gte_time)
        if lte_time is not None:
            params["lte-time"] = int(lte_time)
        path = f"/addresses/{address}/transactions"
        return await self._enhanced_request("GET", path, params=params, credits=1)

    async def get_wallet_identity(
        self,
        address: str,
    ) -> Optional[WalletIdentityResponse]:
        """Wallet API: look up identity metadata for a wallet.

        Args:
            address: Solana wallet address or supported domain name.

        Returns:
            The identity payload when Helius has a match, otherwise `None` for
            a 404 "unknown wallet" response.
        """
        path = f"/v1/wallet/{address}/identity"
        result = await self._wallet_request(
            "GET",
            path,
            credits=1,
            allow_not_found=True,
        )
        if result is None:
            return None
        if not isinstance(result, dict):
            raise RuntimeError("Unexpected wallet identity response shape")
        return cast(WalletIdentityResponse, result)

    async def get_wallet_identities(
        self,
        addresses: Sequence[str],
    ) -> dict[str, Optional[WalletIdentityResponse]]:
        """Wallet API: batch-look up wallet identity metadata.

        Args:
            addresses: Up to 100 wallet addresses or supported domain names.

        Returns:
            Mapping keyed by the original input address. Unknown or unresolved
            entries map to `None`.
        """
        normalized_addresses = [
            str(address).strip() for address in addresses if str(address).strip()
        ]
        if not normalized_addresses:
            return {}
        if len(normalized_addresses) > 100:
            raise ValueError("Wallet batch identity lookup supports at most 100 items")

        result = await self._wallet_request(
            "POST",
            "/v1/wallet/batch-identity",
            json={"addresses": normalized_addresses},
            credits=1,
        )
        if not isinstance(result, list):
            raise RuntimeError("Unexpected batch wallet identity response shape")
        if len(result) != len(normalized_addresses):
            raise RuntimeError("Unexpected batch wallet identity response size")

        identities: dict[str, Optional[WalletIdentityResponse]] = {}
        for input_address, entry in zip(normalized_addresses, result):
            if not isinstance(entry, dict):
                raise RuntimeError("Unexpected batch wallet identity entry shape")
            if bool(entry.get("unresolved")) or entry.get("address") is None:
                identities[input_address] = None
                continue
            identities[input_address] = cast(WalletIdentityResponse, entry)
        return identities

    async def get_wallet_transfers(
        self,
        wallet: str,
        *,
        limit: int = 100,
        cursor: Optional[str] = None,
    ) -> WalletTransfersResponse:
        """Wallet API: fetch transfer history for a wallet.

        Args:
            wallet: Solana wallet address.
            limit: Maximum number of transfers to return (1-100).
            cursor: Optional pagination cursor from a previous response.

        Returns:
            The raw wallet-transfers payload with `data` and `pagination`.
        """
        params: Dict[str, Any] = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        path = f"/v1/wallet/{wallet}/transfers"
        result = await self._wallet_request(
            "GET",
            path,
            params=params,
            credits=1,
        )
        if not isinstance(result, dict):
            raise RuntimeError("Unexpected wallet transfers response shape")
        return cast(WalletTransfersResponse, result)

    # -----------------------------
    # Internal Enhanced API request
    # -----------------------------
    async def _wallet_request(
        self,
        method: str,
        endpoint: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json: Any = None,
        credits: int = 1,
        allow_not_found: bool = False,
    ) -> Any:
        """Issue a Wallet API request with basic retries and optional 404 handling."""
        if not self._cfg.api_key:
            raise RuntimeError("Helius Wallet API requires api_key")
        if self._session is None:
            timeout = aiohttp.ClientTimeout(total=self._cfg.timeout_seconds)
            self._session = aiohttp.ClientSession(timeout=timeout)

        await self._pace(HeliusEndpoint.ENHANCED, credits=credits)

        base = self._wallet_api_base.rstrip("/")
        endpoint = endpoint if endpoint.startswith("/") else "/" + endpoint
        url = _with_api_key(f"{base}{endpoint}", self._cfg.api_key)
        redacted_url = redact_url(url)

        for attempt in range(max(1, self._cfg.max_retries)):
            try:
                if method.upper() == "GET":
                    async with self._session.get(url, params=params) as resp:
                        resp.raise_for_status()
                        return await resp.json(content_type=None)
                if method.upper() == "POST":
                    async with self._session.post(
                        url,
                        params=params,
                        json=json,
                    ) as resp:
                        resp.raise_for_status()
                        return await resp.json(content_type=None)
                raise ValueError(f"Unsupported method for wallet request: {method}")
            except aiohttp.ClientResponseError as e:
                if allow_not_found and e.status == 404:
                    return None
                if (
                    e.status in RETRYABLE_HTTP_STATUSES
                    and attempt + 1 < self._cfg.max_retries
                ):
                    await asyncio.sleep(_retry_delay_seconds(attempt))
                    continue
                raise HeliusEnhancedAPIError(
                    status=int(e.status),
                    method=str(method).upper(),
                    url=redacted_url,
                    message=str(getattr(e, "message", "") or "HTTP error"),
                ) from None
            except (
                aiohttp.ClientConnectionError,
                aiohttp.ClientPayloadError,
                asyncio.TimeoutError,
            ):
                if attempt + 1 < self._cfg.max_retries:
                    await asyncio.sleep(_retry_delay_seconds(attempt))
                    continue
                raise

    async def _enhanced_request(
        self,
        method: str,
        endpoint: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json: Any = None,
        credits: int = 1,
    ) -> Any:
        if not self._cfg.api_key:
            raise RuntimeError("Helius Enhanced API requires api_key")
        if self._session is None:
            timeout = aiohttp.ClientTimeout(total=self._cfg.timeout_seconds)
            self._session = aiohttp.ClientSession(timeout=timeout)

        await self._pace(HeliusEndpoint.ENHANCED, credits=credits)

        # Build URL with api-key
        base = self._enhanced_base.rstrip("/")
        endpoint = endpoint if endpoint.startswith("/") else "/" + endpoint
        url = _with_api_key(f"{base}{endpoint}", self._cfg.api_key)
        redacted_url = redact_url(url)

        # Attach params (api-key already applied in base)
        # aiohttp handles query params via params=...
        for attempt in range(max(1, self._cfg.max_retries)):
            try:
                if method.upper() == "GET":
                    async with self._session.get(url, params=params) as resp:
                        resp.raise_for_status()
                        return await resp.json(content_type=None)
                elif method.upper() == "POST":
                    async with self._session.post(
                        url, params=params, json=json
                    ) as resp:
                        resp.raise_for_status()
                        return await resp.json(content_type=None)
                else:
                    raise ValueError(
                        f"Unsupported method for enhanced request: {method}"
                    )
            except aiohttp.ClientResponseError as e:
                if (
                    e.status in RETRYABLE_HTTP_STATUSES
                    and attempt + 1 < self._cfg.max_retries
                ):
                    await asyncio.sleep(_retry_delay_seconds(attempt))
                    continue
                raise HeliusEnhancedAPIError(
                    status=int(e.status),
                    method=str(method).upper(),
                    url=redacted_url,
                    message=str(getattr(e, "message", "") or "HTTP error"),
                ) from None
            except (
                aiohttp.ClientConnectionError,
                aiohttp.ClientPayloadError,
                asyncio.TimeoutError,
            ):
                if attempt + 1 < self._cfg.max_retries:
                    await asyncio.sleep(_retry_delay_seconds(attempt))
                    continue
                raise
