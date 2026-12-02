# helios/trading/common/safety.py
"""Safety controls for trading operations."""

import logging
import json

from helios.database.core import DbCore


def _log_best_effort(
    logger_obj: logging.Logger,
    method_name: str,
    message: str,
    *args: object,
    exc_info: object | None = None,
) -> None:
    """Emit a log message without letting logger failures alter pause decisions."""

    try:
        method = getattr(logger_obj, method_name)
        if exc_info is None:
            method(message, *args)
        else:
            method(message, *args, exc_info=exc_info)
    except Exception:
        pass


class SafetyGatekeeper:
    """Reads the global trading pause; read and parse errors count as paused.

    The pause is the ``trading:paused`` key in ``pipeline_state``. Only an
    operator writes it; no Helios component sets it. Its value is a JSON object
    such as ``{"paused": true, "reason": "..."}``.

    Outcomes of ``is_trading_paused``:
    - Database query error → PAUSED
    - Value that is not valid JSON or not a JSON object → PAUSED
    - ``"force_clear": true`` → unpaused (operator override)
    - ``"paused": true`` → PAUSED
    - Missing key, null value, or object without ``paused`` → unpaused (default)
    """

    def __init__(self, db_core: DbCore):
        self.db_core = db_core
        self.logger = logging.getLogger(self.__class__.__name__)

    async def is_trading_paused(self) -> bool:
        """Check if the global trading pause is active.

        Returns True (paused) on a database error or an unparseable value.
        A missing key or null value means unpaused, because nothing writes
        the key until an operator does.

        Returns:
            bool: True if paused or the state cannot be read, False otherwise

        Note:
            This only affects NEW ENTRIES. Exits/monitoring continue regardless.
        """
        try:
            row = await self.db_core._execute_query_async(
                "SELECT value FROM pipeline_state WHERE key = %s",
                ("trading:paused",),
                fetch="one",
            )
        except Exception as e:
            _log_best_effort(
                self.logger,
                "error",
                "Pause-check query failed: %s",
                e,
                exc_info=True,
            )
            return True  # FAIL-CLOSED

        if not row or row.get("value") is None:
            return False  # Default state if key is missing/null

        try:
            payload = row["value"]
            if isinstance(payload, str):
                payload = json.loads(payload)

            if bool(payload.get("force_clear", False)):
                _log_best_effort(
                    self.logger,
                    "info",
                    "Trading pause force-cleared by operator",
                )
                return False

            return bool(payload.get("paused", False))

        except Exception as e:
            _log_best_effort(
                self.logger,
                "error",
                "Pause state parse error: %s",
                e,
                exc_info=True,
            )
            return True  # FAIL-CLOSED
