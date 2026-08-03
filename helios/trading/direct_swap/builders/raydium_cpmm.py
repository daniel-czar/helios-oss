# helios/trading/direct_swap/builders/raydium_cpmm.py
"""Raydium CPMM swap instruction builder.

CPMM uses Anchor format with 8-byte discriminator.
Account order derived from Raydium CPMM program IDL.
"""

from __future__ import annotations

import struct

from solders.instruction import Instruction, AccountMeta
from solders.pubkey import Pubkey

from helios.trading.direct_swap.builders.base import (
    BaseSwapBuilder,
)
from helios.trading.direct_swap.protocol import PoolState
from helios.trading.direct_swap.registry import (
    register_builder,
    RAYDIUM_CPMM_PROGRAM,
)


# Anchor discriminator for swap_base_input instruction
# Derived from sha256("global:swap_base_input")[0:8] and
# empirically verified from mainnet tx
# xWDoMhMbKf5v7BsHoBeo7VT8dGgc8YZdmuMcFFRiYwUdsvsQnuT6A9PQN5BG7e5Gfcf6V5PqYCmgkaUpdviMMNZ
# (verified against private discriminator evidence; not distributed)
SWAP_BASE_INPUT_DISCRIMINATOR = bytes([0x8F, 0xBE, 0x5A, 0xDA, 0xC4, 0x1E, 0x33, 0xDE])

# Anchor discriminator for swap_base_output instruction
# Derived from: sha256("global:swap_base_output")[0:8]
SWAP_BASE_OUTPUT_DISCRIMINATOR = bytes([0x37, 0xD5, 0x81, 0xD8, 0x3E, 0x45, 0x7F, 0x58])


class RaydiumCPMMBuilder(BaseSwapBuilder):
    """Builder for Raydium CPMM swap instructions.

    CPMM is an Anchor program with simpler account structure than V4.
    No Serum integration required.

    Instruction layout (24 bytes):
        [0..8]   Anchor discriminator (8 bytes)
        [8..16]  amount_in (u64 LE)
        [16..24] min_amount_out (u64 LE)

    Account order (13 accounts):
        0.  payer (signer, fee payer)
        1.  authority (PDA)
        2.  amm_config (config PDA)
        3.  pool_state (pool account)
        4.  input_token_account (user's input ATA)
        5.  output_token_account (user's output ATA)
        6.  input_vault (pool's input vault)
        7.  output_vault (pool's output vault)
        8.  input_token_program
        9.  output_token_program
        10. input_token_mint
        11. output_token_mint
        12. observation_state (observation account)
    """

    PROGRAM_ID = RAYDIUM_CPMM_PROGRAM
    DEFAULT_FEE_BPS = 25  # Standard CPMM fee

    def _build_swap_instruction(
        self,
        pool_state: PoolState,
        input_mint: str,
        amount_in: int,
        min_amount_out: int,
        user_wallet: Pubkey,
        user_input_ata: Pubkey,
        user_output_ata: Pubkey,
    ) -> Instruction:
        """Build CPMM swap instruction."""
        # Use swap_base_input (we always specify exact input amount)
        discriminator = SWAP_BASE_INPUT_DISCRIMINATOR

        # Build instruction data (24 bytes)
        data = discriminator + struct.pack("<QQ", amount_in, min_amount_out)

        # Determine input/output based on the raw execution slot order.
        if self._input_is_execution_base(pool_state, input_mint):
            input_vault = Pubkey.from_string(pool_state.execution_base_vault)
            output_vault = Pubkey.from_string(pool_state.execution_quote_vault)
            input_mint_pk = Pubkey.from_string(pool_state.execution_base_mint)
            output_mint_pk = Pubkey.from_string(pool_state.execution_quote_mint)
            input_token_program = self._get_token_program(
                pool_state.execution_base_token_program
            )
            output_token_program = self._get_token_program(
                pool_state.execution_quote_token_program
            )
        else:
            input_vault = Pubkey.from_string(pool_state.execution_quote_vault)
            output_vault = Pubkey.from_string(pool_state.execution_base_vault)
            input_mint_pk = Pubkey.from_string(pool_state.execution_quote_mint)
            output_mint_pk = Pubkey.from_string(pool_state.execution_base_mint)
            input_token_program = self._get_token_program(
                pool_state.execution_quote_token_program
            )
            output_token_program = self._get_token_program(
                pool_state.execution_base_token_program
            )

        # Derive PDAs
        authority = self._derive_authority_pda(pool_state)
        amm_config = self._get_amm_config(pool_state)
        observation_state = self._derive_observation_state(pool_state)

        # Build accounts in exact order
        accounts = [
            AccountMeta(
                pubkey=user_wallet, is_signer=True, is_writable=True
            ),  # 0. payer
            AccountMeta(
                pubkey=authority, is_signer=False, is_writable=False
            ),  # 1. authority
            AccountMeta(
                pubkey=amm_config, is_signer=False, is_writable=False
            ),  # 2. amm_config
            AccountMeta(
                pubkey=Pubkey.from_string(pool_state.pool_address),
                is_signer=False,
                is_writable=True,
            ),  # 3. pool_state
            AccountMeta(
                pubkey=user_input_ata, is_signer=False, is_writable=True
            ),  # 4. input_token_account
            AccountMeta(
                pubkey=user_output_ata, is_signer=False, is_writable=True
            ),  # 5. output_token_account
            AccountMeta(
                pubkey=input_vault, is_signer=False, is_writable=True
            ),  # 6. input_vault
            AccountMeta(
                pubkey=output_vault, is_signer=False, is_writable=True
            ),  # 7. output_vault
            AccountMeta(
                pubkey=input_token_program, is_signer=False, is_writable=False
            ),  # 8. input_token_program
            AccountMeta(
                pubkey=output_token_program, is_signer=False, is_writable=False
            ),  # 9. output_token_program
            AccountMeta(
                pubkey=input_mint_pk, is_signer=False, is_writable=False
            ),  # 10. input_token_mint
            AccountMeta(
                pubkey=output_mint_pk, is_signer=False, is_writable=False
            ),  # 11. output_token_mint
            AccountMeta(
                pubkey=observation_state, is_signer=False, is_writable=True
            ),  # 12. observation_state
        ]

        return Instruction(
            program_id=Pubkey.from_string(self.PROGRAM_ID),
            accounts=accounts,
            data=data,
        )

    def _derive_authority_pda(self, pool_state: PoolState) -> Pubkey:
        """Derive the pool authority PDA."""
        # Authority PDA: seeds = [b"vault_and_lp_mint_auth_seed"]
        seeds = [b"vault_and_lp_mint_auth_seed"]
        pda, _ = Pubkey.find_program_address(seeds, Pubkey.from_string(self.PROGRAM_ID))
        return pda

    def _get_amm_config(self, pool_state: PoolState) -> Pubkey:
        """Get AMM config PDA from pool state."""
        # amm_config is stored in pool state extra data
        amm_config = pool_state.extra.get("amm_config")
        if amm_config:
            return Pubkey.from_string(amm_config)
        # Fallback: derive default config PDA
        # This should rarely be needed if state_fetcher populates extra
        seeds = [b"amm_config"]
        pda, _ = Pubkey.find_program_address(seeds, Pubkey.from_string(self.PROGRAM_ID))
        return pda

    def _derive_observation_state(self, pool_state: PoolState) -> Pubkey:
        """Derive observation state PDA."""
        # Observation state: seeds = [b"observation", pool_address]
        pool_pk = Pubkey.from_string(pool_state.pool_address)
        seeds = [b"observation", bytes(pool_pk)]
        pda, _ = Pubkey.find_program_address(seeds, Pubkey.from_string(self.PROGRAM_ID))
        return pda


# Register builder on module import
register_builder(RAYDIUM_CPMM_PROGRAM, RaydiumCPMMBuilder)
