# helios/parsers/raydium_clmm_initialization.py
"""Parser for Raydium CLMM pool initialization transactions.

Parses Raydium CLMM pool creation (CreatePool) transactions to extract pool
accounts and initialization parameters.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from helios.constants import QUOTE_TOKEN_ADDRESSES_DEFAULT
from helios.schemas.pool_discovery import DiscoveredPoolEnhanced, TransactionParseResult


class RaydiumClmmInitializationParser:
    """Parse Raydium CLMM pool creation transactions (CreatePool).

    Detection heuristics:
      - Transaction must contain a top-level instruction for the configured
        Raydium CLMM program id.
      - Logs must include ``Instruction: CreatePool`` for that program.
      - The first such instruction is treated as the pool initialization,
        with the third account taken as the newly created pool state.

    Base/quote vaults and mints are inferred from postTokenBalances where
    the owner is the pool state; the quote mint is chosen from the global
    quote-token allow list, the remaining pool-owned mint is treated as base.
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
        """Parse a CLMM pool CreatePool transaction into DiscoveredPoolEnhanced."""
        try:
            tx_data = await self._fetch_transaction(signature)
            if not tx_data:
                return TransactionParseResult(
                    success=False, error="Failed to fetch transaction"
                )

            if not self._has_create_pool_log(tx_data):
                return TransactionParseResult(
                    success=False, error="No CreatePool log found for CLMM"
                )

            clmm_ix = self._find_create_pool_instruction(tx_data)
            if not clmm_ix:
                return TransactionParseResult(
                    success=False, error="No CreatePool instruction found for CLMM"
                )

            pool_state = self._extract_pool_state(clmm_ix)
            if not pool_state:
                return TransactionParseResult(
                    success=False, error="Failed to infer CLMM pool state account"
                )

            base, quote = self._extract_pool_tokens(tx_data, pool_state)
            if not base or not quote:
                return TransactionParseResult(
                    success=False, error="Failed to infer base/quote vaults for CLMM"
                )

            creator_wallet = self._extract_creator_wallet(tx_data)
            if not creator_wallet:
                return TransactionParseResult(
                    success=False, error="Failed to infer creator wallet"
                )

            lp_mint = (
                ""  # CLMM LP/position NFT mint is not used by downstream logic here.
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
                base_mint=base["mint"],
                quote_mint=quote["mint"],
                base_vault=base["account"],
                quote_vault=quote["account"],
                lp_mint=lp_mint,
                init_base_amount=base["amount"],
                init_quote_amount=quote["amount"],
                init_base_ui=Decimal(0),
                init_quote_ui=Decimal(0),
                # CLMM does not rely on an external OpenBook market.
                market_id="",
                creator_wallet=creator_wallet,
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
            if not result or result.get("error"):
                return None
            return result.get("result") if "result" in result else result
        except Exception:
            return None

    def _has_create_pool_log(self, tx_data: Dict[str, Any]) -> bool:
        logs: List[str] = tx_data.get("meta", {}).get("logMessages") or []
        return any("Instruction: CreatePool" in log for log in logs)

    def _find_create_pool_instruction(
        self, tx_data: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        message = tx_data.get("transaction", {}).get("message", {})
        instructions: List[Dict[str, Any]] = message.get("instructions") or []
        for ix in instructions:
            if ix.get("programId") == self.program_id:
                accounts = ix.get("accounts") or []
                if isinstance(accounts, list) and len(accounts) >= 3:
                    return ix
        return None

    def _extract_pool_state(self, instruction: Dict[str, Any]) -> Optional[str]:
        accounts: List[str] = instruction.get("accounts") or []
        if len(accounts) < 3:
            return None
        return accounts[2]

    def _extract_pool_tokens(
        self,
        tx_data: Dict[str, Any],
        pool_state: str,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        meta = tx_data.get("meta") or {}
        message = tx_data.get("transaction", {}).get("message", {})
        keys: List[Any] = message.get("accountKeys") or []

        def index_to_pubkey(index: int) -> Optional[str]:
            if not isinstance(index, int) or index < 0 or index >= len(keys):
                return None
            entry = keys[index]
            if isinstance(entry, dict):
                return entry.get("pubkey")
            if isinstance(entry, str):
                return entry
            return None

        pool_owned: List[Dict[str, Any]] = []
        for tb in meta.get("postTokenBalances") or []:
            if tb.get("owner") != pool_state:
                continue
            account_index = tb.get("accountIndex")
            mint = tb.get("mint")
            ui = tb.get("uiTokenAmount") or {}
            amount_raw = ui.get("amount")
            if account_index is None or mint is None or amount_raw is None:
                continue
            account = index_to_pubkey(account_index)
            if not account:
                continue
            try:
                amount = int(amount_raw)
            except (TypeError, ValueError):
                continue
            pool_owned.append(
                {
                    "account": account,
                    "mint": mint,
                    "amount": amount,
                }
            )

        if len(pool_owned) != 2:
            return None, None

        base: Optional[Dict[str, Any]] = None
        quote: Optional[Dict[str, Any]] = None
        for entry in pool_owned:
            if entry["mint"] in QUOTE_TOKEN_ADDRESSES_DEFAULT:
                quote = entry
            else:
                base = entry
        return base, quote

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
