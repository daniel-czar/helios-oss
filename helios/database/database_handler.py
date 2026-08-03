# helios/database/database_handler.py
"""Backward-compatible facade for the refactored database access layer.

WARNING: This is a DEPRECATED interface. New code should use service-specific classes.
"""

import warnings
import logging
from typing import Optional, Any, Dict
from decimal import Decimal

from helios.database.core import DbCore, DbQueryParams
from helios.database.pipeline import PipelineDataAccess, PoolStatusUpdateCondition
from helios.database.reaper import ReaperDataAccess
from helios.database.prediction import PredictionDataAccess
from helios.database.trading import TradingDataAccess
from helios.database.sources import DataSource
from helios.config import AppConfig
from helios.trading.result_types import PositionResult

logger = logging.getLogger(__name__)


class DatabaseHandler:
    """
    DEPRECATED: Facade class for the database access layer.

    This class will be removed in version 2.0 (target: Q4 2025).
    New code should import service-specific classes directly:
    - PipelineDataAccess for pipeline operations
    - PredictionDataAccess for ML predictions
    - TradingDataAccess for trading operations
    """

    def __init__(self, db_url: str, config: AppConfig):
        """Initialize the facade with a deprecation warning.

        DEPRECATED: This method sets up the shared DbCore instance and provides
        access to all service-specific data access layers.

        Args:
            db_url: The database connection string.
            config: The application configuration object.
        """
        # Emit deprecation warning
        warnings.warn(
            "DatabaseHandler is deprecated and will be removed in v2.0 (Q4 2025). "
            "Use service-specific data access classes instead.",
            DeprecationWarning,
            stacklevel=2,
        )

        # Log facade initialization
        logger.warning(
            "DatabaseHandler facade-mode enabled. This is deprecated. "
            "Target removal: Q4 2025. Migrate to service-specific classes."
        )

        # Create single shared DbCore
        self._core = DbCore(db_url, config)

        # Save config for lazy initialization
        self.config = config

        # Lazy-initialized service repos
        self._pipeline: Optional[PipelineDataAccess] = None
        self._prediction: Optional[PredictionDataAccess] = None
        self._trading: Optional[TradingDataAccess] = None
        self._reaper: Optional[ReaperDataAccess] = None

        # For compatibility
        self.db_url = db_url
        self.logger = logger
        self._metrics = None

    @property
    def pool(self):
        """Dynamic reference to the core's connection pool."""
        return self._core.pool

    @property
    def pipeline(self) -> PipelineDataAccess:
        """Lazy-initialize pipeline data access."""
        if self._pipeline is None:
            # Resolve default source from config
            raw_source = getattr(self.config, "PIPELINE_WRITE_SOURCE", "rpc").lower()
            try:
                default_source = DataSource(raw_source)
            except ValueError:
                logger.warning(
                    f"Invalid PIPELINE_WRITE_SOURCE '{raw_source}', defaulting to RPC_LIVE."
                )
                default_source = DataSource.RPC_LIVE
            # Side-meta enable flag (optional)
            enable_meta = bool(self.config.ENABLE_PIPELINE_WRITE_META)

            self._pipeline = PipelineDataAccess(
                self._core,
                default_source=default_source,
                enable_write_meta=enable_meta,
            )
            logger.debug(
                f"Lazy-initialized PipelineDataAccess with default_source={default_source.value}"
            )
        return self._pipeline  # Type is guaranteed after initialization

    @property
    def prediction(self) -> PredictionDataAccess:
        """Lazy-initialize prediction data access."""
        if self._prediction is None:
            self._prediction = PredictionDataAccess(self._core)
            logger.debug("Lazy-initialized PredictionDataAccess")
        return self._prediction  # Type is guaranteed after initialization

    @property
    def trading(self) -> TradingDataAccess:
        """Lazy-initialize trading data access."""
        if self._trading is None:
            self._trading = TradingDataAccess(self._core)
            logger.debug("Lazy-initialized TradingDataAccess")
        return self._trading  # Type is guaranteed after initialization

    @property
    def reaper(self) -> ReaperDataAccess:
        """Lazy-initialize pool reaper data access."""
        if self._reaper is None:
            self._reaper = ReaperDataAccess(self._core)
            logger.debug("Lazy-initialized ReaperDataAccess")
        return self._reaper

    def set_metrics(self, metrics) -> None:
        """Attach metrics object for tracking database operations."""
        self._metrics = metrics
        self._core.set_metrics(metrics)

    def close_pool(self) -> None:
        """Close the shared connection pool."""
        self._core.close_pool()

    # ========== Transaction Delegates ==========

    @property
    def transaction(self):
        """Delegate to core transaction."""
        return self._core.transaction

    @property
    def transaction_session(self):
        """Delegate to core async transaction."""
        return self._core.transaction_session

    # ========== Pipeline Delegations ==========

    def store_token(self, token_data):
        return self.pipeline.store_token(token_data)

    def store_token_stub(self, address):
        return self.pipeline.store_token_stub(address)

    def store_token_stubs_bulk(self, addresses, batch_size=50):
        return self.pipeline.store_token_stubs_bulk(addresses, batch_size)

    def store_tokens_bulk(self, token_data_list):
        return self.pipeline.store_tokens_bulk(token_data_list)

    def store_authority_events_bulk(self, events_data):
        return self.pipeline.store_authority_events_bulk(events_data)

    def check_missing_tokens(self, addresses):
        return self.pipeline.check_missing_tokens(addresses)

    # --- Token decimals helpers ---
    def get_token_decimals_batch(self, addresses):
        return self.pipeline.get_token_decimals_batch(addresses)

    def update_token_decimals_bulk(self, updates):
        return self.pipeline.update_token_decimals_bulk(updates)

    def store_token_timeseries_batch(self, timeseries_data_list):
        return self.pipeline.store_token_timeseries_batch(timeseries_data_list)

    def store_pool(self, pool_data):
        return self.pipeline.store_pool(pool_data)

    def store_pool_timeseries_batch(self, timeseries_data_list, **kwargs) -> bool:
        """
        Delegate to pipeline.store_pool_timeseries_batch.
        Accepts **kwargs to forward 'ctx' and 'conflict_policy' if provided.
        """
        return self.pipeline.store_pool_timeseries_batch(timeseries_data_list, **kwargs)

    def update_pool_status(self, pool_address, new_status):
        return self.pipeline.update_pool_status(pool_address, new_status)

    def update_pool_status_with_condition(
        self,
        pool_address,
        new_status,
        current_status,
        additional_condition: str = "",
        *,
        condition: Optional[PoolStatusUpdateCondition] = None,
    ):
        """
        Backward-compatible wrapper; prefer passing 'condition=' (enum).
        'additional_condition' is deprecated and must map to a whitelisted condition.
        """
        return self.pipeline.update_pool_status_with_condition(
            pool_address=pool_address,
            new_status=new_status,
            current_status=current_status,
            additional_condition=additional_condition,
            condition=condition,
        )

    def get_pools_by_status_with_collection_ts(self, statuses):
        return self.pipeline.get_pools_by_status_with_collection_ts(statuses)

    def update_pools_last_collection_ts(self, pool_addresses, timestamp):
        return self.pipeline.update_pools_last_collection_ts(pool_addresses, timestamp)

    def update_pools_last_collection_ts_bulk(self, pool_timestamps):
        return self.pipeline.update_pools_last_collection_ts_bulk(pool_timestamps)

    # Reference prices (external + canary)
    def upsert_reference_price(self, row):
        return self.pipeline.upsert_reference_price(row)

    def update_pool_potentially_established(
        self, pool_address, potentially_established
    ):
        return self.pipeline.update_pool_potentially_established(
            pool_address, potentially_established
        )

    def get_pool_by_address(self, pool_address):
        return self.pipeline.get_pool_by_address(pool_address)

    def get_pools_by_status(self, statuses, exclude_reference=False):
        return self.pipeline.get_pools_by_status(statuses, exclude_reference)

    # --- Token Age Helpers ---
    def get_cached_token_age(self, mint_address: str):
        return self.pipeline.get_cached_token_age(mint_address)

    def update_token_first_mint(
        self, mint_address: str, first_mint_time: int, first_mint_tx: str | None
    ) -> bool:
        return self.pipeline.update_token_first_mint(
            mint_address, first_mint_time, first_mint_tx
        )

    def get_token_addresses_for_monitored_pools(self):
        return self.pipeline.get_token_addresses_for_monitored_pools()

    def get_pipeline_state_value(self, key):
        return self.pipeline.get_pipeline_state_value(key)

    def set_pipeline_state_value(self, key, value, current_time_utc=None):
        return self.pipeline.set_pipeline_state_value(key, value, current_time_utc)

    def acquire_pipeline_lock(self, lock_id, current_time_utc, timeout_seconds):
        return self.pipeline.acquire_pipeline_lock(
            lock_id, current_time_utc, timeout_seconds
        )

    def release_pipeline_lock(self, lock_id):
        return self.pipeline.release_pipeline_lock(lock_id)

    def store_api_usage_snapshot(self, remaining_cus, burn_rate_hph=None):
        return self.pipeline.store_api_usage_snapshot(remaining_cus, burn_rate_hph)

    def get_recent_usage_snapshots(self, hours=6):
        return self.pipeline.get_recent_usage_snapshots(hours)

    # ========== RPC Discovery (Pipeline) ==========
    def store_pool_discovery_log(self, values: list[tuple]) -> bool:
        """Persist pool discovery records via pipeline DAL."""
        return self.pipeline.store_pool_discovery_log(values)

    # ========== Prediction Delegations (Async) ==========

    async def get_frontier_candidates(self, limit: Optional[int] = None):
        return await self.prediction.get_frontier_candidates(limit)

    async def insert_frontier_prediction(self, prediction, session=None):
        return await self.prediction.insert_frontier_prediction(prediction, session)

    async def get_exit_candidates(self, limit: Optional[int] = None):
        return await self.prediction.get_exit_candidates(limit)

    async def update_exit_prediction(
        self, pool_address, exit_bucket, model_version, feature_hash, session=None
    ):
        return await self.prediction.update_exit_prediction(
            pool_address, exit_bucket, model_version, feature_hash, session
        )

    async def insert_complete_prediction(self, prediction, session=None):
        return await self.prediction.insert_complete_prediction(prediction, session)

    # ========== Trading Delegations (Async) ==========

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
        session: Any | None = None,
    ) -> PositionResult:
        return await self.trading.insert_open_position(
            pool_address,
            token_mint_address,
            tx_sig_entry,
            entry_price_usd,
            entry_qty,
            settlement_mint=settlement_mint,
            payout_bucket=payout_bucket,
            target_multiple=target_multiple,
            max_hold_hours=max_hold_hours,
            session=session,
        )

    async def get_and_lock_unprocessed_predictions(
        self, session, limit, worker_id=None
    ):
        # Support both old signature (no worker_id) and new signature
        if worker_id is not None:
            return await self.trading.get_and_lock_unprocessed_predictions(
                session, limit, worker_id
            )
        else:
            # For backward compatibility, generate a default worker_id
            import uuid

            default_worker_id = f"legacy_{uuid.uuid4().hex[:8]}"
            return await self.trading.get_and_lock_unprocessed_predictions(
                session, limit, default_worker_id
            )

    async def mark_predictions_failed(self, session, pool_addresses):
        return await self.trading.mark_predictions_failed(session, pool_addresses)

    async def mark_predictions_processed(self, session, prediction_ids):
        return await self.trading.mark_predictions_processed(session, prediction_ids)

    async def mark_predictions_skipped(self, session, prediction_ids):
        return await self.trading.mark_predictions_skipped(session, prediction_ids)

    async def update_security_result(
        self,
        pool_address: str,
        security_check_result: Dict[str, Any],
        security_check_status: str,
        session: Optional[Any] = None,
    ) -> None:
        """Delegate to trading repo: Update security check results for a prediction."""
        return await self.trading.update_security_result(
            pool_address=pool_address,
            security_check_result=security_check_result,
            security_check_status=security_check_status,
            session=session,
        )

    async def mark_prediction_blocked(
        self, session: Any, pool_address: str, reason: str
    ) -> None:
        """Delegate to trading repo: Mark prediction as blocked due to security check."""
        return await self.trading.mark_prediction_blocked(
            session=session, pool_address=pool_address, reason=reason
        )

    async def get_latest_liquidity(self, pool_address):
        return await self.trading.get_latest_liquidity(pool_address)

    async def get_pool_liquidity_age_seconds(
        self, pool_address: str, session: Optional[Any] = None
    ) -> Optional[Decimal]:
        return await self.trading.get_pool_liquidity_age_seconds(
            pool_address, session=session
        )

    async def get_latest_liquidity_with_timestamp(
        self, pool_address: str
    ) -> Optional[Dict[str, Any]]:
        """Delegate to trading repo: Get liquidity with timestamp."""
        return await self.trading.get_latest_liquidity_with_timestamp(pool_address)

    async def get_latest_token_price_with_timestamp(
        self, token_address: str
    ) -> Optional[Dict[str, Any]]:
        """Delegate to trading repo: Get token price with timestamp."""
        return await self.trading.get_latest_token_price_with_timestamp(token_address)

    async def get_latest_pool_snapshot_with_tokens(
        self, pool_address: str
    ) -> Optional[Dict[str, Any]]:
        """Delegate to trading repo: Get latest pool snapshot with token mints and prices."""
        return await self.trading.get_latest_pool_snapshot_with_tokens(pool_address)

    async def update_position_enrichment(
        self, position_id, exit_bucket, target_multiple, session=None
    ):
        return await self.trading.update_position_enrichment(
            position_id, exit_bucket, target_multiple, session
        )

    async def update_position_status(self, position_id, status, session=None):
        return await self.trading.update_position_status(
            position_id, status, session=session
        )

    async def get_positions_by_status(self, statuses, limit=100):
        return await self.trading.get_positions_by_status(statuses, limit)

    async def get_bankroll_balance(self):
        return await self.trading.get_bankroll_balance()

    async def reserve_capital_atomic(self, amount_usd, min_reserve_usd, session=None):
        """Delegate to trading repo: Reserve capital with minimum reserve enforcement."""
        return await self.trading.reserve_capital_atomic(
            amount_usd, min_reserve_usd, session
        )

    async def commit_settlement_atomic(self, amount_usd, session=None):
        return await self.trading.commit_settlement_atomic(amount_usd, session)

    async def insert_executed_trade(self, session, trade_data):
        return await self.trading.insert_executed_trade(session, trade_data)

    async def get_and_lock_monitor_candidates(self, session, limit):
        return await self.trading.get_and_lock_monitor_candidates(session, limit)

    async def set_pipeline_boost_flag(
        self, pool_address: str, boost_until, session=None
    ):
        return await self.trading.set_pipeline_boost_flag(
            pool_address, boost_until, session=session
        )

    async def clear_pipeline_boost_flag(self, pool_address: str, session=None):
        return await self.trading.clear_pipeline_boost_flag(
            pool_address, session=session
        )

    async def extend_pipeline_boost_flag(
        self, pool_address: str, extend_until, session=None
    ):
        return await self.trading.extend_pipeline_boost_flag(
            pool_address, extend_until, session=session
        )

    # ========== New Three-Phase Pattern Methods ==========

    async def _execute_query_async(
        self,
        query: str,
        params: DbQueryParams = (),
        fetch: Optional[str] = "one",
        session: Optional[Any] = None,
    ) -> Any:
        """Pass through to `DbCore._execute_query_async` for compatibility.

        This preserves the accepted async query contract of positional tuple
        parameters or named-parameter mappings while the facade remains in use.
        """
        return await self._core._execute_query_async(
            query, params, fetch=fetch, session=session
        )

    def _execute_query(
        self, query: str, params=None, fetch=None, executemany_params=None
    ):
        """Pass-through to core for backward compatibility."""
        return self._core._execute_query(query, params, fetch, executemany_params)

    def _get_connection(self, timeout: Optional[float] = None):
        """Pass-through to core for backward compatibility."""
        return self._core._get_connection(timeout)

    def _release_connection(self, conn):
        """Pass-through to core for backward compatibility."""
        return self._core._release_connection(conn)

    async def persist_capital_reservation(self, session, pool_address, amount_usd):
        """Delegate to trading repo: Persist capital reservation for crash recovery."""
        return await self.trading.persist_capital_reservation(
            session, pool_address, amount_usd
        )

    async def clear_claims_and_mark_processed(self, session, pool_addresses):
        """Delegate to trading repo: Clear in-flight claims and mark as processed."""
        return await self.trading.clear_claims_and_mark_processed(
            session, pool_addresses
        )

    async def clear_claims_and_mark_failed(self, session, pool_addresses):
        """Delegate to trading repo: Clear in-flight claims and mark as skipped/failed."""
        return await self.trading.clear_claims_and_mark_failed(session, pool_addresses)

    async def clear_claim_after_reservation_rollback(self, session, pool_address):
        """Delegate to trading repo: disarm a rolled-back claim before reaper refund."""
        return await self.trading.clear_claim_after_reservation_rollback(
            session, pool_address
        )

    async def get_stale_claims(self, timeout_minutes=10):
        """Delegate to trading repo: Find claims that are stuck (worker died)."""
        return await self.trading.get_stale_claims(timeout_minutes)

    async def clear_stale_claim(self, session, pool_address):
        """Delegate to trading repo: Clear a stale claim and return reserved amount."""
        return await self.trading.clear_stale_claim(session, pool_address)

    def query_to_df(self, query: str, params=None):
        """Delegate to prediction repo: Execute query and return pandas DataFrame.

        DEPRECATED: This method exists for backward compatibility with FeatureBuilder.
        New code should use PredictionDataAccess.query_to_df() directly.
        """
        return self.prediction.query_to_df(query, params)
