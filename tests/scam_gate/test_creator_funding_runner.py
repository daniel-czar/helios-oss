"""Tests for the creator-funding evidence-only runner."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from helios.constants import PUMPSWAP_AMM_PROGRAM_DEFAULT, WSOL_MINT_ADDRESS
from helios.providers.helius_client import (
    WalletIdentityResponse,
    WalletTransfersResponse,
)
from helios.scam_gate.creator_funding_runner import CreatorFundingRiskRunner
from helios.scam_gate.creator_funding_types import (
    CreatorFundingEdge,
    CreatorFundingProbeJob,
    CreatorFundingProbeResult,
    CreatorFundingTriggerCandidate,
)


LAUNCH_TIME = datetime(2026, 5, 10, 12, 0, tzinfo=UTC)


@dataclass
class FakeConfig:
    CREATOR_FUNDING_RUNNER_ENABLED: bool = True
    CREATOR_FUNDING_ACTION_ENABLED: bool = False
    CREATOR_FUNDING_PREDICTION_GUARD_ENABLED: bool = False
    CREATOR_FUNDING_ACTIVE_BLACKLIST_VERSION: str = "blacklist-v1"
    CREATOR_FUNDING_ACTIVE_BLACKLIST_SNAPSHOT_HASH: str = "hash-v1"
    CREATOR_FUNDING_TRIGGER_CONTRACT_VERSION: str = "trigger-v1"
    CREATOR_FUNDING_PROBE_CONTRACT_VERSION: str = "probe-v1"
    CREATOR_FUNDING_POLICY_CONTRACT_VERSION: str = "policy-v1"
    CREATOR_FUNDING_SERVICE_WALLET_SET_VERSION: str = "service-v1"
    CREATOR_FUNDING_PROGRAM_ALLOWLIST: list[str] = field(
        default_factory=lambda: [PUMPSWAP_AMM_PROGRAM_DEFAULT]
    )
    CREATOR_FUNDING_POLL_INTERVAL_SECONDS: int = 60
    CREATOR_FUNDING_JOB_BATCH_SIZE: int = 5
    CREATOR_FUNDING_MAX_CONCURRENCY: int = 1
    CREATOR_FUNDING_TRANSFER_BACKEND: str = "wallet-api"
    CREATOR_FUNDING_WALLET_API_RPS: Decimal = Decimal("2")
    CREATOR_FUNDING_MAX_HOPS: int = 2
    CREATOR_FUNDING_MAX_WALLETS_PER_PROBE: int = 10
    CREATOR_FUNDING_MAX_EDGES_PER_WALLET: int = 10
    CREATOR_FUNDING_MAX_TRANSFER_PAGES: int = 5
    CREATOR_FUNDING_TRANSFER_PAGE_SIZE: int = 100
    CREATOR_FUNDING_MIN_LAMPORTS: int = 1_000_000_000
    CREATOR_FUNDING_PRE_LAUNCH_LOOKBACK_SECONDS: int = 3_600
    CREATOR_FUNDING_TRIGGER_MIN_INIT_SOL_LAMPORTS: int = 500_000_000
    CREATOR_FUNDING_JOB_LOCK_TTL_SECONDS: int = 900


class FakeWalletClient:
    def __init__(self) -> None:
        self.closed = False

    async def get_wallet_transfers(
        self,
        wallet: str,
        *,
        limit: int = 100,
        cursor: str | None = None,
    ) -> WalletTransfersResponse:
        if wallet == "creator_1":
            block_time = LAUNCH_TIME - timedelta(minutes=10)
            return {
                "data": [
                    {
                        "signature": "sig_material",
                        "timestamp": int(block_time.timestamp()),
                        "direction": "in",
                        "counterparty": "bad_wallet",
                        "mint": WSOL_MINT_ADDRESS,
                        "amountRaw": "1500000000",
                        "decimals": 9,
                        "slot": 123,
                        "symbol": "SOL",
                    }
                ],
                "pagination": {"hasMore": False},
            }
        return {"data": [], "pagination": {"hasMore": False}}

    async def get_wallet_identities(
        self,
        addresses: list[str],
    ) -> dict[str, WalletIdentityResponse | None]:
        return {address: None for address in addresses}

    async def close(self) -> None:
        self.closed = True


class ExplodingWalletClient(FakeWalletClient):
    async def get_wallet_identities(
        self,
        addresses: list[str],
    ) -> dict[str, WalletIdentityResponse | None]:
        raise RuntimeError("identity down")


class FakeDAL:
    def __init__(self, *, snapshot_ok: bool = True) -> None:
        self.snapshot_ok = snapshot_ok
        self.find_called = False
        self.enqueue_called = False
        self.claim_called = False
        self.stored_results: list[
            tuple[CreatorFundingProbeResult, tuple[CreatorFundingEdge, ...], str | None]
        ] = []

    async def verify_active_blacklist_snapshot(
        self,
        *,
        blacklist_version: str,
        blacklist_snapshot_hash: str,
    ) -> bool:
        return self.snapshot_ok

    async def find_trigger_candidates(
        self,
        *,
        blacklist_version: str,
        blacklist_snapshot_hash: str,
        trigger_contract_version: str,
        probe_contract_version: str,
        service_wallet_set_version: str,
        program_allowlist: list[str],
        trigger_min_init_sol_lamports: int,
        limit: int,
    ) -> list[CreatorFundingTriggerCandidate]:
        self.find_called = True
        return [
            {
                "pool_address": "pool_1",
                "creator_wallet": "creator_1",
                "discovered_at": LAUNCH_TIME,
                "program_id": PUMPSWAP_AMM_PROGRAM_DEFAULT,
                "trigger_reason": "post_discovery_resource_floor",
                "trigger_meta": {"launch_time": LAUNCH_TIME.isoformat()},
                "priority": 100,
            }
        ]

    async def enqueue_candidates(
        self,
        *,
        candidates: list[CreatorFundingTriggerCandidate],
        blacklist_version: str,
        blacklist_snapshot_hash: str,
        trigger_contract_version: str,
        probe_contract_version: str,
        service_wallet_set_version: str,
        max_attempts: int = 3,
    ) -> list[CreatorFundingProbeJob]:
        self.enqueue_called = True
        return [_job()]

    async def claim_jobs(
        self,
        *,
        worker_id: str,
        blacklist_version: str,
        blacklist_snapshot_hash: str,
        trigger_contract_version: str,
        probe_contract_version: str,
        service_wallet_set_version: str,
        limit: int,
        lock_ttl_seconds: int,
    ) -> list[CreatorFundingProbeJob]:
        self.claim_called = True
        return [_job()]

    async def get_blacklist_wallet_source_seeds(
        self,
        *,
        blacklist_version: str,
        wallets: list[str],
    ) -> dict[str, str]:
        return {wallet: "seed_wallet" for wallet in wallets if wallet == "bad_wallet"}

    async def store_probe_result(
        self,
        *,
        result: CreatorFundingProbeResult,
        edges: tuple[CreatorFundingEdge, ...],
        locked_by: str | None = None,
    ) -> dict[str, Any]:
        self.stored_results.append((result, edges, locked_by))
        return {**result, "result_id": 42, "is_current": True}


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
        "trigger_meta": {"launch_time": LAUNCH_TIME.isoformat()},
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


@pytest.mark.asyncio
async def test_runner_disabled_does_not_claim_jobs() -> None:
    config = FakeConfig(CREATOR_FUNDING_RUNNER_ENABLED=False)
    dal = FakeDAL()
    runner = CreatorFundingRiskRunner(
        config=config,  # type: ignore[arg-type]
        dal=dal,
        wallet_client=FakeWalletClient(),
        worker_id="worker-1",
    )

    summary = await runner.run_once()

    assert summary.skipped_reason == "runner_disabled"
    assert dal.find_called is False
    assert dal.enqueue_called is False
    assert dal.claim_called is False


@pytest.mark.asyncio
async def test_disabled_runner_service_idles_until_cancelled(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    config = FakeConfig(
        CREATOR_FUNDING_RUNNER_ENABLED=False,
        CREATOR_FUNDING_POLL_INTERVAL_SECONDS=1,
    )
    dal = FakeDAL()
    second_sleep_started = asyncio.Event()
    sleep_blocker = asyncio.Event()
    sleep_calls = 0
    caplog.set_level(logging.WARNING, logger="helios.scam_gate.creator_funding_runner")

    async def fake_sleep(delay: float) -> None:
        nonlocal sleep_calls
        assert delay == 1
        sleep_calls += 1
        if sleep_calls == 1:
            return
        second_sleep_started.set()
        await sleep_blocker.wait()

    monkeypatch.setattr(
        "helios.scam_gate.creator_funding_runner.asyncio.sleep",
        fake_sleep,
    )
    runner = CreatorFundingRiskRunner(
        config=config,  # type: ignore[arg-type]
        dal=dal,
        wallet_client=FakeWalletClient(),
        worker_id="worker-1",
    )

    task = asyncio.create_task(runner.run())
    await asyncio.wait_for(second_sleep_started.wait(), timeout=1)
    assert dal.find_called is False
    assert dal.enqueue_called is False
    assert dal.claim_called is False
    assert "entering deploy-safe idle loop" in caplog.text
    assert "still disabled; no DB, Helius, probe" in caplog.text

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_runner_fails_closed_when_active_snapshot_is_missing() -> None:
    dal = FakeDAL(snapshot_ok=False)
    runner = CreatorFundingRiskRunner(
        config=FakeConfig(),  # type: ignore[arg-type]
        dal=dal,
        wallet_client=FakeWalletClient(),
        worker_id="worker-1",
    )

    summary = await runner.run_once()

    assert summary.skipped_reason == "missing_active_blacklist_snapshot"
    assert dal.find_called is False
    assert dal.enqueue_called is False
    assert dal.claim_called is False


@pytest.mark.asyncio
async def test_runner_enqueues_claims_probes_and_persists_evidence_only() -> None:
    dal = FakeDAL()
    runner = CreatorFundingRiskRunner(
        config=FakeConfig(),  # type: ignore[arg-type]
        dal=dal,
        wallet_client=FakeWalletClient(),
        worker_id="worker-1",
    )

    summary = await runner.run_once()

    assert summary.enqueued_jobs == 1
    assert summary.claimed_jobs == 1
    assert summary.completed_jobs == 1
    assert summary.failed_jobs == 0
    assert len(dal.stored_results) == 1
    stored_result, stored_edges, locked_by = dal.stored_results[0]
    assert locked_by == "worker-1"
    assert stored_result["policy_action_ready"] is True
    assert stored_result["risk_tier"] == "critical"
    assert stored_edges[0]["matched_blacklist_wallet"] is True


@pytest.mark.asyncio
async def test_runner_persists_partial_unknown_when_probe_is_incomplete() -> None:
    dal = FakeDAL()
    runner = CreatorFundingRiskRunner(
        config=FakeConfig(),  # type: ignore[arg-type]
        dal=dal,
        wallet_client=ExplodingWalletClient(),
        worker_id="worker-1",
    )

    summary = await runner.run_once()

    assert summary.completed_jobs == 1
    stored_result, _stored_edges, _locked_by = dal.stored_results[0]
    assert stored_result["run_status"] == "partial"
    assert stored_result["risk_tier"] == "unknown"
    assert stored_result["policy_action_ready"] is False
    assert stored_result["provider_partial"] is True
    assert stored_result["service_wallet_classification_complete"] is False
