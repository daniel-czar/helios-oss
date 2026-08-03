from __future__ import annotations

import pytest

from helios.constants import NATIVE_SOL_MINT_ADDRESS, WSOL_MINT_ADDRESS
from helios.providers.helius_client import (
    GetTransfersByAddressParams,
    GetTransfersByAddressResult,
    WalletTransfersResponse,
)
from helios.scam_gate.transfer_providers import (
    GET_TRANSFERS_BY_ADDRESS_RETENTION_DAYS,
    GetTransfersByAddressProvider,
    WalletApiTransferProvider,
)


class FakeGetTransfersClient:
    def __init__(self, response: GetTransfersByAddressResult) -> None:
        self.response = response
        self.calls: list[tuple[str, GetTransfersByAddressParams | None]] = []

    async def get_transfers_by_address(
        self,
        address: str,
        params: GetTransfersByAddressParams | None = None,
    ) -> GetTransfersByAddressResult:
        self.calls.append((address, params))
        return self.response


class FakeWalletApiClient:
    def __init__(self, response: WalletTransfersResponse) -> None:
        self.response = response
        self.calls: list[tuple[str, int, str | None]] = []

    async def get_wallet_transfers(
        self,
        wallet: str,
        *,
        limit: int = 100,
        cursor: str | None = None,
    ) -> WalletTransfersResponse:
        self.calls.append((wallet, limit, cursor))
        return self.response


@pytest.mark.asyncio
async def test_get_transfers_provider_requests_native_sol_merged_amount_filter() -> (
    None
):
    client = FakeGetTransfersClient({"data": [], "paginationToken": "next"})
    provider = GetTransfersByAddressProvider(client)

    page = await provider.fetch_transfers(
        "owner_wallet",
        limit=50,
        cursor="cursor-1",
        min_lamports=1_000_000_000,
        direction="in",
        block_time_gte=1_700_000_000,
        block_time_lt=1_700_100_000,
    )

    assert client.calls == [
        (
            "owner_wallet",
            {
                "direction": "in",
                "mint": NATIVE_SOL_MINT_ADDRESS,
                "solMode": "merged",
                "limit": 50,
                "commitment": "finalized",
                "sortOrder": "desc",
                "filters": {
                    "amount": {"gte": 1_000_000_000},
                    "blockTime": {"gte": 1_700_000_000, "lt": 1_700_100_000},
                },
                "paginationToken": "cursor-1",
            },
        )
    ]
    assert page["has_more"] is True
    assert page["next_cursor"] == "next"
    assert page["server_side_amount_filter_applied"] is True
    assert (
        page["transfer_retention_window_days"]
        == GET_TRANSFERS_BY_ADDRESS_RETENTION_DAYS
    )


@pytest.mark.asyncio
async def test_get_transfers_provider_normalizes_inbound_and_outbound_native_sol() -> (
    None
):
    client = FakeGetTransfersClient(
        {
            "data": [
                {
                    "signature": "sig-in",
                    "slot": 100,
                    "blockTime": 1_700_000_000,
                    "type": "transfer",
                    "fromUserAccount": "funder",
                    "toUserAccount": "owner_wallet",
                    "mint": NATIVE_SOL_MINT_ADDRESS,
                    "amount": "2000000000",
                    "decimals": 9,
                },
                {
                    "signature": "sig-out",
                    "slot": 101,
                    "blockTime": 1_700_000_010,
                    "type": "transfer",
                    "fromUserAccount": "owner_wallet",
                    "toUserAccount": "recipient",
                    "mint": NATIVE_SOL_MINT_ADDRESS,
                    "amount": "3000000000",
                    "decimals": 9,
                },
            ]
        }
    )
    provider = GetTransfersByAddressProvider(client)

    page = await provider.fetch_transfers(
        "owner_wallet",
        limit=100,
        cursor=None,
        min_lamports=1_000_000_000,
    )

    assert page["data"][0]["direction"] == "in"
    assert page["data"][0]["counterparty"] == "funder"
    assert page["data"][0]["symbol"] == "SOL"
    assert page["data"][1]["direction"] == "out"
    assert page["data"][1]["counterparty"] == "recipient"
    assert page["raw_rows"] == 2
    assert page["invalid_rows"] == 0


@pytest.mark.asyncio
async def test_get_transfers_provider_skips_one_sided_and_self_rows() -> None:
    client = FakeGetTransfersClient(
        {
            "data": [
                {
                    "signature": "mint",
                    "type": "mint",
                    "toUserAccount": "owner_wallet",
                    "mint": NATIVE_SOL_MINT_ADDRESS,
                    "amount": "1",
                },
                {
                    "signature": "self",
                    "type": "transfer",
                    "fromUserAccount": "owner_wallet",
                    "toUserAccount": "owner_wallet",
                    "mint": NATIVE_SOL_MINT_ADDRESS,
                    "amount": "1",
                },
            ]
        }
    )
    provider = GetTransfersByAddressProvider(client)

    page = await provider.fetch_transfers("owner_wallet", limit=100, cursor=None)

    assert page["data"] == []
    assert page["raw_rows"] == 2
    assert page["invalid_rows"] == 2


@pytest.mark.asyncio
async def test_wallet_api_provider_preserves_legacy_shape_without_amount_filtering() -> (
    None
):
    client = FakeWalletApiClient(
        {
            "data": [
                {
                    "signature": "sig",
                    "timestamp": 1_700_000_000,
                    "direction": "out",
                    "counterparty": "recipient",
                    "mint": WSOL_MINT_ADDRESS,
                    "symbol": "SOL",
                    "amountRaw": "1",
                    "decimals": 9,
                }
            ],
            "pagination": {"hasMore": False},
        }
    )
    provider = WalletApiTransferProvider(client)

    page = await provider.fetch_transfers(
        "owner_wallet",
        limit=25,
        cursor="cursor-1",
        min_lamports=1_000_000_000,
    )

    assert client.calls == [("owner_wallet", 25, "cursor-1")]
    assert page["data"][0]["amountRaw"] == "1"
    assert page["data"][0]["direction"] == "out"
    assert page["server_side_amount_filter_applied"] is False
    assert page["transfer_retention_window_days"] is None
