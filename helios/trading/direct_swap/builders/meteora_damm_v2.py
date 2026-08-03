# helios/trading/direct_swap/builders/meteora_damm_v2.py
"""Meteora DAMM v2 swap instruction builder.

Meteora uses Anchor format with 8-byte discriminator.
Account order derived from SDK and empirical analysis.
"""

from __future__ import annotations

import struct

from solders.instruction import Instruction, AccountMeta
from solders.pubkey import Pubkey

from helios.trading.direct_swap.builders.base import (
    BaseSwapBuilder,
    TOKEN_PROGRAM_ID,
)
from helios.trading.direct_swap.protocol import PoolState, SwapDirection
from helios.trading.direct_swap.registry import (
    register_builder,
    METEORA_DAMM_V2_PROGRAM,
)


# Anchor discriminator for swap instruction.
# Empirically verified from Meteora DAMM v2 mainnet tx
# F6Pag1HPyEKk6dtDnZpYA3NkhbRjkxp4k9aJYee6JS4yx4SQii1w5Aun8fyFyGmcvs3C1zH9cPhrNDPHFhrZuUF
# (verified against private discriminator evidence; not distributed)
SWAP_DISCRIMINATOR = bytes([0xF8, 0xC6, 0x9E, 0x91, 0xE1, 0x75, 0x87, 0xC8])

# Meteora vault program ID
VAULT_PROGRAM_ID = Pubkey.from_string("24Uqj9JCLxUeoC3hGfh5W3s9FM9uCHDS2SG3LYwBpyTi")


class MeteoraDAMMV2Builder(BaseSwapBuilder):
    """Builder for Meteora DAMM v2 swap instructions.

    Meteora DAMM v2 uses dynamic AMM with vault structure.

    Instruction layout (24 bytes):
        [0..8]   Anchor discriminator (8 bytes)
        [8..16]  amount_in (u64 LE)
        [16..24] min_amount_out (u64 LE)

    Account order (15 accounts):
        0.  pool (pool state)
        1.  user_source_token (user's input ATA)
        2.  user_destination_token (user's output ATA)
        3.  a_vault (base vault ATA)
        4.  b_vault (quote vault ATA)
        5.  a_token_vault (vault's underlying token account)
        6.  b_token_vault (vault's underlying token account)
        7.  a_vault_lp_mint
        8.  b_vault_lp_mint
        9.  a_vault_lp (pool's LP position for vault A)
        10. b_vault_lp (pool's LP position for vault B)
        11. protocol_token_fee (fee account)
        12. user (signer)
        13. vault_program
        14. token_program
    """

    PROGRAM_ID = METEORA_DAMM_V2_PROGRAM
    DEFAULT_FEE_BPS = 100  # Pessimistic default (actual may be 25-100)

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
        """Build Meteora DAMM v2 swap instruction."""
        direction = self.get_swap_direction(pool_state, input_mint)

        # Build instruction data (24 bytes)
        data = SWAP_DISCRIMINATOR + struct.pack("<QQ", amount_in, min_amount_out)

        # For Meteora, a_vault is base and b_vault is quote
        # User accounts depend on swap direction
        a_vault = Pubkey.from_string(pool_state.base_vault)
        b_vault = Pubkey.from_string(pool_state.quote_vault)

        # Get vault LP mints and token vaults from pool state extra data
        a_vault_lp_mint = self._get_or_derive_lp_mint(pool_state, "a_vault_lp_mint")
        b_vault_lp_mint = self._get_or_derive_lp_mint(pool_state, "b_vault_lp_mint")
        a_token_vault = self._get_or_derive_token_vault(
            pool_state, "a_token_vault", a_vault
        )
        b_token_vault = self._get_or_derive_token_vault(
            pool_state, "b_token_vault", b_vault
        )
        a_vault_lp = self._get_or_derive_vault_lp(pool_state, "a_vault_lp")
        b_vault_lp = self._get_or_derive_vault_lp(pool_state, "b_vault_lp")
        protocol_token_fee = self._derive_protocol_fee_account()

        # Determine user source and destination based on direction
        if direction == SwapDirection.BASE_TO_QUOTE:
            user_source = user_input_ata  # Base token ATA
            user_destination = user_output_ata  # Quote token ATA
        else:
            user_source = user_input_ata  # Quote token ATA
            user_destination = user_output_ata  # Base token ATA

        # Build accounts in exact order
        accounts = [
            AccountMeta(
                pubkey=Pubkey.from_string(pool_state.pool_address),
                is_signer=False,
                is_writable=True,
            ),  # 0. pool
            AccountMeta(
                pubkey=user_source, is_signer=False, is_writable=True
            ),  # 1. user_source_token
            AccountMeta(
                pubkey=user_destination, is_signer=False, is_writable=True
            ),  # 2. user_destination_token
            AccountMeta(
                pubkey=a_vault, is_signer=False, is_writable=True
            ),  # 3. a_vault
            AccountMeta(
                pubkey=b_vault, is_signer=False, is_writable=True
            ),  # 4. b_vault
            AccountMeta(
                pubkey=a_token_vault, is_signer=False, is_writable=True
            ),  # 5. a_token_vault
            AccountMeta(
                pubkey=b_token_vault, is_signer=False, is_writable=True
            ),  # 6. b_token_vault
            AccountMeta(
                pubkey=a_vault_lp_mint, is_signer=False, is_writable=True
            ),  # 7. a_vault_lp_mint
            AccountMeta(
                pubkey=b_vault_lp_mint, is_signer=False, is_writable=True
            ),  # 8. b_vault_lp_mint
            AccountMeta(
                pubkey=a_vault_lp, is_signer=False, is_writable=True
            ),  # 9. a_vault_lp
            AccountMeta(
                pubkey=b_vault_lp, is_signer=False, is_writable=True
            ),  # 10. b_vault_lp
            AccountMeta(
                pubkey=protocol_token_fee, is_signer=False, is_writable=True
            ),  # 11. protocol_token_fee
            AccountMeta(
                pubkey=user_wallet, is_signer=True, is_writable=False
            ),  # 12. user
            AccountMeta(
                pubkey=VAULT_PROGRAM_ID, is_signer=False, is_writable=False
            ),  # 13. vault_program
            AccountMeta(
                pubkey=TOKEN_PROGRAM_ID, is_signer=False, is_writable=False
            ),  # 14. token_program
        ]

        return Instruction(
            program_id=Pubkey.from_string(self.PROGRAM_ID),
            accounts=accounts,
            data=data,
        )

    def _get_or_derive_lp_mint(self, pool_state: PoolState, key: str) -> Pubkey:
        """Get LP mint from pool state or derive."""
        # Try to get from extra data first
        lp_mint = pool_state.extra.get(key)
        if lp_mint:
            return Pubkey.from_string(lp_mint)

        # Fallback: derive PDA (this is a placeholder)
        # Actual derivation needs to match Meteora's on-chain logic
        pool_pk = Pubkey.from_string(pool_state.pool_address)
        seeds = [b"lp_mint", bytes(pool_pk), key.encode()]
        pda, _ = Pubkey.find_program_address(seeds, Pubkey.from_string(self.PROGRAM_ID))
        return pda

    def _get_or_derive_token_vault(
        self, pool_state: PoolState, key: str, vault: Pubkey
    ) -> Pubkey:
        """Get token vault from pool state or use vault directly."""
        # For Meteora, the token vault might be the same as the vault
        # or a separate account managed by the vault program
        token_vault = pool_state.extra.get(key)
        if token_vault:
            return Pubkey.from_string(token_vault)

        # Fallback: use the vault itself
        return vault

    def _get_or_derive_vault_lp(self, pool_state: PoolState, key: str) -> Pubkey:
        """Get vault LP account from pool state or derive."""
        vault_lp = pool_state.extra.get(key)
        if vault_lp:
            return Pubkey.from_string(vault_lp)

        # Fallback: derive PDA
        pool_pk = Pubkey.from_string(pool_state.pool_address)
        seeds = [b"vault_lp", bytes(pool_pk), key.encode()]
        pda, _ = Pubkey.find_program_address(seeds, Pubkey.from_string(self.PROGRAM_ID))
        return pda

    def _derive_protocol_fee_account(self) -> Pubkey:
        """Derive protocol fee account PDA."""
        # Protocol fee PDA: seeds = [b"fee"]
        seeds = [b"fee"]
        pda, _ = Pubkey.find_program_address(seeds, Pubkey.from_string(self.PROGRAM_ID))
        return pda


# Register builder on module import
register_builder(METEORA_DAMM_V2_PROGRAM, MeteoraDAMMV2Builder)
