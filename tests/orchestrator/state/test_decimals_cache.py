"""Unit tests for orchestrator `DecimalsCache` behavior."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

import helios.orchestrator.state.decimals_cache as decimals_cache_mod
from helios.orchestrator.state.decimals_cache import DecimalsCache
from helios.providers.rpc_client import RpcClient


def _make_json_parsed_account(
    *,
    owner: str = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
    decimals: int = 6,
    supply: str = "0",
    parsed_overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    parsed: Dict[str, Any] = {"info": {"decimals": decimals, "supply": supply}}
    if parsed_overrides:
        parsed.update(parsed_overrides)
    return {"owner": owner, "data": {"parsed": parsed}}


@pytest.fixture
def rpc_client_autospec() -> Any:
    """RpcClient autospec with async get_multiple_accounts."""
    rpc = create_autospec(RpcClient, instance=True, spec_set=True)
    rpc.get_multiple_accounts = AsyncMock(return_value={"value": []})
    return rpc


class TestDecimalsCacheGetKnownDecimals:
    """Cached lookups without RPC."""

    def test_get_known_decimals_returns_cached_only(
        self, rpc_client_autospec: Any
    ) -> None:
        """Only mints present in cache are returned, as ints."""
        cache = DecimalsCache(rpc_client_autospec, max_size=10)
        cache._cache["mint_a"] = 6

        out = cache.get_known_decimals(["mint_a", "mint_b"])
        assert out == {"mint_a": 6}


class TestDecimalsCacheGet:
    """Single-mint access with RPC fallback."""

    @pytest.mark.asyncio
    async def test_get_returns_cached_without_rpc(
        self, rpc_client_autospec: Any
    ) -> None:
        """Cache hits do not call RPC."""
        cache = DecimalsCache(rpc_client_autospec, max_size=10)
        cache._cache["mint_a"] = 6

        assert await cache.get("mint_a") == 6
        rpc_client_autospec.get_multiple_accounts.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_get_fetches_and_returns_decimals(
        self, rpc_client_autospec: Any
    ) -> None:
        """Cache misses call RPC and return parsed decimals on success."""
        rpc_client_autospec.get_multiple_accounts = AsyncMock(
            return_value={
                "value": [_make_json_parsed_account(decimals=9, supply="123")]
            }
        )
        cache = DecimalsCache(rpc_client_autospec, max_size=10)

        assert await cache.get("mint_a") == 9
        assert cache.get_supply("mint_a") == "123"
        assert cache.get_mint_info("mint_a") is not None

    @pytest.mark.asyncio
    async def test_get_returns_none_when_fill_missing_raises(
        self, rpc_client_autospec: Any
    ) -> None:
        """Failures during resolution return None (safe optional contract)."""
        cache = DecimalsCache(rpc_client_autospec, max_size=10)
        cache.fill_missing = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
        assert await cache.get("mint_a") is None

    @pytest.mark.asyncio
    async def test_get_returns_none_when_fill_missing_returns_no_entry(
        self, rpc_client_autospec: Any
    ) -> None:
        """Missing key from fill_missing results returns None."""
        cache = DecimalsCache(rpc_client_autospec, max_size=10)
        cache.fill_missing = AsyncMock(return_value={})  # type: ignore[method-assign]
        assert await cache.get("mint_a") is None


class TestDecimalsCacheFillMissing:
    """Batch resolution and caching behavior."""

    @pytest.mark.asyncio
    async def test_fill_missing_empty_input_returns_empty_mapping(
        self, rpc_client_autospec: Any
    ) -> None:
        """Empty calls are a no-op."""
        cache = DecimalsCache(rpc_client_autospec, max_size=10)
        assert await cache.fill_missing([]) == {}
        rpc_client_autospec.get_multiple_accounts.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_fill_missing_deduplicates_and_preserves_order(
        self, rpc_client_autospec: Any
    ) -> None:
        """Duplicates are removed while preserving first-seen order."""

        async def _resp(pubkeys: list[str], **kwargs: Any) -> Dict[str, Any]:
            assert pubkeys == ["mint_a", "mint_b"]
            return {
                "value": [
                    _make_json_parsed_account(decimals=6),
                    _make_json_parsed_account(decimals=9),
                ]
            }

        rpc_client_autospec.get_multiple_accounts = AsyncMock(side_effect=_resp)
        cache = DecimalsCache(rpc_client_autospec, max_size=10)

        out = await cache.fill_missing(["mint_a", "mint_a", "mint_b"])
        assert out == {"mint_a": 6, "mint_b": 9}
        rpc_client_autospec.get_multiple_accounts.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_fill_missing_unknown_accounts_return_zero(
        self, rpc_client_autospec: Any
    ) -> None:
        """Unknown accounts are represented as 0 in the fill_missing mapping."""
        rpc_client_autospec.get_multiple_accounts = AsyncMock(
            return_value={"value": [None]}
        )
        cache = DecimalsCache(rpc_client_autospec, max_size=10)

        assert await cache.fill_missing(["mint_a"]) == {"mint_a": 0}

    @pytest.mark.asyncio
    async def test_fill_missing_concurrent_calls_only_fetch_once(
        self, rpc_client_autospec: Any
    ) -> None:
        """The internal lock prevents duplicated RPC fetches for the same missing mint."""

        async def _resp(pubkeys: list[str], **kwargs: Any) -> Dict[str, Any]:
            await asyncio.sleep(0.01)
            return {"value": [_make_json_parsed_account(decimals=6) for _ in pubkeys]}

        rpc_client_autospec.get_multiple_accounts = AsyncMock(side_effect=_resp)
        cache = DecimalsCache(rpc_client_autospec, max_size=10)

        await asyncio.gather(
            cache.fill_missing(["mint_a"]), cache.fill_missing(["mint_a"])
        )
        assert rpc_client_autospec.get_multiple_accounts.await_count == 1

    @pytest.mark.asyncio
    async def test_fill_missing_chunks_large_batches(
        self, rpc_client_autospec: Any
    ) -> None:
        """Requests exceeding the batch size are chunked into multiple RPC calls."""

        async def _resp(pubkeys: list[str], **kwargs: Any) -> Dict[str, Any]:
            return {"value": [_make_json_parsed_account(decimals=6) for _ in pubkeys]}

        rpc_client_autospec.get_multiple_accounts = AsyncMock(side_effect=_resp)
        cache = DecimalsCache(rpc_client_autospec, max_size=1000)

        mints = [f"mint_{i}" for i in range(101)]
        out = await cache.fill_missing(mints)
        assert len(out) == 101
        assert set(out.values()) == {6}
        assert rpc_client_autospec.get_multiple_accounts.await_count == 2

    @pytest.mark.asyncio
    async def test_fill_missing_rpc_error_does_not_poison_cache(
        self, rpc_client_autospec: Any
    ) -> None:
        """RPC failures do not insert entries so future calls can retry."""
        rpc_client_autospec.get_multiple_accounts = AsyncMock(
            side_effect=RuntimeError("rpc down")
        )
        cache = DecimalsCache(rpc_client_autospec, max_size=10)

        out = await cache.fill_missing(["mint_a"])
        assert out == {"mint_a": 0}
        assert "mint_a" not in cache._cache

    @pytest.mark.asyncio
    async def test_fill_missing_non_list_value_is_treated_as_empty(
        self, rpc_client_autospec: Any
    ) -> None:
        """Non-list RPC 'value' fields are treated as empty results."""
        rpc_client_autospec.get_multiple_accounts = AsyncMock(
            return_value={"value": "not-a-list"}
        )
        cache = DecimalsCache(rpc_client_autospec, max_size=10)

        assert await cache.fill_missing(["mint_a"]) == {"mint_a": 0}

    @pytest.mark.asyncio
    async def test_fill_missing_bad_account_shape_is_swallowed(
        self, rpc_client_autospec: Any
    ) -> None:
        """Account parse errors are swallowed and do not populate mint_info."""
        rpc_client_autospec.get_multiple_accounts = AsyncMock(
            return_value={"value": [{"owner": "x", "data": None}]}
        )
        cache = DecimalsCache(rpc_client_autospec, max_size=10)

        out = await cache.fill_missing(["mint_a"])
        assert out == {"mint_a": 0}
        assert cache.get_mint_info("mint_a") is None

    @pytest.mark.asyncio
    async def test_fetch_batch_logger_warning_errors_are_swallowed(
        self, rpc_client_autospec: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Logging failures in the RPC error path should be swallowed."""
        rpc_client_autospec.get_multiple_accounts = AsyncMock(
            side_effect=RuntimeError("rpc down")
        )
        monkeypatch.setattr(
            decimals_cache_mod.logger,
            "warning",
            MagicMock(side_effect=RuntimeError("log fail")),
        )
        cache = DecimalsCache(rpc_client_autospec, max_size=10)

        assert await cache.fill_missing(["mint_a"]) == {"mint_a": 0}


class TestDecimalsCacheMintInfoAndSupply:
    """Mint info caching used by security checks."""

    @pytest.mark.asyncio
    async def test_supply_and_mint_info_cached_after_fetch(
        self, rpc_client_autospec: Any
    ) -> None:
        """Successful fetches store supply and parsed mint info."""
        rpc_client_autospec.get_multiple_accounts = AsyncMock(
            return_value={
                "value": [_make_json_parsed_account(decimals=6, supply="456")]
            }
        )
        cache = DecimalsCache(rpc_client_autospec, max_size=10)

        await cache.fill_missing(["mint_a"])
        assert cache.get_supply("mint_a") == "456"
        mint_info = cache.get_mint_info("mint_a")
        assert mint_info is not None
        assert mint_info["owner"]
        assert isinstance(mint_info.get("parsed"), dict)

    @pytest.mark.asyncio
    async def test_ensure_mint_info_returns_cached_without_rpc(
        self, rpc_client_autospec: Any
    ) -> None:
        """ensure_mint_info returns cached mint info without additional RPC calls."""
        cache = DecimalsCache(rpc_client_autospec, max_size=10)
        cache._mint_info_cache["mint_a"] = {"owner": "x", "parsed": {}}

        assert await cache.ensure_mint_info("mint_a") == {"owner": "x", "parsed": {}}
        rpc_client_autospec.get_multiple_accounts.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_ensure_mint_info_fetches_when_missing(
        self, rpc_client_autospec: Any
    ) -> None:
        """ensure_mint_info triggers fill_missing and returns mint info when fetched."""
        rpc_client_autospec.get_multiple_accounts = AsyncMock(
            return_value={"value": [_make_json_parsed_account(decimals=6, supply="1")]}
        )
        cache = DecimalsCache(rpc_client_autospec, max_size=10)

        out = await cache.ensure_mint_info("mint_a")
        assert out is not None
        assert out["owner"]
        rpc_client_autospec.get_multiple_accounts.assert_awaited()


class TestDecimalsCacheEviction:
    """FIFO eviction behavior for bounded caches."""

    def test_update_cache_evicts_oldest_inserted(
        self, rpc_client_autospec: Any
    ) -> None:
        """Insertion-order eviction removes the oldest entry when full."""
        cache = DecimalsCache(rpc_client_autospec, max_size=2)
        cache._update_cache("a", 6)
        cache._update_cache("b", 9)
        cache._update_cache("c", 6)
        assert "a" not in cache._cache
        assert set(cache._cache.keys()) == {"b", "c"}

    def test_update_supply_cache_evicts_oldest_inserted(
        self, rpc_client_autospec: Any
    ) -> None:
        """Supply cache uses the same insertion-order eviction policy."""
        cache = DecimalsCache(rpc_client_autospec, max_size=2)
        cache._update_supply_cache("a", "1")
        cache._update_supply_cache("b", "2")
        cache._update_supply_cache("c", "3")
        assert "a" not in cache._supply_cache
        assert set(cache._supply_cache.keys()) == {"b", "c"}

    def test_update_mint_info_cache_evicts_oldest_inserted(
        self, rpc_client_autospec: Any
    ) -> None:
        """Mint info cache uses the same insertion-order eviction policy."""
        cache = DecimalsCache(rpc_client_autospec, max_size=2)
        cache._update_mint_info_cache("a", {"owner": "x", "parsed": {}})
        cache._update_mint_info_cache("b", {"owner": "y", "parsed": {}})
        cache._update_mint_info_cache("c", {"owner": "z", "parsed": {}})
        assert "a" not in cache._mint_info_cache
        assert set(cache._mint_info_cache.keys()) == {"b", "c"}
