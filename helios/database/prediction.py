# helios/database/prediction.py
"""Prediction Service data access layer.

Handles all database operations for ML prediction generation.
"""

from datetime import datetime
from typing import List, Dict, Any, Final, Optional
import logging

from psycopg2.extras import Json

from helios.database.core import DbCore
from helios.database.dense_15s_frame import (
    DENSE_15S_BASE_FRAME_SQL,
    align_to_15s_boundary,
)
from helios.database.exceptions import QueryError
from helios.scam_gate.observability import ScamGateObservability
from helios.scam_gate.predicates import (
    FrontierScamGateRuleSql,
    build_frontier_scam_gate_sql,
    build_scam_gate_settings,
)
from helios.constants import (
    DEFAULT_PREDICTION_QUERY_LIMIT,
    FRONTIER_CUTOFF_FRESHNESS_SECONDS,
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    PREDICTION_EXIT_MIN_AGE_MINUTES,
    PREDICTION_EXIT_MAX_AGE_MINUTES,
)
from helios.utils.frontier_runtime_contract import (
    DECISION_FUNNEL_V1_RUNTIME_FAMILY,
    FrontierRuntimeFamilyPolicy,
    get_frontier_runtime_family_policy,
)

logger = logging.getLogger(__name__)

TRADING_CLAIMABLE_QUEUE_DISPOSITION: Final = "trading_claimable"
AUDIT_ONLY_QUEUE_DISPOSITION: Final = "audit_only"
VALID_QUEUE_DISPOSITIONS: Final = frozenset(
    {TRADING_CLAIMABLE_QUEUE_DISPOSITION, AUDIT_ONLY_QUEUE_DISPOSITION}
)

# Load config once at module level
_config = None
_config_lock = None


def _get_config():
    """Lazy load config to avoid circular imports."""
    global _config
    global _config_lock
    if _config is None:
        # Thread-safe init: Prediction workers execute in async code paths but
        # call into synchronous feature builders/DB methods, so guard global init.
        import threading

        if _config_lock is None:
            _config_lock = threading.Lock()
        with _config_lock:
            if _config is None:
                from helios.config import AppConfig

                _config = AppConfig()
    return _config


class PredictionDataAccess:
    """Data access layer for ML prediction operations and feature management.

    This class encapsulates all database interactions required by the prediction
    service, such as querying for pools that need predictions and inserting the
    resulting signals into the `predictions_outbox`.
    """

    def __init__(self, core: DbCore):
        """
        Initialize prediction data access with a shared DbCore instance.

        Args:
            core: The shared DbCore instance that owns the connection pool
        """
        self.core = core
        self.logger = logging.getLogger(f"{self.__class__.__name__}")
        self._scam_gate_observability = ScamGateObservability(
            "prediction",
            self.logger,
            expose_blacklist_size_gauge=True,
        )

    @staticmethod
    def _frontier_age_window_minutes(
        runtime_policy: FrontierRuntimeFamilyPolicy,
    ) -> tuple[int, int]:
        """Return the runtime-specific frontier candidate age window."""

        return (
            runtime_policy.candidate_min_age_minutes,
            runtime_policy.candidate_max_age_minutes,
        )

    @staticmethod
    def _frontier_entry_liquidity_floor(
        runtime_policy: FrontierRuntimeFamilyPolicy,
    ) -> float | None:
        """Return the pre-score cutoff liquidity floor when the runtime requires it."""

        if not runtime_policy.require_pre_score_entry_liquidity:
            return None
        floor = runtime_policy.entry_liquidity_floor_usd
        if floor is None:
            return None
        return float(floor)

    @staticmethod
    def _frontier_program_filter(
        config: Any,
        runtime_policy: FrontierRuntimeFamilyPolicy,
    ) -> tuple[str, tuple[Any, ...]]:
        """Return the runtime-specific program filter clause and parameters."""

        if runtime_policy.require_pumpswap_program:
            return "AND p.program_id = %s", (PUMPSWAP_AMM_PROGRAM_DEFAULT,)

        excluded_program_ids = list(
            getattr(config, "PREDICTION_EXCLUDED_PROGRAM_IDS", []) or []
        )
        if excluded_program_ids:
            placeholders = ", ".join(["%s"] * len(excluded_program_ids))
            clause = f"AND COALESCE(p.program_id, '') NOT IN ({placeholders})"
            return clause, tuple(excluded_program_ids)
        return "", ()

    @staticmethod
    def _decision_funnel_version(config: Any) -> str:
        """Return the configured funnel version used to key retry state."""

        raw_version = getattr(
            config,
            "PREDICTION_FUNNEL_RUNTIME_VERSION",
            getattr(config, "PREDICTION_FUNNEL_ARTIFACT_VERSION", "1.0.0"),
        )
        version = str(raw_version).strip()
        return version or "1.0.0"

    @staticmethod
    def _frontier_retry_join(
        config: Any,
        runtime_policy: FrontierRuntimeFamilyPolicy,
    ) -> tuple[str, tuple[Any, ...]]:
        """Return retry-state join SQL for decision-funnel candidate re-eligibility."""

        if runtime_policy.runtime_family != DECISION_FUNNEL_V1_RUNTIME_FAMILY:
            return "", ()
        return (
            """
                    LEFT JOIN prediction_funnel_attempts pfa
                      ON pfa.pool_address = p.pool_address
                     AND pfa.runtime_family = %s
                     AND pfa.funnel_version = %s
            """,
            (
                runtime_policy.runtime_family,
                PredictionDataAccess._decision_funnel_version(config),
            ),
        )

    @staticmethod
    def _frontier_time_clause(
        *,
        config: Any,
        runtime_policy: FrontierRuntimeFamilyPolicy,
    ) -> tuple[str, tuple[Any, ...]]:
        """Return the runtime-specific candidate time clause and parameters."""

        if config.SKIP_PREDICTION_TIME_WINDOW:
            return "TRUE", ()

        base_window = """
                (
                    p.created_time <= NOW() - (%s * INTERVAL '1 minute')
                    AND p.created_time >= NOW() - (%s * INTERVAL '1 minute')
                )
        """
        params: tuple[Any, ...] = (
            runtime_policy.candidate_min_age_minutes,
            runtime_policy.candidate_max_age_minutes,
        )
        if (
            runtime_policy.runtime_family != DECISION_FUNNEL_V1_RUNTIME_FAMILY
            or runtime_policy.retry_grace_seconds <= 0
        ):
            return base_window, params

        retry_window = """
                (
                    pfa.pool_address IS NOT NULL
                    AND pfa.next_eligible_at <= NOW()
                    AND p.created_time >= NOW() - (
                        (%s * INTERVAL '1 minute')
                        + (%s * INTERVAL '1 second')
                    )
                )
        """
        claimable_base_window = f"""
                (
                    {base_window}
                    AND (
                        pfa.pool_address IS NULL
                        OR pfa.next_eligible_at <= NOW()
                    )
                )
        """
        return (
            f"({claimable_base_window} OR {retry_window})",
            params
            + (
                runtime_policy.candidate_max_age_minutes,
                runtime_policy.retry_grace_seconds,
            ),
        )

    @staticmethod
    def _queue_disposition(prediction: Dict[str, Any]) -> str:
        """Return and validate the persisted prediction queue disposition."""

        raw_value = prediction.get(
            "queue_disposition",
            TRADING_CLAIMABLE_QUEUE_DISPOSITION,
        )
        if raw_value not in VALID_QUEUE_DISPOSITIONS:
            raise ValueError(
                "Invalid queue_disposition "
                f"{raw_value!r}; expected one of {sorted(VALID_QUEUE_DISPOSITIONS)!r}."
            )
        return str(raw_value)

    @staticmethod
    def _jsonb_or_none(value: Any) -> Json | None:
        """Return a psycopg JSON wrapper for JSONB fields when present."""

        if value is None:
            return None
        return Json(value)

    async def get_frontier_candidates(
        self, limit: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """Get pools that are ready for their initial frontier prediction."""
        config = _get_config()
        runtime_policy = get_frontier_runtime_family_policy(config)
        query_limit = limit if limit is not None else DEFAULT_PREDICTION_QUERY_LIMIT
        scam_gate_settings = build_scam_gate_settings(config)
        if not scam_gate_settings.creator_blacklist_active:
            self._scam_gate_observability.set_active_blacklist_size(0)

        frontier_min_age_minutes = self._frontier_age_window_minutes(runtime_policy)[0]
        entry_liquidity_floor = self._frontier_entry_liquidity_floor(runtime_policy)
        program_clause, program_params = self._frontier_program_filter(
            config,
            runtime_policy,
        )
        retry_join_clause, retry_join_params = self._frontier_retry_join(
            config,
            runtime_policy,
        )

        time_clause, time_params = self._frontier_time_clause(
            config=config,
            runtime_policy=runtime_policy,
        )

        if scam_gate_settings.serving_rules_enabled:
            if entry_liquidity_floor is None:
                entry_liquidity_sql = "TRUE AS passes_entry_liquidity_gate"
                entry_liquidity_params: tuple[Any, ...] = ()
            else:
                entry_liquidity_sql = (
                    "COALESCE(cutoff_state.liquidity_usd >= %s, FALSE) "
                    "AS passes_entry_liquidity_gate"
                )
                entry_liquidity_params = (entry_liquidity_floor,)
            scam_gate_sql = build_frontier_scam_gate_sql(scam_gate_settings)
            base_select = """
                    p.pool_address,
                    p.token1_address,
                    p.token2_address,
                    p.created_time,
                    p.created_time + (%s * INTERVAL '1 minute') AS cutoff_ts,
                    p.program_id,
                    p.main_token_mint,
                    p.main_token_side
            """
            base_ctes = ",\n                ".join(scam_gate_sql.ctes)
            join_sql = "\n                ".join(scam_gate_sql.joins)
            observation_columns = ",\n                        ".join(
                f"{rule.sql} AS {rule.alias}" for rule in scam_gate_sql.hard_block_rules
            )
            selected_rule_columns = ",\n                    ".join(
                f"decision.{rule.alias}" for rule in scam_gate_sql.hard_block_rules
            )
            block_decision_sql = " OR ".join(
                f"evaluated.{rule.alias}" for rule in scam_gate_sql.hard_block_rules
            )
            query = f"""
                WITH base_eligible_pools AS (
                    SELECT
{base_select}
                    FROM pools p
                    {retry_join_clause}
                    WHERE {time_clause}
                      AND p.status IN ('ACTIVE','EARLY_COOLDOWN')
                      {program_clause}
                      AND NOT EXISTS (
                          SELECT 1
                          FROM predictions_outbox po
                          WHERE po.pool_address = p.pool_address
                      )
                ),
                {base_ctes},
                scam_gate_evaluations AS (
                    SELECT
                        bep.pool_address,
                        bep.token1_address,
                        bep.token2_address,
                        bep.created_time,
                        bep.cutoff_ts,
                        discovery.creator_wallet,
                        discovery.pool_id IS NULL AS missing_discovery_data,
                        {observation_columns}
                    FROM base_eligible_pools bep
                    {join_sql}
                ),
                scam_gate_decisions AS (
                    SELECT
                        evaluated.*,
                        ({block_decision_sql}) AS is_gate_blocked
                    FROM scam_gate_evaluations AS evaluated
                )
                SELECT
                    decision.pool_address,
                    decision.token1_address,
                    decision.token2_address,
                    decision.created_time,
                    decision.creator_wallet,
                    decision.missing_discovery_data,
                    decision.is_gate_blocked,
                    {selected_rule_columns},
                    COALESCE(
                        cutoff_state.liquidity_usd IS NOT NULL
                        AND cutoff_state.timestamp >= decision.cutoff_ts - (%s * INTERVAL '1 second'),
                        FALSE
                    ) AS has_fresh_cutoff_state,
                    {entry_liquidity_sql}
                FROM scam_gate_decisions AS decision
                LEFT JOIN LATERAL (
                    SELECT
                        pt.timestamp,
                        pt.liquidity_usd
                    FROM pool_timeseries pt
                    WHERE pt.pool_address = decision.pool_address
                      AND pt.timestamp <= decision.cutoff_ts
                    ORDER BY pt.timestamp DESC
                    LIMIT 1
                ) cutoff_state ON NOT decision.is_gate_blocked
                ORDER BY decision.created_time DESC
            """
            params = (
                (frontier_min_age_minutes,)
                + retry_join_params
                + time_params
                + program_params
                + scam_gate_sql.params
                + (FRONTIER_CUTOFF_FRESHNESS_SECONDS,)
                + entry_liquidity_params
            )
            rows = (
                await self.core._execute_query_async(query, params, fetch="all") or []
            )
            if scam_gate_settings.creator_blacklist_active:
                await self._refresh_active_blacklist_size(
                    scam_gate_settings.active_blacklist_version
                )
            return self._build_frontier_candidates_from_observed_rows(
                rows=rows,
                rule_columns=scam_gate_sql.hard_block_rules,
                active_blacklist_version=scam_gate_settings.active_blacklist_version,
                query_limit=query_limit,
            )
        else:
            # Use parameterized intervals to avoid string interpolation in SQL
            # HELIOS-120: Pools may transition to EARLY_COOLDOWN before the frontier
            # worker runs (e.g., aggressive lifecycle settings). To avoid missing
            # initial predictions entirely, allow EARLY_COOLDOWN pools that have no
            # predictions yet and are still within the frontier window.
            query = f"""
                WITH eligible_pools AS (
                    SELECT
                        p.pool_address,
                        p.token1_address,
                        p.token2_address,
                        p.created_time,
                        p.created_time + (%s * INTERVAL '1 minute') AS cutoff_ts
                    FROM pools p
                    {retry_join_clause}
                    WHERE {time_clause}
                      AND p.status IN ('ACTIVE','EARLY_COOLDOWN')
                      {program_clause}
                      AND NOT EXISTS (
                          SELECT 1
                          FROM predictions_outbox po
                          WHERE po.pool_address = p.pool_address
                      )
                )
                SELECT
                    ep.pool_address,
                    ep.token1_address,
                    ep.token2_address,
                    ep.created_time
                FROM eligible_pools ep
                JOIN LATERAL (
                    SELECT
                        pt.timestamp,
                        pt.liquidity_usd
                    FROM pool_timeseries pt
                    WHERE pt.pool_address = ep.pool_address
                      AND pt.timestamp <= ep.cutoff_ts
                    ORDER BY pt.timestamp DESC
                    LIMIT 1
                ) cutoff_state ON TRUE
                WHERE cutoff_state.liquidity_usd IS NOT NULL
                  AND cutoff_state.timestamp >= ep.cutoff_ts - (%s * INTERVAL '1 second')
            """
            params = (
                (frontier_min_age_minutes,)
                + retry_join_params
                + time_params
                + program_params
                + (FRONTIER_CUTOFF_FRESHNESS_SECONDS,)
            )
            if entry_liquidity_floor is not None:
                query += """
                  AND cutoff_state.liquidity_usd >= %s
                """
                params = params + (entry_liquidity_floor,)
            query += """
                ORDER BY ep.created_time DESC
                LIMIT %s
            """
            params = params + (query_limit,)
            return (
                await self.core._execute_query_async(query, params, fetch="all") or []
            )

    def _build_frontier_candidates_from_observed_rows(
        self,
        *,
        rows: List[Dict[str, Any]],
        rule_columns: tuple[FrontierScamGateRuleSql, ...],
        active_blacklist_version: str,
        query_limit: int,
    ) -> List[Dict[str, Any]]:
        """Select returned frontier candidates while preserving observability context."""
        frontier_candidates: List[Dict[str, Any]] = []
        selected_candidate_pool_ids: set[str] = set()
        for row in rows:
            if bool(row.get("is_gate_blocked")) or not bool(
                row.get("has_fresh_cutoff_state")
            ):
                continue
            if not bool(row.get("passes_entry_liquidity_gate", True)):
                continue
            if len(frontier_candidates) >= query_limit:
                continue

            pool_address = row.get("pool_address")
            if isinstance(pool_address, str) and pool_address:
                selected_candidate_pool_ids.add(pool_address)

            frontier_candidates.append(
                {
                    "pool_address": row["pool_address"],
                    "token1_address": row["token1_address"],
                    "token2_address": row["token2_address"],
                    "created_time": row["created_time"],
                }
            )

        self._scam_gate_observability.observe_serving_snapshot(
            rows,
            rule_columns,
            active_blacklist_version,
            selected_candidate_pool_ids=selected_candidate_pool_ids,
        )
        return frontier_candidates

    def get_pool_frontier_metadata(self, pool_address: str) -> dict[str, Any]:
        """Return the per-pool metadata needed by the active frontier runtime."""

        query = """
            SELECT
                pool_address,
                token1_address,
                token2_address,
                main_token_side,
                program_id
            FROM pools
            WHERE pool_address = %s
            LIMIT 1
        """
        row = self.core._execute_query(query, params=(pool_address,), fetch="one")
        if row is None:
            raise QueryError(
                f"Pool metadata not found for frontier prediction: {pool_address}"
            )
        return dict(row)

    async def _refresh_active_blacklist_size(self, blacklist_version: str) -> None:
        """Best-effort refresh of the active blacklist-size gauge."""
        try:
            row = await self.core._execute_query_async(
                """
                SELECT COUNT(*)::bigint AS wallet_count
                FROM scam_blacklist
                WHERE blacklist_version = %s
                """,
                (blacklist_version,),
                fetch="one",
            )
        except Exception as exc:
            self._scam_gate_observability.log_blacklist_size_unavailable(
                surface="serving",
                blacklist_version=blacklist_version,
                error_type=type(exc).__name__,
            )
            return

        if row is None or not hasattr(row, "get"):
            return
        wallet_count = row.get("wallet_count", 0)
        try:
            parsed_count = int(wallet_count)
        except (TypeError, ValueError):
            return
        self._scam_gate_observability.set_active_blacklist_size(parsed_count)

    async def insert_frontier_prediction(
        self, prediction: Dict[str, Any], session=None
    ) -> bool:
        """Insert a new 'frontier' (buy-side) ML prediction into the outbox.

        This method is used by the `FrontierPredictionWorker` to store the initial
        prediction for a new pool.
        """
        queue_disposition = self._queue_disposition(prediction)
        query = """
            INSERT INTO predictions_outbox (
                pool_address, 
                main_token_address,
                buy_probability, 
                buy_prediction_set,
                entry_liquidity_usd,
                frontier_model_version, 
                feature_hash_t15, 
                queue_disposition,
                decision_funnel_version,
                decision_route,
                decision_reason,
                decision_trace,
                sidecar_versions,
                sidecar_provenance,
                exit_policy_id,
                exit_policy_version,
                exit_target_multiple,
                exit_max_hold_seconds,
                ts_utc
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, NOW()
            )
            ON CONFLICT (pool_address) DO NOTHING
            RETURNING pool_address
        """
        result = await self.core._execute_query_async(
            query,
            (
                prediction["pool_address"],
                prediction["main_token_address"],
                prediction["buy_probability"],
                prediction["buy_prediction_set"],
                prediction.get("entry_liquidity_usd"),
                prediction["frontier_model_version"],
                prediction["feature_hash_t15"],
                queue_disposition,
                prediction.get("decision_funnel_version"),
                prediction.get("decision_route"),
                prediction.get("decision_reason"),
                self._jsonb_or_none(prediction.get("decision_trace")),
                self._jsonb_or_none(prediction.get("sidecar_versions")),
                self._jsonb_or_none(prediction.get("sidecar_provenance")),
                prediction.get("exit_policy_id"),
                prediction.get("exit_policy_version"),
                prediction.get("exit_target_multiple"),
                prediction.get("exit_max_hold_seconds"),
            ),
            fetch="one",
            session=session,
        )
        return result is not None

    async def record_prediction_funnel_attempt(
        self,
        *,
        pool_address: str,
        runtime_family: str,
        funnel_version: str,
        failure_code: str,
        failure_class: str,
        retry_delay_seconds: int,
        max_attempts_before_alert: int,
        session=None,
    ) -> Dict[str, Any] | None:
        """Record retryable decision-funnel no-decision state without outbox writes."""

        retry_delay_seconds = max(0, int(retry_delay_seconds))
        max_attempts_before_alert = max(1, int(max_attempts_before_alert))
        query = """
            INSERT INTO prediction_funnel_attempts (
                pool_address,
                runtime_family,
                funnel_version,
                attempt_count,
                first_failure_at,
                last_failure_at,
                next_eligible_at,
                last_failure_code,
                last_failure_class,
                alert_state
            ) VALUES (
                %s, %s, %s, 1, NOW(), NOW(), NOW() + (%s * INTERVAL '1 second'),
                %s, %s,
                CASE WHEN 1 >= %s THEN 'alert_due' ELSE 'tracking' END
            )
            ON CONFLICT (pool_address, runtime_family, funnel_version) DO UPDATE SET
                attempt_count = prediction_funnel_attempts.attempt_count + 1,
                last_failure_at = NOW(),
                next_eligible_at = NOW() + (%s * INTERVAL '1 second'),
                last_failure_code = EXCLUDED.last_failure_code,
                last_failure_class = EXCLUDED.last_failure_class,
                alert_state = CASE
                    WHEN prediction_funnel_attempts.attempt_count + 1 >= %s
                        THEN 'alert_due'
                    ELSE prediction_funnel_attempts.alert_state
                END,
                updated_at = NOW()
            RETURNING
                pool_address,
                runtime_family,
                funnel_version,
                attempt_count,
                next_eligible_at,
                alert_state
        """
        return await self.core._execute_query_async(
            query,
            (
                pool_address,
                runtime_family,
                funnel_version,
                retry_delay_seconds,
                failure_code,
                failure_class,
                max_attempts_before_alert,
                retry_delay_seconds,
                max_attempts_before_alert,
            ),
            fetch="one",
            session=session,
        )

    async def get_exit_candidates(
        self, limit: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """Get predictions that are ready for their (T+30m) 'exit' bucket enrichment."""
        config = _get_config()
        query_limit = limit if limit is not None else DEFAULT_PREDICTION_QUERY_LIMIT

        excluded_program_ids = list(
            getattr(config, "PREDICTION_EXCLUDED_PROGRAM_IDS", []) or []
        )
        if excluded_program_ids:
            ph = ", ".join(["%s"] * len(excluded_program_ids))
            program_clause = f"AND COALESCE(p.program_id, '') NOT IN ({ph})"
            program_params: tuple[Any, ...] = tuple(excluded_program_ids)
        else:
            program_clause = ""
            program_params = ()

        # Build time window clause conditionally based on validation harness mode
        if config.SKIP_PREDICTION_TIME_WINDOW:
            # Validation mode: no time bounds, just check for missing exit buckets
            time_clause = "TRUE"
            time_params: tuple[Any, ...] = ()
        else:
            # Production mode: enforce time window
            time_clause = """p.created_time <= NOW() - (%s * INTERVAL '1 minute')
              AND p.created_time >= NOW() - (%s * INTERVAL '1 minute')"""
            time_params = (
                PREDICTION_EXIT_MIN_AGE_MINUTES,
                PREDICTION_EXIT_MAX_AGE_MINUTES,
            )

        query = f"""
            SELECT 
                po.pool_address,
                po.main_token_address,  -- This exists in predictions_outbox
                p.created_time
            FROM predictions_outbox po
            JOIN pools p ON p.pool_address = po.pool_address
            WHERE po.exit_bucket IS NULL
              AND {time_clause}
              {program_clause}
            ORDER BY p.created_time DESC
            LIMIT %s
        """
        params = time_params + program_params + (query_limit,)
        return await self.core._execute_query_async(query, params, fetch="all") or []

    async def get_dense_15s_base_frame(
        self,
        *,
        pool_id: str,
        grid_ts_end: datetime,
        rows: Optional[int] = None,
        pt_lookback_hours: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Fetch a dense 15-second frame from base tables (Option B).

        Args:
            pool_id: Pool address (shared key across `pool_timeseries` and `volume_windows_15s`).
            grid_ts_end: End timestamp for the dense window (will be floored to a 15s boundary).
            rows: Number of 15s rows to return (default from config).
            pt_lookback_hours: Pool timeseries lookback bound for the as-of join (default from config).

        Returns:
            List[Dict[str, Any]]: Rows ordered by `grid_ts` ascending.
        """
        config = _get_config()
        effective_rows = int(
            rows or getattr(config, "PREDICTION_DENSE_15S_ROWS", 60) or 60
        )
        effective_lookback_hours = int(
            pt_lookback_hours
            or getattr(config, "PREDICTION_DENSE_15S_POOL_TIMESERIES_LOOKBACK_HOURS", 6)
            or 6
        )
        aligned_end = align_to_15s_boundary(grid_ts_end)
        params = (pool_id, aligned_end, effective_rows, effective_lookback_hours)
        return (
            await self.core._execute_query_async(
                DENSE_15S_BASE_FRAME_SQL, params, fetch="all"
            )
            or []
        )

    def get_dense_15s_base_frame_df(
        self,
        *,
        pool_id: str,
        grid_ts_end: datetime,
        rows: Optional[int] = None,
        pt_lookback_hours: Optional[int] = None,
    ):
        """Synchronous DataFrame variant of `get_dense_15s_base_frame`.

        This exists for compatibility with the current (non-async) prediction
        feature builder and for local scripts/debugging.
        """
        import pandas as pd

        config = _get_config()
        effective_rows = int(
            rows or getattr(config, "PREDICTION_DENSE_15S_ROWS", 60) or 60
        )
        effective_lookback_hours = int(
            pt_lookback_hours
            or getattr(config, "PREDICTION_DENSE_15S_POOL_TIMESERIES_LOOKBACK_HOURS", 6)
            or 6
        )
        aligned_end = align_to_15s_boundary(grid_ts_end)
        params = (pool_id, aligned_end, effective_rows, effective_lookback_hours)
        result = self.core._execute_query(
            DENSE_15S_BASE_FRAME_SQL, params=params, fetch="all"
        )
        return pd.DataFrame(result or [])

    async def update_exit_prediction(
        self,
        pool_address: str,
        exit_bucket: int,
        model_version: str,
        feature_hash: str,
        session=None,
    ) -> bool:
        """Update an existing prediction record with the 'exit' (sell-side) signal.

        This method is used by the `ExitPredictionWorker` to enrich a previously
        created prediction with its sell target.
        """
        query = """
            UPDATE predictions_outbox 
            SET 
                exit_bucket = %s, 
                exit_model_version = %s, 
                feature_hash_t30 = %s,
                updated_at = NOW()
            WHERE pool_address = %s
            AND exit_bucket IS NULL  -- Prevent double updates
            RETURNING pool_address
        """
        result = await self.core._execute_query_async(
            query,
            (exit_bucket, model_version, feature_hash, pool_address),
            fetch="one",
            session=session,
        )
        return result is not None

    async def get_exit_bucket_status(
        self, pool_address: str
    ) -> Optional[Dict[str, Any]]:
        """Fetch the current exit bucket status for a given pool.

        Returns a dict with at least 'exit_bucket' if the record exists, or None if missing.
        Used by workers to distinguish between race-won updates vs. truly missing records.
        """
        query = """
            SELECT exit_bucket
            FROM predictions_outbox
            WHERE pool_address = %s
        """
        return await self.core._execute_query_async(query, (pool_address,), fetch="one")

    async def insert_complete_prediction(
        self, prediction: Dict[str, Any], session=None
    ) -> bool:
        """Insert a complete prediction (frontier + exit) in one operation.

        This is primarily used for backtesting, simulation, or self-healing
        scenarios where both prediction stages are computed at once.
        """
        query = """
            INSERT INTO predictions_outbox (
                pool_address,
                main_token_address,
                buy_probability,
                buy_prediction_set,
                entry_liquidity_usd,
                frontier_model_version,
                feature_hash_t15,
                exit_bucket,
                exit_model_version,
                feature_hash_t30,
                ts_utc
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
            ON CONFLICT (pool_address) DO UPDATE SET
                entry_liquidity_usd = EXCLUDED.entry_liquidity_usd,
                exit_bucket = EXCLUDED.exit_bucket,
                exit_model_version = EXCLUDED.exit_model_version,
                feature_hash_t30 = EXCLUDED.feature_hash_t30,
                updated_at = NOW()
            RETURNING pool_address
        """
        result = await self.core._execute_query_async(
            query,
            (
                prediction["pool_address"],
                prediction["main_token_address"],
                prediction["buy_probability"],
                prediction["buy_prediction_set"],
                prediction.get("entry_liquidity_usd"),
                prediction["frontier_model_version"],
                prediction["feature_hash_t15"],
                prediction["exit_bucket"],
                prediction["exit_model_version"],
                prediction["feature_hash_t30"],
            ),
            fetch="one",
            session=session,
        )
        return result is not None

    def query_to_df(self, query: str, params=None):
        """Execute SQL query and return results as pandas DataFrame.

        This method provides compatibility with the FeatureBuilder class which
        expects to fetch timeseries data as DataFrames for ML feature generation.

        Args:
            query: SQL query string with %s placeholders
            params: Tuple of parameters for the query

        Returns:
            pandas.DataFrame with query results, or empty DataFrame if no results
        """
        import pandas as pd

        # Use synchronous query execution (FeatureBuilder is not async)
        result = self.core._execute_query(query, params=params, fetch="all")

        if result:
            # DictRow objects from psycopg2.extras.DictCursor work directly with pd.DataFrame
            # Column names are preserved automatically
            return pd.DataFrame(result)
        else:
            # Return empty DataFrame to maintain compatibility with existing code
            # that checks for .empty attribute
            return pd.DataFrame()

    def _execute_query(self, query: str, params=None, fetch="one"):
        """Compatibility method for ModelLoader which expects direct query access.

        This delegates to the core's _execute_query method to maintain backward
        compatibility with components that were written for DatabaseHandler.

        Args:
            query: SQL query string
            params: Query parameters
            fetch: 'one', 'all', or None

        Returns:
            Query results based on fetch parameter
        """
        return self.core._execute_query(query, params=params, fetch=fetch)
