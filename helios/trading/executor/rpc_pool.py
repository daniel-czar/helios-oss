# helios/trading/executor/rpc_pool.py
"""RPC client pool for resilient Solana RPC access.

Includes public methods for client access and switching to support
clean encapsulation in dependent components.
"""

import asyncio
from dataclasses import dataclass
import logging
import threading
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, List, Optional, TypeVar
from urllib.parse import urlparse

if TYPE_CHECKING:
    from helios.config import AppConfig
    from solana.rpc.async_api import AsyncClient

_T = TypeVar("_T")


@dataclass(frozen=True)
class RpcReadFailure:
    """Structured summary of one failed RPC read attempt."""

    endpoint_label: str
    error_type: str


class RpcReadUnavailableError(RuntimeError):
    """Raised when a trading RPC read fails across the configured pool."""

    def __init__(
        self,
        message: str,
        *,
        failures: tuple[RpcReadFailure, ...] = (),
    ) -> None:
        super().__init__(message)
        self.failures = failures


class RpcClientPool:
    """Pool of RPC clients with automatic cycling on failure."""

    def __init__(self, config: "AppConfig") -> None:
        from solana.rpc.async_api import AsyncClient

        self._endpoints: List[str] = config.SOLANA_RPC_ENDPOINTS
        self._clients: List[AsyncClient] = [
            AsyncClient(endpoint) for endpoint in self._endpoints
        ]
        self._current_index: int = 0
        self._override: Optional[Any] = None
        self._lock = threading.Lock()
        self._logger = logging.getLogger(self.__class__.__name__)
        self._read_max_rounds = max(
            1, int(getattr(config, "TRADING_RPC_READ_MAX_ROUNDS", 3))
        )
        self._read_retry_delay_seconds = max(
            0.0,
            float(getattr(config, "TRADING_RPC_READ_RETRY_DELAY_SECONDS", 3.0)),
        )

    def _log_best_effort(
        self,
        log_method: Callable[..., object],
        message: str,
        *args: object,
        **kwargs: object,
    ) -> None:
        """Emit a log message without letting logger failures alter behavior."""
        try:
            log_method(message, *args, **kwargs)
        except Exception:
            pass

    @property
    def current(self) -> "AsyncClient":
        """Get the current RPC client."""
        return self._override or self._clients[self._current_index]

    @property
    def current_endpoint(self) -> str:
        """Get the current RPC endpoint URL."""
        return self._endpoints[self._current_index]

    @property
    def current_endpoint_label(self) -> str:
        """Get the current RPC endpoint label safe for logs."""
        return self._endpoint_label(self.current_endpoint)

    def set_override(self, client: Any) -> None:
        """Set a client override for testing."""
        self._override = client

    def clear_override(self) -> None:
        """Clear any client override."""
        self._override = None

    def cycle(self) -> None:
        """Cycle to the next RPC endpoint."""
        with self._lock:
            old_index = self._current_index
            self._current_index = (self._current_index + 1) % len(self._clients)
            self._log_best_effort(
                self._logger.warning,
                "RPC endpoint %s failed. Cycling to %s.",
                self._endpoint_label(self._endpoints[old_index]),
                self._endpoint_label(self._endpoints[self._current_index]),
            )

    @staticmethod
    def _endpoint_label(endpoint: str) -> str:
        """Return a secret-safe endpoint label for logs."""
        parsed = urlparse(endpoint)
        return parsed.hostname or endpoint

    # --- Public methods for encapsulation (Fix #2) ---

    def get_client_at_index(self, index: int) -> "AsyncClient":
        """Get client at a specific index (for probing).

        Args:
            index: Index of the client to retrieve.

        Returns:
            The AsyncClient at the specified index.
        """
        return self._clients[index]

    def get_endpoint_at_index(self, index: int) -> str:
        """Get endpoint URL at a specific index.

        Args:
            index: Index of the endpoint to retrieve.

        Returns:
            The endpoint URL at the specified index.
        """
        return self._endpoints[index]

    def switch_to_index(self, index: int) -> None:
        """Force switch the active client to a specific index.

        Thread-safe operation.

        Args:
            index: Index to switch to.
        """
        with self._lock:
            if 0 <= index < len(self._clients):
                self._current_index = index

    def _rpc_attempt_order(self, start_index: int | None = None) -> list[int]:
        """Return the preferred endpoint sweep order for failover reads."""
        if not self._clients:
            return []

        resolved_start_index = (
            self._current_index if start_index is None else start_index
        )
        if not 0 <= resolved_start_index < len(self._clients):
            resolved_start_index = 0
        return list(range(resolved_start_index, len(self._clients))) + list(
            range(0, resolved_start_index)
        )

    async def read_with_failover(
        self,
        reader: Callable[["AsyncClient"], Awaitable[_T]],
        *,
        operation_name: str,
        max_rounds: int | None = None,
        retry_delay_seconds: float | None = None,
    ) -> _T:
        """Execute a trading RPC read across the configured endpoint pool."""
        total_clients = len(self._clients)
        if total_clients == 0:
            raise RpcReadUnavailableError(
                f"{operation_name} unavailable: no RPC clients configured"
            )

        resolved_max_rounds = max_rounds or self._read_max_rounds
        resolved_retry_delay_seconds = (
            self._read_retry_delay_seconds
            if retry_delay_seconds is None
            else max(0.0, float(retry_delay_seconds))
        )
        failures: list[RpcReadFailure] = []
        last_error: Exception | None = None

        for round_index in range(max(1, int(resolved_max_rounds))):
            for client_index in self._rpc_attempt_order():
                client = self._clients[client_index]
                endpoint_label = self._endpoint_label(self._endpoints[client_index])
                try:
                    result = await reader(client)
                except Exception as exc:
                    last_error = exc
                    failures.append(
                        RpcReadFailure(
                            endpoint_label=endpoint_label,
                            error_type=exc.__class__.__name__,
                        )
                    )
                    self._log_best_effort(
                        self._logger.warning,
                        "%s failed via %s: %s",
                        operation_name,
                        endpoint_label,
                        exc.__class__.__name__,
                    )
                    continue

                prior_index = self._current_index
                self.switch_to_index(client_index)
                if client_index != prior_index:
                    self._log_best_effort(
                        self._logger.warning,
                        "%s switched RPC endpoint to %s after earlier failures",
                        operation_name,
                        endpoint_label,
                    )
                return result

            if (
                round_index + 1 < max(1, int(resolved_max_rounds))
                and resolved_retry_delay_seconds > 0
            ):
                self._log_best_effort(
                    self._logger.warning,
                    "%s failed across all configured RPC endpoints; retrying in %.1fs (round %s/%s)",
                    operation_name,
                    resolved_retry_delay_seconds,
                    round_index + 2,
                    max(1, int(resolved_max_rounds)),
                )
                await asyncio.sleep(resolved_retry_delay_seconds)

        failure_summary = (
            ", ".join(
                f"{failure.endpoint_label}={failure.error_type}" for failure in failures
            )
            if failures
            else "no RPC attempts recorded"
        )
        raise RpcReadUnavailableError(
            f"{operation_name} unavailable after RPC failover: {failure_summary}",
            failures=tuple(failures),
        ) from last_error

    async def close_all(self) -> None:
        """Close all RPC client connections."""
        for client in self._clients:
            await client.close()

    def __len__(self) -> int:
        return len(self._clients)
