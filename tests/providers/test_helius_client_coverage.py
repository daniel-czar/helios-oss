import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from helios.providers.helius_client import (
    HeliusClient,
    HeliusConfig,
    HeliusEnhancedAPIError,
    _with_api_key,
    redact_url,
    HeliusEndpoint,
)


class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    async def json(self, content_type=None):  # noqa: D401
        return self._payload

    async def __aenter__(self):  # noqa: D401
        return self

    async def __aexit__(self, exc_type, exc, tb):  # noqa: D401
        return False


class _FakeSession:
    def __init__(self):
        self.closed = False
        self.get_calls = []
        self.post_calls = []

    async def close(self):  # noqa: D401
        self.closed = True

    def get(self, url, params=None):  # noqa: D401
        self.get_calls.append((url, params))
        return _FakeResp({"ok": True, "url": url, "params": params})

    def post(self, url, params=None, json=None):  # noqa: D401
        self.post_calls.append((url, params, json))
        return _FakeResp({"ok": True, "url": url, "params": params, "json": json})


@pytest.mark.asyncio
async def test_with_api_key_and_redact_and_urls():
    base = "https://rpc.example.dev"
    api_key = "KEY"
    out = _with_api_key(base, api_key)
    assert "api-key=KEY" in out
    red = redact_url(out)
    assert "api-key=%2A%2A%2A" in red or "api-key=***" in red

    cfg = HeliusConfig(
        api_key=api_key,
        rpc_url=base,
        wss_url=base.replace("http", "ws"),
        enhanced_api_base="https://enhanced",
    )
    hc = HeliusClient(cfg)
    assert "api-key=KEY" in hc.get_websocket_url()
    # rpc passthrough property
    assert hc.rpc is not None

    # Force redact_url exception path
    with patch(
        "helios.providers.helius_client.urlparse", side_effect=RuntimeError("x")
    ):
        assert redact_url("not a url") == "not a url"


def test_redact_url_masks_url_credentials():
    redacted = redact_url("postgresql://user:secret@db.example:5432/helios?api-key=KEY")

    assert "user:secret" not in redacted
    assert "secret" not in redacted
    assert "postgresql://***@db.example:5432/helios" in redacted
    assert "api-key=%2A%2A%2A" in redacted or "api-key=***" in redacted


@pytest.mark.asyncio
async def test_aenter_close_and_credit_usage(monkeypatch):
    cfg = HeliusConfig(
        api_key="A",
        rpc_url="https://r",
        wss_url="wss://w",
        enhanced_api_base="https://e",
    )
    hc = HeliusClient(cfg)
    # Patch aiohttp session
    with patch("aiohttp.ClientSession", return_value=_FakeSession()):
        async with hc as _h:
            assert _h is hc
            # Force an enhanced GET (credits increment)
            res = await hc._enhanced_request(
                "GET", "/tokens/abc/holders", params={"limit": 1}, credits=2
            )
            assert res["ok"] is True
            stats = hc.get_credit_usage()
            assert stats["enhanced_api_credits_used"] >= 2
        # After context exit, session closed
        assert hc._session is None


@pytest.mark.asyncio
async def test_pace_branches_and_enhanced_helpers(monkeypatch):
    cfg = HeliusConfig(
        api_key="A",
        rpc_url="https://r",
        wss_url="wss://w",
        enhanced_api_base="https://e",
    )
    hc = HeliusClient(cfg)
    # Make deltas small so sleep is invoked
    hc._last_rpc_time = asyncio.get_event_loop().time()
    hc._last_enh_time = asyncio.get_event_loop().time()
    with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
        await hc._pace(HeliusEndpoint.RPC)
        await hc._pace(HeliusEndpoint.ENHANCED, credits=3)
    assert hc.get_credit_usage()["enhanced_api_credits_used"] >= 3
    # Exercise enhanced helpers routing
    with patch("aiohttp.ClientSession", return_value=_FakeSession()):
        async with hc:
            await hc.get_parsed_transactions(["s1", "s2"])  # POST
            await hc.get_token_holders("Mint")  # GET
            await hc.get_transaction_history(
                "addr", before="b", limit=10, tx_type="SWAP"
            )


@pytest.mark.asyncio
async def test_enhanced_request_post_and_retries(monkeypatch):
    cfg = HeliusConfig(
        api_key="A",
        rpc_url="https://r",
        wss_url="wss://w",
        enhanced_api_base="https://e",
    )
    hc = HeliusClient(cfg)

    # Inject a fake session that fails first, then succeeds
    class _FlakySession(_FakeSession):
        def __init__(self):
            super().__init__()
            self.attempt = 0

        def post(self, url, params=None, json=None):
            self.attempt += 1
            if self.attempt < 2:
                # Simulate a connection error that should be retried
                import aiohttp

                class _Bad:
                    async def __aenter__(self_inner):
                        raise aiohttp.ClientConnectionError()

                    async def __aexit__(self_inner, exc_type, exc, tb):
                        return False

                return _Bad()
            return super().post(url, params=params, json=json)

    with patch("aiohttp.ClientSession", return_value=_FlakySession()):
        # Should retry and then succeed
        res = await hc._enhanced_request(
            "POST", "/transactions", json={"transactions": ["sig"]}, credits=1
        )
        assert res["ok"] is True


@pytest.mark.asyncio
async def test_enhanced_request_unsupported_and_5xx_retry(monkeypatch):
    cfg = HeliusConfig(
        api_key="A",
        rpc_url="https://r",
        wss_url="wss://w",
        enhanced_api_base="https://e",
    )
    hc = HeliusClient(cfg)
    # Unsupported
    with patch("aiohttp.ClientSession", return_value=_FakeSession()):
        async with hc:
            with pytest.raises(ValueError):
                await hc._enhanced_request("PUT", "/x")

    # 5xx then success
    class _Resp503(_FakeResp):
        def raise_for_status(self):
            import aiohttp

            raise aiohttp.ClientResponseError(
                request_info=None, history=(), status=503, message="svc down"
            )

    class _SessSeq:
        def __init__(self):
            self._first = True
            self.closed = False

        async def close(self):
            self.closed = True

        def get(self, url, params=None):
            if self._first:
                self._first = False
                return _Resp503({})
            return _FakeResp({"ok": True})

        def post(self, url, params=None, json=None):
            return _FakeResp({"ok": True})

    with patch("aiohttp.ClientSession", return_value=_SessSeq()):
        res = await hc._enhanced_request("GET", "/tokens/abc/holders")
        assert res["ok"] is True


@pytest.mark.asyncio
async def test_enhanced_request_requires_api_key():
    cfg = HeliusConfig(
        api_key="",
        rpc_url="https://r",
        wss_url="wss://w",
        enhanced_api_base="https://e",
    )
    hc = HeliusClient(cfg)
    with pytest.raises(RuntimeError):
        await hc._enhanced_request("GET", "/anything")


@pytest.mark.asyncio
async def test_rpc_passthrough_helpers(monkeypatch):
    cfg = HeliusConfig(
        api_key="A",
        rpc_url="https://r",
        wss_url="wss://w",
        enhanced_api_base="https://e",
    )
    hc = HeliusClient(cfg)

    # Stub out RPC client methods and _pace to avoid sleeps
    async def fake_pace(endpoint, credits=1):
        return None

    hc._pace = fake_pace  # type: ignore
    hc._rpc_client.get_multiple_accounts = AsyncMock(return_value={"value": []})
    hc._rpc_client.get_program_accounts = AsyncMock(return_value=[{"pubkey": "x"}])
    hc._rpc_client.call = AsyncMock(
        side_effect=[[{"signature": "s1"}], [{"signature": "s2"}]]
    )

    out1 = await hc.get_multiple_accounts(["a"])  # noqa: F841
    out2 = await hc.get_program_accounts("pid")  # noqa: F841
    sigs = await hc.get_signatures_for_address("addr", limit=2)
    assert sigs == ["s1"]

    # slot timestamps fallback path
    hc._rpc_client.call = AsyncMock(side_effect=[1, RuntimeError("boom")])
    ts_map = await hc.get_slot_timestamps([100, 101])
    assert ts_map[100] == 1 and ts_map[101] is None


@pytest.mark.asyncio
async def test_close_swallows_rpc_client_close_errors(monkeypatch):
    """`HeliusClient.close()` is best-effort and must not raise on RPC close failures."""
    cfg = HeliusConfig(
        api_key="A",
        rpc_url="https://r",
        wss_url="wss://w",
        enhanced_api_base="https://e",
    )
    hc = HeliusClient(cfg)

    hc._session = _FakeSession()  # type: ignore[assignment]
    hc._rpc_client.close = AsyncMock(side_effect=RuntimeError("rpc close failed"))  # type: ignore[attr-defined]

    await hc.close()
    assert hc._closed is True


@pytest.mark.asyncio
async def test_enhanced_request_5xx_exhausted_reraises(monkeypatch):
    """5xx responses re-raise once retries are exhausted."""
    cfg = HeliusConfig(
        api_key="A",
        rpc_url="https://r",
        wss_url="wss://w",
        enhanced_api_base="https://e",
        max_retries=1,
    )
    hc = HeliusClient(cfg)
    hc._pace = AsyncMock(return_value=None)  # type: ignore[assignment]

    class _Resp503(_FakeResp):
        def raise_for_status(self):
            import aiohttp

            raise aiohttp.ClientResponseError(
                request_info=None, history=(), status=503, message="svc down"
            )

    class _SessSeq(_FakeSession):
        def get(self, url, params=None):  # noqa: D401
            return _Resp503({"ok": False})

    with patch("aiohttp.ClientSession", return_value=_SessSeq()):
        with pytest.raises(HeliusEnhancedAPIError) as ei:
            await hc._enhanced_request("GET", "/tokens/abc/holders")
        assert int(getattr(ei.value, "status", 0) or 0) == 503


@pytest.mark.asyncio
async def test_enhanced_request_error_string_never_leaks_api_key(monkeypatch):
    """Raised Enhanced API errors must not include the plaintext api key in their string."""
    api_key = "SUPER_SECRET_KEY"
    cfg = HeliusConfig(
        api_key=api_key,
        rpc_url="https://r",
        wss_url="wss://w",
        enhanced_api_base="https://e",
        max_retries=1,
    )
    hc = HeliusClient(cfg)
    hc._pace = AsyncMock(return_value=None)  # type: ignore[assignment]

    import aiohttp

    class _Resp404(_FakeResp):
        def raise_for_status(self):
            raise aiohttp.ClientResponseError(
                request_info=None, history=(), status=404, message="not found"
            )

    class _Sess404(_FakeSession):
        def get(self, url, params=None):  # noqa: D401
            # Ensure the request URL does include the key; the raised error must not.
            assert api_key in url
            return _Resp404({"ok": False})

    with patch("aiohttp.ClientSession", return_value=_Sess404()):
        with pytest.raises(HeliusEnhancedAPIError) as ei:
            await hc._enhanced_request("GET", "/tokens/abc/holders")
        assert api_key not in str(ei.value)


@pytest.mark.asyncio
async def test_enhanced_request_connection_error_exhausted_reraises(monkeypatch):
    """Connection/payload errors re-raise once retries are exhausted."""
    cfg = HeliusConfig(
        api_key="A",
        rpc_url="https://r",
        wss_url="wss://w",
        enhanced_api_base="https://e",
        max_retries=1,
    )
    hc = HeliusClient(cfg)
    hc._pace = AsyncMock(return_value=None)  # type: ignore[assignment]

    import aiohttp

    class _SessConnErr(_FakeSession):
        def get(self, url, params=None):  # noqa: D401, ARG002
            class _Bad:
                async def __aenter__(self_inner):  # noqa: D401
                    raise aiohttp.ClientConnectionError()

                async def __aexit__(self_inner, exc_type, exc, tb):  # noqa: D401
                    return False

            return _Bad()

    with patch("aiohttp.ClientSession", return_value=_SessConnErr()):
        with pytest.raises(aiohttp.ClientConnectionError):
            await hc._enhanced_request("GET", "/tokens/abc/holders")
