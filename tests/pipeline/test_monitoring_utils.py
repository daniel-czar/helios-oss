# tests/pipeline/test_monitoring_utils.py
"""
Comprehensive unit tests for helios/monitoring/monitoring_utils.py

This test file aims for 100% code coverage while focusing on scenarios
that would catch real bugs in production.
"""

import pytest
import asyncio
import sys
import threading
import logging
import os
import tempfile
import shutil
from unittest.mock import patch, MagicMock, AsyncMock

import helios.monitoring.monitoring_utils as monitoring_utils_module

# Import the module under test
from helios.monitoring.monitoring_utils import (
    PipelineRunMetrics,
    setup_logging,
    send_telegram_notification,
    _ensure_console_handler,
    LOG_FORMAT,
)


# ============================================================================
# FIXTURES
# ============================================================================


@pytest.fixture
def app_config():
    """Create a mock AppConfig for testing."""
    config = MagicMock()
    config.LOG_LEVEL = "INFO"
    config.LOG_FILE_PATH = None
    config.TELEGRAM_BOT_TOKEN = "test_bot_token"
    config.TELEGRAM_CHAT_ID = "test_chat_id"
    return config


@pytest.fixture
def temp_log_dir():
    """Create a temporary directory for log files."""
    temp_dir = tempfile.mkdtemp()
    yield temp_dir
    # Cleanup
    shutil.rmtree(temp_dir, ignore_errors=True)


@pytest.fixture
def reset_logging_state():
    """Reset logging state before and after tests."""
    # Store original state
    root_logger = logging.getLogger()
    original_handlers = root_logger.handlers.copy()
    original_level = root_logger.level

    # Reset before test
    with patch("helios.monitoring.monitoring_utils._logging_configured", False):
        yield

    # Restore after test
    root_logger.handlers = original_handlers
    root_logger.setLevel(original_level)


@pytest.fixture
def metrics():
    """Create a fresh PipelineRunMetrics instance."""
    return PipelineRunMetrics()


@pytest.fixture
def mock_pipeline_db():
    """Create a mock PipelineDataAccess for testing."""
    mock_db = MagicMock()
    mock_db.get_all_active_boosts = AsyncMock(
        return_value=[
            {"pool_address": "pool1", "boost_active": True},
            {"pool_address": "pool2", "boost_active": True},
            {"pool_address": "pool3", "boost_active": True},
        ]
    )
    return mock_db


# ============================================================================
# TESTS FOR _ensure_console_handler
# ============================================================================


def test_ensure_console_handler_removes_existing():
    """Test that _ensure_console_handler removes existing Helios handlers."""
    # GIVEN: A logger with existing Helios handlers
    test_logger = logging.Logger("test")
    old_handler = logging.StreamHandler()
    old_handler.name = "HeliosStreamHandler"
    test_logger.addHandler(old_handler)

    formatter = logging.Formatter(LOG_FORMAT)

    # WHEN: Ensuring console handler
    _ensure_console_handler(test_logger, formatter, logging.INFO)

    # THEN: Old handler should be removed and new one added
    assert old_handler not in test_logger.handlers
    assert len(test_logger.handlers) == 1
    assert test_logger.handlers[0].name == "HeliosStreamHandler"


def test_ensure_console_handler_removes_legacy_name():
    """Test removal of legacy handler name."""
    # GIVEN: A logger with legacy named handler
    test_logger = logging.Logger("test")
    old_handler = logging.StreamHandler()
    old_handler.name = "HeliosStreamHandlerFallback"
    test_logger.addHandler(old_handler)

    formatter = logging.Formatter(LOG_FORMAT)

    # WHEN: Ensuring console handler
    _ensure_console_handler(test_logger, formatter, logging.DEBUG)

    # THEN: Legacy handler should be removed
    assert old_handler not in test_logger.handlers
    assert test_logger.handlers[0].name == "HeliosStreamHandler"


def test_ensure_console_handler_close_exception():
    """Test that close() exceptions are ignored."""
    # GIVEN: A handler that raises on close
    test_logger = logging.Logger("test")
    bad_handler = MagicMock()
    bad_handler.name = "HeliosStreamHandler"
    bad_handler.close.side_effect = Exception("Close failed")
    test_logger.addHandler(bad_handler)

    formatter = logging.Formatter(LOG_FORMAT)

    # WHEN/THEN: Should not raise
    _ensure_console_handler(test_logger, formatter, logging.WARNING)
    assert len(test_logger.handlers) == 1


# ============================================================================
# TESTS FOR setup_logging
# ============================================================================


def test_setup_logging_basic(app_config, reset_logging_state):
    """Test basic logging setup with default configuration."""
    # WHEN: Setting up logging
    setup_logging(app_config)

    # THEN: Root logger should be configured
    root_logger = logging.getLogger()
    assert root_logger.level == logging.INFO

    # Should have at least console handler
    helios_handlers = [
        h
        for h in root_logger.handlers
        if hasattr(h, "name") and "Helios" in str(h.name)
    ]
    assert len(helios_handlers) >= 1


def test_setup_logging_with_file_path(app_config, temp_log_dir, reset_logging_state):
    """Test logging setup with file output."""
    # GIVEN: Config with log file path
    log_file = os.path.join(temp_log_dir, "test.log")
    app_config.LOG_FILE_PATH = log_file

    # WHEN: Setting up logging
    setup_logging(app_config)

    # THEN: Should create log file
    test_logger = logging.getLogger("test")
    test_logger.info("Test message")

    assert os.path.exists(log_file)
    with open(log_file, "r") as f:
        content = f.read()
        assert "Test message" in content


def test_setup_logging_creates_directory(app_config, temp_log_dir, reset_logging_state):
    """Test that setup_logging creates missing log directory."""
    # GIVEN: A log path with non-existent directory
    nested_dir = os.path.join(temp_log_dir, "subdir", "logs")
    log_file = os.path.join(nested_dir, "test.log")
    app_config.LOG_FILE_PATH = log_file

    # WHEN: Setting up logging
    setup_logging(app_config)

    # THEN: Directory should be created
    assert os.path.exists(nested_dir)


def test_setup_logging_invalid_log_level(app_config, reset_logging_state):
    """Test handling of invalid log level."""
    # GIVEN: Invalid log level
    app_config.LOG_LEVEL = "INVALID_LEVEL"

    # WHEN: Setting up logging
    with patch(
        "helios.monitoring.monitoring_utils.actual_logging_module.getLogger"
    ) as mock_get_logger:
        mock_logger = MagicMock()
        mock_get_logger.return_value = mock_logger

        setup_logging(app_config)

        # THEN: Should log warning and use INFO
        assert any(
            "Invalid LOG_LEVEL" in str(call)
            for call in (
                list(mock_logger.warning.call_args_list)
                + list(mock_logger.method_calls)
            )
        )


def test_setup_logging_file_handler_failure(app_config, reset_logging_state):
    """Test handling of file handler creation failure."""
    # GIVEN: A path that will fail
    app_config.LOG_FILE_PATH = "/invalid/path/that/cannot/be/created/test.log"

    # WHEN: Setting up logging
    setup_logging(app_config)

    # THEN: Should handle error gracefully
    # Console handler should still be added
    root_logger = logging.getLogger()
    assert any(isinstance(h, logging.StreamHandler) for h in root_logger.handlers)


def test_setup_logging_file_handler_failure_logger_failure_is_best_effort(
    app_config, reset_logging_state, monkeypatch
):
    """Critical setup logging should not replace the degraded logging setup."""
    crit_logger = logging.getLogger("helios.monitoring.critical_error")
    monkeypatch.setattr(
        crit_logger,
        "error",
        MagicMock(side_effect=Exception("log failed")),
    )

    with patch(
        "helios.monitoring.monitoring_utils.actual_logging_module.FileHandler",
        side_effect=OSError("cannot open log file"),
    ):
        setup_logging(app_config)

    root_logger = logging.getLogger()
    assert any(isinstance(h, logging.StreamHandler) for h in root_logger.handlers)


def test_dummy_bot_logger_failure_is_best_effort(monkeypatch):
    """Dummy telegram bot setup should swallow logger failures when library is absent."""
    if monitoring_utils_module.Bot.__module__ != monitoring_utils_module.__name__:
        pytest.skip("python-telegram-bot installed; dummy Bot path unavailable")

    def raise_on_get_logger(_name: str) -> logging.Logger:
        raise RuntimeError("logger unavailable")

    monkeypatch.setattr(
        monitoring_utils_module.actual_logging_module,
        "getLogger",
        raise_on_get_logger,
    )

    monitoring_utils_module.Bot("token")


def test_setup_logging_idempotent(app_config, reset_logging_state):
    """Test that multiple calls to setup_logging don't create duplicate handlers."""
    # WHEN: Calling setup_logging multiple times
    setup_logging(app_config)
    setup_logging(app_config)
    setup_logging(app_config)

    # THEN: Should not have duplicate handlers
    root_logger = logging.getLogger()
    helios_handlers = [
        h
        for h in root_logger.handlers
        if hasattr(h, "name") and "Helios" in str(h.name)
    ]

    # Should have at most 2 (console + file)
    assert len(helios_handlers) <= 2


def test_setup_logging_concurrent_calls(app_config, reset_logging_state):
    """
    Test that concurrent calls to setup_logging don't create duplicate handlers.

    Why important: In production, multiple services may initialize logging
    simultaneously. Duplicate handlers cause duplicate log entries and
    resource waste. This ensures thread-safe logging initialization.
    """
    results = []

    def setup_and_check():
        """Function to run in each thread"""
        setup_logging(app_config)
        results.append(True)

    # WHEN: Multiple threads call setup_logging simultaneously
    threads = []
    for i in range(5):
        thread = threading.Thread(target=setup_and_check)
        threads.append(thread)
        thread.start()

    # Wait for all threads to complete
    for thread in threads:
        thread.join(timeout=2.0)

    # THEN: All threads should complete
    assert len(results) == 5

    # THEN: Should have exactly one set of Helios handlers
    root_logger = logging.getLogger()
    helios_handlers = [
        h
        for h in root_logger.handlers
        if hasattr(h, "name") and "Helios" in str(h.name)
    ]

    # Should have at most 2 handlers (StreamHandler and optionally FileHandler)
    assert (
        len(helios_handlers) <= 2
    ), f"Found {len(helios_handlers)} Helios handlers, expected <= 2"

    # Verify no duplicate handler names
    handler_names = [h.name for h in helios_handlers]
    assert len(handler_names) == len(
        set(handler_names)
    ), "Duplicate handler names found"


def test_setup_logging_empty_log_dir_path(app_config, reset_logging_state):
    """Test handling of log file with no directory component."""
    # GIVEN: A log file path with no directory
    app_config.LOG_FILE_PATH = "simple.log"

    # WHEN: Setting up logging (should not crash)
    setup_logging(app_config)

    # THEN: Should work without error
    root_logger = logging.getLogger()
    assert root_logger.level in [logging.INFO, logging.DEBUG, logging.WARNING]


# ============================================================================
# TESTS FOR PipelineRunMetrics
# ============================================================================


def test_pipeline_metrics_initialization(metrics):
    """Test that all metrics are properly initialized."""
    assert metrics.run_start_time_dt is None
    assert metrics.run_start_time is None
    assert metrics.run_end_time is None
    assert metrics.new_pools_discovered == 0
    assert metrics.token_timeseries_stored == 0
    assert metrics.pools_with_boost == 0
    assert metrics.state_floor_overrides == 0
    assert len(metrics.errors) == 0
    assert metrics.api_credits_remaining is None


def test_pipeline_metrics_set_times(metrics):
    """Test time setting methods."""
    # WHEN: Setting start time
    metrics.set_run_start_time()

    # THEN: Times should be set
    assert metrics.run_start_time_dt is not None
    assert metrics.run_start_time is not None

    # WHEN: Setting end time for success
    metrics.set_run_end_time_success()
    assert metrics.run_end_time is not None

    # Reset for failure test
    metrics.run_end_time = None

    # WHEN: Setting end time for failure
    test_exception = ValueError("Test error")
    metrics.set_run_end_time_failure(test_exception)

    # THEN: Should set end time and add error
    assert metrics.run_end_time is not None
    assert len(metrics.errors) == 1
    assert "Run failed with exception: ValueError" in metrics.errors[0]["message"]


def test_pipeline_metrics_increment_methods(metrics):
    """Test all increment methods."""
    metrics.increment_new_pools_discovered(5)
    assert metrics.new_pools_discovered == 5

    metrics.increment_token_timeseries_added(10)
    assert metrics.token_timeseries_stored == 10

    metrics.increment_pool_timeseries_added(15)
    assert metrics.pool_timeseries_stored == 15

    metrics.increment_pools_processed_for_lifecycle(3)
    assert metrics.pools_processed_for_lifecycle == 3

    metrics.increment_pools_transitioned(2)
    assert metrics.pools_transitioned == 2


def test_pipeline_metrics_api_calls(metrics):
    """Test API call tracking."""
    metrics.increment_api_call("market")
    metrics.increment_api_call("market")
    metrics.increment_api_call("token")

    assert metrics.api_calls["market"] == 2
    assert metrics.api_calls["token"] == 1


def test_pipeline_metrics_circuit_breaker(metrics):
    """Test circuit breaker trip tracking."""
    metrics.increment_circuit_breaker_trip("429")
    metrics.increment_circuit_breaker_trip("429")
    metrics.increment_circuit_breaker_trip("500")

    assert metrics.circuit_breaker_trips["429"] == 2
    assert metrics.circuit_breaker_trips["500"] == 1


def test_pipeline_metrics_cache_hit_rate(metrics):
    """Test cache hit rate calculation."""
    # GIVEN: No hits or calls
    assert metrics.cache_hit_rate == 0.0

    # GIVEN: Some hits and calls
    metrics.token_cache_actual_hits = 75
    metrics.token_api_calls = 25

    # THEN: Rate should be hits / (hits + calls)
    assert metrics.cache_hit_rate == 0.75


def test_pipeline_metrics_add_error(metrics):
    """Test error addition."""
    # WHEN: Adding errors
    metrics.add_error("Test error 1")
    metrics.add_error("Test error 2", ValueError("Value issue"))

    # THEN: Errors should be recorded
    assert len(metrics.errors) == 2
    assert metrics.errors[0]["message"] == "Test error 1"
    assert metrics.errors[0]["type"] == "UnknownError"
    assert metrics.errors[1]["message"] == "Test error 2"
    assert metrics.errors[1]["type"] == "ValueError"


@pytest.mark.asyncio
async def test_pipeline_metrics_count_active_boosts(metrics, mock_pipeline_db):
    """Test counting active boost flags."""
    # WHEN: Counting active boosts
    await metrics.count_active_boosts(mock_pipeline_db)

    # THEN: Should count correctly
    assert metrics.pools_with_boost == 3


@pytest.mark.asyncio
async def test_pipeline_metrics_count_active_boosts_error(metrics):
    """Test handling of database error when counting boosts."""
    # GIVEN: A database that raises an error
    mock_db = MagicMock()
    mock_db.get_all_active_boosts = AsyncMock(side_effect=Exception("DB Error"))

    # WHEN: Counting active boosts (should not raise)
    with patch(
        "helios.monitoring.monitoring_utils.logging.getLogger"
    ) as mock_get_logger:
        mock_logger = MagicMock()
        mock_get_logger.return_value = mock_logger
        await metrics.count_active_boosts(mock_db)

        # THEN: Should log error
        mock_logger.error.assert_called_once()
        # Verify the error message contains expected text


def test_pipeline_metrics_get_status_success(metrics):
    """Test status determination for success."""
    # GIVEN: No errors
    assert metrics.get_status() == "SUCCESS"


def test_pipeline_metrics_get_status_failure(metrics):
    """Test status determination for failure."""
    # GIVEN: Regular error
    metrics.add_error("Something went wrong")
    assert metrics.get_status() == "FAILURE"


def test_pipeline_metrics_get_status_skipped_lock(metrics):
    """Test SKIPPED (Lock) status determination."""
    # GIVEN: Lock acquisition failure
    metrics.add_error("Failed to acquire pipeline lock: timeout")
    assert metrics.get_status() == "SKIPPED (Lock)"


def test_pipeline_metrics_get_status_interrupted(metrics):
    """Test INTERRUPTED status determination."""
    # GIVEN: Interrupted error
    metrics.add_error("Pipeline INTERRUPTED by signal")
    assert metrics.get_status() == "INTERRUPTED"


def test_pipeline_metrics_get_status_priority(metrics):
    """Test that status priorities are correct."""
    # GIVEN: Multiple error types (lock failure takes precedence)
    metrics.add_error("Failed to acquire pipeline lock")
    metrics.add_error("Some other error")
    assert metrics.get_status() == "SKIPPED (Lock)"

    # Reset
    metrics.errors = []

    # GIVEN: Interrupted takes precedence over regular failure
    metrics.add_error("INTERRUPTED")
    metrics.add_error("Regular failure")
    assert metrics.get_status() == "INTERRUPTED"


def test_pipeline_metrics_to_summary_string(metrics):
    """Test summary string generation."""
    # GIVEN: Metrics with data
    metrics.set_run_start_time()
    metrics.new_pools_discovered = 5
    metrics.tokens_metadata_processed = 100
    metrics.tokens_metadata_updated = 20
    metrics.tokens_metadata_skipped = 80
    metrics.token_timeseries_stored = 50
    metrics.pool_timeseries_stored = 30
    metrics.set_run_end_time_success()

    # WHEN: Getting summary string
    summary = metrics.to_summary_string()

    # THEN: Should contain key information
    assert "Duration:" in summary
    assert "New Pools: 5" in summary
    assert "Tokens Processed: 100" in summary
    assert "Updated: 20" in summary
    assert "Unchanged: 80" in summary


def test_pipeline_metrics_to_summary_string_with_errors(metrics):
    """Test summary string with errors."""
    # GIVEN: Metrics with errors
    metrics.set_run_start_time()
    metrics.add_error("Test error")
    metrics.set_run_end_time_failure()

    # WHEN: Getting summary string
    summary = metrics.to_summary_string()

    # THEN: Should include error count
    assert "Errors: 1" in summary


def test_pipeline_metrics_get_summary(metrics):
    """Test full summary generation."""
    # GIVEN: Comprehensive metrics
    metrics.set_run_start_time()
    metrics.new_pools_discovered = 10
    metrics.pools_with_boost = 3
    metrics.state_floor_overrides = 2
    metrics.api_credits_remaining = 50000
    metrics.projected_days_remaining = 5.5
    metrics.circuit_breaker_trips = {"429": 2, "500": 1}
    metrics.set_run_end_time_success()

    # WHEN: Getting full summary
    summary = metrics.get_summary()

    # THEN: Should contain all sections
    assert "Pipeline Run Summary (SUCCESS)" in summary
    assert "Start Time:" in summary
    assert "Duration:" in summary
    assert "New Pools Discovered: 10" in summary
    assert "Pools with Position Boost: 3" in summary
    assert "State Floor Overrides: 2" in summary
    assert "API Credits: 50,000 (~5.5 days)" in summary
    assert "Circuit Breaker Trips: 429:2, 500:1" in summary


@pytest.mark.asyncio
async def test_pipeline_metrics_get_summary_with_multiple_errors(metrics):
    """
    Test that get_summary correctly displays error count when >3 errors.
    This covers the uncovered line 345: '... and X more error(s).'

    Why important: Ensures operators see the full error count, critical for
    understanding system health when multiple failures occur.
    """
    # GIVEN: A metrics object with more than 3 errors
    metrics.set_run_start_time()

    # Add 5 different errors
    for i in range(5):
        metrics.add_error(
            f"Error {i + 1}: Test error message", ValueError(f"Test error {i + 1}")
        )

    metrics.set_run_end_time_failure()

    # WHEN: Getting the summary
    summary = metrics.get_summary()

    # THEN: Summary should show first 3 errors and count of remaining
    assert "Error Details (first 3):" in summary
    assert "Error 1:" in summary
    assert "Error 2:" in summary
    assert "Error 3:" in summary
    assert "... and 2 more error(s)." in summary
    assert "Error 4:" not in summary  # Should not show 4th error
    assert "Error 5:" not in summary  # Should not show 5th error
    assert "Errors Encountered: 5" in summary


def test_pipeline_metrics_get_token_dedup_ratio(metrics):
    """Test token deduplication ratio calculation."""
    # GIVEN: No tokens fetched
    assert metrics.get_token_dedup_ratio() == 0.0

    # GIVEN: Normal case
    metrics.unique_tokens_fetched = 10
    metrics.token_api_calls = 30
    assert metrics.get_token_dedup_ratio() == 3.0

    # GIVEN: Perfect dedup (all cached)
    metrics.unique_tokens_fetched = 10
    metrics.token_api_calls = 10
    assert metrics.get_token_dedup_ratio() == 1.0


def test_pipeline_metrics_get_token_dedup_ratio_infinity(metrics):
    """Test infinity case in dedup ratio."""
    # GIVEN: Zero unique tokens but API calls made (shouldn't happen but defensive)
    metrics.unique_tokens_fetched = 0
    metrics.token_api_calls = 10

    # THEN: Should return infinity
    assert metrics.get_token_dedup_ratio() == float("inf")


def test_pipeline_metrics_duplicate_failure_not_added(metrics):
    """Test that duplicate failure messages aren't added."""
    # GIVEN: Adding same failure twice
    test_error = ValueError("Test")
    metrics.set_run_end_time_failure(test_error)
    metrics.set_run_end_time_failure(test_error)

    # THEN: Should only have one error
    assert len(metrics.errors) == 1


# ============================================================================
# TESTS FOR send_telegram_notification
# ============================================================================


@pytest.mark.asyncio
async def test_send_telegram_notification_success(app_config):
    """Test successful Telegram notification."""
    # GIVEN: Valid config and working Bot
    with patch("helios.monitoring.monitoring_utils.Bot") as MockBot:
        mock_bot_instance = MagicMock()
        mock_bot_instance.send_message = AsyncMock()
        MockBot.return_value = mock_bot_instance
        MockBot.__module__ = "telegram"  # Not our dummy module

        # WHEN: Sending notification
        result = await send_telegram_notification("Test message", app_config)

        # THEN: Should succeed
        assert result is True
        mock_bot_instance.send_message.assert_called_once_with(
            chat_id="test_chat_id", text="Test message"
        )


@pytest.mark.asyncio
async def test_send_telegram_notification_missing_credentials(app_config):
    """Test notification with missing credentials."""
    # GIVEN: Missing bot token
    app_config.TELEGRAM_BOT_TOKEN = None

    # WHEN: Attempting to send
    result = await send_telegram_notification("Test", app_config)

    # THEN: Should return False
    assert result is False

    # GIVEN: Missing chat ID
    app_config.TELEGRAM_BOT_TOKEN = "token"
    app_config.TELEGRAM_CHAT_ID = None

    # WHEN: Attempting to send
    result = await send_telegram_notification("Test", app_config)

    # THEN: Should return False
    assert result is False


@pytest.mark.asyncio
async def test_send_telegram_notification_telegram_error(app_config):
    """Test handling of Telegram API errors."""
    # GIVEN: Bot that raises TelegramError
    with patch("helios.monitoring.monitoring_utils.Bot") as MockBot:
        from helios.monitoring.monitoring_utils import TelegramError

        mock_bot_instance = MagicMock()
        mock_bot_instance.send_message = AsyncMock(
            side_effect=TelegramError("API Error")
        )
        MockBot.return_value = mock_bot_instance
        MockBot.__module__ = "telegram"

        # WHEN: Sending notification
        result = await send_telegram_notification("Test", app_config)

        # THEN: Should handle error gracefully
        assert result is False


@pytest.mark.asyncio
async def test_send_telegram_notification_unexpected_error(app_config):
    """Test handling of unexpected errors."""
    # GIVEN: Bot that raises unexpected error
    with patch("helios.monitoring.monitoring_utils.Bot") as MockBot:
        mock_bot_instance = MagicMock()
        mock_bot_instance.send_message = AsyncMock(
            side_effect=RuntimeError("Unexpected")
        )
        MockBot.return_value = mock_bot_instance
        MockBot.__module__ = "telegram"

        # WHEN: Sending notification
        result = await send_telegram_notification("Test", app_config)

        # THEN: Should handle error gracefully
        assert result is False


@pytest.mark.asyncio
async def test_send_telegram_notification_library_not_loaded(app_config):
    """
    Test send_telegram_notification when Bot library is improperly loaded.
    This covers lines 414-415 which handle the dummy Bot class detection.

    Why important: Prevents silent failures when telegram library is missing,
    ensuring operators are aware of notification system failures.
    """
    # GIVEN: Bot class exists but is the dummy implementation
    with patch("helios.monitoring.monitoring_utils.Bot") as MockBot:
        # Set module to indicate it's our dummy class
        MockBot.__module__ = "helios.monitoring.monitoring_utils"

        with patch(
            "helios.monitoring.monitoring_utils.actual_logging_module.getLogger"
        ) as mock_get_logger:
            mock_logger = MagicMock()
            mock_get_logger.return_value = mock_logger

            # WHEN: Attempting to send a notification
            result = await send_telegram_notification("Test message", app_config)

            # THEN: Should log error and return False
            assert result is False
            mock_logger.error.assert_called_with(
                "Telegram Bot library (python-telegram-bot) not properly loaded or is a dummy. "
                "Cannot send notification."
            )


@pytest.mark.asyncio
async def test_send_telegram_notification_bot_not_in_globals(app_config):
    """Test when Bot is not in globals at all."""
    # GIVEN: Bot not in globals
    with patch("helios.monitoring.monitoring_utils.globals") as mock_globals:
        mock_globals.return_value = {}  # No 'Bot' key

        with patch(
            "helios.monitoring.monitoring_utils.actual_logging_module.getLogger"
        ) as mock_get_logger:
            mock_logger = MagicMock()
            mock_get_logger.return_value = mock_logger

            # WHEN: Attempting to send
            result = await send_telegram_notification("Test", app_config)

            # THEN: Should handle gracefully
            assert result is False


# ============================================================================
# TESTS FOR MODULE-LEVEL IMPORTS AND DUMMY CLASSES
# ============================================================================


def test_import_without_telegram_library():
    """Test that module imports even without telegram library."""
    # This test verifies the module can be imported without telegram
    # The actual test is that this file runs at all
    import helios.monitoring.monitoring_utils

    assert helios.monitoring.monitoring_utils is not None


def test_dummy_bot_class():
    """Test the dummy Bot class behavior."""
    # Force use of dummy Bot
    import sys

    telegram_module = sys.modules.get("telegram")

    try:
        # Temporarily remove telegram if it exists
        if telegram_module:
            del sys.modules["telegram"]

        # Re-import to get dummy
        import importlib
        import helios.monitoring.monitoring_utils as utils

        importlib.reload(utils)

        # Test dummy Bot
        if (
            hasattr(utils, "Bot")
            and utils.Bot.__module__ == "helios.monitoring.monitoring_utils"
        ):
            bot = utils.Bot("token")
            with pytest.raises(NotImplementedError):
                asyncio.run(bot.send_message("chat", "text"))

    finally:
        # Restore telegram module if it was there
        if telegram_module:
            sys.modules["telegram"] = telegram_module


# Ensure any ad-hoc telegram stubbing doesn't leak into other modules
@pytest.fixture(scope="module", autouse=True)
def _restore_telegram_module_after_module():
    initial = sys.modules.get("telegram")
    try:
        yield
    finally:
        current = sys.modules.get("telegram")
        if initial is None and current is not None:
            # We introduced a stub; remove it
            sys.modules.pop("telegram", None)
        elif initial is not None:
            # Restore original if changed/removed
            sys.modules["telegram"] = initial


# ============================================================================
# EDGE CASE AND BOUNDARY TESTS
# ============================================================================


def test_metrics_negative_values(metrics):
    """Test handling of negative values (shouldn't happen but defensive)."""
    # Force negative values to test defensive code
    metrics.token_cache_actual_hits = -5
    metrics.token_api_calls = 10

    # Should handle gracefully
    rate = metrics.cache_hit_rate
    assert isinstance(rate, float)


def test_metrics_very_large_values(metrics):
    """Test handling of very large values."""
    import sys

    # Test with max int values
    metrics.new_pools_discovered = sys.maxsize
    metrics.increment_new_pools_discovered(1)

    # Should handle overflow (Python 3 handles this automatically)
    assert metrics.new_pools_discovered == sys.maxsize + 1


def test_metrics_pools_collected_by_status(metrics):
    """Test pool collection status tracking."""
    # Test the status-specific tracking
    metrics.pools_collected_by_status["ACTIVE"] = 10
    metrics.pools_collected_by_status["EARLY_COOLDOWN"] = 5
    metrics.pools_collected_by_status["LATE_COOLDOWN"] = 2

    assert metrics.pools_collected_by_status["ACTIVE"] == 10
    assert metrics.pools_collected_by_status["EARLY_COOLDOWN"] == 5
    assert metrics.pools_collected_by_status["LATE_COOLDOWN"] == 2


def test_metrics_pools_skipped_tracking(metrics):
    """Test tracking of skipped pools."""
    metrics.pools_skipped_due_to_interval["EARLY_COOLDOWN"] = 3
    metrics.pools_skipped_due_to_interval["LATE_COOLDOWN"] = 7

    assert metrics.pools_skipped_due_to_interval["EARLY_COOLDOWN"] == 3
    assert metrics.pools_skipped_due_to_interval["LATE_COOLDOWN"] == 7


def test_setup_logging_various_log_levels(reset_logging_state):
    """Test setup with various log levels."""
    for level in ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]:
        config = MagicMock()
        config.LOG_LEVEL = level
        config.LOG_FILE_PATH = None

        setup_logging(config)

        root_logger = logging.getLogger()
        expected_level = getattr(logging, level)
        assert root_logger.level == expected_level


def test_metrics_exclusion_tracking(metrics):
    """Test pool exclusion tracking."""
    metrics.pools_excluded_as_established = 5
    metrics.pools_exclusion_skipped = 3

    summary = metrics.get_summary()
    assert "Pools Excluded (Established): 5" in summary
    assert "Exclusion Attempts Skipped: 3" in summary


def test_metrics_all_fields_in_summary(metrics):
    """Ensure all metric fields appear in summary."""
    # Set all possible fields
    metrics.set_run_start_time()
    metrics.new_pools_discovered = 1
    metrics.token_timeseries_stored = 2
    metrics.pool_timeseries_stored = 3
    metrics.pools_processed_for_lifecycle = 4
    metrics.pools_transitioned = 5
    metrics.pools_excluded_as_established = 6
    metrics.pools_exclusion_skipped = 7
    metrics.pools_with_boost = 8
    metrics.state_floor_overrides = 9
    metrics.token_cache_actual_hits = 10
    metrics.token_api_calls = 11
    metrics.tokens_with_invalid_metadata = 12
    metrics.duplicate_token_fetch_attempts = 13
    metrics.pools_enrichment_updated = 14
    metrics.tokens_metadata_processed = 15
    metrics.tokens_metadata_updated = 16
    metrics.tokens_metadata_skipped = 17
    metrics.set_run_end_time_success()

    summary = metrics.get_summary()

    # Verify all fields appear
    assert "New Pools Discovered: 1" in summary
    assert "Token Timeseries Added: 2" in summary
    assert "Pool Timeseries Added: 3" in summary
    assert "Pools Processed (Lifecycle): 4" in summary
    assert "Pools Transitioned: 5" in summary
    assert "Pools Excluded (Established): 6" in summary
    assert "Exclusion Attempts Skipped: 7" in summary
    assert "Pools with Position Boost: 8" in summary
    assert "State Floor Overrides: 9" in summary
    assert "Token Cache Actual Hits: 10" in summary
    assert "Tokens with Invalid Metadata: 12" in summary
    assert "Duplicate Token Fetch Attempts: 13" in summary
    assert "Pools Enrichment Updated: 14" in summary


# ============================================================================
# PERFORMANCE AND STRESS TESTS
# ============================================================================


def test_metrics_large_error_list(metrics):
    """Test handling of large error lists."""
    # Add 1000 errors
    for i in range(1000):
        metrics.add_error(f"Error {i}")

    # Should handle summary without issues
    summary = metrics.get_summary()
    assert "Errors Encountered: 1000" in summary
    assert "... and 997 more error(s)" in summary


def test_metrics_rapid_increments(metrics):
    """Test rapid increment operations."""
    # Simulate high-frequency updates
    for _ in range(10000):
        metrics.increment_new_pools_discovered()
        metrics.increment_token_timeseries_added()
        metrics.increment_pool_timeseries_added()

    assert metrics.new_pools_discovered == 10000
    assert metrics.token_timeseries_stored == 10000
    assert metrics.pool_timeseries_stored == 10000


# ============================================================================
# REGRESSION TESTS
# ============================================================================


def test_regression_empty_error_dict(metrics):
    """Regression test for handling dict-type errors."""
    # Some error tracking systems might pass dicts
    metrics.errors.append({"message": "", "type": "EmptyError"})

    # Should handle in get_status
    status = metrics.get_status()
    assert status == "FAILURE"


def test_regression_none_in_error_list(metrics):
    """Regression test for None in error list."""
    metrics.errors.append(None)

    # Should handle gracefully
    status = metrics.get_status()
    summary = metrics.get_summary()

    assert status is not None
    assert summary is not None
