# helios/trading/tasks/enrichment.py
"""Background task for enriching open positions with exit targets."""

import asyncio
import logging
from decimal import Decimal
from typing import Any, Optional

from helios.config import AppConfig
from helios.constants import (
    ENRICHMENT_TASK_BATCH_SIZE,
    ENRICHMENT_TASK_SLEEP_SECONDS,
    EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP,
)
from helios.database.core import DbCore
from helios.trading.registry import OpenPositionRegistry
from helios.trading.metrics import TradingMetricsManager


class PositionEnrichmentTask:
    """A background task that enriches open positions with exit targets.

    This task periodically scans for `open_positions` that are missing their
    `target_multiple` and `exit_bucket`. When it finds a corresponding prediction
    in the `predictions_outbox` that has been updated with an exit signal, it
    copies that information into the position record, enabling the
    `PriceMonitorTask` to act on it.
    """

    def __init__(
        self,
        config: AppConfig,
        db_core: DbCore,
        registry: OpenPositionRegistry,
        metrics: TradingMetricsManager,
        shutdown_event: Optional[asyncio.Event] = None,
    ):
        """Initialize the enrichment task.

        Args:
            config: Application configuration
            db_core: Database core for queries
            registry: Position registry for updates
            metrics: Metrics manager
            shutdown_event: Optional event to signal shutdown
        """
        self.config = config
        self.db_core = db_core
        self.registry = registry
        self.metrics = metrics
        self.shutdown_event = shutdown_event or asyncio.Event()
        self.running = False
        self.logger = logging.getLogger(self.__class__.__name__)

    def _log_best_effort(
        self,
        method_name: str,
        message: str,
        *args: Any,
        exc_info: Any | None = None,
    ) -> None:
        """Emit a log message without letting logger failures alter task flow."""

        try:
            method = getattr(self.logger, method_name)
            if exc_info is None:
                method(message, *args)
            else:
                method(message, *args, exc_info=exc_info)
        except Exception:
            pass

    async def run(self) -> None:
        """Main enrichment loop that periodically processes batches."""
        self.running = True
        self._log_best_effort("info", "PositionEnrichmentTask started")

        while self.running and not self.shutdown_event.is_set():
            try:
                await self._process_batch()

                # Interruptible sleep
                try:
                    await asyncio.wait_for(
                        self.shutdown_event.wait(),
                        timeout=ENRICHMENT_TASK_SLEEP_SECONDS,
                    )
                    break  # Shutdown signaled
                except asyncio.TimeoutError:
                    pass  # Normal timeout, continue

            except Exception as e:
                self._log_best_effort("error", f"Enrichment error: {e}", exc_info=True)
                try:
                    await self.metrics.increment_critical_errors("enrichment_error")
                except Exception as metric_exc:
                    self._log_best_effort(
                        "warning",
                        "Failed to record enrichment_error metric: %s",
                        metric_exc,
                    )
                await asyncio.sleep(5)

        self._log_best_effort("info", "PositionEnrichmentTask shutting down gracefully")

    async def _process_batch(self) -> None:
        """Fetch and process a batch of positions needing enrichment."""
        async with self.db_core.transaction_session() as session:
            # Get positions with NULL target_multiple
            query = f"""
                SELECT op.id, op.pool_address
                FROM open_positions op
                WHERE op.target_multiple IS NULL
                AND op.status = 'OPEN'
                LIMIT {ENRICHMENT_TASK_BATCH_SIZE}
            """
            positions = await self.db_core._execute_query_async(
                query, fetch="all", session=session
            )

            for pos in positions:
                try:
                    # Check if exit_bucket is available
                    pred_query = """
                        SELECT exit_bucket 
                        FROM predictions_outbox
                        WHERE pool_address = %s
                        AND exit_bucket IS NOT NULL
                    """
                    result = await self.db_core._execute_query_async(
                        pred_query, (pos["pool_address"],), fetch="one", session=session
                    )

                    if result and result["exit_bucket"] is not None:
                        # Calculate target_multiple based on exit_bucket
                        exit_bucket = result["exit_bucket"]
                        target_multiple = EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP.get(
                            str(exit_bucket)
                        )

                        if target_multiple:
                            # Use an independent write so one broken enrichment
                            # does not poison the shared batch scan transaction.
                            enriched = await self.registry.enrich_position(
                                pos["id"],
                                {
                                    "exit_bucket": exit_bucket,
                                    "target_multiple": Decimal(str(target_multiple)),
                                },
                            )
                            if not enriched:
                                self._log_best_effort(
                                    "warning",
                                    "Position enrichment returned false for position %s in pool %s",
                                    pos["id"],
                                    pos["pool_address"],
                                )
                except Exception as exc:
                    self._log_best_effort(
                        "error",
                        "Failed to enrich position %s for pool %s: %s",
                        pos["id"],
                        pos["pool_address"],
                        exc,
                        exc_info=True,
                    )

    def stop(self) -> None:
        """Stop the enrichment task gracefully."""
        self.running = False
