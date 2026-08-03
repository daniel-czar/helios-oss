# helios/workers/reaper.py
"""Pool Reaper service for transitioning dead liquidity pools to INACTIVE status."""

import logging
import time
from typing import Any, Dict, Optional

from helios.config import AppConfig
from helios.database.reaper import ReaperDataAccess
from helios.labeller import KILL_PRINCIPLES

logger = logging.getLogger(__name__)


def _log_best_effort(
    method_name: str,
    message: str,
    *args: Any,
    exc_info: Any | None = None,
) -> None:
    """Emit worker logs without letting logger failures change control flow."""
    try:
        log_method = getattr(logger, method_name)
        if exc_info is None:
            log_method(message, *args)
        else:
            log_method(message, *args, exc_info=exc_info)
    except Exception:
        pass


class PoolReaper:
    """
    The 'Undertaker' service.

    Identifies and transitions 'dead' liquidity pools to INACTIVE status to conserve
    RPC and database resources. Preserves detailed provenance about why a pool was reaped.

    Heuristic (AND condition):
    1. Age > Grace Period
    2. Median Liquidity (over lookback) < Threshold
    3. Recent Liquidity (consecutive N windows) < Threshold
    4. Sufficient Data (min valid samples)
    5. Safety: Not a Reference Pool AND No Open Positions
    """

    def __init__(self, reaper: ReaperDataAccess, config: AppConfig) -> None:
        self.reaper = reaper
        self.config = config

        # Cache config values locally for loop efficiency
        self.enabled = config.REAPER_ENABLED
        self.dry_run = config.REAPER_DRY_RUN
        self.threshold = config.REAPER_LIQUIDITY_THRESHOLD_USD
        self.grace_minutes = config.REAPER_GRACE_MINUTES
        self.consec_windows = config.REAPER_CONSEC_WINDOWS
        self.lookback_windows = config.REAPER_LOOKBACK_WINDOWS
        self.min_valid_samples = config.REAPER_MIN_VALID_SAMPLES
        self.creator_funding_action_enabled = config.CREATOR_FUNDING_ACTION_ENABLED
        self.creator_funding_blacklist_version = (
            config.CREATOR_FUNDING_ACTIVE_BLACKLIST_VERSION
        )
        self.creator_funding_blacklist_snapshot_hash = (
            config.CREATOR_FUNDING_ACTIVE_BLACKLIST_SNAPSHOT_HASH
        )
        self.creator_funding_trigger_contract_version = (
            config.CREATOR_FUNDING_TRIGGER_CONTRACT_VERSION
        )
        self.creator_funding_probe_contract_version = (
            config.CREATOR_FUNDING_PROBE_CONTRACT_VERSION
        )
        self.creator_funding_policy_contract_version = (
            config.CREATOR_FUNDING_POLICY_CONTRACT_VERSION
        )
        self.creator_funding_service_wallet_set_version = (
            config.CREATOR_FUNDING_SERVICE_WALLET_SET_VERSION
        )
        self.creator_funding_candidate_limit = max(
            1, int(config.CREATOR_FUNDING_JOB_BATCH_SIZE)
        )

        # Derive time buffer for SQL efficiency (window count * 15s + buffer)
        # e.g. 40 windows * 15s = 10m. Add 5m buffer -> 15m lookback for partition
        self.lookback_minutes = int((self.lookback_windows * 15 / 60) * 1.5) + 5

        # Track coordinated kills
        self.coordinated_kills = 0
        self.creator_funding_kills = 0

    async def execute_cycle(self) -> None:
        """Execute one reaping cycle."""
        if not self.enabled:
            return

        start_ts = time.time()

        try:
            # 1. Process Manual Kills
            manual_count = await self._process_manual_kills()

            # 2. Process creator-funding policy-action-ready evidence
            creator_funding_count = await self._process_creator_funding_risk()

            # 3. Process Coordinated Pattern Kills (label-based)
            coordinated_count = await self._process_coordinated_patterns()

            # 4. Process Heuristic Reaping (liquidity-based)
            heuristic_count = await self._process_heuristic_reaping()

            duration = time.time() - start_ts
            if (
                manual_count > 0
                or creator_funding_count > 0
                or coordinated_count > 0
                or heuristic_count > 0
            ):
                logger.info(
                    f"REAPER_CYCLE complete in {duration:.2f}s. "
                    f"Manual: {manual_count}, "
                    f"CreatorFunding: {creator_funding_count}, "
                    f"Coordinated: {coordinated_count}, "
                    f"Heuristic: {heuristic_count} "
                    f"{('(DRY RUN)' if self.dry_run else '')}"
                )

        except Exception as e:
            _log_best_effort("exception", f"PoolReaper cycle failed: {e}")

    def _evaluate_kill_principles(self, pool: Any) -> Optional[Dict[str, Any]]:
        """
        Evaluate kill principles against pool labels.

        Returns dict with pattern/reason if a principle matches, None otherwise.

        NULL handling (important!):
        - condition "any": NULL labels ignored, only TRUE triggers
        - condition "all": NULL labels mean condition not satisfied
        """
        # Skip if not yet evaluated by Labeller
        if pool.get("labels_evaluated_at") is None:
            return None

        for principle in KILL_PRINCIPLES:
            condition = principle["condition"]
            label_names = principle["labels"]

            # Get label values (may be True, False, or None)
            label_values = [pool.get(f"label_{name}") for name in label_names]

            matched = False
            if condition == "any":
                # Kill if ANY label is True (ignore None)
                matched = any(v is True for v in label_values)
            elif condition == "all":
                # Kill if ALL labels are True (None means not satisfied)
                matched = all(v is True for v in label_values)

            if matched:
                return {
                    "pattern": principle["pattern"],
                    "reason": principle["reason"],
                }

        return None

    async def _process_manual_kills(self) -> int:
        """
        Process pools flagged manually by operators via 'manual_inactive=TRUE'.
        Does NOT respect dry-run (manual override is imperative).
        """
        try:
            addresses = await self.reaper.reap_manual()
            if addresses:
                count = len(addresses)
                try:
                    _log_best_effort(
                        "info",
                        "REAPER: Manually reaped %d pools: %s",
                        count,
                        addresses,
                    )
                except Exception:
                    _log_best_effort(
                        "info",
                        "REAPER: Manually reaped %d pools (details unavailable)",
                        count,
                    )
                return count
            return 0
        except Exception as e:
            _log_best_effort("error", f"Failed to process manual kills: {e}")
            return 0

    async def _process_creator_funding_risk(self) -> int:
        """Process reaper-owned creator-funding blacklist actions."""
        if not self.enabled or not self.creator_funding_action_enabled:
            return 0

        action_kwargs: dict[str, str] = {
            "blacklist_version": self.creator_funding_blacklist_version,
            "blacklist_snapshot_hash": self.creator_funding_blacklist_snapshot_hash,
            "trigger_contract_version": (self.creator_funding_trigger_contract_version),
            "probe_contract_version": self.creator_funding_probe_contract_version,
            "policy_contract_version": self.creator_funding_policy_contract_version,
            "service_wallet_set_version": (
                self.creator_funding_service_wallet_set_version
            ),
        }

        if self.dry_run:
            try:
                candidates = await self.reaper.get_creator_funding_risk_candidates(
                    **action_kwargs,
                    limit=self.creator_funding_candidate_limit,
                )
                count = 0
                if candidates:
                    count = int(candidates[0].get("candidate_count", len(candidates)))
                if count > 0:
                    _log_best_effort(
                        "info",
                        "REAPER_DRY_RUN creator_funding_blacklist "
                        "would_reap=%d sampled=%d examples=%s",
                        count,
                        len(candidates),
                        [c["pool_address"] for c in candidates[:5]],
                    )
                return count
            except Exception as e:
                _log_best_effort(
                    "error",
                    f"Creator-funding reaper dry-run query failed: {e}",
                )
                return 0

        try:
            addresses = await self.reaper.reap_creator_funding_risk(**action_kwargs)
            count = len(addresses or [])
            if count > 0:
                self.creator_funding_kills += count
                _log_best_effort(
                    "info",
                    "REAPER_CREATOR_FUNDING_KILL count=%d pools=%s",
                    count,
                    addresses[:5],
                )
            return count
        except Exception as e:
            _log_best_effort(
                "error",
                f"Creator-funding reaper update failed: {e}",
            )
            return 0

    async def _process_coordinated_patterns(self) -> int:
        """
        Process pools with labels for coordinated pattern detection.
        """
        try:
            # Get pools with labels
            candidates = await self.reaper.get_labelled_candidates(limit=500)
            killed_count = 0

            for pool in candidates:
                # Evaluate kill principles
                coordinated_result = self._evaluate_kill_principles(pool)

                if coordinated_result:
                    pool_id = pool["pool_address"]

                    if self.dry_run:
                        _log_best_effort(
                            "info",
                            f"REAPER_DRY_RUN coordinated_kill pool={pool_id} "
                            f"pattern={coordinated_result['pattern']} "
                            f"reason={coordinated_result['reason']}",
                        )
                        killed_count += 1
                    else:
                        success = await self.reaper.reap_coordinated_pattern(
                            pool_id,
                            coordinated_result["pattern"],
                            coordinated_result["reason"],
                            pool.get("labels_meta"),
                        )
                        if success:
                            killed_count += 1
                            self.coordinated_kills += 1
                            _log_best_effort(
                                "info",
                                f"REAPER_COORDINATED_KILL pool={pool_id} "
                                f"pattern={coordinated_result['pattern']} "
                                f"reason={coordinated_result['reason']}",
                            )

            return killed_count

        except Exception as e:
            _log_best_effort("error", f"Failed to process coordinated patterns: {e}")
            return 0

    async def _process_heuristic_reaping(self) -> int:
        """
        Identify and reap pools matching the death criteria.
        """

        if self.dry_run:
            # Read-only mode via DAL
            try:
                candidates = await self.reaper.find_reapable_by_liquidity(
                    grace_minutes=self.grace_minutes,
                    threshold_usd=self.threshold,
                    lookback_windows=self.lookback_windows,
                    consec_windows=self.consec_windows,
                    min_valid_samples=self.min_valid_samples,
                    lookback_minutes=self.lookback_minutes,
                )
                if candidates:
                    try:
                        _log_best_effort(
                            "info",
                            "REAPER [DRY RUN]: Would reap %d pools. Examples: %s",
                            len(candidates),
                            [c["pool_address"] for c in candidates[:5]],
                        )
                    except Exception:
                        _log_best_effort(
                            "info",
                            "REAPER [DRY RUN]: Would reap %d pools (details unavailable)",
                            len(candidates),
                        )
                return len(candidates or [])
            except Exception as e:
                _log_best_effort("error", f"Reaper heuristic query failed: {e}")
                return 0
        else:
            # Update mode via DAL
            try:
                addresses = await self.reaper.reap_by_liquidity(
                    grace_minutes=self.grace_minutes,
                    threshold_usd=self.threshold,
                    lookback_windows=self.lookback_windows,
                    consec_windows=self.consec_windows,
                    min_valid_samples=self.min_valid_samples,
                    lookback_minutes=self.lookback_minutes,
                )
                count = len(addresses or [])
                if count > 0:
                    _log_best_effort(
                        "info",
                        "REAPER: Reaped %d pools due to low liquidity.",
                        count,
                    )
                return count
            except Exception as e:
                _log_best_effort("error", f"Reaper update failed: {e}")
                return 0

    def get_metrics(self) -> Dict[str, Any]:
        """Get current metrics for monitoring."""
        return {
            "coordinated_kills": self.coordinated_kills,
            "creator_funding_kills": self.creator_funding_kills,
            "enabled": self.enabled,
            "dry_run": self.dry_run,
        }
