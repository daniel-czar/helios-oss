from __future__ import annotations

import base64
from decimal import Decimal
import pytest
from unittest.mock import AsyncMock, MagicMock

from helios.collectors.pool_snapshotter import PoolSnapshotter, PoolContext
from helios.config import AppConfig


class StubRPC:
    def __init__(self, value_list):
        self._value_list = value_list

    async def get_multiple_accounts(
        self, addrs, commitment="finalized", encoding="base64", min_context_slot=None
    ):
        return {"context": {"slot": 0}, "value": self._value_list}

    async def call(self, method: str, params):
        # jsonParsed diagnostics path can be exercised here if needed
        return {"value": {"data": {"parsed": {"type": "mint"}}}}


class StubPrice:
    def compute(self, kind, reserves, decimals):
        return (Decimal(1), Decimal(0))


class StubVolume:
    def from_swaps(self, swaps, quote_mint):
        return Decimal(0)


def _b64_with_amount(amount: int) -> str:
    buf = bytearray(200)
    buf[64:72] = int(amount).to_bytes(8, "little")
    return base64.b64encode(bytes(buf)).decode()


@pytest.mark.asyncio
async def test_snapshotter_owner_len_guards_raise_on_invalid_accounts():
    # Owners not token programs + short lengths => guard fails
    val0 = {
        "owner": "BadOwner111111111111111111111111111111111",
        "data": [base64.b64encode(b"short").decode()],
    }
    val1 = {
        "owner": "BadOwner222222222222222222222222222222222",
        "data": [base64.b64encode(b"short2").decode()],
    }
    rpc = StubRPC([{"data": ["AA=="]}, val0, val1])
    snap = PoolSnapshotter(rpc, StubPrice(), StubVolume(), config=None, logger=None)
    ctx = PoolContext(
        pool_id="Pool111",
        kind="AMM",
        pool_state="State111",
        base_vault="BaseVault111",
        quote_vault="QuoteVault111",
        base_mint="BaseMint",
        quote_mint="QuoteMint",
        base_decimals=9,
        quote_decimals=6,
    )
    with pytest.raises(ValueError):
        await snap.tick(ctx, [], current_slot=0)


@pytest.mark.asyncio
async def test_snapshotter_parses_amounts_when_accounts_valid():
    # Owners acceptable and lengths >= 165
    long_b64 = _b64_with_amount(123)
    val0 = {"owner": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "data": [long_b64]}
    val1 = {"owner": "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb", "data": [long_b64]}
    rpc = StubRPC([{"data": ["AA=="]}, val0, val1])
    snap = PoolSnapshotter(rpc, StubPrice(), StubVolume(), config=None, logger=None)
    ctx = PoolContext(
        pool_id="Pool111",
        kind="AMM",
        pool_state="State111",
        base_vault="BaseVault111",
        quote_vault="QuoteVault111",
        base_mint="BaseMint",
        quote_mint="QuoteMint",
        base_decimals=9,
        quote_decimals=6,
    )
    res = await snap.tick(ctx, [], current_slot=0)
    assert res["base_reserve"] == Decimal(123) / (Decimal(10) ** 9)
    assert res["quote_reserve"] == Decimal(123) / (Decimal(10) ** 6)


@pytest.mark.asyncio
async def test_diagnostics_fetched_on_guard_failure():
    """Verify that if DIAGNOSE_VAULT_CLASSIFICATION is True, jsonParsed is fetched on failure."""
    # 1. Setup Config
    config = MagicMock(spec=AppConfig)
    config.DIAGNOSE_VAULT_CLASSIFICATION = True

    # 2. Setup RPC to fail guards but return diagnostics
    # Fail guards: owner="BadOwner", len=short
    bad_val = {"owner": "BadOwner", "data": [base64.b64encode(b"short").decode()]}

    rpc = AsyncMock()
    rpc.get_multiple_accounts.return_value = {
        "context": {"slot": 0},
        "value": [{"data": [""]}, bad_val, bad_val],
    }

    # Mock the diagnostic calls
    rpc.call.return_value = {"value": {"data": {"parsed": {"type": "test_diagnostic"}}}}

    snap = PoolSnapshotter(rpc, StubPrice(), StubVolume(), config=config)

    ctx = PoolContext(
        pool_id="DiagnosePool",
        kind="AMM",
        pool_state="State",
        base_vault="BaseV",
        quote_vault="QuoteV",
        base_mint="BaseM",
        quote_mint="QuoteM",
        base_decimals=9,
        quote_decimals=9,
    )

    with pytest.raises(ValueError, match="Vault account classification failed"):
        await snap.tick(ctx, [])

    # Verify diagnostic calls were made
    assert rpc.call.call_count == 2  # Once for base, once for quote
    call_args = rpc.call.call_args_list[0]
    assert call_args[0][0] == "getAccountInfo"
    assert call_args[0][1][1]["encoding"] == "jsonParsed"
