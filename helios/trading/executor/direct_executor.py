# helios/trading/executor/direct_executor.py
"""Direct swap executor for AMM-specific swap execution."""

import base64
import logging
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Optional

# Fix #3: Import SOL_DECIMALS at top level for consistency
from helios.constants import (
    USDC_DECIMALS,
    USDC_MINT_ADDRESS,
    SOL_DECIMALS,
    USD1_DECIMALS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)

from .types import ExecutorError, RouteProbeResult, TradeReceipt
from .types import CashbackClaimReceipt

if TYPE_CHECKING:
    from helios.config import AppConfig
    from helios.trading.direct_swap.protocol import PoolState
    from helios.trading.metrics import TradingMetricsManager
    from solders.keypair import Keypair
    from solders.instruction import Instruction
    from solders.pubkey import Pubkey
    from .rpc_pool import RpcClientPool
    from .decimals_cache import TokenDecimalsCache
    from .transaction_sender import TransactionSender


class DirectSwapExecutor:
    """Executor for direct AMM swaps bypassing Jupiter aggregator."""

    def __init__(
        self,
        config: "AppConfig",
        wallet: "Keypair",
        rpc_pool: "RpcClientPool",
        decimals_cache: "TokenDecimalsCache",
        tx_sender: "TransactionSender",
        metrics: "TradingMetricsManager",
    ) -> None:
        self._config = config
        self._wallet = wallet
        self._rpc_pool = rpc_pool
        self._decimals = decimals_cache
        self._tx_sender = tx_sender
        self._metrics = metrics
        self._logger = logging.getLogger(self.__class__.__name__)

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

    def is_supported(self, program_id: str) -> bool:
        from helios.trading.direct_swap.registry import is_supported_program

        return is_supported_program(program_id)

    async def execute(
        self,
        pool_address: str,
        program_id: str,
        input_mint: str,
        output_mint: str,
        amount: int,
        slippage_bps: int,
        sol_price_usd: Decimal | None = None,
        fx_estimated: bool = False,
        attempt: int = 0,
        tx_sig_hook: Callable[[str], Awaitable[None]] | None = None,
    ) -> TradeReceipt:
        from helios.trading.direct_swap import (
            PoolStateFetcher,
            get_swap_builder,
            calculate_min_output,
            get_compute_units,
            UnsupportedAMMError,
            PoolStateParseError,
            record_swap_attempt,
            record_swap_success,
            record_swap_failure,
            observe_swap_latency,
        )
        from helios.trading.direct_swap.registry import (
            get_default_fee_bps,
            get_amm_type_label,
        )
        from solders.compute_budget import (
            set_compute_unit_limit,
            set_compute_unit_price,
        )
        from solders.pubkey import Pubkey
        from solders.message import MessageV0
        from solders.transaction import VersionedTransaction

        start_time = time.monotonic()
        amm_type = get_amm_type_label(program_id)
        direction = self._classify_direction(input_mint, output_mint)

        record_swap_attempt(amm_type, direction)

        try:
            fetcher = PoolStateFetcher(self._rpc_pool)

            input_decimals = await self._get_decimals(input_mint)
            output_decimals = await self._get_decimals(output_mint)

            is_entry_route = direction == "buy"
            base_decimals = output_decimals if is_entry_route else input_decimals
            quote_decimals = input_decimals if is_entry_route else output_decimals

            pool_state = await fetcher.fetch_pool_state(
                pool_address=pool_address,
                program_id=program_id,
                base_decimals=base_decimals,
                quote_decimals=quote_decimals,
                fee_bps=get_default_fee_bps(program_id),
            )
            self._validate_pool_route_mints(pool_state, input_mint, output_mint)

            fetch_duration = time.monotonic() - start_time
            observe_swap_latency(amm_type, "fetch_state", fetch_duration)

            builder = get_swap_builder(program_id)
            expected_out = builder.calculate_output(pool_state, input_mint, amount)
            if expected_out <= 0:
                raise ExecutorError(
                    f"Direct swap produced non-positive out amount for {input_mint}->{output_mint}"
                )
            min_out = calculate_min_output(expected_out, slippage_bps)

            self._log_best_effort(
                self._logger.info,
                f"Direct swap: pool={pool_address}, amount_in={amount}, expected_out={expected_out}, min_out={min_out}",
            )

            user_pubkey = self._wallet.pubkey()
            input_token_program = self._resolve_token_program_for_mint(
                pool_state, input_mint
            )
            output_token_program = self._resolve_token_program_for_mint(
                pool_state, output_mint
            )
            input_ata = self._get_associated_token_address(
                user_pubkey,
                Pubkey.from_string(input_mint),
                token_program_id=input_token_program,
            )
            output_ata = self._get_associated_token_address(
                user_pubkey,
                Pubkey.from_string(output_mint),
                token_program_id=output_token_program,
            )
            (
                close_input_wsol_ata,
                close_output_wsol_ata,
            ) = await self._resolve_wrapped_sol_cleanup_policy(
                input_mint=input_mint,
                output_mint=output_mint,
                input_ata=input_ata,
                output_ata=output_ata,
            )

            swap_instructions = builder.build_swap_instructions(
                pool_state=pool_state,
                input_mint=input_mint,
                amount_in=amount,
                min_amount_out=min_out,
                user_wallet=user_pubkey,
                user_input_ata=input_ata,
                user_output_ata=output_ata,
            )

            build_duration = time.monotonic() - start_time - fetch_duration
            observe_swap_latency(amm_type, "build_instruction", build_duration)

            instructions = []
            compute_units = get_compute_units(program_id)
            instructions.append(set_compute_unit_limit(compute_units))

            priority_fee = int(self._config.PRIORITY_FEE_LAMPORTS)
            if priority_fee > 0:
                instructions.append(set_compute_unit_price(priority_fee))

            instructions.extend(
                self._build_account_setup_instructions(
                    pool_state=pool_state,
                    user_pubkey=user_pubkey,
                    input_mint=input_mint,
                    output_mint=output_mint,
                    input_ata=input_ata,
                    output_ata=output_ata,
                    amount=amount,
                )
            )
            instructions.extend(
                await self._build_pumpswap_cashback_setup_instructions(
                    builder=builder,
                    pool_state=pool_state,
                    user_pubkey=user_pubkey,
                )
            )
            instructions.extend(swap_instructions)
            instructions.extend(
                self._build_wrapped_sol_cleanup_instructions(
                    pool_state=pool_state,
                    user_pubkey=user_pubkey,
                    input_mint=input_mint,
                    output_mint=output_mint,
                    input_ata=input_ata,
                    output_ata=output_ata,
                    close_input_wsol_ata=close_input_wsol_ata,
                    close_output_wsol_ata=close_output_wsol_ata,
                )
            )

            recent_blockhash_resp = await self._rpc_pool.read_with_failover(
                lambda client: client.get_latest_blockhash(),
                operation_name="direct swap recent blockhash",
            )
            recent_blockhash = recent_blockhash_resp.value.blockhash

            message = MessageV0.try_compile(
                payer=user_pubkey,
                instructions=instructions,
                address_lookup_table_accounts=[],
                recent_blockhash=recent_blockhash,
            )

            tx = VersionedTransaction(message, [self._wallet])
            tx_bytes = bytes(tx)
            tx_b64 = base64.b64encode(tx_bytes).decode("ascii")

            qty_in = Decimal(amount) / Decimal(10**input_decimals)
            qty_out = Decimal(expected_out) / Decimal(10**output_decimals)
            use_fx_aware_wsol_accounting = self._is_fx_aware_accounting_enabled() and (
                input_mint == WSOL_MINT_ADDRESS or output_mint == WSOL_MINT_ADDRESS
            )

            trade_value_usd: Optional[Decimal] = None
            if use_fx_aware_wsol_accounting and input_mint == WSOL_MINT_ADDRESS:
                trade_value_usd = qty_in * self._require_positive_sol_price(
                    sol_price_usd
                )
            elif use_fx_aware_wsol_accounting and output_mint == WSOL_MINT_ADDRESS:
                trade_value_usd = qty_out * self._require_positive_sol_price(
                    sol_price_usd
                )
            elif self._is_usd_like_mint(input_mint):
                trade_value_usd = Decimal(amount) / (
                    Decimal(10) ** self._get_stable_decimals(input_mint)
                )
            elif self._is_usd_like_mint(output_mint):
                trade_value_usd = Decimal(expected_out) / (
                    Decimal(10) ** self._get_stable_decimals(output_mint)
                )

            (
                tx_sig,
                slot,
                block_time,
                fee_lamports,
            ) = await self._tx_sender.send_and_confirm(
                tx_b64,
                trade_value_usd=trade_value_usd,
                sol_price_usd=(
                    self._require_positive_sol_price(sol_price_usd)
                    if use_fx_aware_wsol_accounting
                    else None
                ),
                attempt=attempt,
                tx_sig_hook=tx_sig_hook,
            )

            receipt: TradeReceipt = {
                "tx_sig": tx_sig,
                "price_usd": self._calculate_price_usd(
                    qty_in=qty_in,
                    qty_out=qty_out,
                    input_mint=input_mint,
                    output_mint=output_mint,
                    sol_price_usd=sol_price_usd,
                ),
                "qty_in": qty_in,
                "qty_out": qty_out,
                "fee_lamports": fee_lamports or 0,
                "input_mint": input_mint,
                "output_mint": output_mint,
                "slippage_bps": slippage_bps,
                "slot": slot,
                "block_time": block_time,
                # Direct AMM receipts still reflect pre-send quote/build math rather
                # than wallet-side actualized fills until reconciliation reconstructs
                # the settled token deltas from chain.
                "fill_actualized": False,
            }
            if use_fx_aware_wsol_accounting:
                receipt["fx_rate"] = self._require_positive_sol_price(sol_price_usd)
                receipt["fx_estimated"] = fx_estimated

            record_swap_success(amm_type, direction)
            total_duration = time.monotonic() - start_time
            observe_swap_latency(amm_type, "total", total_duration)
            self._log_best_effort(
                self._logger.info,
                f"Direct swap successful: {tx_sig} (took {total_duration:.2f}s)",
            )

            return receipt

        except (UnsupportedAMMError, PoolStateParseError) as e:
            record_swap_failure(amm_type, direction, type(e).__name__)
            self._log_best_effort(self._logger.error, f"Direct swap failed: {e}")
            raise
        except ExecutorError as e:
            record_swap_failure(amm_type, direction, type(e).__name__)
            self._log_best_effort(self._logger.error, f"Direct swap failed: {e}")
            raise
        except Exception as e:
            record_swap_failure(amm_type, direction, type(e).__name__)
            self._log_best_effort(
                self._logger.error,
                f"Direct swap failed unexpectedly: {e}",
                exc_info=True,
            )
            raise ExecutorError(f"Direct swap execution failed: {e}") from e

    async def probe_route(
        self,
        pool_address: str,
        program_id: str,
        input_mint: str,
        output_mint: str,
        amount: int,
        slippage_bps: int,
    ) -> RouteProbeResult:
        """Verify a direct route can fetch state and build without sending."""
        from helios.trading.direct_swap import (
            PoolStateFetcher,
            UnsupportedAMMError,
            PoolStateParseError,
            calculate_min_output,
            get_compute_units,
            get_swap_builder,
        )
        from helios.trading.direct_swap.registry import get_default_fee_bps
        from solders.compute_budget import (
            set_compute_unit_limit,
            set_compute_unit_price,
        )
        from solders.message import MessageV0
        from solders.pubkey import Pubkey
        from solders.transaction import VersionedTransaction

        try:
            fetcher = PoolStateFetcher(self._rpc_pool)

            input_decimals = await self._get_decimals(input_mint)
            output_decimals = await self._get_decimals(output_mint)

            is_entry_route = self._classify_direction(input_mint, output_mint) == "buy"
            base_decimals = output_decimals if is_entry_route else input_decimals
            quote_decimals = input_decimals if is_entry_route else output_decimals

            pool_state = await fetcher.fetch_pool_state(
                pool_address=pool_address,
                program_id=program_id,
                base_decimals=base_decimals,
                quote_decimals=quote_decimals,
                fee_bps=get_default_fee_bps(program_id),
            )
            self._validate_pool_route_mints(pool_state, input_mint, output_mint)

            builder = get_swap_builder(program_id)
            expected_out = builder.calculate_output(pool_state, input_mint, amount)
            min_out = calculate_min_output(expected_out, slippage_bps)

            user_pubkey = self._wallet.pubkey()
            input_token_program = self._resolve_token_program_for_mint(
                pool_state, input_mint
            )
            output_token_program = self._resolve_token_program_for_mint(
                pool_state, output_mint
            )
            input_ata = self._get_associated_token_address(
                user_pubkey,
                Pubkey.from_string(input_mint),
                token_program_id=input_token_program,
            )
            output_ata = self._get_associated_token_address(
                user_pubkey,
                Pubkey.from_string(output_mint),
                token_program_id=output_token_program,
            )
            (
                close_input_wsol_ata,
                close_output_wsol_ata,
            ) = await self._resolve_wrapped_sol_cleanup_policy(
                input_mint=input_mint,
                output_mint=output_mint,
                input_ata=input_ata,
                output_ata=output_ata,
            )

            swap_instructions = builder.build_swap_instructions(
                pool_state=pool_state,
                input_mint=input_mint,
                amount_in=amount,
                min_amount_out=min_out,
                user_wallet=user_pubkey,
                user_input_ata=input_ata,
                user_output_ata=output_ata,
            )

            instructions = [set_compute_unit_limit(get_compute_units(program_id))]

            priority_fee = int(self._config.PRIORITY_FEE_LAMPORTS)
            if priority_fee > 0:
                instructions.append(set_compute_unit_price(priority_fee))

            instructions.extend(
                self._build_account_setup_instructions(
                    pool_state=pool_state,
                    user_pubkey=user_pubkey,
                    input_mint=input_mint,
                    output_mint=output_mint,
                    input_ata=input_ata,
                    output_ata=output_ata,
                    amount=amount,
                )
            )
            instructions.extend(
                await self._build_pumpswap_cashback_setup_instructions(
                    builder=builder,
                    pool_state=pool_state,
                    user_pubkey=user_pubkey,
                )
            )
            instructions.extend(swap_instructions)
            instructions.extend(
                self._build_wrapped_sol_cleanup_instructions(
                    pool_state=pool_state,
                    user_pubkey=user_pubkey,
                    input_mint=input_mint,
                    output_mint=output_mint,
                    input_ata=input_ata,
                    output_ata=output_ata,
                    close_input_wsol_ata=close_input_wsol_ata,
                    close_output_wsol_ata=close_output_wsol_ata,
                )
            )

            recent_blockhash_resp = await self._rpc_pool.read_with_failover(
                lambda client: client.get_latest_blockhash(),
                operation_name="direct route probe recent blockhash",
            )
            recent_blockhash = recent_blockhash_resp.value.blockhash
            message = MessageV0.try_compile(
                payer=user_pubkey,
                instructions=instructions,
                address_lookup_table_accounts=[],
                recent_blockhash=recent_blockhash,
            )
            tx = VersionedTransaction(message, [self._wallet])
            bytes(tx)

            if expected_out <= 0:
                raise ExecutorError(
                    f"Direct probe produced non-positive out amount for {input_mint}->{output_mint}"
                )

            return {
                "in_amount_lamports": amount,
                "out_amount_lamports": expected_out,
            }
        except (UnsupportedAMMError, PoolStateParseError):
            raise
        except Exception as e:
            raise ExecutorError(f"Direct route probe failed: {e}") from e

    async def get_pumpswap_cashback_balance_lamports(self) -> int:
        """Return unclaimed PumpSwap AMM cashback held in the accumulator WSOL ATA."""
        from helios.trading.direct_swap.builders.pumpswap import PumpswapBuilder

        builder = PumpswapBuilder()
        cashback_wsol_ata = builder.derive_user_volume_accumulator_wsol_ata(
            self._wallet.pubkey()
        )
        if not await self._account_exists_strict(
            cashback_wsol_ata,
            operation_name="pumpswap cashback accumulator WSOL ATA lookup",
        ):
            return 0

        balance_resp = await self._rpc_pool.read_with_failover(
            lambda client: client.get_token_account_balance(cashback_wsol_ata),
            operation_name="pumpswap cashback accumulator balance",
        )
        balance_value = getattr(balance_resp, "value", None)
        raw_amount = getattr(balance_value, "amount", None)
        if raw_amount is None:
            raise ExecutorError("PumpSwap cashback balance response missing amount")
        return int(raw_amount)

    async def claim_pumpswap_cashback(
        self,
        *,
        min_lamports: int = 1,
        unwrap_to_sol: bool = False,
        tx_sig_hook: Callable[[str], Awaitable[None]] | None = None,
    ) -> CashbackClaimReceipt | None:
        """Claim accumulated PumpSwap AMM cashback for the trading wallet.

        Returns `None` when there is no cashback above `min_lamports`, avoiding
        unnecessary fees and avoiding a claim instruction that may no-op or fail
        on a zero-balance accumulator. If `unwrap_to_sol` is requested, the
        executor only closes the user's WSOL ATA when this claim created it,
        avoiding accidental cleanup of unrelated existing WSOL.
        """
        from helios.trading.direct_swap import get_compute_units
        from helios.trading.direct_swap.builders.base import TOKEN_PROGRAM_ID
        from helios.trading.direct_swap.builders.pumpswap import (
            PUMPSWAP_PROGRAM,
            PumpswapBuilder,
            WSOL_MINT_PUBKEY,
        )
        from solders.compute_budget import (
            set_compute_unit_limit,
            set_compute_unit_price,
        )
        from solders.message import MessageV0
        from solders.transaction import VersionedTransaction
        from spl.token.instructions import (
            CloseAccountParams,
            close_account,
            create_idempotent_associated_token_account,
        )

        if min_lamports < 0:
            raise ValueError("min_lamports must be non-negative")

        cashback_lamports = await self.get_pumpswap_cashback_balance_lamports()
        if cashback_lamports < min_lamports:
            return None

        user_pubkey = self._wallet.pubkey()
        builder = PumpswapBuilder()
        user_wsol_ata = self._get_associated_token_address(
            user_pubkey,
            WSOL_MINT_PUBKEY,
            token_program_id=TOKEN_PROGRAM_ID,
        )
        user_wsol_ata_existed = await self._account_exists_strict(
            user_wsol_ata,
            operation_name="pumpswap cashback user WSOL ATA lookup",
        )

        instructions = [set_compute_unit_limit(get_compute_units(PUMPSWAP_PROGRAM))]
        priority_fee = int(self._config.PRIORITY_FEE_LAMPORTS)
        if priority_fee > 0:
            instructions.append(set_compute_unit_price(priority_fee))
        instructions.append(
            create_idempotent_associated_token_account(
                payer=user_pubkey,
                owner=user_pubkey,
                mint=WSOL_MINT_PUBKEY,
                token_program_id=TOKEN_PROGRAM_ID,
            )
        )
        instructions.append(
            builder.build_claim_cashback_instruction(
                user=user_pubkey,
                user_wsol_token_account=user_wsol_ata,
            )
        )
        should_unwrap_to_sol = unwrap_to_sol and not user_wsol_ata_existed
        if should_unwrap_to_sol:
            instructions.append(
                close_account(
                    CloseAccountParams(
                        program_id=TOKEN_PROGRAM_ID,
                        account=user_wsol_ata,
                        dest=user_pubkey,
                        owner=user_pubkey,
                    )
                )
            )

        recent_blockhash_resp = await self._rpc_pool.read_with_failover(
            lambda client: client.get_latest_blockhash(),
            operation_name="pumpswap cashback claim recent blockhash",
        )
        recent_blockhash = recent_blockhash_resp.value.blockhash
        message = MessageV0.try_compile(
            payer=user_pubkey,
            instructions=instructions,
            address_lookup_table_accounts=[],
            recent_blockhash=recent_blockhash,
        )
        tx = VersionedTransaction(message, [self._wallet])
        tx_b64 = base64.b64encode(bytes(tx)).decode("ascii")
        tx_sig, slot, block_time, fee_lamports = await self._tx_sender.send_and_confirm(
            tx_b64,
            trade_value_usd=None,
            attempt=0,
            tx_sig_hook=tx_sig_hook,
        )

        return {
            "tx_sig": tx_sig,
            "cashback_lamports": cashback_lamports,
            "fee_lamports": fee_lamports or 0,
            "slot": slot,
            "block_time": block_time,
            "output_mint": WSOL_MINT_ADDRESS,
            "unwrapped_to_sol": should_unwrap_to_sol,
            "user_wsol_ata_existed": user_wsol_ata_existed,
        }

    async def _get_decimals(self, mint: str) -> int:
        """Get token decimals from cache or chain."""
        if mint == USDC_MINT_ADDRESS:
            return USDC_DECIMALS
        if mint == USD1_MINT_ADDRESS:
            return USD1_DECIMALS
        if mint == WSOL_MINT_ADDRESS:
            return SOL_DECIMALS
        return await self._decimals.get_or_fetch(mint, self._rpc_pool)

    def _classify_direction(self, input_mint: str, output_mint: str) -> str:
        """Classify route shape from the actual input/output mints."""
        input_is_entry_side = self._is_usd_like_mint(input_mint) or (
            input_mint == WSOL_MINT_ADDRESS
        )
        output_is_entry_side = self._is_usd_like_mint(output_mint) or (
            output_mint == WSOL_MINT_ADDRESS
        )
        if input_is_entry_side and not output_is_entry_side:
            return "buy"
        if output_is_entry_side and not input_is_entry_side:
            return "sell"
        return "swap"

    @staticmethod
    def _validate_pool_route_mints(
        pool_state: "PoolState",
        input_mint: str,
        output_mint: str,
    ) -> None:
        """Ensure the requested route matches the fetched pool's semantic mint pair."""
        if input_mint == output_mint:
            raise ExecutorError(
                f"Direct swap route used the same input/output mint: {input_mint}"
            )
        pool_mints = {pool_state.base_mint, pool_state.quote_mint}
        route_mints = {input_mint, output_mint}
        if "" in pool_mints or pool_mints != route_mints:
            raise ExecutorError(
                "Direct swap route mints did not match fetched pool state: "
                f"pool=({pool_state.base_mint}, {pool_state.quote_mint}) "
                f"route=({input_mint}, {output_mint})"
            )

    def _is_usd_like_mint(self, mint: str) -> bool:
        """Return whether the mint is an enabled stable settlement rail."""
        enabled_stable_mints = tuple(
            getattr(
                self._config, "ENABLED_STABLE_SETTLEMENT_MINTS", (USDC_MINT_ADDRESS,)
            )
        )
        return mint in enabled_stable_mints

    def _get_stable_decimals(self, mint: str) -> int:
        """Return canonical decimals for supported stable settlement rails."""
        if mint == USDC_MINT_ADDRESS:
            return USDC_DECIMALS
        if mint == USD1_MINT_ADDRESS:
            return USD1_DECIMALS
        raise ValueError(f"Unsupported stable settlement mint: {mint}")

    def _is_fx_aware_accounting_enabled(self) -> bool:
        """Return whether Phase 3 FX-aware WSOL accounting is enabled."""
        return bool(
            getattr(self._config, "SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING", False)
        )

    @staticmethod
    def _require_positive_sol_price(sol_price_usd: Decimal | None) -> Decimal:
        """Validate the explicit SOL/USD rate required for WSOL normalization."""
        if sol_price_usd is None or sol_price_usd <= Decimal("0"):
            raise ExecutorError(
                "FX-aware WSOL accounting requires a positive execution-time SOL/USD price"
            )
        return sol_price_usd

    def _calculate_price_usd(
        self,
        *,
        qty_in: Decimal,
        qty_out: Decimal,
        input_mint: str,
        output_mint: str,
        sol_price_usd: Decimal | None = None,
    ) -> Decimal:
        """Return USD-denominated token price when one side is a stable rail."""
        if (
            self._is_fx_aware_accounting_enabled()
            and input_mint == WSOL_MINT_ADDRESS
            and qty_in > Decimal("0")
            and qty_out > Decimal("0")
        ):
            return (qty_in * self._require_positive_sol_price(sol_price_usd)) / qty_out
        if (
            self._is_fx_aware_accounting_enabled()
            and output_mint == WSOL_MINT_ADDRESS
            and qty_in > Decimal("0")
            and qty_out > Decimal("0")
        ):
            return (qty_out * self._require_positive_sol_price(sol_price_usd)) / qty_in
        if self._is_usd_like_mint(input_mint):
            return qty_in / qty_out if qty_out > 0 else Decimal("0")
        if self._is_usd_like_mint(output_mint):
            return qty_out / qty_in if qty_in > 0 else Decimal("0")
        return Decimal("0")

    def _build_account_setup_instructions(
        self,
        *,
        pool_state: "PoolState",
        user_pubkey: "Pubkey",
        input_mint: str,
        output_mint: str,
        input_ata: "Pubkey",
        output_ata: "Pubkey",
        amount: int,
    ) -> list["Instruction"]:
        """Build ATA and wrapped-SOL setup instructions needed before the swap."""
        from solders.pubkey import Pubkey
        from solders.system_program import TransferParams, transfer
        from spl.token.instructions import (
            SyncNativeParams,
            create_idempotent_associated_token_account,
            sync_native,
        )

        instructions: list["Instruction"] = []
        if input_mint == WSOL_MINT_ADDRESS:
            input_token_program = self._resolve_token_program_for_mint(
                pool_state, input_mint
            )
            instructions.extend(
                [
                    create_idempotent_associated_token_account(
                        payer=user_pubkey,
                        owner=user_pubkey,
                        mint=Pubkey.from_string(input_mint),
                        token_program_id=input_token_program,
                    ),
                    transfer(
                        TransferParams(
                            from_pubkey=user_pubkey,
                            to_pubkey=input_ata,
                            lamports=amount,
                        )
                    ),
                    sync_native(
                        SyncNativeParams(
                            program_id=input_token_program,
                            account=input_ata,
                        )
                    ),
                ]
            )

        output_token_program = self._resolve_token_program_for_mint(
            pool_state, output_mint
        )
        instructions.append(
            create_idempotent_associated_token_account(
                payer=user_pubkey,
                owner=user_pubkey,
                mint=Pubkey.from_string(output_mint),
                token_program_id=output_token_program,
            )
        )
        return instructions

    async def _build_pumpswap_cashback_setup_instructions(
        self,
        *,
        builder: object,
        pool_state: "PoolState",
        user_pubkey: "Pubkey",
    ) -> list["Instruction"]:
        """Build first-user cashback lifecycle setup instructions when needed."""
        from helios.trading.direct_swap.builders.base import TOKEN_PROGRAM_ID
        from helios.trading.direct_swap.builders.pumpswap import (
            PumpswapBuilder,
            WSOL_MINT_PUBKEY,
        )
        from spl.token.instructions import create_idempotent_associated_token_account

        if not isinstance(builder, PumpswapBuilder):
            return []
        if not builder.should_track_cashback(pool_state):
            return []

        user_volume_accumulator = builder.derive_user_volume_accumulator(user_pubkey)
        instructions: list["Instruction"] = []
        if not await self._account_exists_strict(
            user_volume_accumulator,
            operation_name="pumpswap user volume accumulator lookup",
        ):
            instructions.append(
                builder.build_init_user_volume_accumulator_instruction(
                    payer=user_pubkey,
                    user=user_pubkey,
                )
            )

        instructions.append(
            create_idempotent_associated_token_account(
                payer=user_pubkey,
                owner=user_volume_accumulator,
                mint=WSOL_MINT_PUBKEY,
                token_program_id=TOKEN_PROGRAM_ID,
            )
        )
        return instructions

    async def _account_exists_strict(
        self, pubkey: "Pubkey", *, operation_name: str
    ) -> bool:
        """Return account existence only after checking every configured endpoint.

        A false missing result is dangerous for PumpSwap cashback lifecycle setup
        because `init_user_volume_accumulator` is not idempotent. Treat any
        endpoint that sees the account as authoritative existence; only return
        false after all endpoints return `value=None`. If any strict-sweep read
        errors, do one bounded re-sweep before failing closed rather than
        risking a false "missing" conclusion.
        """
        clients = self._rpc_clients_for_strict_read()
        if not clients:
            return await self._account_exists_via_failover(
                pubkey,
                operation_name=operation_name,
            )

        for round_index in range(2):
            saw_missing = False
            saw_error = False
            for index, client in enumerate(clients):
                try:
                    account_resp = await client.get_account_info(pubkey)
                except Exception as exc:
                    saw_error = True
                    self._log_best_effort(
                        self._logger.warning,
                        "%s strict RPC read failed on client index %s: %s",
                        operation_name,
                        index,
                        exc.__class__.__name__,
                    )
                    continue
                if getattr(account_resp, "value", None) is not None:
                    return True
                saw_missing = True
            if saw_missing and not saw_error:
                return False
            if round_index == 0 and saw_error:
                self._log_best_effort(
                    self._logger.warning,
                    "%s strict RPC read was ambiguous; retrying full endpoint sweep",
                    operation_name,
                )
                continue
            break
        raise ExecutorError(
            f"{operation_name} could not safely determine account existence across the RPC pool"
        )

    async def _account_exists_via_failover(
        self, pubkey: "Pubkey", *, operation_name: str
    ) -> bool:
        """Return account existence using generic failover when no pool sweep exists."""
        account_resp = await self._rpc_pool.read_with_failover(
            lambda client: client.get_account_info(pubkey),
            operation_name=operation_name,
        )
        return getattr(account_resp, "value", None) is not None

    def _rpc_clients_for_strict_read(self) -> list[Any]:
        """Return configured RPC clients for all-endpoint account-existence reads."""
        try:
            client_count = len(self._rpc_pool)
        except TypeError:
            return []

        clients: list[Any] = []
        for index in range(client_count):
            getter = getattr(self._rpc_pool, "get_client_at_index", None)
            if callable(getter):
                clients.append(getter(index))
        return clients

    def _resolve_token_program_for_mint(
        self, pool_state: "PoolState", mint: str
    ) -> "Pubkey":
        """Return the token program that owns the given pool-side mint."""
        from solders.pubkey import Pubkey

        if mint == pool_state.base_mint:
            return Pubkey.from_string(pool_state.base_token_program)
        if mint == pool_state.quote_mint:
            return Pubkey.from_string(pool_state.quote_token_program)
        default_program = getattr(
            pool_state,
            "base_token_program",
            "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        )
        return Pubkey.from_string(str(default_program))

    def _build_wrapped_sol_cleanup_instructions(
        self,
        *,
        pool_state: "PoolState",
        user_pubkey: "Pubkey",
        input_mint: str,
        output_mint: str,
        input_ata: "Pubkey",
        output_ata: "Pubkey",
        close_input_wsol_ata: bool,
        close_output_wsol_ata: bool,
    ) -> list["Instruction"]:
        """Close only runtime-created WSOL ATAs back to native SOL after the swap."""
        from spl.token.instructions import CloseAccountParams, close_account

        cleanup_specs: list[tuple["Pubkey", "Pubkey"]] = []
        if input_mint == WSOL_MINT_ADDRESS and close_input_wsol_ata:
            cleanup_specs.append(
                (
                    input_ata,
                    self._resolve_token_program_for_mint(pool_state, input_mint),
                )
            )
        if (
            output_mint == WSOL_MINT_ADDRESS
            and output_ata != input_ata
            and close_output_wsol_ata
        ):
            cleanup_specs.append(
                (
                    output_ata,
                    self._resolve_token_program_for_mint(pool_state, output_mint),
                )
            )

        return [
            close_account(
                CloseAccountParams(
                    program_id=token_program,
                    account=ata,
                    dest=user_pubkey,
                    owner=user_pubkey,
                )
            )
            for ata, token_program in cleanup_specs
        ]

    async def _resolve_wrapped_sol_cleanup_policy(
        self,
        *,
        input_mint: str,
        output_mint: str,
        input_ata: "Pubkey",
        output_ata: "Pubkey",
    ) -> tuple[bool, bool]:
        """Return whether input/output WSOL ATAs are safe to close after swap.

        Closing a pre-existing user WSOL ATA can sweep unrelated WSOL back to
        native SOL. Only close a WSOL ATA when this swap had to create it.
        """
        close_input_wsol_ata = False
        close_output_wsol_ata = False

        if input_mint == WSOL_MINT_ADDRESS:
            close_input_wsol_ata = (
                not await self._account_exists_for_cleanup_best_effort(
                    input_ata,
                    operation_name="direct swap input WSOL ATA lookup",
                )
            )
        if output_mint == WSOL_MINT_ADDRESS and output_ata != input_ata:
            close_output_wsol_ata = (
                not await self._account_exists_for_cleanup_best_effort(
                    output_ata,
                    operation_name="direct swap output WSOL ATA lookup",
                )
            )

        return close_input_wsol_ata, close_output_wsol_ata

    async def _account_exists_for_cleanup_best_effort(
        self, pubkey: "Pubkey", *, operation_name: str
    ) -> bool:
        """Return WSOL ATA existence for cleanup-only decisions.

        On ambiguous RPC results, default to treating the ATA as existing so
        the swap can proceed without closing it. Leaving WSOL open is safer
        than aborting the trade or sweeping an unrelated pre-existing ATA.
        """
        try:
            return await self._account_exists_strict(
                pubkey,
                operation_name=operation_name,
            )
        except ExecutorError as exc:
            self._log_best_effort(
                self._logger.warning,
                "%s was ambiguous; preserving WSOL ATA instead of blocking swap: %s",
                operation_name,
                exc,
            )
            return True

    def _get_associated_token_address(
        self,
        owner: "Pubkey",
        mint: "Pubkey",
        *,
        token_program_id: "Pubkey | None" = None,
    ) -> "Pubkey":
        from spl.token.instructions import get_associated_token_address

        if token_program_id is None:
            return get_associated_token_address(owner, mint)
        return get_associated_token_address(
            owner, mint, token_program_id=token_program_id
        )
