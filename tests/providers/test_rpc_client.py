import asyncio
from json import JSONDecodeError
from types import SimpleNamespace
from typing import Any, List
from unittest.mock import AsyncMock

import aiohttp
import pytest
from yarl import URL
from multidict import CIMultiDict

from helios.providers.rpc_client import RpcClient, RpcResponseError


class FakeResponse:
    def __init__(
        self,
        *,
        status: int = 200,
        json_data: Any | None = None,
        json_side_effect: Exception | None = None,
        raise_status_exc: Exception | None = None,
    ):
        self.status = status
        self._json_data = json_data
        self._json_side_effect = json_side_effect
        self._raise_status_exc = raise_status_exc

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def raise_for_status(self) -> None:
        if self._raise_status_exc:
            raise self._raise_status_exc
        if self.status >= 400:
            # Construct a real aiohttp.ClientResponseError to exercise retry logic
            req_info = aiohttp.RequestInfo(
                url=URL("http://test"),
                method="POST",
                headers=CIMultiDict(),
                real_url=URL("http://test"),
            )
            raise aiohttp.ClientResponseError(
                request_info=req_info,
                history=(),
                status=self.status,
                message="boom",
                headers=None,
            )

    async def json(
        self, content_type: str | None = None
    ) -> Any:  # noqa: ARG002 — match signature
        if self._json_side_effect:
            raise self._json_side_effect
        return self._json_data


class FakeSession:
    def __init__(
        self,
        plan: List[FakeResponse | Exception] | None = None,
        raise_on_post: Exception | None = None,
    ):
        self._plan = plan or []
        self._i = 0
        self._closed = False
        self._raise_on_post = raise_on_post

    async def close(self):
        self._closed = True

    def post(self, *args, **kwargs):  # noqa: D401 — acts as async CM factory
        if self._raise_on_post:
            raise self._raise_on_post
        if self._i >= len(self._plan):
            # default ok
            return FakeResponse(json_data={"result": None})
        r = self._plan[self._i]
        self._i += 1
        if isinstance(r, Exception):
            raise r
        return r


class _BadWarningLogger:
    def warning(self, _message: str) -> None:
        raise RuntimeError("logger fail")


@pytest.mark.asyncio
async def test_rpc_client_happy_path_and_wrappers():
    sess = FakeSession(plan=[FakeResponse(json_data={"result": {"ok": 1}})])
    rpc = RpcClient("http://endpoint", session=sess)
    out = await rpc.call("getHealth", [])
    assert out == {"ok": 1}

    # getMultipleAccounts encodes options
    sess2 = FakeSession(
        plan=[FakeResponse(json_data={"result": {"context": {"slot": 1}, "value": []}})]
    )
    rpc2 = RpcClient("http://endpoint", session=sess2)
    res = await rpc2.get_multiple_accounts(
        ["A"], commitment="finalized", min_context_slot=5, encoding="base64"
    )
    assert "context" in res and "value" in res

    # getProgramAccounts with dataSlice
    sess3 = FakeSession(plan=[FakeResponse(json_data={"result": []})])
    rpc3 = RpcClient("http://endpoint", session=sess3)
    items = await rpc3.get_program_accounts(
        "Prog", filters=[{"dataSize": 165}], data_slice={"offset": 0, "length": 64}
    )
    assert isinstance(items, list)


@pytest.mark.asyncio
async def test_rpc_client_retries_on_429_then_success(monkeypatch):
    plan = [
        FakeResponse(status=429),
        FakeResponse(json_data={"result": 123}),
    ]
    sess = FakeSession(plan=plan)
    rpc = RpcClient("http://endpoint", session=sess)
    out = await rpc.call("getSlot", [])
    assert out == 123


@pytest.mark.asyncio
async def test_rpc_client_retryable_http_warning_logging_failure_is_best_effort(
    monkeypatch,
):
    import helios.providers.rpc_client as mod

    monkeypatch.setattr(mod.asyncio, "sleep", AsyncMock(return_value=None))
    sess = FakeSession(
        plan=[
            FakeResponse(status=429),
            FakeResponse(json_data={"result": 123}),
        ]
    )
    rpc = RpcClient("http://endpoint", session=sess)
    rpc._logger = _BadWarningLogger()
    assert await rpc.call("getSlot", []) == 123


@pytest.mark.asyncio
async def test_rpc_client_retries_on_json_parse_then_success():
    plan = [
        FakeResponse(status=200, json_side_effect=JSONDecodeError("x", "", 0)),
        FakeResponse(json_data={"result": "ok"}),
    ]
    sess = FakeSession(plan=plan)
    rpc = RpcClient("http://endpoint", session=sess)
    out = await rpc.call("getVersion", [])
    assert out == "ok"


@pytest.mark.asyncio
async def test_rpc_client_json_parse_warning_logging_failure_is_best_effort(
    monkeypatch,
):
    import helios.providers.rpc_client as mod

    monkeypatch.setattr(mod.asyncio, "sleep", AsyncMock(return_value=None))
    sess = FakeSession(
        plan=[
            FakeResponse(status=200, json_side_effect=JSONDecodeError("x", "", 0)),
            FakeResponse(json_data={"result": "ok"}),
        ]
    )
    rpc = RpcClient("http://endpoint", session=sess)
    rpc._logger = _BadWarningLogger()
    assert await rpc.call("getVersion", []) == "ok"


@pytest.mark.asyncio
async def test_rpc_client_raises_on_rpc_error_payload():
    sess = FakeSession(
        plan=[FakeResponse(json_data={"error": {"code": -32000, "message": "bad"}})]
    )
    rpc = RpcClient("http://endpoint", session=sess)
    with pytest.raises(RpcResponseError) as exc_info:
        await rpc.call("getSomething", [])
    assert exc_info.value.retryable is False


@pytest.mark.asyncio
async def test_rpc_client_marks_retryable_rpc_error_payload():
    sess = FakeSession(
        plan=[
            FakeResponse(
                json_data={
                    "error": {"code": -32005, "message": "Node is behind, try again"}
                }
            ),
            FakeResponse(
                json_data={
                    "error": {"code": -32005, "message": "Node is behind, try again"}
                }
            ),
            FakeResponse(
                json_data={
                    "error": {"code": -32005, "message": "Node is behind, try again"}
                }
            ),
        ]
    )
    rpc = RpcClient("http://endpoint", session=sess)
    with pytest.raises(RpcResponseError) as exc_info:
        await rpc.call("getAccountInfo", [])

    assert exc_info.value.retryable is True
    assert exc_info.value.code == -32005


@pytest.mark.asyncio
async def test_rpc_client_retries_retryable_rpc_error_payload(monkeypatch):
    import helios.providers.rpc_client as mod

    monkeypatch.setattr(mod.asyncio, "sleep", AsyncMock(return_value=None))
    sess = FakeSession(
        plan=[
            FakeResponse(
                json_data={
                    "error": {"code": -32005, "message": "Node is behind, try again"}
                }
            ),
            FakeResponse(json_data={"result": {"ok": True}}),
        ]
    )
    rpc = RpcClient("http://endpoint", session=sess)

    assert await rpc.call("getAccountInfo", []) == {"ok": True}
    assert rpc.get_stats()["http_retries_total"] == 1


@pytest.mark.asyncio
async def test_rpc_client_non_retryable_http_error_propagates():
    # 400 should not be retried and bubble up
    sess = FakeSession(plan=[FakeResponse(status=400)])
    rpc = RpcClient("http://endpoint", session=sess)
    with pytest.raises(aiohttp.ClientResponseError):
        await rpc.call("getSomething", [])


@pytest.mark.asyncio
async def test_rpc_client_retries_on_timeout_then_fails():
    sess = FakeSession(raise_on_post=asyncio.TimeoutError())
    rpc = RpcClient("http://endpoint", session=sess)
    with pytest.raises(asyncio.TimeoutError):
        await rpc.call("getBlockTime", [1])


@pytest.mark.asyncio
async def test_rpc_client_network_warning_logging_failure_is_best_effort(monkeypatch):
    import helios.providers.rpc_client as mod

    monkeypatch.setattr(mod.asyncio, "sleep", AsyncMock(return_value=None))
    sess = FakeSession(
        plan=[asyncio.TimeoutError(), FakeResponse(json_data={"result": 99})]
    )
    rpc = RpcClient("http://endpoint", session=sess)
    rpc._logger = _BadWarningLogger()
    assert await rpc.call("getBlockTime", [1]) == 99


@pytest.mark.asyncio
async def test_rpc_client_observes_latency_when_metrics_present(monkeypatch):
    observed: list[tuple[str, float]] = []

    class _Hist:
        def labels(self, method: str):  # noqa: D401
            return SimpleNamespace(
                observe=lambda v: observed.append((method, float(v)))
            )

    # Monkeypatch metrics in module
    import helios.providers.rpc_client as mod

    mod.rpc_latency = _Hist()  # type: ignore
    mod.RPC_METHODS = {"getSlot"}

    sess = FakeSession(plan=[FakeResponse(json_data={"result": 1})])
    rpc = RpcClient("http://endpoint", session=sess)
    out = await rpc.call("getSlot", [])
    assert out == 1
    assert observed and observed[0][0] == "getSlot"


def test_rpc_client_extra_headers_are_included_in_requests() -> None:
    """Extra headers passed to the client constructor are merged into request headers."""
    sess = FakeSession(plan=[FakeResponse(json_data={"result": 1})])
    rpc = RpcClient("http://endpoint", session=sess, extra_headers={"X-Test": "1"})
    assert (
        rpc._headers["X-Test"] == "1"
    )  # intentional: verifies wiring into aiohttp headers


@pytest.mark.asyncio
async def test_rpc_client_json_decode_error_exhausts_retries_and_raises(monkeypatch):
    """JSON decode errors retry up to max attempts, then bubble the final decode error."""
    jde = JSONDecodeError("x", "", 0)
    plan = [
        FakeResponse(status=200, json_side_effect=jde),
        FakeResponse(status=200, json_side_effect=jde),
        FakeResponse(status=200, json_side_effect=jde),
    ]
    sess = FakeSession(plan=plan)
    rpc = RpcClient("http://endpoint", session=sess)

    import helios.providers.rpc_client as mod

    monkeypatch.setattr(mod.asyncio, "sleep", AsyncMock(return_value=None))
    with pytest.raises(JSONDecodeError):
        await rpc.call("getVersion", [])


@pytest.mark.asyncio
async def test_rpc_client_metrics_observe_errors_are_swallowed_on_rpc_error(
    monkeypatch,
):
    """Metric observation failures never mask the underlying RPC error."""
    import helios.providers.rpc_client as mod

    class _BadHist:
        def labels(self, method: str):  # noqa: D401, ARG002
            return SimpleNamespace(
                observe=lambda _v: (_ for _ in ()).throw(RuntimeError("metric fail"))
            )

    monkeypatch.setattr(mod, "rpc_latency", _BadHist())
    monkeypatch.setattr(mod, "RPC_METHODS", {"getSlot"})

    sess = FakeSession(
        plan=[FakeResponse(json_data={"error": {"code": -1, "message": "bad"}})]
    )
    rpc = RpcClient("http://endpoint", session=sess)
    with pytest.raises(RpcResponseError, match="RPC error for getSlot"):
        await rpc.call("getSlot", [])


@pytest.mark.asyncio
async def test_rpc_client_session_created_with_timeout(monkeypatch):
    """Auto-created ClientSession must carry a session-level timeout."""
    import helios.providers.rpc_client as mod

    captured_kwargs: list[dict] = []

    class _SpySession(FakeSession):
        def __init__(self, **kwargs):
            captured_kwargs.append(kwargs)
            super().__init__(plan=[FakeResponse(json_data={"result": 1})])

    monkeypatch.setattr(mod.aiohttp, "ClientSession", lambda **kw: _SpySession(**kw))

    rpc = RpcClient("http://endpoint", timeout=42.0)
    # Exercise the _rpc lazy-init path (no __aenter__)
    await rpc.call("getSlot", [])

    assert len(captured_kwargs) == 1
    to = captured_kwargs[0].get("timeout")
    assert isinstance(to, aiohttp.ClientTimeout)
    assert to.total == 42.0


@pytest.mark.asyncio
async def test_rpc_client_aenter_session_created_with_timeout(monkeypatch):
    """Session created via async-with also carries session-level timeout."""
    import helios.providers.rpc_client as mod

    captured_kwargs: list[dict] = []

    class _SpySession(FakeSession):
        def __init__(self, **kwargs):
            captured_kwargs.append(kwargs)
            super().__init__(plan=[FakeResponse(json_data={"result": 1})])

    monkeypatch.setattr(mod.aiohttp, "ClientSession", lambda **kw: _SpySession(**kw))

    rpc = RpcClient("http://endpoint", timeout=15.5)
    async with rpc:
        await rpc.call("getSlot", [])

    assert len(captured_kwargs) == 1
    to = captured_kwargs[0].get("timeout")
    assert isinstance(to, aiohttp.ClientTimeout)
    assert to.total == 15.5


@pytest.mark.asyncio
async def test_rpc_client_metrics_observe_errors_are_swallowed_on_success(monkeypatch):
    """Metric observation failures never mask a successful RPC response."""
    import helios.providers.rpc_client as mod

    class _BadHist:
        def labels(self, method: str):  # noqa: D401, ARG002
            return SimpleNamespace(
                observe=lambda _v: (_ for _ in ()).throw(RuntimeError("metric fail"))
            )

    monkeypatch.setattr(mod, "rpc_latency", _BadHist())
    monkeypatch.setattr(mod, "RPC_METHODS", {"getSlot"})

    sess = FakeSession(plan=[FakeResponse(json_data={"result": 123})])
    rpc = RpcClient("http://endpoint", session=sess)
    assert await rpc.call("getSlot", []) == 123
