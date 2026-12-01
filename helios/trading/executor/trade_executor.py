# helios/trading/executor/trade_executor.py
"""Main TradeExecutor orchestrator for executing swaps."""

import logging
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Optional

from helios.constants import (
    MAX_SLIPPAGE_BPS,
    SOL_DECIMALS,
    USDC_DECIMALS,
    USDC_MINT_ADDRESS,
    USD1_DECIMALS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)

from .types import (
    ApiError,
    CashbackClaimReceipt,
    ConfigurationError,
    DustTradeError,
    ExecutorError,
    RouteProbeResult,
    SlippageError,
    TradeReceipt,
    TransactionFailedError,
)
from .providers import build_swap_provider
from .decimals_cache import TokenDecimalsCache
from .rpc_pool import RpcClientPool
from .error_decoder import ProgramErrorDecoder
from .http_client import JupiterHttpClient
from .jito_adapter import JitoAdapter
from .quote_service import JupiterQuoteService
from .transaction_sender import TransactionSender
from .direct_executor import DirectSwapExecutor

if TYPE_CHECKING:
    from helios.config import AppConfig
    from helios.trading.metrics import TradingMetricsManager
    from helios.trading.price_oracle import PriceOracle
    from solders.keypair import Keypair
    from solana.rpc.async_api import AsyncClient

import helios.trading.direct_swap  # noqa: F401


class TradeExecutor:
    """Jupiter aggregator client for executing swaps with circuit breaker protection."""

    def __init__(
        self,
        config: "AppConfig",
        wallet: "Keypair",
        metrics: "TradingMetricsManager",
        http_client: Optional[JupiterHttpClient] = None,
        rpc_pool: Optional[RpcClientPool] = None,
        decimals_cache: Optional[TokenDecimalsCache] = None,
        quote_service: Optional[JupiterQuoteService] = None,
        tx_sender: Optional[TransactionSender] = None,
        jito_adapter: Optional[JitoAdapter] = None,
        direct_executor: Optional[DirectSwapExecutor] = None,
    ) -> None:
        self.config = config
        self._wallet = wallet
        self.metrics = metrics
        self.logger = logging.getLogger(self.__class__.__name__)

        self._provider = build_swap_provider(config)
        self.config.JUPITER_API_BASE_URL = getattr(
            self._provider, "base_url", config.JUPITER_API_BASE_URL
        )

        self._http = http_client or JupiterHttpClient(
            config, metrics, self._provider.base_url, self._provider.headers
        )
        self.http_client = self._http.client
        self._rpc_pool = rpc_pool or RpcClientPool(config)
        self._decimals_cache = decimals_cache or TokenDecimalsCache()
        self._error_decoder = ProgramErrorDecoder()
        self._jito = jito_adapter or JitoAdapter(config)
        self._tx_sender = tx_sender or TransactionSender(
            config, wallet, self._rpc_pool, self._jito, self._error_decoder, metrics
        )
        self._quote_service = quote_service or JupiterQuoteService(
            config, self._http, metrics
        )
        self._direct = direct_executor or DirectSwapExecutor(
            config,
            wallet,
            self._rpc_pool,
            self._decimals_cache,
            self._tx_sender,
            metrics,
        )

        self._log_best_effort(
            self.logger.info,
            f"TradeExecutor initialized with provider: {self._provider.__class__.__name__}, base_url: {self.config.JUPITER_API_BASE_URL}",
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
    def wallet(self) -> "Keypair":
        return self._wallet

    @property
    def rpc_client(self) -> "AsyncClient":
        return self._rpc_pool.current

    @rpc_client.setter
    def rpc_client(self, client: Any) -> None:
        self._rpc_pool.set_override(client)

    @rpc_client.deleter
    def rpc_client(self) -> None:
        self._rpc_pool.clear_override()

    @property
    def rpc_pool(self) -> RpcClientPool:
        """Expose the shared RPC pool for critical read failover paths."""
        return self._rpc_pool

    @property
    def rpc_endpoints(self) -> list[str]:
        return self._rpc_pool._endpoints

    @property
    def rpc_clients(self) -> list:
        return self._rpc_pool._clients

    def switch_rpc_endpoint(self, index: int) -> None:
        """Promote a specific RPC endpoint to be the active runtime client."""
        self._rpc_pool.switch_to_index(index)

    def set_price_oracle(self, price_oracle: "PriceOracle") -> None:
        self._jito.set_price_oracle(price_oracle)
        self._log_best_effort(
            self.logger.debug, "PriceOracle set for Jito tip calculations"
        )

    def is_jito_available(self) -> bool:
        return self._jito.is_available()

    async def get_pumpswap_cashback_balance_lamports(self) -> int:
        """Return unclaimed PumpSwap AMM cashback for the trading wallet."""
        return await self._direct.get_pumpswap_cashback_balance_lamports()

    async def claim_pumpswap_cashback(
        self,
        *,
        min_lamports: int = 1,
        unwrap_to_sol: bool = False,
        tx_sig_hook: Callable[[str], Awaitable[None]] | None = None,
    ) -> CashbackClaimReceipt | None:
        """Claim accumulated PumpSwap AMM cashback through the direct executor."""
        return await self._direct.claim_pumpswap_cashback(
            min_lamports=min_lamports,
            unwrap_to_sol=unwrap_to_sol,
            tx_sig_hook=tx_sig_hook,
        )

    async def buy(
        self,
        *,
        input_mint: str,
        output_mint: str,
        qty_usd: Decimal,
        slippage_bps: int,
        attempt: int = 0,
        pool_address: Optional[str] = None,
        program_id: Optional[str] = None,
        tx_sig_hook: Callable[[str], Awaitable[None]] | None = None,
    ) -> TradeReceipt:
        if self.config.SWAP_PROVIDER == "direct":
            return await self._execute_direct_buy(
                input_mint,
                output_mint,
                qty_usd,
                slippage_bps,
                attempt,
                pool_address,
                program_id,
                tx_sig_hook,
            )

        input_lamports = int(
            qty_usd * (Decimal(10) ** self._get_usd_like_decimals(input_mint))
        )
        t0 = time.perf_counter()
        receipt = await self._execute_swap(
            input_mint=input_mint,
            output_mint=output_mint,
            amount_lamports=input_lamports,
            slippage_bps=slippage_bps,
            attempt=attempt,
            tx_sig_hook=tx_sig_hook,
        )
        self._record_latency("buy", t0)
        return receipt

    async def buy_with_sol(
        self,
        *,
        output_mint: str,
        sol_lamports: int,
        sol_price_usd: Decimal,
        fx_estimated: bool,
        pool_address: str,
        program_id: str,
        slippage_bps: int,
        attempt: int = 0,
        tx_sig_hook: Callable[[str], Awaitable[None]] | None = None,
    ) -> TradeReceipt:
        if not program_id:
            raise ConfigurationError("SOL direct swap buy requires program_id")
        if not pool_address:
            raise ConfigurationError("SOL direct swap buy requires pool_address")
        if not self._direct.is_supported(program_id):
            from helios.trading.direct_swap import UnsupportedAMMError

            raise UnsupportedAMMError(
                f"Direct swap does not support program_id={program_id}"
            )

        return await self._direct.execute(
            pool_address=pool_address,
            program_id=program_id,
            input_mint=WSOL_MINT_ADDRESS,
            output_mint=output_mint,
            amount=sol_lamports,
            sol_price_usd=sol_price_usd,
            fx_estimated=fx_estimated,
            slippage_bps=slippage_bps,
            attempt=attempt,
            tx_sig_hook=tx_sig_hook,
        )

    async def sell(
        self,
        *,
        input_mint: str,
        output_mint: str,
        qty_token: int,
        slippage_bps: int,
        attempt: int = 0,
        pool_address: Optional[str] = None,
        program_id: Optional[str] = None,
    ) -> TradeReceipt:
        if self.config.SWAP_PROVIDER == "direct":
            return await self._execute_direct_sell(
                input_mint,
                output_mint,
                qty_token,
                slippage_bps,
                attempt,
                pool_address,
                program_id,
            )

        t0 = time.perf_counter()
        receipt = await self._execute_swap(
            input_mint=input_mint,
            output_mint=output_mint,
            amount_lamports=qty_token,
            slippage_bps=slippage_bps,
            attempt=attempt,
        )
        self._record_latency("sell", t0)
        return receipt

    async def sell_to_sol(
        self,
        *,
        input_mint: str,
        qty_token: int,
        slippage_bps: int,
        attempt: int = 0,
        pool_address: Optional[str] = None,
        program_id: Optional[str] = None,
        sol_price_usd: Decimal | None = None,
        fx_estimated: bool = False,
    ) -> TradeReceipt:
        t0 = time.perf_counter()
        if getattr(self.config, "SOL_QUOTED_TRADING_USE_DIRECT_EXITS", False):
            receipt = await self._execute_direct_sell(
                input_mint,
                WSOL_MINT_ADDRESS,
                qty_token,
                slippage_bps,
                attempt,
                pool_address,
                program_id,
                sol_price_usd,
                fx_estimated,
            )
        else:
            receipt = await self._execute_swap(
                input_mint=input_mint,
                output_mint=WSOL_MINT_ADDRESS,
                amount_lamports=qty_token,
                slippage_bps=slippage_bps,
                attempt=attempt,
            )
        self._record_latency("sell_sol", t0)
        return receipt

    async def swap_usd(
        self,
        *,
        input_mint: str,
        output_mint: str,
        qty_usd: Decimal,
        slippage_bps: int,
        attempt: int = 0,
        tx_sig_hook: Callable[[str], Awaitable[None]] | None = None,
    ) -> TradeReceipt:
        """Execute an off-hot-path USD-sized maintenance swap via the aggregator."""
        input_lamports = int(
            qty_usd * (Decimal(10) ** self._get_usd_like_decimals(input_mint))
        )
        t0 = time.perf_counter()
        receipt = await self._execute_swap(
            input_mint=input_mint,
            output_mint=output_mint,
            amount_lamports=input_lamports,
            slippage_bps=slippage_bps,
            attempt=attempt,
            tx_sig_hook=tx_sig_hook,
        )
        self._record_latency("swap_usd", t0)
        return receipt

    async def swap_lamports(
        self,
        *,
        input_mint: str,
        output_mint: str,
        qty_lamports: int,
        slippage_bps: int,
        attempt: int = 0,
        tx_sig_hook: Callable[[str], Awaitable[None]] | None = None,
    ) -> TradeReceipt:
        """Execute an off-hot-path lamport-sized maintenance swap via the aggregator."""
        t0 = time.perf_counter()
        receipt = await self._execute_swap(
            input_mint=input_mint,
            output_mint=output_mint,
            amount_lamports=qty_lamports,
            slippage_bps=slippage_bps,
            attempt=attempt,
            tx_sig_hook=tx_sig_hook,
        )
        self._record_latency("swap_lamports", t0)
        return receipt

    async def probe_entry_route(
        self,
        *,
        input_mint: str,
        output_mint: str,
        qty_usd: Decimal,
        pool_address: Optional[str] = None,
        program_id: Optional[str] = None,
        slippage_bps: int = MAX_SLIPPAGE_BPS,
    ) -> RouteProbeResult:
        """Verify a live entry-shaped route without sending a transaction."""
        if self.config.SWAP_PROVIDER == "direct":
            if not pool_address or not program_id:
                raise ConfigurationError(
                    "Direct startup entry probe requires pool_address and program_id."
                )
            input_lamports = int(
                qty_usd * (Decimal(10) ** self._get_usd_like_decimals(input_mint))
            )
            return await self._direct.probe_route(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=input_mint,
                output_mint=output_mint,
                amount=input_lamports,
                slippage_bps=slippage_bps,
            )

        return await self.probe_aggregated_usd_route(
            input_mint=input_mint,
            output_mint=output_mint,
            qty_usd=qty_usd,
            slippage_bps=slippage_bps,
        )

    async def probe_exit_route(
        self,
        *,
        input_mint: str,
        output_mint: str,
        amount_lamports: int,
        pool_address: Optional[str] = None,
        program_id: Optional[str] = None,
        slippage_bps: int = MAX_SLIPPAGE_BPS,
    ) -> RouteProbeResult:
        """Verify a live exit-shaped route without sending a transaction."""
        if self.config.SWAP_PROVIDER == "direct":
            if not pool_address or not program_id:
                raise ConfigurationError(
                    "Direct startup exit probe requires pool_address and program_id."
                )
            return await self._direct.probe_route(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=input_mint,
                output_mint=output_mint,
                amount=amount_lamports,
                slippage_bps=slippage_bps,
            )

        return await self.probe_aggregated_route(
            input_mint=input_mint,
            output_mint=output_mint,
            amount_lamports=amount_lamports,
            slippage_bps=slippage_bps,
        )

    async def probe_aggregated_usd_route(
        self,
        *,
        input_mint: str,
        output_mint: str,
        qty_usd: Decimal,
        slippage_bps: int = MAX_SLIPPAGE_BPS,
    ) -> RouteProbeResult:
        """Verify an aggregated USD-sized route can quote and build."""
        input_lamports = int(
            qty_usd * (Decimal(10) ** self._get_usd_like_decimals(input_mint))
        )
        return await self.probe_aggregated_route(
            input_mint=input_mint,
            output_mint=output_mint,
            amount_lamports=input_lamports,
            slippage_bps=slippage_bps,
        )

    async def probe_aggregated_route(
        self,
        *,
        input_mint: str,
        output_mint: str,
        amount_lamports: int,
        slippage_bps: int = MAX_SLIPPAGE_BPS,
    ) -> RouteProbeResult:
        """Verify an aggregated route can quote and build without sending."""
        quote_response = await self._quote_service.get_quote(
            input_mint,
            output_mint,
            amount_lamports,
            slippage_bps,
        )
        quoted_slippage_bps = quote_response.get("slippageBps", slippage_bps)
        if quoted_slippage_bps > slippage_bps:
            raise SlippageError(
                f"Quoted slippage {quoted_slippage_bps}bps exceeds max of {slippage_bps}bps."
            )

        await self._check_dust(quote_response, output_mint)
        await self._quote_service.build_swap_transaction(
            quote_response,
            str(self._wallet.pubkey()),
        )
        return self._build_probe_result(quote_response)

    async def close(self) -> None:
        await self._http.close()
        await self._rpc_pool.close_all()

    async def _execute_direct_buy(
        self,
        input_mint: str,
        output_mint: str,
        qty_usd: Decimal,
        slippage_bps: int,
        attempt: int,
        pool_address: Optional[str],
        program_id: Optional[str],
        tx_sig_hook: Callable[[str], Awaitable[None]] | None,
    ) -> TradeReceipt:
        if not program_id:
            raise ConfigurationError(
                "Direct swap requires program_id but none provided"
            )
        if not pool_address:
            raise ConfigurationError(
                "Direct swap requires pool_address but none provided"
            )
        if not self._direct.is_supported(program_id):
            from helios.trading.direct_swap import UnsupportedAMMError

            raise UnsupportedAMMError(
                f"Direct swap enabled but {program_id} not supported"
            )

        return await self._direct.execute(
            pool_address=pool_address,
            program_id=program_id,
            input_mint=input_mint,
            output_mint=output_mint,
            amount=int(
                qty_usd * (Decimal(10) ** self._get_usd_like_decimals(input_mint))
            ),
            slippage_bps=slippage_bps,
            attempt=attempt,
            tx_sig_hook=tx_sig_hook,
        )

    async def _execute_direct_sell(
        self,
        input_mint: str,
        output_mint: str,
        qty_token: int,
        slippage_bps: int,
        attempt: int,
        pool_address: Optional[str],
        program_id: Optional[str],
        sol_price_usd: Decimal | None = None,
        fx_estimated: bool = False,
    ) -> TradeReceipt:
        if not program_id:
            raise ConfigurationError(
                "Direct swap requires program_id but none provided"
            )
        if not pool_address:
            raise ConfigurationError(
                "Direct swap requires pool_address but none provided"
            )
        if not self._direct.is_supported(program_id):
            from helios.trading.direct_swap import UnsupportedAMMError

            raise UnsupportedAMMError(
                f"Direct swap enabled but {program_id} not supported"
            )

        return await self._direct.execute(
            pool_address=pool_address,
            program_id=program_id,
            input_mint=input_mint,
            output_mint=output_mint,
            amount=qty_token,
            sol_price_usd=sol_price_usd,
            fx_estimated=fx_estimated,
            slippage_bps=slippage_bps,
            attempt=attempt,
        )

    async def _execute_swap(
        self,
        input_mint: str,
        output_mint: str,
        amount_lamports: int,
        slippage_bps: int,
        attempt: int = 0,
        tx_sig_hook: Callable[[str], Awaitable[None]] | None = None,
    ) -> TradeReceipt:
        """Core internal method to perform a swap via Jupiter.

        Executor error metrics are best-effort and must not override the
        public exception contract.
        """
        try:
            quote_response = await self._quote_service.get_quote(
                input_mint, output_mint, amount_lamports, slippage_bps
            )

            quoted_slippage_bps = quote_response.get("slippageBps", slippage_bps)
            if quoted_slippage_bps > slippage_bps:
                raise SlippageError(
                    f"Quoted slippage {quoted_slippage_bps}bps exceeds max of {slippage_bps}bps."
                )

            await self._check_dust(quote_response, output_mint)

            swap_tx_str = await self._quote_service.build_swap_transaction(
                quote_response, str(self._wallet.pubkey())
            )

            trade_value_usd, sol_price_usd = await self._calculate_trade_value_usd(
                input_mint, output_mint, amount_lamports, quote_response
            )

            (
                tx_sig,
                slot,
                block_time,
                fee_from_meta,
            ) = await self._tx_sender.send_and_confirm(
                swap_tx_str,
                trade_value_usd=trade_value_usd,
                sol_price_usd=sol_price_usd,
                attempt=attempt,
                tx_sig_hook=tx_sig_hook,
            )

            return await self._build_receipt(
                tx_sig,
                quote_response,
                input_mint,
                output_mint,
                quoted_slippage_bps,
                slot,
                block_time,
                fee_from_meta,
            )

        # Error metrics are observability only; preserve the caller-facing contract.
        except ApiError:
            await self._record_executor_error_best_effort("api_failure")
            raise
        except SlippageError:
            await self._record_executor_error_best_effort("slippage")
            raise
        except TransactionFailedError:
            await self._record_executor_error_best_effort("tx_failed")
            raise
        except DustTradeError:
            # DustTradeError was silent in legacy - no metric recorded
            raise
        except ExecutorError:
            raise
        except Exception as e:
            await self._record_executor_error_best_effort("unexpected")
            raise ExecutorError(f"Unexpected swap execution error: {e}") from e

    async def _record_executor_error_best_effort(self, error_type: str) -> None:
        """Record executor error metrics without changing control flow."""
        try:
            await self.metrics.increment_executor_errors(error_type=error_type)
        except Exception as metric_exc:
            self._log_best_effort(
                self.logger.warning,
                "Failed to record executor error metric %s: %s",
                error_type,
                metric_exc,
            )

    async def _check_dust(self, quote_response: dict, output_mint: str) -> None:
        if not getattr(self.config, "DUST_GUARD_ENABLED", False):
            return
        try:
            out_amount_str = str(quote_response.get("outAmount", "0"))
            if out_amount_str.isdigit():
                out_decimals = await self._decimals_cache.get_or_fetch(
                    output_mint, self._rpc_pool
                )
                qty_out_est = int(out_amount_str) / (10**out_decimals)
                dust_floor = float(getattr(self.config, "DUST_MIN_OUT_TOKENS", 0.0))
                if qty_out_est <= dust_floor:
                    raise DustTradeError(f"Quoted out={qty_out_est:g} <= dust floor")
        except DustTradeError:
            raise
        except Exception as e:
            self._log_best_effort(self.logger.debug, f"Dust guard check skipped: {e}")

    async def _calculate_trade_value_usd(
        self,
        input_mint: str,
        output_mint: str,
        amount_lamports: int,
        quote_response: dict,
    ) -> tuple[Decimal, Decimal | None]:
        """Return the trade's USD value for the Jito tip cap and the SOL price used.

        A stable leg is its own USD value, and no SOL price is returned. A WSOL
        leg is valued at the SOL price the Jito adapter sizes tips with; the
        caller passes that same price to the sender, so the tip cap is the SOL
        amount times JITO_MAX_TIP_PCT whatever the price's accuracy. Without
        Jito configured the value is unused, so a WSOL leg returns 0 and no
        price is looked up.
        """
        if self._is_usd_like_mint(input_mint):
            input_decimals = self._get_usd_like_decimals(input_mint)
            return Decimal(amount_lamports) / (Decimal(10) ** input_decimals), None

        if self._is_usd_like_mint(output_mint):
            out_amount_str = quote_response.get("outAmount", "0")
            output_decimals = self._get_usd_like_decimals(output_mint)
            return (
                (
                    Decimal(out_amount_str) / (Decimal(10) ** output_decimals)
                    if out_amount_str
                    else Decimal("0")
                ),
                None,
            )

        if WSOL_MINT_ADDRESS in (input_mint, output_mint):
            if not self._jito.is_configured:
                return Decimal("0"), None
            if input_mint == WSOL_MINT_ADDRESS:
                sol_raw = str(amount_lamports)
            else:
                sol_raw = str(quote_response.get("outAmount", "0") or "0")
            sol_amount = Decimal(sol_raw) / (Decimal(10) ** SOL_DECIMALS)
            sol_price_usd = await self._jito.get_effective_sol_price()
            return sol_amount * sol_price_usd, sol_price_usd

        return Decimal("0"), None

    async def _build_receipt(
        self,
        tx_sig: str,
        quote_response: dict,
        input_mint: str,
        output_mint: str,
        slippage_bps: int,
        slot: Optional[int],
        block_time: Optional[int],
        fee_from_meta: Optional[int],
    ) -> TradeReceipt:
        # TODO(deferred): We intentionally do not compare quote amounts to
        # on-chain settled token deltas here. The current transaction sender
        # only surfaces (tx_sig, slot, block_time, fee) from confirmation and
        # does not expose pre/post token balance metadata. The obvious fallback
        # would be an extra ``get_transaction`` RPC call for every trade, but
        # that was explicitly rejected for the hot path in WS2 because it adds
        # per-trade latency. Revisit only if the sender starts returning
        # balance metadata cheaply, or if production quote-vs-chain drift makes
        # this worth the extra complexity. This is a deferred improvement, not
        # a known correctness bug; startup reconciliation from ``pending_tx_sig``
        # remains the recovery net if on-chain reality diverges from the quote.
        in_amount_str = quote_response.get("inAmount", "0")
        out_amount_str = quote_response.get("outAmount", "0")

        in_decimals = await self._decimals_cache.get_or_fetch(
            input_mint, self._rpc_pool
        )
        out_decimals = await self._decimals_cache.get_or_fetch(
            output_mint, self._rpc_pool
        )

        qty_in_dec = (
            Decimal(in_amount_str) / (Decimal(10) ** in_decimals)
            if in_amount_str
            else Decimal("0")
        )
        qty_out_dec = (
            Decimal(out_amount_str) / (Decimal(10) ** out_decimals)
            if out_amount_str
            else Decimal("0")
        )

        if self._is_usd_like_mint(input_mint):
            price_dec = qty_in_dec / qty_out_dec if qty_out_dec > 0 else Decimal("0")
        elif self._is_usd_like_mint(output_mint):
            price_dec = qty_out_dec / qty_in_dec if qty_in_dec > 0 else Decimal("0")
        else:
            price_dec = qty_out_dec / qty_in_dec if qty_in_dec > 0 else Decimal("0")

        qty_in = qty_in_dec
        qty_out = qty_out_dec
        price_usd = price_dec

        fee_lamports = (
            int(fee_from_meta)
            if isinstance(fee_from_meta, (int, float))
            else int(self.config.PRIORITY_FEE_MAX_LAMPORTS)
        )

        return TradeReceipt(
            tx_sig=tx_sig,
            price_usd=price_usd,
            qty_in=qty_in,
            qty_out=qty_out,
            fee_lamports=fee_lamports,
            input_mint=input_mint,
            output_mint=output_mint,
            slippage_bps=slippage_bps,
            slot=slot,
            block_time=block_time,
        )

    def _record_latency(self, op: str, t0: float) -> None:
        try:
            if self.metrics and hasattr(self.metrics, "h_executor_latency"):
                self.metrics.h_executor_latency.labels(op=op).observe(
                    max(0.0, time.perf_counter() - t0)
                )
        except Exception:
            pass

    def _cycle_rpc_client(self) -> None:
        self._rpc_pool.cycle()

    def _is_usd_like_mint(self, mint: str) -> bool:
        """Return whether the mint is an enabled stable settlement rail."""
        enabled_stable_mints = tuple(
            getattr(
                self.config, "ENABLED_STABLE_SETTLEMENT_MINTS", (USDC_MINT_ADDRESS,)
            )
        )
        return mint in enabled_stable_mints

    def _build_probe_result(
        self, quote_response: dict[str, object]
    ) -> RouteProbeResult:
        """Return validated raw input/output amounts from a quote/build probe."""
        in_amount = self._parse_probe_amount(quote_response.get("inAmount"), "inAmount")
        out_amount = self._parse_probe_amount(
            quote_response.get("outAmount"), "outAmount"
        )
        return {
            "in_amount_lamports": in_amount,
            "out_amount_lamports": out_amount,
        }

    def _parse_probe_amount(self, amount_value: object, field_name: str) -> int:
        """Parse a probe amount field and reject empty or non-positive values."""
        if isinstance(amount_value, int):
            amount = amount_value
        else:
            amount_text = str(amount_value or "")
            if not amount_text.isdigit():
                raise ConfigurationError(
                    f"Route probe returned invalid {field_name}={amount_value!r}."
                )
            amount = int(amount_text)

        if amount <= 0:
            raise ConfigurationError(
                f"Route probe returned non-positive {field_name}={amount}."
            )
        return amount

    def _get_usd_like_decimals(self, mint: str) -> int:
        """Return canonical decimals for supported stable settlement rails."""
        if mint == USDC_MINT_ADDRESS:
            return USDC_DECIMALS
        if mint == USD1_MINT_ADDRESS:
            return USD1_DECIMALS
        raise ConfigurationError(f"Unsupported stable settlement mint: {mint}")


# Backward compatibility alias
JupiterExecutor = TradeExecutor
