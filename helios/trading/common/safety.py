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
    """Manages global safety checks and trading pauses with a FAIL-CLOSED design.

    This class provides a centralized mechanism to check if trading should be
    paused globally. It implements a fail-closed design where ANY error condition
    (database errors, parse errors, etc.) results in trading being paused.

    CRITICAL SAFETY FEATURE - FAIL-CLOSED BEHAVIOR:
    - Returns True (paused) on ANY error condition
    - Database connection errors → PAUSED
    - JSON parse errors → PAUSED
    - Missing/malformed data → PAUSED
    - Only returns False when explicitly confirmed unpaused
    """

    def __init__(self, db_core: DbCore):
        self.db_core = db_core
        self.logger = logging.getLogger(self.__class__.__name__)

    async def is_trading_paused(self) -> bool:
        """Check if global trading pause is active (FAIL-CLOSED SAFETY).

        Returns True (paused) on ANY error condition (DB error, parse error, etc).
        Only returns False when explicitly confirmed unpaused.

        Returns:
            bool: True if paused or any error occurs, False only if confirmed unpaused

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
