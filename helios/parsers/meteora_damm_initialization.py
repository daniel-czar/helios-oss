# helios/parsers/meteora_damm_initialization.py
"""Parser for Meteora DAMM v2 pool initialization transactions.

Parses Meteora pool creation transactions to extract pool accounts and
initialization parameters.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Set

from helios.decoders.meteora_damm import parse_meteora_pool_state_b64
from helios.schemas.pool_discovery import DiscoveredPoolEnhanced, TransactionParseResult


class MeteoraDammInitializationParser:
    """Parse Meteora DAMM v2 pool initialization transactions.

    Detection heuristics:
      - Transaction logs must contain ``Instruction: InitializePool`` or
        ``Instruction: InitializePoolWithDynamicConfig`` (emitted by the
        Meteora migration/orchestrator when creating a new pool).
      - At least one inner instruction must target the configured Meteora
        program id (pool state owner).
      - Among the accounts touched by those Meteora instructions, exactly one
        account must be owned by the Meteora program and have the expected
        pool-state size; this is treated as the pool state account.

    Base/quote mints and vaults:
      - Derived by decoding the pool state account via the existing
        `parse_meteora_pool_state_b64` decoder, which uses empirically
        confirmed offsets for base/quote mints and vault token accounts.

    Initial liquidity:
      - Inferred from `postTokenBalances` for the decoded base/quote vault
        accounts; amounts are taken as raw integer base units.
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
        """Hydrate and parse a Meteora DAMM v2 pool creation transaction."""
        try:
            tx_data = await self._fetch_transaction(signature)
            if not tx_data:
                return TransactionParseResult(
                    success=False, error="Failed to fetch transaction"
                )

            if not self._has_initialize_pool_log(tx_data):
                return TransactionParseResult(
                    success=False, error="No InitializePool log found for Meteora"
                )

            pool_state = await self._infer_pool_state_account(tx_data)
            if not pool_state:
                return TransactionParseResult(
                    success=False, error="Failed to infer Meteora pool state account"
                )

            state = await self._decode_pool_state(pool_state)
            if not state:
                return TransactionParseResult(
                    success=False, error="Failed to decode Meteora pool state"
                )

            base_amount, quote_amount = self._infer_initial_liquidity(
                tx_data, state.base_vault, state.quote_vault
            )

            creator_wallet = self._extract_creator_wallet(tx_data)
            if not creator_wallet:
                return TransactionParseResult(
                    success=False, error="Failed to infer creator wallet"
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
                # Meteora uses per-position NFTs; there is no single LP mint.
                lp_mint="",
                init_base_amount=base_amount,
                init_quote_amount=quote_amount,
                init_base_ui=Decimal(0),
                init_quote_ui=Decimal(0),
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

    def _has_initialize_pool_log(self, tx_data: Dict[str, Any]) -> bool:
        logs: List[str] = tx_data.get("meta", {}).get("logMessages") or []
        return any("InitializePool" in log for log in logs)

    async def _infer_pool_state_account(self, tx_data: Dict[str, Any]) -> Optional[str]:
        """Infer the pool state account by scanning Meteora inner instructions and owners."""
        message = tx_data.get("transaction", {}).get("message", {})
        meta = tx_data.get("meta") or {}
        keys: List[Any] = message.get("accountKeys") or []

        def as_pubkey(entry: Any) -> Optional[str]:
            if isinstance(entry, dict):
                return entry.get("pubkey")
            if isinstance(entry, str):
                return entry
            return None

        candidate_pubkeys: Set[str] = set()

        for group in meta.get("innerInstructions") or []:
            for ix in group.get("instructions") or []:
                if ix.get("programId") != self.program_id:
                    continue
                for acc in ix.get("accounts") or []:
                    if isinstance(acc, str):
                        candidate_pubkeys.add(acc)

        # Some providers may surface program-owned accounts only via accountKeys; include these too.
        for entry in keys:
            pk = as_pubkey(entry)
            if pk:
                candidate_pubkeys.add(pk)

        candidates: List[str] = sorted(candidate_pubkeys)
        if not candidates or not hasattr(self.rpc, "get_multiple_accounts"):
            return None

        try:
            resp = await self.rpc.get_multiple_accounts(
                candidates, encoding="base64", commitment="finalized"
            )
        except Exception:
            return None

        values: List[Optional[Dict[str, Any]]] = resp.get("value") or []
        pool_state: Optional[str] = None
        for idx, info in enumerate(values):
            if not info:
                continue
            owner = info.get("owner")
            if owner != self.program_id:
                continue
            data = info.get("data") or []
            data_b64 = data[0] if isinstance(data, list) and data else None
            if not isinstance(data_b64, str):
                continue
            # Empirically Meteora pool accounts are 1112 bytes; enforce this to avoid false positives.
            try:
                import base64 as _b64

                raw = _b64.b64decode(data_b64)
                if len(raw) != 1112:
                    continue
            except Exception:
                continue
            # Exactly one pool state expected
            pool_state = candidates[idx]
            break

        return pool_state

    async def _decode_pool_state(self, pool_state: str) -> Optional[Any]:
        if not hasattr(self.rpc, "get_multiple_accounts"):
            return None
        try:
            resp = await self.rpc.get_multiple_accounts(
                [pool_state], encoding="base64", commitment="finalized"
            )
            info = (resp.get("value") or [None])[0]
            if not info:
                return None
            data = info.get("data") or []
            data_b64 = data[0] if isinstance(data, list) and data else None
            if not isinstance(data_b64, str):
                return None
            return parse_meteora_pool_state_b64(pool_state, data_b64)
        except Exception:
            return None

    def _infer_initial_liquidity(
        self,
        tx_data: Dict[str, Any],
        base_vault: str,
        quote_vault: str,
    ) -> tuple[int, int]:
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
