"""Creator-funding risk data access layer.

This module owns the WS1 schema contract for creator-funding jobs, results,
edge evidence, and blacklist snapshot manifests. It deliberately does not run
live graph probes or mutate pool status.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any, cast

from helios.database.core import DbCore
from helios.database.exceptions import QueryError
from helios.scam_gate.creator_funding_types import (
    BlacklistSnapshotManifest,
    BlacklistSnapshotStatus,
    CreatorFundingEdge,
    CreatorFundingJobStatus,
    CreatorFundingPolicyActionReadyResult,
    CreatorFundingProbeJob,
    CreatorFundingProbeResult,
    CreatorFundingRunStatus,
    CreatorFundingStoredResult,
    CreatorFundingTriggerCandidate,
    INCOMPLETE_CREATOR_FUNDING_RUN_STATUSES,
)


logger = logging.getLogger(__name__)

ACTIVE_POOL_STATUSES: tuple[str, ...] = ("ACTIVE",)
ACCEPTED_DISCOVERY_VALIDATION_STATUSES: tuple[str, ...] = ("valid",)
DETERMINISTIC_BLACKLIST_HASH_ALGORITHM = "sha256:ordered-scam-blacklist-v1"

_RUN_STATUS_TO_JOB_STATUS: dict[CreatorFundingRunStatus, CreatorFundingJobStatus] = {
    "completed": "succeeded",
    "partial": "succeeded",
    "budget_exhausted": "succeeded",
    "failed": "failed",
    "skipped": "skipped",
}


class CreatorFundingContractError(ValueError):
    """Raised when a persisted creator-funding result violates the WS1 contract."""


class CreatorFundingRiskDataAccess:
    """Data access object for creator-funding risk evidence.

    Args:
        core: Shared database core used for async query execution.
    """

    def __init__(self, core: DbCore) -> None:
        """Initialize with shared DbCore.

        Args:
            core: Shared database core.
        """
        self.core = core
        self.logger = logging.getLogger(self.__class__.__name__)

    async def get_active_blacklist_snapshot(
        self,
        *,
        blacklist_version: str,
        blacklist_snapshot_hash: str,
    ) -> BlacklistSnapshotManifest | None:
        """Return the active snapshot manifest matching the exact version/hash.

        Args:
            blacklist_version: Configured active blacklist version.
            blacklist_snapshot_hash: Configured active immutable snapshot hash.

        Returns:
            Manifest row when active and exact, otherwise `None`.

        Raises:
            QueryError: On database errors.
        """
        if not blacklist_version.strip() or not blacklist_snapshot_hash.strip():
            return None

        query = """
            SELECT
                blacklist_version,
                blacklist_snapshot_hash,
                hash_algorithm,
                member_count,
                provenance_count,
                source_seed_count,
                built_at,
                builder_contract_version,
                source_artifact_uri,
                source_artifact_hash,
                status,
                created_at
            FROM scam_blacklist_snapshots
            WHERE blacklist_version = %(blacklist_version)s
              AND blacklist_snapshot_hash = %(blacklist_snapshot_hash)s
              AND status = 'active'
            LIMIT 1
        """
        params = {
            "blacklist_version": blacklist_version,
            "blacklist_snapshot_hash": blacklist_snapshot_hash,
        }
        try:
            row = await self.core._execute_query_async(query, params, fetch="one")
        except QueryError:
            raise
        except Exception as exc:
            raise QueryError(f"Blacklist snapshot lookup failed: {exc}") from exc

        if row is None:
            return None
        return cast(BlacklistSnapshotManifest, dict(row))

    async def verify_active_blacklist_snapshot(
        self,
        *,
        blacklist_version: str,
        blacklist_snapshot_hash: str,
    ) -> bool:
        """Return whether the configured blacklist version/hash is active.

        Args:
            blacklist_version: Configured active blacklist version.
            blacklist_snapshot_hash: Configured active immutable snapshot hash.

        Returns:
            `True` only when an active manifest row matches exactly.
        """
        snapshot = await self.get_active_blacklist_snapshot(
            blacklist_version=blacklist_version,
            blacklist_snapshot_hash=blacklist_snapshot_hash,
        )
        return snapshot is not None

    async def get_blacklist_wallet_source_seeds(
        self,
        *,
        blacklist_version: str,
        wallets: Sequence[str],
    ) -> dict[str, str]:
        """Return active-version blacklist/source-seed matches for wallets.

        Args:
            blacklist_version: Blacklist version to query.
            wallets: Candidate wallet addresses to check.

        Returns:
            Mapping of matched wallet address to source seed wallet. Source
            seed-only matches map to themselves.

        Raises:
            QueryError: On database errors.
        """
        normalized_wallets = _dedupe_wallets(wallets)
        if not blacklist_version.strip() or not normalized_wallets:
            return {}

        query = """
            WITH candidates AS (
                SELECT UNNEST(%(wallets)s::text[]) AS wallet_address
            ),
            membership AS (
                SELECT DISTINCT wallet_address
                FROM scam_blacklist
                WHERE blacklist_version = %(blacklist_version)s
            ),
            provenance AS (
                SELECT
                    wallet_address,
                    MIN(source_seed_wallet) AS source_seed_wallet
                FROM scam_blacklist_provenance
                WHERE blacklist_version = %(blacklist_version)s
                GROUP BY wallet_address
            ),
            source_seeds AS (
                SELECT DISTINCT source_seed_wallet
                FROM scam_blacklist_provenance
                WHERE blacklist_version = %(blacklist_version)s
            )
            SELECT
                c.wallet_address,
                COALESCE(p.source_seed_wallet, c.wallet_address) AS source_seed_wallet
            FROM candidates c
            LEFT JOIN membership m ON m.wallet_address = c.wallet_address
            LEFT JOIN provenance p ON p.wallet_address = c.wallet_address
            LEFT JOIN source_seeds s ON s.source_seed_wallet = c.wallet_address
            WHERE m.wallet_address IS NOT NULL
               OR p.wallet_address IS NOT NULL
               OR s.source_seed_wallet IS NOT NULL
        """
        params = {
            "blacklist_version": blacklist_version,
            "wallets": list(normalized_wallets),
        }
        try:
            rows = await self.core._execute_query_async(query, params, fetch="all")
        except QueryError:
            raise
        except Exception as exc:
            raise QueryError(f"Creator-funding blacklist lookup failed: {exc}") from exc

        matches: dict[str, str] = {}
        for row in rows or []:
            wallet_address = _optional_str(row.get("wallet_address"))
            source_seed_wallet = _optional_str(row.get("source_seed_wallet"))
            if wallet_address is not None and source_seed_wallet is not None:
                matches[wallet_address] = source_seed_wallet
        return matches

    async def compute_deterministic_blacklist_snapshot_hash(
        self,
        *,
        blacklist_version: str,
    ) -> str:
        """Compute an ordered row hash over blacklist membership/provenance rows.

        Args:
            blacklist_version: Blacklist version to hash.

        Returns:
            SHA-256 hex digest over deterministic row encodings.

        Raises:
            QueryError: On database errors.
        """
        try:
            membership_rows = (
                await self.core._execute_query_async(
                    """
                    SELECT wallet_address, blacklist_version
                    FROM scam_blacklist
                    WHERE blacklist_version = %(blacklist_version)s
                    ORDER BY wallet_address, blacklist_version
                    """,
                    {"blacklist_version": blacklist_version},
                    fetch="all",
                )
                or []
            )
            provenance_rows = (
                await self.core._execute_query_async(
                    """
                    SELECT
                        wallet_address,
                        source_seed_wallet,
                        hop_distance,
                        propagation_direction,
                        blacklist_version
                    FROM scam_blacklist_provenance
                    WHERE blacklist_version = %(blacklist_version)s
                    ORDER BY
                        wallet_address,
                        source_seed_wallet,
                        hop_distance,
                        propagation_direction,
                        blacklist_version
                    """,
                    {"blacklist_version": blacklist_version},
                    fetch="all",
                )
                or []
            )
        except QueryError:
            raise
        except Exception as exc:
            raise QueryError(
                f"Blacklist deterministic hash fetch failed: {exc}"
            ) from exc

        digest = hashlib.sha256()
        digest.update(DETERMINISTIC_BLACKLIST_HASH_ALGORITHM.encode("utf-8"))
        digest.update(b"\n[scam_blacklist]\n")
        for row in membership_rows:
            digest.update(
                _stable_json_line(
                    {
                        "wallet_address": row.get("wallet_address"),
                        "blacklist_version": row.get("blacklist_version"),
                    }
                )
            )
        digest.update(b"\n[scam_blacklist_provenance]\n")
        for row in provenance_rows:
            digest.update(
                _stable_json_line(
                    {
                        "wallet_address": row.get("wallet_address"),
                        "source_seed_wallet": row.get("source_seed_wallet"),
                        "hop_distance": row.get("hop_distance"),
                        "propagation_direction": row.get("propagation_direction"),
                        "blacklist_version": row.get("blacklist_version"),
                    }
                )
            )
        return digest.hexdigest()

    async def create_blacklist_snapshot_from_current_rows(
        self,
        *,
        blacklist_version: str,
        builder_contract_version: str,
        source_artifact_uri: str | None = None,
        source_artifact_hash: str | None = None,
        status: BlacklistSnapshotStatus = "active",
    ) -> BlacklistSnapshotManifest:
        """Store a manifest row using the deterministic row-hash fallback.

        Args:
            blacklist_version: Blacklist version to snapshot.
            builder_contract_version: Builder/hash contract version.
            source_artifact_uri: Optional artifact URI.
            source_artifact_hash: Optional artifact hash.
            status: Snapshot lifecycle status.

        Returns:
            Inserted or existing manifest row.

        Raises:
            QueryError: On database errors.
        """
        snapshot_hash = await self.compute_deterministic_blacklist_snapshot_hash(
            blacklist_version=blacklist_version
        )
        query = """
            WITH counts AS (
                SELECT
                    (
                        SELECT COUNT(*)::integer
                        FROM scam_blacklist
                        WHERE blacklist_version = %(blacklist_version)s
                    ) AS member_count,
                    (
                        SELECT COUNT(*)::integer
                        FROM scam_blacklist_provenance
                        WHERE blacklist_version = %(blacklist_version)s
                    ) AS provenance_count,
                    (
                        SELECT COUNT(DISTINCT source_seed_wallet)::integer
                        FROM scam_blacklist_provenance
                        WHERE blacklist_version = %(blacklist_version)s
                    ) AS source_seed_count
            ),
            inserted AS (
                INSERT INTO scam_blacklist_snapshots (
                    blacklist_version,
                    blacklist_snapshot_hash,
                    hash_algorithm,
                    member_count,
                    provenance_count,
                    source_seed_count,
                    built_at,
                    builder_contract_version,
                    source_artifact_uri,
                    source_artifact_hash,
                    status
                )
                SELECT
                    %(blacklist_version)s,
                    %(blacklist_snapshot_hash)s,
                    %(hash_algorithm)s,
                    member_count,
                    provenance_count,
                    source_seed_count,
                    NOW(),
                    %(builder_contract_version)s,
                    %(source_artifact_uri)s,
                    %(source_artifact_hash)s,
                    %(status)s
                FROM counts
                ON CONFLICT (blacklist_version, blacklist_snapshot_hash)
                DO UPDATE SET
                    source_artifact_uri = COALESCE(
                        EXCLUDED.source_artifact_uri,
                        scam_blacklist_snapshots.source_artifact_uri
                    ),
                    source_artifact_hash = COALESCE(
                        EXCLUDED.source_artifact_hash,
                        scam_blacklist_snapshots.source_artifact_hash
                    )
                RETURNING *
            )
            SELECT * FROM inserted
        """
        params = {
            "blacklist_version": blacklist_version,
            "blacklist_snapshot_hash": snapshot_hash,
            "hash_algorithm": DETERMINISTIC_BLACKLIST_HASH_ALGORITHM,
            "builder_contract_version": builder_contract_version,
            "source_artifact_uri": source_artifact_uri,
            "source_artifact_hash": source_artifact_hash,
            "status": status,
        }
        try:
            row = await self.core._execute_query_async(query, params, fetch="one")
        except QueryError:
            raise
        except Exception as exc:
            raise QueryError(
                f"Blacklist snapshot manifest insert failed: {exc}"
            ) from exc
        if row is None:
            raise QueryError("Blacklist snapshot manifest insert returned no row")
        return cast(BlacklistSnapshotManifest, dict(row))

    async def find_trigger_candidates(
        self,
        *,
        blacklist_version: str,
        blacklist_snapshot_hash: str,
        trigger_contract_version: str,
        probe_contract_version: str,
        service_wallet_set_version: str,
        program_allowlist: Sequence[str],
        trigger_min_init_sol_lamports: int,
        limit: int,
        active_pool_statuses: Sequence[str] = ACTIVE_POOL_STATUSES,
        accepted_validation_statuses: Sequence[str] = (
            ACCEPTED_DISCOVERY_VALIDATION_STATUSES
        ),
    ) -> list[CreatorFundingTriggerCandidate]:
        """Find post-discovery creator-funding candidates not yet enqueued.

        Args:
            blacklist_version: Active blacklist version.
            blacklist_snapshot_hash: Active immutable blacklist hash.
            trigger_contract_version: Candidate-selection contract version.
            probe_contract_version: Probe contract version.
            service_wallet_set_version: Service-wallet taxonomy version.
            program_allowlist: Allowed AMM program IDs.
            trigger_min_init_sol_lamports: Raw initial-amount floor.
            limit: Maximum candidates to return.
            active_pool_statuses: Pool statuses eligible for probing.
            accepted_validation_statuses: Discovery validation statuses accepted.

        Returns:
            Trigger candidates. Returns empty if the active manifest is missing.

        Raises:
            QueryError: On database errors.
        """
        if not program_allowlist or limit <= 0:
            return []
        if not await self.verify_active_blacklist_snapshot(
            blacklist_version=blacklist_version,
            blacklist_snapshot_hash=blacklist_snapshot_hash,
        ):
            return []

        query = """
            WITH earliest_discovery AS (
                SELECT DISTINCT ON (pdl.pool_id)
                    pdl.pool_id,
                    pdl.creator_wallet,
                    pdl.discovered_at,
                    pdl.discovery_slot,
                    pdl.program_id,
                    pdl.init_tx,
                    pdl.init_base_amount,
                    pdl.init_quote_amount,
                    pdl.validation_status
                FROM pool_discovery_log pdl
                WHERE pdl.creator_wallet IS NOT NULL
                  AND pdl.creator_wallet <> ''
                  AND pdl.validation_status = ANY(%(accepted_validation_statuses)s)
                  AND pdl.program_id = ANY(%(program_allowlist)s)
                ORDER BY pdl.pool_id, pdl.discovered_at ASC
            )
            SELECT
                p.pool_address,
                ed.creator_wallet,
                ed.discovered_at,
                ed.program_id,
                ed.init_tx,
                ed.init_base_amount,
                ed.init_quote_amount,
                ed.validation_status,
                'post_discovery_resource_floor' AS trigger_reason,
                jsonb_build_object(
                    'discovery_pool_id', ed.pool_id,
                    'discovery_slot', ed.discovery_slot,
                    'launch_time', ed.discovered_at,
                    'timestamp_source', 'pool_discovery_log.discovered_at',
                    'init_tx', ed.init_tx,
                    'trigger_min_init_sol_lamports', %(trigger_min_init_sol_lamports)s,
                    'init_base_amount', ed.init_base_amount,
                    'init_quote_amount', ed.init_quote_amount,
                    'trigger_contract_version', %(trigger_contract_version)s
                ) AS trigger_meta,
                100 AS priority
            FROM earliest_discovery ed
            JOIN pools p ON p.pool_address = ed.pool_id
            WHERE p.status = ANY(%(active_pool_statuses)s)
              AND COALESCE(ed.init_quote_amount, 0) >= %(trigger_min_init_sol_lamports)s
              AND NOT EXISTS (
                  SELECT 1
                  FROM creator_funding_probe_jobs existing
                  WHERE existing.pool_address = p.pool_address
                    AND existing.creator_wallet = ed.creator_wallet
                    AND existing.blacklist_version = %(blacklist_version)s
                    AND existing.blacklist_snapshot_hash = %(blacklist_snapshot_hash)s
                    AND existing.trigger_contract_version = %(trigger_contract_version)s
                    AND existing.probe_contract_version = %(probe_contract_version)s
                    AND existing.service_wallet_set_version = %(service_wallet_set_version)s
              )
            ORDER BY ed.discovered_at ASC
            LIMIT %(limit)s
        """
        params = {
            "blacklist_version": blacklist_version,
            "blacklist_snapshot_hash": blacklist_snapshot_hash,
            "trigger_contract_version": trigger_contract_version,
            "probe_contract_version": probe_contract_version,
            "service_wallet_set_version": service_wallet_set_version,
            "program_allowlist": list(program_allowlist),
            "trigger_min_init_sol_lamports": trigger_min_init_sol_lamports,
            "active_pool_statuses": list(active_pool_statuses),
            "accepted_validation_statuses": list(accepted_validation_statuses),
            "limit": limit,
        }
        try:
            rows = await self.core._execute_query_async(query, params, fetch="all")
        except QueryError:
            raise
        except Exception as exc:
            raise QueryError(
                f"Creator-funding trigger candidate query failed: {exc}"
            ) from exc

        return [_row_to_trigger_candidate(row) for row in rows or []]

    async def count_trigger_candidates(
        self,
        *,
        blacklist_version: str,
        blacklist_snapshot_hash: str,
        trigger_contract_version: str,
        probe_contract_version: str,
        service_wallet_set_version: str,
        program_allowlist: Sequence[str],
        trigger_min_init_sol_lamports: int,
        active_pool_statuses: Sequence[str] = ACTIVE_POOL_STATUSES,
        accepted_validation_statuses: Sequence[str] = (
            ACCEPTED_DISCOVERY_VALIDATION_STATUSES
        ),
    ) -> int:
        """Count post-discovery creator-funding candidates not yet enqueued.

        This is the same trigger predicate used by `find_trigger_candidates`,
        without the sample `LIMIT`.

        Args:
            blacklist_version: Active blacklist version.
            blacklist_snapshot_hash: Active immutable blacklist hash.
            trigger_contract_version: Candidate-selection contract version.
            probe_contract_version: Probe contract version.
            service_wallet_set_version: Service-wallet taxonomy version.
            program_allowlist: Allowed AMM program IDs.
            trigger_min_init_sol_lamports: Raw initial-amount floor.
            active_pool_statuses: Pool statuses eligible for probing.
            accepted_validation_statuses: Discovery validation statuses accepted.

        Returns:
            Count of un-enqueued trigger candidates. Returns zero if the active
            manifest is missing.

        Raises:
            QueryError: On database errors.
        """
        if not program_allowlist:
            return 0
        if not await self.verify_active_blacklist_snapshot(
            blacklist_version=blacklist_version,
            blacklist_snapshot_hash=blacklist_snapshot_hash,
        ):
            return 0

        query = """
            WITH earliest_discovery AS (
                SELECT DISTINCT ON (pdl.pool_id)
                    pdl.pool_id,
                    pdl.creator_wallet,
                    pdl.discovered_at,
                    pdl.program_id,
                    pdl.init_quote_amount,
                    pdl.validation_status
                FROM pool_discovery_log pdl
                WHERE pdl.creator_wallet IS NOT NULL
                  AND pdl.creator_wallet <> ''
                  AND pdl.validation_status = ANY(%(accepted_validation_statuses)s)
                  AND pdl.program_id = ANY(%(program_allowlist)s)
                ORDER BY pdl.pool_id, pdl.discovered_at ASC
            )
            SELECT COUNT(*)::integer AS candidate_count
            FROM earliest_discovery ed
            JOIN pools p ON p.pool_address = ed.pool_id
            WHERE p.status = ANY(%(active_pool_statuses)s)
              AND COALESCE(ed.init_quote_amount, 0) >= %(trigger_min_init_sol_lamports)s
              AND NOT EXISTS (
                  SELECT 1
                  FROM creator_funding_probe_jobs existing
                  WHERE existing.pool_address = p.pool_address
                    AND existing.creator_wallet = ed.creator_wallet
                    AND existing.blacklist_version = %(blacklist_version)s
                    AND existing.blacklist_snapshot_hash = %(blacklist_snapshot_hash)s
                    AND existing.trigger_contract_version = %(trigger_contract_version)s
                    AND existing.probe_contract_version = %(probe_contract_version)s
                    AND existing.service_wallet_set_version = %(service_wallet_set_version)s
              )
        """
        params = {
            "blacklist_version": blacklist_version,
            "blacklist_snapshot_hash": blacklist_snapshot_hash,
            "trigger_contract_version": trigger_contract_version,
            "probe_contract_version": probe_contract_version,
            "service_wallet_set_version": service_wallet_set_version,
            "program_allowlist": list(program_allowlist),
            "trigger_min_init_sol_lamports": trigger_min_init_sol_lamports,
            "active_pool_statuses": list(active_pool_statuses),
            "accepted_validation_statuses": list(accepted_validation_statuses),
        }
        try:
            row = await self.core._execute_query_async(query, params, fetch="one")
        except QueryError:
            raise
        except Exception as exc:
            raise QueryError(
                f"Creator-funding trigger candidate count failed: {exc}"
            ) from exc

        if row is None:
            return 0
        return int(row.get("candidate_count", 0))

    async def explain_trigger_candidates(
        self,
        *,
        program_allowlist: Sequence[str],
        trigger_min_init_sol_lamports: int,
        limit: int,
        active_pool_statuses: Sequence[str] = ACTIVE_POOL_STATUSES,
        accepted_validation_statuses: Sequence[str] = (
            ACCEPTED_DISCOVERY_VALIDATION_STATUSES
        ),
    ) -> list[Mapping[str, Any]]:
        """Run EXPLAIN for the trigger query shape.

        Args:
            program_allowlist: Allowed AMM program IDs.
            trigger_min_init_sol_lamports: Raw initial-amount floor.
            limit: Maximum candidates in the explained query.
            active_pool_statuses: Pool statuses eligible for probing.
            accepted_validation_statuses: Discovery validation statuses accepted.

        Returns:
            EXPLAIN rows from PostgreSQL.
        """
        query = """
            EXPLAIN
            WITH earliest_discovery AS (
                SELECT DISTINCT ON (pdl.pool_id)
                    pdl.pool_id,
                    pdl.creator_wallet,
                    pdl.discovered_at,
                    pdl.program_id,
                    pdl.init_base_amount,
                    pdl.init_quote_amount,
                    pdl.validation_status
                FROM pool_discovery_log pdl
                WHERE pdl.creator_wallet IS NOT NULL
                  AND pdl.creator_wallet <> ''
                  AND pdl.validation_status = ANY(%(accepted_validation_statuses)s)
                  AND pdl.program_id = ANY(%(program_allowlist)s)
                ORDER BY pdl.pool_id, pdl.discovered_at ASC
            )
            SELECT p.pool_address
            FROM earliest_discovery ed
            JOIN pools p ON p.pool_address = ed.pool_id
            WHERE p.status = ANY(%(active_pool_statuses)s)
              AND COALESCE(ed.init_quote_amount, 0) >= %(trigger_min_init_sol_lamports)s
            ORDER BY ed.discovered_at ASC
            LIMIT %(limit)s
        """
        params = {
            "program_allowlist": list(program_allowlist),
            "trigger_min_init_sol_lamports": trigger_min_init_sol_lamports,
            "active_pool_statuses": list(active_pool_statuses),
            "accepted_validation_statuses": list(accepted_validation_statuses),
            "limit": limit,
        }
        try:
            return (
                await self.core._execute_query_async(query, params, fetch="all") or []
            )
        except QueryError:
            raise
        except Exception as exc:
            raise QueryError(f"Creator-funding trigger EXPLAIN failed: {exc}") from exc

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
        """Idempotently enqueue candidate jobs under the full probe identity.

        Args:
            candidates: Trigger candidates to enqueue.
            blacklist_version: Active blacklist version.
            blacklist_snapshot_hash: Active immutable blacklist hash.
            trigger_contract_version: Candidate-selection contract version.
            probe_contract_version: Probe contract version.
            service_wallet_set_version: Service-wallet taxonomy version.
            max_attempts: Maximum job attempts.

        Returns:
            Inserted or existing job rows. Returns empty on missing active manifest.
        """
        if not candidates:
            return []
        if not await self.verify_active_blacklist_snapshot(
            blacklist_version=blacklist_version,
            blacklist_snapshot_hash=blacklist_snapshot_hash,
        ):
            return []

        jobs: list[CreatorFundingProbeJob] = []
        for candidate in candidates:
            jobs.append(
                await self._enqueue_candidate(
                    candidate=candidate,
                    blacklist_version=blacklist_version,
                    blacklist_snapshot_hash=blacklist_snapshot_hash,
                    trigger_contract_version=trigger_contract_version,
                    probe_contract_version=probe_contract_version,
                    service_wallet_set_version=service_wallet_set_version,
                    max_attempts=max_attempts,
                )
            )
        return jobs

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
        """Claim queued or stale creator-funding jobs with row locks.

        Args:
            worker_id: Runner worker identifier.
            blacklist_version: Active blacklist version.
            blacklist_snapshot_hash: Active immutable blacklist hash.
            trigger_contract_version: Candidate-selection contract version.
            probe_contract_version: Probe contract version.
            service_wallet_set_version: Service-wallet taxonomy version.
            limit: Maximum jobs to claim.
            lock_ttl_seconds: Running lock TTL before reclaim.

        Returns:
            Claimed running jobs. Returns empty on missing active manifest.
        """
        if limit <= 0:
            return []
        if not await self.verify_active_blacklist_snapshot(
            blacklist_version=blacklist_version,
            blacklist_snapshot_hash=blacklist_snapshot_hash,
        ):
            return []

        query = """
            WITH claimable AS (
                SELECT job_id
                FROM creator_funding_probe_jobs
                WHERE blacklist_version = %(blacklist_version)s
                  AND blacklist_snapshot_hash = %(blacklist_snapshot_hash)s
                  AND trigger_contract_version = %(trigger_contract_version)s
                  AND probe_contract_version = %(probe_contract_version)s
                  AND service_wallet_set_version = %(service_wallet_set_version)s
                  AND attempt_count < max_attempts
                  AND (
                      job_status = 'queued'
                      OR (
                          job_status = 'running'
                          AND locked_at < NOW() - (
                              %(lock_ttl_seconds)s * INTERVAL '1 second'
                          )
                      )
                  )
                ORDER BY priority ASC, created_at ASC
                LIMIT %(limit)s
                FOR UPDATE SKIP LOCKED
            )
            UPDATE creator_funding_probe_jobs job
            SET job_status = 'running',
                locked_by = %(worker_id)s,
                locked_at = NOW(),
                attempt_count = job.attempt_count + 1,
                last_error = NULL,
                updated_at = NOW(),
                finished_at = NULL
            FROM claimable
            WHERE job.job_id = claimable.job_id
            RETURNING job.*
        """
        params = {
            "worker_id": worker_id,
            "blacklist_version": blacklist_version,
            "blacklist_snapshot_hash": blacklist_snapshot_hash,
            "trigger_contract_version": trigger_contract_version,
            "probe_contract_version": probe_contract_version,
            "service_wallet_set_version": service_wallet_set_version,
            "limit": limit,
            "lock_ttl_seconds": lock_ttl_seconds,
        }
        try:
            rows = await self.core._execute_query_async(query, params, fetch="all")
        except QueryError:
            raise
        except Exception as exc:
            raise QueryError(f"Creator-funding job claim failed: {exc}") from exc

        return [_row_to_job(row) for row in rows or []]

    async def mark_job_running(
        self,
        *,
        job_id: int,
        worker_id: str,
        blacklist_version: str,
        blacklist_snapshot_hash: str,
        trigger_contract_version: str,
        probe_contract_version: str,
        service_wallet_set_version: str,
    ) -> CreatorFundingProbeJob | None:
        """Mark one queued job as running.

        Args:
            job_id: Job identifier.
            worker_id: Runner worker identifier.
            blacklist_version: Active blacklist version.
            blacklist_snapshot_hash: Active immutable blacklist hash.
            trigger_contract_version: Candidate-selection contract version.
            probe_contract_version: Probe contract version.
            service_wallet_set_version: Service-wallet taxonomy version.

        Returns:
            Running job row when the transition succeeds, otherwise `None`.
        """
        if not await self.verify_active_blacklist_snapshot(
            blacklist_version=blacklist_version,
            blacklist_snapshot_hash=blacklist_snapshot_hash,
        ):
            return None

        query = """
            UPDATE creator_funding_probe_jobs
            SET job_status = 'running',
                locked_by = %(worker_id)s,
                locked_at = NOW(),
                attempt_count = attempt_count + 1,
                updated_at = NOW(),
                finished_at = NULL
            WHERE job_id = %(job_id)s
              AND job_status = 'queued'
              AND attempt_count < max_attempts
              AND blacklist_version = %(blacklist_version)s
              AND blacklist_snapshot_hash = %(blacklist_snapshot_hash)s
              AND trigger_contract_version = %(trigger_contract_version)s
              AND probe_contract_version = %(probe_contract_version)s
              AND service_wallet_set_version = %(service_wallet_set_version)s
            RETURNING *
        """
        params = {
            "job_id": job_id,
            "worker_id": worker_id,
            "blacklist_version": blacklist_version,
            "blacklist_snapshot_hash": blacklist_snapshot_hash,
            "trigger_contract_version": trigger_contract_version,
            "probe_contract_version": probe_contract_version,
            "service_wallet_set_version": service_wallet_set_version,
        }
        try:
            row = await self.core._execute_query_async(query, params, fetch="one")
        except QueryError:
            raise
        except Exception as exc:
            raise QueryError(f"Creator-funding mark running failed: {exc}") from exc
        return _row_to_job(row) if row is not None else None

    async def store_probe_result(
        self,
        *,
        result: CreatorFundingProbeResult,
        edges: Sequence[CreatorFundingEdge],
        locked_by: str | None = None,
    ) -> CreatorFundingStoredResult:
        """Persist a probe result, edges, and terminal job state transactionally.

        Args:
            result: Probe result contract.
            edges: Edge proof rows for the result.
            locked_by: Worker lock owner required when the result closes a job.

        Returns:
            Stored current result row.

        Raises:
            CreatorFundingContractError: If the result violates tier/action rules.
            QueryError: On database errors.
        """
        _validate_result_contract(result, edges=edges)
        job_id = result.get("job_id")
        if job_id is not None and locked_by is None:
            raise CreatorFundingContractError(
                "locked_by is required when storing a job-backed creator-funding result"
            )
        snapshot = await self.get_active_blacklist_snapshot(
            blacklist_version=result["blacklist_version"],
            blacklist_snapshot_hash=result["blacklist_snapshot_hash"],
        )
        if snapshot is None:
            raise CreatorFundingContractError(
                "Active blacklist snapshot is required before storing creator-funding result"
            )
        result_to_store = _result_with_manifest_snapshot(result, snapshot)
        terminal_status = _RUN_STATUS_TO_JOB_STATUS[result["run_status"]]
        try:
            async with self.core.transaction_session() as session:
                stored_result = await self._insert_current_result(
                    result=result_to_store,
                    session=session,
                )
                await self._insert_edges(
                    result_id=stored_result["result_id"],
                    edges=edges,
                    session=session,
                )
                if job_id is not None:
                    await self._mark_job_terminal(
                        job_id=job_id,
                        status=terminal_status,
                        locked_by=locked_by or "",
                        attempt_number=result["attempt_number"],
                        last_error=(
                            result.get("action_reason")
                            if terminal_status == "failed"
                            else None
                        ),
                        session=session,
                    )
                return stored_result
        except CreatorFundingContractError:
            raise
        except QueryError:
            raise
        except Exception as exc:
            raise QueryError(
                f"Creator-funding result persistence failed: {exc}"
            ) from exc

    async def store_policy_reevaluation(
        self,
        *,
        source_result_id: int,
        result: CreatorFundingProbeResult,
    ) -> CreatorFundingStoredResult:
        """Persist a policy-only re-evaluation and copy existing edge proof.

        Args:
            source_result_id: Previous result whose normalized edges are reused.
            result: New result row under the new policy contract.

        Returns:
            Stored current policy re-evaluation result.
        """
        policy_result: CreatorFundingProbeResult = {
            **result,
            "evaluation_kind": "policy_reeval",
        }
        _validate_result_contract(policy_result)
        snapshot = await self.get_active_blacklist_snapshot(
            blacklist_version=policy_result["blacklist_version"],
            blacklist_snapshot_hash=policy_result["blacklist_snapshot_hash"],
        )
        if snapshot is None:
            raise CreatorFundingContractError(
                "Active blacklist snapshot is required before policy re-evaluation"
            )
        policy_result_to_store = _result_with_manifest_snapshot(policy_result, snapshot)
        try:
            async with self.core.transaction_session() as session:
                source_result = await self._get_policy_reeval_source_result(
                    source_result_id=source_result_id,
                    result=policy_result_to_store,
                    session=session,
                )
                _validate_policy_reeval_source_identity(
                    source_result=source_result,
                    result=policy_result_to_store,
                )
                if bool(policy_result_to_store.get("policy_action_ready", False)):
                    has_material_edge = await self._source_result_has_material_edge(
                        source_result_id=source_result_id,
                        result=policy_result_to_store,
                        session=session,
                    )
                    if not has_material_edge:
                        raise CreatorFundingContractError(
                            "Policy re-evaluation action readiness requires source material edge proof"
                        )
                stored_result = await self._insert_current_result(
                    result=policy_result_to_store,
                    session=session,
                )
                await self.core._execute_query_async(
                    """
                    INSERT INTO creator_funding_risk_edges (
                        result_id,
                        edge_index,
                        path_id,
                        path_index,
                        observed_wallet,
                        pivot_wallet,
                        from_wallet,
                        to_wallet,
                        counterparty_wallet,
                        direction_relative_to_creator,
                        graph_direction,
                        hop_distance,
                        amount_lamports,
                        signature,
                        slot,
                        block_time,
                        mint,
                        symbol,
                        is_service_wallet,
                        matched_blacklist_wallet,
                        matched_source_seed_wallet,
                        edge_meta
                    )
                    SELECT
                        %(new_result_id)s,
                        edge_index,
                        path_id,
                        path_index,
                        observed_wallet,
                        pivot_wallet,
                        from_wallet,
                        to_wallet,
                        counterparty_wallet,
                        direction_relative_to_creator,
                        graph_direction,
                        hop_distance,
                        amount_lamports,
                        signature,
                        slot,
                        block_time,
                        mint,
                        symbol,
                        is_service_wallet,
                        matched_blacklist_wallet,
                        matched_source_seed_wallet,
                        edge_meta
                    FROM creator_funding_risk_edges
                    WHERE result_id = %(source_result_id)s
                    ORDER BY edge_index
                    """,
                    {
                        "new_result_id": stored_result["result_id"],
                        "source_result_id": source_result_id,
                    },
                    session=session,
                )
                return stored_result
        except CreatorFundingContractError:
            raise
        except QueryError:
            raise
        except Exception as exc:
            raise QueryError(
                f"Creator-funding policy re-evaluation persistence failed: {exc}"
            ) from exc

    async def get_current_result_for_pool(
        self,
        *,
        pool_address: str,
        creator_wallet: str,
        blacklist_version: str,
        blacklist_snapshot_hash: str,
        trigger_contract_version: str,
        probe_contract_version: str,
        policy_contract_version: str,
        service_wallet_set_version: str,
    ) -> CreatorFundingStoredResult | None:
        """Fetch the current result for a pool under the full decision identity.

        Args:
            pool_address: Pool address.
            creator_wallet: Creator wallet.
            blacklist_version: Blacklist version.
            blacklist_snapshot_hash: Immutable blacklist snapshot hash.
            trigger_contract_version: Trigger contract version.
            probe_contract_version: Probe contract version.
            policy_contract_version: Policy contract version.
            service_wallet_set_version: Service-wallet taxonomy version.

        Returns:
            Current result row or `None`.
        """
        query = """
            SELECT *
            FROM creator_funding_risk_results
            WHERE pool_address = %(pool_address)s
              AND creator_wallet = %(creator_wallet)s
              AND blacklist_version = %(blacklist_version)s
              AND blacklist_snapshot_hash = %(blacklist_snapshot_hash)s
              AND trigger_contract_version = %(trigger_contract_version)s
              AND probe_contract_version = %(probe_contract_version)s
              AND policy_contract_version = %(policy_contract_version)s
              AND service_wallet_set_version = %(service_wallet_set_version)s
              AND is_current = TRUE
            LIMIT 1
        """
        params = {
            "pool_address": pool_address,
            "creator_wallet": creator_wallet,
            "blacklist_version": blacklist_version,
            "blacklist_snapshot_hash": blacklist_snapshot_hash,
            "trigger_contract_version": trigger_contract_version,
            "probe_contract_version": probe_contract_version,
            "policy_contract_version": policy_contract_version,
            "service_wallet_set_version": service_wallet_set_version,
        }
        try:
            row = await self.core._execute_query_async(query, params, fetch="one")
        except QueryError:
            raise
        except Exception as exc:
            raise QueryError(
                f"Creator-funding current result lookup failed: {exc}"
            ) from exc
        return cast(CreatorFundingStoredResult, dict(row)) if row is not None else None

    async def get_policy_action_ready_results(
        self,
        *,
        blacklist_version: str,
        blacklist_snapshot_hash: str,
        trigger_contract_version: str,
        probe_contract_version: str,
        policy_contract_version: str,
        service_wallet_set_version: str,
        limit: int,
    ) -> list[CreatorFundingPolicyActionReadyResult]:
        """Return policy-ready results for later reaper live-eligibility checks.

        This method intentionally excludes live pool eligibility; reaper WS3 owns
        pool status, reference-pool, open-position, dry-run, and mutation guards.

        Args:
            blacklist_version: Active blacklist version.
            blacklist_snapshot_hash: Active immutable blacklist hash.
            trigger_contract_version: Trigger contract version.
            probe_contract_version: Probe contract version.
            policy_contract_version: Policy contract version.
            service_wallet_set_version: Service-wallet taxonomy version.
            limit: Maximum results to return.

        Returns:
            Policy-action-ready result rows. Returns empty on hash mismatch.
        """
        if limit <= 0:
            return []
        if not await self.verify_active_blacklist_snapshot(
            blacklist_version=blacklist_version,
            blacklist_snapshot_hash=blacklist_snapshot_hash,
        ):
            return []

        query = """
            SELECT
                r.result_id,
                r.job_id,
                r.pool_address,
                r.creator_wallet,
                r.blacklist_version,
                r.blacklist_snapshot_hash,
                r.trigger_contract_version,
                r.probe_contract_version,
                r.policy_contract_version,
                r.service_wallet_set_version,
                r.risk_tier,
                r.action_reason,
                r.matched_wallet,
                r.source_seed_wallet,
                r.min_hop_distance,
                r.max_observed_amount_lamports,
                r.material_edge_signature,
                r.material_edge_slot,
                r.material_edge_block_time,
                r.finished_at
            FROM creator_funding_risk_results r
            WHERE r.is_current = TRUE
              AND r.policy_action_ready = TRUE
              AND r.run_status = 'completed'
              AND r.probe_coverage_complete = TRUE
              AND r.pre_launch_only = TRUE
              AND r.provider_partial = FALSE
              AND r.budget_exhausted = FALSE
              AND r.service_wallet_path = FALSE
              AND r.service_wallet_classification_complete = TRUE
              AND r.direct_inbound_blacklist_hit = TRUE
              AND r.matched_wallet IS NOT NULL
              AND r.min_hop_distance = 1
              AND r.max_observed_amount_lamports IS NOT NULL
              AND r.material_edge_signature IS NOT NULL
              AND r.material_edge_slot IS NOT NULL
              AND r.material_edge_block_time IS NOT NULL
              AND r.blacklist_version = %(blacklist_version)s
              AND r.blacklist_snapshot_hash = %(blacklist_snapshot_hash)s
              AND r.trigger_contract_version = %(trigger_contract_version)s
              AND r.probe_contract_version = %(probe_contract_version)s
              AND r.policy_contract_version = %(policy_contract_version)s
              AND r.service_wallet_set_version = %(service_wallet_set_version)s
              AND EXISTS (
                  SELECT 1
                  FROM scam_blacklist_snapshots s
                  WHERE s.blacklist_version = r.blacklist_version
                    AND s.blacklist_snapshot_hash = r.blacklist_snapshot_hash
                    AND s.status = 'active'
              )
              AND EXISTS (
                  SELECT 1
                  FROM creator_funding_risk_edges e
                  WHERE e.result_id = r.result_id
                    AND e.counterparty_wallet = r.matched_wallet
                    AND e.direction_relative_to_creator = 'inbound'
                    AND e.graph_direction = 'inbound_upstream'
                    AND e.hop_distance = r.min_hop_distance
                    AND e.matched_blacklist_wallet = TRUE
                    AND COALESCE(e.is_service_wallet, FALSE) = FALSE
                    AND e.signature = r.material_edge_signature
                    AND e.slot = r.material_edge_slot
                    AND e.block_time = r.material_edge_block_time
                    AND e.amount_lamports = r.max_observed_amount_lamports
              )
            ORDER BY r.finished_at ASC
            LIMIT %(limit)s
        """
        params = {
            "blacklist_version": blacklist_version,
            "blacklist_snapshot_hash": blacklist_snapshot_hash,
            "trigger_contract_version": trigger_contract_version,
            "probe_contract_version": probe_contract_version,
            "policy_contract_version": policy_contract_version,
            "service_wallet_set_version": service_wallet_set_version,
            "limit": limit,
        }
        try:
            rows = await self.core._execute_query_async(query, params, fetch="all")
        except QueryError:
            raise
        except Exception as exc:
            raise QueryError(
                f"Creator-funding policy-action-ready query failed: {exc}"
            ) from exc

        return [
            cast(CreatorFundingPolicyActionReadyResult, dict(row)) for row in rows or []
        ]

    async def _enqueue_candidate(
        self,
        *,
        candidate: CreatorFundingTriggerCandidate,
        blacklist_version: str,
        blacklist_snapshot_hash: str,
        trigger_contract_version: str,
        probe_contract_version: str,
        service_wallet_set_version: str,
        max_attempts: int,
    ) -> CreatorFundingProbeJob:
        query = """
            INSERT INTO creator_funding_probe_jobs (
                pool_address,
                creator_wallet,
                blacklist_version,
                blacklist_snapshot_hash,
                probe_contract_version,
                trigger_contract_version,
                service_wallet_set_version,
                trigger_reason,
                trigger_meta,
                priority,
                job_status,
                max_attempts
            ) VALUES (
                %(pool_address)s,
                %(creator_wallet)s,
                %(blacklist_version)s,
                %(blacklist_snapshot_hash)s,
                %(probe_contract_version)s,
                %(trigger_contract_version)s,
                %(service_wallet_set_version)s,
                %(trigger_reason)s,
                %(trigger_meta)s::jsonb,
                %(priority)s,
                'queued',
                %(max_attempts)s
            )
            ON CONFLICT (
                pool_address,
                creator_wallet,
                blacklist_version,
                blacklist_snapshot_hash,
                trigger_contract_version,
                probe_contract_version,
                service_wallet_set_version
            )
            DO UPDATE SET updated_at = creator_funding_probe_jobs.updated_at
            RETURNING *
        """
        params = {
            "pool_address": candidate["pool_address"],
            "creator_wallet": candidate["creator_wallet"],
            "blacklist_version": blacklist_version,
            "blacklist_snapshot_hash": blacklist_snapshot_hash,
            "probe_contract_version": probe_contract_version,
            "trigger_contract_version": trigger_contract_version,
            "service_wallet_set_version": service_wallet_set_version,
            "trigger_reason": candidate["trigger_reason"],
            "trigger_meta": json.dumps(candidate.get("trigger_meta") or {}),
            "priority": int(candidate.get("priority", 100)),
            "max_attempts": max_attempts,
        }
        try:
            row = await self.core._execute_query_async(query, params, fetch="one")
        except QueryError:
            raise
        except Exception as exc:
            raise QueryError(f"Creator-funding job enqueue failed: {exc}") from exc
        if row is None:
            raise QueryError("Creator-funding job enqueue returned no row")
        return _row_to_job(row)

    async def _insert_current_result(
        self,
        *,
        result: CreatorFundingProbeResult,
        session: Any,
    ) -> CreatorFundingStoredResult:
        current_identity = {
            "pool_address": result["pool_address"],
            "creator_wallet": result["creator_wallet"],
            "blacklist_version": result["blacklist_version"],
            "blacklist_snapshot_hash": result["blacklist_snapshot_hash"],
            "trigger_contract_version": result["trigger_contract_version"],
            "probe_contract_version": result["probe_contract_version"],
            "policy_contract_version": result["policy_contract_version"],
            "service_wallet_set_version": result["service_wallet_set_version"],
        }
        await self.core._execute_query_async(
            """
            UPDATE creator_funding_risk_results
            SET is_current = FALSE
            WHERE is_current = TRUE
              AND pool_address = %(pool_address)s
              AND creator_wallet = %(creator_wallet)s
              AND blacklist_version = %(blacklist_version)s
              AND blacklist_snapshot_hash = %(blacklist_snapshot_hash)s
              AND trigger_contract_version = %(trigger_contract_version)s
              AND probe_contract_version = %(probe_contract_version)s
              AND policy_contract_version = %(policy_contract_version)s
              AND service_wallet_set_version = %(service_wallet_set_version)s
            """,
            current_identity,
            session=session,
        )

        insert_params = _result_insert_params(result)
        row = await self.core._execute_query_async(
            """
            INSERT INTO creator_funding_risk_results (
                job_id,
                pool_address,
                creator_wallet,
                blacklist_version,
                blacklist_snapshot_hash,
                blacklist_member_count,
                blacklist_source_count,
                blacklist_built_at,
                trigger_contract_version,
                probe_contract_version,
                policy_contract_version,
                service_wallet_set_version,
                attempt_number,
                decision_sequence,
                evaluation_kind,
                is_current,
                run_status,
                risk_tier,
                policy_action_ready,
                action_reason,
                direct_inbound_blacklist_hit,
                multi_hop_inbound_blacklist_hit,
                service_wallet_path,
                service_wallet_classification_complete,
                provider_partial,
                budget_exhausted,
                probe_coverage_complete,
                pre_launch_only,
                matched_wallet,
                source_seed_wallet,
                min_hop_distance,
                max_observed_amount_lamports,
                material_edge_signature,
                material_edge_slot,
                material_edge_block_time,
                coverage_start_time,
                coverage_end_time,
                oldest_seen_block_time,
                newest_seen_block_time,
                pages_fetched,
                wallets_scanned,
                skipped_wallet_count,
                started_at,
                finished_at,
                meta
            ) VALUES (
                %(job_id)s,
                %(pool_address)s,
                %(creator_wallet)s,
                %(blacklist_version)s,
                %(blacklist_snapshot_hash)s,
                %(blacklist_member_count)s,
                %(blacklist_source_count)s,
                %(blacklist_built_at)s,
                %(trigger_contract_version)s,
                %(probe_contract_version)s,
                %(policy_contract_version)s,
                %(service_wallet_set_version)s,
                %(attempt_number)s,
                %(decision_sequence)s,
                %(evaluation_kind)s,
                TRUE,
                %(run_status)s,
                %(risk_tier)s,
                %(policy_action_ready)s,
                %(action_reason)s,
                %(direct_inbound_blacklist_hit)s,
                %(multi_hop_inbound_blacklist_hit)s,
                %(service_wallet_path)s,
                %(service_wallet_classification_complete)s,
                %(provider_partial)s,
                %(budget_exhausted)s,
                %(probe_coverage_complete)s,
                %(pre_launch_only)s,
                %(matched_wallet)s,
                %(source_seed_wallet)s,
                %(min_hop_distance)s,
                %(max_observed_amount_lamports)s,
                %(material_edge_signature)s,
                %(material_edge_slot)s,
                %(material_edge_block_time)s,
                %(coverage_start_time)s,
                %(coverage_end_time)s,
                %(oldest_seen_block_time)s,
                %(newest_seen_block_time)s,
                %(pages_fetched)s,
                %(wallets_scanned)s,
                %(skipped_wallet_count)s,
                %(started_at)s,
                COALESCE(%(finished_at)s, NOW()),
                %(meta)s::jsonb
            )
            RETURNING *
            """,
            insert_params,
            fetch="one",
            session=session,
        )
        if row is None:
            raise QueryError("Creator-funding result insert returned no row")
        return cast(CreatorFundingStoredResult, dict(row))

    async def _insert_edges(
        self,
        *,
        result_id: int,
        edges: Sequence[CreatorFundingEdge],
        session: Any,
    ) -> None:
        for edge in edges:
            params = _edge_insert_params(result_id=result_id, edge=edge)
            await self.core._execute_query_async(
                """
                INSERT INTO creator_funding_risk_edges (
                    result_id,
                    edge_index,
                    path_id,
                    path_index,
                    observed_wallet,
                    pivot_wallet,
                    from_wallet,
                    to_wallet,
                    counterparty_wallet,
                    direction_relative_to_creator,
                    graph_direction,
                    hop_distance,
                    amount_lamports,
                    signature,
                    slot,
                    block_time,
                    mint,
                    symbol,
                    is_service_wallet,
                    matched_blacklist_wallet,
                    matched_source_seed_wallet,
                    edge_meta
                ) VALUES (
                    %(result_id)s,
                    %(edge_index)s,
                    %(path_id)s,
                    %(path_index)s,
                    %(observed_wallet)s,
                    %(pivot_wallet)s,
                    %(from_wallet)s,
                    %(to_wallet)s,
                    %(counterparty_wallet)s,
                    %(direction_relative_to_creator)s,
                    %(graph_direction)s,
                    %(hop_distance)s,
                    %(amount_lamports)s,
                    %(signature)s,
                    %(slot)s,
                    %(block_time)s,
                    %(mint)s,
                    %(symbol)s,
                    %(is_service_wallet)s,
                    %(matched_blacklist_wallet)s,
                    %(matched_source_seed_wallet)s,
                    %(edge_meta)s::jsonb
                )
                ON CONFLICT DO NOTHING
                """,
                params,
                session=session,
            )

    async def _mark_job_terminal(
        self,
        *,
        job_id: int,
        status: CreatorFundingJobStatus,
        locked_by: str,
        attempt_number: int,
        last_error: str | None,
        session: Any,
    ) -> None:
        row = await self.core._execute_query_async(
            """
            UPDATE creator_funding_probe_jobs
            SET job_status = %(status)s,
                locked_by = NULL,
                locked_at = NULL,
                last_error = %(last_error)s,
                updated_at = NOW(),
                finished_at = NOW()
            WHERE job_id = %(job_id)s
              AND job_status = 'running'
              AND locked_by = %(locked_by)s
              AND attempt_count = %(attempt_number)s
            RETURNING job_id
            """,
            {
                "job_id": job_id,
                "status": status,
                "locked_by": locked_by,
                "attempt_number": attempt_number,
                "last_error": last_error,
            },
            fetch="one",
            session=session,
        )
        if row is None:
            raise QueryError(
                "Creator-funding job terminal update failed lock/attempt guard"
            )

    async def _get_policy_reeval_source_result(
        self,
        *,
        source_result_id: int,
        result: CreatorFundingProbeResult,
        session: Any,
    ) -> Mapping[str, Any]:
        row = await self.core._execute_query_async(
            """
            SELECT
                result_id,
                pool_address,
                creator_wallet,
                blacklist_version,
                blacklist_snapshot_hash,
                trigger_contract_version,
                probe_contract_version,
                policy_contract_version,
                service_wallet_set_version
            FROM creator_funding_risk_results
            WHERE result_id = %(source_result_id)s
              AND pool_address = %(pool_address)s
              AND creator_wallet = %(creator_wallet)s
              AND blacklist_version = %(blacklist_version)s
              AND blacklist_snapshot_hash = %(blacklist_snapshot_hash)s
              AND trigger_contract_version = %(trigger_contract_version)s
              AND probe_contract_version = %(probe_contract_version)s
              AND service_wallet_set_version = %(service_wallet_set_version)s
            FOR SHARE
            """,
            {
                "source_result_id": source_result_id,
                "pool_address": result["pool_address"],
                "creator_wallet": result["creator_wallet"],
                "blacklist_version": result["blacklist_version"],
                "blacklist_snapshot_hash": result["blacklist_snapshot_hash"],
                "trigger_contract_version": result["trigger_contract_version"],
                "probe_contract_version": result["probe_contract_version"],
                "service_wallet_set_version": result["service_wallet_set_version"],
            },
            fetch="one",
            session=session,
        )
        if row is None:
            raise CreatorFundingContractError(
                "Policy re-evaluation source result does not match evidence identity"
            )
        return cast(Mapping[str, Any], row)

    async def _source_result_has_material_edge(
        self,
        *,
        source_result_id: int,
        result: CreatorFundingProbeResult,
        session: Any,
    ) -> bool:
        row = await self.core._execute_query_async(
            """
            SELECT 1
            FROM creator_funding_risk_edges
            WHERE result_id = %(source_result_id)s
              AND counterparty_wallet = %(matched_wallet)s
              AND direction_relative_to_creator = 'inbound'
              AND graph_direction = 'inbound_upstream'
              AND hop_distance = 1
              AND matched_blacklist_wallet = TRUE
              AND COALESCE(is_service_wallet, FALSE) = FALSE
              AND signature = %(material_edge_signature)s
              AND slot = %(material_edge_slot)s
              AND block_time = %(material_edge_block_time)s
              AND amount_lamports = %(max_observed_amount_lamports)s
            LIMIT 1
            """,
            {
                "source_result_id": source_result_id,
                "matched_wallet": result.get("matched_wallet"),
                "material_edge_signature": result.get("material_edge_signature"),
                "material_edge_slot": result.get("material_edge_slot"),
                "material_edge_block_time": result.get("material_edge_block_time"),
                "max_observed_amount_lamports": result.get(
                    "max_observed_amount_lamports"
                ),
            },
            fetch="one",
            session=session,
        )
        return row is not None


def _stable_json_line(payload: Mapping[str, object]) -> bytes:
    return (
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str) + "\n"
    ).encode("utf-8")


def _dedupe_wallets(wallets: Sequence[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    ordered: list[str] = []
    for wallet in wallets:
        cleaned = str(wallet).strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        ordered.append(cleaned)
    return tuple(ordered)


def _row_to_trigger_candidate(row: Mapping[str, Any]) -> CreatorFundingTriggerCandidate:
    trigger_meta = row.get("trigger_meta")
    if isinstance(trigger_meta, str):
        parsed_meta: dict[str, object] = json.loads(trigger_meta)
    elif isinstance(trigger_meta, dict):
        parsed_meta = dict(trigger_meta)
    else:
        parsed_meta = {}
    return {
        "pool_address": str(row["pool_address"]),
        "creator_wallet": str(row["creator_wallet"]),
        "discovered_at": row["discovered_at"],
        "program_id": str(row["program_id"]),
        "trigger_reason": str(row["trigger_reason"]),
        "trigger_meta": parsed_meta,
        "priority": int(row.get("priority", 100)),
        "init_base_amount": _optional_int(row.get("init_base_amount")),
        "init_quote_amount": _optional_int(row.get("init_quote_amount")),
        "validation_status": _optional_str(row.get("validation_status")),
        "init_tx": _optional_str(row.get("init_tx")),
    }


def _row_to_job(row: Mapping[str, Any]) -> CreatorFundingProbeJob:
    return cast(CreatorFundingProbeJob, dict(row))


def _result_with_manifest_snapshot(
    result: CreatorFundingProbeResult,
    snapshot: BlacklistSnapshotManifest,
) -> CreatorFundingProbeResult:
    patched: CreatorFundingProbeResult = {
        **result,
        "blacklist_member_count": snapshot["member_count"],
        "blacklist_source_count": snapshot["source_seed_count"],
        "blacklist_built_at": snapshot["built_at"],
    }
    return patched


def _validate_policy_reeval_source_identity(
    *,
    source_result: Mapping[str, Any],
    result: CreatorFundingProbeResult,
) -> None:
    evidence_identity_fields = (
        "pool_address",
        "creator_wallet",
        "blacklist_version",
        "blacklist_snapshot_hash",
        "trigger_contract_version",
        "probe_contract_version",
        "service_wallet_set_version",
    )
    result_map = cast(Mapping[str, Any], result)
    for field in evidence_identity_fields:
        if source_result.get(field) != result_map[field]:
            raise CreatorFundingContractError(
                "Policy re-evaluation can only reuse edges from the same evidence identity"
            )
    if (
        source_result.get("policy_contract_version")
        == result["policy_contract_version"]
    ):
        raise CreatorFundingContractError(
            "Policy re-evaluation requires a changed policy_contract_version"
        )


def _validate_result_contract(
    result: CreatorFundingProbeResult,
    *,
    edges: Sequence[CreatorFundingEdge] | None = None,
) -> None:
    run_status = result["run_status"]
    risk_tier = result["risk_tier"]
    if run_status in INCOMPLETE_CREATOR_FUNDING_RUN_STATUSES and risk_tier != "unknown":
        raise CreatorFundingContractError(
            "Incomplete creator-funding runs must persist risk_tier='unknown'"
        )
    if run_status == "completed" and risk_tier == "unknown":
        raise CreatorFundingContractError(
            "Completed creator-funding runs must not persist risk_tier='unknown'"
        )
    if risk_tier == "none":
        positive_evidence = (
            bool(result.get("direct_inbound_blacklist_hit", False))
            or bool(result.get("multi_hop_inbound_blacklist_hit", False))
            or bool(result.get("service_wallet_path", False))
        )
        clean_coverage = (
            run_status == "completed"
            and bool(result.get("probe_coverage_complete", False))
            and not bool(result.get("provider_partial", False))
            and not bool(result.get("budget_exhausted", False))
        )
        if positive_evidence or not clean_coverage:
            raise CreatorFundingContractError(
                "risk_tier='none' requires completed clean coverage with no positive evidence"
            )
    if bool(result.get("policy_action_ready", False)):
        missing_policy_condition = (
            run_status != "completed"
            or not bool(result.get("probe_coverage_complete", False))
            or not bool(result.get("pre_launch_only", True))
            or bool(result.get("provider_partial", False))
            or bool(result.get("budget_exhausted", False))
            or bool(result.get("service_wallet_path", False))
            or not bool(result.get("service_wallet_classification_complete", False))
            or not bool(result.get("direct_inbound_blacklist_hit", False))
            or result.get("matched_wallet") is None
            or result.get("min_hop_distance") != 1
            or result.get("max_observed_amount_lamports") is None
            or result.get("material_edge_signature") is None
            or result.get("material_edge_slot") is None
            or result.get("material_edge_block_time") is None
            or result.get("action_reason") is None
        )
        if missing_policy_condition:
            raise CreatorFundingContractError(
                "policy_action_ready requires completed direct-hop material edge proof"
            )
        if edges is not None and not _has_matching_material_action_edge(result, edges):
            raise CreatorFundingContractError(
                "policy_action_ready requires a matching material edge row"
            )


def _has_matching_material_action_edge(
    result: CreatorFundingProbeResult,
    edges: Sequence[CreatorFundingEdge],
) -> bool:
    for edge in edges:
        if (
            edge.get("counterparty_wallet") == result.get("matched_wallet")
            and edge.get("direction_relative_to_creator") == "inbound"
            and edge.get("graph_direction") == "inbound_upstream"
            and edge.get("hop_distance") == 1
            and bool(edge.get("matched_blacklist_wallet", False))
            and not bool(edge.get("is_service_wallet", False))
            and edge.get("signature") == result.get("material_edge_signature")
            and edge.get("slot") == result.get("material_edge_slot")
            and edge.get("block_time") == result.get("material_edge_block_time")
            and edge.get("amount_lamports")
            == result.get("max_observed_amount_lamports")
        ):
            return True
    return False


def _result_insert_params(result: CreatorFundingProbeResult) -> dict[str, object]:
    return {
        "job_id": result.get("job_id"),
        "pool_address": result["pool_address"],
        "creator_wallet": result["creator_wallet"],
        "blacklist_version": result["blacklist_version"],
        "blacklist_snapshot_hash": result["blacklist_snapshot_hash"],
        "blacklist_member_count": result.get("blacklist_member_count"),
        "blacklist_source_count": result.get("blacklist_source_count"),
        "blacklist_built_at": result.get("blacklist_built_at"),
        "trigger_contract_version": result["trigger_contract_version"],
        "probe_contract_version": result["probe_contract_version"],
        "policy_contract_version": result["policy_contract_version"],
        "service_wallet_set_version": result["service_wallet_set_version"],
        "attempt_number": result["attempt_number"],
        "decision_sequence": result.get("decision_sequence", 1),
        "evaluation_kind": result.get("evaluation_kind", "probe_run"),
        "run_status": result["run_status"],
        "risk_tier": result["risk_tier"],
        "policy_action_ready": result.get("policy_action_ready", False),
        "action_reason": result.get("action_reason"),
        "direct_inbound_blacklist_hit": result.get(
            "direct_inbound_blacklist_hit", False
        ),
        "multi_hop_inbound_blacklist_hit": result.get(
            "multi_hop_inbound_blacklist_hit", False
        ),
        "service_wallet_path": result.get("service_wallet_path", False),
        "service_wallet_classification_complete": result.get(
            "service_wallet_classification_complete", False
        ),
        "provider_partial": result.get("provider_partial", False),
        "budget_exhausted": result.get("budget_exhausted", False),
        "probe_coverage_complete": result.get("probe_coverage_complete", False),
        "pre_launch_only": result.get("pre_launch_only", True),
        "matched_wallet": result.get("matched_wallet"),
        "source_seed_wallet": result.get("source_seed_wallet"),
        "min_hop_distance": result.get("min_hop_distance"),
        "max_observed_amount_lamports": result.get("max_observed_amount_lamports"),
        "material_edge_signature": result.get("material_edge_signature"),
        "material_edge_slot": result.get("material_edge_slot"),
        "material_edge_block_time": result.get("material_edge_block_time"),
        "coverage_start_time": result.get("coverage_start_time"),
        "coverage_end_time": result.get("coverage_end_time"),
        "oldest_seen_block_time": result.get("oldest_seen_block_time"),
        "newest_seen_block_time": result.get("newest_seen_block_time"),
        "pages_fetched": result.get("pages_fetched", 0),
        "wallets_scanned": result.get("wallets_scanned", 0),
        "skipped_wallet_count": result.get("skipped_wallet_count", 0),
        "started_at": result.get("started_at"),
        "finished_at": result.get("finished_at"),
        "meta": json.dumps(result.get("meta") or {}),
    }


def _edge_insert_params(
    *,
    result_id: int,
    edge: CreatorFundingEdge,
) -> dict[str, object]:
    return {
        "result_id": result_id,
        "edge_index": edge["edge_index"],
        "path_id": edge["path_id"],
        "path_index": edge["path_index"],
        "observed_wallet": edge["observed_wallet"],
        "pivot_wallet": edge["pivot_wallet"],
        "from_wallet": edge["from_wallet"],
        "to_wallet": edge["to_wallet"],
        "counterparty_wallet": edge["counterparty_wallet"],
        "direction_relative_to_creator": edge["direction_relative_to_creator"],
        "graph_direction": edge["graph_direction"],
        "hop_distance": edge["hop_distance"],
        "amount_lamports": edge.get("amount_lamports"),
        "signature": edge.get("signature"),
        "slot": edge.get("slot"),
        "block_time": edge.get("block_time"),
        "mint": edge.get("mint"),
        "symbol": edge.get("symbol"),
        "is_service_wallet": edge.get("is_service_wallet", False),
        "matched_blacklist_wallet": edge.get("matched_blacklist_wallet", False),
        "matched_source_seed_wallet": edge.get("matched_source_seed_wallet"),
        "edge_meta": json.dumps(edge.get("edge_meta") or {}),
    }


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    return int(cast(Any, value))


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    return str(value)
