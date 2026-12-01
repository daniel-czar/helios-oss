# helios/database/reaper.py
"""Reaper (Undertaker) Data Access Layer.

Provides first-class, typed methods for the Pool Reaper service, avoiding
private access to DbCore from higher layers. All methods are async-friendly
and return simple Python types or TypedDicts for clarity.
"""

from __future__ import annotations

from typing import TypedDict, Literal, Any, Optional, List
from decimal import Decimal
import json
import logging

from helios.constants import POSITION_STATUS_EXIT_AMBIGUOUS
from helios.database.core import DbCore
from helios.database.exceptions import QueryError


logger = logging.getLogger(__name__)


ReapedReason = Literal["liquidity_threshold", "manual", "creator_funding_blacklist"]


class ReapablePool(TypedDict):
    """Typed stats for a pool that meets reaping criteria (dry-run view)."""

    pool_address: str
    median_liq: Optional[float]
    valid_samples: int
    consecutive_required: int


class CreatorFundingReaperCandidate(TypedDict):
    """Creator-funding result that is currently safe for reaper action."""

    result_id: int
    job_id: Optional[int]
    pool_address: str
    creator_wallet: str
    blacklist_version: str
    blacklist_snapshot_hash: str
    trigger_contract_version: str
    probe_contract_version: str
    policy_contract_version: str
    service_wallet_set_version: str
    risk_tier: str
    action_reason: Optional[str]
    matched_wallet: str
    source_seed_wallet: Optional[str]
    min_hop_distance: int
    max_observed_amount_lamports: Optional[int]
    material_edge_signature: str
    material_edge_slot: int
    material_edge_block_time: str
    finished_at: str
    candidate_count: int


class LabelledPool(TypedDict):
    """Typed pool with labels for coordinated pattern evaluation."""

    pool_address: str
    label_same_block_coordination: Optional[bool]
    label_supply_drain: Optional[bool]
    label_supply_outside_pool: Optional[bool]
    label_high_initial_liquidity: Optional[bool]
    label_post_inception_lp_add: Optional[bool]
    labels_evaluated_at: Optional[str]
    labels_meta: Optional[dict]


class ReaperDataAccess:
    """
    Data access object for Pool Reaper operations.

    Encapsulates SQL for manual and heuristic reaping in dedicated, typed
    async methods. Callers should handle orchestration, logging, and retries.
    """

    def __init__(self, core: DbCore) -> None:
        """Initialize with shared DbCore.

        Args:
            core: Shared database core (connection pool and execution helpers).
        """
        self.core = core
        self.logger = logging.getLogger(self.__class__.__name__)

    def _metrics_adapter(self) -> Any:
        """Return the metrics adapter attached to DbCore, or None.

        Read when a metric is emitted: the RPC orchestrator attaches its
        factory to DbCore after rpc_main builds this object.
        """
        return getattr(self.core, "_metrics", None)

    # ========== Manual Reaping ==========
    async def reap_manual(self) -> List[str]:
        """Reap pools flagged via manual_inactive=TRUE.

        Performs an UPDATE that transitions eligible pools to INACTIVE and
        clears the manual flag. Returns list of pool addresses affected.

        Returns:
            List of pool_address strings updated.
        Raises:
            QueryError: On database errors.
        """
        query = """
            UPDATE pools 
            SET status = 'INACTIVE', 
                reaped_at = NOW(), 
                reaped_reason = 'manual', 
                manual_inactive = FALSE,
                status_changed_at = NOW()
            WHERE manual_inactive = TRUE 
              AND status != 'INACTIVE'
            RETURNING pool_address;
        """
        try:
            rows = await self.core._execute_query_async(query, fetch="all")
            addresses: List[str] = [str(r["pool_address"]) for r in (rows or [])]
            # Metrics (best-effort)
            try:
                m = self._metrics_adapter()
                if m and addresses:
                    if hasattr(m, "mk_counter"):
                        ctr = m.mk_counter(
                            "pools_reaped_total",
                            "Pools reaped total",
                            labelnames=("reason",),
                        )
                        ctr.labels(reason="manual").inc(len(addresses))
                    elif hasattr(m, "counter"):
                        m.counter(
                            "pools_reaped_total",
                            len(addresses),
                            labels={"reason": "manual"},
                        )
            except Exception:
                pass
            return addresses
        except QueryError:
            raise
        except Exception as e:
            try:
                self.logger.error(f"Manual reap failed: {e}")
            except Exception:
                pass
            raise QueryError(f"Manual reap failed: {e}") from e

    # ========== Heuristic (Liquidity) — Dry-run ==========
    async def find_reapable_by_liquidity(
        self,
        *,
        grace_minutes: int,
        threshold_usd: Decimal,
        lookback_windows: int,
        consec_windows: int,
        min_valid_samples: int,
        lookback_minutes: int,
        include_labels: bool = False,
    ) -> List[ReapablePool]:
        """Compute candidates that satisfy the liquidity-based death criteria.

        This is a read-only dry-run that returns stats for review.

        Args:
            grace_minutes: Minimum pool age in minutes.
            threshold_usd: Liquidity threshold (median + consecutive checks).
            lookback_windows: Number of most-recent snapshots to analyze.
            consec_windows: Required number of most-recent failures (< threshold).
            min_valid_samples: Minimum non-null samples to consider.
            lookback_minutes: Time filter for index-friendly lateral scan.
        Returns:
            A list of ReapablePool dicts.
        Raises:
            QueryError: On database errors.
        """
        cte_query = """
        WITH candidates AS (
            SELECT p.pool_address
            FROM pools p
            WHERE p.status IN ('ACTIVE', 'EARLY_COOLDOWN', 'LATE_COOLDOWN')
              AND p.is_reference_pool = FALSE
              AND p.created_time < NOW() - INTERVAL '1 minute' * %(grace_minutes)s
              AND NOT EXISTS (
                  SELECT 1 FROM open_positions op 
                  WHERE op.pool_address = p.pool_address 
                  AND op.status IN ('OPEN', 'PENDING_EXIT', %(exit_ambiguous_status)s)
              )
        ),
        timeseries_stats AS (
            SELECT 
                c.pool_address,
                COUNT(pt.liquidity_usd) AS valid_samples,
                PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY pt.liquidity_usd) AS median_liq,
                COUNT(*) FILTER (
                    WHERE pt.rn <= %(consec_windows)s 
                    AND pt.liquidity_usd < %(threshold)s
                ) AS recent_failures
            FROM candidates c
            JOIN LATERAL (
                SELECT ts.liquidity_usd, 
                       ROW_NUMBER() OVER (ORDER BY ts.timestamp DESC) AS rn
                FROM pool_timeseries ts
                WHERE ts.pool_address = c.pool_address
                  AND ts.timestamp > NOW() - INTERVAL '1 minute' * %(lookback_minutes)s
                ORDER BY ts.timestamp DESC
                LIMIT %(lookback_windows)s
            ) pt ON TRUE
            GROUP BY c.pool_address
        ),
        reapable AS (
            SELECT 
                ts.pool_address,
                ts.median_liq,
                ts.valid_samples
            FROM timeseries_stats ts
            WHERE ts.valid_samples >= %(min_valid_samples)s
              AND ts.median_liq < %(threshold)s
              AND ts.recent_failures = %(consec_windows)s
        )
        SELECT pool_address, median_liq, valid_samples FROM reapable;
        """
        params = {
            "grace_minutes": grace_minutes,
            "threshold": threshold_usd,
            "consec_windows": consec_windows,
            "lookback_minutes": lookback_minutes,
            "lookback_windows": lookback_windows,
            "min_valid_samples": min_valid_samples,
            "exit_ambiguous_status": POSITION_STATUS_EXIT_AMBIGUOUS,
        }
        try:
            rows = await self.core._execute_query_async(cte_query, params, fetch="all")
            out: List[ReapablePool] = []
            for r in rows or []:
                out.append(
                    {
                        "pool_address": str(r["pool_address"]),
                        "median_liq": r.get("median_liq"),
                        "valid_samples": int(r.get("valid_samples", 0)),
                        "consecutive_required": consec_windows,
                    }
                )
            # Metrics (best-effort)
            try:
                m = self._metrics_adapter()
                if m and out:
                    if hasattr(m, "mk_gauge"):
                        g = m.mk_gauge("reaper_candidates", "Reaper candidates")
                        g.set(len(out))
            except Exception:
                pass
            return out
        except QueryError:
            raise
        except Exception as e:
            try:
                self.logger.error(f"find_reapable_by_liquidity failed: {e}")
            except Exception:
                pass
            raise QueryError(f"find_reapable_by_liquidity failed: {e}") from e

    # ========== Heuristic (Liquidity) — Live update ==========
    async def reap_by_liquidity(
        self,
        *,
        grace_minutes: int,
        threshold_usd: Decimal,
        lookback_windows: int,
        consec_windows: int,
        min_valid_samples: int,
        lookback_minutes: int,
    ) -> List[str]:
        """Execute liquidity-based reaping and return affected pool addresses.

        Returns:
            List of pool_address strings set to INACTIVE.
        Raises:
            QueryError: On database errors.
        """
        cte_query = """
        WITH candidates AS (
            SELECT p.pool_address
            FROM pools p
            WHERE p.status IN ('ACTIVE', 'EARLY_COOLDOWN', 'LATE_COOLDOWN')
              AND p.is_reference_pool = FALSE
              AND p.created_time < NOW() - INTERVAL '1 minute' * %(grace_minutes)s
              AND NOT EXISTS (
                  SELECT 1 FROM open_positions op 
                  WHERE op.pool_address = p.pool_address 
                  AND op.status IN ('OPEN', 'PENDING_EXIT', %(exit_ambiguous_status)s)
              )
        ),
        timeseries_stats AS (
            SELECT 
                c.pool_address,
                COUNT(pt.liquidity_usd) AS valid_samples,
                PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY pt.liquidity_usd) AS median_liq,
                COUNT(*) FILTER (
                    WHERE pt.rn <= %(consec_windows)s 
                    AND pt.liquidity_usd < %(threshold)s
                ) AS recent_failures
            FROM candidates c
            JOIN LATERAL (
                SELECT ts.liquidity_usd, 
                       ROW_NUMBER() OVER (ORDER BY ts.timestamp DESC) AS rn
                FROM pool_timeseries ts
                WHERE ts.pool_address = c.pool_address
                  AND ts.timestamp > NOW() - INTERVAL '1 minute' * %(lookback_minutes)s
                ORDER BY ts.timestamp DESC
                LIMIT %(lookback_windows)s
            ) pt ON TRUE
            GROUP BY c.pool_address
        ),
        reapable AS (
            SELECT 
                ts.pool_address,
                ts.median_liq,
                ts.valid_samples
            FROM timeseries_stats ts
            WHERE ts.valid_samples >= %(min_valid_samples)s
              AND ts.median_liq < %(threshold)s
              AND ts.recent_failures = %(consec_windows)s
        )
        UPDATE pools p
        SET status = 'INACTIVE',
            reaped_at = NOW(),
            reaped_reason = 'liquidity_threshold',
            status_changed_at = NOW(),
            reaped_meta = jsonb_build_object(
                'median', r.median_liq,
                'threshold', %(threshold)s,
                'valid_samples', r.valid_samples,
                'consecutive_required', %(consec_windows)s
            )
        FROM reapable r
        WHERE p.pool_address = r.pool_address
        RETURNING p.pool_address;
        """
        params = {
            "grace_minutes": grace_minutes,
            "threshold": threshold_usd,
            "consec_windows": consec_windows,
            "lookback_minutes": lookback_minutes,
            "lookback_windows": lookback_windows,
            "min_valid_samples": min_valid_samples,
            "exit_ambiguous_status": POSITION_STATUS_EXIT_AMBIGUOUS,
        }
        try:
            rows = await self.core._execute_query_async(cte_query, params, fetch="all")
            addresses: List[str] = [str(r["pool_address"]) for r in (rows or [])]
            # Metrics (best-effort)
            try:
                m = self._metrics_adapter()
                if m and addresses:
                    if hasattr(m, "mk_counter"):
                        ctr = m.mk_counter(
                            "pools_reaped_total",
                            "Pools reaped total",
                            labelnames=("reason",),
                        )
                        ctr.labels(reason="liquidity_threshold").inc(len(addresses))
                    elif hasattr(m, "counter"):
                        m.counter(
                            "pools_reaped_total",
                            len(addresses),
                            labels={"reason": "liquidity_threshold"},
                        )
            except Exception:
                pass
            return addresses
        except QueryError:
            raise
        except Exception as e:
            try:
                self.logger.error(f"reap_by_liquidity failed: {e}")
            except Exception:
                pass
            raise QueryError(f"reap_by_liquidity failed: {e}") from e

    # ========== Creator-funding risk action ==========
    async def get_creator_funding_risk_candidates(
        self,
        *,
        blacklist_version: str,
        blacklist_snapshot_hash: str,
        trigger_contract_version: str,
        probe_contract_version: str,
        policy_contract_version: str,
        service_wallet_set_version: str,
        limit: int,
    ) -> List[CreatorFundingReaperCandidate]:
        """Return current creator-funding results that are live-action candidates.

        This read-only path is used for dry-run visibility. The live mutation
        repeats the same evidence and live-pool guards in one SQL update.

        Args:
            blacklist_version: Active blacklist version.
            blacklist_snapshot_hash: Active immutable blacklist hash.
            trigger_contract_version: Active trigger contract version.
            probe_contract_version: Active probe contract version.
            policy_contract_version: Active policy contract version.
            service_wallet_set_version: Active service-wallet taxonomy version.
            limit: Maximum candidates to return.

        Returns:
            Current policy-action-ready candidates under the exact active
            contract identity.

        Raises:
            QueryError: On database errors.
        """
        if limit <= 0 or not _creator_funding_identity_configured(
            blacklist_version=blacklist_version,
            blacklist_snapshot_hash=blacklist_snapshot_hash,
            trigger_contract_version=trigger_contract_version,
            probe_contract_version=probe_contract_version,
            policy_contract_version=policy_contract_version,
            service_wallet_set_version=service_wallet_set_version,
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
                r.finished_at,
                COUNT(*) OVER () AS candidate_count
            FROM pools p
            JOIN creator_funding_risk_results r
              ON r.pool_address = p.pool_address
            WHERE p.status IN ('ACTIVE', 'EARLY_COOLDOWN', 'LATE_COOLDOWN')
              AND p.is_reference_pool = FALSE
              AND NOT EXISTS (
                  SELECT 1
                  FROM open_positions op
                  WHERE op.pool_address = p.pool_address
                    AND op.status IN (
                        'OPEN',
                        'PENDING_EXIT',
                        %(exit_ambiguous_status)s
                    )
              )
              AND r.is_current = TRUE
              AND r.policy_action_ready = TRUE
              AND r.run_status = 'completed'
              AND r.probe_coverage_complete = TRUE
              AND r.pre_launch_only = TRUE
              AND r.provider_partial = FALSE
              AND r.budget_exhausted = FALSE
              AND r.service_wallet_path = FALSE
              AND r.service_wallet_classification_complete = TRUE
              AND r.direct_inbound_blacklist_hit = TRUE
              AND r.action_reason IS NOT NULL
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
            ORDER BY r.finished_at ASC, r.result_id ASC
            LIMIT %(limit)s
        """
        params = {
            "blacklist_version": blacklist_version,
            "blacklist_snapshot_hash": blacklist_snapshot_hash,
            "trigger_contract_version": trigger_contract_version,
            "probe_contract_version": probe_contract_version,
            "policy_contract_version": policy_contract_version,
            "service_wallet_set_version": service_wallet_set_version,
            "exit_ambiguous_status": POSITION_STATUS_EXIT_AMBIGUOUS,
            "limit": limit,
        }
        try:
            rows = await self.core._execute_query_async(query, params, fetch="all")
            out: List[CreatorFundingReaperCandidate] = []
            for r in rows or []:
                max_amount = r.get("max_observed_amount_lamports")
                out.append(
                    {
                        "result_id": int(r["result_id"]),
                        "job_id": (
                            int(r["job_id"]) if r.get("job_id") is not None else None
                        ),
                        "pool_address": str(r["pool_address"]),
                        "creator_wallet": str(r["creator_wallet"]),
                        "blacklist_version": str(r["blacklist_version"]),
                        "blacklist_snapshot_hash": str(r["blacklist_snapshot_hash"]),
                        "trigger_contract_version": str(r["trigger_contract_version"]),
                        "probe_contract_version": str(r["probe_contract_version"]),
                        "policy_contract_version": str(r["policy_contract_version"]),
                        "service_wallet_set_version": str(
                            r["service_wallet_set_version"]
                        ),
                        "risk_tier": str(r["risk_tier"]),
                        "action_reason": (
                            str(r["action_reason"])
                            if r.get("action_reason") is not None
                            else None
                        ),
                        "matched_wallet": str(r["matched_wallet"]),
                        "source_seed_wallet": (
                            str(r["source_seed_wallet"])
                            if r.get("source_seed_wallet") is not None
                            else None
                        ),
                        "min_hop_distance": int(r["min_hop_distance"]),
                        "max_observed_amount_lamports": (
                            int(max_amount) if max_amount is not None else None
                        ),
                        "material_edge_signature": str(r["material_edge_signature"]),
                        "material_edge_slot": int(r["material_edge_slot"]),
                        "material_edge_block_time": str(r["material_edge_block_time"]),
                        "finished_at": str(r["finished_at"]),
                        "candidate_count": int(r["candidate_count"]),
                    }
                )
            return out
        except QueryError:
            raise
        except Exception as e:
            try:
                self.logger.error(f"get_creator_funding_risk_candidates failed: {e}")
            except Exception:
                pass
            raise QueryError(f"get_creator_funding_risk_candidates failed: {e}") from e

    async def reap_creator_funding_risk(
        self,
        *,
        blacklist_version: str,
        blacklist_snapshot_hash: str,
        trigger_contract_version: str,
        probe_contract_version: str,
        policy_contract_version: str,
        service_wallet_set_version: str,
    ) -> List[str]:
        """Atomically reap pools with current creator-funding blacklist evidence.

        The runner only writes evidence. This method owns the one guarded pool
        status mutation and re-checks both evidence predicates and live pool
        safety at update time.

        Args:
            blacklist_version: Active blacklist version.
            blacklist_snapshot_hash: Active immutable blacklist hash.
            trigger_contract_version: Active trigger contract version.
            probe_contract_version: Active probe contract version.
            policy_contract_version: Active policy contract version.
            service_wallet_set_version: Active service-wallet taxonomy version.

        Returns:
            Pool addresses changed to `INACTIVE`.

        Raises:
            QueryError: On database errors.
        """
        if not _creator_funding_identity_configured(
            blacklist_version=blacklist_version,
            blacklist_snapshot_hash=blacklist_snapshot_hash,
            trigger_contract_version=trigger_contract_version,
            probe_contract_version=probe_contract_version,
            policy_contract_version=policy_contract_version,
            service_wallet_set_version=service_wallet_set_version,
        ):
            return []

        query = """
            UPDATE pools p
            SET status = 'INACTIVE',
                reaped_at = NOW(),
                status_changed_at = NOW(),
                reaped_reason = 'creator_funding_blacklist',
                reaped_meta = jsonb_build_object(
                    'source', 'creator_funding_risk_results',
                    'result_id', r.result_id,
                    'job_id', r.job_id,
                    'creator_wallet', r.creator_wallet,
                    'blacklist_version', r.blacklist_version,
                    'blacklist_snapshot_hash', r.blacklist_snapshot_hash,
                    'trigger_contract_version', r.trigger_contract_version,
                    'probe_contract_version', r.probe_contract_version,
                    'policy_contract_version', r.policy_contract_version,
                    'service_wallet_set_version', r.service_wallet_set_version,
                    'policy_action_ready', r.policy_action_ready,
                    'risk_tier', r.risk_tier,
                    'action_reason', r.action_reason,
                    'evidence', jsonb_build_object(
                        'direct_inbound_blacklist_hit',
                            r.direct_inbound_blacklist_hit,
                        'matched_wallet', r.matched_wallet,
                        'source_seed_wallet', r.source_seed_wallet,
                        'min_hop_distance', r.min_hop_distance,
                        'max_observed_amount_lamports',
                            r.max_observed_amount_lamports,
                        'material_edge_signature', r.material_edge_signature,
                        'material_edge_slot', r.material_edge_slot,
                        'material_edge_block_time',
                            r.material_edge_block_time,
                        'finished_at', r.finished_at
                    )
                )
            FROM creator_funding_risk_results r
            WHERE p.pool_address = r.pool_address
              AND p.status IN ('ACTIVE', 'EARLY_COOLDOWN', 'LATE_COOLDOWN')
              AND p.is_reference_pool = FALSE
              AND NOT EXISTS (
                  SELECT 1
                  FROM open_positions op
                  WHERE op.pool_address = p.pool_address
                    AND op.status IN (
                        'OPEN',
                        'PENDING_EXIT',
                        %(exit_ambiguous_status)s
                    )
              )
              AND r.is_current = TRUE
              AND r.policy_action_ready = TRUE
              AND r.run_status = 'completed'
              AND r.probe_coverage_complete = TRUE
              AND r.pre_launch_only = TRUE
              AND r.provider_partial = FALSE
              AND r.budget_exhausted = FALSE
              AND r.service_wallet_path = FALSE
              AND r.service_wallet_classification_complete = TRUE
              AND r.direct_inbound_blacklist_hit = TRUE
              AND r.action_reason IS NOT NULL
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
            RETURNING p.pool_address;
        """
        params = {
            "blacklist_version": blacklist_version,
            "blacklist_snapshot_hash": blacklist_snapshot_hash,
            "trigger_contract_version": trigger_contract_version,
            "probe_contract_version": probe_contract_version,
            "policy_contract_version": policy_contract_version,
            "service_wallet_set_version": service_wallet_set_version,
            "exit_ambiguous_status": POSITION_STATUS_EXIT_AMBIGUOUS,
        }
        try:
            rows = await self.core._execute_query_async(query, params, fetch="all")
            addresses: List[str] = [str(r["pool_address"]) for r in (rows or [])]
            try:
                m = self._metrics_adapter()
                if m and addresses:
                    if hasattr(m, "mk_counter"):
                        ctr = m.mk_counter(
                            "pools_reaped_total",
                            "Pools reaped total",
                            labelnames=("reason",),
                        )
                        ctr.labels(reason="creator_funding_blacklist").inc(
                            len(addresses)
                        )
                    elif hasattr(m, "counter"):
                        m.counter(
                            "pools_reaped_total",
                            len(addresses),
                            labels={"reason": "creator_funding_blacklist"},
                        )
            except Exception:
                pass
            return addresses
        except QueryError:
            raise
        except Exception as e:
            try:
                self.logger.error(f"reap_creator_funding_risk failed: {e}")
            except Exception:
                pass
            raise QueryError(f"reap_creator_funding_risk failed: {e}") from e

    # ========== Label-based Coordinated Pattern Evaluation ==========
    async def get_labelled_candidates(self, limit: int = 500) -> List[LabelledPool]:
        """Get ACTIVE pools with evaluated labels for coordinated pattern checking.

        Args:
            limit: Maximum number of pools to check per cycle
        Returns:
            List of LabelledPool dicts with label values.
        Raises:
            QueryError: On database errors.
        """
        query = """
            SELECT 
                pool_address,
                label_same_block_coordination,
                label_supply_drain,
                label_supply_outside_pool,
                label_high_initial_liquidity,
                label_post_inception_lp_add,
                labels_evaluated_at,
                labels_meta
            FROM pools
            WHERE status = 'ACTIVE'
              AND labels_evaluated_at IS NOT NULL
              AND is_reference_pool = FALSE
              AND NOT EXISTS (
                  SELECT 1 FROM open_positions op 
                  WHERE op.pool_address = pools.pool_address 
                  AND op.status IN ('OPEN', 'PENDING_EXIT', %(exit_ambiguous_status)s)
              )
            ORDER BY labels_evaluated_at DESC
            LIMIT %(limit)s;
        """
        params = {
            "limit": limit,
            "exit_ambiguous_status": POSITION_STATUS_EXIT_AMBIGUOUS,
        }
        try:
            rows = await self.core._execute_query_async(query, params, fetch="all")
            out: List[LabelledPool] = []
            for r in rows or []:
                out.append(
                    {
                        "pool_address": str(r["pool_address"]),
                        "label_same_block_coordination": r.get(
                            "label_same_block_coordination"
                        ),
                        "label_supply_drain": r.get("label_supply_drain"),
                        "label_supply_outside_pool": r.get("label_supply_outside_pool"),
                        "label_high_initial_liquidity": r.get(
                            "label_high_initial_liquidity"
                        ),
                        "label_post_inception_lp_add": r.get(
                            "label_post_inception_lp_add"
                        ),
                        "labels_evaluated_at": (
                            str(r.get("labels_evaluated_at"))
                            if r.get("labels_evaluated_at")
                            else None
                        ),
                        "labels_meta": r.get("labels_meta"),
                    }
                )
            return out
        except QueryError:
            raise
        except Exception as e:
            try:
                self.logger.error(f"get_labelled_candidates failed: {e}")
            except Exception:
                pass
            raise QueryError(f"get_labelled_candidates failed: {e}") from e

    async def reap_coordinated_pattern(
        self,
        pool_address: str,
        pattern: str,
        reason: str,
        meta: Optional[dict[str, Any]] = None,
    ) -> bool:
        """Mark a pool as killed for coordinated pattern detection.

        Sets status to INACTIVE and records coordinated_* provenance.

        Args:
            pool_address: Pool to mark as coordinated kill
            pattern: Pattern detected (e.g., 'potemkin', 'staircase')
            reason: Reason code (e.g., 'instant_kill_potemkin')
            meta: Optional evidence metadata
        Returns:
            True if pool was updated, False otherwise.
        Raises:
            QueryError: On database errors.
        """
        query = """
            UPDATE pools
            SET 
                status = 'INACTIVE',
                coordinated_pattern = %(pattern)s,
                coordinated_reason = %(reason)s,
                coordinated_detected_at = NOW(),
                coordinated_meta = %(meta)s::jsonb,
                status_changed_at = NOW()
            WHERE pool_address = %(pool_address)s
              AND status = 'ACTIVE'
            RETURNING pool_address;
        """
        params = {
            "pool_address": pool_address,
            "pattern": pattern,
            "reason": reason,
            "meta": json.dumps(meta) if meta else None,
        }
        try:
            rows = await self.core._execute_query_async(query, params, fetch="all")
            success = bool(rows and len(rows) > 0)

            # Metrics (best-effort)
            if success:
                try:
                    m = self._metrics_adapter()
                    if m:
                        if hasattr(m, "mk_counter"):
                            ctr = m.mk_counter(
                                "pools_reaped_total",
                                "Pools reaped total",
                                labelnames=("reason",),
                            )
                            ctr.labels(reason="coordinated").inc(1)
                        elif hasattr(m, "counter"):
                            m.counter(
                                "pools_reaped_total",
                                1,
                                labels={"reason": "coordinated"},
                            )
                except Exception:
                    pass

            return success
        except QueryError:
            raise
        except Exception as e:
            try:
                self.logger.error(f"reap_coordinated_pattern failed: {e}")
            except Exception:
                pass
            raise QueryError(f"reap_coordinated_pattern failed: {e}") from e

    # ========== Explicit Reap by Address (ops/testing) ==========
    async def reap_by_addresses(
        self,
        addrs: List[str],
        *,
        reason: ReapedReason,
        meta: Optional[dict[str, Any]] = None,
    ) -> List[str]:
        """Reap a provided set of pools explicitly, when appropriate.

        Args:
            addrs: Pool addresses to update.
            reason: ReapedReason to set ('manual' or 'liquidity_threshold').
            meta: Optional JSON-serializable metadata to store in reaped_meta.
        Returns:
            List of pool addresses updated.
        Raises:
            QueryError: On database errors.
        """
        if not addrs:
            return []

        # Use ANY(%(addrs)s) for parameterized IN semantics
        # Note: status guard prevents overwriting an already inactive pool's provenance
        sql = """
            UPDATE pools p
            SET status = 'INACTIVE',
                reaped_at = NOW(),
                reaped_reason = %(reason)s,
                status_changed_at = NOW(),
                reaped_meta = COALESCE(%(meta)s::jsonb, p.reaped_meta)
            WHERE p.pool_address = ANY(%(addrs)s)
              AND p.status != 'INACTIVE'
            RETURNING p.pool_address;
        """

        params = {
            "reason": reason,
            "meta": json.dumps(meta) if meta is not None else None,
            "addrs": addrs,
        }
        try:
            rows = await self.core._execute_query_async(sql, params, fetch="all")
            addresses: List[str] = [str(r["pool_address"]) for r in (rows or [])]
            return addresses
        except QueryError:
            raise
        except Exception as e:
            try:
                self.logger.error(f"reap_by_addresses failed: {e}")
            except Exception:
                pass
            raise QueryError(f"reap_by_addresses failed: {e}") from e


def _creator_funding_identity_configured(
    *,
    blacklist_version: str,
    blacklist_snapshot_hash: str,
    trigger_contract_version: str,
    probe_contract_version: str,
    policy_contract_version: str,
    service_wallet_set_version: str,
) -> bool:
    """Return whether the full creator-funding action identity is non-empty."""
    return all(
        value.strip()
        for value in (
            blacklist_version,
            blacklist_snapshot_hash,
            trigger_contract_version,
            probe_contract_version,
            policy_contract_version,
            service_wallet_set_version,
        )
    )
