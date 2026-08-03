import pytest
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, AsyncMock

from helios.collectors.token_age_verifier import (
    TokenAgeVerifier,
    TokenAge,
    _token_age_retry_key,
)
from helios.constants import WSOL_MINT_ADDRESS


@pytest.fixture
def mock_deps():
    rpc = MagicMock()
    db = MagicMock()
    # Mock DB state dict for get/set
    db._state = {}
    db.get_pipeline_state_value = lambda k: db._state.get(k)
    db.set_pipeline_state_value = lambda k, v: db._state.update({k: v})
    db.get_cached_token_age.return_value = None

    config = SimpleNamespace(
        TOKEN_AGE_MAX_CONCURRENT_REQUESTS=50,
        MAX_TOKEN_AGE_FETCH_PAGES=2,
        TOKEN_AGE_EXPECTED_MINT_POSITION=10,
        TOKEN_AGE_SUSPICIOUS_MINT_POSITION=50,
        TOKEN_AGE_THRESHOLD_DAYS=7,
        TOKEN_AGE_TTL_FRESH_SECONDS=60,
        TOKEN_AGE_TTL_UNKNOWN_SECONDS=60,
        TOKEN_AGE_TTL_FRESH_UNVERIFIED_SECONDS=60,
        TOKEN_AGE_USE_RESOLVED_RISK_MINT=False,
        QUOTE_TOKEN_ADDRESSES=(WSOL_MINT_ADDRESS,),
    )
    return rpc, db, config


@pytest.mark.asyncio
async def test_ttl_gating_prevents_rpc_calls(mock_deps):
    """Verify that a future retry key prevents execution."""
    rpc, db, config = mock_deps
    verifier = TokenAgeVerifier(rpc, db, config)

    mint = "MintTTL"
    future_ts = datetime.now(timezone.utc) + timedelta(hours=1)
    db.set_pipeline_state_value(_token_age_retry_key(mint), future_ts.isoformat())

    pool = SimpleNamespace(base_mint=mint)
    res = await verifier.verify_age_for_pool(pool)

    # Should return UNKNOWN immediately
    assert res.classification == TokenAge.UNKNOWN
    # RPC should NOT be called
    rpc.call.assert_not_called()


@pytest.mark.asyncio
async def test_suspicious_deep_mint_position(mock_deps):
    """Verify SUSPICIOUS classification if mintTo is found too late in history."""
    rpc, db, config = mock_deps
    verifier = TokenAgeVerifier(rpc, db, config)

    mint = "MintDeep"
    # Simulate 60 transactions, with mintTo at the end (index 60)
    # Threshold is 50
    txs = []
    for i in range(60):
        txs.append({"blockTime": int(time.time())})  # Generic tx

    # Add mintTo at the end
    txs.append(
        {
            "blockTime": int(time.time()),
            "transaction": {
                "message": {
                    "instructions": [
                        {"parsed": {"type": "mintTo", "info": {"mint": mint}}}
                    ]
                }
            },
        }
    )

    rpc.call = AsyncMock(return_value={"result": {"data": txs}})

    pool = SimpleNamespace(base_mint=mint)
    res = await verifier.verify_age_for_pool(pool)

    assert res.classification == TokenAge.SUSPICIOUS
    # logic returns signature; we didn't provide one in mock
    assert res.first_mint_tx is None


@pytest.mark.asyncio
async def test_slot_estimation_fallback(mock_deps):
    """Verify fallback to slot estimation when blockTime and getBlockTime fail."""
    rpc, db, config = mock_deps
    verifier = TokenAgeVerifier(rpc, db, config)

    mint = "MintEst"
    target_slot = 1000
    current_slot = 1100  # 100 slots ago -> ~40s ago

    # Transaction with slot but NO blockTime
    tx = {
        "slot": target_slot,
        "transaction": {
            "message": {
                "instructions": [{"parsed": {"type": "mintTo", "info": {"mint": mint}}}]
            }
        },
    }

    # Mock RPC sequence:
    # 1. getTransactions -> returns our tx
    # 2. getBlockTime -> fails (returns None)
    # 3. getSlot -> returns current_slot

    async def rpc_side_effect(method, params):
        if method == "getTransactionsForAddress":
            return {"result": {"data": [tx]}}
        if method == "getBlockTime":
            return None  # Fail this
        if method == "getSlot":
            return current_slot
        return None

    rpc.call = AsyncMock(side_effect=rpc_side_effect)

    pool = SimpleNamespace(base_mint=mint)
    res = await verifier.verify_age_for_pool(pool)

    assert res.classification == TokenAge.FRESH
    assert res.first_mint_time is not None
    # Verify it's roughly 40s ago
    assert abs((time.time() - 40) - res.first_mint_time) < 5


@pytest.mark.asyncio
async def test_malformed_rpc_response_handled(mock_deps):
    """Verify robustness against malformed/empty RPC responses (no crash)."""
    rpc, db, config = mock_deps
    verifier = TokenAgeVerifier(rpc, db, config)

    # Return None (or empty) instead of a proper dict to simulate garbage
    rpc.call = AsyncMock(return_value=None)

    pool = SimpleNamespace(base_mint="MintBadRPC")
    res = await verifier.verify_age_for_pool(pool)

    # Should default to UNKNOWN (since no mintTo found) and not crash
    assert res.classification == TokenAge.UNKNOWN


@pytest.mark.asyncio
async def test_flag_off_preserves_parser_base_semantics(mock_deps):
    """Resolved-risk rollout must not change mint selection while the flag is off."""
    rpc, db, config = mock_deps
    verifier = TokenAgeVerifier(rpc, db, config)

    async def rpc_side_effect(method, params):
        if method == "getTransactionsForAddress":
            return {
                "result": {
                    "data": [
                        {
                            "blockTime": int(time.time()),
                            "transaction": {
                                "message": {
                                    "instructions": [
                                        {
                                            "parsed": {
                                                "type": "mintTo",
                                                "info": {"mint": WSOL_MINT_ADDRESS},
                                            }
                                        }
                                    ]
                                }
                            },
                        }
                    ]
                }
            }
        return None

    rpc.call = AsyncMock(side_effect=rpc_side_effect)

    pool = SimpleNamespace(base_mint=WSOL_MINT_ADDRESS, quote_mint="MintResolved")
    res = await verifier.verify_age_for_pool(pool)

    assert res.classification == TokenAge.FRESH
    rpc.call.assert_awaited()
    first_call = rpc.call.await_args_list[0]
    assert first_call.args[1][0] == WSOL_MINT_ADDRESS
