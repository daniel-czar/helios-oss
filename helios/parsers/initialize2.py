# helios/parsers/initialize2.py
"""Parser for Raydium V4 Initialize2 instruction data.

Decodes the Initialize2 instruction to extract pool creation parameters
including nonce, open_time, init_pc_amount, and init_coin_amount.
"""
from __future__ import annotations

import base64
from typing import Optional, Tuple

from helios.schemas.pool_discovery import Initialize2Instruction


class Initialize2Parser:
    """Parser for Raydium V4 Initialize2 instruction data.

    Layout (26 bytes, little-endian multi-byte fields):
        0:  u8  discriminator (must be 0x01)
        1:  u8  nonce (PDA bump)
        2:  u64 open_time
        10: u64 init_pc_amount  (quote)
        18: u64 init_coin_amount (base)
    """

    DISCRIMINATOR = 0x01
    INSTRUCTION_SIZE = 26

    @classmethod
    def parse(cls, data: bytes) -> Optional[Initialize2Instruction]:
        if len(data) != cls.INSTRUCTION_SIZE:
            return None
        if data[0] != cls.DISCRIMINATOR:
            return None
        try:
            return Initialize2Instruction(
                discriminator=data[0],
                nonce=data[1],
                open_time=int.from_bytes(data[2:10], "little"),
                init_pc_amount=int.from_bytes(data[10:18], "little"),
                init_coin_amount=int.from_bytes(data[18:26], "little"),
            )
        except Exception:
            return None

    @classmethod
    def parse_base64(cls, b64_data: str) -> Optional[Initialize2Instruction]:
        try:
            return cls.parse(base64.b64decode(b64_data))
        except Exception:
            return None

    @classmethod
    def validate_liquidity(
        cls,
        instruction: Initialize2Instruction,
        base_decimals: int,
        quote_decimals: int,
        min_base: float = 0,
        min_quote: float = 0,
    ) -> Tuple[bool, Optional[str]]:
        base_ui = instruction.init_coin_amount / (10**base_decimals)
        quote_ui = instruction.init_pc_amount / (10**quote_decimals)
        if base_ui < min_base:
            return False, f"Base liquidity {base_ui} below minimum {min_base}"
        if quote_ui < min_quote:
            return False, f"Quote liquidity {quote_ui} below minimum {min_quote}"
        if instruction.init_coin_amount == 0:
            return False, "Zero base token liquidity"
        if instruction.init_pc_amount == 0:
            return False, "Zero quote token liquidity"
        return True, None
