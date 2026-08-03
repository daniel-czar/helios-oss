# helios/backfill/decoders/vault_delta_base.py
"""Base decoder for AMMs using vault token account balance deltas to infer swap amounts."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple, Literal

from helios.schemas.volume import InstructionType, SwapDirection, SwapTransaction
from helios.utils.vault_balances import (
    build_token_balance_map,
    find_vault_deltas,
    get_account_keys,
)


logger = logging.getLogger(__name__)


class VaultDeltaDecoder:
    """Base decoder for AMMs that use vault token account balance deltas.

    Subclasses are expected to be constructed per pool with fully-resolved
    context (mints/decimals and vault addresses).

    Args:
        pool_id: Pool state account address.
        base_mint: Base token mint address.
        quote_mint: Quote token mint address.
        base_decimals: Decimals for base mint.
        quote_decimals: Decimals for quote mint.
        base_vault: SPL token account address holding base token reserves.
        quote_vault: SPL token account address holding quote token reserves.
    """

    def __init__(
        self,
        pool_id: str,
        base_mint: str,
        quote_mint: str,
        base_decimals: int,
        quote_decimals: int,
        base_vault: str,
        quote_vault: str,
    ) -> None:
        self.pool_id = pool_id
        self.base_mint = base_mint
        self.quote_mint = quote_mint
        self.base_decimals = int(base_decimals)
        self.quote_decimals = int(quote_decimals)
        self.base_vault = base_vault
        self.quote_vault = quote_vault

    def parse_swap(self, tx: Dict[str, Any]) -> Optional[SwapTransaction]:
        """Extract a SwapTransaction from a getTransaction payload.

        Returns None if the transaction does not contain a valid swap for the
        configured pool/vaults, or if the RPC metadata is missing/errored.
        """
        try:
            meta = tx.get("meta") or {}
            if meta.get("err"):
                return None

            pre_balances = meta.get("preTokenBalances") or []
            post_balances = meta.get("postTokenBalances") or []

            balance_map = self._build_balance_map(pre_balances, post_balances)
            base_delta, quote_delta = self._find_vault_deltas(tx, balance_map)

            if base_delta is None or quote_delta is None:
                return None

            # Skip non-swaps (no movement or same-sign deltas that look like LP ops).
            if base_delta == 0 and quote_delta == 0:
                return None
            if base_delta == 0 or quote_delta == 0:
                try:
                    logger.warning(
                        "ZERO_LEG_DELTA_SKIP sig=%s pool=%s base_delta=%s quote_delta=%s",
                        self._get_signature(tx),
                        self.pool_id,
                        base_delta,
                        quote_delta,
                    )
                except Exception:
                    pass
                return None
            if (base_delta > 0 and quote_delta > 0) or (
                base_delta < 0 and quote_delta < 0
            ):
                return None

            # Direction and trader-side amounts.
            #
            # Deltas are vault-side (pool reserves) in base units:
            #   delta = post_amount - pre_amount
            #
            # If base_delta > 0: base flowed *into* the pool vault → trader sold base.
            # If base_delta < 0: base flowed *out* of the pool vault → trader bought base.
            if base_delta > 0:
                direction = SwapDirection.BASE_TO_QUOTE
                input_token = "base"
                output_token = "quote"
                input_amount_raw = abs(base_delta)
                output_amount_raw = abs(quote_delta)
            else:
                direction = SwapDirection.QUOTE_TO_BASE
                input_token = "quote"
                output_token = "base"
                input_amount_raw = abs(quote_delta)
                output_amount_raw = abs(base_delta)

            signature = self._get_signature(tx)
            slot = int(tx.get("slot") or 0)
            block_time = tx.get("blockTime")
            # Backfill requires stable historical timestamps; skip swaps where
            # blockTime is missing instead of stamping with \"now\".
            if not block_time:
                return None
            timestamp = datetime.fromtimestamp(block_time, tz=timezone.utc)
            trader_wallet = self._get_trader_wallet(tx)

            instruction_index = 0
            inner_instruction_index = -1
            index_source: Optional[Literal["vault_delta_first_match"]] = None
            indices = self._find_instruction_indices(tx)
            if indices is not None:
                instruction_index, inner_instruction_index = indices
                index_source = "vault_delta_first_match"

            input_decimals = (
                self.quote_decimals if input_token == "quote" else self.base_decimals
            )
            output_decimals = (
                self.base_decimals if output_token == "base" else self.quote_decimals
            )
            input_amount_ui = Decimal(input_amount_raw) / (
                Decimal(10) ** input_decimals
            )
            output_amount_ui = Decimal(output_amount_raw) / (
                Decimal(10) ** output_decimals
            )

            swap = SwapTransaction(
                signature=signature,
                slot=slot,
                timestamp=timestamp,
                pool_id=self.pool_id,
                instruction_type=InstructionType.SWAP_BASE_IN,
                instruction_index=int(instruction_index),
                inner_instruction_index=int(inner_instruction_index),
                index_source=index_source,
                base_mint=self.base_mint,
                quote_mint=self.quote_mint,
                base_decimals=self.base_decimals,
                quote_decimals=self.quote_decimals,
                input_amount_raw=input_amount_raw,
                output_amount_raw=output_amount_raw,
                input_amount_ui=input_amount_ui,
                output_amount_ui=output_amount_ui,
                direction=direction,
                input_token=input_token,
                output_token=output_token,
                trader_wallet=trader_wallet,
                pool_coin_after=None,
                pool_pc_after=None,
            )

            # Attach post-swap reserves when available for TVL calculations.
            try:
                post_reserves = self.get_post_swap_reserves(tx)
                if post_reserves:
                    swap.pool_coin_after = post_reserves[0]
                    swap.pool_pc_after = post_reserves[1]
            except Exception:
                # Best-effort; leave reserves as None on any failure.
                pass

            return swap
        except Exception:
            return None

    def _find_instruction_indices(
        self, tx: Dict[str, Any]
    ) -> Optional[Tuple[int, int]]:
        """Best-effort determination of (instruction_index, inner_instruction_index).

        Uses a deterministic first-match strategy over outer + inner instructions
        for the configured PROGRAM_ID and pool/vault accounts. Returns None when
        indices cannot be determined.
        """
        try:
            program_id = getattr(self, "PROGRAM_ID", None)
            if not isinstance(program_id, str) or not program_id:
                return None

            message = (tx.get("transaction") or {}).get("message", {}) or {}
            insts = message.get("instructions", []) if isinstance(message, dict) else []
            if not isinstance(insts, list) or not insts:
                return None

            meta = tx.get("meta") or {}
            account_keys = self._get_account_keys(tx)

            def _ix_program_id(ix: Dict[str, Any]) -> Optional[str]:
                pid = ix.get("programId")
                if isinstance(pid, str) and pid:
                    return pid
                idx = ix.get("programIdIndex")
                if isinstance(idx, int) and 0 <= idx < len(account_keys):
                    return account_keys[idx]
                return None

            def _ix_accounts(ix: Dict[str, Any]) -> List[str]:
                accs = ix.get("accounts") or []
                if not isinstance(accs, list) or not accs:
                    return []
                out: List[str] = []
                for a in accs:
                    if isinstance(a, str):
                        out.append(a)
                    elif isinstance(a, int) and 0 <= a < len(account_keys):
                        out.append(account_keys[a])
                return out

            def _score(accounts: List[str]) -> int:
                score = 0
                if self.pool_id and self.pool_id in accounts:
                    score += 4
                if self.base_vault and self.base_vault in accounts:
                    score += 2
                if self.quote_vault and self.quote_vault in accounts:
                    score += 2
                return score

            best: Optional[Tuple[int, int, int]] = None  # (score, outer_idx, inner_idx)

            for outer_idx, ix in enumerate(insts):
                if not isinstance(ix, dict):
                    continue
                if _ix_program_id(ix) != program_id:
                    continue
                score = _score(_ix_accounts(ix))
                if score <= 0:
                    continue
                if (
                    best is None
                    or score > best[0]
                    or (score == best[0] and (outer_idx, -1) < (best[1], best[2]))
                ):
                    best = (score, outer_idx, -1)

            if isinstance(meta, dict):
                inner_groups = meta.get("innerInstructions") or []
                for group in inner_groups:
                    if not isinstance(group, dict):
                        continue
                    group_outer_idx = group.get("index")
                    if not isinstance(group_outer_idx, int) or group_outer_idx < 0:
                        continue
                    inner_insts = group.get("instructions") or []
                    if not isinstance(inner_insts, list) or not inner_insts:
                        continue
                    for inner_idx, ix in enumerate(inner_insts):
                        if not isinstance(ix, dict):
                            continue
                        if _ix_program_id(ix) != program_id:
                            continue
                        score = _score(_ix_accounts(ix))
                        if score <= 0:
                            continue
                        if (
                            best is None
                            or score > best[0]
                            or (
                                score == best[0]
                                and (group_outer_idx, inner_idx) < (best[1], best[2])
                            )
                        ):
                            best = (score, group_outer_idx, inner_idx)

            if best is None:
                return None
            return best[1], best[2]
        except Exception:
            return None

    def get_post_swap_reserves(self, tx: Dict[str, Any]) -> Optional[Tuple[int, int]]:
        """Best-effort extraction of post-swap reserves from vault balances.

        Vault-delta decoders primarily infer price from deltas rather than
        absolute reserves. When available, this method returns the post-swap
        amounts for (base_vault, quote_vault) from postTokenBalances.
        """
        try:
            meta = tx.get("meta") or {}
            post_balances = meta.get("postTokenBalances") or []
            account_keys = self._get_account_keys(tx)

            base_post: Optional[int] = None
            quote_post: Optional[int] = None
            for bal in post_balances:
                idx = bal.get("accountIndex", -1)
                if not isinstance(idx, int) or idx < 0 or idx >= len(account_keys):
                    continue
                pubkey = account_keys[idx]
                amount = int((bal.get("uiTokenAmount") or {}).get("amount") or 0)
                if pubkey == self.base_vault:
                    base_post = amount
                elif pubkey == self.quote_vault:
                    quote_post = amount

            if base_post is not None and quote_post is not None:
                return base_post, quote_post
            return None
        except Exception:
            return None

    def _build_balance_map(
        self,
        pre: List[Dict[str, Any]],
        post: List[Dict[str, Any]],
    ) -> Dict[int, Tuple[int, int, str]]:
        """Build map: account_index -> (pre_amount, post_amount, mint)."""
        return build_token_balance_map(pre, post)

    def _find_vault_deltas(
        self,
        tx: Dict[str, Any],
        balance_map: Dict[int, Tuple[int, int, str]],
    ) -> Tuple[Optional[int], Optional[int]]:
        """Return (base_delta, quote_delta) from the balance map."""
        return find_vault_deltas(
            tx,
            balance_map,
            base_vault=self.base_vault,
            quote_vault=self.quote_vault,
            base_mint=self.base_mint,
            quote_mint=self.quote_mint,
        )

    def _get_account_keys(self, tx: Dict[str, Any]) -> List[str]:
        """Extract message account keys, normalizing both string and dict forms."""
        return get_account_keys(tx)

    def _get_signature(self, tx: Dict[str, Any]) -> str:
        """Extract primary transaction signature."""
        try:
            sigs = (tx.get("transaction") or {}).get("signatures", [])
            if isinstance(sigs, list) and sigs:
                return str(sigs[0] or "")
            return ""
        except Exception:
            return ""

    def _get_trader_wallet(self, tx: Dict[str, Any]) -> Optional[str]:
        """Extract trader wallet (fee payer), if present."""
        keys = self._get_account_keys(tx)
        return keys[0] if keys else None
