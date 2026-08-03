# helios/trading/__init__.py
"""Trading service for executing profitable trades based on ML predictions."""

# The executor module has been refactored from a single-file god object
# (executor_legacy.py) into a clean, modular package (executor/).
#
# All imports of the form `from helios.trading.executor import ...` now
# resolve to the new package at helios/trading/executor/__init__.py.
#
# The legacy executor is preserved at helios.trading.executor_legacy for
# reference during the transition period.
