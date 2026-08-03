"""
Unit tests for `helios.security.mint_info_provider.MintInfoProvider`.

Focus:
- Fetch/parsing behavior across supported solana-py response formats
- Cache semantics (hit, miss, eviction, clear)
- Concurrency: lock prevents duplicate fetches
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest
from solders.pubkey import Pubkey

from helios.security.mint_info_provider import MintInfoProvider
from helios.trading.executor.rpc_pool import RpcClientPool


@dataclass
class _ParsedInfoObj:
    """Structured `parsed.info` object exposing __dict__."""

    freezeAuthority: Any
    mintAuthority: Any
    extensions: Any


@dataclass
class _ParsedObj:
    """Structured `data.parsed` object exposing __dict__."""

    info: Any
    type: str


@dataclass
class _DummyData:
    parsed: Any


@dataclass
class _DummyValue:
    owner: Any
    data: Any


@dataclass
class _DummyResponseObj:
    value: Any


@pytest.fixture
def rpc_client() -> AsyncMock:
    """Mock AsyncClient."""
    client = AsyncMock()
    client.get_account_info_json_parsed = AsyncMock()
    return client


@pytest.fixture
def provider(rpc_client: AsyncMock) -> MintInfoProvider:
    """Provider with small cache size to exercise eviction."""
    return MintInfoProvider(rpc_client, max_size=2)


class TestGetMintInfo:
    def test_get_mint_info_returns_none_when_uncached(
        self, provider: MintInfoProvider
    ) -> None:
        """Cache-only lookup returns None if key missing."""
        assert provider.get_mint_info("unknown") is None


class TestEnsureMintInfoCaching:
    @pytest.mark.asyncio
    async def test_ensure_mint_info_cache_hit_skips_rpc(
        self, provider: MintInfoProvider, rpc_client: AsyncMock
    ) -> None:
        """Returns cached value without calling RPC."""
        provider._cache["mint"] = {"owner": "o", "parsed": {"info": {}}}  # type: ignore[attr-defined]
        result = await provider.ensure_mint_info("mint")
        assert result == {"owner": "o", "parsed": {"info": {}}}
        rpc_client.get_account_info_json_parsed.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_ensure_mint_info_fetches_and_caches_on_miss(
        self, provider: MintInfoProvider
    ) -> None:
        """Fetches mint info on cache miss and stores it."""
        provider._fetch_mint_info = AsyncMock(  # type: ignore[method-assign]
            return_value={"owner": "o", "parsed": {"info": {"freezeAuthority": None}}}
        )
        first = await provider.ensure_mint_info("mint")
        second = await provider.ensure_mint_info("mint")
        assert first == second
        provider._fetch_mint_info.assert_awaited_once_with("mint")  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_ensure_mint_info_does_not_cache_none(
        self, provider: MintInfoProvider
    ) -> None:
        """Does not cache missing mint accounts (None)."""
        provider._fetch_mint_info = AsyncMock(return_value=None)  # type: ignore[method-assign]
        assert await provider.ensure_mint_info("mint") is None
        assert provider.get_mint_info("mint") is None

    @pytest.mark.asyncio
    async def test_ensure_mint_info_swallow_fetch_exceptions(
        self, provider: MintInfoProvider
    ) -> None:
        """Returns None if _fetch_mint_info raises."""
        provider._fetch_mint_info = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
        assert await provider.ensure_mint_info("mint") is None
        assert provider.get_mint_info("mint") is None

    @pytest.mark.asyncio
    async def test_ensure_mint_info_logger_failure_still_returns_none(
        self, provider: MintInfoProvider
    ) -> None:
        """Broken warning logging must not replace the fetch-failure None contract."""
        provider._fetch_mint_info = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
        broken_logger = MagicMock()
        broken_logger.warning.side_effect = RuntimeError("log fail")

        with patch("helios.security.mint_info_provider.logger", broken_logger):
            assert await provider.ensure_mint_info("mint") is None

        assert provider.get_mint_info("mint") is None

    @pytest.mark.asyncio
    async def test_concurrent_ensure_mint_info_only_fetches_once(
        self, provider: MintInfoProvider
    ) -> None:
        """Lock ensures two concurrent requests for same mint do not double-fetch."""
        started = asyncio.Event()
        release = asyncio.Event()

        async def _fetch(mint: str) -> dict[str, Any]:
            started.set()
            await release.wait()
            return {"owner": "o", "parsed": {"info": {}}}

        provider._fetch_mint_info = AsyncMock(side_effect=_fetch)  # type: ignore[method-assign]

        task1 = asyncio.create_task(provider.ensure_mint_info("mint"))
        await started.wait()
        task2 = asyncio.create_task(provider.ensure_mint_info("mint"))
        release.set()
        result1, result2 = await asyncio.gather(task1, task2)

        assert result1 == result2 == {"owner": "o", "parsed": {"info": {}}}
        provider._fetch_mint_info.assert_awaited_once_with("mint")  # type: ignore[attr-defined]


class TestCacheEvictionAndClear:
    def test_update_cache_evicts_oldest_when_full(
        self, provider: MintInfoProvider
    ) -> None:
        """Evicts oldest inserted key when cache exceeds max_size."""
        provider._max_size = 2  # ensure test condition
        provider._update_cache("a", {"owner": "o", "parsed": {}})  # type: ignore[attr-defined]
        provider._update_cache("b", {"owner": "o", "parsed": {}})  # type: ignore[attr-defined]
        provider._update_cache("c", {"owner": "o", "parsed": {}})  # type: ignore[attr-defined]

        assert provider.get_mint_info("a") is None
        assert provider.get_mint_info("b") is not None
        assert provider.get_mint_info("c") is not None

    def test_clear_cache_removes_all_entries(self, provider: MintInfoProvider) -> None:
        """Clears all cached mint info."""
        provider._update_cache("a", {"owner": "o", "parsed": {}})  # type: ignore[attr-defined]
        provider.clear_cache()
        assert provider.get_mint_info("a") is None


class TestFetchMintInfoParsing:
    @pytest.mark.asyncio
    async def test_fetch_mint_info_handles_object_response_format(
        self, rpc_client: AsyncMock
    ) -> None:
        """Supports response objects with `.value` and structured nested parsed objects."""
        parsed = _ParsedObj(
            info=_ParsedInfoObj(freezeAuthority=None, mintAuthority="X", extensions=[]),
            type="mint",
        )
        value = _DummyValue(owner=Pubkey.default(), data=_DummyData(parsed=parsed))
        rpc_client.get_account_info_json_parsed.return_value = _DummyResponseObj(
            value=value
        )

        provider = MintInfoProvider(rpc_client, max_size=1)
        mint = str(Pubkey.default())

        info = await provider._fetch_mint_info(mint)  # type: ignore[attr-defined]

        assert info is not None
        assert info["owner"] == str(Pubkey.default())
        assert info["parsed"]["type"] == "mint"
        assert info["parsed"]["info"]["mintAuthority"] == "X"

    @pytest.mark.asyncio
    async def test_fetch_mint_info_handles_dict_response_format(
        self, rpc_client: AsyncMock
    ) -> None:
        """Supports dict response format returned by some solana-py versions."""
        rpc_client.get_account_info_json_parsed.return_value = {
            "value": {
                "owner": str(Pubkey.default()),
                "data": {"parsed": {"info": {"freezeAuthority": "F"}, "type": "mint"}},
            }
        }
        provider = MintInfoProvider(rpc_client, max_size=1)
        mint = str(Pubkey.default())

        info = await provider._fetch_mint_info(mint)  # type: ignore[attr-defined]

        assert info == {
            "owner": str(Pubkey.default()),
            "parsed": {"info": {"freezeAuthority": "F"}, "type": "mint"},
        }

    @pytest.mark.asyncio
    async def test_fetch_mint_info_uses_rpc_pool_failover_when_available(
        self, rpc_client: AsyncMock
    ) -> None:
        """Pool-backed mint reads should use the shared RPC failover helper."""
        first_client = AsyncMock()
        first_client.get_account_info_json_parsed.return_value = {"value": None}
        second_client = AsyncMock()
        second_client.get_account_info_json_parsed.return_value = {
            "value": {
                "owner": str(Pubkey.default()),
                "data": {
                    "parsed": {
                        "info": {"freezeAuthority": None},
                        "type": "mint",
                    }
                },
            }
        }

        async def _read_with_failover(reader, *, operation_name):
            assert operation_name.startswith("security mint info fetch for ")
            try:
                await reader(first_client)
            except Exception:
                return await reader(second_client)
            raise AssertionError("expected first endpoint to be rejected")

        rpc_pool = create_autospec(RpcClientPool, instance=True)
        rpc_pool.read_with_failover = AsyncMock(side_effect=_read_with_failover)
        provider = MintInfoProvider(rpc_pool, max_size=1)

        info = await provider._fetch_mint_info(str(Pubkey.default()))  # type: ignore[attr-defined]

        assert info is not None
        rpc_pool.read_with_failover.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_fetch_mint_info_returns_none_when_value_missing(
        self, rpc_client: AsyncMock
    ) -> None:
        """Returns None when RPC reports missing account value."""
        rpc_client.get_account_info_json_parsed.return_value = _DummyResponseObj(
            value=None
        )
        provider = MintInfoProvider(rpc_client, max_size=1)
        mint = str(Pubkey.default())

        info = await provider._fetch_mint_info(mint)  # type: ignore[attr-defined]

        assert info is None

    @pytest.mark.asyncio
    async def test_fetch_mint_info_missing_value_logger_failure_still_returns_none(
        self, rpc_client: AsyncMock
    ) -> None:
        """Broken warning logging must not replace the missing-account None contract."""
        rpc_client.get_account_info_json_parsed.return_value = _DummyResponseObj(
            value=None
        )
        provider = MintInfoProvider(rpc_client, max_size=1)
        broken_logger = MagicMock()
        broken_logger.warning.side_effect = RuntimeError("log fail")
        mint = str(Pubkey.default())

        with patch("helios.security.mint_info_provider.logger", broken_logger):
            info = await provider._fetch_mint_info(mint)  # type: ignore[attr-defined]

        assert info is None

    @pytest.mark.asyncio
    async def test_fetch_mint_info_normalizes_non_dict_parsed_to_empty_dict(
        self, rpc_client: AsyncMock
    ) -> None:
        """If parsed cannot be interpreted as dict/object, it becomes {}."""
        value = _DummyValue(
            owner=str(Pubkey.default()), data=_DummyData(parsed="not-a-dict")
        )
        rpc_client.get_account_info_json_parsed.return_value = _DummyResponseObj(
            value=value
        )
        provider = MintInfoProvider(rpc_client, max_size=1)
        mint = str(Pubkey.default())

        info = await provider._fetch_mint_info(mint)  # type: ignore[attr-defined]

        assert info == {"owner": str(Pubkey.default()), "parsed": {}}

    @pytest.mark.asyncio
    async def test_fetch_mint_info_returns_none_for_unknown_response_type(
        self, rpc_client: AsyncMock
    ) -> None:
        """Returns None if RPC returns an unsupported response shape."""
        rpc_client.get_account_info_json_parsed.return_value = object()
        provider = MintInfoProvider(rpc_client, max_size=1)
        mint = str(Pubkey.default())

        info = await provider._fetch_mint_info(mint)  # type: ignore[attr-defined]

        assert info is None

    @pytest.mark.asyncio
    async def test_fetch_mint_info_returns_none_on_rpc_exception(
        self, rpc_client: AsyncMock
    ) -> None:
        """Returns None if the RPC call raises (e.g., transport error)."""
        rpc_client.get_account_info_json_parsed.side_effect = RuntimeError("rpc down")
        provider = MintInfoProvider(rpc_client, max_size=1)
        mint = str(Pubkey.default())

        info = await provider._fetch_mint_info(mint)  # type: ignore[attr-defined]

        assert info is None

    @pytest.mark.asyncio
    async def test_fetch_mint_info_error_logger_failure_still_returns_none(
        self, rpc_client: AsyncMock
    ) -> None:
        """Broken error logging must not replace the RPC-error None contract."""
        rpc_client.get_account_info_json_parsed.side_effect = RuntimeError("rpc down")
        provider = MintInfoProvider(rpc_client, max_size=1)
        broken_logger = MagicMock()
        broken_logger.error.side_effect = RuntimeError("log fail")
        mint = str(Pubkey.default())

        with patch("helios.security.mint_info_provider.logger", broken_logger):
            info = await provider._fetch_mint_info(mint)  # type: ignore[attr-defined]

        assert info is None


class TestInternalHelpers:
    def test_convert_to_dict_converts_nested_dicts_and_lists(
        self, provider: MintInfoProvider
    ) -> None:
        """Recursively converts dict/list values that contain structured objects."""
        converted = provider._convert_to_dict(  # type: ignore[attr-defined]
            {
                "info": _ParsedInfoObj(
                    freezeAuthority=None, mintAuthority="X", extensions=[{"k": "v"}]
                ),
                "nested": [
                    {"a": _ParsedObj(info=_ParsedInfoObj(None, None, []), type="mint")}
                ],
            }
        )

        assert converted["info"]["mintAuthority"] == "X"
        assert converted["info"]["extensions"][0]["k"] == "v"
        assert converted["nested"][0]["a"]["type"] == "mint"

    def test_update_cache_does_not_crash_on_empty_eviction(
        self, provider: MintInfoProvider
    ) -> None:
        """Defensive: if max size is misconfigured, eviction doesn't crash."""
        provider._max_size = 0  # type: ignore[attr-defined]
        provider._cache.clear()  # type: ignore[attr-defined]

        provider._update_cache("mint", {"owner": "o", "parsed": {}})  # type: ignore[attr-defined]

        assert provider.get_mint_info("mint") == {"owner": "o", "parsed": {}}
