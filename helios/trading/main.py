# helios/trading/main.py

"""
Trading Service entry point.
Initializes and runs all trading components concurrently.
"""

import asyncio
import logging
import os
import signal
import base58
import sys
import uuid
from collections.abc import Callable
from solders.keypair import Keypair

from helios.config import AppConfig
from helios.constants import USDC_MINT_ADDRESS
from helios.database.trading import TradingDataAccess
from helios.database.core import DbCore
from helios.monitoring.metrics_base import init_metrics
from helios.monitoring.monitoring_utils import setup_logging
from helios.trading.worker import TradingWorker
from helios.trading.tasks.enrichment import PositionEnrichmentTask
from helios.trading.tasks.monitor import PriceMonitorTask
from helios.pricing.price_resolver import PriceResolver
from helios.trading.engine import DecisionAndRiskEngine
from helios.trading.executor import JupiterExecutor
from helios.trading.bankroll import BankrollManager
from helios.trading.bootstrap import ensure_honest_bankroll_bootstrap
from helios.trading.registry import OpenPositionRegistry
from helios.trading.logger import ExecutedTradesLogger
from helios.trading.metrics import TradingMetricsManager
from helios.trading.price_oracle import PriceOracle
from helios.trading.http_server import setup_http_server
from helios.trading.startup_checks import (
    assess_sol_quoted_direct_exit_runtime,
    assess_usd1_settlement_runtime,
    validate_phase0_pool_role_runtime,
    validate_usd1_settlement_runtime_routes,
    verify_stable_atas,
)
from helios.trading.wallet import WalletBalanceCache
from helios.trading.live_buy_capital import LiveBuyCapitalProvider
from helios.utils.frontier_runtime_contract import get_frontier_runtime_family_policy
from typing import List


def _log_best_effort(
    log_call: Callable[..., object], message: str, *args: object, **kwargs: object
) -> None:
    try:
        log_call(message, *args, **kwargs)
    except Exception:
        pass


async def _preflight_db(
    core: DbCore,
    logger: logging.Logger,
    config: AppConfig | None = None,
) -> None:
    """Lightweight DB preflight for Trading Service.

    Verifies key tables and constraints exist to prevent worker failures.
    """
    required_tables: List[str] = [
        "pools",
        "pool_timeseries",
        "predictions_outbox",
        "open_positions",
        "executed_trades",
        "trading_bankroll",
        "execution_intents",
        "pipeline_state",
    ]
    missing = []
    for t in required_tables:
        row = await core._execute_query_async(
            "SELECT to_regclass(%s) AS r", (f"public.{t}",), fetch="one"
        )
        if not row or row.get("r") is None:
            missing.append(t)
    if missing:
        raise RuntimeError(f"Missing required tables: {', '.join(missing)}")

    # Ensure predictions_outbox.pool_address unique exists
    uniq_po = await core._execute_query_async(
        """
        SELECT COUNT(*) AS cnt
        FROM information_schema.table_constraints tc
        JOIN information_schema.constraint_column_usage ccu
          ON tc.constraint_name = ccu.constraint_name
        WHERE tc.table_name = 'predictions_outbox'
          AND tc.constraint_type IN ('UNIQUE','PRIMARY KEY')
          AND ccu.column_name = 'pool_address'
        """,
        fetch="one",
    )
    if not uniq_po or int(uniq_po["cnt"]) < 1:
        raise RuntimeError("Unique constraint missing: predictions_outbox.pool_address")

    # open_positions.tx_sig_entry unique exists
    uniq_op = await core._execute_query_async(
        """
        SELECT COUNT(*) AS cnt
        FROM information_schema.table_constraints tc
        JOIN information_schema.constraint_column_usage ccu
          ON tc.constraint_name = ccu.constraint_name
        WHERE tc.table_name = 'open_positions'
          AND tc.constraint_type IN ('UNIQUE','PRIMARY KEY')
          AND ccu.column_name = 'tx_sig_entry'
        """,
        fetch="one",
    )
    if not uniq_op or int(uniq_op["cnt"]) < 1:
        raise RuntimeError("Unique constraint missing: open_positions.tx_sig_entry")

    # executed_trades.tx_sig unique exists
    uniq_et = await core._execute_query_async(
        """
        SELECT COUNT(*) AS cnt
        FROM information_schema.table_constraints tc
        JOIN information_schema.constraint_column_usage ccu
          ON tc.constraint_name = ccu.constraint_name
        WHERE tc.table_name = 'executed_trades'
          AND tc.constraint_type IN ('UNIQUE','PRIMARY KEY')
          AND ccu.column_name = 'tx_sig'
        """,
        fetch="one",
    )
    if not uniq_et or int(uniq_et["cnt"]) < 1:
        raise RuntimeError("Unique constraint missing: executed_trades.tx_sig")

    # execution_intents.intent_id unique exists
    uniq_ei = await core._execute_query_async(
        """
        SELECT COUNT(*) AS cnt
        FROM information_schema.table_constraints tc
        JOIN information_schema.constraint_column_usage ccu
          ON tc.constraint_name = ccu.constraint_name
        WHERE tc.table_name = 'execution_intents'
          AND tc.constraint_type IN ('UNIQUE','PRIMARY KEY')
          AND ccu.column_name = 'intent_id'
        """,
        fetch="one",
    )
    if not uniq_ei or int(uniq_ei["cnt"]) < 1:
        raise RuntimeError("Unique constraint missing: execution_intents.intent_id")

    # Column existence checks for direct S1 exits and optional legacy enrichment.
    required_open_position_columns = [
        "target_multiple",
        "max_hold_hours",
        "settlement_mint",
    ]
    if config is not None and getattr(
        config, "TRADING_USE_LEGACY_EXIT_ENRICHMENT", False
    ):
        required_open_position_columns.insert(0, "payout_bucket")
    cols = await core._execute_query_async(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_name = 'open_positions'
          AND column_name = ANY(%s)
        """,
        (required_open_position_columns,),
        fetch="all",
    )
    present = {row["column_name"] for row in (cols or [])}
    missing_cols = [c for c in required_open_position_columns if c not in present]
    if missing_cols:
        raise RuntimeError(
            f"Missing required columns on open_positions: {', '.join(missing_cols)}"
        )

    required_prediction_columns = ["entry_liquidity_usd", "queue_disposition"]
    pred_cols = await core._execute_query_async(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_name = 'predictions_outbox'
          AND column_name = ANY(%s)
        """,
        (required_prediction_columns,),
        fetch="all",
    )
    pred_present = {row["column_name"] for row in (pred_cols or [])}
    missing_prediction_cols = [
        column for column in required_prediction_columns if column not in pred_present
    ]
    if missing_prediction_cols:
        raise RuntimeError(
            "Missing required columns on predictions_outbox: "
            f"{', '.join(missing_prediction_cols)}"
        )

    # WS2-1 foundation columns are now used by the live USDC path as well, so
    # startup must fail fast if the schema is not present even before USD1
    # settlement is enabled.
    ws2_foundation_columns = {
        "execution_intents": ["settlement_mint", "intent_scope"],
        "executed_trades": ["input_mint", "output_mint"],
        "trading_inventory_log": [
            "usd1_balance_lamports",
            "aggregate_stable_nav_usd",
            "stablecoin_operational_floor_usd",
            "usdc_floor_ratio",
            "usd1_floor_ratio",
        ],
    }
    for table_name, required_columns in ws2_foundation_columns.items():
        rows = await core._execute_query_async(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_name = %s
              AND column_name = ANY(%s)
            """,
            (table_name, required_columns),
            fetch="all",
        )
        present_columns = {row["column_name"] for row in (rows or [])}
        missing_ws2 = [
            column for column in required_columns if column not in present_columns
        ]
        if missing_ws2:
            raise RuntimeError(
                "Missing required settlement foundation columns on "
                f"{table_name}: {', '.join(missing_ws2)}"
            )

    if config is not None and getattr(config, "ENABLE_USD1_SETTLEMENT", False):
        unreconciled_null_settlement = await core._execute_query_async(
            """
            SELECT COUNT(*) AS cnt
            FROM execution_intents
            WHERE execution_status IN ('pending', 'executed')
              AND reconciled_at IS NULL
              AND settlement_mint IS NULL
            """,
            fetch="one",
        )
        if (
            unreconciled_null_settlement
            and int(unreconciled_null_settlement["cnt"]) > 0
        ):
            raise RuntimeError(
                "ENABLE_USD1_SETTLEMENT requires all pending or unreconciled execution_intents "
                "to have settlement_mint populated."
            )

    _log_best_effort(
        logger.info, "DB preflight OK: canonical trading tables and constraints present"
    )


logger = logging.getLogger(__name__)


class TradingService:
    """Main Trading Service orchestrator.

    This class is the entry point for the trading service. It is responsible for:
    - Initializing all necessary components (config, database, workers, etc.).
    - Managing the concurrent execution of all worker tasks.
    - Handling graceful shutdown on receiving signals like SIGINT or SIGTERM.
    """

    def __init__(self):
        """Initialize the trading service with default component placeholders.

        The actual components are created and wired together in the `initialize`
        method, as their creation can be asynchronous.
        """
        self.worker_id = str(uuid.uuid4())[:8]
        self.config = None
        self.core = None
        self.db_handler = None
        self.executor = None
        self.price_oracle = None
        self.http_server = None
        self.workers = []
        self.worker_objs = []
        self.worker_coroutines = []
        self.worker_tasks = []  # Track actual Task objects
        self._shutdown_event = asyncio.Event()
        self._shutting_down = False  # Prevent duplicate shutdowns

    async def initialize(self):
        """Initialize all service components.

        This method sets up the entire dependency graph for the trading service,
        including database connections, financial components, trading execution
        logic, and background worker tasks.
        """
        try:
            # Load configuration
            self.config = AppConfig()
            self.config.WORKER_ID = self.worker_id
            setup_logging(self.config)

            _log_best_effort(
                logger.info, f"Starting Trading Service [Instance: {self.worker_id}]"
            )

            # Validate wallet configuration
            private_key_b58 = os.environ.get("TRADING_WALLET_PRIVATE_KEY")
            if not private_key_b58:
                raise ValueError("TRADING_WALLET_PRIVATE_KEY not configured")

            wallet = Keypair.from_bytes(base58.b58decode(private_key_b58))
            _log_best_effort(logger.info, f"Wallet loaded: {wallet.pubkey()}")

            # Initialize core components
            self.core = DbCore(self.config.DATABASE_URL, self.config)
            # DB schema preflight for trading layer
            await _preflight_db(self.core, logger, config=self.config)
            pool_role_assessment = await validate_phase0_pool_role_runtime(
                self.core,
                self.config,
            )
            _log_best_effort(
                logger.info,
                "Phase-0 pool-role preflight OK: committee_rows=%s active_tradable_rows=%s unresolved=%s inconsistent=%s resolved_gate=%s",
                pool_role_assessment.committee_rows_checked,
                pool_role_assessment.active_tradable_rows_checked,
                pool_role_assessment.active_tradable_unresolved_rows,
                pool_role_assessment.active_tradable_inconsistent_rows,
                pool_role_assessment.requires_resolved_read_gate,
            )
            usd1_runtime_assessment = assess_usd1_settlement_runtime(self.config)
            sol_quoted_runtime_assessment = assess_sol_quoted_direct_exit_runtime(
                self.config
            )
            self.db_handler = TradingDataAccess(self.core)

            # Financial components
            bankroll_manager = BankrollManager(self.db_handler, self.config)

            # Metrics and monitoring (create first so PriceOracle can use it)
            metrics_manager = TradingMetricsManager(
                self.config, bankroll_manager, self._shutdown_event
            )
            init_metrics("rpc", enabled=self.config.METRICS_ENABLED)
            init_metrics("jito", enabled=self.config.METRICS_ENABLED)
            init_metrics("direct_swap", enabled=self.config.METRICS_ENABLED)

            # Trading reads committee snapshots from DB and recomputes SOL/USD
            # locally so multi-service deployments do not depend on pipeline memory.
            self.price_oracle = PriceOracle(
                self.config,
                metrics=metrics_manager,
                committee_snapshot_reader=self.db_handler,
            )

            # Trading components
            registry = OpenPositionRegistry(self.db_handler, self.config)
            self.executor = JupiterExecutor(self.config, wallet, metrics_manager)
            # Wire PriceOracle for Jito tip calculations (SOL/USD conversion)
            self.executor.set_price_oracle(self.price_oracle)
            await validate_usd1_settlement_runtime_routes(
                self.config,
                self.executor,
                assessment=usd1_runtime_assessment,
                db_core=self.core,
            )
            if sol_quoted_runtime_assessment is not None:
                _log_best_effort(
                    logger.info,
                    "Phase-4 direct-exit prerequisites OK: programs=%s. WSOL route proof now belongs to canary/staging/harness validation, not production startup.",
                    ",".join(
                        program.label
                        for program in sol_quoted_runtime_assessment.enabled_programs
                    ),
                )
            await verify_stable_atas(
                self.config,
                self.executor.rpc_pool,
                wallet.pubkey(),
            )
            trade_logger = ExecutedTradesLogger(
                self.config,
                self.db_handler,
                bankroll_manager,
                self.price_oracle,
                metrics_manager,
            )

            # Wallet balance cache (used for multi-currency inventory management)
            wallet_cache = WalletBalanceCache(
                rpc_client=self.executor.rpc_client,
                rpc_clients=tuple(self.executor.rpc_clients),
                rpc_endpoints=tuple(self.executor.rpc_endpoints),
                wallet_pubkey=wallet.pubkey(),
                stable_mints=getattr(
                    self.config,
                    "ENABLED_STABLE_SETTLEMENT_MINTS",
                    (USDC_MINT_ADDRESS,),
                ),
                ttl_seconds=self.config.WALLET_BALANCE_CACHE_TTL_SECONDS,
                promote_rpc_endpoint=self.executor.switch_rpc_endpoint,
                fresh_read_max_rounds=getattr(
                    self.config,
                    "WALLET_FRESH_READ_MAX_ROUNDS",
                    3,
                ),
                fresh_read_retry_delay_seconds=getattr(
                    self.config,
                    "WALLET_FRESH_READ_RETRY_DELAY_SECONDS",
                    3.0,
                ),
            )
            live_buy_capital_provider = LiveBuyCapitalProvider(
                trading_db=self.db_handler,
                wallet_cache=wallet_cache,
                price_reader=self.price_oracle,
                config=self.config,
            )
            bankroll_manager.set_live_buy_capital_provider(live_buy_capital_provider)
            metrics_manager.set_live_buy_capital_provider(live_buy_capital_provider)
            risk_engine = DecisionAndRiskEngine(
                self.db_handler,
                bankroll_manager,
                self.config,
                metrics_manager,
                live_buy_capital_provider=live_buy_capital_provider,
            )
            await ensure_honest_bankroll_bootstrap(
                trading_db=self.db_handler,
                wallet_cache=wallet_cache,
                price_reader=self.price_oracle,
                config=self.config,
                logger=logger,
            )
            if self.config.LIVE_BUY_CAPITAL_SOURCE == "wallet_reconciled":
                _log_best_effort(
                    logger.warning,
                    "LIVE_BUY_CAPITAL_SOURCE=wallet_reconciled is a rollout mode that assumes a corrected or otherwise healthy/non-anomalous Phase B baseline before canary enablement; this process does not enforce that precondition automatically, and the current Phase C sizing path uses fresh wallet reads rather than WALLET_BALANCE_CACHE_TTL_SECONDS-governed cached balances.",
                )

            # Initialize workers
            trading_worker = TradingWorker(
                self.config,
                self.core,
                risk_engine,
                self.executor,
                registry,
                bankroll_manager,
                trade_logger,
                self.price_oracle,
                metrics_manager,
                shutdown_event=self._shutdown_event,
                wallet_cache=wallet_cache,
            )

            # Construct PriceResolver for pool-based pricing
            price_resolver = PriceResolver(
                self.db_handler, self.price_oracle, self.config
            )

            price_monitor = PriceMonitorTask(
                self.config,
                self.core,
                registry,
                self.executor,
                trade_logger,
                metrics_manager,
                price_resolver=price_resolver,
                shutdown_event=self._shutdown_event,
                wallet_cache=wallet_cache,
            )
            price_monitor.recovery_manager = trading_worker.recovery_manager

            enrichment_task = None
            self.worker_objs = [trading_worker, price_monitor]
            frontier_runtime_policy = get_frontier_runtime_family_policy(self.config)
            legacy_exit_enrichment_enabled = (
                self.config.TRADING_USE_LEGACY_EXIT_ENRICHMENT
                and frontier_runtime_policy.supports_legacy_exit_model_predictions
            )
            if legacy_exit_enrichment_enabled:
                enrichment_task = PositionEnrichmentTask(
                    self.config,
                    self.core,
                    registry,
                    metrics_manager,
                    shutdown_event=self._shutdown_event,
                )
                self.worker_objs.insert(1, enrichment_task)
            elif self.config.TRADING_USE_LEGACY_EXIT_ENRICHMENT:
                _log_best_effort(
                    logger.info,
                    "Legacy exit enrichment requested but unsupported by frontier runtime family %s; new positions will carry direct S1 exit targets.",
                    frontier_runtime_policy.runtime_family,
                )
            else:
                _log_best_effort(
                    logger.info,
                    "Legacy exit enrichment disabled; new positions will carry direct S1 exit targets.",
                )

            # Entry gate: honor TRADING_ENABLED (entries only). Exits/monitoring always run.
            self.worker_coroutines = []
            if self.config.TRADING_ENABLED:
                self.worker_coroutines.append(trading_worker.run())
            else:
                _log_best_effort(
                    logger.warning,
                    "TRADING_ENABLED=false: entry worker disabled; exits/monitoring remain active.",
                )

            # Always run price monitor and metrics heartbeat. Legacy enrichment is opt-in.
            if enrichment_task is not None:
                self.worker_coroutines.append(enrichment_task.run())
            self.worker_coroutines.extend(
                [price_monitor.run(), metrics_manager.run_heartbeat_loop()]
            )

            try:
                self.http_server = await setup_http_server(metrics_manager, self.config)
            except Exception as exc:
                self.http_server = None
                _log_best_effort(
                    logger.warning,
                    "Trading metrics HTTP server failed to start: %s",
                    exc,
                    exc_info=True,
                )

            _log_best_effort(logger.info, "Trading Service initialization complete")

        except Exception as e:
            _log_best_effort(
                logger.critical,
                f"Failed to initialize Trading Service: {e}",
                exc_info=True,
            )
            raise

    async def run(self):
        """Run all worker tasks concurrently and wait for them to complete.

        This method is the main operational loop of the service. It uses
        `asyncio.gather` to run all initialized workers and tasks until the
        service is shut down.
        """
        try:
            # Create tasks from coroutines so we can track and cancel them
            self.worker_tasks = [
                asyncio.create_task(coro) for coro in self.worker_coroutines
            ]
            await asyncio.gather(*self.worker_tasks)
        except asyncio.CancelledError:
            _log_best_effort(logger.info, "Trading Service shutting down...")
        except Exception as e:
            _log_best_effort(logger.error, f"Trading Service error: {e}", exc_info=True)
            raise

    async def shutdown(self):
        """Perform a graceful shutdown of all components.

        This method cancels all running tasks and properly closes all external
        resources like database connection pools and HTTP clients.
        """
        # Prevent duplicate shutdowns
        if self._shutting_down:
            _log_best_effort(
                logger.debug, "Shutdown already in progress, ignoring duplicate request"
            )
            return
        self._shutting_down = True
        _log_best_effort(logger.info, "Initiating graceful shutdown...")

        # Signal workers to stop
        self._shutdown_event.set()

        # Call stop() on all worker objects that have it
        for worker in self.worker_objs:
            if hasattr(worker, "stop"):
                worker.stop()

        # Give workers time to finish gracefully
        if self.worker_tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*self.worker_tasks, return_exceptions=True),
                    timeout=10.0,  # 10 seconds for graceful shutdown
                )
                _log_best_effort(logger.info, "All workers stopped gracefully")
            except asyncio.TimeoutError:
                _log_best_effort(
                    logger.warning,
                    "Some workers didn't stop gracefully, forcing cancellation",
                )
                # Force cancel any remaining tasks
                for task in self.worker_tasks:
                    if not task.done():
                        task.cancel()

        # Call cleanup() on all worker objects after they've stopped
        for worker in self.worker_objs:
            if hasattr(worker, "cleanup"):
                try:
                    await worker.cleanup()
                except Exception as e:
                    _log_best_effort(
                        logger.error, f"Worker cleanup failed: {e}", exc_info=True
                    )

        # Cleanup resources with error isolation
        cleanup_errors = []

        if self.executor:
            try:
                await self.executor.close()
            except Exception as e:
                _log_best_effort(
                    logger.error, f"Executor cleanup failed: {e}", exc_info=True
                )
                cleanup_errors.append(("executor", e))

        if self.price_oracle:
            try:
                await self.price_oracle.close()
            except Exception as e:
                _log_best_effort(
                    logger.error, f"Price oracle cleanup failed: {e}", exc_info=True
                )
                cleanup_errors.append(("price_oracle", e))

        if self.http_server:
            try:
                await self.http_server.shutdown()
                _log_best_effort(logger.info, "HTTP metrics server shut down")
            except Exception as e:
                _log_best_effort(
                    logger.error, f"HTTP server cleanup failed: {e}", exc_info=True
                )
                cleanup_errors.append(("http_server", e))

        # Database pool cleanup is most critical - always attempt it
        if self.core:
            try:
                self.core.close_pool()
            except Exception as e:
                _log_best_effort(
                    logger.error,
                    f"Database pool cleanup failed: {e}",
                    exc_info=True,
                )
                cleanup_errors.append(("db_pool", e))

        if cleanup_errors:
            _log_best_effort(
                logger.warning,
                f"Trading Service shutdown completed with {len(cleanup_errors)} errors: "
                f"{[name for name, _ in cleanup_errors]}",
            )
        else:
            _log_best_effort(logger.info, "Trading Service shutdown complete")


async def _main_async():
    """Asynchronous main entry point for the service.

    This function creates the `TradingService` instance, sets up signal handlers
    for graceful shutdown, and manages the service's lifecycle.
    """
    service = TradingService()

    # Track shutdown task to avoid creating multiples
    shutdown_task = None

    # Setup signal handlers
    def signal_handler(sig, frame):
        _log_best_effort(logger.info, f"Received signal {sig}")
        nonlocal shutdown_task
        if shutdown_task is None or shutdown_task.done():
            shutdown_task = asyncio.create_task(service.shutdown())

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    try:
        await service.initialize()
        await service.run()
    except Exception as e:
        _log_best_effort(logger.critical, f"Trading Service failed: {e}", exc_info=True)
        sys.exit(1)
    finally:
        await service.shutdown()


def main():
    """Main synchronous entry point for the Trading Service."""
    try:
        asyncio.run(_main_async())
    except KeyboardInterrupt:
        print("\nTrading Service stopped by user")
    except Exception as e:
        print(f"Fatal error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
