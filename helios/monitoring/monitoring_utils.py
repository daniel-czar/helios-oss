# helios/monitoring/monitoring_utils.py
"""
Project Helios Monitoring Utilities.

This module provides centralized utilities for monitoring aspects of the Project Helios
data pipeline. It primarily focuses on:
1.  **Logging Configuration (`setup_logging`):** Initializes and configures the
    Python standard logging system for the entire application based on settings
    provided via the `AppConfig` object. This includes setting log levels,
    formats, and handlers for file and console output.
2.  **Metrics Aggregation (`PipelineRunMetrics`):** A class to track and
    summarize operational metrics for a single pipeline run, such as timings,
    data counts (new pools, records added), and errors.
3.  **Alerting (`send_telegram_notification`):** An asynchronous function to send
    notifications (e.g., run summaries, critical alerts) to a configured
    Telegram chat.

These utilities are crucial for observing the pipeline's behavior, diagnosing
issues, and providing operational visibility.
"""

import logging
import logging.handlers
import os
import time
import threading
from datetime import datetime, timezone
from typing import TYPE_CHECKING, List, Optional, Any, Dict

# Import the real logging module for isinstance checks within this module
import logging as actual_logging_module

if TYPE_CHECKING:
    # This import is only for type hinting purposes.
    try:
        from helios.config import AppConfig
    except ImportError:
        # Define a stub for type checking if AppConfig is not found
        class AppConfig:  # type: ignore
            """
            A stub for AppConfig for type checking purposes only when the actual
            AppConfig cannot be imported (e.g., during isolated linting/type checking).
            """

            LOG_LEVEL: str
            TELEGRAM_BOT_TOKEN: str | None
            TELEGRAM_CHAT_ID: str | None
            LOG_FILE_PATH: Optional[str]  # Added for type hinting


# Attempt to import telegram library for type hinting and actual use
try:
    from telegram import Bot
    from telegram.error import TelegramError
except ImportError:
    # Define dummy classes if python-telegram-bot is not installed
    # This allows the module to be imported, but send_telegram_notification will log an error.
    class Bot:  # type: ignore
        """
        A dummy Bot class used when the 'python-telegram-bot' library is not installed.
        This allows the module to be imported without raising an ImportError, but
        Telegram notifications will not function and will log an error.
        """

        def __init__(self, token: str):
            """
            Initializes the dummy Bot.

            Args:
                token (str): The bot token (unused in dummy).
            """
            try:
                actual_logging_module.getLogger(__name__).error(
                    "Telegram Bot library not found. Telegram notifications will fail."
                )
            except Exception:
                pass

        async def send_message(self, chat_id: str, text: str, **kwargs: Any) -> None:
            """
            Dummy send_message method. Raises NotImplementedError.

            Args:
                chat_id (str): The chat ID (unused).
                text (str): The message text (unused).
                **kwargs (Any): Additional arguments (unused).

            Raises:
                NotImplementedError: Always, as the library is not found.
            """
            raise NotImplementedError("Telegram Bot library not found.")

    class TelegramError(Exception):  # type: ignore
        """
        A dummy TelegramError class used when the 'python-telegram-bot' library
        is not installed.
        """

        pass


# Default log file path (fallback if LOG_FILE_PATH env var is not set)
_DEFAULT_LOCAL_LOG_DIR = "logs"
_DEFAULT_LOCAL_LOG_FILE_NAME = "pipeline.log"
_FALLBACK_DEFAULT_LOG_FILE_PATH = os.path.join(
    _DEFAULT_LOCAL_LOG_DIR, _DEFAULT_LOCAL_LOG_FILE_NAME
)

# Standard log format for the project
LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
"""Standard log message format used across the application."""

_logging_configured = False  # Module-level flag to track if setup has run once
_logging_lock = threading.Lock()  # Thread lock for concurrent setup_logging calls


def _ensure_console_handler(
    root_logger: actual_logging_module.Logger,
    formatter: actual_logging_module.Formatter,
    desired_level: int,
) -> None:
    """
    Ensures a single named console handler ("HeliosStreamHandler") is present on the root logger.

    It first removes any existing Helios console handlers (identified by name)
    to prevent duplicates, then adds a new StreamHandler configured with the
    provided formatter and desired log level.

    Args:
        root_logger (logging.Logger): The root logger instance to configure.
        formatter (logging.Formatter): The log message formatter to apply to the handler.
        desired_level (int): The logging level (e.g., logging.INFO, logging.DEBUG)
                             to set for the console handler.
    """
    # Remove any existing Helios console handlers first
    for handler in root_logger.handlers[:]:
        if getattr(handler, "name", None) in (
            "HeliosStreamHandler",
            "HeliosStreamHandlerFallback",
        ):  # Old fallback name
            root_logger.removeHandler(handler)
            if hasattr(handler, "close") and callable(handler.close):
                try:
                    handler.close()
                except Exception:
                    pass

    stream_handler = actual_logging_module.StreamHandler()
    stream_handler.setFormatter(formatter)
    stream_handler.name = "HeliosStreamHandler"  # Consistent name
    stream_handler.setLevel(
        desired_level
    )  # Handler should also respect the overall level
    root_logger.addHandler(stream_handler)


def setup_logging(config: "AppConfig") -> None:
    """
    Initializes and configures the global Python logging system for Project Helios.

    This function sets up the root logger with a specified log level derived from
    the `config.LOG_LEVEL` attribute. It applies a standard message format and
    configures handlers for both file output and console output.

    The log file path is determined by the `LOG_FILE_PATH` environment variable
    (via `config.LOG_FILE_PATH`). If not set, it falls back to a local 'logs/pipeline.log'.

    The function is designed to be idempotent.

    Args:
        config (AppConfig): The application configuration object, expected to have
                            `LOG_LEVEL` and optionally `LOG_FILE_PATH` attributes.
    """
    global _logging_configured

    # Synchronize concurrent calls to prevent duplicate handlers
    with _logging_lock:
        _setup_logging_internal(config)


def _setup_logging_internal(config: "AppConfig") -> None:
    """Internal logging setup implementation.

    This function contains the core logic for configuring the Python logger.
    It must be called from within the `_logging_lock` to ensure thread-safe
    initialization.
    """
    global _logging_configured

    log_level_str = getattr(config, "LOG_LEVEL", "INFO").upper()
    numeric_log_level = getattr(actual_logging_module, log_level_str, None)

    # Determine the log file path
    # The AppConfig class should handle loading LOG_FILE_PATH from env
    # If it's not in AppConfig or None, use the fallback.
    log_file_path_from_config = getattr(config, "LOG_FILE_PATH", None)
    actual_log_file_path = (
        log_file_path_from_config
        if log_file_path_from_config
        else _FALLBACK_DEFAULT_LOG_FILE_PATH
    )

    root_logger = actual_logging_module.getLogger()

    if not isinstance(numeric_log_level, int):
        # Handle invalid log level string
        original_handlers = list(root_logger.handlers)
        for h_temp in original_handlers:
            root_logger.removeHandler(h_temp)
            if hasattr(h_temp, "close") and callable(h_temp.close):
                try:
                    h_temp.close()
                except Exception:
                    pass

        _temp_formatter = actual_logging_module.Formatter(
            "%(asctime)s - %(name)s - %(levelname)s - %(message)s (logging setup warning)"
        )
        _temp_console_handler = actual_logging_module.StreamHandler()
        _temp_console_handler.setFormatter(_temp_formatter)

        root_logger.addHandler(_temp_console_handler)
        root_logger.setLevel(actual_logging_module.INFO)

        invalid_level_logger = actual_logging_module.getLogger(
            "helios.monitoring.invalid_config"
        )
        invalid_level_logger.warning(
            f"Invalid LOG_LEVEL '{getattr(config, 'LOG_LEVEL', 'NotSet')}' found in configuration. "
            f"Defaulting to INFO."
        )
        numeric_log_level = actual_logging_module.INFO

        root_logger.removeHandler(_temp_console_handler)

    # Clear any "Helios" handlers added by previous calls to this function
    if _logging_configured or root_logger.hasHandlers():
        for handler in root_logger.handlers[:]:
            handler_name = getattr(handler, "name", None)
            if handler_name is not None and "Helios" in handler_name:
                root_logger.removeHandler(handler)
                if hasattr(handler, "close") and callable(handler.close):
                    try:
                        handler.close()
                    except Exception:
                        pass

    root_logger.setLevel(numeric_log_level)
    formatter = actual_logging_module.Formatter(LOG_FORMAT)

    file_handler_added = False
    try:
        # Ensure the directory for the log file exists
        log_dir = os.path.dirname(actual_log_file_path)
        if log_dir and not os.path.exists(
            log_dir
        ):  # Check if log_dir is not empty (e.g. if path is just "file.log")
            os.makedirs(log_dir, exist_ok=True)
            actual_logging_module.getLogger(__name__).info(
                f"Created log directory: {log_dir}"
            )

        file_handler = actual_logging_module.FileHandler(actual_log_file_path, mode="a")
        file_handler.setFormatter(formatter)
        file_handler.name = "HeliosFileHandler"
        file_handler.setLevel(numeric_log_level)
        root_logger.addHandler(file_handler)
        file_handler_added = True
    except Exception as e:
        crit_logger = actual_logging_module.getLogger(
            "helios.monitoring.critical_error"
        )
        if not crit_logger.hasHandlers():
            crit_console_handler = actual_logging_module.StreamHandler()
            crit_console_handler.setFormatter(
                actual_logging_module.Formatter(
                    "%(asctime)s - %(name)s - %(levelname)s - CRITICAL SETUP ERROR: %(message)s"
                )
            )
            crit_logger.addHandler(crit_console_handler)
            crit_logger.propagate = False
        crit_logger.setLevel(actual_logging_module.ERROR)
        try:
            crit_logger.error(
                f"Failed to configure file logger at {actual_log_file_path}: {e}. "
                "File logging will be disabled for this session."
            )
        except Exception:
            pass
        # Don't change root_logger level here, it's already set
        # root_logger.setLevel(numeric_log_level) # This line was redundant

    _ensure_console_handler(root_logger, formatter, numeric_log_level)

    if not _logging_configured:
        setup_logger = actual_logging_module.getLogger(__name__)
        if setup_logger.isEnabledFor(actual_logging_module.DEBUG):
            setup_logger.debug(
                f"Project Helios logging configured. Level: {log_level_str}, Path: {actual_log_file_path if file_handler_added else 'File logging disabled'}"
            )
    _logging_configured = True


class PipelineRunMetrics:
    """
    Aggregates and summarizes operational metrics for a single pipeline run.

    This class tracks various counts and timings throughout the pipeline's
    execution, such as the number of new pools discovered, data records
    added, errors encountered, and total run duration. It provides a
    `get_summary()` method to produce a human-readable report.

    The `PipelineOrchestrator` typically instantiates this class at the
    beginning of a run and calls its methods to record events and data.
    """

    def __init__(self) -> None:
        """Initializes all metric counters to zero or their default state."""
        self.run_start_time_dt: Optional[datetime] = None
        self.run_start_time: Optional[float] = None
        self.run_end_time: Optional[float] = None
        self.new_pools_discovered: int = 0
        self.token_timeseries_stored: int = 0
        self.pool_timeseries_stored: int = 0
        self.pools_processed_for_lifecycle: int = 0
        self.pools_transitioned: int = 0
        self.pools_excluded_as_established: int = 0
        self.pools_exclusion_skipped: int = 0
        self.api_calls: Dict[str, int] = {}
        self.token_api_calls: int = 0
        self.unique_tokens_fetched: int = 0
        # self.cache_hit_rate: float = 0.0 # Will be a property
        self.token_cache_actual_hits: int = 0
        self.static_cache_updates: int = 0
        self.tokens_with_invalid_metadata: int = 0
        self.duplicate_token_fetch_attempts: int = 0
        self.pools_enrichment_updated: int = 0

        self.tokens_metadata_processed: int = 0
        self.tokens_metadata_updated: int = 0
        self.tokens_metadata_skipped: int = 0

        # FEAT-103: State floor override metrics
        self.pools_with_boost: int = 0
        self.state_floor_overrides: int = 0

        self.pools_collected_by_status = {
            "ACTIVE": 0,
            "EARLY_COOLDOWN": 0,
            "LATE_COOLDOWN": 0,
        }
        self.pools_skipped_due_to_interval = {"EARLY_COOLDOWN": 0, "LATE_COOLDOWN": 0}

        self.circuit_breaker_trips: Dict[str, int] = {}

        self.api_credits_remaining: Optional[int] = None
        self.projected_days_remaining: Optional[float] = None

        self.errors: List[Dict[str, Any]] = []

    @property
    def cache_hit_rate(self) -> float:
        """Calculates the token cache hit rate for the current run."""
        total_attempts = self.token_cache_actual_hits + self.token_api_calls
        if total_attempts > 0:
            return self.token_cache_actual_hits / total_attempts
        return 0.0

    def set_run_start_time(self) -> None:
        """Sets the start time of the pipeline run using current UTC time and monotonic clock."""
        self.run_start_time_dt = datetime.now(timezone.utc)
        self.run_start_time = time.monotonic()

    def _set_run_end_time(self) -> None:
        """
        Internal helper to set the end time of the pipeline run using monotonic clock.
        """
        self.run_end_time = time.monotonic()

    def set_run_end_time_success(self) -> None:
        """Marks the pipeline run as successful and sets the end time."""
        self._set_run_end_time()

    def set_run_end_time_failure(
        self, exception_obj: Optional[Exception] = None
    ) -> None:
        """
        Marks the pipeline run as failed, sets the end time, and optionally adds a
        generic "Run failed with exception" error if an exception object is provided
        and such a generic message isn't already present for this failure event.

        Args:
            exception_obj (Optional[Exception]): The exception object that caused the
                overall run failure, if available.
        """
        self._set_run_end_time()
        if exception_obj:
            err_msg = f"Run failed with exception: {type(exception_obj).__name__}"
            already_logged_generic_failure = any(
                isinstance(e, dict)
                and e.get("message") == err_msg
                and e.get("type") == type(exception_obj).__name__
                for e in self.errors
            )
            if not already_logged_generic_failure:
                self.add_error(err_msg, exception_obj)

    def increment_new_pools_discovered(self, count: int = 1) -> None:
        """Increment the counter for newly discovered pools."""
        self.new_pools_discovered += count

    def increment_token_timeseries_added(self, count: int = 1) -> None:
        """Increment the counter for stored token timeseries records."""
        self.token_timeseries_stored += count

    def increment_pool_timeseries_added(self, count: int = 1) -> None:
        """Increment the counter for stored pool timeseries records."""
        self.pool_timeseries_stored += count

    def increment_pools_processed_for_lifecycle(self, count: int = 1) -> None:
        """Increment counter for pools evaluated for lifecycle transitions."""
        self.pools_processed_for_lifecycle += count

    def increment_pools_transitioned(self, count: int = 1) -> None:
        """Increment counter for pools that transitioned to a new lifecycle state."""
        self.pools_transitioned += count

    def increment_api_call(self, endpoint_category: str = "general") -> None:
        """Increment the counter for a specific category of API calls."""
        self.api_calls[endpoint_category] = self.api_calls.get(endpoint_category, 0) + 1

    def increment_circuit_breaker_trip(self, error_code: str) -> None:
        """Increment the counter for circuit breaker trips, categorized by error code."""
        if error_code not in self.circuit_breaker_trips:
            self.circuit_breaker_trips[error_code] = 0
        self.circuit_breaker_trips[error_code] += 1

    def add_error(
        self, error_message: str, error_obj: Optional[Exception] = None
    ) -> None:
        """Add an error to the metrics with timestamp and type information.

        Args:
            error_message: A human-readable message describing the error.
            error_obj: The exception object, if available.
        """
        self.errors.append(
            {
                "message": error_message,
                "type": type(error_obj).__name__ if error_obj else "UnknownError",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )

    async def count_active_boosts(self, pipeline_db) -> None:
        """Count the number of pools with an active 'boost' flag.

        Args:
            pipeline_db: PipelineDataAccess instance for querying boost flags
        """
        logger = logging.getLogger(__name__)
        try:
            active_boosts = await pipeline_db.get_all_active_boosts()
            self.pools_with_boost = len(active_boosts)
            try:
                logger.debug(
                    f"Found {self.pools_with_boost} pools with active position boosts"
                )
            except Exception:
                pass
        except Exception as e:
            try:
                logger.error(f"Error counting active boosts: {e}")
            except Exception:
                pass

    def get_status(self) -> str:
        """Determine the overall status of the pipeline run.

        The status is derived from the errors recorded during the run.

        Returns:
            A status string: "SUCCESS", "FAILURE", "SKIPPED (Lock)", or "INTERRUPTED".
        """

        def get_error_message(err):
            if isinstance(err, dict):
                return str(err.get("message", ""))
            else:
                return str(err)

        if any(
            "Failed to acquire pipeline lock" in get_error_message(err)
            for err in self.errors
        ):
            return "SKIPPED (Lock)"
        elif any(
            "INTERRUPTED" in get_error_message(err).upper() for err in self.errors
        ):
            return "INTERRUPTED"
        elif self.errors:
            return "FAILURE"
        else:
            return "SUCCESS"

    def to_summary_string(self) -> str:
        """Return a concise, one-line summary of the pipeline run metrics.

        Returns:
            A string summarizing the key metrics of the run.
        """
        duration_seconds = 0.0
        if self.run_start_time is not None and self.run_end_time is not None:
            duration_seconds = self.run_end_time - self.run_start_time

        parts = [
            f"Duration: {duration_seconds:.1f}s",
            f"New Pools: {self.new_pools_discovered}",
            f"Tokens Processed: {self.tokens_metadata_processed} (Updated: {self.tokens_metadata_updated}, Unchanged: {self.tokens_metadata_skipped})",
            f"Token Timeseries: {self.token_timeseries_stored}",
            f"Pool Timeseries: {self.pool_timeseries_stored}",
        ]
        if self.errors:
            parts.append(f"Errors: {len(self.errors)}")
        return ", ".join(parts)

    def get_summary(self) -> str:
        """Generate a detailed, multi-line summary of all pipeline run metrics.

        Returns:
            A formatted string containing a detailed report of the pipeline run.
        """
        duration_seconds = 0.0
        if self.run_start_time is not None and self.run_end_time is not None:
            duration_seconds = self.run_end_time - self.run_start_time

        status = self.get_status()

        summary_lines = [
            f"Pipeline Run Summary ({status})",
            f"  Start Time: {self.run_start_time_dt.isoformat() if self.run_start_time_dt else 'N/A'}",
            f"  Duration: {duration_seconds:.2f} seconds",
            f"  New Pools Discovered: {self.new_pools_discovered}",
            f"  Tokens Processed: {self.tokens_metadata_processed} (Updated: {self.tokens_metadata_updated}, Unchanged: {self.tokens_metadata_skipped})",
            f"  Token Timeseries Added: {self.token_timeseries_stored}",
            f"  Pool Timeseries Added: {self.pool_timeseries_stored}",
            f"  Pools Processed (Lifecycle): {self.pools_processed_for_lifecycle}",
            f"  Pools Transitioned: {self.pools_transitioned}",
            f"  Pools Excluded (Established): {self.pools_excluded_as_established}",
            f"  Exclusion Attempts Skipped: {self.pools_exclusion_skipped}",
            f"  Pools with Position Boost: {self.pools_with_boost}",
            f"  State Floor Overrides: {self.state_floor_overrides}",
            f"  Token Cache Actual Hits: {self.token_cache_actual_hits}",
            f"  Cache Hit Rate: {self.cache_hit_rate:.2%}",  # Uses the property
            f"  Tokens with Invalid Metadata: {self.tokens_with_invalid_metadata}",
            f"  Duplicate Token Fetch Attempts: {self.duplicate_token_fetch_attempts}",
            f"  Pools Enrichment Updated: {self.pools_enrichment_updated}",
            f"  Errors Encountered: {len(self.errors)}",
        ]

        if self.errors:
            summary_lines.append("  Error Details (first 3):")
            for i, err_detail in enumerate(self.errors[:3]):
                # FIX: Add check for None to prevent AttributeError
                if err_detail:
                    err_msg = str(err_detail.get("message", "N/A"))[:100]
                    err_type = str(err_detail.get("type", "Unknown"))
                    summary_lines.append(f"    - {err_type}: {err_msg}")
            if len(self.errors) > 3:
                summary_lines.append(
                    f"    ... and {len(self.errors) - 3} more error(s)."
                )

        if self.circuit_breaker_trips:
            summary_lines.append(
                f"  Circuit Breaker Trips: {', '.join(f'{code}:{count}' for code, count in self.circuit_breaker_trips.items())}"
            )

        if self.api_credits_remaining is not None:
            summary_lines.append(
                f"  API Credits: {self.api_credits_remaining:,} "
                f"(~{self.projected_days_remaining:.1f} days)"
                if self.projected_days_remaining is not None
                else f"  API Credits: {self.api_credits_remaining:,}"
            )

        return "\n".join(summary_lines)

    def get_token_dedup_ratio(self) -> float:
        """Calculate the ratio of API calls to unique tokens fetched.

        A high ratio indicates that the same tokens are being requested from the
        API multiple times, suggesting an inefficiency or an issue with caching.

        Returns:
            The calculated deduplication ratio as a float.
        """
        if self.unique_tokens_fetched == 0:
            return 0.0 if self.token_api_calls == 0 else float("inf")
        return self.token_api_calls / self.unique_tokens_fetched


async def send_telegram_notification(message: str, config: "AppConfig") -> bool:
    """Send an asynchronous Telegram notification with error handling.

    This function sends a message to the configured Telegram chat. It is designed
    to be resilient, logging warnings or errors if the Telegram library is not
    installed or if the API call fails, without crashing the application.

    Returns:
        True if the notification was sent successfully, False otherwise.
    """
    logger = actual_logging_module.getLogger(__name__)

    bot_token = getattr(config, "TELEGRAM_BOT_TOKEN", None)
    chat_id = getattr(config, "TELEGRAM_CHAT_ID", None)

    if not bot_token or not chat_id:
        try:
            logger.warning(
                "Telegram BOT_TOKEN or CHAT_ID not configured. Skipping notification."
            )
        except Exception:
            pass
        return False

    try:
        if "Bot" not in globals() or Bot.__module__ == __name__:
            try:
                logger.error(
                    "Telegram Bot library (python-telegram-bot) not properly loaded or is a dummy. "
                    "Cannot send notification."
                )
            except Exception:
                pass
            return False

        bot = Bot(token=bot_token)
        await bot.send_message(chat_id=chat_id, text=message)
        try:
            logger.info("Successfully sent Telegram notification.")
        except Exception:
            pass
        return True
    except TelegramError as e:
        try:
            logger.error(f"Failed to send Telegram notification: {e}", exc_info=True)
        except Exception:
            pass
        return False
    except Exception as e:
        try:
            logger.error(
                f"Unexpected error sending Telegram notification: {e}", exc_info=True
            )
        except Exception:
            pass
        return False
