from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from helios.providers.rpc_client import RpcResponseError
from helios.scam_gate.pool_creator_resolver import (
    PoolCreatorResolver,
    load_pool_addresses,
)
from helios.schemas.pool_discovery import DiscoveredPoolEnhanced, TransactionParseResult


class _FakeRpc:
    def __init__(self, *, transaction: dict[str, Any] | None = None) -> None:
        self._transaction = transaction
        self.calls: list[tuple[str, Any]] = []

    async def call(self, method: str, params: Any) -> Any:
        self.calls.append((method, params))
        if method == "getTransaction":
            return self._transaction
        raise AssertionError(f"Unexpected RPC method: {method}")

    async def get_multiple_accounts(
        self,
        pubkeys: list[str],
        **kwargs: Any,
    ) -> dict[str, Any]:
        raise AssertionError("Unexpected get_multiple_accounts")


class _FakeHeliusClient:
    def __init__(
        self,
        *,
        history_response: dict[str, Any] | None = None,
        history_error: Exception | None = None,
        signatures: list[str] | None = None,
        fallback_transaction: dict[str, Any] | None = None,
    ) -> None:
        self._history_response = history_response or {"data": []}
        self._history_error = history_error
        self._signatures = signatures or []
        self.history_calls: list[tuple[str, dict[str, Any]]] = []
        self.signature_calls: list[tuple[str, int, dict[str, Any]]] = []
        self.rpc = _FakeRpc(transaction=fallback_transaction)

    async def get_transactions_for_address(
        self,
        address: str,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        self.history_calls.append((address, params))
        if self._history_error is not None:
            raise self._history_error
        return self._history_response

    async def get_signatures_for_address(
        self,
        address: str,
        limit: int = 1000,
        **kwargs: Any,
    ) -> list[str]:
        self.signature_calls.append((address, limit, kwargs))
        return list(self._signatures)


@dataclass
class _FakeParser:
    rpc: Any
    pool_id: str
    creator_wallet: str

    async def parse_transaction(
        self,
        signature: str,
        slot: int,
        timestamp: datetime,
    ) -> TransactionParseResult:
        tx_data = await self.rpc.call(
            "getTransaction",
            [signature, {"encoding": "jsonParsed"}],
        )
        assert tx_data["transaction"]["signatures"][0] == signature
        return TransactionParseResult(
            success=True,
            pool=_build_pool(
                pool_id=self.pool_id,
                init_tx=signature,
                creator_wallet=self.creator_wallet,
            ),
        )


def _build_pool(
    *,
    pool_id: str,
    init_tx: str,
    creator_wallet: str,
) -> DiscoveredPoolEnhanced:
    now = datetime.now(timezone.utc)
    return DiscoveredPoolEnhanced(
        pool_id=pool_id,
        program_id="program",
        init_tx=init_tx,
        open_slot=1,
        open_time=now,
        discovered_at=now,
        base_mint="base",
        quote_mint="quote",
        base_vault="base-vault",
        quote_vault="quote-vault",
        lp_mint="lp",
        init_base_amount=1,
        init_quote_amount=1,
        init_base_ui=Decimal("0"),
        init_quote_ui=Decimal("0"),
        market_id="",
        creator_wallet=creator_wallet,
        creation_fee=Decimal("0"),
    )


@pytest.mark.asyncio
async def test_resolve_pool_uses_cached_transaction_from_history() -> None:
    pool_address = "Pool111111111111111111111111111111111111111"
    history_response = {
        "data": [
            {
                "slot": 42,
                "blockTime": 1700000000,
                "transaction": {
                    "signatures": ["sig-history-1"],
                    "message": {"accountKeys": [], "instructions": []},
                },
                "meta": {"logMessages": []},
            }
        ]
    }
    fake_helius = _FakeHeliusClient(history_response=history_response)
    resolver = PoolCreatorResolver(
        fake_helius,
        parser_factories=[
            lambda rpc: _FakeParser(
                rpc=rpc,
                pool_id=pool_address,
                creator_wallet="Creator11111111111111111111111111111111111",
            )
        ],
    )

    result = await resolver.resolve_pool(pool_address)

    assert result.creator_wallet == "Creator11111111111111111111111111111111111"
    assert result.init_tx == "sig-history-1"
    assert fake_helius.history_calls[0][0] == pool_address
    assert fake_helius.rpc.calls == []


@pytest.mark.asyncio
async def test_resolve_pool_falls_back_to_signature_pagination_when_gfta_unavailable() -> (
    None
):
    pool_address = "Pool222222222222222222222222222222222222222"
    fallback_transaction = {
        "slot": 99,
        "blockTime": 1700001000,
        "transaction": {
            "signatures": ["sig-fallback-oldest"],
            "message": {"accountKeys": [], "instructions": []},
        },
        "meta": {"logMessages": []},
    }
    fake_helius = _FakeHeliusClient(
        history_error=RpcResponseError(
            "getTransactionsForAddress",
            {"code": -32601, "message": "unsupported"},
            retryable=False,
        ),
        signatures=["sig-newer", "sig-fallback-oldest"],
        fallback_transaction=fallback_transaction,
    )
    resolver = PoolCreatorResolver(
        fake_helius,
        parser_factories=[
            lambda rpc: _FakeParser(
                rpc=rpc,
                pool_id=pool_address,
                creator_wallet="Creator22222222222222222222222222222222222",
            )
        ],
    )

    result = await resolver.resolve_pool(pool_address)

    assert result.creator_wallet == "Creator22222222222222222222222222222222222"
    assert result.init_tx == "sig-fallback-oldest"
    assert fake_helius.signature_calls == [
        (pool_address, 1000, {"commitment": "finalized"})
    ]
    assert fake_helius.rpc.calls == [
        (
            "getTransaction",
            [
                "sig-fallback-oldest",
                {
                    "encoding": "jsonParsed",
                    "commitment": "finalized",
                    "maxSupportedTransactionVersion": 0,
                },
            ],
        )
    ]


def test_load_pool_addresses_accepts_header_and_dedupes(tmp_path: Path) -> None:
    csv_path = tmp_path / "pools.csv"
    csv_path.write_text(
        "pool_address\nPoolA\nPoolB\nPoolA\n",
        encoding="utf-8",
    )

    pools = load_pool_addresses(csv_path)

    assert pools == ["PoolA", "PoolB"]
