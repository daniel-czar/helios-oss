import base64
import pytest
from decimal import Decimal
from unittest.mock import AsyncMock

from helios.collectors.pool_snapshotter import PoolSnapshotter, PoolContext
from helios.utils.price_liquidity import PriceImpl


def _make_spl_token_b64(amount: int) -> str:
    # Build 165-byte SPL Token account with u64 amount at offset 64..71
    buf = bytearray(165)
    buf[64:72] = int(amount).to_bytes(8, "little", signed=False)
    return base64.b64encode(bytes(buf)).decode()


@pytest.mark.asyncio
async def test_pool_snapshotter_decodes_vaults_and_computes_price():
    rpc = AsyncMock()
    price_mod = PriceImpl()

    class _Vol:
        def from_swaps(self, swaps, quote_mint):
            return Decimal(0)

    vol_mod = _Vol()
    snap = PoolSnapshotter(rpc, price_mod, vol_mod)

    # Response shape for getMultipleAccounts: context.slot and value list
    resp = {
        "context": {"slot": 123},
        "value": [
            {"data": ["", "base64"]},  # pool state (unused)
            {
                "owner": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                "data": [_make_spl_token_b64(1000), "base64"],
            },  # base vault
            {
                "owner": "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
                "data": [_make_spl_token_b64(2000), "base64"],
            },  # quote vault
        ],
    }
    rpc.get_multiple_accounts.return_value = resp

    ctx = PoolContext(
        pool_id="poolX",
        kind="AMM",
        pool_state="poolX",
        base_vault="base_v",
        quote_vault="quote_v",
        base_mint="base_m",
        quote_mint="quote_m",
        base_decimals=3,
        quote_decimals=3,
    )

    row = await snap.tick(ctx, [], current_slot=120)
    assert row["slot"] == 123
    # base_ui=1.000 quote_ui=2.000 => price=2/1=2
    assert row["price"] == Decimal("2")
    assert row["tvl_quote"] == Decimal("4")
