import asyncio
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from helios.collectors.token_age_verifier import (
    TokenAgeVerifier,
    TokenAgeResult,
    TokenAge,
    _token_age_retry_key,
)
from helios.domain.pool_roles import PoolRoleResolutionError
from helios.constants import WSOL_MINT_ADDRESS

PIPELINE_STATE_KEY_MAX_LEN = 50


class _FakeDB:
    def __init__(self):
        self._cache = {}
        self._state = {}
        self._updates = []

    def get_cached_token_age(self, mint):
        return self._cache.get(mint)

    def update_token_first_mint(self, mint, epoch, sig):  # noqa: D401
        self._updates.append((mint, epoch, sig))

    def get_pipeline_state_value(self, key):  # noqa: D401
        return self._state.get(key)

    def set_pipeline_state_value(self, key, val):  # noqa: D401
        self._state[key] = val


class _FakeRPC:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    async def call(self, method, params):
        self.calls.append((method, params))
        if method == "getTransactionsForAddress":
            _, opts = params
            opts.get("paginationToken")
            page = self.pages.pop(0)
            return {"result": page}
        if method == "getBlockTime":
            return int(time.time())
        if method == "getSlot":
            return 10
        return None


class _Cfg(SimpleNamespace):
    TOKEN_AGE_MAX_CONCURRENT_REQUESTS: int = 4
    MAX_TOKEN_AGE_FETCH_PAGES: int = 2
    TOKEN_AGE_THRESHOLD_DAYS: int = 7
    TOKEN_AGE_EXPECTED_MINT_POSITION: int = 10
    TOKEN_AGE_SUSPICIOUS_MINT_POSITION: int = 2
    TOKEN_AGE_TTL_FRESH_SECONDS: int = 60
    TOKEN_AGE_TTL_FRESH_UNVERIFIED_SECONDS: int = 30
    TOKEN_AGE_TTL_UNKNOWN_SECONDS: int = 15
    TOKEN_AGE_USE_RESOLVED_RISK_MINT: bool = False
    QUOTE_TOKEN_ADDRESSES: tuple[str, ...] = (WSOL_MINT_ADDRESS,)


def _mint_to_tx(mint: str, with_block_time=True, slot=None):
    tx = {
        "transaction": {
            "message": {
                "instructions": [{"parsed": {"type": "mintTo", "info": {"mint": mint}}}]
            }
        },
        "meta": {},
    }
    if with_block_time:
        tx["blockTime"] = int(time.time())
    if slot is not None:
        tx["slot"] = slot
    return tx


@pytest.mark.asyncio
async def test_verify_age_fresh_and_ttl_schedule():
    mint = "MintX"
    # First page includes mintTo immediately
    pages = [{"data": [_mint_to_tx(mint)], "paginationToken": None}]
    rpc = _FakeRPC(pages)
    db = _FakeDB()
    cfg = _Cfg()
    v = TokenAgeVerifier(rpc, db, cfg)

    class Pool(SimpleNamespace):
        base_mint: str = mint
        open_time: datetime = datetime.now(timezone.utc)

    res = await v.verify_age_for_pool(Pool())
    assert res.classification in (TokenAge.FRESH, TokenAge.OLD)
    # Should update cache and schedule retry key
    assert any(u[0] == mint for u in db._updates)
    retry_key = _token_age_retry_key(mint)
    assert retry_key in db._state


@pytest.mark.asyncio
async def test_verify_age_suspicious_when_no_mint_found_but_activity():
    mint = "MintY"
    # Page with txs but no mintTo
    pages = [
        {
            "data": [
                {
                    "transaction": {"message": {"instructions": []}},
                    "meta": {},
                    "blockTime": int(time.time()),
                }
            ],
            "paginationToken": None,
        }
    ]
    rpc = _FakeRPC(pages)
    db = _FakeDB()
    cfg = _Cfg()
    v = TokenAgeVerifier(rpc, db, cfg)

    class Pool(SimpleNamespace):
        base_mint: str = mint

    res = await v.verify_age_for_pool(Pool())
    assert res.classification == TokenAge.SUSPICIOUS


@pytest.mark.asyncio
async def test_verify_age_fresh_unverified_on_cap_hit_recent_activity():
    mint = "MintZ"
    # Simulate 100 tx on first (and only) page with recent last_tx_time
    page = {
        "data": [
            {
                "transaction": {"message": {"instructions": []}},
                "meta": {},
                "blockTime": int(time.time()),
            }
            for _ in range(100)
        ],
        "paginationToken": None,
    }
    rpc = _FakeRPC([page])
    db = _FakeDB()
    cfg = _Cfg(MAX_TOKEN_AGE_FETCH_PAGES=1)
    v = TokenAgeVerifier(rpc, db, cfg)

    class Pool(SimpleNamespace):
        base_mint: str = mint

    res = await v.verify_age_for_pool(Pool())
    assert res.classification == TokenAge.FRESH_UNVERIFIED


@pytest.mark.asyncio
async def test_block_time_fallbacks_work_when_missing():
    mint = "MintB"
    # No blockTime in tx, but slot present → RPC getBlockTime path
    tx = _mint_to_tx(mint, with_block_time=False, slot=5)
    pages = [{"data": [tx], "paginationToken": None}]
    rpc = _FakeRPC(pages)
    db = _FakeDB()
    cfg = _Cfg()
    v = TokenAgeVerifier(rpc, db, cfg)

    class Pool(SimpleNamespace):
        base_mint: str = mint

    res = await v.verify_age_for_pool(Pool())
    assert res.first_mint_time is not None


@pytest.mark.asyncio
async def test_dedup_concurrent_calls_share_result():
    mint = "MintD"
    pages = [{"data": [_mint_to_tx(mint)], "paginationToken": None}]
    rpc = _FakeRPC(pages)
    db = _FakeDB()
    cfg = _Cfg()
    v = TokenAgeVerifier(rpc, db, cfg)

    class Pool(SimpleNamespace):
        base_mint: str = mint

    res1, res2 = await asyncio.gather(
        v.verify_age_for_pool(Pool()), v.verify_age_for_pool(Pool())
    )
    assert isinstance(res1, TokenAgeResult) and isinstance(res2, TokenAgeResult)


@pytest.mark.asyncio
async def test_verify_age_uses_resolved_main_token_when_flag_enabled():
    mint = "MintResolved"
    pages = [{"data": [_mint_to_tx(mint)], "paginationToken": None}]
    rpc = _FakeRPC(pages)
    db = _FakeDB()
    cfg = _Cfg(TOKEN_AGE_USE_RESOLVED_RISK_MINT=True)
    v = TokenAgeVerifier(rpc, db, cfg)

    class Pool(SimpleNamespace):
        base_mint: str = WSOL_MINT_ADDRESS
        quote_mint: str = mint

    res = await v.verify_age_for_pool(Pool())

    assert res.classification in (TokenAge.FRESH, TokenAge.OLD)
    assert any(update[0] == mint for update in db._updates)
    first_call = rpc.calls[0]
    assert first_call[0] == "getTransactionsForAddress"
    assert first_call[1][0] == mint


def test_token_age_retry_key_fits_pipeline_state_constraint():
    """Real Solana mints (32–44 base58 chars) must produce a key that fits in
    pipeline_state.key (varchar(50)). Regression for the production overflow
    that filled logs with `value too long for type character varying(50)` and
    silently disabled the retry-gate cache.
    """
    realistic_mints = [
        "So11111111111111111111111111111111111111112",  # WSOL, 43 chars
        "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC, 44 chars
        "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",  # USDT, 44 chars
        "A" * 44,  # worst-case base58 length
    ]
    for mint in realistic_mints:
        key = _token_age_retry_key(mint)
        assert len(key) <= PIPELINE_STATE_KEY_MAX_LEN, (
            f"Key {key!r} for mint {mint!r} exceeds pipeline_state.key cap "
            f"({len(key)} > {PIPELINE_STATE_KEY_MAX_LEN})"
        )


def test_token_age_retry_key_is_deterministic_and_distinct():
    """Same mint → same key; distinct mints → distinct keys."""
    mint_a = "So11111111111111111111111111111111111111112"
    mint_b = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"

    assert _token_age_retry_key(mint_a) == _token_age_retry_key(mint_a)
    assert _token_age_retry_key(mint_a) != _token_age_retry_key(mint_b)


def test_token_age_retry_key_uses_compact_namespace():
    """The compact namespace is part of the contract — operators reading
    pipeline_state should be able to filter retry-gate rows by prefix."""
    key = _token_age_retry_key("So11111111111111111111111111111111111111112")
    assert key.startswith("tar:"), f"Expected 'tar:' prefix, got {key!r}"


@pytest.mark.asyncio
async def test_schedule_retry_writes_key_within_pipeline_state_constraint():
    """End-to-end: a realistic mint flowing through verify_age_for_pool must
    not write a key longer than pipeline_state.key allows."""
    mint = "So11111111111111111111111111111111111111112"  # 43-char real mint
    pages = [{"data": [_mint_to_tx(mint)], "paginationToken": None}]
    rpc = _FakeRPC(pages)
    db = _FakeDB()
    cfg = _Cfg()
    v = TokenAgeVerifier(rpc, db, cfg)

    class Pool(SimpleNamespace):
        base_mint: str = mint
        open_time: datetime = datetime.now(timezone.utc)

    await v.verify_age_for_pool(Pool())

    assert db._state, "expected at least one pipeline_state write"
    for written_key in db._state:
        assert len(written_key) <= PIPELINE_STATE_KEY_MAX_LEN, (
            f"verifier wrote key {written_key!r} "
            f"({len(written_key)} chars) exceeding varchar(50)"
        )


@pytest.mark.asyncio
async def test_verify_age_resolved_mode_fails_closed_without_raw_pair():
    rpc = _FakeRPC([])
    db = _FakeDB()
    cfg = _Cfg(TOKEN_AGE_USE_RESOLVED_RISK_MINT=True)
    v = TokenAgeVerifier(rpc, db, cfg)

    class Pool(SimpleNamespace):
        base_mint: str = "MintWithoutPair"

    with pytest.raises(PoolRoleResolutionError):
        await v.verify_age_for_pool(Pool())
