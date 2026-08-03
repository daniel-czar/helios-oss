# helios/trading/executor/transaction_sender.py
"""Transaction submission and confirmation service."""

import asyncio
import base64
import logging
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Optional, Tuple

import httpx
from solana.rpc.commitment import Finalized
from solana.rpc.core import RPCException
from solana.rpc.types import TxOpts
from solders.transaction import VersionedTransaction

from helios.constants import (
    JUPITER_PERMANENT_PROGRAM_ERRORS,
    JUPITER_SLIPPAGE_ERROR_CODES,
)

from .types import (
    TransactionFailedError,
    TransactionConfirmationTimeoutError,
    SlippageOnchainError,
    PermanentProgramError,
)

if TYPE_CHECKING:
    from helios.config import AppConfig
    from helios.trading.metrics import TradingMetricsManager
    from solders.keypair import Keypair
    from .rpc_pool import RpcClientPool
    from .jito_adapter import JitoAdapter
    from .error_decoder import ProgramErrorDecoder


class TransactionSender:
    """Service for sending and confirming transactions on Solana."""

    def __init__(
        self,
        config: "AppConfig",
        wallet: "Keypair",
        rpc_pool: "RpcClientPool",
        jito_adapter: "JitoAdapter",
        error_decoder: "ProgramErrorDecoder",
        metrics: "TradingMetricsManager",
    ) -> None:
        self._config = config
        self._wallet = wallet
        self._rpc_pool = rpc_pool
        self._jito = jito_adapter
        self._error_decoder = error_decoder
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

    @property
    def wallet(self) -> "Keypair":
        return self._wallet

    async def send_and_confirm(
        self,
        swap_tx_str: str,
        trade_value_usd: Optional[Decimal] = None,
        sol_price_usd: Decimal | float | None = None,
        attempt: int = 0,
        tx_sig_hook: Callable[[str], Awaitable[None]] | None = None,
    ) -> Tuple[str, Optional[int], Optional[int], Optional[int]]:
        """Send a versioned transaction and wait for confirmation."""
        tx_sig: Optional[str] = None
        fallback_reason: Optional[str] = None

        tx_sig, fallback_reason = await self._try_jito_send(
            swap_tx_str, trade_value_usd, sol_price_usd, attempt
        )

        if tx_sig is None:
            tx_sig = await self._send_via_rpc(swap_tx_str)
            if fallback_reason:
                self._jito.record_fallback(fallback_reason)

        tx_sig_str = str(tx_sig)
        if tx_sig_hook is not None:
            await tx_sig_hook(tx_sig_str)
        return await self._confirm_transaction(tx_sig_str)

    async def _try_jito_send(
        self,
        swap_tx_str: str,
        trade_value_usd: Optional[Decimal],
        sol_price_usd: Decimal | float | None,
        attempt: int,
    ) -> Tuple[Optional[str], Optional[str]]:
        from .jito_adapter import (
            JitoCircuitOpenError,
            SenderError,
            TransactionTooLargeError,
        )

        jito_available = self._jito.is_available()
        jito_configured = self._jito.is_configured

        if not jito_available or trade_value_usd is None:
            if not jito_configured or trade_value_usd is None:
                return None, "disabled"
            elif not jito_available:
                return None, "circuit_open"
            return None, None

        effective_sol_price: Optional[Decimal] = None
        if sol_price_usd is not None:
            effective_sol_price = Decimal(str(sol_price_usd))
        else:
            effective_sol_price = await self._jito.get_effective_sol_price()

        try:
            tx_sig_str, tip_paid = await self._jito.send(
                swap_tx_b64=swap_tx_str,
                wallet=self._wallet,
                trade_value_usd=trade_value_usd,
                sol_price_usd=effective_sol_price,
                attempt=attempt,
            )
            return tx_sig_str, None
        except JitoCircuitOpenError as e:
            self._log_best_effort(
                self._logger.warning,
                f"Jito circuit breaker open: {e}. Falling back to RPC.",
            )
            return None, "circuit_open"
        except (SenderError, TransactionTooLargeError) as e:
            self._log_best_effort(
                self._logger.warning, f"Jito send failed: {e}. Falling back to RPC."
            )
            if isinstance(e, TransactionTooLargeError):
                return None, "too_large"
            return None, "sender_error"
        except Exception as e:
            self._log_best_effort(
                self._logger.error, f"Unexpected Jito error: {e}. Falling back to RPC."
            )
            return None, "sender_error"

    async def _send_via_rpc(self, swap_tx_str: str) -> str:
        raw_tx = base64.b64decode(swap_tx_str)
        swap_tx = VersionedTransaction.from_bytes(raw_tx)

        try:
            signed_tx = VersionedTransaction(swap_tx.message, [self._wallet])
        except TypeError:
            message_bytes = bytes(swap_tx.message)
            signature = self._wallet.sign_message(message_bytes)
            signed_tx = VersionedTransaction(swap_tx.message, [signature])

        tx_bytes = bytes(signed_tx)
        tx_sig = None

        for _ in range(len(self._rpc_pool)):
            try:
                opts = TxOpts(skip_preflight=True, preflight_commitment=Finalized)
                tx_receipt = await self._rpc_pool.current.send_raw_transaction(
                    tx_bytes, opts=opts
                )
                tx_sig = tx_receipt.value
                self._log_best_effort(
                    self._logger.info,
                    f"Transaction sent via {self._rpc_pool.current_endpoint_label}: {tx_sig}",
                )
                break
            except (RPCException, httpx.RequestError) as e:
                self._log_best_effort(
                    self._logger.warning,
                    f"Failed to send via {self._rpc_pool.current_endpoint_label}: {e}. Cycling.",
                )
                self._rpc_pool.cycle()

        if not tx_sig:
            raise TransactionFailedError(
                "Failed to send transaction after trying all RPC endpoints."
            )
        return str(tx_sig)

    async def _confirm_transaction(
        self, tx_sig_str: str
    ) -> Tuple[str, Optional[int], Optional[int], Optional[int]]:
        start_time = time.time()
        timeout = 90

        while True:
            elapsed = time.time() - start_time
            if elapsed >= timeout:
                break

            try:
                result = await self._check_status(tx_sig_str)
                if result is not None:
                    return result
            except (RPCException, httpx.RequestError) as e:
                self._log_best_effort(
                    self._logger.warning,
                    f"Confirmation check failed: {e}. Cycling RPC.",
                )
                self._rpc_pool.cycle()

            if elapsed > 20:
                result = await self._probe_all_rpcs(tx_sig_str)
                if result is not None:
                    return result

            await asyncio.sleep(2)

        raise TransactionConfirmationTimeoutError(
            f"Transaction {tx_sig_str} confirmation timed out after {timeout}s."
        )

    async def _check_status(
        self, tx_sig_str: str
    ) -> Optional[Tuple[str, Optional[int], Optional[int], Optional[int]]]:
        rpc_client = self._rpc_pool.current

        try:
            from solders.signature import Signature

            status_resp = await rpc_client.get_signature_statuses(
                [Signature.from_string(tx_sig_str)], search_transaction_history=True
            )
        except (TypeError, ValueError):
            status_resp = await rpc_client.get_signature_statuses(
                [tx_sig_str], search_transaction_history=True
            )

        status = status_resp.value[0] if status_resp.value else None
        if not status:
            return None

        if status.err:
            await self._handle_error(tx_sig_str, status.err)

        if self._is_confirmed(status):
            return await self._fetch_details(tx_sig_str, status)
        return None

    async def _handle_error(self, tx_sig_str: str, err: Any) -> None:
        code, err_text = await self._error_decoder.decode(
            tx_sig_str, err, self._rpc_pool.current
        )

        if code is not None:
            try:
                _cfg_slip = getattr(
                    self._config,
                    "JUPITER_SLIPPAGE_ERROR_CODES",
                    JUPITER_SLIPPAGE_ERROR_CODES,
                )
                slippage_codes = {int(x) for x in _cfg_slip}
            except Exception:
                slippage_codes = {int(x) for x in JUPITER_SLIPPAGE_ERROR_CODES}

            if code in slippage_codes:
                await self._record_executor_error_best_effort(f"slippage_error_{code}")
                raise SlippageOnchainError(
                    f"On-chain slippage error {code}: {err_text}",
                    code=code,
                    program="Jupiter",
                )

            try:
                _cfg_perm = getattr(
                    self._config,
                    "JUPITER_PERMANENT_PROGRAM_ERRORS",
                    JUPITER_PERMANENT_PROGRAM_ERRORS,
                )
                permanent_codes = {int(x) for x in _cfg_perm}
            except Exception:
                permanent_codes = {int(x) for x in JUPITER_PERMANENT_PROGRAM_ERRORS}

            if code in permanent_codes:
                await self._record_executor_error_best_effort(
                    f"program_error_permanent_{code}"
                )
                raise PermanentProgramError(
                    f"Permanent program error {code}: {err_text}",
                    code=code,
                    program="Jupiter",
                )

        raise TransactionFailedError(f"Transaction {tx_sig_str} failed on-chain: {err}")

    async def _record_executor_error_best_effort(self, error_type: str) -> None:
        """Record sender error metrics without changing control flow."""
        if not self._metrics:
            return

        try:
            await self._metrics.increment_executor_errors(error_type)
        except Exception as metric_exc:
            self._log_best_effort(
                self._logger.warning,
                "Failed to record executor error metric %s: %s",
                error_type,
                metric_exc,
            )

    def _is_confirmed(self, status: Any) -> bool:
        cs_raw = getattr(status, "confirmation_status", None)
        cs = (getattr(cs_raw, "name", None) or str(cs_raw)).lower() if cs_raw else None
        confirmations = getattr(status, "confirmations", None)
        slot = getattr(status, "slot", None)

        is_finalized_via_null = confirmations is None and slot is not None
        is_confirmed_via_count = isinstance(confirmations, int) and confirmations >= 1
        return (
            (cs in ("confirmed", "finalized"))
            or is_finalized_via_null
            or is_confirmed_via_count
        )

    async def _fetch_details(
        self, tx_sig_str: str, status: Any
    ) -> Tuple[str, Optional[int], Optional[int], Optional[int]]:
        cs_raw = getattr(status, "confirmation_status", None)
        cs = (getattr(cs_raw, "name", None) or str(cs_raw)).lower() if cs_raw else None
        confirmations = getattr(status, "confirmations", None)
        slot = getattr(status, "slot", None)
        is_finalized_via_null = confirmations is None and slot is not None

        resolved = (
            "finalized"
            if (cs == "finalized" or is_finalized_via_null)
            else (cs or "confirmed")
        )
        self._log_best_effort(
            self._logger.info,
            f"Transaction {tx_sig_str} confirmed ({resolved}) via {self._rpc_pool.current_endpoint_label}",
        )

        try:
            tx_response = await self._rpc_pool.current.get_transaction(
                tx_sig_str,
                encoding="json",
                commitment=Finalized,
                max_supported_transaction_version=0,
            )
            if getattr(tx_response, "value", None):
                slot_value = tx_response.value.slot
                block_time_value = await self._resolve_block_time(
                    self._rpc_pool.current,
                    slot_value,
                    tx_response.value.block_time,
                    tx_sig_str,
                )
                fee_val = self._extract_fee(tx_response.value)
                if fee_val is None:
                    probe_result = await self._probe_all_rpcs(tx_sig_str)
                    raw_fee_val = await self._probe_raw_fee_across_rpcs(
                        tx_sig_str,
                        attempts=10,
                        retry_delay_seconds=1.0,
                    )
                    if probe_result is not None:
                        return (
                            tx_sig_str,
                            (
                                probe_result[1]
                                if probe_result[1] is not None
                                else slot_value
                            ),
                            (
                                probe_result[2]
                                if probe_result[2] is not None
                                else block_time_value
                            ),
                            (
                                probe_result[3]
                                if probe_result[3] is not None
                                else raw_fee_val
                            ),
                        )
                    if raw_fee_val is not None:
                        fee_val = raw_fee_val
                return (
                    tx_sig_str,
                    slot_value,
                    block_time_value,
                    fee_val,
                )
        except Exception as e:
            self._log_best_effort(
                self._logger.debug, f"get_transaction failed for {tx_sig_str}: {e}"
            )

        probe_result = await self._probe_all_rpcs(tx_sig_str)
        if probe_result is not None:
            raw_fee_val = (
                probe_result[3]
                if probe_result[3] is not None
                else await self._probe_raw_fee_across_rpcs(
                    tx_sig_str,
                    attempts=10,
                    retry_delay_seconds=1.0,
                )
            )
            return (
                tx_sig_str,
                probe_result[1],
                probe_result[2],
                raw_fee_val,
            )

        block_time_value = await self._resolve_block_time(
            self._rpc_pool.current,
            slot,
            None,
            tx_sig_str,
        )
        raw_fee_val = await self._probe_raw_fee_across_rpcs(
            tx_sig_str,
            attempts=10,
            retry_delay_seconds=1.0,
        )
        return tx_sig_str, slot, block_time_value, raw_fee_val

    async def _resolve_block_time(
        self,
        rpc_client: Any,
        slot: Optional[int],
        block_time: Any,
        tx_sig_str: str,
    ) -> Optional[int]:
        """Return a normalized block_time, backfilling from slot when needed."""
        try:
            if block_time is not None:
                return int(block_time)
        except (TypeError, ValueError):
            pass

        if slot is None:
            return None

        try:
            block_time_resp = await rpc_client.get_block_time(int(slot))
            resolved = getattr(block_time_resp, "value", None)
            return int(resolved) if resolved is not None else None
        except Exception as e:
            self._log_best_effort(
                self._logger.debug,
                "get_block_time failed for %s at slot %s: %s",
                tx_sig_str,
                slot,
                e,
            )
            return None

    async def _probe_raw_fee_across_rpcs(
        self,
        tx_sig_str: str,
        *,
        attempts: int = 1,
        retry_delay_seconds: float = 0.0,
    ) -> Optional[int]:
        """Return ``meta.fee`` from raw JSON-RPC when solders metadata omits it."""
        normalized_attempts = max(1, int(attempts))
        for attempt_idx in range(normalized_attempts):
            for idx in range(len(self._rpc_pool)):
                endpoint = self._rpc_pool.get_endpoint_at_index(idx)
                fee = await self._fetch_fee_via_raw_rpc(endpoint, tx_sig_str)
                if fee is not None:
                    return fee
            if retry_delay_seconds > 0 and attempt_idx < normalized_attempts - 1:
                await asyncio.sleep(retry_delay_seconds)
        return None

    async def _fetch_fee_via_raw_rpc(
        self, endpoint: str, tx_sig_str: str
    ) -> Optional[int]:
        """Fetch ``meta.fee`` via a raw ``getTransaction`` request."""
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getTransaction",
            "params": [
                tx_sig_str,
                {
                    "encoding": "json",
                    "maxSupportedTransactionVersion": 0,
                    "commitment": "finalized",
                },
            ],
        }
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                response = await client.post(endpoint, json=payload)
                response.raise_for_status()
            result = response.json().get("result")
            if not isinstance(result, dict):
                return None
            meta = result.get("meta")
            if not isinstance(meta, dict):
                return None
            fee_value = meta.get("fee")
            return int(fee_value) if fee_value is not None else None
        except Exception as e:
            self._log_best_effort(
                self._logger.debug,
                "raw getTransaction fee lookup failed for %s via %s: %s",
                tx_sig_str,
                endpoint,
                e,
            )
            return None

    def _extract_fee(self, tx_value: Any) -> Optional[int]:
        meta = getattr(tx_value, "meta", None)
        if meta is None:
            return None
        fee_val = getattr(meta, "fee", None)
        if fee_val is None and hasattr(meta, "get"):
            try:
                fee_val = meta.get("fee")
            except Exception:
                pass
        return fee_val

    async def _probe_all_rpcs(
        self, tx_sig_str: str
    ) -> Optional[Tuple[str, Optional[int], Optional[int], Optional[int]]]:
        """Probe all RPCs for a finalized transaction using public methods (Fix #2)."""
        for idx in range(len(self._rpc_pool)):
            try:
                # Use public method instead of accessing _clients directly
                client = self._rpc_pool.get_client_at_index(idx)
                tx_response = await client.get_transaction(
                    tx_sig_str,
                    encoding="json",
                    commitment=Finalized,
                    max_supported_transaction_version=0,
                )
                if getattr(tx_response, "value", None):
                    # Use public method instead of accessing _lock/_current_index
                    self._rpc_pool.switch_to_index(idx)
                    endpoint = self._rpc_pool.get_endpoint_at_index(idx)
                    self._log_best_effort(
                        self._logger.info,
                        f"Transaction {tx_sig_str} observed finalized via {endpoint} (fallback).",
                    )
                    slot_value = tx_response.value.slot
                    block_time_value = await self._resolve_block_time(
                        client,
                        slot_value,
                        tx_response.value.block_time,
                        tx_sig_str,
                    )
                    fee_val = self._extract_fee(tx_response.value)
                    return (
                        tx_sig_str,
                        slot_value,
                        block_time_value,
                        fee_val,
                    )
            except Exception:
                pass
        return None
