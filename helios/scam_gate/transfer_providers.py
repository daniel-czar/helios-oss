"""Transfer-history provider adapters for scam-gate graph workflows."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal, NotRequired, Protocol, TypedDict, cast

from helios.constants import (
    NATIVE_SOL_MINT_ADDRESS,
    SOL_DECIMALS,
    SOL_TRANSFER_MINTS,
)
from helios.providers.helius_client import (
    GetTransfersByAddressParams,
    GetTransfersByAddressResult,
    TransferComparisonFilter,
    TransfersByAddressFilters,
    WalletTransfersResponse,
)


TransferBackend = Literal["get-transfers-by-address", "wallet-api"]
TransferDirection = Literal["in", "out", "any"]
TRANSFER_BACKENDS: tuple[TransferBackend, ...] = (
    "get-transfers-by-address",
    "wallet-api",
)
GET_TRANSFERS_BY_ADDRESS_RETENTION_DAYS = 365


class NormalizedWalletTransfer(TypedDict):
    """Provider-neutral wallet transfer row consumed by scam-gate graph code."""

    signature: str | None
    timestamp: int | None
    slot: int | None
    direction: Literal["in", "out"]
    counterparty: str
    mint: str
    amountRaw: str
    decimals: int
    symbol: str
    backend: TransferBackend


class NormalizedTransferPage(TypedDict):
    """Provider-neutral transfer page with pagination and metadata."""

    data: list[NormalizedWalletTransfer]
    has_more: bool
    backend: TransferBackend
    raw_rows: int
    invalid_rows: int
    server_side_amount_filter_applied: bool
    transfer_retention_window_days: int | None
    query_filters: dict[str, object]
    pagination_valid: bool
    next_cursor: NotRequired[str]


class WalletTransferProvider(Protocol):
    """Protocol for paginated, normalized wallet transfer history."""

    backend: TransferBackend

    async def fetch_transfers(
        self,
        wallet: str,
        *,
        limit: int,
        cursor: str | None,
        min_lamports: int | None = None,
        direction: TransferDirection = "any",
        block_time_gte: int | None = None,
        block_time_lt: int | None = None,
    ) -> NormalizedTransferPage:
        """Return one normalized transfer page for a wallet."""


class WalletApiTransferClient(Protocol):
    """Subset of HeliusClient required by the legacy Wallet API adapter."""

    async def get_wallet_transfers(
        self,
        wallet: str,
        *,
        limit: int = 100,
        cursor: str | None = None,
    ) -> WalletTransfersResponse:
        """Return a raw Wallet API transfer page."""


class TransfersByAddressClient(Protocol):
    """Subset of HeliusClient required by the getTransfersByAddress adapter."""

    async def get_transfers_by_address(
        self,
        address: str,
        params: GetTransfersByAddressParams | None = None,
    ) -> GetTransfersByAddressResult:
        """Return a raw getTransfersByAddress page."""


class WalletApiTransferProvider:
    """Normalize legacy Wallet API transfer pages."""

    backend: TransferBackend = "wallet-api"

    def __init__(self, client: WalletApiTransferClient) -> None:
        self._client = client

    async def fetch_transfers(
        self,
        wallet: str,
        *,
        limit: int,
        cursor: str | None,
        min_lamports: int | None = None,
        direction: TransferDirection = "any",
        block_time_gte: int | None = None,
        block_time_lt: int | None = None,
    ) -> NormalizedTransferPage:
        """Return one normalized legacy Wallet API transfer page.

        Args:
            wallet: Owner wallet address.
            limit: Maximum rows requested from Helius.
            cursor: Optional legacy cursor.
            min_lamports: Present for contract parity; local filtering stays in
                consumers so legacy metric semantics remain comparable.
            direction: Present for contract parity; legacy provider returns all
                directions for consumer-side classification.
            block_time_gte: Present for contract parity.
            block_time_lt: Present for contract parity.

        Returns:
            Provider-neutral transfer page.
        """
        _ = (min_lamports, direction, block_time_gte, block_time_lt)
        page = await self._client.get_wallet_transfers(
            wallet,
            limit=limit,
            cursor=cursor,
        )
        rows = page.get("data", [])
        if not isinstance(rows, list):
            raise RuntimeError("Unexpected wallet transfers data shape")

        normalized: list[NormalizedWalletTransfer] = []
        invalid_rows = 0
        for row in rows:
            if not isinstance(row, Mapping):
                invalid_rows += 1
                continue
            transfer = _normalize_wallet_api_row(
                row=cast(Mapping[str, object], row),
                wallet=wallet,
            )
            if transfer is None:
                invalid_rows += 1
                continue
            normalized.append(transfer)

        pagination = page.get("pagination")
        pagination_valid, has_more, next_cursor = _normalize_legacy_pagination(
            pagination
        )
        out: NormalizedTransferPage = {
            "data": normalized,
            "has_more": has_more,
            "backend": self.backend,
            "raw_rows": len(rows),
            "invalid_rows": invalid_rows,
            "server_side_amount_filter_applied": False,
            "transfer_retention_window_days": None,
            "query_filters": {},
            "pagination_valid": pagination_valid,
        }
        if next_cursor is not None:
            out["next_cursor"] = next_cursor
        return out


class GetTransfersByAddressProvider:
    """Normalize Helius getTransfersByAddress RPC pages."""

    backend: TransferBackend = "get-transfers-by-address"

    def __init__(self, client: TransfersByAddressClient) -> None:
        self._client = client

    async def fetch_transfers(
        self,
        wallet: str,
        *,
        limit: int,
        cursor: str | None,
        min_lamports: int | None = None,
        direction: TransferDirection = "any",
        block_time_gte: int | None = None,
        block_time_lt: int | None = None,
    ) -> NormalizedTransferPage:
        """Return one normalized getTransfersByAddress transfer page.

        Args:
            wallet: Owner wallet address.
            limit: Maximum rows requested from Helius.
            cursor: Optional pagination token.
            min_lamports: Optional raw amount lower bound pushed server-side.
            direction: Direction relative to `wallet`.
            block_time_gte: Optional inclusive lower Unix timestamp.
            block_time_lt: Optional exclusive upper Unix timestamp.

        Returns:
            Provider-neutral transfer page.
        """
        params = _build_get_transfers_params(
            limit=limit,
            cursor=cursor,
            min_lamports=min_lamports,
            direction=direction,
            block_time_gte=block_time_gte,
            block_time_lt=block_time_lt,
        )
        page = await self._client.get_transfers_by_address(wallet, params)
        rows = page.get("data", [])
        if not isinstance(rows, list):
            raise RuntimeError("Unexpected getTransfersByAddress data shape")

        normalized: list[NormalizedWalletTransfer] = []
        invalid_rows = 0
        for row in rows:
            if not isinstance(row, Mapping):
                invalid_rows += 1
                continue
            transfer = _normalize_get_transfers_row(
                row=cast(Mapping[str, object], row),
                wallet=wallet,
            )
            if transfer is None:
                invalid_rows += 1
                continue
            normalized.append(transfer)

        next_cursor = _optional_str(page.get("paginationToken"))
        out: NormalizedTransferPage = {
            "data": normalized,
            "has_more": next_cursor is not None,
            "backend": self.backend,
            "raw_rows": len(rows),
            "invalid_rows": invalid_rows,
            "server_side_amount_filter_applied": min_lamports is not None,
            "transfer_retention_window_days": GET_TRANSFERS_BY_ADDRESS_RETENTION_DAYS,
            "query_filters": build_transfer_query_filters(
                backend=self.backend,
                min_lamports=min_lamports,
                direction=direction,
                block_time_gte=block_time_gte,
                block_time_lt=block_time_lt,
            ),
            "pagination_valid": True,
        }
        if next_cursor is not None:
            out["next_cursor"] = next_cursor
        return out


def build_transfer_provider(
    backend: TransferBackend,
    client: WalletApiTransferClient | TransfersByAddressClient,
) -> WalletTransferProvider:
    """Return the transfer provider for a backend.

    Args:
        backend: Transfer backend identifier.
        client: Helius client or test double.

    Returns:
        Provider adapter for `backend`.

    Raises:
        ValueError: If `backend` is unknown.
    """
    if backend == "get-transfers-by-address":
        return GetTransfersByAddressProvider(cast(TransfersByAddressClient, client))
    if backend == "wallet-api":
        return WalletApiTransferProvider(cast(WalletApiTransferClient, client))
    raise ValueError(f"Unsupported transfer backend: {backend}")


def parse_transfer_backend(value: object) -> TransferBackend:
    """Return a validated transfer backend value."""
    normalized = str(value).strip().lower()
    if normalized == "get-transfers-by-address":
        return "get-transfers-by-address"
    if normalized == "wallet-api":
        return "wallet-api"
    raise ValueError(f"Unsupported transfer backend: {value}")


def build_transfer_query_filters(
    *,
    backend: TransferBackend,
    min_lamports: int | None,
    direction: TransferDirection,
    block_time_gte: int | None = None,
    block_time_lt: int | None = None,
) -> dict[str, object]:
    """Return operator/checkpoint-visible effective transfer filters."""
    if backend == "wallet-api":
        return {}

    filters: dict[str, object] = {
        "direction": direction,
        "mint": NATIVE_SOL_MINT_ADDRESS,
        "solMode": "merged",
        "commitment": "finalized",
        "sortOrder": "desc",
    }
    if min_lamports is not None:
        filters["amount_gte"] = int(min_lamports)
    if block_time_gte is not None:
        filters["block_time_gte"] = int(block_time_gte)
    if block_time_lt is not None:
        filters["block_time_lt"] = int(block_time_lt)
    return filters


def _build_get_transfers_params(
    *,
    limit: int,
    cursor: str | None,
    min_lamports: int | None,
    direction: TransferDirection,
    block_time_gte: int | None,
    block_time_lt: int | None,
) -> GetTransfersByAddressParams:
    params: GetTransfersByAddressParams = {
        "direction": direction,
        "mint": NATIVE_SOL_MINT_ADDRESS,
        "solMode": "merged",
        "limit": limit,
        "commitment": "finalized",
        "sortOrder": "desc",
    }
    filters: TransfersByAddressFilters = {}
    if min_lamports is not None:
        amount_filter: TransferComparisonFilter = {"gte": int(min_lamports)}
        filters["amount"] = amount_filter
    block_time_filter: TransferComparisonFilter = {}
    if block_time_gte is not None:
        block_time_filter["gte"] = int(block_time_gte)
    if block_time_lt is not None:
        block_time_filter["lt"] = int(block_time_lt)
    if block_time_filter:
        filters["blockTime"] = block_time_filter
    if filters:
        params["filters"] = filters
    if cursor is not None:
        params["paginationToken"] = cursor
    return params


def _normalize_wallet_api_row(
    *,
    row: Mapping[str, object],
    wallet: str,
) -> NormalizedWalletTransfer | None:
    direction = str(row.get("direction", "")).strip().lower()
    if direction not in {"in", "out"}:
        return None
    counterparty = _optional_str(row.get("counterparty"))
    if counterparty is None or counterparty == wallet:
        return None
    amount_raw = _optional_str(row.get("amountRaw"))
    if amount_raw is None:
        return None
    try:
        int(amount_raw)
    except ValueError:
        return None
    return {
        "signature": _optional_str(row.get("signature")),
        "timestamp": _optional_int(row.get("timestamp")),
        "slot": _optional_int(row.get("slot")),
        "direction": cast(Literal["in", "out"], direction),
        "counterparty": counterparty,
        "mint": str(row.get("mint", "")).strip(),
        "amountRaw": amount_raw,
        "decimals": _optional_int(row.get("decimals")) or SOL_DECIMALS,
        "symbol": str(row.get("symbol", "")).strip().upper(),
        "backend": "wallet-api",
    }


def _normalize_get_transfers_row(
    *,
    row: Mapping[str, object],
    wallet: str,
) -> NormalizedWalletTransfer | None:
    transfer_type = _optional_str(row.get("type"))
    if transfer_type is not None and transfer_type.lower() != "transfer":
        return None

    from_user = _optional_str(row.get("fromUserAccount"))
    to_user = _optional_str(row.get("toUserAccount"))
    if from_user == wallet and to_user is not None and to_user != wallet:
        direction: Literal["in", "out"] = "out"
        counterparty = to_user
    elif to_user == wallet and from_user is not None and from_user != wallet:
        direction = "in"
        counterparty = from_user
    else:
        return None

    amount_raw = _optional_str(row.get("amount"))
    if amount_raw is None:
        return None
    try:
        int(amount_raw)
    except ValueError:
        return None

    mint = _optional_str(row.get("mint")) or NATIVE_SOL_MINT_ADDRESS
    symbol = "SOL" if mint in SOL_TRANSFER_MINTS else ""
    return {
        "signature": _optional_str(row.get("signature")),
        "timestamp": _optional_int(row.get("blockTime")),
        "slot": _optional_int(row.get("slot")),
        "direction": direction,
        "counterparty": counterparty,
        "mint": mint,
        "amountRaw": amount_raw,
        "decimals": _optional_int(row.get("decimals")) or SOL_DECIMALS,
        "symbol": symbol,
        "backend": "get-transfers-by-address",
    }


def _normalize_legacy_pagination(
    pagination: object,
) -> tuple[bool, bool, str | None]:
    if not isinstance(pagination, Mapping):
        return False, False, None
    has_more = pagination.get("hasMore")
    if not isinstance(has_more, bool):
        return False, False, None
    if not has_more:
        return True, False, None
    next_cursor = _optional_str(pagination.get("nextCursor"))
    if next_cursor is None:
        return False, True, None
    return True, True, next_cursor


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(str(value).strip())
    except ValueError:
        return None
