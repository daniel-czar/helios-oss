import base64
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from helios.collectors.pool_snapshotter import PoolSnapshotter, PoolContext
import helios.collectors.pool_snapshotter as mod


def _b64(len_bytes: int, amount_at_64: int) -> str:
    buf = bytearray(max(165, len_bytes))
    buf[64:72] = int(amount_at_64).to_bytes(8, "little")
    return base64.b64encode(bytes(buf)).decode()


@pytest.mark.asyncio
async def test_tick_with_prefetched_success_and_price_volume():
    rpc = SimpleNamespace()
    price_mod = SimpleNamespace(
        compute=lambda kind, reserves, decimals: (Decimal("2"), Decimal("4"))
    )
    vol_mod = SimpleNamespace(from_swaps=lambda swaps, quote_mint: Decimal("0"))
    snap = PoolSnapshotter(rpc, price_mod, vol_mod)

    prefetched = {
        "context": {"slot": 200},
        "value": [
            {"data": ["", "base64"]},
            {
                "owner": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                "data": [_b64(200, 1000), "base64"],
            },
            {
                "owner": "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
                "data": [_b64(200, 2000), "base64"],
            },
        ],
    }

    ctx = PoolContext(
        pool_id="poolP",
        kind="AMM",
        pool_state="state",
        base_vault="base",
        quote_vault="quote",
        base_mint="bm",
        quote_mint="qm",
        base_decimals=3,
        quote_decimals=3,
    )

    row = await snap.tick_with_prefetched(
        ctx, [], current_slot=150, prefetched=prefetched
    )
    assert row["slot"] == 200 and row["price"] == Decimal("2")


@pytest.mark.asyncio
async def test_tick_with_prefetched_diagnostics_on_failure():
    rpc = SimpleNamespace(
        call=AsyncMock(
            return_value={"value": {"data": {"parsed": {"type": "account"}}}}
        )
    )
    price_mod = SimpleNamespace(
        compute=lambda kind, reserves, decimals: (Decimal("1"), Decimal("0"))
    )
    vol_mod = SimpleNamespace(from_swaps=lambda swaps, quote_mint: Decimal("0"))
    snap = PoolSnapshotter(
        rpc,
        price_mod,
        vol_mod,
        config=SimpleNamespace(DIAGNOSE_VAULT_CLASSIFICATION=True),
    )
    # invalid (owner missing and short length) to trigger diagnostics
    prefetched = {
        "context": {"slot": 0},
        "value": [
            {"data": ["", "base64"]},
            {"data": [base64.b64encode(b"short").decode(), "base64"]},
            {"data": [base64.b64encode(b"short").decode(), "base64"]},
        ],
    }
    ctx = PoolContext(
        pool_id="p",
        kind="AMM",
        pool_state="s",
        base_vault="bv",
        quote_vault="qv",
        base_mint="bm",
        quote_mint="qm",
        base_decimals=9,
        quote_decimals=9,
    )
    with pytest.raises(ValueError):
        await snap.tick_with_prefetched(ctx, [], current_slot=0, prefetched=prefetched)
    assert rpc.call.await_count == 2


@pytest.mark.asyncio
async def test_tick_invalid_response_and_missing_accounts_raise():
    rpc = SimpleNamespace(get_multiple_accounts=AsyncMock(return_value={}))
    price_mod = SimpleNamespace(compute=lambda *a, **k: (Decimal("1"), Decimal("0")))
    vol_mod = SimpleNamespace(from_swaps=lambda *a, **k: Decimal("0"))
    snap = PoolSnapshotter(rpc, price_mod, vol_mod)
    ctx = PoolContext("p", "AMM", "state", "bv", "qv", "bm", "qm", 9, 9)
    with pytest.raises(ValueError):
        await snap.tick(ctx, [])
    # Missing account values
    rpc.get_multiple_accounts = AsyncMock(
        return_value={"context": {"slot": 0}, "value": [{"data": ["", "base64"]}]}
    )
    with pytest.raises(ValueError):
        await snap.tick(ctx, [])


@pytest.mark.asyncio
async def test_tick_owners_get_exception_and_len_decode_exception():
    # Base info is not a dict → owners_ok except path; then length decode except path; raises
    rpc = SimpleNamespace(
        get_multiple_accounts=AsyncMock(
            return_value={
                "context": {"slot": 1},
                "value": [
                    {"data": ["", "base64"]},
                    123,  # invalid base_info (no .get)
                    456,  # invalid quote_info
                ],
            }
        )
    )
    price_mod = SimpleNamespace(compute=lambda *a, **k: (Decimal("1"), Decimal("0")))
    vol_mod = SimpleNamespace(from_swaps=lambda *a, **k: Decimal("0"))
    snap = PoolSnapshotter(rpc, price_mod, vol_mod)
    ctx = PoolContext("p", "AMM", "state", "bv", "qv", "bm", "qm", 9, 9)
    with pytest.raises(ValueError):
        await snap.tick(ctx, [])


@pytest.mark.asyncio
async def test_tick_with_prefetched_owners_and_len_decode_exceptions():
    # owners .get causes exception, and base64 decode exception paths
    prefetched_bad_owner = {
        "context": {"slot": 0},
        "value": [{"data": ["", "base64"]}, 1, {"data": ["AA==", "base64"]}],
    }
    rpc = SimpleNamespace()
    price_mod = SimpleNamespace(compute=lambda *a, **k: (Decimal("1"), Decimal("0")))
    vol_mod = SimpleNamespace(from_swaps=lambda *a, **k: Decimal("0"))
    snap = PoolSnapshotter(rpc, price_mod, vol_mod)
    ctx = PoolContext("p", "AMM", "state", "bv", "qv", "bm", "qm", 9, 9)
    with pytest.raises(ValueError):
        await snap.tick_with_prefetched(
            ctx, [], current_slot=None, prefetched=prefetched_bad_owner
        )
    # length decode exception: data not list
    prefetched_bad_len = {
        "context": {"slot": 0},
        "value": [
            {"data": ["", "base64"]},
            {"owner": "TokenkegQfe...", "data": "X"},
            {"owner": "TokenzQdB...", "data": "Y"},
        ],
    }
    with pytest.raises(ValueError):
        await snap.tick_with_prefetched(
            ctx, [], current_slot=None, prefetched=prefetched_bad_len
        )


@pytest.mark.asyncio
async def test_tick_clmm_sqrt_success_and_parse_failure(monkeypatch):
    rpc = SimpleNamespace(
        get_multiple_accounts=AsyncMock(
            return_value={
                "context": {"slot": 4},
                "value": [
                    {"data": ["clmm_state", "base64"]},
                    {
                        "owner": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                        "data": [_b64(200, 1000), "base64"],
                    },
                    {
                        "owner": "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
                        "data": [_b64(200, 2000), "base64"],
                    },
                ],
            }
        )
    )
    price_mod = SimpleNamespace(
        compute=lambda kind, reserves, decimals: (Decimal("1"), Decimal("0"))
    )
    vol_mod = SimpleNamespace(from_swaps=lambda *a, **k: Decimal("0"))
    snap = PoolSnapshotter(rpc, price_mod, vol_mod)
    # Successful parse adds sqrt_price_x64 but we don't assert value specifically
    monkeypatch.setattr(
        mod,
        "parse_clmm_pool_state_b64",
        lambda pool, b64: SimpleNamespace(sqrt_price_x64=123),
    )
    ctx = PoolContext("p", "CLMM", "state", "bv", "qv", "bm", "qm", 6, 6)
    row = await snap.tick(ctx, [])
    assert row["slot"] == 4
    # Now force parse failure; method should still return
    monkeypatch.setattr(
        mod,
        "parse_clmm_pool_state_b64",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("fail")),
    )
    row2 = await snap.tick(ctx, [])
    assert row2["slot"] == 4


@pytest.mark.asyncio
async def test_tick_clmm_uses_context_state_decoder_before_default(monkeypatch):
    rpc = SimpleNamespace(
        get_multiple_accounts=AsyncMock(
            return_value={
                "context": {"slot": 5},
                "value": [
                    {"data": ["orca_state", "base64"]},
                    {
                        "owner": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                        "data": [_b64(200, 1000), "base64"],
                    },
                    {
                        "owner": "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
                        "data": [_b64(200, 2000), "base64"],
                    },
                ],
            }
        )
    )
    price_mod = SimpleNamespace(
        compute=lambda kind, reserves, decimals: (
            Decimal(int(reserves.get("sqrt_price_x64", 0))),
            Decimal("0"),
        )
    )
    vol_mod = SimpleNamespace(from_swaps=lambda *a, **k: Decimal("0"))
    snap = PoolSnapshotter(rpc, price_mod, vol_mod)
    monkeypatch.setattr(
        mod,
        "parse_clmm_pool_state_b64",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("wrong decoder")),
    )
    ctx = PoolContext(
        "p",
        "CLMM",
        "state",
        "bv",
        "qv",
        "bm",
        "qm",
        6,
        6,
        state_decoder=lambda pool, b64: SimpleNamespace(sqrt_price_x64=456),
    )
    row = await snap.tick(ctx, [])
    assert row["slot"] == 5
    assert row["price"] == Decimal("456")


@pytest.mark.asyncio
@pytest.mark.parametrize("use_prefetched", [False, True], ids=["tick", "prefetched"])
async def test_meteora_uses_sqrt_price_path(monkeypatch, use_prefetched: bool):
    capture: list[tuple[str, dict[str, Decimal | int], dict[str, int]]] = []

    def _compute(kind, reserves, decimals):
        capture.append((kind, reserves.copy(), decimals.copy()))
        return (Decimal("88.12"), Decimal("1234"))

    response = {
        "context": {"slot": 7},
        "value": [
            {"data": ["meteora_state", "base64"]},
            {
                "owner": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                "data": [_b64(200, 1000), "base64"],
            },
            {
                "owner": "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
                "data": [_b64(200, 2000), "base64"],
            },
        ],
    }
    rpc = SimpleNamespace(get_multiple_accounts=AsyncMock(return_value=response))
    price_mod = SimpleNamespace(compute=_compute)
    vol_mod = SimpleNamespace(from_swaps=lambda *args, **kwargs: Decimal("0"))
    snap = PoolSnapshotter(rpc, price_mod, vol_mod)
    monkeypatch.setattr(
        mod,
        "parse_meteora_pool_state_b64",
        lambda pool, b64: SimpleNamespace(sqrt_price_x64_64=789),
    )
    ctx = PoolContext(
        "meteora_pool",
        "AMM",
        "state",
        "bv",
        "qv",
        "bm",
        "qm",
        6,
        6,
        program_id=mod.METEORA_DAMM_V2_PROGRAM_DEFAULT,
    )

    if use_prefetched:
        row = await snap.tick_with_prefetched(
            ctx, [], current_slot=None, prefetched=response
        )
        rpc.get_multiple_accounts.assert_not_awaited()
    else:
        row = await snap.tick(ctx, [])
        rpc.get_multiple_accounts.assert_awaited_once()

    assert row["slot"] == 7
    assert capture == [
        (
            "CLMM",
            {
                "base": Decimal("0.001"),
                "quote": Decimal("0.002"),
                "sqrt_price_x64": 789,
            },
            {"base": 6, "quote": 6},
        )
    ]


@pytest.mark.asyncio
async def test_tick_diagnostics_on_failure_nonprefetched(monkeypatch):
    # Trigger diagnostics in tick() (non-prefetched path)
    async def gma(addrs, **kw):
        return {
            "context": {"slot": 5},
            "value": [
                {"data": ["", "base64"]},
                {"data": [base64.b64encode(b"short").decode(), "base64"]},
                {"data": [base64.b64encode(b"short").decode(), "base64"]},
            ],
        }

    rpc = SimpleNamespace(
        get_multiple_accounts=AsyncMock(side_effect=gma),
        call=AsyncMock(return_value={"value": {"data": {"parsed": {"type": "mint"}}}}),
    )
    price_mod = SimpleNamespace(compute=lambda *a, **k: (Decimal("1"), Decimal("0")))
    vol_mod = SimpleNamespace(from_swaps=lambda *a, **k: Decimal("0"))
    snap = PoolSnapshotter(
        rpc,
        price_mod,
        vol_mod,
        config=SimpleNamespace(DIAGNOSE_VAULT_CLASSIFICATION=True),
    )
    ctx = PoolContext("p", "AMM", "state", "bv", "qv", "bm", "qm", 9, 9)
    with pytest.raises(ValueError):
        await snap.tick(ctx, [])
    assert rpc.call.await_count == 2


@pytest.mark.asyncio
async def test_tick_prefetched_consumption_and_invalid_prefetched_shape():
    rpc = SimpleNamespace(get_multiple_accounts=AsyncMock(return_value=None))
    price_mod = SimpleNamespace(compute=lambda *a, **k: (Decimal("1"), Decimal("0")))
    vol_mod = SimpleNamespace(from_swaps=lambda *a, **k: Decimal("0"))
    snap = PoolSnapshotter(rpc, price_mod, vol_mod)
    prefetched = {
        "context": {"slot": 10},
        "value": [
            {"data": ["", "base64"]},
            {
                "owner": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                "data": [_b64(200, 100), "base64"],
            },
            {
                "owner": "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
                "data": [_b64(200, 200), "base64"],
            },
        ],
    }
    snap._prefetched = prefetched  # type: ignore[attr-defined]
    ctx = PoolContext("p", "AMM", "state", "bv", "qv", "bm", "qm", 3, 3)
    row = await snap.tick(ctx, [])
    assert row["slot"] == 10
    # Invalid prefetched response raises
    with pytest.raises(ValueError):
        await snap.tick_with_prefetched(
            ctx, [], current_slot=None, prefetched={"bad": "shape"}
        )
