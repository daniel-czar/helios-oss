# helios/parsers/pumpswap_initialization.py
"""Parser for Pump.fun AMM pool initialization transactions.

Parses Pumpswap pool creation transactions to extract pool accounts and
initialization parameters.
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
from decimal import Decimal
from typing import Any, Dict, Optional, Tuple, List

from helios.constants import QUOTE_TOKEN_ADDRESSES_DEFAULT
from helios.schemas.pool_discovery import DiscoveredPoolEnhanced, TransactionParseResult


logger = logging.getLogger(__name__)


class PumpswapInitializationParser:
    """Parse Pump.fun AMM pool creation transactions.

    Detection heuristics:
      - Transaction must create a PumpSwap pool for the configured AMM program.
      - Logs must contain ``Instruction: CreatePool``.
      - A direct PumpSwap instruction or an indirect creation instruction that
        references the PumpSwap program must be present.
      - The pool-state account may need to be inferred from pool-owned
        post-token balances for some hybrid creation shapes.
      - Pool-owned token accounts are inferred from ``postTokenBalances`` where
        ``owner == pool_state``; quote mint is chosen from the configured quote
        token allow-list, the other becomes base.

    The parser is intentionally strict – any deviation (missing logs, missing
    pool-owned vaults, or ambiguous mints) yields a failed parse result rather
    than a partial pool.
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
        """Parse a Pump.fun pool creation transaction into DiscoveredPoolEnhanced.

        Args:
            signature: Transaction signature to hydrate via RPC.
            slot: Slot at which the transaction was observed.
            timestamp: Latest pipeline timestamp (used as fallback when blockTime is missing).

        Returns:
            TransactionParseResult with a populated DiscoveredPoolEnhanced on success.
        """
        try:
            tx_data = await self._fetch_transaction(signature)
            if not tx_data:
                return TransactionParseResult(
                    success=False, error="Failed to fetch transaction"
                )

            if not self._has_create_pool_log(tx_data):
                return TransactionParseResult(
                    success=False, error="No CreatePool log found"
                )

            pump_instructions = self._find_pumpswap_instructions(tx_data)
            if not pump_instructions:
                return TransactionParseResult(
                    success=False, error="No Pump.fun create pool instruction found"
                )

            pool_state = self._infer_pool_state(tx_data, pump_instructions)
            if not pool_state:
                return TransactionParseResult(
                    success=False, error="Failed to infer pool state"
                )

            base, quote = self._extract_pool_tokens(tx_data, pool_state)
            if not base or not quote:
                return TransactionParseResult(
                    success=False, error="Failed to infer base/quote vaults"
                )

            creator_wallet = self._extract_creator_wallet(tx_data)
            if not creator_wallet:
                return TransactionParseResult(
                    success=False, error="Failed to infer creator wallet"
                )

            lp_mint = self._extract_lp_mint(
                tx_data,
                creator_wallet=creator_wallet,
                pool_state=pool_state,
                pool_mints={base["mint"], quote["mint"]},
            )
            if not lp_mint:
                return TransactionParseResult(
                    success=False, error="Failed to infer LP mint"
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
                # Pump.fun AMM does not use an external orderbook market.
                market_id="",
                creator_wallet=creator_wallet,
                # Pool creation fee semantics differ from Raydium; for now,
                # surface 0 and let validation be program-aware.
                creation_fee=Decimal(0),
            )

            return TransactionParseResult(success=True, pool=pool, raw_data=tx_data)
        except Exception as exc:  # pragma: no cover - defensive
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

    def _find_pumpswap_instructions(
        self, tx_data: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        message = tx_data.get("transaction", {}).get("message", {})
        instructions: List[Dict[str, Any]] = message.get("instructions", [])
        matches: List[Dict[str, Any]] = []
        for ix in instructions:
            normalized = self._normalize_instruction(ix, message)
            accounts = normalized.get("accounts") or []
            program_id = normalized.get("programId")
            if program_id == self.program_id:
                matches.append(normalized)
                continue
            if isinstance(accounts, list) and self.program_id in accounts:
                matches.append(normalized)
        return matches

    def _normalize_instruction(
        self,
        instruction: Dict[str, Any],
        message: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Normalize parsed and compiled instruction shapes to pubkey-based fields."""
        normalized = dict(instruction)
        account_keys: List[Any] = message.get("accountKeys") or []

        program_id = instruction.get("programId")
        if not isinstance(program_id, str):
            program_index = instruction.get("programIdIndex")
            if isinstance(program_index, int):
                resolved_program_id = self._pubkey_from_message_key(
                    account_keys,
                    program_index,
                )
                if resolved_program_id is not None:
                    normalized["programId"] = resolved_program_id

        accounts = instruction.get("accounts") or []
        if isinstance(accounts, list):
            resolved_accounts: List[str] = []
            for account in accounts:
                if isinstance(account, str):
                    resolved_accounts.append(account)
                    continue
                if isinstance(account, int):
                    resolved = self._pubkey_from_message_key(account_keys, account)
                    if resolved is not None:
                        resolved_accounts.append(resolved)
            normalized["accounts"] = resolved_accounts

        return normalized

    def _pubkey_from_message_key(
        self,
        account_keys: List[Any],
        index: int,
    ) -> Optional[str]:
        """Resolve one message account key index to its pubkey string."""
        if index < 0 or index >= len(account_keys):
            return None
        entry = account_keys[index]
        if isinstance(entry, dict):
            pubkey = entry.get("pubkey")
            return pubkey if isinstance(pubkey, str) and pubkey else None
        if isinstance(entry, str):
            return entry
        return None

    def _infer_pool_state(
        self,
        tx_data: Dict[str, Any],
        pump_instructions: List[Dict[str, Any]],
    ) -> Optional[str]:
        owner_candidates = self._pool_owner_candidates_from_post_token_balances(tx_data)
        if owner_candidates:
            for ix in pump_instructions:
                accounts = ix.get("accounts") or []
                matched_candidates = [
                    owner for owner in owner_candidates if owner in accounts
                ]
                if len(matched_candidates) == 1:
                    return matched_candidates[0]
                if matched_candidates:
                    first_account = accounts[0]
                    if (
                        isinstance(first_account, str)
                        and first_account in matched_candidates
                    ):
                        return first_account
            if len(owner_candidates) == 1:
                return owner_candidates[0]

        for ix in pump_instructions:
            accounts = ix.get("accounts") or []
            if not accounts:
                continue
            first_account = accounts[0]
            if isinstance(first_account, str) and first_account:
                return first_account
        return None

    def _pool_owner_candidates_from_post_token_balances(
        self, tx_data: Dict[str, Any]
    ) -> List[str]:
        meta = tx_data.get("meta") or {}
        owners: Dict[str, List[str]] = {}
        for tb in meta.get("postTokenBalances") or []:
            owner = tb.get("owner")
            mint = tb.get("mint")
            if not isinstance(owner, str) or not owner:
                continue
            if not isinstance(mint, str) or not mint:
                continue
            owners.setdefault(owner, []).append(mint)

        candidate_owners: List[str] = []
        for owner, mints in owners.items():
            has_quote = any(mint in QUOTE_TOKEN_ADDRESSES_DEFAULT for mint in mints)
            has_non_quote = any(
                mint not in QUOTE_TOKEN_ADDRESSES_DEFAULT for mint in mints
            )
            if has_quote and has_non_quote and len(mints) >= 2:
                candidate_owners.append(owner)
        return candidate_owners

    def _extract_pool_tokens(
        self,
        tx_data: Dict[str, Any],
        pool_state: str,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Infer base/quote mints and vault accounts owned by the pool."""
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
        # Defensive: if both mints are in the quote allow‑list (e.g., WSOL/USDC),
        # base remains None and validation will reject this as non‑target pool.
        if base is None:
            try:
                logger.debug(
                    "Pump.fun init: both mints in quote allow-list; base=None; pool_state=%s",
                    pool_state,
                )
            except Exception:
                pass
        return base, quote

    def _extract_lp_mint(
        self,
        tx_data: Dict[str, Any],
        *,
        creator_wallet: str | None = None,
        pool_state: str | None = None,
        pool_mints: set[str] | None = None,
    ) -> Optional[str]:
        meta = tx_data.get("meta") or {}
        lp_mints: set[str] = set()
        for group in meta.get("innerInstructions") or []:
            for ix in group.get("instructions") or []:
                parsed = ix.get("parsed") or {}
                if parsed.get("type") != "initializeMint2":
                    continue
                info = parsed.get("info") or {}
                mint = info.get("mint")
                if isinstance(mint, str):
                    lp_mints.add(mint)
        if len(lp_mints) == 1:
            return next(iter(lp_mints))
        if len(lp_mints) > 1:
            return None

        if not creator_wallet:
            return None

        excluded_mints = set(pool_mints or set())
        fallback_candidates: set[str] = set()
        for tb in meta.get("postTokenBalances") or []:
            if tb.get("owner") != creator_wallet:
                continue
            mint = tb.get("mint")
            if not isinstance(mint, str) or not mint or mint in excluded_mints:
                continue
            ui = tb.get("uiTokenAmount") or {}
            amount_raw = ui.get("amount")
            if not isinstance(amount_raw, str):
                continue
            try:
                amount = int(amount_raw)
            except (TypeError, ValueError):
                continue
            if amount <= 0:
                continue
            fallback_candidates.add(mint)

        if len(fallback_candidates) == 1:
            return next(iter(fallback_candidates))
        return None

    def _extract_creator_wallet(self, tx_data: Dict[str, Any]) -> Optional[str]:
        message = tx_data.get("transaction", {}).get("message", {})
        keys: List[Any] = message.get("accountKeys") or []
        # Prefer the first explicit signer as creator.
        for entry in keys:
            if isinstance(entry, dict) and entry.get("signer"):
                return entry.get("pubkey")
        # Fallback: first key in the message (legacy transactions)
        if keys:
            first = keys[0]
            if isinstance(first, dict):
                return first.get("pubkey")
            if isinstance(first, str):
                return first
        return None
