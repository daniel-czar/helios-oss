# helios/trading/direct_swap/builders/pumpswap.py
"""Pumpswap (Pump.fun) swap instruction builder.

This builder follows the live Anchor account layout used by the current
PumpSwap program on mainnet:
- sell: 21 fixed account metas including the explicit `program` account, plus
  optional cashback remaining accounts
- buy_exact_quote_in: 23 fixed metas including volume/fee accounts, plus an
  optional cashback remaining account for cashback-enabled coins
"""

from __future__ import annotations

import struct

from solders.instruction import AccountMeta, Instruction
from solders.pubkey import Pubkey
from solders.system_program import ID as SYSTEM_PROGRAM_ID
from spl.token.instructions import get_associated_token_address

from helios.trading.direct_swap.builders.base import (
    ASSOCIATED_TOKEN_PROGRAM_ID,
    BaseSwapBuilder,
    TOKEN_PROGRAM_ID,
)
from helios.trading.direct_swap.protocol import PoolState, SwapDirection
from helios.trading.direct_swap.registry import PUMPSWAP_PROGRAM, register_builder


LEGACY_BUY_DISCRIMINATOR = bytes([102, 6, 61, 18, 1, 218, 235, 234])
BUY_EXACT_QUOTE_IN_DISCRIMINATOR = bytes([198, 46, 21, 82, 180, 217, 232, 112])
# Preserve the existing export name for the currently used PumpSwap buy entrypoint.
BUY_DISCRIMINATOR = BUY_EXACT_QUOTE_IN_DISCRIMINATOR
SELL_DISCRIMINATOR = bytes([51, 230, 133, 164, 1, 127, 131, 173])
SWAP_DISCRIMINATOR = SELL_DISCRIMINATOR
INIT_USER_VOLUME_ACCUMULATOR_DISCRIMINATOR = bytes([94, 6, 202, 115, 255, 96, 232, 183])
CLAIM_CASHBACK_DISCRIMINATOR = bytes([37, 58, 35, 126, 190, 53, 228, 197])
PUMP_FEE_PROGRAM_ID = Pubkey.from_string("pfeeUxB6jkeY1Hxd7CsFCAjcbHA9rWtchMGdZ6VojVZ")
WSOL_MINT_PUBKEY = Pubkey.from_string("So11111111111111111111111111111111111111112")


class PumpswapBuilder(BaseSwapBuilder):
    """Builder for PumpSwap direct buy/sell instructions."""

    PROGRAM_ID = PUMPSWAP_PROGRAM
    DEFAULT_FEE_BPS = 100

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
        """Build the live PumpSwap instruction for the chosen swap direction."""
        execution_direction = self._get_execution_swap_direction(pool_state, input_mint)
        pool_pubkey = Pubkey.from_string(pool_state.pool_address)
        program_pubkey = Pubkey.from_string(self.PROGRAM_ID)
        execution_base_mint_pubkey = Pubkey.from_string(pool_state.execution_base_mint)
        execution_quote_mint_pubkey = Pubkey.from_string(
            pool_state.execution_quote_mint
        )
        execution_base_token_program = self._get_token_program(
            pool_state.execution_base_token_program
        )
        execution_quote_token_program = self._get_token_program(
            pool_state.execution_quote_token_program
        )
        protocol_fee_recipient = self._get_protocol_fee_recipient(pool_state)
        protocol_fee_recipient_token_account = get_associated_token_address(
            protocol_fee_recipient,
            execution_quote_mint_pubkey,
            token_program_id=execution_quote_token_program,
        )
        global_config = self._derive_global_config()
        event_authority = self._derive_event_authority()
        coin_creator_vault_authority = self._derive_coin_creator_vault_authority(
            pool_state
        )
        coin_creator_vault_ata = get_associated_token_address(
            coin_creator_vault_authority,
            execution_quote_mint_pubkey,
            token_program_id=execution_quote_token_program,
        )
        fee_config = self._derive_fee_config()

        common_accounts = [
            AccountMeta(pubkey=pool_pubkey, is_signer=False, is_writable=True),
            AccountMeta(pubkey=user_wallet, is_signer=True, is_writable=True),
            AccountMeta(pubkey=global_config, is_signer=False, is_writable=False),
            AccountMeta(
                pubkey=execution_base_mint_pubkey, is_signer=False, is_writable=False
            ),
            AccountMeta(
                pubkey=execution_quote_mint_pubkey,
                is_signer=False,
                is_writable=False,
            ),
        ]

        token_accounts = self._build_directional_token_accounts(
            pool_state=pool_state,
            input_mint=input_mint,
            user_input_ata=user_input_ata,
            user_output_ata=user_output_ata,
        )

        trailing_accounts = [
            AccountMeta(
                pubkey=protocol_fee_recipient, is_signer=False, is_writable=False
            ),
            AccountMeta(
                pubkey=protocol_fee_recipient_token_account,
                is_signer=False,
                is_writable=True,
            ),
            AccountMeta(
                pubkey=execution_base_token_program,
                is_signer=False,
                is_writable=False,
            ),
            AccountMeta(
                pubkey=execution_quote_token_program,
                is_signer=False,
                is_writable=False,
            ),
            AccountMeta(pubkey=SYSTEM_PROGRAM_ID, is_signer=False, is_writable=False),
            AccountMeta(
                pubkey=ASSOCIATED_TOKEN_PROGRAM_ID, is_signer=False, is_writable=False
            ),
            AccountMeta(pubkey=event_authority, is_signer=False, is_writable=False),
            AccountMeta(pubkey=program_pubkey, is_signer=False, is_writable=False),
            AccountMeta(
                pubkey=coin_creator_vault_ata, is_signer=False, is_writable=True
            ),
            AccountMeta(
                pubkey=coin_creator_vault_authority,
                is_signer=False,
                is_writable=False,
            ),
        ]

        if execution_direction == SwapDirection.QUOTE_TO_BASE:
            global_volume_accumulator = self._derive_global_volume_accumulator()
            user_volume_accumulator = self._derive_user_volume_accumulator(user_wallet)
            should_track_volume = self._should_track_volume(pool_state)
            # Helios spends a fixed quote budget and enforces a minimum base fill,
            # so the modern exact-quote-in PumpSwap buy contract is the natural
            # fit. This also avoids the legacy cashback-coin overflow seam seen
            # on exact-output/max-input buys.
            data = BUY_EXACT_QUOTE_IN_DISCRIMINATOR + struct.pack(
                "<QQ?", amount_in, min_amount_out, should_track_volume
            )
            accounts = [
                *common_accounts,
                *token_accounts,
                *trailing_accounts,
                AccountMeta(
                    pubkey=global_volume_accumulator,
                    is_signer=False,
                    is_writable=False,
                ),
                AccountMeta(
                    pubkey=user_volume_accumulator,
                    is_signer=False,
                    is_writable=True,
                ),
                AccountMeta(pubkey=fee_config, is_signer=False, is_writable=False),
                AccountMeta(
                    pubkey=PUMP_FEE_PROGRAM_ID, is_signer=False, is_writable=False
                ),
            ]
            if should_track_volume:
                cashback_wsol_ata = self._derive_user_volume_accumulator_wsol_ata(
                    user_volume_accumulator=user_volume_accumulator
                )
                accounts.append(
                    AccountMeta(
                        pubkey=cashback_wsol_ata,
                        is_signer=False,
                        is_writable=True,
                    )
                )
        else:
            should_track_volume = self._should_track_volume(pool_state)
            user_volume_accumulator = self._derive_user_volume_accumulator(user_wallet)
            data = SELL_DISCRIMINATOR + struct.pack("<QQ", amount_in, min_amount_out)
            accounts = [
                *common_accounts,
                *token_accounts,
                *trailing_accounts,
                AccountMeta(pubkey=fee_config, is_signer=False, is_writable=False),
                AccountMeta(
                    pubkey=PUMP_FEE_PROGRAM_ID, is_signer=False, is_writable=False
                ),
            ]
            if should_track_volume:
                cashback_wsol_ata = self._derive_user_volume_accumulator_wsol_ata(
                    user_volume_accumulator=user_volume_accumulator,
                )
                accounts.extend(
                    [
                        AccountMeta(
                            pubkey=cashback_wsol_ata,
                            is_signer=False,
                            is_writable=True,
                        ),
                        AccountMeta(
                            pubkey=user_volume_accumulator,
                            is_signer=False,
                            is_writable=True,
                        ),
                    ]
                )

        return Instruction(program_id=program_pubkey, accounts=accounts, data=data)

    def _build_directional_token_accounts(
        self,
        *,
        pool_state: PoolState,
        input_mint: str,
        user_input_ata: Pubkey,
        user_output_ata: Pubkey,
    ) -> list[AccountMeta]:
        """Build token accounts in PumpSwap's fixed protocol execution order."""
        user_base_token_account, user_quote_token_account = (
            self._get_user_token_accounts_in_execution_order(
                pool_state=pool_state,
                input_mint=input_mint,
                user_input_ata=user_input_ata,
                user_output_ata=user_output_ata,
            )
        )

        return [
            AccountMeta(
                pubkey=user_base_token_account, is_signer=False, is_writable=True
            ),
            AccountMeta(
                pubkey=user_quote_token_account, is_signer=False, is_writable=True
            ),
            AccountMeta(
                pubkey=Pubkey.from_string(pool_state.execution_base_vault),
                is_signer=False,
                is_writable=True,
            ),
            AccountMeta(
                pubkey=Pubkey.from_string(pool_state.execution_quote_vault),
                is_signer=False,
                is_writable=True,
            ),
        ]

    def _get_protocol_fee_recipient(self, pool_state: PoolState) -> Pubkey:
        """Resolve one valid protocol fee recipient from fetched pool metadata."""
        extra_value = pool_state.extra.get("protocol_fee_recipient")
        if not isinstance(extra_value, str) or not extra_value:
            raise ValueError(
                "PumpSwap pool state was missing protocol_fee_recipient metadata"
            )
        return Pubkey.from_string(extra_value)

    def _derive_global_config(self) -> Pubkey:
        """Derive the PumpSwap GlobalConfig PDA."""
        pda, _ = Pubkey.find_program_address(
            [b"global_config"], Pubkey.from_string(self.PROGRAM_ID)
        )
        return pda

    def _derive_event_authority(self) -> Pubkey:
        """Derive the shared Anchor event-authority PDA."""
        pda, _ = Pubkey.find_program_address(
            [b"__event_authority"], Pubkey.from_string(self.PROGRAM_ID)
        )
        return pda

    def _derive_coin_creator_vault_authority(self, pool_state: PoolState) -> Pubkey:
        """Derive the creator-vault authority PDA for creator-fee accounting."""
        coin_creator = pool_state.extra.get("coin_creator")
        if not isinstance(coin_creator, str) or not coin_creator:
            raise ValueError("PumpSwap pool state was missing coin_creator metadata")
        pda, _ = Pubkey.find_program_address(
            [b"creator_vault", bytes(Pubkey.from_string(coin_creator))],
            Pubkey.from_string(self.PROGRAM_ID),
        )
        return pda

    def _derive_global_volume_accumulator(self) -> Pubkey:
        """Derive the global volume accumulator PDA used on PumpSwap buys."""
        pda, _ = Pubkey.find_program_address(
            [b"global_volume_accumulator"], Pubkey.from_string(self.PROGRAM_ID)
        )
        return pda

    def _derive_user_volume_accumulator(self, user_wallet: Pubkey) -> Pubkey:
        """Derive the per-user volume accumulator PDA used on PumpSwap buys."""
        pda, _ = Pubkey.find_program_address(
            [b"user_volume_accumulator", bytes(user_wallet)],
            Pubkey.from_string(self.PROGRAM_ID),
        )
        return pda

    def derive_user_volume_accumulator(self, user_wallet: Pubkey) -> Pubkey:
        """Return the Pump AMM user-volume accumulator PDA for a wallet."""
        return self._derive_user_volume_accumulator(user_wallet)

    def _derive_user_volume_accumulator_wsol_ata(
        self,
        *,
        user_volume_accumulator: Pubkey,
    ) -> Pubkey:
        """Derive the fixed WSOL cashback ATA for the Pump AMM user accumulator."""
        return get_associated_token_address(
            user_volume_accumulator,
            WSOL_MINT_PUBKEY,
            token_program_id=TOKEN_PROGRAM_ID,
        )

    def derive_user_volume_accumulator_wsol_ata(self, user_wallet: Pubkey) -> Pubkey:
        """Return the accumulator WSOL ATA that stores PumpSwap cashback."""
        return self._derive_user_volume_accumulator_wsol_ata(
            user_volume_accumulator=self._derive_user_volume_accumulator(user_wallet)
        )

    def should_track_cashback(self, pool_state: PoolState) -> bool:
        """Return whether PumpSwap cashback remaining accounts are needed."""
        return self._should_track_volume(pool_state)

    def build_init_user_volume_accumulator_instruction(
        self, *, payer: Pubkey, user: Pubkey
    ) -> Instruction:
        """Build PumpSwap `init_user_volume_accumulator` for first-time users."""
        program_pubkey = Pubkey.from_string(self.PROGRAM_ID)
        user_volume_accumulator = self._derive_user_volume_accumulator(user)
        return Instruction(
            program_id=program_pubkey,
            accounts=[
                AccountMeta(pubkey=payer, is_signer=True, is_writable=True),
                AccountMeta(pubkey=user, is_signer=False, is_writable=False),
                AccountMeta(
                    pubkey=user_volume_accumulator,
                    is_signer=False,
                    is_writable=True,
                ),
                AccountMeta(
                    pubkey=SYSTEM_PROGRAM_ID,
                    is_signer=False,
                    is_writable=False,
                ),
                AccountMeta(
                    pubkey=self._derive_event_authority(),
                    is_signer=False,
                    is_writable=False,
                ),
                AccountMeta(pubkey=program_pubkey, is_signer=False, is_writable=False),
            ],
            data=INIT_USER_VOLUME_ACCUMULATOR_DISCRIMINATOR,
        )

    def build_claim_cashback_instruction(
        self, *, user: Pubkey, user_wsol_token_account: Pubkey
    ) -> Instruction:
        """Build PumpSwap `claim_cashback` for accumulated AMM WSOL cashback."""
        program_pubkey = Pubkey.from_string(self.PROGRAM_ID)
        user_volume_accumulator = self._derive_user_volume_accumulator(user)
        accumulator_wsol_ata = self._derive_user_volume_accumulator_wsol_ata(
            user_volume_accumulator=user_volume_accumulator
        )
        return Instruction(
            program_id=program_pubkey,
            accounts=[
                AccountMeta(pubkey=user, is_signer=False, is_writable=True),
                AccountMeta(
                    pubkey=user_volume_accumulator,
                    is_signer=False,
                    is_writable=True,
                ),
                AccountMeta(
                    pubkey=WSOL_MINT_PUBKEY,
                    is_signer=False,
                    is_writable=False,
                ),
                AccountMeta(
                    pubkey=TOKEN_PROGRAM_ID,
                    is_signer=False,
                    is_writable=False,
                ),
                AccountMeta(
                    pubkey=accumulator_wsol_ata,
                    is_signer=False,
                    is_writable=True,
                ),
                AccountMeta(
                    pubkey=user_wsol_token_account,
                    is_signer=False,
                    is_writable=True,
                ),
                AccountMeta(
                    pubkey=SYSTEM_PROGRAM_ID,
                    is_signer=False,
                    is_writable=False,
                ),
                AccountMeta(
                    pubkey=self._derive_event_authority(),
                    is_signer=False,
                    is_writable=False,
                ),
                AccountMeta(pubkey=program_pubkey, is_signer=False, is_writable=False),
            ],
            data=CLAIM_CASHBACK_DISCRIMINATOR,
        )

    def _should_track_volume(self, pool_state: PoolState) -> bool:
        """Return whether this swap should request PumpSwap volume tracking.

        PumpSwap cashback is only active when the traded coin is cashback-aware
        *and* the current global config has cashback enabled. If the global flag
        is off, the trade should still succeed without the cashback-specific
        remaining accounts and the creator fee simply routes normally.
        """
        return bool(pool_state.extra.get("is_cashback_coin")) and bool(
            pool_state.extra.get("is_cashback_enabled")
        )

    def _derive_fee_config(self) -> Pubkey:
        """Derive the Pump fees config PDA for PumpSwap."""
        pda, _ = Pubkey.find_program_address(
            [b"fee_config", bytes(Pubkey.from_string(self.PROGRAM_ID))],
            PUMP_FEE_PROGRAM_ID,
        )
        return pda


register_builder(PUMPSWAP_PROGRAM, PumpswapBuilder)
