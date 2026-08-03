# helios/parsers/ray_log.py
"""Parser for Raydium AMM ray_log entries.

Decodes ray_log program output to extract swap details including amounts and direction.
"""
from __future__ import annotations

import base64
import re
from typing import Optional, List, Tuple

from helios.schemas.volume import SwapDirection, SwapLogEntry


class RayLogParser:
    """Parser for Raydium AMM ray_log entries."""

    RAY_LOG_SIZE = 57
    LOG_TYPE_SWAP_BASE_IN = 3
    LOG_TYPE_SWAP_BASE_OUT = 4
    LOG_TYPE_DEPOSIT = 1
    LOG_TYPE_WITHDRAW = 2

    RAY_LOG_PATTERN = re.compile(r"ray_log:\s+([A-Za-z0-9+/=]+)")

    @classmethod
    def parse_swap_log(cls, data: bytes) -> Optional[SwapLogEntry]:
        if len(data) != cls.RAY_LOG_SIZE:
            return None
        try:
            log_type = data[0]
            if log_type not in (cls.LOG_TYPE_SWAP_BASE_IN, cls.LOG_TYPE_SWAP_BASE_OUT):
                return None

            raw_direction = int.from_bytes(data[17:25], "little")
            user_source = int.from_bytes(data[25:33], "little")
            pool_coin_after = int.from_bytes(data[33:41], "little")
            pool_pc_after = int.from_bytes(data[41:49], "little")

            # Remap ray_log direction (pool perspective) to user perspective.
            #
            # ray_log stores which token the *pool* sends to the user:
            #   raw_direction == 1 → pool sends base to user
            #   raw_direction == 2 → pool sends quote to user
            #
            # User‑perspective SwapDirection is defined as:
            #   BASE_TO_QUOTE: user sells base and receives quote
            #   QUOTE_TO_BASE: user sells quote and receives base
            #
            # Therefore:
            #   raw=1 (pool sends base → user receives base)  → user sold quote → QUOTE_TO_BASE
            #   raw=2 (pool sends quote → user receives quote) → user sold base  → BASE_TO_QUOTE
            #
            # Only the direction label is remapped here; the raw amount fields
            # (amount_in, out_amount, deduct_in, amount_out_requested) are used
            # exactly as encoded in the log.
            if raw_direction == 1:
                user_direction = SwapDirection.QUOTE_TO_BASE
            elif raw_direction == 2:
                user_direction = SwapDirection.BASE_TO_QUOTE
            else:
                # Unknown direction value; treat as non‑swap.
                return None

            if log_type == cls.LOG_TYPE_SWAP_BASE_IN:
                return SwapLogEntry(
                    log_type=log_type,
                    direction=user_direction,
                    user_source=user_source,
                    pool_coin_after=pool_coin_after,
                    pool_pc_after=pool_pc_after,
                    amount_in=int.from_bytes(data[1:9], "little"),
                    minimum_out=int.from_bytes(data[9:17], "little"),
                    out_amount=int.from_bytes(data[49:57], "little"),
                )
            else:
                return SwapLogEntry(
                    log_type=log_type,
                    direction=user_direction,
                    user_source=user_source,
                    pool_coin_after=pool_coin_after,
                    pool_pc_after=pool_pc_after,
                    max_in=int.from_bytes(data[1:9], "little"),
                    amount_out_requested=int.from_bytes(data[9:17], "little"),
                    deduct_in=int.from_bytes(data[49:57], "little"),
                )
        except Exception:
            return None

    @classmethod
    def extract_from_logs(cls, logs: List[str]) -> List[SwapLogEntry]:
        entries: List[SwapLogEntry] = []
        for log in logs:
            m = cls.RAY_LOG_PATTERN.search(log)
            if not m:
                continue
            try:
                raw = base64.b64decode(m.group(1))
                if len(raw) != cls.RAY_LOG_SIZE:
                    continue
                entry = cls.parse_swap_log(raw)
                if entry:
                    entries.append(entry)
            except Exception:
                continue
        return entries

    @classmethod
    def get_actual_amounts(cls, entry: SwapLogEntry) -> Tuple[int, int]:
        """Return (actual_input_raw, actual_output_raw)."""
        if entry.log_type == cls.LOG_TYPE_SWAP_BASE_IN:
            return int(entry.amount_in or 0), int(entry.out_amount or 0)
        else:
            return int(entry.deduct_in or 0), int(entry.amount_out_requested or 0)

    @classmethod
    def get_direction_tokens(cls, direction: SwapDirection) -> Tuple[str, str]:
        if direction == SwapDirection.BASE_TO_QUOTE:
            return "base", "quote"
        else:
            return "quote", "base"
