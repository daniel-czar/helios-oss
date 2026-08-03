import asyncio
from unittest.mock import patch

import pytest

from helios.providers.rpc_client import RpcClient


class _Resp:
    def __init__(self, payload=None, status=200, raise_status=False):
        self._payload = payload or {"result": {"ok": True}}
        self._raise = raise_status
        self.status = status

    def raise_for_status(self):  # noqa: D401
        if self._raise:
            from aiohttp import ClientResponseError

            # Construct a basic error; request_info and history can be None for our purposes
            raise ClientResponseError(
                request_info=None, history=(), status=self.status, message="err"
            )
        return None

    async def json(self, content_type=None):  # noqa: D401
        return self._payload

    async def __aenter__(self):  # noqa: D401
        return self

    async def __aexit__(self, exc_type, exc, tb):  # noqa: D401
        return False


class _Sess:
    def __init__(self, resp_seq):
        self._seq = list(resp_seq)
        self.closed = False

    async def close(self):  # noqa: D401
        self.closed = True

    def post(self, endpoint, json=None, headers=None, timeout=None):  # noqa: D401
        if not self._seq:
            return _Resp()
        item = self._seq.pop(0)
        if isinstance(item, Exception):
            # Return a context manager that raises on __aenter__
            class _Bad:
                async def __aenter__(self_inner):
                    raise item

                async def __aexit__(self_inner, exc_type, exc, tb):
                    return False

            return _Bad()
        return item


@pytest.mark.asyncio
async def test_happy_path_and_wrappers(monkeypatch):
    # Single successful response
    # Sequence for three calls: getMultipleAccounts -> getProgramAccounts -> call
    sess = _Sess(
        [
            _Resp({"result": {"value": []}}),
            _Resp({"result": []}),
            _Resp({"result": 123}),
        ]
    )
    with patch("aiohttp.ClientSession", return_value=sess):
        async with RpcClient("https://rpc") as rpc:
            out = await rpc.get_multiple_accounts(["A"], commitment="finalized")
            assert "value" in out
            out2 = await rpc.get_program_accounts("P", filters=[])
            assert isinstance(out2, list)
            assert await rpc.call("getSlot", []) is not None
        # session closed by context manager
        assert sess.closed is True


@pytest.mark.asyncio
async def test_retries_and_errors(monkeypatch):
    # Sequence: timeout -> bad JSON -> RPC error result
    timeout_exc = asyncio.TimeoutError()
    bad_json = _Resp(payload=None)

    # Make json() raise JSONDecodeError by monkeypatching json method
    async def _bad_json(*args, **kwargs):
        from json import JSONDecodeError

        raise JSONDecodeError("bad", doc="{}", pos=0)

    bad_json.json = _bad_json  # type: ignore
    rpc_err = _Resp({"error": {"code": -1, "message": "oops"}})

    sess = _Sess([timeout_exc, bad_json, rpc_err])
    with patch("aiohttp.ClientSession", return_value=sess):
        rpc = RpcClient("https://rpc")
        with pytest.raises(RuntimeError):
            await rpc.get_multiple_accounts(
                ["A"]
            )  # escalates RPC error after retries consumed
