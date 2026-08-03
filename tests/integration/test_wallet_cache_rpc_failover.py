"""Integration tests for runtime wallet RPC failover without mocks."""

from __future__ import annotations

import time
from dataclasses import dataclass

import pytest
from aiohttp import web
from solders.pubkey import Pubkey
from solana.rpc.async_api import AsyncClient

from helios.constants import USDC_MINT_ADDRESS
from helios.trading.wallet import WalletBalanceCache

pytestmark = pytest.mark.integration


@dataclass(frozen=True)
class _BalanceSuccess:
    lamports: int


@dataclass(frozen=True)
class _HttpFailure:
    status: int = 503


@dataclass(frozen=True)
class _TokenSuccess:
    amount: int


class _RpcStubServer:
    """Tiny JSON-RPC stub server for AsyncClient integration tests."""

    def __init__(
        self,
        *,
        balance_behaviors: list[_BalanceSuccess | _HttpFailure],
        token_behavior: _TokenSuccess | _HttpFailure = _TokenSuccess(amount=0),
    ) -> None:
        self._balance_behaviors = list(balance_behaviors)
        self._token_behavior = token_behavior
        self._runner: web.AppRunner | None = None
        self.url: str | None = None
        self.balance_requests = 0
        self.token_requests = 0

    async def start(self, port: int) -> None:
        app = web.Application()
        app.router.add_post("/", self._handle)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", port)
        await site.start()
        self.url = f"http://127.0.0.1:{port}"

    async def close(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        payload = await request.json()
        method = str(payload.get("method"))
        request_id = payload.get("id")

        if method == "getBalance":
            self.balance_requests += 1
            behavior = self._next_balance_behavior()
            if isinstance(behavior, _HttpFailure):
                return web.Response(status=behavior.status, text="rpc unavailable")
            return web.json_response(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {
                        "context": {"slot": 1},
                        "value": behavior.lamports,
                    },
                }
            )

        if method == "getTokenAccountBalance":
            self.token_requests += 1
            token_behavior = self._token_behavior
            if isinstance(token_behavior, _HttpFailure):
                return web.Response(
                    status=token_behavior.status, text="rpc unavailable"
                )
            return web.json_response(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {
                        "context": {"slot": 1},
                        "value": {
                            "amount": str(token_behavior.amount),
                            "decimals": 6,
                            "uiAmount": token_behavior.amount / 1_000_000,
                            "uiAmountString": str(token_behavior.amount / 1_000_000),
                        },
                    },
                }
            )

        return web.json_response(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32601, "message": f"unsupported method {method}"},
            },
            status=400,
        )

    def _next_balance_behavior(self) -> _BalanceSuccess | _HttpFailure:
        if len(self._balance_behaviors) > 1:
            return self._balance_behaviors.pop(0)
        return self._balance_behaviors[0]


@pytest.mark.asyncio
async def test_wallet_cache_fails_over_to_later_rpc_endpoint(
    unused_tcp_port_factory,
) -> None:
    wallet_pubkey = Pubkey.from_string("11111111111111111111111111111111")
    bad_server = _RpcStubServer(balance_behaviors=[_HttpFailure()])
    healthy_server = _RpcStubServer(
        balance_behaviors=[_BalanceSuccess(lamports=2_500_000_000)],
        token_behavior=_TokenSuccess(amount=1_250_000),
    )
    bad_port = unused_tcp_port_factory()
    healthy_port = unused_tcp_port_factory()
    await bad_server.start(bad_port)
    await healthy_server.start(healthy_port)

    assert bad_server.url is not None
    assert healthy_server.url is not None
    clients = [
        AsyncClient(bad_server.url),
        AsyncClient(healthy_server.url),
    ]
    promoted_indices: list[int] = []

    try:
        wallet_cache = WalletBalanceCache(
            rpc_client=clients[0],
            rpc_clients=tuple(clients),
            rpc_endpoints=(bad_server.url, healthy_server.url),
            wallet_pubkey=wallet_pubkey,
            stable_mints=(USDC_MINT_ADDRESS,),
            ttl_seconds=2,
            promote_rpc_endpoint=promoted_indices.append,
            fresh_read_max_rounds=1,
            fresh_read_retry_delay_seconds=0.0,
        )

        snapshot = await wallet_cache.get_fresh_balances()
        sol_balance = await wallet_cache.get_fresh_sol_balance()

        assert snapshot == (1_250_000, 2_500_000_000)
        assert sol_balance == 2_500_000_000
        assert promoted_indices == [1]
        assert wallet_cache.current_rpc_index == 1
        assert bad_server.balance_requests == 1
        assert healthy_server.balance_requests == 2
        assert healthy_server.token_requests == 1
    finally:
        for client in clients:
            await client.close()
        await bad_server.close()
        await healthy_server.close()


@pytest.mark.asyncio
async def test_wallet_cache_retries_after_full_rpc_sweep_failure(
    unused_tcp_port_factory,
) -> None:
    wallet_pubkey = Pubkey.from_string("11111111111111111111111111111111")
    always_bad_server = _RpcStubServer(balance_behaviors=[_HttpFailure()])
    flaky_server = _RpcStubServer(
        balance_behaviors=[
            _HttpFailure(),
            _BalanceSuccess(lamports=1_750_000_000),
        ]
    )
    bad_port = unused_tcp_port_factory()
    flaky_port = unused_tcp_port_factory()
    await always_bad_server.start(bad_port)
    await flaky_server.start(flaky_port)

    assert always_bad_server.url is not None
    assert flaky_server.url is not None
    clients = [
        AsyncClient(always_bad_server.url),
        AsyncClient(flaky_server.url),
    ]

    try:
        wallet_cache = WalletBalanceCache(
            rpc_client=clients[0],
            rpc_clients=tuple(clients),
            rpc_endpoints=(always_bad_server.url, flaky_server.url),
            wallet_pubkey=wallet_pubkey,
            stable_mints=(USDC_MINT_ADDRESS,),
            ttl_seconds=2,
            fresh_read_max_rounds=2,
            fresh_read_retry_delay_seconds=0.15,
        )

        started_at = time.monotonic()
        sol_balance = await wallet_cache.get_fresh_sol_balance()
        elapsed = time.monotonic() - started_at

        assert sol_balance == 1_750_000_000
        assert wallet_cache.current_rpc_index == 1
        assert always_bad_server.balance_requests == 2
        assert flaky_server.balance_requests == 2
        assert elapsed >= 0.12
    finally:
        for client in clients:
            await client.close()
        await always_bad_server.close()
        await flaky_server.close()
