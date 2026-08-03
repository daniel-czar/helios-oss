# helios/trading/common/execution_handler.py
"""Centralized trade execution with slippage retry logic."""

import logging
from decimal import Decimal
from typing import Callable, Awaitable, Any, Optional

from helios.config import AppConfig
from helios.constants import (
    MAX_EXIT_SLIPPAGE_BPS,
    MAX_SLIPPAGE_BPS,
)
from helios.trading.executor import (
    JupiterExecutor,
    SlippageOnchainError,
    PermanentProgramError,
)

logger = logging.getLogger(__name__)


def _log_best_effort(
    log_call: Callable[..., object], message: str, *args: object, **kwargs: object
) -> None:
    try:
        log_call(message, *args, **kwargs)
    except Exception:
        pass


class TradeExecutionHandler:
    """Handles the execution of trades, implementing configurable slippage retry logic.

    This class centralizes the slippage retry logic that was previously duplicated
    in both the TradingWorker (for BUYs) and PriceMonitorTask (for SELLs).
    """

    def __init__(self, config: AppConfig, executor: JupiterExecutor):
        self.config = config
        self.executor = executor
        # Runtime slippage ladder must honor AppConfig so checked-in deploy settings
        # actually control production behavior.
        self.retry_enabled = bool(getattr(config, "SLIPPAGE_RETRY_ENABLED", False))
        self.max_attempts = (
            int(getattr(config, "SLIPPAGE_RETRY_MAX_ATTEMPTS", 0))
            if self.retry_enabled
            else 0
        )
        self.step_bps = int(getattr(config, "SLIPPAGE_RETRY_STEP_BPS", 50) or 50)
        self.default_buy_base_bps = int(
            getattr(config, "SLIPPAGE_RETRY_BASE_BPS", MAX_SLIPPAGE_BPS)
            or MAX_SLIPPAGE_BPS
        )
        self.default_ceiling_bps = int(
            getattr(config, "SLIPPAGE_RETRY_CEILING_BPS", 300) or 300
        )

    def _uses_direct_swap_provider(self) -> bool:
        return (
            str(getattr(self.config, "SWAP_PROVIDER", "")).strip().lower() == "direct"
        )

    def _uses_direct_sol_exits(self) -> bool:
        return bool(getattr(self.config, "SOL_QUOTED_TRADING_USE_DIRECT_EXITS", False))

    def _get_direct_buy_base_bps(self) -> int:
        configured_bps = getattr(self.config, "DIRECT_SWAP_BUY_SLIPPAGE_BPS", None)
        if configured_bps is None:
            return self.default_buy_base_bps
        return int(configured_bps)

    def _get_entry_buy_base_bps(self) -> int:
        if self._uses_direct_swap_provider():
            return self._get_direct_buy_base_bps()
        return self.default_buy_base_bps

    def _get_direct_sell_base_bps(self) -> int:
        configured_bps = getattr(self.config, "DIRECT_SWAP_SELL_SLIPPAGE_BPS", None)
        if configured_bps is None:
            return MAX_EXIT_SLIPPAGE_BPS
        return int(configured_bps)

    def _get_exit_sell_base_bps(self) -> int:
        if self._uses_direct_swap_provider():
            return self._get_direct_sell_base_bps()
        return MAX_EXIT_SLIPPAGE_BPS

    def _get_direct_sell_ceiling_bps(self, base_bps: int) -> int:
        configured_bps = getattr(
            self.config, "DIRECT_SWAP_SELL_SLIPPAGE_CEILING_BPS", None
        )
        if configured_bps is None:
            return max(self.default_ceiling_bps, base_bps)
        return max(int(configured_bps), base_bps)

    def _get_exit_sell_ceiling_bps(self, base_bps: int) -> int:
        if self._uses_direct_swap_provider():
            return self._get_direct_sell_ceiling_bps(base_bps)
        return max(self.default_ceiling_bps, base_bps)

    def _get_direct_sell_max_attempts(self) -> int:
        configured_attempts = getattr(
            self.config, "DIRECT_SWAP_SELL_SLIPPAGE_RETRY_MAX_ATTEMPTS", None
        )
        if configured_attempts is None:
            return self.max_attempts
        return int(configured_attempts)

    def _get_exit_sell_max_attempts(self) -> int:
        if self._uses_direct_swap_provider():
            return self._get_direct_sell_max_attempts()
        return self.max_attempts

    async def execute_buy(
        self,
        input_mint: str,
        output_mint: str,
        qty_usd: Decimal,
        context_id: str,
        pool_address: Optional[str] = None,
        program_id: Optional[str] = None,
        tx_sig_hook: Callable[[str], Awaitable[None]] | None = None,
    ) -> Any:
        """Execute a buy trade with slippage retries.

        Args:
            input_mint: The stable settlement mint to spend.
            output_mint: The token mint address to buy
            qty_usd: The amount in USD to spend
            context_id: Identifier for logging (typically pool_address)
            pool_address: Pool address for direct swap execution
            program_id: AMM program ID for direct swap execution

        Returns:
            TradeReceipt from the executor

        Raises:
            SlippageOnchainError: If slippage retries exhausted
            PermanentProgramError: If a permanent on-chain error occurs
        """
        base_bps = self._get_entry_buy_base_bps()
        ceiling_bps = max(self.default_ceiling_bps, base_bps)

        # Define the execution function lambda (accepts bps and attempt for Jito tip escalation)
        async def execution_func(bps: int, attempt: int) -> Any:
            return await self.executor.buy(
                input_mint=input_mint,
                output_mint=output_mint,
                qty_usd=qty_usd,
                slippage_bps=bps,
                attempt=attempt,
                pool_address=pool_address,
                program_id=program_id,
                tx_sig_hook=tx_sig_hook,
            )

        return await self._execute_with_retries(
            execution_func, base_bps, ceiling_bps, context_id, "BUY"
        )

    async def execute_sol_buy(
        self,
        *,
        pool_address: str,
        program_id: str,
        output_mint: str,
        sol_lamports: int,
        sol_price_usd: Decimal,
        fx_estimated: bool,
        context_id: str,
        tx_sig_hook: Callable[[str], Awaitable[None]] | None = None,
    ) -> Any:
        """Execute a SOL-based buy trade with slippage retries.

        This path is used for SOL-quoted pools and always routes via the
        executor's direct-swap integration (WSOL → token).

        Args:
            pool_address: Pool address for the swap.
            program_id: AMM program ID backing the pool.
            output_mint: Token mint address to buy.
            sol_lamports: Amount of SOL (lamports) to spend.
            context_id: Identifier for logging (typically pool_address).

        Returns:
            TradeReceipt from the executor.
        """
        base_bps = self._get_direct_buy_base_bps()
        ceiling_bps = max(self.default_ceiling_bps, base_bps)

        async def execution_func(bps: int, attempt: int) -> Any:
            return await self.executor.buy_with_sol(
                output_mint=output_mint,
                sol_lamports=sol_lamports,
                sol_price_usd=sol_price_usd,
                fx_estimated=fx_estimated,
                pool_address=pool_address,
                program_id=program_id,
                slippage_bps=bps,
                attempt=attempt,
                tx_sig_hook=tx_sig_hook,
            )

        return await self._execute_with_retries(
            execution_func, base_bps, ceiling_bps, context_id, "BUY_SOL"
        )

    async def execute_sell(
        self,
        input_mint: str,
        output_mint: str,
        qty_lamports: int,
        context_id: str,
        pool_address: Optional[str] = None,
        program_id: Optional[str] = None,
    ) -> Any:
        """Execute a sell trade with slippage retries.

        Args:
            input_mint: The token mint address to sell
            output_mint: The settlement mint to receive.
            qty_lamports: The amount in base units (lamports) to sell
            context_id: Identifier for logging (typically position ID)
            pool_address: Pool address for direct swap execution
            program_id: AMM program ID for direct swap execution

        Returns:
            TradeReceipt from the executor

        Raises:
            SlippageOnchainError: If slippage retries exhausted
            PermanentProgramError: If a permanent on-chain error occurs
        """
        # Determine starting BPS for SELLs
        base_bps = self._get_exit_sell_base_bps()
        ceiling_bps = self._get_exit_sell_ceiling_bps(base_bps)
        max_attempts = self._get_exit_sell_max_attempts()

        # Define the execution function lambda (accepts bps and attempt for Jito tip escalation)
        async def execution_func(bps: int, attempt: int) -> Any:
            return await self.executor.sell(
                input_mint=input_mint,
                output_mint=output_mint,
                qty_token=qty_lamports,
                slippage_bps=bps,
                attempt=attempt,
                pool_address=pool_address,
                program_id=program_id,
            )

        return await self._execute_with_retries(
            execution_func,
            base_bps,
            ceiling_bps,
            context_id,
            "SELL",
            max_attempts=max_attempts,
        )

    async def execute_maintenance_buy(
        self,
        *,
        input_mint: str,
        output_mint: str,
        qty_usd: Decimal,
        context_id: str,
        tx_sig_hook: Callable[[str], Awaitable[None]] | None = None,
    ) -> Any:
        """Execute an off-hot-path USD-sized maintenance swap via the aggregator."""
        base_bps = self.default_buy_base_bps
        ceiling_bps = max(self.default_ceiling_bps, base_bps)

        async def execution_func(bps: int, attempt: int) -> Any:
            return await self.executor.swap_usd(
                input_mint=input_mint,
                output_mint=output_mint,
                qty_usd=qty_usd,
                slippage_bps=bps,
                attempt=attempt,
                tx_sig_hook=tx_sig_hook,
            )

        return await self._execute_with_retries(
            execution_func,
            base_bps,
            ceiling_bps,
            context_id,
            "MAINTENANCE_BUY",
        )

    async def execute_maintenance_sell(
        self,
        *,
        input_mint: str,
        output_mint: str,
        qty_lamports: int,
        context_id: str,
        tx_sig_hook: Callable[[str], Awaitable[None]] | None = None,
    ) -> Any:
        """Execute an off-hot-path lamport-sized maintenance swap via the aggregator."""
        base_bps = MAX_EXIT_SLIPPAGE_BPS
        ceiling_bps = max(self.default_ceiling_bps, base_bps)

        async def execution_func(bps: int, attempt: int) -> Any:
            return await self.executor.swap_lamports(
                input_mint=input_mint,
                output_mint=output_mint,
                qty_lamports=qty_lamports,
                slippage_bps=bps,
                attempt=attempt,
                tx_sig_hook=tx_sig_hook,
            )

        return await self._execute_with_retries(
            execution_func,
            base_bps,
            ceiling_bps,
            context_id,
            "MAINTENANCE_SELL",
        )

    async def execute_sol_sell(
        self,
        input_mint: str,
        qty_lamports: int,
        context_id: str,
        pool_address: str | None = None,
        program_id: str | None = None,
        sol_price_usd: Decimal | None = None,
        fx_estimated: bool = False,
    ) -> Any:
        """Execute a sell trade that exits to SOL (WSOL) with slippage retries.

        This is used for SOL-quoted pools so that exits are symmetric with
        entry (token → SOL).

        Args:
            input_mint: Token mint being sold.
            qty_lamports: Amount in base units to sell.
            context_id: Identifier for logging (typically position ID).
            pool_address: Originating pool address for direct exits.
            program_id: Originating AMM program id for direct exits.
            sol_price_usd: Execution-time SOL/USD price when available.
            fx_estimated: Whether the SOL/USD rate is estimated.

        Returns:
            TradeReceipt from the executor.
        """
        if self._uses_direct_sol_exits():
            base_bps = self._get_direct_sell_base_bps()
            ceiling_bps = self._get_direct_sell_ceiling_bps(base_bps)
            max_attempts = self._get_direct_sell_max_attempts()
        else:
            base_bps = MAX_EXIT_SLIPPAGE_BPS
            ceiling_bps = max(self.default_ceiling_bps, base_bps)
            max_attempts = self.max_attempts

        async def execution_func(bps: int, attempt: int) -> Any:
            return await self.executor.sell_to_sol(
                input_mint=input_mint,
                qty_token=qty_lamports,
                slippage_bps=bps,
                attempt=attempt,
                pool_address=pool_address,
                program_id=program_id,
                sol_price_usd=sol_price_usd,
                fx_estimated=fx_estimated,
            )

        return await self._execute_with_retries(
            execution_func,
            base_bps,
            ceiling_bps,
            context_id,
            "SELL_SOL",
            max_attempts=max_attempts,
        )

    async def _execute_with_retries(
        self,
        execution_func: Callable[[int, int], Awaitable[Any]],
        base_bps: int,
        ceiling_bps: int,
        context_id: str,
        context_desc: str,
        *,
        max_attempts: int | None = None,
    ) -> Any:
        """Generic slippage retry loop.

        Args:
            execution_func: Async function that takes (slippage_bps, attempt) and returns receipt
            base_bps: Starting slippage in basis points
            ceiling_bps: Maximum slippage to try
            context_id: Identifier for logging
            context_desc: Description for logging (e.g., "BUY" or "SELL")

        Returns:
            TradeReceipt from successful execution

        Raises:
            SlippageOnchainError: If all retry attempts exhausted
            PermanentProgramError: If a permanent error occurs (no retry)
        """
        attempt = 0
        current_bps = base_bps
        attempt_limit = self.max_attempts if max_attempts is None else max_attempts

        while True:
            try:
                _log_best_effort(
                    logger.info,
                    f"Executing {context_desc} for {context_id} with slippage_bps={current_bps} "
                    f"(attempt {attempt + 1}/{attempt_limit + 1})",
                )
                # Pass attempt for Jito tip escalation (p50 -> p50 -> p75 -> p95)
                receipt = await execution_func(current_bps, attempt)
                return receipt  # Success

            except SlippageOnchainError as e:
                if not self.retry_enabled:
                    raise

                # Check if retries are exhausted
                if attempt >= attempt_limit or current_bps >= ceiling_bps:
                    _log_best_effort(
                        logger.error,
                        f"Slippage ceiling exhausted for {context_desc} ({context_id}) at {current_bps} bps "
                        f"after {attempt + 1} attempts.",
                    )
                    raise

                # Prepare for retry
                attempt += 1
                next_bps = min(current_bps + self.step_bps, ceiling_bps)
                _log_best_effort(
                    logger.warning,
                    f"Slippage error (code={getattr(e, 'code', None)}) for {context_desc} ({context_id}): "
                    f"retrying with {next_bps} bps...",
                )
                current_bps = next_bps
                continue

            except PermanentProgramError as e:
                _log_best_effort(
                    logger.error,
                    f"Permanent program error for {context_desc} ({context_id}): {e}",
                )
                raise  # Don't retry permanent errors
