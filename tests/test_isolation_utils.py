# tests/test_isolation_utils.py
"""
Utility functions to ensure test isolation in large test suites.

This addresses import conflicts and module caching issues that cause
tests to fail when run together but pass in isolation.
"""

import sys
import asyncio
from collections.abc import Iterable
from typing import Any
from typing import List, Set


def clear_module_cache(modules: List[str]) -> None:
    """Clear specified modules from sys.modules to prevent caching conflicts.

    Args:
        modules: List of module names to clear from cache
    """
    for mod in modules:
        if mod in sys.modules:
            try:
                # Clear the module from cache to ensure fresh import
                del sys.modules[mod]
            except (KeyError, AttributeError):
                # Module was already cleared or had issues
                pass


def clear_trading_modules() -> None:
    """Clear common trading-related modules that can cause conflicts."""
    trading_modules = [
        "helios.trading.executor",
        "helios.trading.logger",
        "helios.trading.bankroll",
        "helios.trading.price_oracle",
        "helios.trading.metrics",
        "helios.trading.engine",
        "helios.trading.registry",
        "helios.trading.worker",
        "helios.trading.main",
    ]

    security_modules = [
        "helios.security.token_safety_checker",
        "helios.security.mint_info_provider",
    ]
    clear_module_cache(trading_modules)
    clear_module_cache(security_modules)


def clear_database_modules() -> None:
    """Clear database-related modules that can cause conflicts."""
    db_modules = [
        "helios.database.core",
        "helios.database.trading",
        "helios.database.prediction",
        "helios.database.pipeline",
    ]
    clear_module_cache(db_modules)


def clear_all_helios_modules() -> None:
    """Clear all helios modules for maximum isolation."""
    # Get all modules that start with 'helios.'
    helios_modules = [mod for mod in sys.modules.keys() if mod.startswith("helios.")]
    clear_module_cache(helios_modules)


def ensure_trading_module_integrity() -> None:
    """Ensure trading modules are properly loaded with all expected attributes."""
    import importlib

    # Define expected attributes for key modules
    module_expectations = {
        "helios.trading.executor": [
            "TradeExecutor",
            "TokenDecimalsCache",
            "TradeReceipt",
            "ExecutorError",
        ],
        "helios.trading.logger": ["ExecutedTradesLogger"],
        "helios.trading.metrics": ["TradingMetricsManager"],
    }

    for module_name, expected_attrs in module_expectations.items():
        if module_name in sys.modules:
            module = sys.modules[module_name]
            # Check if module is missing expected attributes
            if module and not all(hasattr(module, attr) for attr in expected_attrs):
                # Clear corrupted module
                del sys.modules[module_name]
                # Force reimport
                try:
                    importlib.import_module(module_name)
                except ImportError:
                    # Module might not be available in all test contexts
                    pass


def snapshot_asyncio_tasks() -> set[asyncio.Task[Any]]:
    """Snapshot current asyncio tasks for later leak cleanup.

    Returns an empty set if called without a running event loop.
    """
    try:
        return set(asyncio.all_tasks())
    except RuntimeError:
        return set()


async def cancel_leaked_tasks(
    snapshot: Set[asyncio.Task[Any]],
    logger: Any = None,
) -> int:
    """Cancel any tasks created after the snapshot (excluding current task).

    Returns:
        int: Count of leaked tasks observed (cancel attempted; awaited best-effort).
    """
    current = asyncio.current_task()
    try:
        new_tasks: set[asyncio.Task[Any]] = set(asyncio.all_tasks()) - set(snapshot)
    except RuntimeError:
        return 0
    if current is not None:
        new_tasks.discard(current)

    if not new_tasks:
        return 0

    for task in new_tasks:
        if not task.done():
            task.cancel()

    await asyncio.gather(*new_tasks, return_exceptions=True)

    if logger is not None:
        try:
            logger.debug(f"Cancelled {len(new_tasks)} leaked task(s)")
        except Exception:
            pass

    return len(new_tasks)


async def cancel_tasks(tasks: Iterable[asyncio.Task[Any]]) -> None:
    """Cancel and await a set of tasks (best-effort, non-raising)."""
    tasks_set: set[asyncio.Task[Any]] = {t for t in tasks if not t.done()}
    for task in tasks_set:
        task.cancel()
    if tasks_set:
        await asyncio.gather(*tasks_set, return_exceptions=True)


async def cancel_tasks_created_after(snapshot: set[asyncio.Task[Any]]) -> None:
    """Cancel tasks created after a snapshot in the current running loop."""
    current = asyncio.current_task()
    after = snapshot_asyncio_tasks()
    leaked = after - snapshot
    if current is not None:
        leaked.discard(current)
    await cancel_tasks(leaked)
