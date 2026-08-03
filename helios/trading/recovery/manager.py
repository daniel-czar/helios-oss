# helios/trading/recovery/manager.py
"""Crash recovery and stale claim management."""

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable, Dict, Literal, Optional, Sequence, TypeAlias

import httpx

from helios.config import AppConfig
from helios import constants
from helios.constants import STALE_CLAIM_TIMEOUT_MINUTES, WSOL_MINT_ADDRESS
from helios.database.core import DbCore
from helios.database.trading import TradingDataAccess
from helios.providers.helius_client import HeliusClient, HeliusConfig
from helios.trading.executor import JupiterExecutor
from helios.trading.fx_accounting import (
    ReceiptNormalizationError,
    apply_legacy_wsol_trade_size_context,
    normalize_wsol_buy_receipt,
)
from helios.trading.bankroll import BankrollManager
from helios.trading.logger import ExecutedTradesLogger
from helios.trading.metrics import TradingMetricsManager
from helios.trading.registry import (
    RouteSpecificExitMetadataError,
    parse_route_specific_exit_metadata,
)
from helios.trading.result_types import (
    PositionCreateFailed,
    PositionExists,
    ReservationCommitted,
    SettlementBooked,
)

_RAW_RPC_PER_ENDPOINT_TIMEOUT_SECONDS = 8.0
_RAW_RPC_TOTAL_BUDGET_SECONDS = 25.0
# WSOL native-lamport-delta validation bounds. The trader's lamport delta for
# a wrap+swap+unwrap WSOL buy should land within these bounds of the pool's
# observed WSOL gain. The lower bound allows the pool to retain a slightly
# smaller fraction than the trader spent (after AMM/protocol fees). The upper
# bound caps overhang for one token-ATA-rent payment (~2M lamports) plus a
# generous safety margin against runaway native deltas from unrelated
# in-tx activity.
_WSOL_NATIVE_QTY_IN_LOWER_RATIO = Decimal("0.95")
_WSOL_NATIVE_QTY_IN_UPPER_RATIO = Decimal("1.50")


def _log_best_effort(
    log_call: Callable[..., object], message: str, *args: object, **kwargs: object
) -> None:
    try:
        log_call(message, *args, **kwargs)
    except Exception:
        pass


# Solana specific imports needed for reconstruction
try:
    from solders.signature import Signature
    from solana.rpc.commitment import Confirmed, Finalized
except ImportError:
    Signature = None
    Confirmed = None
    Finalized = None
    _log_best_effort(
        logging.warning,
        "Solana/Solders libraries not found. On-chain recovery will be limited.",
    )


TradeVerificationStatus: TypeAlias = Literal["confirmed", "failed", "unknown"]


@dataclass(frozen=True)
class BuyReconstructionResult:
    """Detailed result for BUY receipt reconstruction attempts."""

    receipt: Dict[str, Any] | None
    failure_reason: str | None = None


@dataclass(frozen=True)
class SellReconstructionResult:
    """Detailed result for SELL receipt reconstruction attempts."""

    receipt: Dict[str, Any] | None
    failure_reason: str | None = None


class RecoveryManager:
    """Manages the recovery of interrupted trades and stale claims (Reaper functionality).

    This class handles:
    - Reaping stale claims from crashed workers
    - Verifying trades on-chain
    - Reconstructing positions from confirmed on-chain trades
    - Flagging intents for manual reconciliation when automatic recovery fails
    """

    def __init__(
        self,
        config: AppConfig,
        db_core: DbCore,
        db: TradingDataAccess,
        bankroll: BankrollManager,
        executor: JupiterExecutor,
        trade_logger: ExecutedTradesLogger,
        metrics: TradingMetricsManager,
    ):
        self.config = config
        self.db_core = db_core
        self.db = db
        self.bankroll = bankroll
        self.executor = executor  # Needed for RPC client and wallet info
        self.trade_logger = trade_logger
        self.metrics = metrics
        self.logger = logging.getLogger(self.__class__.__name__)

    def _enabled_stable_settlement_mints(self) -> tuple[str, ...]:
        """Return the stable settlement rails enabled for recovery heuristics."""
        configured = tuple(
            str(mint)
            for mint in getattr(
                self.config,
                "ENABLED_STABLE_SETTLEMENT_MINTS",
                (constants.USDC_MINT_ADDRESS,),
            )
        )
        return configured or (constants.USDC_MINT_ADDRESS,)

    def _default_stable_settlement_mint(self) -> str | None:
        """Return the sole enabled stable rail when no ambiguity exists."""
        enabled_stable_mints = self._enabled_stable_settlement_mints()
        if len(enabled_stable_mints) == 1:
            return enabled_stable_mints[0]
        return None

    def _normalize_reconstructed_buy_receipt(
        self,
        receipt: dict[str, Any],
        *,
        trade_size_usd: Decimal,
    ) -> dict[str, Any]:
        """Apply the same Phase 3 WSOL normalization contract used online."""
        if not getattr(
            self.config, "SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING", False
        ):
            return apply_legacy_wsol_trade_size_context(
                receipt,
                trade_size_usd=trade_size_usd,
            )
        return normalize_wsol_buy_receipt(
            receipt,
            trade_size_usd=trade_size_usd,
            allow_trade_size_fallback=True,
        )

    def _wallet_owner_hint(self) -> str | None:
        """Return the trading wallet pubkey when available for ownership filters."""
        wallet = getattr(self.executor, "wallet", None)
        if wallet is None:
            return None
        try:
            return str(wallet.pubkey())
        except Exception:
            return None

    @staticmethod
    def _describe_rpc_exception(exc: BaseException) -> str:
        """Return a useful one-line description for RPC lookup failures."""
        detail = str(exc).strip()
        if not detail:
            detail = str(getattr(exc, "error_msg", "") or "").strip()
        if not detail:
            return type(exc).__name__
        return f"{type(exc).__name__}: {detail}"

    async def _fetch_transaction_meta_via_raw_rpc(
        self, tx_signature: str
    ) -> Dict[str, Any] | None:
        """Fetch a full ``getTransaction`` result via raw JSON-RPC.

        Iterates every endpoint in the executor's RPC pool. The trading
        service's solders/solana-py client is known to occasionally surface
        ``value=None`` or ``meta=None`` for finalized transactions; raw
        JSON-RPC reliably carries the full meta dict when the underlying
        endpoint serves it. This mirrors the proven pattern in
        ``TransactionSender._probe_raw_fee_across_rpcs``.
        """
        rpc_pool = getattr(self.executor, "_rpc_pool", None)
        if rpc_pool is None:
            return None
        try:
            pool_size = len(rpc_pool)
        except Exception:
            return None
        if pool_size <= 0:
            return None

        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getTransaction",
            "params": [
                tx_signature,
                {
                    "encoding": "json",
                    "maxSupportedTransactionVersion": 0,
                    "commitment": "confirmed",
                },
            ],
        }

        deadline = time.monotonic() + _RAW_RPC_TOTAL_BUDGET_SECONDS
        for idx in range(pool_size):
            if time.monotonic() >= deadline:
                _log_best_effort(
                    self.logger.warning,
                    "Raw RPC getTransaction fallback exhausted budget after %.0fs for %s; returning None",
                    _RAW_RPC_TOTAL_BUDGET_SECONDS,
                    tx_signature,
                )
                break
            try:
                endpoint = rpc_pool.get_endpoint_at_index(idx)
            except Exception:
                continue
            if not isinstance(endpoint, str) or not endpoint:
                continue
            try:
                async with httpx.AsyncClient(
                    timeout=_RAW_RPC_PER_ENDPOINT_TIMEOUT_SECONDS
                ) as client:
                    response = await client.post(endpoint, json=payload)
                    response.raise_for_status()
                payload_json = response.json()
            except Exception as exc:
                _log_best_effort(
                    self.logger.debug,
                    "Raw RPC getTransaction lookup failed for %s via %s: %s",
                    tx_signature,
                    endpoint,
                    exc,
                )
                continue
            result = (
                payload_json.get("result") if isinstance(payload_json, dict) else None
            )
            if isinstance(result, dict) and isinstance(result.get("meta"), dict):
                return result
        return None

    @staticmethod
    def _extract_account_keys(transaction_value: Any) -> list[str]:
        """Extract account-key strings from a transaction value.

        Handles both raw JSON-RPC dicts and solders typed objects.
        """
        if transaction_value is None:
            return []
        if isinstance(transaction_value, dict):
            tx = transaction_value.get("transaction")
            if isinstance(tx, dict):
                message = tx.get("message")
                if isinstance(message, dict):
                    keys = message.get("accountKeys")
                    if isinstance(keys, list):
                        return [str(k) for k in keys]
            return []
        try:
            tx_obj = getattr(transaction_value, "transaction", None)
            message_obj = (
                getattr(tx_obj, "message", None) if tx_obj is not None else None
            )
            if message_obj is None:
                return []
            keys = getattr(message_obj, "account_keys", None)
            if keys is None:
                keys = getattr(message_obj, "accountKeys", None)
            if keys is None:
                return []
            return [str(k) for k in keys]
        except Exception:
            return []

    @staticmethod
    def _extract_balance_array(
        meta: Any, snake_attr: str, camel_key: str
    ) -> list[int] | None:
        """Extract a pre/postBalances list from meta (dict or solders object)."""
        if meta is None:
            return None
        if isinstance(meta, dict):
            arr = meta.get(camel_key)
            if arr is None and snake_attr:
                arr = meta.get(snake_attr)
            if isinstance(arr, list):
                return list(arr)
            return None
        arr = getattr(meta, snake_attr, None)
        if arr is None and camel_key:
            arr = getattr(meta, camel_key, None)
        if arr is None:
            return None
        if isinstance(arr, list):
            return list(arr)
        try:
            return list(arr)
        except Exception:
            return None

    @classmethod
    def _extract_wsol_native_qty_in(
        cls,
        *,
        meta: Any,
        transaction_value: Any,
        fee_lamports: int,
        wallet_owner: str,
    ) -> Decimal | None:
        """Compute trader-side SOL spend from native-lamport delta.

        Used when WSOL settlement reconstruction can't observe a token-balance
        delta because the trader's WSOL ATA is created and closed within the
        same transaction (the wrap+swap+unwrap pattern that Pumpswap and
        similar AMMs use). Returns the lamport delta minus tx fee, expressed
        in WSOL units (lamports / 10^9). The result includes a small
        overhang for any token-ATA rent paid in the same tx (~2M lamports =
        ~$0.0004 at $200/SOL), bounded high.
        """
        if not wallet_owner:
            return None
        account_keys = cls._extract_account_keys(transaction_value)
        if not account_keys:
            return None
        try:
            wallet_idx = account_keys.index(wallet_owner)
        except ValueError:
            return None

        pre_balances = cls._extract_balance_array(meta, "pre_balances", "preBalances")
        post_balances = cls._extract_balance_array(
            meta, "post_balances", "postBalances"
        )
        if pre_balances is None or post_balances is None:
            return None
        if wallet_idx >= len(pre_balances) or wallet_idx >= len(post_balances):
            return None

        try:
            pre_lamports = int(pre_balances[wallet_idx])
            post_lamports = int(post_balances[wallet_idx])
        except (TypeError, ValueError):
            return None

        spent_lamports = pre_lamports - post_lamports - max(0, int(fee_lamports or 0))
        if spent_lamports <= 0:
            return None
        return Decimal(spent_lamports) / Decimal(10**9)

    @classmethod
    def _extract_wsol_native_qty_out(
        cls,
        *,
        meta: Any,
        transaction_value: Any,
        fee_lamports: int,
        wallet_owner: str,
    ) -> Decimal | None:
        """Compute trader-side SOL proceeds from native-lamport delta.

        Used when a direct sell exits to WSOL and the trader's WSOL ATA is
        created and closed within the same transaction, leaving no durable
        wallet-owned WSOL token-balance entry in tx meta. Returns the wallet's
        native-lamport gain plus tx fee, expressed in WSOL units.
        """
        if not wallet_owner:
            return None
        account_keys = cls._extract_account_keys(transaction_value)
        if not account_keys:
            return None
        try:
            wallet_idx = account_keys.index(wallet_owner)
        except ValueError:
            return None

        pre_balances = cls._extract_balance_array(meta, "pre_balances", "preBalances")
        post_balances = cls._extract_balance_array(
            meta, "post_balances", "postBalances"
        )
        if pre_balances is None or post_balances is None:
            return None
        if wallet_idx >= len(pre_balances) or wallet_idx >= len(post_balances):
            return None

        try:
            pre_lamports = int(pre_balances[wallet_idx])
            post_lamports = int(post_balances[wallet_idx])
        except (TypeError, ValueError):
            return None

        gained_lamports = post_lamports - pre_lamports + max(0, int(fee_lamports or 0))
        if gained_lamports <= 0:
            return None
        return Decimal(gained_lamports) / Decimal(10**9)

    @classmethod
    def _extract_wsol_pool_gain_lamports(
        cls,
        *,
        pre_token_balances: Sequence[Any],
        post_token_balances: Sequence[Any],
        iter_rows: Callable[[Sequence[Any]], Any],
        wallet_owner: str,
    ) -> int:
        """Sum WSOL lamport gain across token-balance entries NOT owned by the wallet.

        For a wrap+swap+unwrap WSOL BUY, the pool (and any protocol fee
        collectors) receive the trader's WSOL while the trader's own WSOL
        ATA is opened and closed within the tx. Summing the post-minus-pre
        delta per non-wallet WSOL holder gives a tight bound on what
        actually reached the AMM and its fee accounts, which the caller can
        use to validate any native-lamport ``qty_in`` fallback.
        """

        def _sum_by_owner(rows: Sequence[Any]) -> dict[str, int]:
            per_owner: dict[str, int] = {}
            for r in iter_rows(rows):
                if r.get("mint") != WSOL_MINT_ADDRESS:
                    continue
                owner = str(r.get("owner") or "")
                if not owner or owner == wallet_owner:
                    continue
                ui = r.get("uiTokenAmount") or r.get("ui_token_amount") or {}
                amt_str = ui.get("amount") if isinstance(ui, dict) else None
                if amt_str is None:
                    continue
                try:
                    per_owner[owner] = per_owner.get(owner, 0) + int(amt_str)
                except (TypeError, ValueError):
                    continue
            return per_owner

        pre_by_owner = _sum_by_owner(pre_token_balances)
        post_by_owner = _sum_by_owner(post_token_balances)
        total_gain = 0
        for owner, post_amount in post_by_owner.items():
            pre_amount = pre_by_owner.get(owner, 0)
            delta = post_amount - pre_amount
            if delta > 0:
                total_gain += delta
        return total_gain

    @classmethod
    def _extract_wsol_non_wallet_net_loss_lamports(
        cls,
        *,
        pre_token_balances: Sequence[Any],
        post_token_balances: Sequence[Any],
        iter_rows: Callable[[Sequence[Any]], Any],
        wallet_owner: str,
    ) -> int:
        """Return the net WSOL outflow from non-wallet holders in lamports.

        For a token -> WSOL sell, the trader's transient WSOL ATA can be
        created and closed within the tx, so the wallet sees no durable WSOL
        token-balance delta. The pool and fee/cashback accounts still expose
        their WSOL deltas in tx meta; summing total non-wallet WSOL holdings
        pre/post lets us recover the net WSOL amount that left those accounts.
        """

        def _sum_amount(rows: Sequence[Any]) -> int:
            total = 0
            for r in iter_rows(rows):
                if r.get("mint") != WSOL_MINT_ADDRESS:
                    continue
                owner = str(r.get("owner") or "")
                if not owner or owner == wallet_owner:
                    continue
                ui = r.get("uiTokenAmount") or r.get("ui_token_amount") or {}
                amt_str = ui.get("amount") if isinstance(ui, dict) else None
                if amt_str is None:
                    continue
                try:
                    total += int(amt_str)
                except (TypeError, ValueError):
                    continue
            return total

        return _sum_amount(pre_token_balances) - _sum_amount(post_token_balances)

    @staticmethod
    def _decimal_from_enhanced_amount(value: object) -> Decimal | None:
        """Return an Enhanced API token amount as ``Decimal`` when possible."""
        if value is None:
            return None
        try:
            return Decimal(str(value))
        except Exception:
            return None

    @classmethod
    def _sum_enhanced_token_transfers(
        cls,
        transfers: Sequence[object],
        *,
        mint: str,
        user_account_key: str,
        wallet_owner: str,
    ) -> Decimal:
        """Sum Enhanced token transfer amounts for a wallet/mint/direction pair."""
        total = Decimal("0")
        for transfer in transfers:
            if not isinstance(transfer, dict):
                continue
            if str(transfer.get("mint", "")) != mint:
                continue
            if str(transfer.get(user_account_key, "")) != wallet_owner:
                continue
            amount = cls._decimal_from_enhanced_amount(transfer.get("tokenAmount"))
            if amount is None or amount <= 0:
                continue
            total += amount
        return total

    async def _reconstruct_buy_from_helius_enhanced(
        self,
        tx_signature: str,
        output_mint: str,
        settlement_mint: str | None,
    ) -> BuyReconstructionResult:
        """Best-effort Helius Enhanced fallback when RPC tx meta is unavailable."""
        api_key = str(getattr(self.config, "HELIUS_API_KEY", "") or "").strip()
        if not api_key:
            return BuyReconstructionResult(
                receipt=None,
                failure_reason="transaction meta missing",
            )

        rpc_url = str(
            getattr(self.config, "HELIUS_RPC_URL", "https://mainnet.helius-rpc.com")
            or "https://mainnet.helius-rpc.com"
        )
        wss_url = str(
            getattr(self.config, "HELIUS_WSS_URL", "wss://mainnet.helius-rpc.com")
            or "wss://mainnet.helius-rpc.com"
        )
        enhanced_api_base = str(
            getattr(
                self.config,
                "HELIUS_ENHANCED_API_BASE",
                "https://api-mainnet.helius-rpc.com/v0",
            )
            or "https://api-mainnet.helius-rpc.com/v0"
        )

        try:
            async with HeliusClient(
                HeliusConfig(
                    api_key=api_key,
                    rpc_url=rpc_url,
                    wss_url=wss_url,
                    enhanced_api_base=enhanced_api_base,
                )
            ) as helius_client:
                parsed_transactions = await helius_client.get_parsed_transactions(
                    [tx_signature],
                    commitment="confirmed",
                )
        except Exception as exc:
            detail = str(exc).strip()
            reason = (
                f"helius enhanced parse failed: {detail}"
                if detail
                else "helius enhanced parse failed"
            )
            return BuyReconstructionResult(receipt=None, failure_reason=reason)

        if not parsed_transactions or not isinstance(parsed_transactions[0], dict):
            return BuyReconstructionResult(
                receipt=None,
                failure_reason="helius enhanced parse returned no transaction",
            )

        parsed_tx = parsed_transactions[0]
        if parsed_tx.get("transactionError") not in (None, {}):
            return BuyReconstructionResult(
                receipt=None,
                failure_reason="helius enhanced parse reported transaction error",
            )

        wallet_owner = self._wallet_owner_hint() or str(parsed_tx.get("feePayer", ""))
        if not wallet_owner:
            return BuyReconstructionResult(
                receipt=None,
                failure_reason="wallet owner unavailable for enhanced reconstruction",
            )

        transfers_raw = parsed_tx.get("tokenTransfers")
        transfers: Sequence[object]
        if isinstance(transfers_raw, list):
            transfers = transfers_raw
        else:
            transfers = []

        qty_out = self._sum_enhanced_token_transfers(
            transfers,
            mint=output_mint,
            user_account_key="toUserAccount",
            wallet_owner=wallet_owner,
        )
        if qty_out <= 0:
            await self._record_recovery_outcome_best_effort(
                stage="chain_reconstruction", result="failed"
            )
            return BuyReconstructionResult(
                receipt=None,
                failure_reason="enhanced output token transfer missing",
            )

        enabled_stable_mints = self._enabled_stable_settlement_mints()
        stable_settlement_hint = (
            settlement_mint if settlement_mint in enabled_stable_mints else None
        )
        candidate_mints: tuple[str, ...]
        if settlement_mint is not None and stable_settlement_hint is None:
            candidate_mints = (settlement_mint,)
        else:
            candidate_mints = enabled_stable_mints

        spent_by_mint: dict[str, Decimal] = {}
        for candidate_mint in dict.fromkeys(candidate_mints):
            spent_amount = self._sum_enhanced_token_transfers(
                transfers,
                mint=candidate_mint,
                user_account_key="fromUserAccount",
                wallet_owner=wallet_owner,
            )
            if spent_amount > 0:
                spent_by_mint[candidate_mint] = spent_amount

        input_mint: str
        qty_in: Decimal
        if settlement_mint is not None and stable_settlement_hint is None:
            qty_in = spent_by_mint.get(settlement_mint, Decimal("0"))
            if qty_in <= 0:
                await self._record_recovery_outcome_best_effort(
                    stage="chain_reconstruction", result="failed"
                )
                return BuyReconstructionResult(
                    receipt=None,
                    failure_reason=(
                        f"configured settlement mint {settlement_mint} not observed in enhanced transfers"
                    ),
                )
            input_mint = settlement_mint
        elif settlement_mint is not None:
            explicit_spent_amount = spent_by_mint.get(settlement_mint)
            other_stable_spends = {
                mint: amount
                for mint, amount in spent_by_mint.items()
                if mint != settlement_mint
            }
            if explicit_spent_amount is None or other_stable_spends:
                await self._record_recovery_outcome_best_effort(
                    stage="chain_reconstruction", result="ambiguous"
                )
                return BuyReconstructionResult(
                    receipt=None,
                    failure_reason="ambiguous stable deltas for hinted settlement rail",
                )
            input_mint = settlement_mint
            qty_in = explicit_spent_amount
        else:
            if len(spent_by_mint) != 1:
                outcome = "ambiguous" if spent_by_mint else "failed"
                await self._record_recovery_outcome_best_effort(
                    stage="chain_reconstruction", result=outcome
                )
                return BuyReconstructionResult(
                    receipt=None,
                    failure_reason=(
                        "ambiguous stable deltas"
                        if spent_by_mint
                        else "no stable input delta observed"
                    ),
                )
            input_mint, qty_in = next(iter(spent_by_mint.items()))

        if qty_in <= 0:
            await self._record_recovery_outcome_best_effort(
                stage="chain_reconstruction", result="failed"
            )
            return BuyReconstructionResult(
                receipt=None,
                failure_reason="input amount non-positive",
            )

        fee_raw = parsed_tx.get("fee")
        slot_raw = parsed_tx.get("slot")
        block_time_raw = parsed_tx.get("timestamp")
        try:
            fee_lamports = int(fee_raw) if fee_raw is not None else 0
        except Exception:
            fee_lamports = 0
        try:
            slot = int(slot_raw) if slot_raw is not None else None
        except Exception:
            slot = None
        try:
            block_time = int(block_time_raw) if block_time_raw is not None else None
        except Exception:
            block_time = None

        await self._record_recovery_outcome_best_effort(
            stage="chain_reconstruction", result="recovered"
        )
        return BuyReconstructionResult(
            receipt={
                "tx_sig": tx_signature,
                "price_usd": qty_in / qty_out,
                "qty_in": qty_in,
                "qty_out": qty_out,
                "fee_lamports": fee_lamports,
                "input_mint": input_mint,
                "output_mint": output_mint,
                "slippage_bps": 0,
                "slot": slot,
                "block_time": block_time,
                "fill_actualized": True,
            },
            failure_reason=None,
        )

    @staticmethod
    def _has_real_tx_signature(tx_sig: object) -> bool:
        """Return True when a tx signature is durable enough for recovery."""
        return (
            isinstance(tx_sig, str)
            and tx_sig != ""
            and tx_sig != "unknown"
            and not tx_sig.startswith("pending_")
        )

    @staticmethod
    def _normalize_utc_datetime(value: object) -> datetime | None:
        """Normalize a database timestamp into UTC for age checks."""
        if not isinstance(value, datetime):
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    @classmethod
    def _intent_is_fresh_without_real_signature(
        cls, intent: dict[str, Any], now: datetime
    ) -> bool:
        """Return True when a non-durable intent is still inside the halt window."""
        if cls._has_real_tx_signature(intent.get("tx_signature")):
            return False

        created_at = cls._normalize_utc_datetime(intent.get("created_at"))
        if created_at is None:
            return True

        age_seconds = (now - created_at).total_seconds()
        return age_seconds <= constants.INTENT_RECONCILIATION_TIMEOUT_SECONDS

    @classmethod
    def _select_reaper_sibling_intent_ids_to_fail(
        cls,
        intents: Sequence[dict[str, Any]],
        *,
        selected_intent_id: object,
        now: datetime,
    ) -> tuple[list[str], bool]:
        """Return stale sibling ids to fail plus whether sibling state is ambiguous."""
        sibling_intent_ids: list[str] = []
        for intent in intents:
            intent_id = intent.get("intent_id")
            if intent_id is None or intent_id == selected_intent_id:
                continue
            if cls._has_real_tx_signature(intent.get("tx_signature")):
                return [], True
            if cls._intent_is_fresh_without_real_signature(intent, now):
                return [], True
            sibling_intent_ids.append(str(intent_id))
        return sibling_intent_ids, False

    async def _record_recovery_outcome_best_effort(
        self, *, stage: str, result: str
    ) -> None:
        """Record recovery outcome metrics without altering control flow."""
        if not hasattr(self.metrics, "increment_recovery_outcome"):
            return
        try:
            await self.metrics.increment_recovery_outcome(stage=stage, result=result)
        except Exception as exc:
            _log_best_effort(
                self.logger.warning,
                "Failed to record recovery outcome metric %s/%s: %s",
                stage,
                result,
                exc,
            )

    # =================================================================
    # REAPER FUNCTIONALITY (Moved from TradingWorker)
    # =================================================================

    async def reap_stale_claims(self) -> None:
        """Clean up stale prediction claims from potentially crashed workers.

        This function queries for predictions that were claimed but never processed
        within a timeout period, then either reconstructs, refunds, or leaves the
        claim intact based on intent and on-chain verification state.
        """
        try:
            stale_claims = await self.db.get_stale_claims(
                timeout_minutes=STALE_CLAIM_TIMEOUT_MINUTES
            )
        except Exception as e:
            _log_best_effort(
                self.logger.error, f"Error reaping stale claims: {e}", exc_info=True
            )
            return

        if not stale_claims:
            return

        _log_best_effort(
            self.logger.warning, f"Found {len(stale_claims)} stale claims to reap"
        )

        for claim in stale_claims:
            pool_address = claim.get("pool_address", "<unknown>")
            try:
                await self._reap_single_claim_with_verification(claim)
            except Exception as e:
                _log_best_effort(
                    self.logger.error,
                    "Error reaping stale claim for %s: %s",
                    pool_address,
                    e,
                    exc_info=True,
                )

    async def _reap_single_claim_with_verification(self, claim: Dict[str, Any]) -> None:
        """HELIOS-098: Reap a single claim with blockchain verification.

        Claims with ambiguous signature verification are left intact so they can be
        retried or manually reviewed instead of being auto-refunded.
        """
        pool_address = claim["pool_address"]

        # Check for execution intents, including manual-review escalations that
        # must block automatic refunding on later reaper passes.
        get_claim_intents = getattr(self.db, "get_recovery_intents_for_claim", None)
        if callable(get_claim_intents):
            intents = await get_claim_intents(pool_address)
        else:
            intents = await self.db.get_unreconciled_intents_for_claim(pool_address)

        if not intents:
            # No intents - safe to refund (old-style claim)
            await self._simple_refund_claim(claim)
            return

        for intent in intents:
            if intent.get("execution_status") == "manual_required":
                await self._record_recovery_outcome_best_effort(
                    stage="reaper",
                    result="manual_required",
                )
                _log_best_effort(
                    self.logger.warning,
                    "Leaving stale claim intact for pool %s because intent %s "
                    "already requires manual reconciliation",
                    pool_address,
                    intent.get("intent_id"),
                )
                return

        # Check each intent for on-chain execution
        can_refund_claim = True
        now = datetime.now(timezone.utc)
        for intent in intents:
            if intent["tx_signature"]:
                # Has signature - verify on-chain
                verification_status = await self._verify_trade_on_chain(
                    intent["tx_signature"]
                )

                if verification_status == "confirmed":
                    # Trade executed! Reconstruct position instead of refunding
                    if not can_refund_claim:
                        await self.flag_for_manual_reconciliation(
                            intent,
                            "reaper recovery found stale sibling intents that could not be cleared cleanly",
                        )
                        return

                    sibling_intent_ids_to_fail, has_ambiguous_siblings = (
                        self._select_reaper_sibling_intent_ids_to_fail(
                            intents,
                            selected_intent_id=intent.get("intent_id"),
                            now=now,
                        )
                    )
                    if has_ambiguous_siblings:
                        await self.flag_for_manual_reconciliation(
                            intent,
                            "reaper recovery found ambiguous sibling intents for the same claim",
                        )
                        return

                    await self._reconstruct_position_from_intent(
                        intent,
                        claim,
                        sibling_intent_ids_to_fail=sibling_intent_ids_to_fail,
                    )
                    return
                if verification_status == "failed":
                    if not await self._mark_intent_failed_for_reaper(intent):
                        can_refund_claim = False
                if verification_status == "unknown":
                    _log_best_effort(
                        self.logger.warning,
                        "Leaving stale claim intact for pool %s due to ambiguous "
                        "verification of tx %s",
                        pool_address,
                        intent["tx_signature"],
                    )
                    return
            elif (
                now - intent["created_at"]
            ).total_seconds() > constants.INTENT_RECONCILIATION_TIMEOUT_SECONDS:
                # Intent is old with no signature - likely failed
                if not await self._mark_intent_failed_for_reaper(intent):
                    can_refund_claim = False

        # Only definitively failed or expired-without-signature intents remain.
        if not can_refund_claim:
            _log_best_effort(
                self.logger.warning,
                "Leaving stale claim intact for pool %s because one or more intents "
                "could not be marked failed",
                pool_address,
            )
            return

        await self._simple_refund_claim(claim)

    async def _mark_intent_failed_for_reaper(self, intent: Dict[str, Any]) -> bool:
        """Best-effort mark an unreconciled intent failed during stale-claim reaping."""
        try:
            await self.db.update_intent_failed(intent["intent_id"])
        except Exception as exc:
            _log_best_effort(
                self.logger.error,
                "Failed to mark stale intent %s as failed for pool %s: %s",
                intent["intent_id"],
                intent.get("pool_address", "<unknown>"),
                exc,
                exc_info=True,
            )
            return False
        return True

    async def _simple_refund_claim(self, claim: Dict[str, Any]) -> None:
        """Original refund logic for backward compatibility."""
        async with self.db_core.transaction_session() as session:
            reserved_amount = await self.db.clear_stale_claim(
                session, claim["pool_address"]
            )

            if reserved_amount and reserved_amount > 0:
                settlement_result = await self.bankroll.commit_trade_settlement(
                    reserved_amount, session
                )
                if not isinstance(settlement_result, SettlementBooked):
                    _log_best_effort(
                        self.logger.error,
                        "Failed to settle stale-claim refund for pool %s; "
                        "rolling back refund transaction",
                        claim["pool_address"],
                    )
                    raise RuntimeError(
                        "Failed to settle stale-claim refund for pool "
                        f"{claim['pool_address']}"
                    )
                _log_best_effort(
                    self.logger.info,
                    f"Refunded ${reserved_amount:.2f} from stale claim "
                    f"{claim['pool_address']} (worker: {claim['claimed_by']})",
                )

        try:
            await self.metrics.increment_stale_claims_reaped()
        except Exception as exc:
            _log_best_effort(
                self.logger.warning,
                "Failed to record stale-claim metric for pool %s: %s",
                claim["pool_address"],
                exc,
            )

    # =================================================================
    # ON-CHAIN VERIFICATION AND RECONSTRUCTION
    # =================================================================

    async def _verify_trade_on_chain(
        self, tx_signature: str
    ) -> TradeVerificationStatus:
        """Classify a transaction as confirmed, failed, or still ambiguous."""
        if not Signature:
            _log_best_effort(
                self.logger.error, "Cannot verify on-chain: Solana libraries missing."
            )
            return "unknown"

        try:
            # Use executor's RPC client to check transaction status
            rpc_client = self.executor.rpc_client

            # Check signature status
            sig = Signature.from_string(tx_signature)

            try:
                status_resp = await rpc_client.get_signature_statuses(
                    [sig], search_transaction_history=True
                )
            except TypeError:
                # Some client versions expect string
                status_resp = await rpc_client.get_signature_statuses(
                    [tx_signature], search_transaction_history=True
                )

            status = status_resp.value[0] if status_resp.value else None

            if not status:
                _log_best_effort(
                    self.logger.debug,
                    f"Transaction {tx_signature} not found on-chain",
                )
                return "unknown"

            if status.err:
                _log_best_effort(
                    self.logger.warning,
                    f"Transaction {tx_signature} failed on-chain: {status.err}",
                )
                return "failed"

            # Check confirmation status
            cs_raw = getattr(status, "confirmation_status", None)
            cs = (
                (getattr(cs_raw, "name", None) or str(cs_raw)).lower()
                if cs_raw
                else None
            )
            confirmations = getattr(status, "confirmations", None)

            is_confirmed = (cs in ("confirmed", "finalized")) or (
                isinstance(confirmations, int) and confirmations >= 1
            )
            verification_status: TradeVerificationStatus = (
                "confirmed" if is_confirmed else "unknown"
            )

            _log_best_effort(
                self.logger.info,
                "Transaction %s verification result: %s",
                tx_signature,
                verification_status,
            )
            return verification_status

        except Exception as e:
            _log_best_effort(
                self.logger.error, f"Error verifying tx {tx_signature}: {e}"
            )
            return "unknown"

    async def reconstruct_buy_from_chain_detailed(
        self,
        tx_signature: str,
        output_mint: str,
        settlement_mint: str | None = None,
    ) -> BuyReconstructionResult:
        """Best-effort reconstruction of BUY receipt fields from on-chain transaction meta.

        Returns a synthetic receipt dict containing at minimum:
        - tx_sig, price_usd, qty_in, qty_out, fee_lamports, input_mint,
          output_mint, slippage_bps, slot, block_time

        On failure, returns a reason describing why reconstruction could not proceed.
        """
        if not Finalized:
            _log_best_effort(
                self.logger.error,
                "Cannot reconstruct on-chain: Solana libraries missing.",
            )
            return BuyReconstructionResult(
                receipt=None,
                failure_reason="solana libraries missing",
            )

        try:
            rpc_client = self.executor.rpc_client
            signature_arg: str | Signature = tx_signature
            if Signature:
                try:
                    signature_arg = Signature.from_string(tx_signature)
                except Exception:
                    signature_arg = tx_signature
            commitments: tuple[object, ...] = (
                (Finalized, Confirmed)
                if Confirmed is not None and Confirmed is not Finalized
                else (Finalized,)
            )
            value: Any = None
            resp: object | None = None
            rpc_lookup_errors: list[str] = []
            for commitment in commitments:
                try:
                    try:
                        resp = await rpc_client.get_transaction(
                            signature_arg,
                            encoding="json",
                            commitment=commitment,
                            max_supported_transaction_version=0,
                        )
                    except TypeError:
                        resp = await rpc_client.get_transaction(
                            tx_signature,
                            encoding="json",
                            commitment=commitment,
                            max_supported_transaction_version=0,
                        )
                except Exception as exc:
                    rpc_lookup_errors.append(self._describe_rpc_exception(exc))
                    if commitment is Finalized and Confirmed is not None:
                        continue
                    break
                value = getattr(resp, "value", None) or (
                    resp.get("value") if isinstance(resp, dict) else None
                )
                if value:
                    break

            meta: Any = None
            slot: Any = None
            block_time: Any = None
            if value is not None:
                meta = getattr(value, "meta", None) or (
                    value.get("meta") if isinstance(value, dict) else None
                )
                slot = getattr(value, "slot", None) or (
                    value.get("slot") if isinstance(value, dict) else None
                )
                block_time = getattr(value, "block_time", None) or (
                    value.get("blockTime") if isinstance(value, dict) else None
                )

            # Raw JSON-RPC fallback. The solders/solana-py client occasionally
            # surfaces value=None or meta=None for finalized transactions
            # (notably when the wallet ATA is created+closed inside the same
            # tx, which is the Pumpswap WSOL pattern). Re-fetch via raw HTTP
            # before giving up, mirroring TransactionSender._probe_all_rpcs.
            if value is None or meta is None:
                raw_result = await self._fetch_transaction_meta_via_raw_rpc(
                    tx_signature
                )
                if raw_result is not None and isinstance(raw_result.get("meta"), dict):
                    if rpc_lookup_errors:
                        _log_best_effort(
                            self.logger.warning,
                            "RPC client lookup failed for %s; raw JSON-RPC fallback recovered meta. Errors: %s",
                            tx_signature,
                            "; ".join(rpc_lookup_errors),
                        )
                    else:
                        _log_best_effort(
                            self.logger.info,
                            "RPC client returned %s for %s; raw JSON-RPC fallback recovered meta",
                            "no value" if value is None else "value without meta",
                            tx_signature,
                        )
                    value = raw_result
                    meta = raw_result.get("meta")
                    slot = raw_result.get("slot")
                    block_time = raw_result.get("blockTime")

            if value is None:
                helius_api_key = str(
                    getattr(self.config, "HELIUS_API_KEY", "") or ""
                ).strip()
                if helius_api_key:
                    if rpc_lookup_errors:
                        _log_best_effort(
                            self.logger.warning,
                            "RPC transaction lookup failed for %s; attempting Helius enhanced fallback: %s",
                            tx_signature,
                            "; ".join(rpc_lookup_errors),
                        )
                    else:
                        _log_best_effort(
                            self.logger.warning,
                            "RPC transaction lookup returned no value for %s; attempting Helius enhanced fallback",
                            tx_signature,
                        )
                    enhanced_fallback = (
                        await self._reconstruct_buy_from_helius_enhanced(
                            tx_signature,
                            output_mint,
                            settlement_mint,
                        )
                    )
                    if enhanced_fallback.receipt is not None:
                        return enhanced_fallback
                    if enhanced_fallback.failure_reason is not None:
                        return enhanced_fallback
                elif rpc_lookup_errors:
                    _log_best_effort(
                        self.logger.warning,
                        "RPC transaction lookup failed for %s and raw JSON-RPC fallback returned no result: %s",
                        tx_signature,
                        "; ".join(rpc_lookup_errors),
                    )
                    return BuyReconstructionResult(
                        receipt=None,
                        failure_reason="transaction meta missing",
                    )
                return BuyReconstructionResult(
                    receipt=None,
                    failure_reason="transaction not found",
                )

            if not meta:
                return await self._reconstruct_buy_from_helius_enhanced(
                    tx_signature,
                    output_mint,
                    settlement_mint,
                )

            def _get(obj, attr, alt=None):
                if obj is None:
                    return None
                if hasattr(obj, attr):
                    return getattr(obj, attr)
                if isinstance(obj, dict):
                    return obj.get(alt or attr)
                return None

            fee_lamports = _get(meta, "fee")
            if fee_lamports is None:
                fee_lamports = _get(meta, "fee", "fee")

            pre_tbs = _get(meta, "pre_token_balances", "preTokenBalances") or []
            post_tbs = _get(meta, "post_token_balances", "postTokenBalances") or []

            # Normalize any non-dict entries
            def _iter_rows(rows):
                for r in rows or []:
                    if isinstance(r, dict):
                        yield r
                    else:
                        try:
                            # Best-effort convert to dict
                            yield r.__dict__
                        except Exception:
                            continue

            wallet_owner = (
                str(self.executor.wallet.pubkey())
                if hasattr(self.executor, "wallet")
                else None
            )

            def _sum_amount(rows, mint: str) -> Decimal:
                total = Decimal("0")
                for r in _iter_rows(rows):
                    try:
                        if r.get("mint") != mint:
                            continue
                        owner = r.get("owner")
                        # Only filter by owner if we have both wallet and owner info
                        if wallet_owner and owner is not None and owner != wallet_owner:
                            continue
                        ui = r.get("uiTokenAmount") or r.get("ui_token_amount") or {}
                        # Prefer raw amount + decimals for precision
                        amt_str = ui.get("amount")
                        dec = ui.get("decimals")
                        if amt_str is not None and dec is not None:
                            total += Decimal(str(amt_str)) / (Decimal(10) ** int(dec))
                        else:
                            # Fallback to uiAmountString / uiAmount
                            uas = ui.get("uiAmountString")
                            if uas is not None:
                                total += Decimal(str(uas))
                            else:
                                ua = ui.get("uiAmount")
                                if ua is not None:
                                    total += Decimal(str(ua))
                    except Exception:
                        continue
                return total

            pre_out = _sum_amount(pre_tbs, output_mint)
            post_out = _sum_amount(post_tbs, output_mint)
            qty_out = post_out - pre_out

            enabled_stable_mints = self._enabled_stable_settlement_mints()
            stable_settlement_hint = (
                settlement_mint if settlement_mint in enabled_stable_mints else None
            )
            candidate_mints: tuple[str, ...]
            if settlement_mint is not None and stable_settlement_hint is None:
                candidate_mints = (settlement_mint,)
            else:
                candidate_mints = enabled_stable_mints
            spent_by_mint: dict[str, Decimal] = {}
            qty_in_native_fallback_used = False
            for candidate_mint in dict.fromkeys(candidate_mints):
                pre_amount = _sum_amount(pre_tbs, candidate_mint)
                post_amount = _sum_amount(post_tbs, candidate_mint)
                spent_amount = -(post_amount - pre_amount)
                if spent_amount > 0:
                    spent_by_mint[candidate_mint] = spent_amount
                    continue
                if candidate_mint != WSOL_MINT_ADDRESS:
                    continue
                # WSOL wrap+swap+unwrap pattern: trader's WSOL ATA is opened
                # and closed within the same tx, so the token-balance delta
                # nets to zero. Fall back to the wallet's native-lamport
                # delta and validate it against the pool's WSOL gain so a
                # noisy native delta can't silently overcredit the receipt.
                fee_lamports_int = 0
                if isinstance(fee_lamports, (int, float)):
                    fee_lamports_int = int(fee_lamports)
                native_qty_in = self._extract_wsol_native_qty_in(
                    meta=meta,
                    transaction_value=value,
                    fee_lamports=fee_lamports_int,
                    wallet_owner=wallet_owner or "",
                )
                if native_qty_in is None or native_qty_in <= 0:
                    continue
                pool_gain_lamports = self._extract_wsol_pool_gain_lamports(
                    pre_token_balances=pre_tbs,
                    post_token_balances=post_tbs,
                    iter_rows=_iter_rows,
                    wallet_owner=wallet_owner or "",
                )
                if pool_gain_lamports <= 0:
                    _log_best_effort(
                        self.logger.warning,
                        "WSOL native-lamport fallback for %s rejected: no pool WSOL gain observed",
                        tx_signature,
                    )
                    continue
                pool_gain_wsol = Decimal(pool_gain_lamports) / Decimal(10**9)
                ratio = native_qty_in / pool_gain_wsol
                if (
                    ratio < _WSOL_NATIVE_QTY_IN_LOWER_RATIO
                    or ratio > _WSOL_NATIVE_QTY_IN_UPPER_RATIO
                ):
                    _log_best_effort(
                        self.logger.warning,
                        "WSOL native-lamport fallback for %s rejected: native_qty_in=%s pool_gain=%s ratio=%s out of bounds",
                        tx_signature,
                        native_qty_in,
                        pool_gain_wsol,
                        ratio,
                    )
                    continue
                spent_by_mint[candidate_mint] = native_qty_in
                qty_in_native_fallback_used = True
                _log_best_effort(
                    self.logger.info,
                    "Recovered WSOL qty_in for %s via native-lamport delta (validated against pool gain ratio=%s)",
                    tx_signature,
                    ratio,
                )

            if qty_out <= 0:
                await self._record_recovery_outcome_best_effort(
                    stage="chain_reconstruction", result="failed"
                )
                return BuyReconstructionResult(
                    receipt=None,
                    failure_reason="output token delta missing",
                )

            if settlement_mint is not None and stable_settlement_hint is None:
                qty_in = spent_by_mint.get(settlement_mint)
                if qty_in is None:
                    await self._record_recovery_outcome_best_effort(
                        stage="chain_reconstruction", result="failed"
                    )
                    return BuyReconstructionResult(
                        receipt=None,
                        failure_reason=(
                            f"configured settlement mint {settlement_mint} not observed on-chain"
                        ),
                    )
                input_mint = settlement_mint
            elif settlement_mint is not None:
                explicit_spent_amount = spent_by_mint.get(settlement_mint)
                other_stable_spends = {
                    mint: amount
                    for mint, amount in spent_by_mint.items()
                    if mint != settlement_mint
                }
                if explicit_spent_amount is None or other_stable_spends:
                    await self._record_recovery_outcome_best_effort(
                        stage="chain_reconstruction", result="ambiguous"
                    )
                    _log_best_effort(
                        self.logger.warning,
                        "Ambiguous stable-funded BUY reconstruction for %s: "
                        "hint=%s spent_by_mint=%s",
                        tx_signature,
                        settlement_mint,
                        spent_by_mint,
                    )
                    return BuyReconstructionResult(
                        receipt=None,
                        failure_reason="ambiguous stable deltas for hinted settlement rail",
                    )
                input_mint = settlement_mint
                qty_in = explicit_spent_amount
            else:
                if len(spent_by_mint) != 1:
                    outcome = "ambiguous" if spent_by_mint else "failed"
                    await self._record_recovery_outcome_best_effort(
                        stage="chain_reconstruction", result=outcome
                    )
                    if spent_by_mint:
                        _log_best_effort(
                            self.logger.warning,
                            "Ambiguous stable-funded BUY reconstruction for %s: "
                            "spent_by_mint=%s",
                            tx_signature,
                            spent_by_mint,
                        )
                    return BuyReconstructionResult(
                        receipt=None,
                        failure_reason=(
                            "ambiguous stable deltas"
                            if spent_by_mint
                            else "no stable input delta observed"
                        ),
                    )
                input_mint, qty_in = next(iter(spent_by_mint.items()))

            if qty_in <= 0:
                await self._record_recovery_outcome_best_effort(
                    stage="chain_reconstruction", result="failed"
                )
                return BuyReconstructionResult(
                    receipt=None,
                    failure_reason="input amount non-positive",
                )

            price = qty_in / qty_out
            await self._record_recovery_outcome_best_effort(
                stage="chain_reconstruction", result="recovered"
            )

            receipt: dict[str, Any] = {
                "tx_sig": tx_signature,
                "price_usd": price,
                "qty_in": qty_in,
                "qty_out": qty_out,
                "fee_lamports": (
                    int(fee_lamports) if isinstance(fee_lamports, (int, float)) else 0
                ),
                "input_mint": input_mint,
                "output_mint": output_mint,
                "slippage_bps": 0,
                "slot": slot,
                "block_time": block_time,
                "fill_actualized": True,
            }
            if qty_in_native_fallback_used and input_mint == WSOL_MINT_ADDRESS:
                # qty_in came from the wallet's native-lamport delta rather
                # than a direct token-balance observation. The downstream
                # WSOL accounting normalization back-solves fx_rate from
                # qty_in, so flag the rate as estimated to avoid downstream
                # consumers (P&L, dashboards) treating it as the exact
                # on-chain SOL/USD rate.
                receipt["fx_estimated"] = True
                receipt["qty_in_source"] = "native_lamport_delta"
            return BuyReconstructionResult(
                receipt=receipt,
                failure_reason=None,
            )
        except Exception as e:
            await self._record_recovery_outcome_best_effort(
                stage="chain_reconstruction", result="error"
            )
            _log_best_effort(
                self.logger.error,
                f"reconstruct_buy_from_chain failed for {tx_signature}: {e}",
            )
            detail = str(e).strip()
            return BuyReconstructionResult(
                receipt=None,
                failure_reason=(
                    f"unexpected error: {detail}"
                    if detail
                    else f"unexpected error: {type(e).__name__}"
                ),
            )

    async def reconstruct_buy_from_chain(
        self,
        tx_signature: str,
        output_mint: str,
        settlement_mint: str | None = None,
    ) -> Optional[Dict[str, Any]]:
        """Backward-compatible wrapper returning only the reconstructed receipt."""
        result = await self.reconstruct_buy_from_chain_detailed(
            tx_signature,
            output_mint,
            settlement_mint=settlement_mint,
        )
        return result.receipt

    async def reconstruct_sell_from_chain_detailed(
        self,
        tx_signature: str,
        input_mint: str,
        output_mint: str,
    ) -> SellReconstructionResult:
        """Best-effort reconstruction of SELL receipt fields from tx meta."""
        if Signature is None or Confirmed is None:
            _log_best_effort(
                self.logger.warning,
                "Cannot reconstruct sell on-chain: Solana libraries missing.",
            )
            return SellReconstructionResult(
                receipt=None,
                failure_reason="solana libraries missing",
            )

        try:
            rpc_lookup_errors: list[str] = []
            rpc_client = getattr(self.executor, "rpc_client", None)
            value = None
            meta = None
            slot = None
            block_time = None

            if rpc_client is not None:
                try:
                    resp = await rpc_client.get_transaction(
                        Signature.from_string(tx_signature),
                        commitment=Confirmed,
                        max_supported_transaction_version=0,
                    )
                    value = (
                        resp.get("value")
                        if isinstance(resp, dict)
                        else getattr(resp, "value", None)
                    )
                    if value is not None:
                        if isinstance(value, dict):
                            meta = value.get("meta")
                            slot = value.get("slot")
                            block_time = value.get("blockTime")
                        else:
                            meta = getattr(value, "meta", None)
                            slot = getattr(value, "slot", None)
                            block_time = getattr(value, "block_time", None)
                except Exception as exc:
                    rpc_lookup_errors.append(self._describe_rpc_exception(exc))

            if value is None or not isinstance(meta, dict):
                raw_result = await self._fetch_transaction_meta_via_raw_rpc(
                    tx_signature
                )
                if raw_result is not None and isinstance(raw_result.get("meta"), dict):
                    if rpc_lookup_errors:
                        _log_best_effort(
                            self.logger.warning,
                            "RPC sell transaction lookup failed for %s; raw JSON-RPC fallback recovered meta. Errors: %s",
                            tx_signature,
                            "; ".join(rpc_lookup_errors),
                        )
                    else:
                        _log_best_effort(
                            self.logger.info,
                            "RPC sell client returned %s for %s; raw JSON-RPC fallback recovered meta",
                            "no value" if value is None else "value without meta",
                            tx_signature,
                        )
                    value = raw_result
                    meta = raw_result.get("meta")
                    slot = raw_result.get("slot")
                    block_time = raw_result.get("blockTime")

            if value is None:
                if rpc_lookup_errors:
                    _log_best_effort(
                        self.logger.warning,
                        "RPC sell transaction lookup failed for %s and raw JSON-RPC fallback returned no result: %s",
                        tx_signature,
                        "; ".join(rpc_lookup_errors),
                    )
                    return SellReconstructionResult(
                        receipt=None,
                        failure_reason="transaction meta missing",
                    )
                return SellReconstructionResult(
                    receipt=None,
                    failure_reason="transaction not found",
                )

            if not meta:
                return SellReconstructionResult(
                    receipt=None,
                    failure_reason="transaction meta missing",
                )

            def _get(obj: Any, attr: str, alt: str | None = None) -> Any:
                if obj is None:
                    return None
                if hasattr(obj, attr):
                    return getattr(obj, attr)
                if isinstance(obj, dict):
                    return obj.get(alt or attr)
                return None

            fee_lamports = _get(meta, "fee")
            if fee_lamports is None:
                fee_lamports = _get(meta, "fee", "fee")

            pre_tbs = _get(meta, "pre_token_balances", "preTokenBalances") or []
            post_tbs = _get(meta, "post_token_balances", "postTokenBalances") or []

            def _iter_rows(rows: Sequence[Any]) -> Any:
                for row in rows or []:
                    if isinstance(row, dict):
                        yield row
                    else:
                        try:
                            yield row.__dict__
                        except Exception:
                            continue

            wallet_owner = self._wallet_owner_hint()

            def _sum_amount(rows: Sequence[Any], mint: str) -> Decimal:
                total = Decimal("0")
                for row in _iter_rows(rows):
                    try:
                        if row.get("mint") != mint:
                            continue
                        owner = row.get("owner")
                        if wallet_owner and owner is not None and owner != wallet_owner:
                            continue
                        ui = (
                            row.get("uiTokenAmount") or row.get("ui_token_amount") or {}
                        )
                        amt_str = ui.get("amount")
                        decimals = ui.get("decimals")
                        if amt_str is not None and decimals is not None:
                            total += Decimal(str(amt_str)) / (
                                Decimal(10) ** int(decimals)
                            )
                            continue
                        ui_amount_string = ui.get("uiAmountString")
                        if ui_amount_string is not None:
                            total += Decimal(str(ui_amount_string))
                            continue
                        ui_amount = ui.get("uiAmount")
                        if ui_amount is not None:
                            total += Decimal(str(ui_amount))
                    except Exception:
                        continue
                return total

            pre_input = _sum_amount(pre_tbs, input_mint)
            post_input = _sum_amount(post_tbs, input_mint)
            qty_in = -(post_input - pre_input)

            pre_output = _sum_amount(pre_tbs, output_mint)
            post_output = _sum_amount(post_tbs, output_mint)
            qty_out = post_output - pre_output
            qty_out_native_fallback_used = False

            if qty_out <= 0 and output_mint == WSOL_MINT_ADDRESS:
                fee_lamports_int = 0
                if isinstance(fee_lamports, (int, float)):
                    fee_lamports_int = int(fee_lamports)
                native_qty_out = self._extract_wsol_native_qty_out(
                    meta=meta,
                    transaction_value=value,
                    fee_lamports=fee_lamports_int,
                    wallet_owner=wallet_owner or "",
                )
                if native_qty_out is not None and native_qty_out > 0:
                    non_wallet_loss_lamports = (
                        self._extract_wsol_non_wallet_net_loss_lamports(
                            pre_token_balances=pre_tbs,
                            post_token_balances=post_tbs,
                            iter_rows=_iter_rows,
                            wallet_owner=wallet_owner or "",
                        )
                    )
                    if non_wallet_loss_lamports > 0:
                        non_wallet_qty_out = Decimal(
                            non_wallet_loss_lamports
                        ) / Decimal(10**9)
                        ratio = native_qty_out / non_wallet_qty_out
                        if (
                            ratio >= _WSOL_NATIVE_QTY_IN_LOWER_RATIO
                            and ratio <= _WSOL_NATIVE_QTY_IN_UPPER_RATIO
                        ):
                            qty_out = non_wallet_qty_out
                            qty_out_native_fallback_used = True
                            _log_best_effort(
                                self.logger.info,
                                "Recovered WSOL qty_out for %s via non-wallet WSOL loss (validated against native gain ratio=%s)",
                                tx_signature,
                                ratio,
                            )
                        else:
                            _log_best_effort(
                                self.logger.warning,
                                "WSOL sell fallback for %s rejected: native_qty_out=%s non_wallet_qty_out=%s ratio=%s out of bounds",
                                tx_signature,
                                native_qty_out,
                                non_wallet_qty_out,
                                ratio,
                            )
                    else:
                        _log_best_effort(
                            self.logger.warning,
                            "WSOL sell fallback for %s rejected: no non-wallet WSOL loss observed",
                            tx_signature,
                        )

            if qty_in <= 0:
                return SellReconstructionResult(
                    receipt=None,
                    failure_reason="input token delta missing",
                )
            if qty_out <= 0:
                return SellReconstructionResult(
                    receipt=None,
                    failure_reason="output token delta missing",
                )

            receipt: dict[str, Any] = {
                "tx_sig": tx_signature,
                "price_usd": qty_out / qty_in,
                "qty_in": qty_in,
                "qty_out": qty_out,
                "fee_lamports": (
                    int(fee_lamports) if isinstance(fee_lamports, (int, float)) else 0
                ),
                "input_mint": input_mint,
                "output_mint": output_mint,
                "slippage_bps": 0,
                "slot": slot,
                "block_time": block_time,
                "fill_actualized": True,
            }
            if qty_out_native_fallback_used and output_mint == WSOL_MINT_ADDRESS:
                receipt["qty_out_source"] = "non_wallet_wsol_net_loss"
            return SellReconstructionResult(receipt=receipt, failure_reason=None)
        except Exception as exc:
            _log_best_effort(
                self.logger.error,
                f"reconstruct_sell_from_chain failed for {tx_signature}: {exc}",
            )
            return SellReconstructionResult(
                receipt=None,
                failure_reason=f"sell reconstruction error: {exc}",
            )

    async def _reconstruct_position_from_intent(
        self,
        intent: Dict[str, Any],
        claim: Dict[str, Any],
        sibling_intent_ids_to_fail: Sequence[str] | None = None,
    ) -> bool:
        """Reconstruct a position from a confirmed on-chain trade."""
        _log_best_effort(
            self.logger.warning,
            f"RECOVERY: Reconstructing position for {intent['pool_address']} "
            f"from tx {intent['tx_signature']}",
        )

        try:
            # Reconstruct deterministic values from chain
            reconstructed = await self.reconstruct_buy_from_chain(
                intent["tx_signature"],
                intent["token_address"],
                settlement_mint=(
                    str(intent["settlement_mint"])
                    if intent.get("settlement_mint") is not None
                    else None
                ),
            )
            if not reconstructed:
                _log_best_effort(
                    self.logger.error,
                    f"Could not reconstruct tx {intent['tx_signature']} "
                    f"for {intent['pool_address']}",
                )
                await self.flag_for_manual_reconciliation(
                    intent, "reconstruction_failed"
                )
                return False

            trade_size_usd = intent["amount_usd"]
            settlement_mint_value = reconstructed.get("input_mint") or intent.get(
                "settlement_mint"
            )
            if settlement_mint_value is None:
                settlement_mint_value = self._default_stable_settlement_mint()
            if settlement_mint_value is None:
                await self.flag_for_manual_reconciliation(
                    intent,
                    "reconstruction missing settlement_mint after chain analysis",
                )
                return False
            output_mint_value = reconstructed.get("output_mint") or intent.get(
                "token_address"
            )
            if output_mint_value is None:
                await self.flag_for_manual_reconciliation(
                    intent,
                    "reconstruction missing output_mint after chain analysis",
                )
                return False
            if str(output_mint_value) != str(intent["token_address"]):
                await self.flag_for_manual_reconciliation(
                    intent,
                    "reconstruction output_mint does not match intended token",
                )
                return False
            reconstructed["input_mint"] = str(settlement_mint_value)
            reconstructed["output_mint"] = str(output_mint_value)
            try:
                reconstructed = self._normalize_reconstructed_buy_receipt(
                    reconstructed,
                    trade_size_usd=trade_size_usd,
                )
            except ReceiptNormalizationError as exc:
                await self.flag_for_manual_reconciliation(
                    intent,
                    f"reconstruction normalization failed: {exc}",
                )
                return False

            try:
                route_exit_metadata = parse_route_specific_exit_metadata(claim)
            except RouteSpecificExitMetadataError as exc:
                await self.flag_for_manual_reconciliation(
                    intent,
                    f"invalid route-specific exit metadata on stale claim: {exc}",
                )
                return False

            target_multiple = (
                None
                if getattr(self.config, "TRADING_USE_LEGACY_EXIT_ENRICHMENT", False)
                else Decimal(
                    str(getattr(self.config, "S1_TARGET_MULTIPLE", Decimal("4.0")))
                )
            )
            max_hold_hours = int(getattr(self.config, "S1_MAX_HOLD_HOURS", 6))
            if route_exit_metadata is not None:
                if route_exit_metadata.target_multiple is not None:
                    target_multiple = route_exit_metadata.target_multiple
                if route_exit_metadata.max_hold_hours is not None:
                    max_hold_hours = route_exit_metadata.max_hold_hours

            # Reconstruct within a transaction
            async with self.db_core.transaction_session() as session:
                # Clear the stale claim
                await self.db.clear_stale_claim(session, claim["pool_address"])

                # Create position record with reconstructed price/qty
                position_id = await self.db.insert_open_position(
                    pool_address=intent["pool_address"],
                    token_mint_address=intent["token_address"],
                    tx_sig_entry=intent["tx_signature"],
                    entry_price_usd=Decimal(str(reconstructed["price_usd"])),
                    entry_qty=Decimal(str(reconstructed["qty_out"])),
                    settlement_mint=str(settlement_mint_value),
                    target_multiple=target_multiple,
                    max_hold_hours=max_hold_hours,
                    session=session,
                )

                if isinstance(position_id, PositionExists):
                    await self.flag_for_manual_reconciliation(
                        intent,
                        "duplicate replay detected: position already exists for tx_signature",
                        session=session,
                    )
                    return False
                if isinstance(position_id, PositionCreateFailed):
                    await self.flag_for_manual_reconciliation(
                        intent,
                        position_id.message or "position reconstruction failed",
                        session=session,
                    )
                    return False

                # Log the reconstructed trade
                if isinstance(reconstructed, dict):
                    reconstructed["pool_address"] = intent["pool_address"]
                await self.trade_logger.log_buy(
                    reconstructed,
                    position_id.position_id,
                    trade_size_usd,
                    session=session,
                )

                get_pending_reservation_id = getattr(
                    self.db, "get_pending_reservation_id_for_pool", None
                )
                if callable(get_pending_reservation_id):
                    reservation_id = await get_pending_reservation_id(
                        intent["pool_address"],
                        session=session,
                    )
                    if reservation_id is not None:
                        # Commit fee-inclusive cost for the
                        # reconstructed reservation so bankroll and PnL stay
                        # aligned with the main success path.
                        receipt_for_cost: dict[str, Any] = (
                            reconstructed if isinstance(reconstructed, dict) else {}
                        )
                        actual_cost_usd = (
                            await self.trade_logger.compute_buy_actual_cost_usd(
                                receipt_for_cost, trade_size_usd
                            )
                        )
                        commit_result = await self.bankroll.commit_reservation(
                            reservation_id=reservation_id,
                            actual_cost_usd=actual_cost_usd,
                            session=session,
                        )
                        if not isinstance(commit_result, ReservationCommitted):
                            raise RuntimeError(
                                "Failed to commit recovered reservation "
                                f"{reservation_id} for {intent['pool_address']}"
                            )

                # Mark prediction as processed
                await self.db.clear_claims_and_mark_processed(
                    session, [intent["pool_address"]]
                )

                # Mark intent as reconciled
                await self.db.update_intent_reconciled(session, intent["intent_id"])
                for sibling_intent_id in sibling_intent_ids_to_fail or ():
                    await self.db.update_intent_failed(
                        sibling_intent_id,
                        session=session,
                    )

                _log_best_effort(
                    self.logger.warning,
                    f"RECOVERED: Position {position_id.position_id} reconstructed "
                    f"from tx {intent['tx_signature']}",
                )

        except Exception as e:
            _log_best_effort(
                self.logger.error,
                f"Failed to reconstruct position: {e}",
                exc_info=True,
            )
            await self.flag_for_manual_reconciliation(intent, str(e))
            return False

        try:
            await self.metrics.increment_positions_recovered()
        except Exception as exc:
            _log_best_effort(
                self.logger.warning,
                "Failed to record recovered-position metric for %s: %s",
                intent["pool_address"],
                exc,
            )
        return True

    async def flag_for_manual_reconciliation(
        self, intent: Dict[str, Any], reason: str, session: Any | None = None
    ) -> None:
        """Flag an intent for manual reconciliation when automatic recovery fails."""
        try:
            if session is None:
                async with self.db_core.transaction_session() as session:
                    await self.db.update_intent_manual_reconciliation(
                        session,
                        intent["intent_id"],
                        reason,
                        intent.get("tx_signature"),
                    )
            else:
                await self.db.update_intent_manual_reconciliation(
                    session, intent["intent_id"], reason, intent.get("tx_signature")
                )

            _log_best_effort(
                self.logger.critical,
                f"MANUAL RECONCILIATION REQUIRED: Pool {intent['pool_address']}, "
                f"Tx {intent.get('tx_signature')}, Reason: {reason}",
            )
            await self._record_recovery_outcome_best_effort(
                stage="manual_reconciliation", result="flagged"
            )
        except Exception as e:
            _log_best_effort(
                self.logger.error, f"Failed to flag for manual reconciliation: {e}"
            )
