# helios/parsers/raydium_cpmm_initialization.py
"""Parser for Raydium CPMM pool initialization transactions.

Parses Raydium CPMM pool creation (Initialize) transactions to extract pool
accounts and initialization parameters.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from helios.decoders.raydium_cpmm import parse_raydium_cpmm_pool_state_b64
from helios.schemas.pool_discovery import DiscoveredPoolEnhanced, TransactionParseResult


class RaydiumCpmmInitializationParser:
    """Parse Raydium CPMM pool creation transactions (Initialize).

    Detection heuristics:
      - Transaction must contain at least one instruction targeting the
        configured Raydium CPMM program id (top-level or inner).
      - Logs must include a CPMM-specific initialize marker; empirically,
        pool creation emits a ``liquidity:...`` log line alongside the
        CPMM program invocation.
      - The first CPMM instruction is treated as the pool initialization,
        and its fourth account (index 3) is the pool state account.

    Base/quote mints and vault token accounts are derived by decoding the
    CPMM pool state via ``parse_raydium_cpmm_pool_state_b64``, which uses
    confirmed offsets for token_0/token_1 vaults and mints.

    Initial liquidity is inferred from ``postTokenBalances`` for the
    decoded base/quote vault accounts; amounts are taken as raw integers
    in base units.
    """

    def __init__(self, rpc_client: Any, *, program_id: str) -> None:
        self.rpc = rpc_client
        self.program_id = program_id

    async def parse_transaction(
        self,
        signature: str,
        slot: int,
        timestamp: datetime,
    ) -> TransactionParseResult:
        """Parse a Raydium CPMM Initialize transaction into DiscoveredPoolEnhanced.

        Args:
            signature: Transaction signature to hydrate via RPC.
            slot: Slot at which the transaction was observed.
            timestamp: Pipeline timestamp used as a fallback when blockTime is missing.

        Returns:
            TransactionParseResult with a populated DiscoveredPoolEnhanced on success,
            or an error description when parsing fails.
        """
        try:
            tx_data = await self._fetch_transaction(signature)
            if not tx_data:
                return TransactionParseResult(
                    success=False, error="Failed to fetch transaction"
                )

            if not self._has_initialize_log(tx_data):
                return TransactionParseResult(
                    success=False,
                    error="No Raydium CPMM Initialize log marker found",
                )

            init_ix = self._find_initialize_instruction(tx_data)
            if not init_ix:
                return TransactionParseResult(
                    success=False,
                    error="No Raydium CPMM initialize instruction found",
                )

            pool_state = self._extract_pool_state(init_ix)
            if not pool_state:
                return TransactionParseResult(
                    success=False,
                    error="Failed to infer Raydium CPMM pool state account",
                )

            state = await self._decode_pool_state(pool_state)
            if not state:
                return TransactionParseResult(
                    success=False,
                    error="Failed to decode Raydium CPMM pool state",
                )

            base_amount, quote_amount = self._infer_initial_liquidity(
                tx_data,
                state.base_vault,
                state.quote_vault,
            )

            creator_wallet = self._extract_creator_wallet(tx_data)
            if not creator_wallet:
                return TransactionParseResult(
                    success=False,
                    error="Failed to infer creator wallet",
                )

            block_time = tx_data.get("blockTime")
            if isinstance(block_time, int) and block_time > 0:
                open_time = datetime.fromtimestamp(block_time, tz=timezone.utc)
            else:
                open_time = timestamp

            pool = DiscoveredPoolEnhanced(
                pool_id=pool_state,
                program_id=self.program_id,
                init_tx=signature,
                open_slot=slot,
                open_time=open_time,
                discovered_at=datetime.now(timezone.utc),
                base_mint=state.base_mint or "",
                quote_mint=state.quote_mint or "",
                base_vault=state.base_vault,
                quote_vault=state.quote_vault,
                lp_mint=state.lp_mint or "",
                init_base_amount=base_amount,
                init_quote_amount=quote_amount,
                init_base_ui=Decimal(0),
                init_quote_ui=Decimal(0),
                # CPMM pools do not use an external orderbook market.
                market_id="",
                creator_wallet=creator_wallet,
                # Pool creation fee semantics differ from Raydium V4; for now,
                # surface 0 and let validation be program-aware.
                creation_fee=Decimal(0),
            )

            return TransactionParseResult(success=True, pool=pool, raw_data=tx_data)
        except Exception as exc:  # pragma: no cover - defensive envelope
            return TransactionParseResult(success=False, error=f"Parse error: {exc}")

    async def _fetch_transaction(self, signature: str) -> Optional[Dict[str, Any]]:
        try:
            result = await self.rpc.call(
                "getTransaction",
                [
                    signature,
                    {
                        "encoding": "jsonParsed",
                        "commitment": "finalized",
                        "maxSupportedTransactionVersion": 0,
                    },
                ],
            )
            if not result or (isinstance(result, dict) and result.get("error")):
                return None
            if isinstance(result, dict) and "result" in result:
                return result.get("result")
            return result
        except Exception:
            return None

    def _has_initialize_log(self, tx_data: Dict[str, Any]) -> bool:
        meta = tx_data.get("meta") or {}
        logs: List[str] = meta.get("logMessages") or []
        if not logs:
            return False
        has_program_log = any(self.program_id in log for log in logs)
        has_liquidity_log = any("liquidity:" in log for log in logs)
        return bool(has_program_log and has_liquidity_log)

    def _find_initialize_instruction(
        self, tx_data: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        message = tx_data.get("transaction", {}).get("message", {})
        meta = tx_data.get("meta") or {}

        candidates: List[Tuple[str, int, Dict[str, Any]]] = []

        for idx, ix in enumerate(message.get("instructions") or []):
            if ix.get("programId") == self.program_id:
                candidates.append(("top", idx, ix))

        for group in meta.get("innerInstructions") or []:
            group_index = group.get("index")
            for idx, ix in enumerate(group.get("instructions") or []):
                if ix.get("programId") == self.program_id:
                    candidates.append((f"inner[{group_index}]", idx, ix))

        if not candidates:
            return None

        # Empirically there is a single CPMM Initialize instruction with 20 accounts,
        # pool_state at index 3. Prefer that shape; fall back to the first match.
        for _, _, ix in candidates:
            accounts = ix.get("accounts") or []
            if isinstance(accounts, list) and len(accounts) >= 4:
                return ix
        return candidates[0][2]

    def _extract_pool_state(self, instruction: Dict[str, Any]) -> Optional[str]:
        accounts: List[Any] = instruction.get("accounts") or []
        if len(accounts) < 4:
            return None
        pool_state = accounts[3]
        if isinstance(pool_state, str):
            return pool_state
        return None

    async def _decode_pool_state(self, pool_state: str) -> Optional[Any]:
        if not hasattr(self.rpc, "get_multiple_accounts"):
            return None
        try:
            resp = await self.rpc.get_multiple_accounts(
                [pool_state],
                encoding="base64",
                commitment="finalized",
            )
            info = (resp.get("value") or [None])[0]
            if not info:
                return None
            data = info.get("data") or []
            data_b64 = data[0] if isinstance(data, list) and data else None
            if not isinstance(data_b64, str):
                return None
            return parse_raydium_cpmm_pool_state_b64(pool_state, data_b64)
        except Exception:
            return None

    def _infer_initial_liquidity(
        self,
        tx_data: Dict[str, Any],
        base_vault: str,
        quote_vault: str,
    ) -> Tuple[int, int]:
        """Infer initial base/quote amounts from postTokenBalances."""
        message = tx_data.get("transaction", {}).get("message", {})
        keys: List[Any] = message.get("accountKeys") or []
        meta = tx_data.get("meta") or {}

        def index_to_pubkey(index: int) -> Optional[str]:
            if not isinstance(index, int) or index < 0 or index >= len(keys):
                return None
            entry = keys[index]
            if isinstance(entry, dict):
                return entry.get("pubkey")
            if isinstance(entry, str):
                return entry
            return None

        base_amount = 0
        quote_amount = 0

        for tb in meta.get("postTokenBalances") or []:
            idx = tb.get("accountIndex")
            acct = index_to_pubkey(idx) if idx is not None else None
            if not acct:
                continue
            ui = tb.get("uiTokenAmount") or {}
            amount_raw = ui.get("amount")
            if amount_raw is None:
                continue
            try:
                amount = int(amount_raw)
            except (TypeError, ValueError):
                continue
            if acct == base_vault:
                base_amount = amount
            elif acct == quote_vault:
                quote_amount = amount

        return base_amount, quote_amount

    def _extract_creator_wallet(self, tx_data: Dict[str, Any]) -> Optional[str]:
        message = tx_data.get("transaction", {}).get("message", {})
        keys: List[Any] = message.get("accountKeys") or []
        for entry in keys:
            if isinstance(entry, dict) and entry.get("signer"):
                return entry.get("pubkey")
        if keys:
            first = keys[0]
            if isinstance(first, dict):
                return first.get("pubkey")
            if isinstance(first, str):
                return first
        return None
