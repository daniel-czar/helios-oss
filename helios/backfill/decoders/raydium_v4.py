# helios/backfill/decoders/raydium_v4.py
"""Raydium V4 AMM swap transaction decoder using instruction data and ray_log parsing."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional, Dict, Any, Literal

from helios.constants import RAYDIUM_V4_PROGRAM_DEFAULT
from helios.parsers.swap_instruction import SwapInstructionParser
from helios.parsers.ray_log import RayLogParser
from helios.schemas.volume import (
    SwapTransaction,
    InstructionType,
    SwapDirection,
)
from helios.utils.vault_balances import extract_vault_deltas, get_account_keys


logger = logging.getLogger(__name__)


class RaydiumV4SwapDecoder:
    """Raydium V4 swap decoder bound to a specific pool.

    Args:
        pool_id: Pool state account address.
        base_mint: Base mint address.
        quote_mint: Quote mint address.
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
        self._instr = SwapInstructionParser()
        self._ray = RayLogParser()

    def parse_swap(self, tx: Dict[str, Any]) -> Optional[SwapTransaction]:
        try:
            tx_data = tx or {}
            meta = tx_data.get("meta") or {}
            if isinstance(meta, dict) and meta.get("err"):
                return None
            signature = (tx_data.get("transaction") or {}).get("signatures", [None])[
                0
            ] or ""

            block_time = tx_data.get("blockTime")
            # Backfill requires stable historical timestamps; skip swaps where
            # blockTime is missing instead of stamping with "now".
            if not block_time:
                return None
            ts = datetime.fromtimestamp(block_time, tz=timezone.utc)

            # Find the Raydium V4 instruction for this pool (aggregator txs may have
            # multiple instructions; do not assume insts[0] is Raydium).
            instr_data: Optional[str] = None
            instruction_index: Optional[int] = None
            inner_instruction_index: int = -1
            index_source: Optional[Literal["outer", "inner"]] = None
            try:
                message = (tx_data.get("transaction") or {}).get("message", {}) or {}
                insts = (
                    message.get("instructions", []) if isinstance(message, dict) else []
                )
                account_keys = get_account_keys(tx_data)

                def _ix_program_id(ix: dict[str, Any]) -> Optional[str]:
                    pid = ix.get("programId")
                    if isinstance(pid, str) and pid:
                        return pid
                    idx = ix.get("programIdIndex")
                    if isinstance(idx, int) and 0 <= idx < len(account_keys):
                        return account_keys[idx]
                    return None

                def _ix_accounts(ix: dict[str, Any]) -> list[str]:
                    accs = ix.get("accounts") or []
                    if not isinstance(accs, list) or not accs:
                        return []
                    out: list[str] = []
                    for a in accs:
                        if isinstance(a, str):
                            out.append(a)
                        elif isinstance(a, int) and 0 <= a < len(account_keys):
                            out.append(account_keys[a])
                    return out

                raydium_inst: Optional[dict[str, Any]] = None
                for outer_idx, inst in enumerate(insts):
                    if not isinstance(inst, dict):
                        continue
                    if _ix_program_id(inst) != RAYDIUM_V4_PROGRAM_DEFAULT:
                        continue
                    if self.pool_id in _ix_accounts(inst):
                        raydium_inst = inst
                        instruction_index = outer_idx
                        inner_instruction_index = -1
                        index_source = "outer"
                        break

                # CPI case: Raydium invocation may appear under meta.innerInstructions.
                if not raydium_inst:
                    inner_groups = (
                        meta.get("innerInstructions") or []
                        if isinstance(meta, dict)
                        else []
                    )
                    for group in inner_groups:
                        if not isinstance(group, dict):
                            continue
                        group_outer_idx = group.get("index")
                        if not isinstance(group_outer_idx, int) or group_outer_idx < 0:
                            continue
                        for inner_idx, inst in enumerate(
                            group.get("instructions") or []
                        ):
                            if not isinstance(inst, dict):
                                continue
                            if _ix_program_id(inst) != RAYDIUM_V4_PROGRAM_DEFAULT:
                                continue
                            if self.pool_id in _ix_accounts(inst):
                                raydium_inst = inst
                                instruction_index = group_outer_idx
                                inner_instruction_index = inner_idx
                                index_source = "inner"
                                break
                        if raydium_inst:
                            break
                if not raydium_inst or instruction_index is None:
                    return None
                instr_data = (
                    raydium_inst.get("data")
                    if isinstance(raydium_inst.get("data"), str)
                    else None
                )
            except Exception:
                instr_data = None

            instruction = (
                self._instr.parse_base64(instr_data)
                if isinstance(instr_data, str)
                else None
            )
            if instruction is not None and not self._instr.is_swap(instruction):
                return None

            base_dec = self.base_decimals
            quote_dec = self.quote_decimals

            # Prefer vault-delta-derived amounts keyed by vault pubkeys to avoid
            # ambiguous ray_log selection in multi-leg transactions.
            deltas = extract_vault_deltas(
                tx_data,
                base_vault=self.base_vault,
                quote_vault=self.quote_vault,
                base_mint=self.base_mint,
                quote_mint=self.quote_mint,
            )
            if deltas is not None:
                base_delta, quote_delta = deltas

                # Skip non-swaps (no movement or same-sign deltas that look like LP ops).
                if base_delta == 0 and quote_delta == 0:
                    return None
                if base_delta == 0 or quote_delta == 0:
                    try:
                        logger.warning(
                            "ZERO_LEG_DELTA_SKIP sig=%s pool=%s base_delta=%s quote_delta=%s",
                            signature,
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

                input_ui = Decimal(input_amount_raw) / (
                    Decimal(10) ** (base_dec if input_token == "base" else quote_dec)
                )
                output_ui = Decimal(output_amount_raw) / (
                    Decimal(10) ** (base_dec if output_token == "base" else quote_dec)
                )

                try:
                    logger.debug(
                        "VAULT_DELTA_USED sig=%s pool=%s base_delta=%s quote_delta=%s",
                        signature,
                        self.pool_id,
                        base_delta,
                        quote_delta,
                    )
                except Exception:
                    pass
            else:
                # Fallback to ray_log only when unambiguous (single entry).
                logs = (tx_data.get("meta") or {}).get("logMessages") or []
                entries = self._ray.extract_from_logs(logs)
                if not entries:
                    return None
                if len(entries) > 1:
                    try:
                        logger.debug(
                            "MULTI_RAYLOG_SKIP sig=%s pool=%s entries=%s",
                            signature,
                            self.pool_id,
                            len(entries),
                        )
                    except Exception:
                        pass
                    return None

                entry = entries[0]
                actual_in_raw, actual_out_raw = self._ray.get_actual_amounts(entry)
                input_token, output_token = self._ray.get_direction_tokens(
                    entry.direction
                )
                direction = entry.direction
                input_amount_raw = int(actual_in_raw)
                output_amount_raw = int(actual_out_raw)

            # Compute UI amounts using provided decimals
            if deltas is None:
                input_ui = Decimal(input_amount_raw) / (
                    Decimal(10) ** (base_dec if input_token == "base" else quote_dec)
                )
                output_ui = Decimal(output_amount_raw) / (
                    Decimal(10) ** (base_dec if output_token == "base" else quote_dec)
                )

            # Trader wallet: fee payer (accountKeys[0])
            trader_wallet = None
            try:
                keys = (
                    (tx_data.get("transaction") or {})
                    .get("message", {})
                    .get("accountKeys", [])
                )
                if keys:
                    key0 = keys[0]
                    trader_wallet = (
                        key0 if isinstance(key0, str) else key0.get("pubkey")
                    )
            except Exception:
                pass

            swap = SwapTransaction(
                signature=signature,
                slot=int(tx_data.get("slot") or 0),
                timestamp=ts,
                pool_id=self.pool_id,
                instruction_type=(
                    instruction.instruction_type
                    if instruction
                    else InstructionType.SWAP_BASE_IN
                ),
                instruction_index=int(instruction_index or 0),
                inner_instruction_index=int(inner_instruction_index),
                index_source=index_source,
                base_mint=self.base_mint,
                quote_mint=self.quote_mint,
                base_decimals=base_dec,
                quote_decimals=quote_dec,
                input_amount_raw=int(input_amount_raw),
                output_amount_raw=int(output_amount_raw),
                input_amount_ui=input_ui,
                output_amount_ui=output_ui,
                direction=direction,
                input_token=input_token,
                output_token=output_token,
                trader_wallet=trader_wallet,
            )

            # Best-effort post-swap reserves from postTokenBalances. Raydium V4
            # ray_log encodes pool_coin_after/pool_pc_after, but empirical evidence
            # shows those reflect pre-swap reserves. To avoid propagating incorrect
            # TVL data, we prefer meta.postTokenBalances keyed by vault pubkeys.
            try:
                post_reserves = self.get_post_swap_reserves(tx_data)
                if post_reserves:
                    swap.pool_coin_after = post_reserves[0]
                    swap.pool_pc_after = post_reserves[1]
            except Exception:
                # Leave reserves as None on any failure.
                pass

            return swap
        except Exception:
            return None

    def get_post_swap_reserves(self, tx: Dict[str, Any]) -> Optional[tuple[int, int]]:
        """Extract post-swap reserves from postTokenBalances keyed by vaults.

        For Raydium V4, ray_log pool_coin_after/pool_pc_after are pre-swap, so
        they are unsuitable for TVL. Instead, we read meta.postTokenBalances and
        match entries by base_vault / quote_vault pubkeys.
        """
        try:
            meta = tx.get("meta") or {}
            post_balances = meta.get("postTokenBalances") or []
            if not post_balances:
                return None

            account_keys = self._get_account_keys(tx)
            if not account_keys or not self.base_vault or not self.quote_vault:
                return None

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

    def _get_account_keys(self, tx: Dict[str, Any]) -> list[str]:
        """Extract message account keys, normalizing both string and dict forms."""
        return get_account_keys(tx)
