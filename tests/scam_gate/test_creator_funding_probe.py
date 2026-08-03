"""Tests for creator-funding probe semantics."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, cast

import pytest

from helios.constants import WSOL_MINT_ADDRESS
from helios.providers.helius_client import (
    WalletIdentityResponse,
    WalletTransfersResponse,
)
from helios.scam_gate.creator_funding_probe import CreatorFundingProbeEngine
from helios.scam_gate.creator_funding_types import (
    CreatorFundingPolicyConfig,
    CreatorFundingProbeConfig,
    CreatorFundingProbeJob,
)
from helios.scam_gate.transfer_providers import (
    NormalizedTransferPage,
    NormalizedWalletTransfer,
    TransferBackend,
)


LAUNCH_TIME = datetime(2026, 5, 10, 12, 0, tzinfo=UTC)


class FakeWalletClient:
    def __init__(
        self,
        pages_by_wallet: dict[str, list[WalletTransfersResponse]],
        *,
        identities: dict[str, WalletIdentityResponse | None] | None = None,
        fail_identity: bool = False,
    ) -> None:
        self.pages_by_wallet = pages_by_wallet
        self.identities = identities or {}
        self.fail_identity = fail_identity
        self.transfer_calls: list[tuple[str, str | None]] = []

    async def get_wallet_transfers(
        self,
        wallet: str,
        *,
        limit: int = 100,
        cursor: str | None = None,
    ) -> WalletTransfersResponse:
        self.transfer_calls.append((wallet, cursor))
        page_index = int(cursor or "0")
        return self.pages_by_wallet.get(wallet, [_page([])])[page_index]

    async def get_wallet_identities(
        self,
        addresses: list[str],
    ) -> dict[str, WalletIdentityResponse | None]:
        if self.fail_identity:
            raise RuntimeError("identity outage")
        return {address: self.identities.get(address) for address in addresses}


class SecondIdentityLookupFailsClient(FakeWalletClient):
    def __init__(
        self,
        pages_by_wallet: dict[str, list[WalletTransfersResponse]],
    ) -> None:
        super().__init__(pages_by_wallet)
        self.identity_call_count = 0

    async def get_wallet_identities(
        self,
        addresses: list[str],
    ) -> dict[str, WalletIdentityResponse | None]:
        self.identity_call_count += 1
        if self.identity_call_count == 2:
            raise RuntimeError("final identity pass failed")
        return {address: None for address in addresses}


class FakeBlacklistLookup:
    def __init__(self, matches: dict[str, str]) -> None:
        self.matches = matches

    async def get_blacklist_wallet_source_seeds(
        self,
        *,
        blacklist_version: str,
        wallets: list[str],
    ) -> dict[str, str]:
        return {
            wallet: self.matches[wallet] for wallet in wallets if wallet in self.matches
        }


class FakeTransferProvider:
    def __init__(
        self,
        *,
        backend: TransferBackend = "get-transfers-by-address",
        pages_by_wallet: dict[str, list[NormalizedTransferPage]] | None = None,
    ) -> None:
        self.backend = backend
        self.pages_by_wallet = pages_by_wallet or {}
        self.calls: list[dict[str, object]] = []

    async def fetch_transfers(
        self,
        wallet: str,
        *,
        limit: int,
        cursor: str | None,
        min_lamports: int | None = None,
        direction: str = "any",
        block_time_gte: int | None = None,
        block_time_lt: int | None = None,
    ) -> NormalizedTransferPage:
        self.calls.append(
            {
                "wallet": wallet,
                "limit": limit,
                "cursor": cursor,
                "min_lamports": min_lamports,
                "direction": direction,
                "block_time_gte": block_time_gte,
                "block_time_lt": block_time_lt,
            }
        )
        page_index = int(cursor or "0")
        return self.pages_by_wallet.get(wallet, [_normalized_page([])])[page_index]


def _probe_config(
    *,
    max_transfer_pages: int = 5,
    max_wallets_per_probe: int = 10,
    max_edges_per_wallet: int = 10,
    transfer_backend: TransferBackend = "wallet-api",
) -> CreatorFundingProbeConfig:
    return CreatorFundingProbeConfig(
        max_hops=2,
        max_wallets_per_probe=max_wallets_per_probe,
        max_edges_per_wallet=max_edges_per_wallet,
        max_transfer_pages=max_transfer_pages,
        transfer_page_size=100,
        transfer_backend=transfer_backend,
        wallet_api_rps=Decimal("2"),
        max_concurrency=1,
        min_lamports=1_000_000_000,
        pre_launch_lookback_seconds=3_600,
    )


def _policy_config() -> CreatorFundingPolicyConfig:
    return CreatorFundingPolicyConfig(
        blacklist_version="blacklist-v1",
        blacklist_snapshot_hash="hash-v1",
        trigger_contract_version="trigger-v1",
        probe_contract_version="probe-v1",
        policy_contract_version="policy-v1",
        service_wallet_set_version="service-v1",
        action_enabled=False,
        prediction_guard_enabled=False,
    )


def _job() -> CreatorFundingProbeJob:
    return {
        "job_id": 7,
        "pool_address": "pool_1",
        "creator_wallet": "creator_1",
        "blacklist_version": "blacklist-v1",
        "blacklist_snapshot_hash": "hash-v1",
        "probe_contract_version": "probe-v1",
        "trigger_contract_version": "trigger-v1",
        "service_wallet_set_version": "service-v1",
        "trigger_reason": "post_discovery_resource_floor",
        "trigger_meta": {
            "launch_time": LAUNCH_TIME.isoformat(),
            "timestamp_source": "test.launch_time",
        },
        "priority": 100,
        "job_status": "running",
        "attempt_count": 1,
        "max_attempts": 3,
        "locked_by": "worker-1",
        "locked_at": LAUNCH_TIME,
        "last_error": None,
        "created_at": LAUNCH_TIME,
        "updated_at": LAUNCH_TIME,
        "finished_at": None,
    }


def _page(
    rows: list[dict[str, Any]],
    *,
    has_more: bool = False,
    next_cursor: str | None = None,
) -> WalletTransfersResponse:
    pagination: dict[str, Any] = {"hasMore": has_more}
    if next_cursor is not None:
        pagination["nextCursor"] = next_cursor
    return {"data": rows, "pagination": pagination}


def _normalized_page(
    rows: list[NormalizedWalletTransfer],
    *,
    has_more: bool = False,
    next_cursor: str | None = None,
    backend: TransferBackend = "get-transfers-by-address",
) -> NormalizedTransferPage:
    page: NormalizedTransferPage = {
        "data": rows,
        "has_more": has_more,
        "backend": backend,
        "raw_rows": len(rows),
        "invalid_rows": 0,
        "server_side_amount_filter_applied": backend == "get-transfers-by-address",
        "transfer_retention_window_days": (
            365 if backend == "get-transfers-by-address" else None
        ),
        "query_filters": {},
        "pagination_valid": True,
    }
    if next_cursor is not None:
        page["next_cursor"] = next_cursor
    return page


def _normalized_transfer(
    *,
    counterparty: str,
    minutes_from_launch: int,
    direction: str = "in",
    amount_lamports: int = 1_500_000_000,
    mint: str = "So11111111111111111111111111111111111111111",
    symbol: str = "SOL",
    signature: str = "sig_material",
    slot: int | None = 123,
) -> NormalizedWalletTransfer:
    block_time = LAUNCH_TIME + timedelta(minutes=minutes_from_launch)
    return {
        "signature": signature,
        "timestamp": int(block_time.timestamp()),
        "slot": slot,
        "direction": cast(Literal["in", "out"], direction),
        "counterparty": counterparty,
        "mint": mint,
        "amountRaw": str(amount_lamports),
        "decimals": 9,
        "symbol": symbol,
        "backend": "get-transfers-by-address",
    }


def _transfer(
    *,
    counterparty: str,
    minutes_from_launch: int,
    direction: str = "in",
    amount_lamports: int = 1_500_000_000,
    mint: str = WSOL_MINT_ADDRESS,
    symbol: str = "SOL",
    signature: str = "sig_material",
    slot: int | None = 123,
) -> dict[str, Any]:
    block_time = LAUNCH_TIME + timedelta(minutes=minutes_from_launch)
    row: dict[str, Any] = {
        "signature": signature,
        "timestamp": int(block_time.timestamp()),
        "direction": direction,
        "counterparty": counterparty,
        "mint": mint,
        "amountRaw": str(amount_lamports),
        "decimals": 9,
        "symbol": symbol,
    }
    if slot is not None:
        row["slot"] = slot
    return row


def _engine(
    *,
    client: FakeWalletClient,
    blacklist: FakeBlacklistLookup,
    probe_config: CreatorFundingProbeConfig | None = None,
    static_service_wallets: tuple[str, ...] = (),
    transfer_provider: FakeTransferProvider | None = None,
) -> CreatorFundingProbeEngine:
    return CreatorFundingProbeEngine(
        wallet_client=client,
        blacklist_lookup=blacklist,
        probe_config=probe_config or _probe_config(),
        policy_config=_policy_config(),
        static_service_wallets=static_service_wallets,
        transfer_provider=transfer_provider,
    )


@pytest.mark.asyncio
async def test_direct_inbound_prelaunch_blacklist_hit_is_policy_action_ready() -> None:
    client = FakeWalletClient(
        {
            "creator_1": [
                _page([_transfer(counterparty="bad_wallet", minutes_from_launch=-10)])
            ]
        }
    )
    engine = _engine(
        client=client,
        blacklist=FakeBlacklistLookup({"bad_wallet": "seed_wallet"}),
    )

    output = await engine.probe_job(_job())

    assert output.result["run_status"] == "completed"
    assert output.result["risk_tier"] == "critical"
    assert output.result["policy_action_ready"] is True
    assert output.result["direct_inbound_blacklist_hit"] is True
    assert output.result["matched_wallet"] == "bad_wallet"
    assert output.result["source_seed_wallet"] == "seed_wallet"
    assert output.result["min_hop_distance"] == 1
    assert output.result["material_edge_signature"] == "sig_material"
    assert len(output.edges) == 1
    assert output.edges[0]["observed_wallet"] == "creator_1"
    assert output.edges[0]["pivot_wallet"] == "creator_1"
    assert output.edges[0]["matched_blacklist_wallet"] is True


@pytest.mark.asyncio
async def test_probe_passes_inbound_time_and_amount_filters_to_provider() -> None:
    provider = FakeTransferProvider(
        pages_by_wallet={
            "creator_1": [
                _normalized_page(
                    [
                        _normalized_transfer(
                            counterparty="bad_wallet",
                            minutes_from_launch=-10,
                        )
                    ]
                )
            ]
        }
    )
    client = FakeWalletClient({})
    engine = _engine(
        client=client,
        blacklist=FakeBlacklistLookup({"bad_wallet": "seed_wallet"}),
        probe_config=_probe_config(transfer_backend="get-transfers-by-address"),
        transfer_provider=provider,
    )

    output = await engine.probe_job(_job())

    assert output.result["run_status"] == "completed"
    assert provider.calls == [
        {
            "wallet": "creator_1",
            "limit": 100,
            "cursor": None,
            "min_lamports": 1_000_000_000,
            "direction": "in",
            "block_time_gte": int((LAUNCH_TIME - timedelta(seconds=3_600)).timestamp()),
            "block_time_lt": int(LAUNCH_TIME.timestamp()),
        }
    ]
    assert output.result["meta"] is not None
    coverage = output.result["meta"]["coverage_by_wallet"]
    assert coverage["creator_1"]["transfer_backend"] == "get-transfers-by-address"
    assert coverage["creator_1"]["server_side_amount_filter_applied"] is True


@pytest.mark.asyncio
async def test_two_hop_upstream_hit_is_evidence_only_by_default() -> None:
    client = FakeWalletClient(
        {
            "creator_1": [
                _page(
                    [
                        _transfer(
                            counterparty="intermediary_1",
                            minutes_from_launch=-10,
                            signature="sig_mid_creator",
                            slot=200,
                        )
                    ]
                )
            ],
            "intermediary_1": [
                _page(
                    [
                        _transfer(
                            counterparty="bad_wallet",
                            minutes_from_launch=-20,
                            signature="sig_bad_mid",
                            slot=100,
                        )
                    ]
                )
            ],
        }
    )
    engine = _engine(
        client=client,
        blacklist=FakeBlacklistLookup({"bad_wallet": "seed_wallet"}),
    )

    output = await engine.probe_job(_job())

    assert output.result["run_status"] == "completed"
    assert output.result["risk_tier"] == "medium"
    assert output.result["policy_action_ready"] is False
    assert output.result["direct_inbound_blacklist_hit"] is False
    assert output.result["multi_hop_inbound_blacklist_hit"] is True
    assert output.result["matched_wallet"] == "bad_wallet"
    assert output.result["min_hop_distance"] == 2
    assert len(output.edges) == 2
    first_edge, second_edge = output.edges
    assert first_edge["path_id"] == second_edge["path_id"]
    assert first_edge["path_index"] == 0
    assert first_edge["observed_wallet"] == "creator_1"
    assert first_edge["pivot_wallet"] == "creator_1"
    assert first_edge["counterparty_wallet"] == "intermediary_1"
    assert second_edge["path_index"] == 1
    assert second_edge["observed_wallet"] == "intermediary_1"
    assert second_edge["pivot_wallet"] == "intermediary_1"
    assert second_edge["counterparty_wallet"] == "bad_wallet"
    assert second_edge["hop_distance"] == 2


@pytest.mark.asyncio
async def test_probe_ignores_outbound_post_launch_non_sol_and_below_threshold() -> None:
    client = FakeWalletClient(
        {
            "creator_1": [
                _page(
                    [
                        _transfer(
                            counterparty="recipient_1",
                            minutes_from_launch=-10,
                            direction="out",
                        ),
                        _transfer(
                            counterparty="bad_wallet",
                            minutes_from_launch=1,
                        ),
                        _transfer(
                            counterparty="token_wallet",
                            minutes_from_launch=-10,
                            mint="token_mint",
                            symbol="TOKEN",
                        ),
                        _transfer(
                            counterparty="spoofed_sol_symbol",
                            minutes_from_launch=-10,
                            mint="fake_mint",
                            symbol="SOL",
                        ),
                        _transfer(
                            counterparty="small_wallet",
                            minutes_from_launch=-10,
                            amount_lamports=999_999_999,
                        ),
                    ]
                )
            ]
        }
    )
    engine = _engine(
        client=client,
        blacklist=FakeBlacklistLookup(
            {"bad_wallet": "seed_wallet", "spoofed_sol_symbol": "seed_wallet"}
        ),
    )

    output = await engine.probe_job(_job())

    assert output.result["run_status"] == "completed"
    assert output.result["risk_tier"] == "none"
    assert output.result["policy_action_ready"] is False
    assert output.result["direct_inbound_blacklist_hit"] is False
    assert output.edges == ()
    assert client.transfer_calls == [("creator_1", None)]


@pytest.mark.asyncio
async def test_service_wallet_path_blocks_policy_action_ready() -> None:
    client = FakeWalletClient(
        {
            "creator_1": [
                _page([_transfer(counterparty="bad_service", minutes_from_launch=-10)])
            ]
        }
    )
    engine = _engine(
        client=client,
        blacklist=FakeBlacklistLookup({"bad_service": "seed_wallet"}),
        static_service_wallets=("bad_service",),
    )

    output = await engine.probe_job(_job())

    assert output.result["run_status"] == "completed"
    assert output.result["risk_tier"] == "high"
    assert output.result["policy_action_ready"] is False
    assert output.result["direct_inbound_blacklist_hit"] is True
    assert output.result["service_wallet_path"] is True
    assert output.result["service_wallet_classification_complete"] is True
    assert output.edges[0]["is_service_wallet"] is True


@pytest.mark.asyncio
async def test_service_wallet_lookup_failure_makes_direct_hit_partial() -> None:
    client = FakeWalletClient(
        {
            "creator_1": [
                _page([_transfer(counterparty="bad_wallet", minutes_from_launch=-10)])
            ]
        },
        fail_identity=True,
    )
    engine = _engine(
        client=client,
        blacklist=FakeBlacklistLookup({"bad_wallet": "seed_wallet"}),
    )

    output = await engine.probe_job(_job())

    assert output.result["run_status"] == "partial"
    assert output.result["risk_tier"] == "unknown"
    assert output.result["policy_action_ready"] is False
    assert output.result["direct_inbound_blacklist_hit"] is True
    assert output.result["service_wallet_classification_complete"] is False
    assert output.result["provider_partial"] is True


@pytest.mark.asyncio
async def test_final_service_wallet_lookup_failure_marks_action_path_partial() -> None:
    client = SecondIdentityLookupFailsClient(
        {
            "creator_1": [
                _page([_transfer(counterparty="bad_wallet", minutes_from_launch=-10)])
            ]
        }
    )
    engine = _engine(
        client=client,
        blacklist=FakeBlacklistLookup({"bad_wallet": "seed_wallet"}),
    )

    output = await engine.probe_job(_job())

    assert output.result["run_status"] == "partial"
    assert output.result["risk_tier"] == "unknown"
    assert output.result["policy_action_ready"] is False
    assert output.result["direct_inbound_blacklist_hit"] is True
    assert output.result["service_wallet_classification_complete"] is False
    assert output.result["provider_partial"] is True


@pytest.mark.asyncio
async def test_pagination_gap_blocks_completed_none() -> None:
    client = FakeWalletClient(
        {
            "creator_1": [
                _page(
                    [_transfer(counterparty="clean_wallet", minutes_from_launch=-10)],
                    has_more=True,
                )
            ],
            "clean_wallet": [_page([])],
        }
    )
    engine = _engine(client=client, blacklist=FakeBlacklistLookup({}))

    output = await engine.probe_job(_job())

    assert output.result["run_status"] == "partial"
    assert output.result["risk_tier"] == "unknown"
    assert output.result["probe_coverage_complete"] is False
    assert output.result["provider_partial"] is True


@pytest.mark.asyncio
async def test_missing_pagination_before_coverage_is_provider_partial() -> None:
    client = FakeWalletClient(
        {
            "creator_1": [
                {
                    "data": [
                        _transfer(counterparty="bad_wallet", minutes_from_launch=-10)
                    ]
                }
            ]
        }
    )
    engine = _engine(
        client=client,
        blacklist=FakeBlacklistLookup({"bad_wallet": "seed_wallet"}),
    )

    output = await engine.probe_job(_job())

    assert output.result["run_status"] == "partial"
    assert output.result["risk_tier"] == "unknown"
    assert output.result["policy_action_ready"] is False
    assert output.result["provider_partial"] is True
    assert output.result["probe_coverage_complete"] is False


@pytest.mark.asyncio
async def test_budget_exhaustion_blocks_policy_action_ready() -> None:
    client = FakeWalletClient(
        {
            "creator_1": [
                _page(
                    [_transfer(counterparty="bad_wallet", minutes_from_launch=-10)],
                    has_more=True,
                    next_cursor="1",
                )
            ]
        }
    )
    engine = _engine(
        client=client,
        blacklist=FakeBlacklistLookup({"bad_wallet": "seed_wallet"}),
        probe_config=_probe_config(max_transfer_pages=1),
    )

    output = await engine.probe_job(_job())

    assert output.result["run_status"] == "budget_exhausted"
    assert output.result["risk_tier"] == "unknown"
    assert output.result["policy_action_ready"] is False
    assert output.result["budget_exhausted"] is True


@pytest.mark.asyncio
async def test_wallet_budget_skips_intermediaries_and_counts_skipped_wallets() -> None:
    client = FakeWalletClient(
        {
            "creator_1": [
                _page(
                    [
                        _transfer(
                            counterparty="intermediary_1",
                            minutes_from_launch=-10,
                            signature="sig_mid_1",
                        ),
                        _transfer(
                            counterparty="intermediary_2",
                            minutes_from_launch=-10,
                            signature="sig_mid_2",
                        ),
                    ]
                )
            ],
            "intermediary_1": [_page([])],
        }
    )
    engine = _engine(
        client=client,
        blacklist=FakeBlacklistLookup({}),
        probe_config=_probe_config(max_wallets_per_probe=2),
    )

    output = await engine.probe_job(_job())

    assert output.result["run_status"] == "budget_exhausted"
    assert output.result["risk_tier"] == "unknown"
    assert output.result["skipped_wallet_count"] == 1
    assert output.result["meta"] is not None
    assert output.result["meta"]["budget_skipped_wallets"] == ["intermediary_2"]


@pytest.mark.asyncio
async def test_policy_action_ready_requires_direct_hop_material_edge_proof() -> None:
    client = FakeWalletClient(
        {
            "creator_1": [
                _page(
                    [
                        _transfer(
                            counterparty="bad_wallet",
                            minutes_from_launch=-10,
                            slot=None,
                        )
                    ]
                )
            ]
        }
    )
    engine = _engine(
        client=client,
        blacklist=FakeBlacklistLookup({"bad_wallet": "seed_wallet"}),
    )

    output = await engine.probe_job(_job())

    assert output.result["run_status"] == "completed"
    assert output.result["risk_tier"] == "high"
    assert output.result["policy_action_ready"] is False
    assert output.result["direct_inbound_blacklist_hit"] is True
    assert output.result["material_edge_slot"] is None
