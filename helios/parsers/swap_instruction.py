# helios/parsers/swap_instruction.py
"""Parser for Raydium V4 swap instructions.

Decodes swap instruction data to extract amounts and instruction types.
"""
from __future__ import annotations

import base64
from typing import Optional, Tuple

from helios.schemas.volume import SwapInstruction, InstructionType


class SwapInstructionParser:
    """Parser for Raydium V4 swap instructions."""

    INSTRUCTION_MAP = {
        0x03: InstructionType.DEPOSIT,
        0x04: InstructionType.WITHDRAW,
        0x09: InstructionType.SWAP_BASE_IN,
        0x0B: InstructionType.SWAP_BASE_OUT,
    }

    SWAP_INSTRUCTION_SIZE = 17

    @classmethod
    def parse(cls, data: bytes) -> Optional[SwapInstruction]:
        if not data or len(data) < 1:
            return None

        discriminator = data[0]
        instruction_type = cls.INSTRUCTION_MAP.get(discriminator)
        if not instruction_type:
            return None

        # Liquidity ops return minimal info (not swaps)
        if instruction_type in (InstructionType.DEPOSIT, InstructionType.WITHDRAW):
            return SwapInstruction(
                discriminator=discriminator, instruction_type=instruction_type
            )

        # Swaps require exact size
        if len(data) != cls.SWAP_INSTRUCTION_SIZE:
            return None

        try:
            if instruction_type == InstructionType.SWAP_BASE_IN:
                return SwapInstruction(
                    discriminator=discriminator,
                    instruction_type=instruction_type,
                    amount_in=int.from_bytes(data[1:9], "little"),
                    minimum_amount_out=int.from_bytes(data[9:17], "little"),
                )
            elif instruction_type == InstructionType.SWAP_BASE_OUT:
                return SwapInstruction(
                    discriminator=discriminator,
                    instruction_type=instruction_type,
                    max_amount_in=int.from_bytes(data[1:9], "little"),
                    amount_out=int.from_bytes(data[9:17], "little"),
                )
        except Exception:
            return None
        return None

    @classmethod
    def parse_base64(cls, b64_data: str) -> Optional[SwapInstruction]:
        try:
            return cls.parse(base64.b64decode(b64_data))
        except Exception:
            return None

    @classmethod
    def is_swap(cls, instruction: Optional[SwapInstruction]) -> bool:
        if not instruction:
            return False
        return instruction.instruction_type in (
            InstructionType.SWAP_BASE_IN,
            InstructionType.SWAP_BASE_OUT,
        )

    @classmethod
    def get_swap_amounts(
        cls, instruction: SwapInstruction
    ) -> Tuple[Optional[int], Optional[int]]:
        if not cls.is_swap(instruction):
            return None, None
        if instruction.instruction_type == InstructionType.SWAP_BASE_IN:
            return instruction.amount_in, instruction.minimum_amount_out
        else:
            return instruction.max_amount_in, instruction.amount_out
