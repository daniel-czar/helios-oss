# helios/trading/direct_swap/builders/raydium_v4.py
"""Raydium V4 swap instruction builder.

Raydium V4 uses raw discriminator (0x09/0x0B).
For pools that are not sharing liquidity with the orderbook, Raydium pads the
market-account region with the AMM authority/open-orders accounts instead of
providing a live Serum market tree.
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
    RAYDIUM_V4_PROGRAM,
)


# Discriminators for Raydium V4 swap instructions
SWAP_BASE_IN = 0x09  # swap_base_in: exact input amount
SWAP_BASE_OUT = 0x0B  # swap_base_out: exact output amount (not used)

# Serum DEX program ID
SERUM_PROGRAM_ID = Pubkey.from_string("srmqPvymJeFKQ4zGQed1GFppgkRHL9kaELCbyksJtPX")
AUTHORITY_AMM_SEED = b"amm authority"


class RaydiumV4Builder(BaseSwapBuilder):
    """Builder for Raydium V4 swap instructions.

    V4 is the original Raydium AMM integrated with Serum.

    Instruction layout (17 bytes):
        [0]      discriminator (1 byte: 0x09 or 0x0B)
        [1..9]   amount_in (u64 LE)
        [9..17]  min_amount_out (u64 LE)

    Account order (18 accounts):
        0.  TOKEN_PROGRAM_ID (program)
        1.  amm_id (pool state account)
        2.  amm_authority (PDA)
        3.  amm_open_orders (Serum open orders)
        4.  amm_target_orders (Serum target orders) [optional, may be removed]
        5.  pool_coin_token_account (base vault)
        6.  pool_pc_token_account (quote vault)
        7.  serum_program_id
        8.  serum_market
        9.  serum_bids
        10. serum_asks
        11. serum_event_queue
        12. serum_coin_vault_account
        13. serum_pc_vault_account
        14. serum_vault_signer
        15. user_source_token_account
        16. user_destination_token_account
        17. user_source_owner (signer)
    """

    PROGRAM_ID = RAYDIUM_V4_PROGRAM
    DEFAULT_FEE_BPS = 25  # Standard Raydium V4 fee

    def get_fee_bps(self, pool_state: PoolState) -> int:
        """Get fee from pool state for V4.

        V4 stores fees in the pool state (bytes 128-192).
        The state fetcher should populate this.
        """
        if pool_state.fee_bps is not None and pool_state.fee_bps > 0:
            return pool_state.fee_bps
        return self.DEFAULT_FEE_BPS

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
        """Build Raydium V4 swap instruction."""
        direction = self.get_swap_direction(pool_state, input_mint)

        # We always use swap_base_in (exact input amount)
        discriminator = SWAP_BASE_IN

        # Build instruction data (17 bytes)
        data = bytes([discriminator]) + struct.pack("<QQ", amount_in, min_amount_out)

        # Determine input/output based on direction
        if direction == SwapDirection.BASE_TO_QUOTE:
            # Selling base for quote
            user_source = user_input_ata
            user_destination = user_output_ata
        else:
            # Selling quote for base
            user_source = user_input_ata
            user_destination = user_output_ata

        # Get Serum accounts from pool state extra data
        serum_market = self._get_serum_account(pool_state, "serum_market")
        serum_bids = self._get_serum_account(pool_state, "serum_bids")
        serum_asks = self._get_serum_account(pool_state, "serum_asks")
        serum_event_queue = self._get_serum_account(pool_state, "serum_event_queue")
        serum_coin_vault = self._get_serum_account(pool_state, "serum_coin_vault")
        serum_pc_vault = self._get_serum_account(pool_state, "serum_pc_vault")
        serum_vault_signer = self._get_serum_account(pool_state, "serum_vault_signer")
        serum_program_id = self._get_serum_program_id(pool_state)

        # Get AMM PDAs
        amm_authority = self._derive_amm_authority(pool_state)
        amm_open_orders = self._get_or_derive_open_orders(pool_state)
        amm_target_orders = self._get_or_derive_target_orders(pool_state)

        # Get vaults
        base_vault = Pubkey.from_string(pool_state.execution_base_vault)
        quote_vault = Pubkey.from_string(pool_state.execution_quote_vault)

        # Build accounts in exact order
        accounts = [
            AccountMeta(
                pubkey=TOKEN_PROGRAM_ID, is_signer=False, is_writable=False
            ),  # 0. TOKEN_PROGRAM_ID
            AccountMeta(
                pubkey=Pubkey.from_string(pool_state.pool_address),
                is_signer=False,
                is_writable=True,
            ),  # 1. amm_id
            AccountMeta(
                pubkey=amm_authority, is_signer=False, is_writable=False
            ),  # 2. amm_authority
            AccountMeta(
                pubkey=amm_open_orders, is_signer=False, is_writable=True
            ),  # 3. amm_open_orders
            AccountMeta(
                pubkey=amm_target_orders, is_signer=False, is_writable=True
            ),  # 4. amm_target_orders
            AccountMeta(
                pubkey=base_vault, is_signer=False, is_writable=True
            ),  # 5. pool_coin_token_account
            AccountMeta(
                pubkey=quote_vault, is_signer=False, is_writable=True
            ),  # 6. pool_pc_token_account
            AccountMeta(
                pubkey=serum_program_id, is_signer=False, is_writable=False
            ),  # 7. serum_program_id
            AccountMeta(
                pubkey=serum_market, is_signer=False, is_writable=True
            ),  # 8. serum_market
            AccountMeta(
                pubkey=serum_bids, is_signer=False, is_writable=True
            ),  # 9. serum_bids
            AccountMeta(
                pubkey=serum_asks, is_signer=False, is_writable=True
            ),  # 10. serum_asks
            AccountMeta(
                pubkey=serum_event_queue, is_signer=False, is_writable=True
            ),  # 11. serum_event_queue
            AccountMeta(
                pubkey=serum_coin_vault, is_signer=False, is_writable=True
            ),  # 12. serum_coin_vault_account
            AccountMeta(
                pubkey=serum_pc_vault, is_signer=False, is_writable=True
            ),  # 13. serum_pc_vault_account
            AccountMeta(
                pubkey=serum_vault_signer, is_signer=False, is_writable=False
            ),  # 14. serum_vault_signer
            AccountMeta(
                pubkey=user_source, is_signer=False, is_writable=True
            ),  # 15. user_source_token_account
            AccountMeta(
                pubkey=user_destination, is_signer=False, is_writable=True
            ),  # 16. user_destination_token_account
            AccountMeta(
                pubkey=user_wallet, is_signer=True, is_writable=False
            ),  # 17. user_source_owner
        ]

        return Instruction(
            program_id=Pubkey.from_string(self.PROGRAM_ID),
            accounts=accounts,
            data=data,
        )

    def _get_serum_account(self, pool_state: PoolState, key: str) -> Pubkey:
        """Get Serum account from pool state extra data.

        The state fetcher should populate these from the Serum market account.
        """
        account = pool_state.extra.get(key)
        if not account:
            raise ValueError(
                f"Missing Serum account '{key}' in pool state. State fetcher must resolve Serum accounts."
            )
        return Pubkey.from_string(account)

    def _derive_amm_authority(self, pool_state: PoolState) -> Pubkey:
        """Derive AMM authority PDA.

        Raydium V4 uses `create_program_address(["amm authority", nonce])`.
        When the state fetcher supplies either `amm_authority` or `amm_nonce`,
        prefer those authoritative values before falling back to the legacy
        best-effort derivation.
        """
        explicit_authority = pool_state.extra.get("amm_authority")
        if isinstance(explicit_authority, str) and explicit_authority:
            return Pubkey.from_string(explicit_authority)

        nonce = pool_state.extra.get("amm_nonce")
        if isinstance(nonce, int):
            return Pubkey.create_program_address(
                [AUTHORITY_AMM_SEED, bytes([nonce])],
                Pubkey.from_string(self.PROGRAM_ID),
            )

        pool_pk = Pubkey.from_string(pool_state.pool_address)
        seeds = [bytes(pool_pk)]
        # Find the PDA (this will find the correct bump)
        for nonce in range(256):
            try:
                seeds_with_nonce = [bytes(pool_pk), bytes([nonce])]
                pda, bump = Pubkey.find_program_address(
                    seeds_with_nonce, Pubkey.from_string(self.PROGRAM_ID)
                )
                # For V4, we need to check if this matches expected pattern
                # For now, use the first valid PDA
                return pda
            except Exception:
                continue

        # Fallback: use without nonce
        pda, _ = Pubkey.find_program_address(seeds, Pubkey.from_string(self.PROGRAM_ID))
        return pda

    def _get_serum_program_id(self, pool_state: PoolState) -> Pubkey:
        """Get the market-program slot value used by the V4 swap instruction."""
        program_id = pool_state.extra.get("serum_program_id")
        if isinstance(program_id, str) and program_id:
            return Pubkey.from_string(program_id)
        return SERUM_PROGRAM_ID

    def _get_or_derive_open_orders(self, pool_state: PoolState) -> Pubkey:
        """Get or derive AMM open orders account."""
        open_orders = pool_state.extra.get("amm_open_orders")
        if open_orders:
            return Pubkey.from_string(open_orders)

        # This should be populated by state fetcher from pool state
        # For now, create a dummy account (will fail on-chain)
        return Pubkey.from_string("11111111111111111111111111111111")

    def _get_or_derive_target_orders(self, pool_state: PoolState) -> Pubkey:
        """Get or derive AMM target orders account."""
        target_orders = pool_state.extra.get("amm_target_orders")
        if target_orders:
            return Pubkey.from_string(target_orders)

        # This should be populated by state fetcher from pool state
        # For now, create a dummy account (will fail on-chain)
        return Pubkey.from_string("11111111111111111111111111111111")


# Register builder on module import
register_builder(RAYDIUM_V4_PROGRAM, RaydiumV4Builder)
