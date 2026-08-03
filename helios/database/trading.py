# helios/database/trading.py
"""Trading Service data access layer.

Handles all database operations for trade execution and position management.
"""

from dataclasses import dataclass
from decimal import Decimal
from datetime import datetime
from typing import List, Dict, Any, Optional, Sequence
import json
import psycopg2
from psycopg2.extras import Json
import logging

from helios.database.core import DbCore, DbQueryParams
from helios.database.exceptions import QueryError
from helios.pricing.sol_usd_committee import (
    ORACLE_COMMITTEE_EXPECTATION_BY_POOL,
    SolUsdCommitteeSnapshot,
)
from helios.trading.result_types import (
    PositionCreateFailed,
    PositionCreated,
    PositionExists,
    PositionResult,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BankrollRow:
    """Typed singleton-row view of ``trading_bankroll``."""

    bankroll_id: int
    balance_usd: Decimal
    updated_ts: datetime | None


@dataclass(frozen=True)
class BankrollBootstrapState:
    """Typed safety-state view for bootstrap and one-off bankroll correction."""

    executed_trade_count: int
    open_position_count: int
    pending_capital_reservation_count: int
    unreconciled_trade_intent_count: int
    unreconciled_maintenance_intent_count: int

    @property
    def unreconciled_trade_or_maintenance_intent_count(self) -> int:
        """Return the combined unreconciled trade/maintenance intent count."""
        return (
            self.unreconciled_trade_intent_count
            + self.unreconciled_maintenance_intent_count
        )

    @property
    def is_fresh_environment(self) -> bool:
        """Return whether the runtime appears never to have traded."""
        return (
            self.executed_trade_count == 0
            and self.open_position_count == 0
            and self.pending_capital_reservation_count == 0
            and self.unreconciled_trade_or_maintenance_intent_count == 0
        )

    @property
    def correction_apply_allowed(self) -> bool:
        """Return whether the one-off correction preconditions are satisfied."""
        return (
            self.pending_capital_reservation_count == 0
            and self.unreconciled_trade_or_maintenance_intent_count == 0
        )


@dataclass(frozen=True)
class BankrollDriftRuntimeContext:
    """Typed runtime-context counts for Phase B bankroll drift detection."""

    pending_capital_reservation_count: int
    unreconciled_trade_intent_count: int
    unreconciled_maintenance_intent_count: int


class TradingDataAccess:
    """Data access layer for trading operations with capital management and position tracking.

    This class encapsulates all database interactions required by the trading
    service, including managing the bankroll, creating and updating positions,
    and claiming predictions from the outbox for processing.
    """

    def __init__(self, core: DbCore):
        """
        Initialize trading data access with a shared DbCore instance.

        Args:
            core: The shared DbCore instance that owns the connection pool
        """
        self.core = core
        self.logger = logging.getLogger(f"{self.__class__.__name__}")
        self._prediction_quote_expression: str | None = None

    @property
    def transaction_session(self):
        """Pass-through to core transaction_session for backward compatibility."""
        return self.core.transaction_session

    # ---------- helpers ----------
    @staticmethod
    def _build_prediction_claim_query(*, quote_expression: str) -> str:
        """Build the queue-claim query for the resolved pool quote expression."""
        return f"""
            SELECT
                po.pool_address,
                po.main_token_address,
                po.buy_probability,
                po.buy_prediction_set,
                po.entry_liquidity_usd,
                po.frontier_model_version,
                po.exit_bucket,
                po.exit_model_version,
                po.feature_hash_t15,
                po.feature_hash_t30,
                po.ts_utc,
                po.creation_time,
                po.reserved_amount_usd,
                po.in_flight,
                po.claimed_by,
                po.exit_policy_id,
                po.exit_policy_version,
                po.exit_target_multiple,
                po.exit_max_hold_seconds,
                p.program_id,
                {quote_expression} AS quote_mint
            FROM predictions_outbox po
            JOIN pools p ON po.pool_address = p.pool_address
            WHERE po.processed = FALSE
            AND po.skipped IS NOT TRUE
            AND po.queue_disposition = 'trading_claimable'
            AND po.in_flight = FALSE  -- NEW: Not already claimed
            ORDER BY po.ts_utc ASC
            LIMIT %s
            FOR UPDATE OF po SKIP LOCKED;
        """

    @staticmethod
    def _is_missing_pool_quote_column_error(error: Exception) -> bool:
        """Return True when the pools table is missing the legacy quote_mint column."""
        message = str(error).lower()
        return "quote_mint" in message and "does not exist" in message

    async def _resolve_prediction_quote_expression(self) -> str:
        """Resolve the current pools quote expression once per DAL instance."""
        if self._prediction_quote_expression is not None:
            return self._prediction_quote_expression

        rows = await self.core._execute_query_async(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'pools'
            """,
            fetch="all",
        )
        if not isinstance(rows, list):
            self._prediction_quote_expression = "p.quote_mint"
            return self._prediction_quote_expression

        column_names = {
            str(row.get("column_name"))
            for row in rows
            if isinstance(row, dict) and row.get("column_name")
        }
        has_token1_address = "token1_address" in column_names
        has_token2_address = "token2_address" in column_names
        has_quote_mint = "quote_mint" in column_names
        has_settlement_mint = "settlement_mint" in column_names

        orientation_fallback: str | None = None
        if has_token1_address and has_token2_address:
            orientation_fallback = (
                "CASE "
                "WHEN po.main_token_address = p.token1_address THEN p.token2_address "
                "WHEN po.main_token_address = p.token2_address THEN p.token1_address "
                "ELSE p.token2_address "
                "END"
            )

        if has_settlement_mint:
            if orientation_fallback is not None and has_quote_mint:
                self._prediction_quote_expression = (
                    "COALESCE(p.settlement_mint, p.quote_mint, "
                    f"{orientation_fallback})"
                )
            elif has_quote_mint:
                self._prediction_quote_expression = (
                    "COALESCE(p.settlement_mint, p.quote_mint)"
                )
            elif orientation_fallback is not None:
                self._prediction_quote_expression = (
                    f"COALESCE(p.settlement_mint, {orientation_fallback})"
                )
            else:
                self._prediction_quote_expression = "p.settlement_mint"
        elif has_quote_mint:
            self._prediction_quote_expression = "p.quote_mint"
        elif orientation_fallback is not None:
            self._prediction_quote_expression = orientation_fallback
        elif has_token2_address:
            self._prediction_quote_expression = "p.token2_address"
        else:
            raise QueryError(
                "Failed to get and lock predictions: pools schema is missing both "
                "settlement_mint, quote_mint, and token2_address"
            )
        return self._prediction_quote_expression

    @staticmethod
    def _json_sanitize(value: Any) -> Optional[dict]:
        """Sanitize objects for JSON serialization by handling Pydantic models."""

        def _default(o):
            try:
                if hasattr(o, "model_dump"):
                    return o.model_dump()
                if hasattr(o, "dict"):
                    return o.dict()
                if hasattr(o, "__dict__"):
                    return o.__dict__
            except Exception:
                pass
            return str(o)

        try:
            return json.loads(json.dumps(value, default=_default))
        except Exception:
            return None

    # ---------- Backward Compatibility ----------
    async def _execute_query_async(
        self,
        query: str,
        params: DbQueryParams = (),
        fetch: Optional[str] = None,
        session: Optional[Any] = None,
    ) -> Any:
        """Pass-through to DbCore for backward compatibility with DatabaseHandler interface.

        Components migrated from DatabaseHandler expect this method to exist,
        including the accepted tuple-or-mapping query-parameter contract.
        """
        return await self.core._execute_query_async(
            query, params, fetch=fetch, session=session
        )

    # ========== Liquidity freshness ==========
    async def get_pool_liquidity_age_seconds(
        self, pool_address: str, session: Optional[Any] = None
    ) -> Optional[Decimal]:
        """Get the age in seconds of the most recent liquidity data for a pool."""
        query = """
            SELECT EXTRACT(EPOCH FROM (NOW() - MAX(timestamp)))::numeric AS age_seconds
            FROM pool_timeseries
            WHERE pool_address = %s
        """
        row = await self.core._execute_query_async(
            query, (pool_address,), fetch="one", session=session
        )
        if not row or row["age_seconds"] is None:
            return None
        return Decimal(str(row["age_seconds"]))

    # ========== Position Management ==========

    async def insert_open_position(
        self,
        pool_address: str,
        token_mint_address: str,
        tx_sig_entry: str,
        entry_price_usd: Decimal,
        entry_qty: Decimal,
        settlement_mint: str,
        payout_bucket: int | None = None,
        target_multiple: Decimal | None = Decimal("4.0"),
        max_hold_hours: int = 6,
        session: Optional[Any] = None,
    ) -> PositionResult:
        """Create a new trading position record with entry details.

        Returns:
            PositionResult describing whether the row was inserted, already
            existed, or failed due to an unexpected persistence error.
        """
        query = """
            INSERT INTO open_positions (
                pool_address,
                token_mint_address,
                tx_sig_entry,
                entry_price_usd,
                entry_qty,
                settlement_mint,
                payout_bucket,
                target_multiple,
                max_hold_hours
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tx_sig_entry) DO NOTHING
            RETURNING id;
        """
        try:
            params = (
                pool_address,
                token_mint_address,
                tx_sig_entry,
                entry_price_usd,
                entry_qty,
                settlement_mint,
                payout_bucket,
                target_multiple,
                max_hold_hours,
            )
            result = await self.core._execute_query_async(
                query, params=params, fetch="one", session=session
            )
            if result:
                return PositionCreated(position_id=result["id"])
            return PositionExists(
                code="duplicate_tx_sig",
                message=(
                    "Open position insert produced no row for tx signature "
                    f"{tx_sig_entry}"
                ),
            )
        except psycopg2.errors.UniqueViolation:
            try:
                self.logger.warning(
                    f"Could not insert open position for pool {pool_address} due to a unique constraint violation on the active pool index."
                )
            except Exception:
                pass
            return PositionExists(
                code="active_position_conflict",
                message=(
                    "Could not insert open position for pool "
                    f"{pool_address} due to active position conflict"
                ),
            )
        except Exception as e:
            try:
                self.logger.error(
                    f"Failed to insert open position for pool {pool_address}: {e}"
                )
            except Exception:
                pass
            return PositionCreateFailed(
                code="db_error",
                message=f"Failed to insert open position for {pool_address}: {e}",
            )

    async def update_position_enrichment(
        self,
        position_id: int,
        exit_bucket: int | None,
        target_multiple: Decimal | None,
        session: Optional[Any] = None,
    ) -> bool:
        """Update a position with exit bucket and target multiple from ML predictions.

        Notes:
            The "exit_bucket" parameter maps to the database column
            open_positions.payout_bucket.
        """
        query = """
            UPDATE open_positions 
            SET payout_bucket = %s, target_multiple = %s 
            WHERE id = %s AND status = 'OPEN';
        """
        try:
            rowcount = await self.core._execute_query_async(
                query,
                (exit_bucket, target_multiple, position_id),
                fetch="rowcount",
                session=session,
            )
            return rowcount > 0
        except Exception as e:
            try:
                self.logger.error(
                    f"Failed to update position enrichment for position {position_id}: {e}"
                )
            except Exception:
                pass
            raise QueryError("Failed to update position enrichment") from e

    async def update_position_status(
        self, position_id: int, status: str, session: Optional[Any] = None
    ) -> bool:
        """Update the status of a position (e.g., 'OPEN', 'SOLD', 'ERROR')."""
        query = """
            UPDATE open_positions 
            SET status = %s, closed_ts = CASE WHEN %s != 'OPEN' THEN NOW() ELSE NULL END
            WHERE id = %s;
        """
        try:
            rowcount = await self.core._execute_query_async(
                query, (status, status, position_id), fetch="rowcount", session=session
            )
            return rowcount > 0
        except Exception as e:
            try:
                self.logger.error(
                    f"Failed to update position status for position {position_id}: {e}"
                )
            except Exception:
                pass
            raise QueryError("Failed to update position status") from e

    async def get_positions_by_status(
        self, statuses: List[str], limit: int = 100
    ) -> List[Dict[str, Any]]:
        """Retrieve all open positions, optionally filtered by various criteria."""
        query = """
            SELECT * FROM open_positions 
            WHERE status = ANY(%s) 
            ORDER BY opened_ts DESC 
            LIMIT %s;
        """
        try:
            results = await self.core._execute_query_async(
                query, (statuses, limit), fetch="all"
            )
            return results or []
        except Exception as e:
            try:
                self.logger.error(f"Failed to get positions by status: {e}")
            except Exception:
                pass
            raise QueryError("Failed to get positions by status") from e

    async def get_recent_positions_for_pool(
        self,
        pool_address: str,
        statuses: List[str],
        since_minutes: int,
        limit: int = 100,
        session: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """Retrieve recent positions for a specific pool within a cooldown window.

        Args:
            pool_address: Pool to filter by.
            statuses: List of statuses to include (e.g., ['SOLD','ERROR','OPEN','PENDING_EXIT']).
            since_minutes: Only positions opened within this many minutes are returned.
            limit: Max rows.

        Returns:
            List of positions as dicts.
        """
        query = """
            SELECT *
            FROM open_positions
            WHERE pool_address = %s
              AND status = ANY(%s)
              AND opened_ts >= NOW() - make_interval(mins => %s)
            ORDER BY opened_ts DESC
            LIMIT %s
        """
        try:
            results = await self.core._execute_query_async(
                query,
                (pool_address, statuses, since_minutes, limit),
                fetch="all",
                session=session,
            )
            return results or []
        except Exception as e:
            try:
                self.logger.error(
                    f"Failed to get recent positions for pool {pool_address}: {e}"
                )
            except Exception:
                pass
            raise QueryError("Failed to get recent positions for pool") from e

    async def get_and_lock_monitor_candidates(
        self, session: Any, limit: int
    ) -> List[Dict[str, Any]]:
        """Get and lock a batch of open positions that need price monitoring.

        Uses `SELECT ... FOR UPDATE SKIP LOCKED` to allow multiple price monitor
        instances to work on the `open_positions` table concurrently without deadlocks.

        A position is reachable for monitoring whenever it has either a
        ``target_multiple`` (price-based take-profit) or a ``max_hold_hours``
        (time-based timeout). Filtering on ``target_multiple`` alone would
        make timeout-only positions invisible to the monitor and so unreachable
        for the ``max_hold_time_reached`` exit rule.
        """
        query = """
            SELECT * FROM open_positions
            WHERE status = 'OPEN'
              AND (target_multiple IS NOT NULL OR max_hold_hours IS NOT NULL)
            ORDER BY opened_ts ASC
            LIMIT %s
            FOR UPDATE SKIP LOCKED;
        """
        try:
            await session.execute(query, (limit,))
            results = await session.fetchall()
            return [dict(row) for row in results] if results else []
        except Exception as e:
            try:
                self.logger.error(f"Failed to get and lock monitor candidates: {e}")
            except Exception:
                pass
            raise QueryError("Failed to get and lock monitor candidates") from e

    # ========== Prediction Queue Operations ==========

    async def get_and_lock_unprocessed_predictions(
        self,
        session: Any,
        limit: int,
        worker_id: str,  # NEW: Worker identifier for claims
    ) -> List[Dict[str, Any]]:
        """Atomically claim a batch of unprocessed predictions for worker processing.

        This method uses `SELECT ... FOR UPDATE SKIP LOCKED` to find and lock
        unclaimed predictions. It then updates these rows to mark them as
        "in-flight" and records the `worker_id` that claimed them. This is the
        core mechanism of the three-phase transaction pattern for trade execution.
        """
        quote_expression = await self._resolve_prediction_quote_expression()
        query = self._build_prediction_claim_query(quote_expression=quote_expression)
        try:
            await session.execute(query, (limit,))
            results = await session.fetchall()
            predictions = [dict(row) for row in results] if results else []

            # Mark them as in-flight (claimed by this worker)
            if predictions:
                pool_addresses = [p["pool_address"] for p in predictions]
                claim_query = """
                    UPDATE predictions_outbox
                    SET in_flight = TRUE,
                        claimed_by = %s,
                        claimed_at = NOW()
                    WHERE pool_address = ANY(%s)
                """
                await session.execute(claim_query, (worker_id, pool_addresses))

            return predictions

        except Exception as e:
            try:
                self.logger.error(f"Failed to get and lock predictions: {e}")
            except Exception:
                pass
            raise QueryError("Failed to get and lock predictions") from e

    async def persist_capital_reservation(
        self, session: Any, pool_address: str, amount_usd: Decimal
    ) -> None:
        """Persist the reserved capital amount against a prediction for crash recovery.

        This is a critical step in the three-phase pattern. After capital is
        reserved, this links the reservation to the claimed prediction, allowing
        the reaper process to find and refund it if the worker crashes.
        """
        query = """
            UPDATE predictions_outbox
            SET reserved_amount_usd = %s
            WHERE pool_address = %s
        """
        await session.execute(query, (amount_usd, pool_address))

    async def clear_claims_and_mark_processed(
        self, session: Any, pool_addresses: List[str]
    ) -> None:
        """Clear claims on predictions and mark them as successfully processed.

        This is the final step for a successful trade in the three-phase pattern.
        """
        if not pool_addresses:
            return
        query = """
            UPDATE predictions_outbox
            SET processed = TRUE,
                in_flight = FALSE,
                claimed_by = NULL,
                claimed_at = NULL,
                reserved_amount_usd = NULL
            WHERE pool_address = ANY(%s)
        """
        await session.execute(query, (pool_addresses,))

    async def clear_claims_and_mark_failed(
        self, session: Any, pool_addresses: List[str]
    ) -> None:
        """Clear claims on predictions and mark them as skipped or failed.

        This is the final step for a failed trade or a skipped prediction.
        """
        if not pool_addresses:
            return
        query = """
            UPDATE predictions_outbox
            SET skipped = TRUE,
                in_flight = FALSE,
                claimed_by = NULL,
                claimed_at = NULL,
                reserved_amount_usd = NULL
            WHERE pool_address = ANY(%s)
        """
        await session.execute(query, (pool_addresses,))

    async def clear_claim_after_reservation_rollback(
        self, session: Any, pool_address: str
    ) -> None:
        """Clear a single claim after reservation rollback has already succeeded.

        This fallback path exists for startup reconciliation. Once the bankroll
        reservation has been safely rolled back, the prediction must no longer
        look refundable to the stale-claim reaper, even if the higher-level
        cleanup transaction failed.
        """
        query = """
            UPDATE predictions_outbox
            SET skipped = TRUE,
                in_flight = FALSE,
                claimed_by = NULL,
                claimed_at = NULL,
                reserved_amount_usd = NULL
            WHERE pool_address = %s
        """
        await session.execute(query, (pool_address,))

    async def get_stale_claims(self, timeout_minutes: int = 10) -> List[Dict[str, Any]]:
        """Find prediction claims that are stale (likely from a crashed worker).

        This method is used by the reaper process to identify predictions that
        were claimed but never resolved within a defined timeout period.
        """
        query = """
            SELECT
                pool_address,
                reserved_amount_usd,
                claimed_by,
                claimed_at,
                exit_policy_id,
                exit_policy_version,
                exit_target_multiple,
                exit_max_hold_seconds
            FROM predictions_outbox
            WHERE in_flight = TRUE
            AND claimed_at < NOW() - INTERVAL '%s minutes'
        """
        try:
            results = await self.core._execute_query_async(
                query, (timeout_minutes,), fetch="all"
            )
            return results or []
        except Exception as e:
            try:
                self.logger.error(f"Failed to get stale claims: {e}")
            except Exception:
                pass
            raise QueryError("Failed to get stale claims") from e

    async def clear_stale_claim(
        self, session: Any, pool_address: str
    ) -> Optional[Decimal]:
        """Clear a stale claim and return any associated reserved capital for refunding.

        This is executed by the reaper process. It atomically clears the claim
        and returns the pre-clear `reserved_amount_usd` so it can be refunded to
        the bankroll.
        """
        query = """
            WITH existing_claim AS (
                SELECT reserved_amount_usd
                FROM predictions_outbox
                WHERE pool_address = %s
                FOR UPDATE
            ),
            cleared_claim AS (
                UPDATE predictions_outbox
                SET in_flight = FALSE,
                    claimed_by = NULL,
                    claimed_at = NULL,
                    skipped = TRUE,
                    reserved_amount_usd = NULL
                WHERE pool_address = %s
                RETURNING 1
            )
            SELECT existing_claim.reserved_amount_usd AS reserved_amount_usd
            FROM existing_claim
            JOIN cleared_claim ON TRUE
        """
        await session.execute(query, (pool_address, pool_address))
        result = await session.fetchone()
        return (
            Decimal(str(result["reserved_amount_usd"]))
            if result and result["reserved_amount_usd"]
            else None
        )

    async def mark_predictions_failed(
        self, session: Any, pool_addresses: List[str]
    ) -> None:
        """Mark predictions as failed (legacy alias)."""
        return await self.clear_claims_and_mark_failed(session, pool_addresses)

    async def mark_predictions_processed(
        self, session: Any, prediction_ids: List[int]
    ) -> None:
        """Mark predictions as processed (legacy method)."""
        if not prediction_ids:
            return
        query = """
            UPDATE predictions_outbox 
            SET processed = TRUE 
            WHERE id = ANY(%s);
        """
        try:
            await session.execute(query, (prediction_ids,))
        except Exception as e:
            try:
                self.logger.error(f"Failed to mark predictions as processed: {e}")
            except Exception:
                pass
            raise QueryError("Failed to mark predictions as processed") from e

    async def mark_predictions_skipped(
        self, session: Any, pool_addresses: List[str]
    ) -> None:
        """Mark predictions skipped and clear any durable claim metadata."""
        if not pool_addresses:
            return
        try:
            await self.clear_claims_and_mark_failed(session, pool_addresses)
        except Exception as e:
            try:
                self.logger.error(f"Failed to mark predictions as skipped: {e}")
            except Exception:
                pass
            raise QueryError("Failed to mark predictions as skipped") from e

    # ========== Bankroll Operations ==========

    async def get_bankroll_balance(self) -> Optional[Decimal]:
        """Get the current total bankroll balance from the database."""
        query = "SELECT balance_usd FROM trading_bankroll WHERE id = 1;"
        try:
            result = await self.core._execute_query_async(query, fetch="one")
            return Decimal(str(result["balance_usd"])) if result else None
        except Exception as e:
            try:
                self.logger.error(f"Failed to get bankroll balance: {e}")
            except Exception:
                pass
            raise QueryError("Failed to get bankroll balance") from e

    async def get_bankroll_row(self) -> BankrollRow | None:
        """Return the singleton bankroll row when present."""
        query = """
            SELECT id, balance_usd, updated_ts
            FROM trading_bankroll
            WHERE id = 1
        """
        try:
            result = await self.core._execute_query_async(query, fetch="one")
            if result is None:
                return None
            updated_ts = result.get("updated_ts")
            normalized_updated_ts = (
                updated_ts if isinstance(updated_ts, datetime) else None
            )
            return BankrollRow(
                bankroll_id=int(result["id"]),
                balance_usd=Decimal(str(result["balance_usd"])),
                updated_ts=normalized_updated_ts,
            )
        except Exception as e:
            try:
                self.logger.error(f"Failed to get bankroll row: {e}")
            except Exception:
                pass
            raise QueryError("Failed to get bankroll row") from e

    async def get_bankroll_bootstrap_state(self) -> BankrollBootstrapState:
        """Return the typed safety state for bootstrap/correction decisions."""
        query = """
            SELECT
                (SELECT COUNT(*) FROM executed_trades) AS executed_trade_count,
                (SELECT COUNT(*) FROM open_positions) AS open_position_count,
                (
                    SELECT COUNT(*)
                    FROM capital_reservations
                    WHERE status = 'PENDING'
                ) AS pending_capital_reservation_count,
                (
                    SELECT COUNT(*)
                    FROM execution_intents
                    WHERE intent_scope = 'trade'
                      AND (
                          execution_status = 'manual_required'
                          OR (
                              execution_status IN ('pending', 'executed')
                              AND reconciled_at IS NULL
                          )
                      )
                ) AS unreconciled_trade_intent_count,
                (
                    SELECT COUNT(*)
                    FROM execution_intents
                    WHERE intent_scope = 'maintenance'
                      AND (
                          execution_status = 'manual_required'
                          OR (
                              execution_status IN ('pending', 'executed')
                              AND reconciled_at IS NULL
                          )
                      )
                ) AS unreconciled_maintenance_intent_count
        """
        try:
            result = await self.core._execute_query_async(query, fetch="one")
            if result is None:
                raise QueryError("Missing bankroll bootstrap state result")
            return BankrollBootstrapState(
                executed_trade_count=int(result["executed_trade_count"]),
                open_position_count=int(result["open_position_count"]),
                pending_capital_reservation_count=int(
                    result["pending_capital_reservation_count"]
                ),
                unreconciled_trade_intent_count=int(
                    result["unreconciled_trade_intent_count"]
                ),
                unreconciled_maintenance_intent_count=int(
                    result["unreconciled_maintenance_intent_count"]
                ),
            )
        except QueryError:
            raise
        except Exception as e:
            try:
                self.logger.error(f"Failed to get bankroll bootstrap state: {e}")
            except Exception:
                pass
            raise QueryError("Failed to get bankroll bootstrap state") from e

    async def get_bankroll_drift_runtime_context(self) -> BankrollDriftRuntimeContext:
        """Return the lightweight per-interval counts needed by the drift detector."""
        query = """
            SELECT
                (
                    SELECT COUNT(*)
                    FROM capital_reservations
                    WHERE status = 'PENDING'
                ) AS pending_capital_reservation_count,
                (
                    SELECT COUNT(*)
                    FROM execution_intents
                    WHERE intent_scope = 'trade'
                      AND (
                          execution_status = 'manual_required'
                          OR (
                              execution_status IN ('pending', 'executed')
                              AND reconciled_at IS NULL
                          )
                      )
                ) AS unreconciled_trade_intent_count,
                (
                    SELECT COUNT(*)
                    FROM execution_intents
                    WHERE intent_scope = 'maintenance'
                      AND (
                          execution_status = 'manual_required'
                          OR (
                              execution_status IN ('pending', 'executed')
                              AND reconciled_at IS NULL
                          )
                      )
                ) AS unreconciled_maintenance_intent_count
        """
        try:
            result = await self.core._execute_query_async(query, fetch="one")
            if result is None:
                raise QueryError("Missing bankroll drift runtime context result")
            return BankrollDriftRuntimeContext(
                pending_capital_reservation_count=int(
                    result["pending_capital_reservation_count"]
                ),
                unreconciled_trade_intent_count=int(
                    result["unreconciled_trade_intent_count"]
                ),
                unreconciled_maintenance_intent_count=int(
                    result["unreconciled_maintenance_intent_count"]
                ),
            )
        except QueryError:
            raise
        except Exception as e:
            try:
                self.logger.error(f"Failed to get bankroll drift runtime context: {e}")
            except Exception:
                pass
            raise QueryError("Failed to get bankroll drift runtime context") from e

    async def upsert_bankroll_balance(
        self,
        balance_usd: Decimal,
        session: Optional[Any] = None,
    ) -> Decimal:
        """Insert or replace the singleton bankroll balance."""
        query = """
            INSERT INTO trading_bankroll (id, balance_usd, updated_ts)
            VALUES (1, %s, NOW())
            ON CONFLICT (id) DO UPDATE
            SET balance_usd = EXCLUDED.balance_usd,
                updated_ts = NOW()
            RETURNING balance_usd
        """
        try:
            if session:
                await session.execute(query, (balance_usd,))
                result = await session.fetchone()
            else:
                result = await self.core._execute_query_async(
                    query, (balance_usd,), fetch="one"
                )
            if result is None:
                raise QueryError("Bankroll upsert returned no row")
            return Decimal(str(result["balance_usd"]))
        except QueryError:
            raise
        except Exception as e:
            try:
                self.logger.error(f"Failed to upsert bankroll balance: {e}")
            except Exception:
                pass
            raise QueryError("Failed to upsert bankroll balance") from e

    async def reserve_capital_atomic(
        self,
        amount_usd: Decimal,
        min_reserve_usd: Decimal,  # NEW parameter
        session: Optional[Any] = None,
    ) -> Optional[Decimal]:
        """
        Atomically reserve capital from the bankroll while maintaining minimum reserve.
        Returns new balance if successful, None if insufficient funds or would violate reserve.

        Args:
            amount_usd: Amount to reserve for the trade
            min_reserve_usd: Minimum balance that must remain after reservation
            session: Optional transaction session
        """
        # CRITICAL: This query enforces the reserve at the database level
        # preventing race conditions between concurrent workers
        query = """
            UPDATE trading_bankroll 
            SET balance_usd = balance_usd - %s, 
                updated_ts = NOW()
            WHERE id = 1 
              AND balance_usd >= %s                    -- Must have enough for the trade
              AND (balance_usd - %s) >= %s             -- Must maintain minimum reserve after trade
            RETURNING balance_usd;
        """

        try:
            # Parameters: (amount, amount, amount, min_reserve)
            params = (amount_usd, amount_usd, amount_usd, min_reserve_usd)

            if session:
                await session.execute(query, params)
                result = await session.fetchone()
            else:
                result = await self.core._execute_query_async(
                    query, params, fetch="one"
                )

            if result:
                new_balance = Decimal(str(result["balance_usd"]))
                self.logger.debug(
                    f"Reserved ${amount_usd:.2f}. New balance: ${new_balance:.2f} "
                    f"(reserve maintained: ${min_reserve_usd:.2f})"
                )
                return new_balance
            else:
                self.logger.debug(
                    f"Could not reserve ${amount_usd:.2f}: would violate minimum reserve "
                    f"of ${min_reserve_usd:.2f}"
                )
                return None

        except Exception as e:
            try:
                self.logger.error(f"Failed to reserve capital atomically: {e}")
            except Exception:
                pass
            raise QueryError("Failed to reserve capital") from e

    async def commit_settlement_atomic(
        self, amount_usd: Decimal, session: Optional[Any] = None
    ) -> Optional[Decimal]:
        """Atomically commit a trade settlement to the bankroll.

        Can be positive (profit/refund) or negative (loss). This is the complement
        to reserve_capital_atomic, used to return funds after trade completion.

        Args:
            amount_usd: Amount to add (positive) or subtract (negative) from bankroll
            session: Optional transaction session for atomicity

        Returns:
            New balance after settlement, or None on failure

        Note:
            Unlike reserve_capital_atomic, this does NOT enforce minimum reserve
            because we must always be able to record losses.
        """
        query = """
            UPDATE trading_bankroll 
            SET balance_usd = balance_usd + %s, updated_ts = NOW()
            WHERE id = 1
            RETURNING balance_usd;
        """
        try:
            if session:
                await session.execute(query, (amount_usd,))
                result = await session.fetchone()
            else:
                result = await self.core._execute_query_async(
                    query, (amount_usd,), fetch="one"
                )
            return Decimal(str(result["balance_usd"])) if result else None
        except Exception as e:
            try:
                self.logger.error(f"Failed to commit settlement atomically: {e}")
            except Exception:
                pass
            raise QueryError("Failed to commit settlement") from e

    # ========== Trade Logging ==========

    async def insert_executed_trade(
        self, session: Any, trade_data: Dict[str, Any]
    ) -> Optional[int]:
        """Insert an executed trade record into the database.

        Records the details of a completed trade including transaction signature,
        quantities, prices, fees, and P&L. Uses ON CONFLICT DO NOTHING to handle
        duplicate transaction signatures gracefully.

        Args:
            session: Transaction session (required for atomicity)
            trade_data: Dictionary containing trade details:
                - position_id: ID of the associated position
                - pool_address: Address of the liquidity pool
                - side: 'buy' or 'sell'
                - tx_sig: Solana transaction signature (unique)
                - qty: Token quantity traded
                - price_usd: Execution price in USD
                - input_mint: Mint spent by the trade
                - output_mint: Mint received by the trade
                - fee_lamports: Transaction fee in lamports
                - pnl_usd: Profit/loss in USD (for sells)
                - quote_slippage_bps: Slippage in basis points
                - slot: Solana slot number
                - block_time: Block timestamp

        Returns:
            Trade ID if inserted successfully, None if duplicate tx_sig

        Raises:
            QueryError: If database operation fails
        """
        # Persist both sides of the receipt so durable history
        # captures the full contract (stable spent + token received for BUY,
        # token sold + stable received for SELL) rather than only the
        # side-specific ``qty`` legacy column.
        query = """
            INSERT INTO executed_trades (
                position_id, pool_address, side, tx_sig, qty, qty_in, qty_out,
                price_usd, input_mint, output_mint,
                fee_sol_lamports, fee_usd, fee_estimated, fx_rate, fx_estimated,
                pnl_usd, quote_slippage_bps, slot, block_time
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tx_sig) DO NOTHING
            RETURNING id;
        """
        params = (
            trade_data.get("position_id"),
            trade_data.get("pool_address"),
            trade_data.get("side"),
            trade_data.get("tx_sig"),
            trade_data.get("qty"),
            trade_data.get("qty_in"),
            trade_data.get("qty_out"),
            trade_data.get("price_usd"),
            trade_data.get("input_mint"),
            trade_data.get("output_mint"),
            trade_data.get(
                "fee_sol_lamports", trade_data.get("fee_lamports")
            ),  # Support both names
            trade_data.get("fee_usd"),
            trade_data.get("fee_estimated"),
            trade_data.get("fx_rate"),
            trade_data.get("fx_estimated"),
            trade_data.get("pnl_usd"),
            trade_data.get("quote_slippage_bps"),
            trade_data.get("slot"),
            trade_data.get("block_time"),
        )
        try:
            await session.execute(query, params)
            result = await session.fetchone()
            return result["id"] if result else None
        except Exception as e:
            try:
                self.logger.error(f"Failed to insert executed trade: {e}")
            except Exception:
                pass
            raise QueryError("Failed to insert executed trade") from e

    async def get_buy_fee_for_position(self, position_id: int) -> Optional[Decimal]:
        """Return the BUY-side ``fee_usd`` for a position, or ``None`` if unavailable.

        Entry fees are included in realized SELL PnL. When the BUY trade row is
        missing or the fee column is NULL, the caller gracefully falls back to
        fee-exclusive PnL.

        Args:
            position_id: The open position id whose BUY fee should be fetched.

        Returns:
            The stored ``fee_usd`` as ``Decimal``, or ``None`` if the row is
            absent or stores NULL.
        """
        if position_id is None:
            return None
        query = """
            SELECT fee_usd
            FROM executed_trades
            WHERE position_id = %s AND side = 'BUY'
            ORDER BY id ASC
            LIMIT 1;
        """
        try:
            result = await self.core._execute_query_async(
                query, (position_id,), fetch="one"
            )
        except Exception as e:
            try:
                self.logger.error(
                    f"Failed to fetch BUY fee for position {position_id}: {e}"
                )
            except Exception:
                pass
            return None
        if not result:
            return None
        fee_usd_raw = result.get("fee_usd")
        if fee_usd_raw is None:
            return None
        try:
            return Decimal(str(fee_usd_raw))
        except Exception:
            return None

    # ========== Shared Queries ==========

    async def get_latest_liquidity(self, pool_address: str) -> Optional[Decimal]:
        """Get the latest liquidity value for a pool.

        Queries the pool_timeseries table for the most recent liquidity_usd
        value. Used for risk checks and position sizing.

        Args:
            pool_address: The pool to query

        Returns:
            Latest liquidity in USD as Decimal, or None if no data

        Raises:
            QueryError: If database operation fails
        """
        query = """
            SELECT liquidity_usd 
            FROM pool_timeseries 
            WHERE pool_address = %s 
            ORDER BY timestamp DESC 
            LIMIT 1;
        """
        try:
            result = await self.core._execute_query_async(
                query, (pool_address,), fetch="one"
            )
            return Decimal(str(result["liquidity_usd"])) if result else None
        except Exception as e:
            try:
                self.logger.error(
                    f"Failed to get latest liquidity for pool {pool_address}: {e}"
                )
            except Exception:
                pass
            raise QueryError(
                f"Failed to get latest liquidity for pool {pool_address}"
            ) from e

    async def get_latest_liquidity_with_timestamp(
        self, pool_address: str
    ) -> Optional[Dict[str, Any]]:
        """Get latest liquidity value with its timestamp for freshness checking.

        Returns both the liquidity value and when it was recorded. Critical for
        the fresh-liquidity override pattern where stale predictions can still
        be processed if liquidity data is recent.

        Args:
            pool_address: The pool to query

        Returns:
            Dictionary with 'liquidity_usd' (Decimal) and 'timestamp' (datetime),
            or None if no data exists

        Raises:
            QueryError: If database operation fails

        Note:
            Used in conjunction with LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS to
            determine if a stale prediction can still be processed.
        """
        query = """
            SELECT liquidity_usd, timestamp
            FROM pool_timeseries
            WHERE pool_address = %s
            ORDER BY timestamp DESC
            LIMIT 1
        """

        try:
            result = await self.core._execute_query_async(
                query, (pool_address,), fetch="one"
            )

            if result:
                return {
                    "liquidity_usd": Decimal(str(result["liquidity_usd"])),
                    "timestamp": result["timestamp"],
                }
            return None
        except Exception as e:
            try:
                self.logger.error(
                    f"Failed to get latest liquidity with timestamp for pool {pool_address}: {e}"
                )
            except Exception:
                pass
            raise QueryError(
                f"Failed to get latest liquidity with timestamp for pool {pool_address}"
            ) from e

    async def get_latest_token_price_with_timestamp(
        self, token_address: str
    ) -> Optional[Dict[str, Any]]:
        """Get latest token USD price with its timestamp for exit decisions.

        Args:
            token_address: The token mint address

        Returns:
            Dict with 'price' (Decimal) and 'timestamp' (datetime), or None if no data
        """
        query = """
            SELECT price, timestamp
            FROM token_timeseries
            WHERE token_address = %s
            ORDER BY timestamp DESC
            LIMIT 1
        """
        try:
            result = await self.core._execute_query_async(
                query, (token_address,), fetch="one"
            )
            if result:
                return {
                    "price": (
                        Decimal(str(result["price"]))
                        if result["price"] is not None
                        else None
                    ),
                    "timestamp": result["timestamp"],
                }
            return None
        except Exception as e:
            try:
                self.logger.error(
                    f"Failed to get latest token price with timestamp for token {token_address}: {e}"
                )
            except Exception:
                pass
            raise QueryError(
                f"Failed to get latest token price with timestamp for token {token_address}"
            ) from e

    async def get_latest_pool_snapshot_with_tokens(
        self,
        pool_address: str,
    ) -> Optional[Dict[str, Any]]:
        """Fetch latest pool_timeseries snapshot joined with pool token mints.

        Returns a dict with:
        - token1_address, token2_address
        - token1_price_vs_token2, token2_price_vs_token1
        - timestamp
        or None if no row exists.
        """
        query = """
            SELECT p.token1_address, p.token2_address,
                   pts.token1_price_vs_token2, pts.token2_price_vs_token1,
                   pts.timestamp
            FROM pools p
            JOIN LATERAL (
                SELECT token1_price_vs_token2, token2_price_vs_token1, timestamp
                FROM pool_timeseries
                WHERE pool_address = p.pool_address
                ORDER BY timestamp DESC
                LIMIT 1
            ) AS pts ON TRUE
            WHERE p.pool_address = %s
        """
        try:
            result = await self.core._execute_query_async(
                query, (pool_address,), fetch="one"
            )
            if result:
                return {
                    "token1_address": result["token1_address"],
                    "token2_address": result["token2_address"],
                    "token1_price_vs_token2": result["token1_price_vs_token2"],
                    "token2_price_vs_token1": result["token2_price_vs_token1"],
                    "timestamp": result["timestamp"],
                }
            return None
        except Exception as e:
            try:
                self.logger.error(
                    f"Failed to get latest pool snapshot for pool {pool_address}: {e}"
                )
            except Exception:
                pass
            raise QueryError(
                f"Failed to get latest pool snapshot for pool {pool_address}"
            ) from e

    async def get_latest_oracle_committee_snapshots(
        self,
        pool_addresses: Sequence[str],
    ) -> list[SolUsdCommitteeSnapshot]:
        """Fetch latest persisted committee snapshots for the requested pools."""
        if not pool_addresses:
            return []

        query = """
            SELECT requested.pool_address,
                   pts.token1_price_vs_token2,
                   pts.timestamp
            FROM UNNEST(%s::text[]) AS requested(pool_address)
            LEFT JOIN LATERAL (
                SELECT token1_price_vs_token2, timestamp
                FROM pool_timeseries
                WHERE pool_address = requested.pool_address
                ORDER BY timestamp DESC
                LIMIT 1
            ) AS pts ON TRUE
            ORDER BY requested.pool_address
        """
        try:
            rows = await self.core._execute_query_async(
                query, (list(pool_addresses),), fetch="all"
            )
            if not isinstance(rows, list):
                return []
            snapshots: list[SolUsdCommitteeSnapshot] = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                pool_address = row.get("pool_address")
                if not isinstance(pool_address, str):
                    continue
                expectation = ORACLE_COMMITTEE_EXPECTATION_BY_POOL.get(pool_address)
                if expectation is None:
                    continue
                price = row.get("token1_price_vs_token2")
                timestamp = row.get("timestamp")
                snapshots.append(
                    SolUsdCommitteeSnapshot(
                        pool_address=pool_address,
                        token1_address=expectation.token1_address,
                        token2_address=expectation.token2_address,
                        token1_price_vs_token2=(
                            price if isinstance(price, Decimal) else None
                        ),
                        timestamp=(
                            timestamp if isinstance(timestamp, datetime) else None
                        ),
                    )
                )
            return snapshots
        except Exception as e:
            try:
                self.logger.error(
                    "Failed to get latest oracle committee snapshots for pools %s: %s",
                    ",".join(pool_addresses),
                    e,
                )
            except Exception:
                pass
            raise QueryError("Failed to get latest oracle committee snapshots") from e

    # ========== Security Check Operations ==========

    async def mark_prediction_blocked(
        self, session: Any, pool_address: str, reason: str
    ) -> None:
        """Mark a prediction as blocked due to failed security check.

        Updates the prediction to indicate it was processed but blocked for
        security reasons (e.g., honeypot, not sellable). The blocked_reason
        field preserves why the trade was prevented.

        Args:
            session: Transaction session for atomicity
            pool_address: Pool whose prediction to block
            reason: Human-readable reason for blocking (e.g., 'honeypot_detected')

        Note:
            Sets processed=true, skipped=false to indicate the prediction was
            evaluated but rejected for security reasons rather than staleness.
        """
        query = """
            UPDATE predictions_outbox 
            SET processed = true,
                skipped = false,
                blocked_reason = %s,
                updated_at = NOW()
            WHERE pool_address = %s
        """
        # Use the correct method from refactored architecture
        await self.core._execute_query_async(
            query, (reason, pool_address), session=session
        )

    async def update_security_result(
        self,
        pool_address: str,
        security_check_result: Dict[str, Any],
        security_check_status: str,
        session: Optional[Any] = None,
    ) -> None:
        """Update security check results for a prediction.

        Stores the full TokenSniffer response and status for audit trail.
        Uses _json_sanitize to handle MagicMock objects in tests.

        Args:
            pool_address: Pool to update
            security_check_result: Full security check response (will be sanitized)
            security_check_status: Status code ('pass', 'block', 'bypass')
            session: Optional transaction session

        Raises:
            QueryError: If database operation fails

        Note:
            The security_check_result is stored as JSONB for rich querying.
            Status values: 'pass' (safe), 'block' (dangerous), 'bypass' (API error).
        """
        query = """
            UPDATE predictions_outbox
            SET security_check_result = %s,
                security_check_status = %s,
                updated_at = NOW()
            WHERE pool_address = %s
        """
        try:
            safe = self._json_sanitize(security_check_result)
            await self.core._execute_query_async(
                query,
                (Json(safe), security_check_status, pool_address),
                session=session,
            )
        except Exception as e:
            try:
                self.logger.error(f"Failed to update security result: {e}")
            except Exception:
                pass
            raise QueryError("Failed to update security result") from e

    async def update_pending_tx_sig(
        self, pool_address: str, tx_sig: str, session: Optional[Any] = None
    ) -> None:
        """Update pending transaction signature for startup reconciliation.

        Called just before executing a trade to record the transaction signature
        that will be attempted. Used during startup reconciliation to determine
        if a trade succeeded or failed when the service crashed mid-execution.

        Args:
            pool_address: The pool address of the prediction
            tx_sig: The transaction signature that will be attempted
            session: Optional transaction session
        """
        query = """
            UPDATE predictions_outbox
            SET pending_tx_sig = %s
            WHERE pool_address = %s
        """
        try:
            rowcount = await self.core._execute_query_async(
                query,
                (tx_sig, pool_address),
                fetch="rowcount",
                session=session,
            )
        except Exception as e:
            try:
                self.logger.error(f"Failed to update pending_tx_sig: {e}")
            except Exception:
                pass
            raise QueryError("Failed to update pending_tx_sig") from e

        if rowcount == 0:
            raise QueryError(
                f"Failed to update pending_tx_sig: no prediction row found for {pool_address}"
            )

    # ========== Pipeline State Communication (FEAT-103) ==========

    async def set_pipeline_boost_flag(
        self, pool_address: str, boost_until: datetime, session=None
    ) -> None:
        """Set a boost flag to prioritize data collection for a pool.

        Part of FEAT-103: When a position is opened, the trading service signals
        the pipeline service to collect data more frequently for this pool.
        This ensures fresh data for exit decisions.

        Args:
            pool_address: Pool to boost
            boost_until: When the boost period expires
            session: Optional transaction session

        Note:
            This is cross-service communication via the database:
            - Trading service writes boost flags when opening positions
            - Pipeline service reads flags to prioritize data collection
            - Flags are stored as 'boost:{pool_address}' keys in pipeline_state
        """
        key = f"boost:{pool_address}"
        value = boost_until.isoformat()

        query = """
            INSERT INTO pipeline_state (key, value, updated_at)
            VALUES (%s, %s, NOW())
            ON CONFLICT (key) DO UPDATE
            SET value = EXCLUDED.value,
                updated_at = NOW()
        """

        await self.core._execute_query_async(query, (key, value), session=session)

    async def clear_pipeline_boost_flag(self, pool_address: str, session=None) -> None:
        """Clear a boost flag when a position is fully closed.

        Removes the boost flag to return the pool to normal data collection
        frequency. Called when all positions for a pool are closed.

        Args:
            pool_address: Pool whose boost to clear
            session: Optional transaction session

        Note:
            Deletes the 'boost:{pool_address}' key from pipeline_state table.
        """
        key = f"boost:{pool_address}"

        query = "DELETE FROM pipeline_state WHERE key = %s"

        await self.core._execute_query_async(query, (key,), session=session)

    async def extend_pipeline_boost_flag(
        self, pool_address: str, extend_until: datetime, session=None
    ) -> None:
        """Extend a boost flag with grace period after position close.

        Provides continued high-frequency data collection for a short period
        after closing a position. Useful for post-trade analysis and ensuring
        clean shutdown of monitoring.

        Args:
            pool_address: Pool whose boost to extend
            extend_until: New expiration time for the boost
            session: Optional transaction session

        Note:
            Typically extends for 5-10 minutes after position close to capture
            final price movements and settlement data.
        """
        key = f"boost:{pool_address}"
        value = extend_until.isoformat()

        query = """
            UPDATE pipeline_state 
            SET value = %s, updated_at = NOW()
            WHERE key = %s
        """

        await self.core._execute_query_async(query, (value, key), session=session)

    # ========== Execution Intent Tracking (HELIOS-098) ==========

    async def create_execution_intent(
        self,
        intent_id: str,
        pool_address: str,
        token_address: str,
        worker_id: str,
        trade_type: str,
        amount_usd: Decimal,
        settlement_mint: str,
        intent_scope: str = "trade",
        session: Optional[Any] = None,
    ) -> None:
        """Create an execution intent before attempting trade execution.

        This provides a crash-safe record of trade attempts for recovery.
        """
        query = """
            INSERT INTO execution_intents (
                intent_id, pool_address, token_address, worker_id,
                trade_type, amount_usd, settlement_mint, intent_scope, execution_status
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'pending')
        """
        await self.core._execute_query_async(
            query,
            (
                intent_id,
                pool_address,
                token_address,
                worker_id,
                trade_type,
                amount_usd,
                settlement_mint,
                intent_scope,
            ),
            session=session,
        )

    async def update_intent_executed(
        self, intent_id: str, tx_signature: str, session: Optional[Any] = None
    ) -> None:
        """Mark an intent as executed with transaction signature."""
        query = """
            UPDATE execution_intents
            SET tx_signature = %s,
                execution_status = 'executed'
            WHERE intent_id = %s
        """
        rowcount = await self.core._execute_query_async(
            query,
            (tx_signature, intent_id),
            fetch="rowcount",
            session=session,
        )
        if rowcount == 0:
            raise QueryError(
                f"Failed to update execution intent {intent_id} as executed"
            )

    async def update_intent_tx_signature(
        self, intent_id: str, tx_signature: str, session: Optional[Any] = None
    ) -> None:
        """Persist an observed transaction signature without changing status."""
        query = """
            UPDATE execution_intents
            SET tx_signature = %s
            WHERE intent_id = %s
        """
        rowcount = await self.core._execute_query_async(
            query,
            (tx_signature, intent_id),
            fetch="rowcount",
            session=session,
        )
        if rowcount == 0:
            raise QueryError(
                f"Failed to persist tx signature for execution intent {intent_id}"
            )

    async def update_intent_failed(
        self, intent_id: str, session: Optional[Any] = None
    ) -> None:
        """Mark an intent as failed."""
        query = """
            UPDATE execution_intents
            SET execution_status = 'failed'
            WHERE intent_id = %s
        """
        rowcount = await self.core._execute_query_async(
            query,
            (intent_id,),
            fetch="rowcount",
            session=session,
        )
        if rowcount == 0:
            raise QueryError(f"Failed to update execution intent {intent_id} as failed")

    async def update_intent_reconciled(self, session: Any, intent_id: str) -> None:
        """Mark execution intent as successfully reconciled.

        Updates the execution_status to 'reconciled' and sets the reconciled_at
        timestamp. Used when automatic recovery successfully reconstructs a
        position from blockchain data.

        Args:
            session: Transaction session (required for atomicity)
            intent_id: Unique identifier of the execution intent

        Raises:
            QueryError: If database operation fails
        """
        query = """
            UPDATE execution_intents 
            SET execution_status = 'reconciled', 
                reconciled_at = NOW()
            WHERE intent_id = %s
        """
        try:
            await session.execute(query, (intent_id,))
            self.logger.info(f"Marked intent {intent_id} as reconciled")
        except Exception as e:
            try:
                self.logger.error(f"Failed to update intent as reconciled: {e}")
            except Exception:
                pass
            raise QueryError(
                f"Failed to update intent {intent_id} as reconciled"
            ) from e

    async def update_intent_manual_reconciliation(
        self,
        session: Any,
        intent_id: str,
        reason: str,
        tx_signature: Optional[str] = None,
    ) -> None:
        """Flag execution intent for manual reconciliation.

        Updates the execution_status to 'manual_required', adds reconciliation
        notes explaining the issue, and sets the reconciled_at timestamp.
        Used when automatic recovery fails and human intervention is needed.

        Args:
            session: Transaction session (required for atomicity)
            intent_id: Unique identifier of the execution intent
            reason: Human-readable description of why manual review is needed
            tx_signature: Optional transaction signature for reference

        Raises:
            QueryError: If database operation fails
        """
        query = """
            UPDATE execution_intents 
            SET execution_status = 'manual_required',
                reconciliation_notes = %s,
                reconciled_at = NOW()
            WHERE intent_id = %s
        """

        # Build comprehensive notes for manual review
        notes = f"Manual reconciliation required: {reason}"
        if tx_signature:
            notes += f". Tx: {tx_signature}"

        try:
            await session.execute(query, (notes, intent_id))
            self.logger.warning(
                f"Flagged intent {intent_id} for manual reconciliation: {reason}"
            )
        except Exception as e:
            try:
                self.logger.error(
                    f"Failed to flag intent for manual reconciliation: {e}"
                )
            except Exception:
                pass
            raise QueryError(
                f"Failed to flag intent {intent_id} for manual reconciliation"
            ) from e

    async def get_unreconciled_intents_for_claim(
        self, pool_address: str
    ) -> List[Dict[str, Any]]:
        """Get unreconciled execution intents for a stale claim."""
        query = """
            SELECT * FROM execution_intents
            WHERE pool_address = %s
            AND execution_status IN ('pending', 'executed')
            AND reconciled_at IS NULL
            ORDER BY created_at DESC
        """
        results = await self.core._execute_query_async(
            query, (pool_address,), fetch="all"
        )
        return results or []

    async def get_recovery_intents_for_claim(
        self, pool_address: str
    ) -> List[Dict[str, Any]]:
        """Return intents that should block automatic stale-claim refunding."""
        query = """
            SELECT * FROM execution_intents
            WHERE pool_address = %s
            AND (
                (
                    execution_status IN ('pending', 'executed')
                    AND reconciled_at IS NULL
                )
                OR execution_status = 'manual_required'
            )
            ORDER BY created_at DESC
        """
        results = await self.core._execute_query_async(
            query, (pool_address,), fetch="all"
        )
        return results or []

    async def get_unreconciled_intents_for_scope(
        self, intent_scope: str
    ) -> List[Dict[str, Any]]:
        """Get unreconciled execution intents for a specific scope."""
        query = """
            SELECT * FROM execution_intents
            WHERE intent_scope = %s
            AND execution_status IN ('pending', 'executed')
            AND reconciled_at IS NULL
            ORDER BY created_at ASC
        """
        results = await self.core._execute_query_async(
            query, (intent_scope,), fetch="all"
        )
        return results or []

    async def get_unreconciled_rail_locks(
        self,
        settlement_mints: list[str] | tuple[str, ...],
        intent_scopes: list[str] | tuple[str, ...] | None = None,
        session: Optional[Any] = None,
    ) -> Dict[str, Decimal]:
        """Return USD-denominated rail locks for pending or unreconciled intents."""
        if not settlement_mints:
            return {}
        settlement_mint_list = list(settlement_mints)

        query = """
            SELECT settlement_mint, SUM(amount_usd)::text AS locked_usd
            FROM execution_intents
            WHERE settlement_mint = ANY(%s)
              AND execution_status IN ('pending', 'executed')
              AND reconciled_at IS NULL
        """
        params: DbQueryParams = (settlement_mint_list,)
        if intent_scopes is not None:
            query += " AND intent_scope = ANY(%s)"
            params = (settlement_mint_list, list(intent_scopes))
        query += """
            GROUP BY settlement_mint
        """
        results = await self.core._execute_query_async(
            query,
            params,
            fetch="all",
            session=session,
        )
        locks: Dict[str, Decimal] = {
            settlement_mint: Decimal("0") for settlement_mint in settlement_mint_list
        }
        for row in results or []:
            settlement_mint = row.get("settlement_mint")
            if settlement_mint is None:
                continue
            locks[str(settlement_mint)] = Decimal(str(row["locked_usd"]))
        return locks

    async def has_unreconciled_maintenance_lock(
        self,
        settlement_mint: str,
        session: Optional[Any] = None,
    ) -> bool:
        """Return whether a maintenance intent still holds a settlement lock."""
        query = """
            SELECT 1
            FROM execution_intents
            WHERE settlement_mint = %s
              AND intent_scope = 'maintenance'
              AND execution_status IN ('pending', 'executed')
              AND reconciled_at IS NULL
            LIMIT 1
        """
        try:
            if session:
                await session.execute(query, (settlement_mint,))
                result = await session.fetchone()
            else:
                result = await self.core._execute_query_async(
                    query, (settlement_mint,), fetch="one"
                )
            return result is not None
        except Exception as e:
            try:
                self.logger.error(f"Failed to check maintenance lock state: {e}")
            except Exception:
                pass
            raise QueryError("Failed to check maintenance lock state") from e

    # ========== Capital Reservations (Two-Phase Protocol) ==========

    async def create_capital_reservation(
        self,
        prediction_pool_address: str,
        amount_usd: Decimal,
        session: Optional[Any] = None,
    ) -> Optional[int]:
        """Create a new PENDING capital reservation for Two-Phase Protocol.

        This creates a ledger entry tracking a capital reservation that is not
        yet committed. The unique index on (prediction_pool_address, status='PENDING')
        prevents double-booking the same prediction.

        Args:
            prediction_pool_address: The prediction this reservation is for
            amount_usd: Amount to reserve in USD
            session: Optional transaction session

        Returns:
            Reservation ID if created successfully, None if duplicate

        Raises:
            QueryError: If database operation fails
        """
        query = """
            INSERT INTO capital_reservations (
                prediction_pool_address, amount_usd, status
            )
            VALUES (%s, %s, 'PENDING')
            ON CONFLICT (prediction_pool_address) WHERE status = 'PENDING' DO NOTHING
            RETURNING id;
        """
        try:
            if session:
                await session.execute(query, (prediction_pool_address, amount_usd))
                result = await session.fetchone()
            else:
                result = await self.core._execute_query_async(
                    query, (prediction_pool_address, amount_usd), fetch="one"
                )
            return result["id"] if result else None
        except Exception as e:
            try:
                self.logger.error(f"Failed to create capital reservation: {e}")
            except Exception:
                pass
            raise QueryError("Failed to create reservation") from e

    async def get_pending_reservations_total(
        self, session: Optional[Any] = None
    ) -> Decimal:
        """Get the total amount of all PENDING reservations.

        Used to calculate available capital: balance - min_reserve - pending_total

        Returns:
            Total USD amount of all PENDING reservations
        """
        query = """
            SELECT COALESCE(SUM(amount_usd), 0) as total
            FROM capital_reservations
            WHERE status = 'PENDING';
        """
        try:
            if session:
                await session.execute(query)
                result = await session.fetchone()
            else:
                result = await self.core._execute_query_async(query, fetch="one")
            return Decimal(str(result["total"])) if result else Decimal("0")
        except Exception as e:
            try:
                self.logger.error(f"Failed to get pending reservations total: {e}")
            except Exception:
                pass
            raise QueryError("Failed to get pending total") from e

    async def get_unbacked_pending_reservations_total(
        self, session: Optional[Any] = None
    ) -> Decimal:
        """Return pending reservation USD not already represented by live trade intents.

        This complements ``get_unreconciled_rail_locks()`` so each PENDING
        reservation is subtracted exactly once from the Phase C live-buy budget.
        A reservation is treated as already backed when its trade intent is still
        live (`pending`/`executed` and unreconciled) or when recovery has
        escalated it to `manual_required` with a durable tx signature, because
        the wallet may already reflect the spent funds while the reservation
        remains PENDING until manual cleanup.
        """
        query = """
            SELECT COALESCE(SUM(reservation.amount_usd), 0)::text AS total
            FROM capital_reservations AS reservation
            WHERE reservation.status = 'PENDING'
              AND NOT EXISTS (
                  SELECT 1
                  FROM execution_intents AS intent
                  WHERE intent.pool_address = reservation.prediction_pool_address
                    AND intent.intent_scope = 'trade'
                    AND (
                        (
                            intent.execution_status IN ('pending', 'executed')
                            AND intent.reconciled_at IS NULL
                        )
                        OR (
                            intent.execution_status = 'manual_required'
                            AND intent.tx_signature IS NOT NULL
                            AND BTRIM(intent.tx_signature) <> ''
                            AND intent.tx_signature <> 'MISSING_TX'
                        )
                    )
              );
        """
        try:
            if session:
                await session.execute(query)
                result = await session.fetchone()
            else:
                result = await self.core._execute_query_async(query, fetch="one")
            return Decimal(str(result["total"])) if result else Decimal("0")
        except Exception as e:
            try:
                self.logger.error(
                    f"Failed to get unbacked pending reservations total: {e}"
                )
            except Exception:
                pass
            raise QueryError("Failed to get unbacked pending reservations total") from e

    async def rollback_capital_reservation(
        self,
        reservation_id: int,
        notes: Optional[str] = None,
        session: Optional[Any] = None,
    ) -> bool:
        """Rollback a PENDING reservation to ROLLED_BACK status.

        This releases the reserved capital without deducting from balance
        (since PENDING reservations don't deduct until committed).

        Args:
            reservation_id: ID of the reservation to rollback
            notes: Optional notes about why the rollback occurred
            session: Optional transaction session

        Returns:
            True if rollback successful, False if not PENDING
        """
        query = """
            UPDATE capital_reservations
            SET status = 'ROLLED_BACK',
                updated_at = NOW(),
                notes = COALESCE(%s, notes)
            WHERE id = %s AND status = 'PENDING'
            RETURNING id;
        """
        try:
            if session:
                await session.execute(query, (notes, reservation_id))
                result = await session.fetchone()
            else:
                result = await self.core._execute_query_async(
                    query, (notes, reservation_id), fetch="one"
                )
            return result is not None
        except Exception as e:
            try:
                self.logger.error(f"Failed to rollback reservation: {e}")
            except Exception:
                pass
            raise QueryError("Failed to rollback reservation") from e

    async def commit_capital_reservation(
        self,
        reservation_id: int,
        actual_cost_usd: Optional[Decimal],
        min_reserve: Decimal,
        session: Optional[Any] = None,
    ) -> Optional[Decimal]:
        """Commit a PENDING reservation and deduct from bankroll balance.

        This atomically:
        1. Changes reservation status from PENDING to COMMITTED
        2. Deducts the amount from trading_bankroll balance
        3. Returns the new balance

        Args:
            reservation_id: ID of the reservation to commit
            actual_cost_usd: Actual cost if different from reserved (uses reserved if None)
            min_reserve: Minimum reserve that must be maintained
            session: Optional transaction session

        Returns:
            New bankroll balance if successful, None if failed
        """
        # Use a CTE to get reservation amount and update both tables atomically
        query = """
            WITH reservation AS (
                UPDATE capital_reservations
                SET status = 'COMMITTED',
                    updated_at = NOW(),
                    amount_usd = COALESCE(%s, amount_usd)
                WHERE id = %s AND status = 'PENDING'
                RETURNING amount_usd
            )
            UPDATE trading_bankroll
            SET balance_usd = balance_usd - (SELECT amount_usd FROM reservation),
                updated_ts = NOW()
            WHERE id = 1
                AND balance_usd - (SELECT amount_usd FROM reservation) >= %s
            RETURNING balance_usd;
        """
        try:
            if session:
                await session.execute(
                    query, (actual_cost_usd, reservation_id, min_reserve)
                )
                result = await session.fetchone()
            else:
                result = await self.core._execute_query_async(
                    query, (actual_cost_usd, reservation_id, min_reserve), fetch="one"
                )
            return Decimal(str(result["balance_usd"])) if result else None
        except Exception as e:
            try:
                self.logger.error(f"Failed to commit reservation: {e}")
            except Exception:
                pass
            raise QueryError("Failed to commit reservation") from e

    async def book_revenue_atomic(
        self, amount_usd: Decimal, session: Optional[Any] = None
    ) -> Optional[Decimal]:
        """Book revenue directly to bankroll (for SELL proceeds).

        This directly increments the bankroll balance without using reservations,
        since revenue doesn't need the Two-Phase Protocol.

        Args:
            amount_usd: Revenue amount in USD (should be positive)
            session: Optional transaction session

        Returns:
            New balance after booking revenue
        """
        query = """
            UPDATE trading_bankroll
            SET balance_usd = balance_usd + %s,
                updated_ts = NOW()
            WHERE id = 1
            RETURNING balance_usd;
        """
        try:
            if session:
                await session.execute(query, (amount_usd,))
                result = await session.fetchone()
            else:
                result = await self.core._execute_query_async(
                    query, (amount_usd,), fetch="one"
                )
            return Decimal(str(result["balance_usd"])) if result else None
        except Exception as e:
            try:
                self.logger.error(f"Failed to book revenue: {e}")
            except Exception:
                pass
            raise QueryError("Failed to book revenue") from e

    async def get_pending_reservations_without_positions(
        self, session: Optional[Any] = None
    ) -> List[Dict[str, Any]]:
        """Get PENDING reservations that don't have corresponding open positions.

        Used during startup reconciliation to find reservations that were
        interrupted by a crash before trade execution completed.

        Returns:
            List of stuck reservations needing reconciliation
        """
        query = """
            SELECT cr.*, po.pending_tx_sig
            FROM capital_reservations cr
            JOIN predictions_outbox po ON cr.prediction_pool_address = po.pool_address
            LEFT JOIN open_positions op ON cr.prediction_pool_address = op.pool_address
            WHERE cr.status = 'PENDING'
            AND op.id IS NULL
            ORDER BY cr.created_at;
        """
        try:
            if session:
                await session.execute(query)
                results = await session.fetchall()
            else:
                results = await self.core._execute_query_async(query, fetch="all")
            return results or []
        except Exception as e:
            try:
                self.logger.error(f"Failed to get stuck reservations: {e}")
            except Exception:
                pass
            raise QueryError("Failed to get stuck reservations") from e

    async def get_pending_reservation_id_for_pool(
        self,
        pool_address: str,
        session: Optional[Any] = None,
    ) -> int | None:
        """Return the pending capital-reservation id for a pool, if any."""
        query = """
            SELECT id
            FROM capital_reservations
            WHERE prediction_pool_address = %s
              AND status = 'PENDING'
            ORDER BY created_at DESC
            LIMIT 1
        """
        try:
            if session:
                await session.execute(query, (pool_address,))
                result = await session.fetchone()
            else:
                result = await self.core._execute_query_async(
                    query, (pool_address,), fetch="one"
                )
            return int(result["id"]) if result else None
        except Exception as e:
            try:
                self.logger.error(
                    "Failed to get pending reservation for %s: %s",
                    pool_address,
                    e,
                )
            except Exception:
                pass
            raise QueryError("Failed to get pending reservation for pool") from e

    async def record_inventory_snapshot(
        self,
        sol_balance_lamports: int,
        usdc_balance_lamports: int,
        sol_usd_rate: Optional[Decimal],
        idle_inventory_nav_usd: Optional[Decimal],
        status: str,
        usd1_balance_lamports: int = 0,
        aggregate_stable_nav_usd: Optional[Decimal] = None,
        stablecoin_operational_floor_usd: Optional[Decimal] = None,
        usdc_floor_ratio: Optional[Decimal] = None,
        usd1_floor_ratio: Optional[Decimal] = None,
        session: Optional[Any] = None,
    ) -> Optional[int]:
        """Record a snapshot of wallet inventory for audit/analysis.

        Args:
            sol_balance_lamports: SOL balance in lamports
            usdc_balance_lamports: USDC balance in lamports (6 decimals)
            sol_usd_rate: SOL/USD exchange rate at snapshot time (can be None)
            idle_inventory_nav_usd: Total NAV in USD (can be None if price unavailable)
            status: 'VALID' or 'PRICE_UNAVAILABLE'
            usd1_balance_lamports: USD1 balance in lamports (6 decimals)
            aggregate_stable_nav_usd: Combined stable-rail NAV in USD
            stablecoin_operational_floor_usd: Configured stable-rail floor in USD
            usdc_floor_ratio: USDC balance / configured floor
            usd1_floor_ratio: USD1 balance / configured floor
            session: Optional transaction session

        Returns:
            Snapshot ID if successful
        """
        query = """
            INSERT INTO trading_inventory_log (
                timestamp_utc, sol_balance_lamports, usdc_balance_lamports,
                usd1_balance_lamports, sol_usd_rate, idle_inventory_nav_usd,
                aggregate_stable_nav_usd, stablecoin_operational_floor_usd,
                usdc_floor_ratio, usd1_floor_ratio, status
            )
            VALUES (NOW(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id;
        """
        try:
            params = (
                sol_balance_lamports,
                usdc_balance_lamports,
                usd1_balance_lamports,
                sol_usd_rate,
                idle_inventory_nav_usd,
                aggregate_stable_nav_usd,
                stablecoin_operational_floor_usd,
                usdc_floor_ratio,
                usd1_floor_ratio,
                status,
            )
            if session:
                await session.execute(query, params)
                result = await session.fetchone()
            else:
                result = await self.core._execute_query_async(
                    query, params, fetch="one"
                )
            return result["id"] if result else None
        except Exception as e:
            try:
                self.logger.error(f"Failed to record inventory snapshot: {e}")
            except Exception:
                pass
            raise QueryError("Failed to record inventory") from e
