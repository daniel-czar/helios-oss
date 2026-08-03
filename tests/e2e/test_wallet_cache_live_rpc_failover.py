"""Live RPC wallet-cache failover checks against configured `.env` endpoints."""

from __future__ import annotations

import os
from urllib.parse import urlparse

import base58
import pytest
from solders.keypair import Keypair
from solana.rpc.async_api import AsyncClient

from helios.config import AppConfig
from helios.constants import USDC_MINT_ADDRESS
from helios.trading.wallet import WalletBalanceCache, WalletBalanceSnapshot

pytestmark = [pytest.mark.e2e, pytest.mark.slow]


@pytest.mark.asyncio
async def test_wallet_cache_live_rpc_failover_uses_real_configured_endpoints() -> None:
    if os.getenv("RUN_LIVE_RPC_TESTS") != "1":
        pytest.skip("Set RUN_LIVE_RPC_TESTS=1 to run live RPC wallet failover tests.")

    config = AppConfig()
    assert len(config.SOLANA_RPC_ENDPOINTS) >= 2

    first_host = urlparse(config.SOLANA_RPC_ENDPOINTS[0]).hostname or ""
    assert "helius" in first_host

    private_key_b58 = os.getenv("TRADING_WALLET_PRIVATE_KEY")
    if not private_key_b58:
        pytest.skip("TRADING_WALLET_PRIVATE_KEY must be configured for live RPC tests.")

    wallet = Keypair.from_bytes(base58.b58decode(private_key_b58))
    injected_dead_endpoints = (
        "http://127.0.0.1:1",
        "http://127.0.0.1:2",
    )
    effective_endpoints = (*injected_dead_endpoints, *config.SOLANA_RPC_ENDPOINTS)
    clients = [AsyncClient(endpoint) for endpoint in effective_endpoints]
    promoted_indices: list[int] = []

    try:
        wallet_cache = WalletBalanceCache(
            rpc_client=clients[0],
            rpc_clients=tuple(clients),
            rpc_endpoints=effective_endpoints,
            wallet_pubkey=wallet.pubkey(),
            stable_mints=(USDC_MINT_ADDRESS,),
            ttl_seconds=config.WALLET_BALANCE_CACHE_TTL_SECONDS,
            promote_rpc_endpoint=promoted_indices.append,
            fresh_read_max_rounds=1,
            fresh_read_retry_delay_seconds=0.0,
        )

        sol_balance = await wallet_cache.get_fresh_sol_balance()
        snapshot = await wallet_cache.get_fresh_balances()

        assert isinstance(sol_balance, int)
        assert sol_balance >= 0
        assert isinstance(snapshot, WalletBalanceSnapshot)
        assert snapshot.sol_lamports >= 0
        assert wallet_cache.current_rpc_index >= len(injected_dead_endpoints)
        assert promoted_indices
        assert promoted_indices[0] >= len(injected_dead_endpoints)
    finally:
        for client in clients:
            await client.close()
