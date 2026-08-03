from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import parse_qsl, urlparse
from unittest.mock import AsyncMock, create_autospec, patch

import pytest

from helios.providers.helius_client import (
    HeliusClient,
    HeliusConfig,
    HeliusEndpoint,
    GetTransactionsForAddressParams,
    RateLimitConfig,
)
from helios.providers.rpc_client import RpcClient


def _make_client(cfg: HeliusConfig) -> tuple[HeliusClient, RpcClient, Any]:
    """Construct a HeliusClient with a strict RpcClient mock (no network)."""
    rpc_mock = create_autospec(RpcClient, instance=True, spec_set=True)
    rpc_mock.close = AsyncMock(return_value=None)

    with patch(
        "helios.providers.helius_client.RpcClient", autospec=True, return_value=rpc_mock
    ) as rpc_cls:
        client = HeliusClient(cfg)
    return client, rpc_mock, rpc_cls


class TestHeliusClientUrls:
    @pytest.mark.asyncio
    async def test_get_websocket_url_appends_api_key_when_missing(self) -> None:
        """WebSocket URL includes `api-key` query param when config provides it."""
        cfg = HeliusConfig(
            api_key="key123",
            rpc_url="https://mainnet.helius-rpc.com",
            wss_url="wss://mainnet.helius-rpc.com",
        )
        client, _rpc_mock, rpc_cls = _make_client(cfg)

        ws_url = client.get_websocket_url()
        query = dict(parse_qsl(urlparse(ws_url).query))
        assert query["api-key"] == "key123"

        # Underlying RPC endpoint is also authenticated.
        assert rpc_cls.call_args is not None
        (endpoint,), kwargs = rpc_cls.call_args
        assert "api-key=key123" in endpoint
        assert kwargs["timeout"] == float(cfg.timeout_seconds)

    @pytest.mark.asyncio
    async def test_get_websocket_url_does_not_override_existing_api_key(self) -> None:
        """Existing `api-key` query param is preserved (no override)."""
        cfg = HeliusConfig(
            api_key="NEW_KEY",
            rpc_url="https://mainnet.helius-rpc.com?api-key=EXISTING",
            wss_url="wss://mainnet.helius-rpc.com?api-key=EXISTING",
        )
        client, _rpc_mock, _rpc_cls = _make_client(cfg)

        ws_url = client.get_websocket_url()
        query = dict(parse_qsl(urlparse(ws_url).query))
        assert query["api-key"] == "EXISTING"


class TestHeliusClientRpcHelpers:
    @pytest.mark.asyncio
    async def test_rpc_property_exposes_underlying_rpc_client(self) -> None:
        """`HeliusClient.rpc` returns the RpcClient instance used for RPC calls."""
        cfg = HeliusConfig(api_key="k", rpc_url="https://rpc", wss_url="wss://wss")
        client, rpc_mock, _rpc_cls = _make_client(cfg)
        assert client.rpc is rpc_mock

    @pytest.mark.asyncio
    async def test_get_signatures_for_address_calls_rpc_and_filters_results(
        self,
    ) -> None:
        """Signature helper calls RPC fallback and returns only dict signatures."""
        cfg = HeliusConfig(api_key="k", rpc_url="https://rpc", wss_url="wss://wss")
        client, rpc_mock, _rpc_cls = _make_client(cfg)

        pace_mock = AsyncMock(return_value=None)
        setattr(client, "_pace", pace_mock)
        rpc_mock.call = AsyncMock(
            return_value=[{"signature": "sig1"}, "junk", {"signature": "sig2"}, 123]
        )

        sigs = await client.get_signatures_for_address(
            "pool_addr", limit=2, commitment="finalized"
        )
        assert sigs == ["sig1", "sig2"]

        pace_mock.assert_awaited_once_with(HeliusEndpoint.RPC)
        rpc_mock.call.assert_awaited_once()
        assert rpc_mock.call.await_args is not None
        method, params = rpc_mock.call.await_args.args
        assert method == "getSignaturesForAddress"
        assert params[0] == "pool_addr"
        assert params[1]["limit"] == 2 and params[1]["commitment"] == "finalized"

    @pytest.mark.asyncio
    async def test_get_slot_timestamps_returns_none_per_slot_on_failure(self) -> None:
        """Timestamp helper isolates per-slot failures and returns `{slot: None}`."""
        cfg = HeliusConfig(api_key="k", rpc_url="https://rpc", wss_url="wss://wss")
        client, rpc_mock, _rpc_cls = _make_client(cfg)

        pace_mock = AsyncMock(return_value=None)
        setattr(client, "_pace", pace_mock)

        async def fake_call(method: str, params: object) -> int:
            assert method == "getBlockTime"
            assert isinstance(params, list) and len(params) == 1
            slot = params[0]
            if slot == 101:
                raise RuntimeError("boom")
            if slot == 100:
                return 1700000000
            if slot == 102:
                return 1700000002
            raise AssertionError(f"unexpected slot: {slot}")

        rpc_mock.call = AsyncMock(side_effect=fake_call)

        out = await client.get_slot_timestamps([100, 101, 102])
        assert out == {100: 1700000000, 101: None, 102: 1700000002}

        assert pace_mock.await_count == 3
        assert {c.args[0] for c in pace_mock.await_args_list} == {HeliusEndpoint.RPC}

    @pytest.mark.asyncio
    async def test_get_transactions_for_address_paces_then_calls_rpc(self) -> None:
        cfg = HeliusConfig(api_key="k", rpc_url="https://rpc", wss_url="wss://wss")
        client, rpc_mock, _rpc_cls = _make_client(cfg)

        pace_mock = AsyncMock(return_value=None)
        setattr(client, "_pace", pace_mock)
        rpc_mock.call = AsyncMock(
            return_value={"data": [{"signature": "sig1"}], "paginationToken": None}
        )

        params: GetTransactionsForAddressParams = {
            "transactionDetails": "signatures",
            "sortOrder": "asc",
            "limit": 1,
            "filters": {"blockTime": {"gte": 1, "lt": 2}, "status": "succeeded"},
        }
        res = await client.get_transactions_for_address("pool_addr", params)
        assert res["data"][0]["signature"] == "sig1"

        pace_mock.assert_awaited_once_with(HeliusEndpoint.RPC)
        rpc_mock.call.assert_awaited_once_with(
            "getTransactionsForAddress", ["pool_addr", params]
        )

    @pytest.mark.asyncio
    async def test_rpc_passthrough_helpers_pace_then_delegate(self) -> None:
        """RPC helper methods pace and delegate to RpcClient wrappers."""
        cfg = HeliusConfig(api_key="k", rpc_url="https://rpc", wss_url="wss://wss")
        client, rpc_mock, _rpc_cls = _make_client(cfg)

        pace_mock = AsyncMock(return_value=None)
        setattr(client, "_pace", pace_mock)
        rpc_mock.get_multiple_accounts = AsyncMock(return_value={"value": []})
        rpc_mock.get_program_accounts = AsyncMock(return_value=[{"pubkey": "x"}])

        await client.get_multiple_accounts(["A"], encoding="base64")
        await client.get_program_accounts(
            "Program1111111111111111111111111111111111",
            filters=[{"memcmp": {"offset": 0, "bytes": "A"}}],
            encoding="base64",
        )

        assert pace_mock.await_count == 2
        assert [c.args[0] for c in pace_mock.await_args_list] == [
            HeliusEndpoint.RPC,
            HeliusEndpoint.RPC,
        ]

    @pytest.mark.asyncio
    async def test_get_credit_usage_increments_on_enhanced_pace(self) -> None:
        """Enhanced pacing increments credit usage counter."""
        cfg = HeliusConfig(
            api_key="k",
            rpc_url="https://rpc",
            wss_url="wss://wss",
            rate_limits=RateLimitConfig(enhanced_api_credits_per_second=1),
        )
        client, _rpc_mock, _rpc_cls = _make_client(cfg)

        client._last_enh_time = asyncio.get_event_loop().time()
        with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
            await client._pace(HeliusEndpoint.ENHANCED, credits=3)

        assert client.get_credit_usage()["enhanced_api_credits_used"] >= 3

    @pytest.mark.asyncio
    async def test_rpc_pace_concurrent_callers_do_not_exponentially_back_off(
        self,
    ) -> None:
        """Concurrent RPC pacing should not compound sleeps from stale pre-lock timestamps."""
        cfg = HeliusConfig(
            api_key="k",
            rpc_url="https://rpc",
            wss_url="wss://wss",
            rate_limits=RateLimitConfig(requests_per_second=100),
        )
        client, _rpc_mock, _rpc_cls = _make_client(cfg)

        fake_time = 0.0
        sleep_calls: list[float] = []

        class _FakeLoop:
            def time(self) -> float:
                return fake_time

        async def fake_sleep(delay: float) -> None:
            nonlocal fake_time
            sleep_calls.append(delay)
            fake_time += delay

        with (
            patch("asyncio.get_running_loop", return_value=_FakeLoop()),
            patch("asyncio.sleep", new=AsyncMock(side_effect=fake_sleep)),
        ):
            await asyncio.gather(*[client._pace(HeliusEndpoint.RPC) for _ in range(4)])

        assert sleep_calls == pytest.approx([0.01, 0.01, 0.01, 0.01])


class TestHeliusClientEnhancedWrappers:
    @pytest.mark.asyncio
    async def test_enhanced_wrappers_delegate_to_enhanced_request(self) -> None:
        """Enhanced wrapper methods pass correct payload/params and credits."""
        cfg = HeliusConfig(api_key="k", rpc_url="https://rpc", wss_url="wss://wss")
        client, _rpc_mock, _rpc_cls = _make_client(cfg)

        enhanced_request_mock = AsyncMock(return_value={"ok": True})
        setattr(client, "_enhanced_request", enhanced_request_mock)

        await client.get_parsed_transactions(["s1", "s2"])
        await client.get_token_holders("Mint", limit=10, offset=5)
        await client.get_transaction_history(
            "Addr", before="b", limit=7, tx_type="SWAP"
        )

        assert enhanced_request_mock.await_count == 3
        enhanced_request_mock.assert_any_await(
            "POST",
            "/transactions",
            json={"transactions": ["s1", "s2"], "commitment": "finalized"},
            credits=2,
        )
        enhanced_request_mock.assert_any_await(
            "GET",
            "/tokens/Mint/holders",
            params={"limit": 10, "offset": 5},
            credits=2,
        )
        enhanced_request_mock.assert_any_await(
            "GET",
            "/addresses/Addr/transactions",
            params={"limit": 7, "before": "b", "before-signature": "b", "type": "SWAP"},
            credits=1,
        )

    @pytest.mark.asyncio
    async def test_enhanced_wrappers_raise_when_api_key_missing(self) -> None:
        """Enhanced endpoints require api_key and fail fast when missing."""
        cfg = HeliusConfig(api_key="", rpc_url="https://rpc", wss_url="wss://wss")
        client, _rpc_mock, _rpc_cls = _make_client(cfg)

        with pytest.raises(RuntimeError, match="requires api_key"):
            await client.get_token_holders("Mint")
