"""Evidence-only service runner for creator-funding risk probes."""

from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, cast

from helios.config import AppConfig
from helios.database.core import DbCore
from helios.database.creator_funding_risk import CreatorFundingRiskDataAccess
from helios.providers.helius_client import HeliusClient, HeliusConfig, RateLimitConfig
from helios.scam_gate.cex_wallets import load_static_exchange_wallets
from helios.scam_gate.creator_funding_probe import (
    CreatorFundingBlacklistLookup,
    CreatorFundingProbeEngine,
    CreatorFundingWalletClient,
    build_failed_probe_output,
)
from helios.scam_gate.creator_funding_types import (
    CreatorFundingEdge,
    CreatorFundingPolicyConfig,
    CreatorFundingProbeConfig,
    CreatorFundingProbeJob,
    CreatorFundingProbeResult,
    CreatorFundingStoredResult,
    CreatorFundingTriggerCandidate,
)
from helios.scam_gate.transfer_providers import (
    TransfersByAddressClient,
    WalletApiTransferClient,
    WalletTransferProvider,
    build_transfer_provider,
    parse_transfer_backend,
)
from helios.monitoring.monitoring_utils import setup_logging


logger = logging.getLogger(__name__)

DEFAULT_SERVICE_WALLET_SNAPSHOT_PATH = Path("config/cex_hot_wallets.toml")


class CreatorFundingRunnerDataAccess(CreatorFundingBlacklistLookup, Protocol):
    """DAL subset used by the creator-funding runner."""

    async def verify_active_blacklist_snapshot(
        self,
        *,
        blacklist_version: str,
        blacklist_snapshot_hash: str,
    ) -> bool:
        """Return whether the configured blacklist snapshot is active."""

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
        """Return post-discovery trigger candidates."""

    async def enqueue_candidates(
        self,
        *,
        candidates: Sequence[CreatorFundingTriggerCandidate],
        blacklist_version: str,
        blacklist_snapshot_hash: str,
        trigger_contract_version: str,
        probe_contract_version: str,
        service_wallet_set_version: str,
        max_attempts: int = 3,
    ) -> list[CreatorFundingProbeJob]:
        """Idempotently enqueue trigger candidates."""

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
        """Claim queued or stale jobs."""

    async def store_probe_result(
        self,
        *,
        result: CreatorFundingProbeResult,
        edges: Sequence[CreatorFundingEdge],
        locked_by: str | None = None,
    ) -> CreatorFundingStoredResult:
        """Persist result and edges."""


@dataclass(frozen=True)
class CreatorFundingRunnerCycleSummary:
    """Summary for one runner cycle.

    Args:
        enqueued_jobs: Number of jobs created or observed during enqueue.
        claimed_jobs: Number of claimed jobs.
        completed_jobs: Number of claimed jobs persisted to terminal state.
        failed_jobs: Number of claimed jobs that failed processing/persistence.
        skipped_reason: Optional reason the cycle did not run.
    """

    enqueued_jobs: int
    claimed_jobs: int
    completed_jobs: int
    failed_jobs: int
    skipped_reason: str | None = None


class CreatorFundingRiskRunner:
    """Long-running evidence-only creator-funding runner."""

    def __init__(
        self,
        *,
        config: AppConfig,
        dal: CreatorFundingRunnerDataAccess,
        wallet_client: CreatorFundingWalletClient,
        transfer_provider: WalletTransferProvider | None = None,
        static_service_wallets: tuple[str, ...] = (),
        worker_id: str | None = None,
    ) -> None:
        """Initialize the runner.

        Args:
            config: Loaded application config.
            dal: Creator-funding DAL.
            wallet_client: Wallet identity client.
            transfer_provider: Normalized transfer-history provider.
            static_service_wallets: Static service wallet taxonomy.
            worker_id: Optional stable worker id for job locks.
        """
        self._config = config
        self._dal = dal
        self._wallet_client = wallet_client
        self._worker_id = worker_id or f"creator-funding-{uuid.uuid4().hex[:8]}"
        self._probe_config = build_probe_config(config)
        self._policy_config = build_policy_config(config)
        effective_transfer_provider = transfer_provider or build_transfer_provider(
            self._probe_config.transfer_backend,
            cast(WalletApiTransferClient | TransfersByAddressClient, wallet_client),
        )
        self._probe_engine = CreatorFundingProbeEngine(
            wallet_client=wallet_client,
            blacklist_lookup=dal,
            probe_config=self._probe_config,
            policy_config=self._policy_config,
            static_service_wallets=static_service_wallets,
            transfer_provider=effective_transfer_provider,
        )

    async def run(self) -> None:
        """Run the service loop until cancelled."""
        if not self._config.CREATOR_FUNDING_RUNNER_ENABLED:
            await run_disabled_service_loop(self._config)
            return

        logger.info(
            "Creator-funding runner starting worker_id=%s metrics_mode=logs_only",
            self._worker_id,
        )
        try:
            while self._config.CREATOR_FUNDING_RUNNER_ENABLED:
                await self.run_once()
                await asyncio.sleep(
                    max(1, self._config.CREATOR_FUNDING_POLL_INTERVAL_SECONDS)
                )
        except asyncio.CancelledError:
            logger.info("Creator-funding runner cancellation requested.")
            raise

    async def run_once(self) -> CreatorFundingRunnerCycleSummary:
        """Run one enqueue/claim/probe cycle.

        Returns:
            Cycle summary for tests and service logs.
        """
        if not self._config.CREATOR_FUNDING_RUNNER_ENABLED:
            logger.info("Creator-funding runner disabled; skipping cycle.")
            return CreatorFundingRunnerCycleSummary(
                enqueued_jobs=0,
                claimed_jobs=0,
                completed_jobs=0,
                failed_jobs=0,
                skipped_reason="runner_disabled",
            )

        snapshot_ok = await self._dal.verify_active_blacklist_snapshot(
            blacklist_version=self._policy_config.blacklist_version,
            blacklist_snapshot_hash=self._policy_config.blacklist_snapshot_hash,
        )
        if not snapshot_ok:
            logger.error(
                "Creator-funding runner fail-closed: active blacklist snapshot "
                "not verified version=%s hash=%s",
                self._policy_config.blacklist_version,
                self._policy_config.blacklist_snapshot_hash,
            )
            return CreatorFundingRunnerCycleSummary(
                enqueued_jobs=0,
                claimed_jobs=0,
                completed_jobs=0,
                failed_jobs=0,
                skipped_reason="missing_active_blacklist_snapshot",
            )

        candidates = await self._dal.find_trigger_candidates(
            blacklist_version=self._policy_config.blacklist_version,
            blacklist_snapshot_hash=self._policy_config.blacklist_snapshot_hash,
            trigger_contract_version=self._policy_config.trigger_contract_version,
            probe_contract_version=self._policy_config.probe_contract_version,
            service_wallet_set_version=self._policy_config.service_wallet_set_version,
            program_allowlist=self._config.CREATOR_FUNDING_PROGRAM_ALLOWLIST,
            trigger_min_init_sol_lamports=(
                self._config.CREATOR_FUNDING_TRIGGER_MIN_INIT_SOL_LAMPORTS
            ),
            limit=self._config.CREATOR_FUNDING_JOB_BATCH_SIZE,
        )
        enqueued_jobs = await self._dal.enqueue_candidates(
            candidates=candidates,
            blacklist_version=self._policy_config.blacklist_version,
            blacklist_snapshot_hash=self._policy_config.blacklist_snapshot_hash,
            trigger_contract_version=self._policy_config.trigger_contract_version,
            probe_contract_version=self._policy_config.probe_contract_version,
            service_wallet_set_version=self._policy_config.service_wallet_set_version,
        )
        claimed_jobs = await self._dal.claim_jobs(
            worker_id=self._worker_id,
            blacklist_version=self._policy_config.blacklist_version,
            blacklist_snapshot_hash=self._policy_config.blacklist_snapshot_hash,
            trigger_contract_version=self._policy_config.trigger_contract_version,
            probe_contract_version=self._policy_config.probe_contract_version,
            service_wallet_set_version=self._policy_config.service_wallet_set_version,
            limit=self._config.CREATOR_FUNDING_JOB_BATCH_SIZE,
            lock_ttl_seconds=self._config.CREATOR_FUNDING_JOB_LOCK_TTL_SECONDS,
        )
        completed, failed = await self._process_jobs(claimed_jobs)
        logger.info(
            "Creator-funding runner cycle enqueued=%s claimed=%s completed=%s "
            "failed=%s metrics_mode=logs_only",
            len(enqueued_jobs),
            len(claimed_jobs),
            completed,
            failed,
        )
        return CreatorFundingRunnerCycleSummary(
            enqueued_jobs=len(enqueued_jobs),
            claimed_jobs=len(claimed_jobs),
            completed_jobs=completed,
            failed_jobs=failed,
        )

    async def _process_jobs(
        self,
        jobs: Sequence[CreatorFundingProbeJob],
    ) -> tuple[int, int]:
        if not jobs:
            return 0, 0
        semaphore = asyncio.Semaphore(
            max(1, self._config.CREATOR_FUNDING_MAX_CONCURRENCY)
        )

        async def _guarded(job: CreatorFundingProbeJob) -> bool:
            async with semaphore:
                return await self._process_job(job)

        results = await asyncio.gather(
            *[_guarded(job) for job in jobs],
            return_exceptions=True,
        )
        completed = 0
        failed = 0
        for result in results:
            if isinstance(result, BaseException):
                failed += 1
                logger.error(
                    "Creator-funding job processing failed unexpectedly: %s",
                    result,
                    exc_info=(type(result), result, result.__traceback__),
                )
            elif result:
                completed += 1
            else:
                failed += 1
        return completed, failed

    async def _process_job(self, job: CreatorFundingProbeJob) -> bool:
        started_at = _now_utc()
        try:
            output = await self._probe_engine.probe_job(job)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "Creator-funding probe failed pool=%s job_id=%s: %s",
                job["pool_address"],
                job["job_id"],
                exc,
                exc_info=True,
            )
            output = build_failed_probe_output(
                job=job,
                policy_config=self._policy_config,
                probe_config=self._probe_config,
                started_at=started_at,
                error=f"{type(exc).__name__}: {exc}",
            )

        await self._dal.store_probe_result(
            result=output.result,
            edges=output.edges,
            locked_by=self._worker_id,
        )
        return True


def build_probe_config(config: AppConfig) -> CreatorFundingProbeConfig:
    """Build typed probe config from AppConfig.

    Args:
        config: Loaded application config.

    Returns:
        Typed probe config.
    """
    return CreatorFundingProbeConfig(
        max_hops=config.CREATOR_FUNDING_MAX_HOPS,
        max_wallets_per_probe=config.CREATOR_FUNDING_MAX_WALLETS_PER_PROBE,
        max_edges_per_wallet=config.CREATOR_FUNDING_MAX_EDGES_PER_WALLET,
        max_transfer_pages=config.CREATOR_FUNDING_MAX_TRANSFER_PAGES,
        transfer_page_size=config.CREATOR_FUNDING_TRANSFER_PAGE_SIZE,
        transfer_backend=parse_transfer_backend(
            config.CREATOR_FUNDING_TRANSFER_BACKEND
        ),
        wallet_api_rps=Decimal(config.CREATOR_FUNDING_WALLET_API_RPS),
        max_concurrency=config.CREATOR_FUNDING_MAX_CONCURRENCY,
        min_lamports=config.CREATOR_FUNDING_MIN_LAMPORTS,
        pre_launch_lookback_seconds=(
            config.CREATOR_FUNDING_PRE_LAUNCH_LOOKBACK_SECONDS
        ),
    )


def build_policy_config(config: AppConfig) -> CreatorFundingPolicyConfig:
    """Build typed policy identity from AppConfig.

    Args:
        config: Loaded application config.

    Returns:
        Typed policy config.
    """
    return CreatorFundingPolicyConfig(
        blacklist_version=config.CREATOR_FUNDING_ACTIVE_BLACKLIST_VERSION,
        blacklist_snapshot_hash=config.CREATOR_FUNDING_ACTIVE_BLACKLIST_SNAPSHOT_HASH,
        trigger_contract_version=config.CREATOR_FUNDING_TRIGGER_CONTRACT_VERSION,
        probe_contract_version=config.CREATOR_FUNDING_PROBE_CONTRACT_VERSION,
        policy_contract_version=config.CREATOR_FUNDING_POLICY_CONTRACT_VERSION,
        service_wallet_set_version=config.CREATOR_FUNDING_SERVICE_WALLET_SET_VERSION,
        action_enabled=config.CREATOR_FUNDING_ACTION_ENABLED,
        prediction_guard_enabled=config.CREATOR_FUNDING_PREDICTION_GUARD_ENABLED,
    )


def load_creator_funding_static_service_wallets(
    path: Path = DEFAULT_SERVICE_WALLET_SNAPSHOT_PATH,
) -> tuple[str, ...]:
    """Load static service wallets for creator-funding classification.

    Args:
        path: TOML snapshot path.

    Returns:
        Sorted wallet addresses, or an empty tuple when the snapshot is absent.
    """
    if not path.exists():
        logger.warning("Creator-funding service wallet snapshot not found: %s", path)
        return ()
    return tuple(sorted(load_static_exchange_wallets(path)))


async def run_disabled_service_loop(config: AppConfig) -> None:
    """Keep a disabled Render service healthy without opening runtime resources.

    Args:
        config: Loaded application config.

    Raises:
        asyncio.CancelledError: When the service receives cancellation.
    """
    idle_interval_seconds = max(1, config.CREATOR_FUNDING_POLL_INTERVAL_SECONDS)
    logger.warning(
        "Creator-funding runner disabled; entering deploy-safe idle loop "
        "runner_enabled=false action_enabled=%s prediction_guard_enabled=%s "
        "blacklist_version=%s blacklist_snapshot_hash=%s metrics_mode=logs_only",
        config.CREATOR_FUNDING_ACTION_ENABLED,
        config.CREATOR_FUNDING_PREDICTION_GUARD_ENABLED,
        config.CREATOR_FUNDING_ACTIVE_BLACKLIST_VERSION,
        config.CREATOR_FUNDING_ACTIVE_BLACKLIST_SNAPSHOT_HASH,
    )
    try:
        while True:
            await asyncio.sleep(idle_interval_seconds)
            logger.warning(
                "Creator-funding runner still disabled; no DB, Helius, probe, "
                "action, or prediction-guard work is running."
            )
    except asyncio.CancelledError:
        logger.info("Creator-funding disabled idle loop cancellation requested.")
        raise


async def _main_async() -> None:
    config = AppConfig()
    setup_logging(config)
    if not config.CREATOR_FUNDING_RUNNER_ENABLED:
        logger.info("Creator-funding runner disabled by config; no resources opened.")
        await run_disabled_service_loop(config)
        return

    core = DbCore(config.DATABASE_URL, config)
    api_key = config.HELIUS_API_KEY or ""
    wallet_client = HeliusClient(
        HeliusConfig(
            api_key=api_key,
            rpc_url=config.HELIUS_RPC_URL,
            wss_url=config.HELIUS_WSS_URL,
            enhanced_api_base=config.HELIUS_ENHANCED_API_BASE,
            rate_limits=RateLimitConfig(
                requests_per_second=max(1, int(config.CREATOR_FUNDING_WALLET_API_RPS)),
                burst_size=max(1, int(config.CREATOR_FUNDING_WALLET_API_RPS)),
                enhanced_api_credits_per_second=max(
                    1, int(config.CREATOR_FUNDING_WALLET_API_RPS)
                ),
            ),
        )
    )
    try:
        await wallet_client.__aenter__()
        runner = CreatorFundingRiskRunner(
            config=config,
            dal=CreatorFundingRiskDataAccess(core),
            wallet_client=wallet_client,
            transfer_provider=build_transfer_provider(
                parse_transfer_backend(config.CREATOR_FUNDING_TRANSFER_BACKEND),
                wallet_client,
            ),
            static_service_wallets=load_creator_funding_static_service_wallets(),
        )
        await runner.run()
    finally:
        await _close_wallet_client(wallet_client)
        core.close_pool()


async def _close_wallet_client(wallet_client: object) -> None:
    close_method = getattr(wallet_client, "close", None)
    if not callable(close_method):
        return
    close_result = close_method()
    if inspect.isawaitable(close_result):
        await close_result


def _now_utc() -> datetime:
    return datetime.now(tz=UTC)


def main() -> None:
    """Start the creator-funding risk runner."""
    try:
        asyncio.run(_main_async())
    except KeyboardInterrupt:
        logger.info("Creator-funding runner stopped by user.")


if __name__ == "__main__":
    main()
