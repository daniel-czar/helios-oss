import pytest
import base64
from decimal import Decimal
from unittest.mock import AsyncMock, Mock

from helios.collectors.pool_snapshotter import PoolSnapshotter, PoolContext
from helios.utils.price_liquidity import PriceImpl


def _make_spl_token_b64(amount: int) -> str:
    # Build 165-byte SPL Token account with u64 amount at offset 64..71
    buf = bytearray(165)
    buf[64:72] = int(amount).to_bytes(8, "little", signed=False)
    return base64.b64encode(bytes(buf)).decode()


@pytest.mark.asyncio
async def test_clmm_snapshot_extracts_sqrt_price(monkeypatch):
    # 1. Mock the CLMM decoder to return a known sqrt_price
    mock_decoder = Mock()
    mock_decoder.return_value.sqrt_price_x64 = (
        18446744073709551616  # 2^64 (price = 1.0)
    )
    monkeypatch.setattr(
        "helios.collectors.pool_snapshotter.parse_clmm_pool_state_b64", mock_decoder
    )

    # 2. Setup Mocks
    rpc = AsyncMock()
    price_mod = PriceImpl()  # Use real price logic to verify integration
    vol_mod = Mock()
    vol_mod.from_swaps.return_value = Decimal(0)

    snap = PoolSnapshotter(rpc, price_mod, vol_mod)

    # 3. Setup RPC Response
    # Context: Base=100, Quote=100.
    # CLMM Price logic: price = (sqrt_price / 2^64)^2 * 10^(dec_diff)
    # With sqrt=2^64, price=1.0.
    # TVL = Quote + Base*Price = 100 + 100*1 = 200.

    base_raw = 100 * (10**6)
    quote_raw = 100 * (10**6)

    resp = {
        "context": {"slot": 999},
        "value": [
            {"data": ["fake_clmm_state_b64", "base64"]},
            {
                "owner": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                "data": [_make_spl_token_b64(base_raw), "base64"],
            },
            {
                "owner": "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
                "data": [_make_spl_token_b64(quote_raw), "base64"],
            },
        ],
    }
    rpc.get_multiple_accounts.return_value = resp

    ctx = PoolContext(
        pool_id="clmm_pool",
        kind="CLMM",
        pool_state="state_addr",
        base_vault="base_v",
        quote_vault="quote_v",
        base_mint="base_m",
        quote_mint="quote_m",
        base_decimals=6,
        quote_decimals=6,
    )

    # 4. Execute
    row = await snap.tick(ctx, [])

    # 5. Verify
    assert row["pool_id"] == "clmm_pool"
    assert row["price"] == Decimal("1")
    assert row["tvl_quote"] == Decimal("200")

    # Verify decoder was called with the state data
    mock_decoder.assert_called_once()
    args, _ = mock_decoder.call_args
    assert args[0] == "clmm_pool"
    assert args[1] == "fake_clmm_state_b64"
