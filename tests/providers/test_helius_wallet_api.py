from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock
from unittest.mock import patch

import aiohttp
import pytest

from helios.providers.helius_client import HeliusClient, HeliusConfig


class _StaticResponse:
    def __init__(self, payload, *, status: int = 200) -> None:
        self._payload = payload
        self._status = status

    def raise_for_status(self) -> None:
        if self._status >= 400:
            raise aiohttp.ClientResponseError(
                request_info=None,
                history=(),
                status=self._status,
                message="not found" if self._status == 404 else "error",
            )

    async def json(self, content_type=None):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _WalletApiSession:
    def __init__(self) -> None:
        self.closed = False
        self.get_calls: list[tuple[str, dict[str, object] | None]] = []

    async def close(self) -> None:
        self.closed = True

    def get(self, url: str, params=None):
        self.get_calls.append((url, params))
        if "/identity" in url:
            return _StaticResponse(
                {
                    "address": "wallet",
                    "type": "exchange",
                    "category": "Centralized Exchange",
                    "name": "Exchange 1",
                }
            )
        return _StaticResponse(
            {
                "data": [
                    {
                        "signature": "sig1",
                        "timestamp": 1700000000,
                        "direction": "out",
                        "counterparty": "other",
                        "mint": "So11111111111111111111111111111111111111112",
                        "symbol": "SOL",
                        "amountRaw": "1000000000",
                        "decimals": 9,
                    }
                ],
                "pagination": {"hasMore": False},
            }
        )

    def post(self, url: str, params=None, json=None):
        raise AssertionError("Unexpected POST")


class _RpcStub:
    def __init__(self, result) -> None:
        self.result = result
        self.calls: list[tuple[str, list[object]]] = []

    async def call(self, method: str, params: list[object]):
        self.calls.append((method, params))
        return self.result

    async def close(self) -> None:
        return None


class _NotFoundSession(_WalletApiSession):
    def get(self, url: str, params=None):
        self.get_calls.append((url, params))
        return _StaticResponse({"error": "missing"}, status=404)


class _RetrySession(_WalletApiSession):
    def __init__(self) -> None:
        super().__init__()
        self._attempt = 0

    def get(self, url: str, params=None):
        self.get_calls.append((url, params))
        self._attempt += 1
        if self._attempt == 1:
            return _StaticResponse({"error": "rate limited"}, status=429)
        return _StaticResponse(
            {
                "data": [
                    {
                        "signature": "sig1",
                        "timestamp": 1700000000,
                        "direction": "out",
                        "counterparty": "other",
                        "mint": "So11111111111111111111111111111111111111112",
                        "symbol": "SOL",
                        "amountRaw": "1000000000",
                        "decimals": 9,
                    }
                ],
                "pagination": {"hasMore": False},
            }
        )


class _TimeoutRetrySession(_WalletApiSession):
    def __init__(self) -> None:
        super().__init__()
        self._attempt = 0

    def get(self, url: str, params=None):
        self.get_calls.append((url, params))
        self._attempt += 1
        if self._attempt == 1:

            class _TimeoutResponse:
                async def __aenter__(self_inner):
                    raise asyncio.TimeoutError()

                async def __aexit__(self_inner, exc_type, exc, tb):
                    return False

            return _TimeoutResponse()
        return _StaticResponse(
            {
                "data": [
                    {
                        "signature": "sig1",
                        "timestamp": 1700000000,
                        "direction": "out",
                        "counterparty": "other",
                        "mint": "So11111111111111111111111111111111111111112",
                        "symbol": "SOL",
                        "amountRaw": "1000000000",
                        "decimals": 9,
                    }
                ],
                "pagination": {"hasMore": False},
            }
        )


@pytest.mark.asyncio
async def test_wallet_api_helpers_use_wallet_api_base() -> None:
    session = _WalletApiSession()
    cfg = HeliusConfig(api_key="A")
    client = HeliusClient(cfg)

    with patch("aiohttp.ClientSession", return_value=session):
        identity = await client.get_wallet_identity("wallet")
        transfers = await client.get_wallet_transfers(
            "wallet",
            limit=25,
            cursor="next",
        )

    assert identity is not None
    assert identity["type"] == "exchange"
    assert transfers["data"][0]["counterparty"] == "other"
    assert session.get_calls[0][0].startswith(
        "https://api.helius.xyz/v1/wallet/wallet/identity"
    )
    assert session.get_calls[1][0].startswith(
        "https://api.helius.xyz/v1/wallet/wallet/transfers"
    )
    assert session.get_calls[1][1] == {"limit": 25, "cursor": "next"}


@pytest.mark.asyncio
async def test_wallet_identity_returns_none_on_404() -> None:
    session = _NotFoundSession()
    cfg = HeliusConfig(api_key="A")
    client = HeliusClient(cfg)

    with patch("aiohttp.ClientSession", return_value=session):
        identity = await client.get_wallet_identity("missing")

    assert identity is None


@pytest.mark.asyncio
async def test_wallet_transfers_retries_on_429() -> None:
    session = _RetrySession()
    cfg = HeliusConfig(api_key="A")
    client = HeliusClient(cfg)

    with patch("aiohttp.ClientSession", return_value=session):
        with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
            transfers = await client.get_wallet_transfers("wallet")

    assert transfers["data"][0]["counterparty"] == "other"
    assert len(session.get_calls) == 2


@pytest.mark.asyncio
async def test_wallet_transfers_retries_on_timeout() -> None:
    session = _TimeoutRetrySession()
    cfg = HeliusConfig(api_key="A")
    client = HeliusClient(cfg)

    with patch("aiohttp.ClientSession", return_value=session):
        with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
            transfers = await client.get_wallet_transfers("wallet")

    assert transfers["data"][0]["counterparty"] == "other"
    assert len(session.get_calls) == 2


@pytest.mark.asyncio
async def test_get_transfers_by_address_sends_rpc_params() -> None:
    rpc = _RpcStub({"data": [], "paginationToken": "next"})
    client = HeliusClient(HeliusConfig(api_key="A"))
    client._rpc_client = rpc  # type: ignore[assignment]

    result = await client.get_transfers_by_address(
        "wallet",
        {
            "mint": "So11111111111111111111111111111111111111111",
            "solMode": "merged",
            "limit": 25,
        },
    )

    assert result["paginationToken"] == "next"
    assert rpc.calls == [
        (
            "getTransfersByAddress",
            [
                "wallet",
                {
                    "mint": "So11111111111111111111111111111111111111111",
                    "solMode": "merged",
                    "limit": 25,
                },
            ],
        )
    ]


@pytest.mark.asyncio
async def test_get_transfers_by_address_rejects_non_dict_result() -> None:
    rpc = _RpcStub([])
    client = HeliusClient(HeliusConfig(api_key="A"))
    client._rpc_client = rpc  # type: ignore[assignment]

    with pytest.raises(RuntimeError, match="getTransfersByAddress"):
        await client.get_transfers_by_address("wallet")


@pytest.mark.asyncio
async def test_get_credit_usage_preserves_enhanced_key_and_tracks_historical_rpc_credits() -> (
    None
):
    rpc = _RpcStub({"data": []})
    client = HeliusClient(HeliusConfig(api_key="A"))
    client._rpc_client = rpc  # type: ignore[assignment]

    await client.get_transfers_by_address("wallet")

    assert client.get_credit_usage() == {
        "enhanced_api_credits_used": 0,
        "historical_rpc_credits_used": 10,
        "rpc_credits_used": 10,
        "total_credits_used": 10,
    }
