# helios/trading/jito/sender.py
"""
Helius Sender - transaction manipulation and MEV-protected submission.

Handles the full flow of:
1. Deserializing Jupiter swap transactions
2. Decompiling to append tip instruction
3. Recompiling with tip
4. Submitting via Helius Sender endpoint

Helius Sender routes transactions through both Solana validators AND Jito
simultaneously, maximizing inclusion probability.
"""

import base64
import logging
import random
import time
from typing import List

import httpx
from solders.address_lookup_table_account import AddressLookupTableAccount
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.message import MessageV0
from solders.pubkey import Pubkey
from solders.system_program import TransferParams, transfer
from solders.transaction import VersionedTransaction

from .constants import (
    ALT_HEADER_SIZE_BYTES,
    PUBKEY_SIZE_BYTES,
    TIP_ACCOUNTS,
)

logger = logging.getLogger(__name__)


def _log_best_effort(
    log_method, message: str, *args: object, exc_info: object | None = None
) -> None:
    """Emit a log message without letting logger failures alter sender flow."""

    try:
        if exc_info is None:
            log_method(message, *args)
        else:
            log_method(message, *args, exc_info=exc_info)
    except Exception:
        pass


class SenderError(Exception):
    """Base exception for Helius Sender errors."""

    pass


class TransactionTooLargeError(SenderError):
    """Transaction exceeds maximum size after adding tip."""

    pass


class HeliusSender:
    """
    Helius Sender client for MEV-protected transaction submission.

    Handles transaction manipulation (append tip instruction) and
    submission via Helius Sender endpoint.

    Example:
        sender = HeliusSender(
            rpc_url="https://mainnet.helius-rpc.com?api-key=...",
            sender_endpoint="https://ewr-sender.helius-rpc.com/fast",
        )

        signature = await sender.send_with_tip(
            swap_tx_base64="...",
            wallet=my_keypair,
            tip_lamports=200000,
        )
    """

    # Maximum transaction size (Solana limit)
    MAX_TX_SIZE_BYTES = 1232

    # Tip instruction approximate size (transfer is small)
    TIP_INSTRUCTION_SIZE_ESTIMATE = 50

    def __init__(
        self,
        rpc_url: str,
        sender_endpoint: str,
        timeout_seconds: float = 30.0,
    ):
        """
        Initialize the Helius Sender.

        Args:
            rpc_url: Helius RPC URL (with API key) for ALT fetching
            sender_endpoint: Helius Sender endpoint for submission
            timeout_seconds: HTTP timeout for requests
        """
        self._rpc_url = rpc_url
        self._sender_endpoint = sender_endpoint
        self._timeout = timeout_seconds

    async def send_with_tip(
        self,
        swap_tx_base64: str,
        wallet: Keypair,
        tip_lamports: int,
    ) -> str:
        """
        Send a Jupiter swap transaction with Jito tip via Helius Sender.

        This is the main entry point. It:
        1. Deserializes the Jupiter transaction
        2. Fetches required ALTs
        3. Appends a tip instruction
        4. Recompiles and signs
        5. Submits via Helius Sender

        Args:
            swap_tx_base64: Base64-encoded Jupiter swap transaction
            wallet: Keypair to sign with (must be the payer in the original tx)
            tip_lamports: Tip amount in lamports

        Returns:
            Transaction signature as base58 string

        Raises:
            SenderError: If transaction manipulation or submission fails
            TransactionTooLargeError: If transaction exceeds size limit after tip
        """
        try:
            # Step 1: Deserialize original transaction
            original_tx = self._deserialize_transaction(swap_tx_base64)

            # Step 2: Check if we have room for tip instruction
            original_size = len(base64.b64decode(swap_tx_base64))
            if (
                original_size + self.TIP_INSTRUCTION_SIZE_ESTIMATE
                > self.MAX_TX_SIZE_BYTES
            ):
                logger.warning(
                    "Transaction may be too large for tip: %d + ~%d > %d",
                    original_size,
                    self.TIP_INSTRUCTION_SIZE_ESTIMATE,
                    self.MAX_TX_SIZE_BYTES,
                )

            # Step 3: Fetch ALTs if needed
            alt_accounts = await self._fetch_alts(original_tx)

            # Step 4: Decompile, append tip, recompile
            new_tx = self._append_tip_and_recompile(
                original_tx=original_tx,
                alt_accounts=alt_accounts,
                wallet=wallet,
                tip_lamports=tip_lamports,
            )

            # Step 5: Verify size
            serialized = bytes(new_tx)
            if len(serialized) > self.MAX_TX_SIZE_BYTES:
                raise TransactionTooLargeError(
                    f"Transaction too large after tip: {len(serialized)} > {self.MAX_TX_SIZE_BYTES}"
                )

            logger.debug(
                "Transaction with tip: %d bytes (tip=%d lamports)",
                len(serialized),
                tip_lamports,
            )

            # Step 6: Submit via Sender
            signature = await self._submit_to_sender(new_tx)

            return signature

        except SenderError:
            raise
        except Exception as e:
            _log_best_effort(
                logger.error, "Failed to send with tip: %s", e, exc_info=True
            )
            raise SenderError(f"Transaction send failed: {e}") from e

    def _deserialize_transaction(self, tx_base64: str) -> VersionedTransaction:
        """Deserialize a base64-encoded transaction."""
        tx_bytes = base64.b64decode(tx_base64)
        return VersionedTransaction.from_bytes(tx_bytes)

    async def _fetch_alts(
        self,
        tx: VersionedTransaction,
    ) -> List[AddressLookupTableAccount]:
        """
        Fetch Address Lookup Table accounts needed for decompilation.

        Args:
            tx: The transaction to get ALTs for

        Returns:
            List of parsed ALT accounts
        """
        message = tx.message

        if not hasattr(message, "address_table_lookups"):
            return []

        alt_lookups = message.address_table_lookups
        if not alt_lookups:
            return []

        alt_accounts: List[AddressLookupTableAccount] = []

        async with httpx.AsyncClient() as client:
            for lookup in alt_lookups:
                alt_key = lookup.account_key

                resp = await client.post(
                    self._rpc_url,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "getAccountInfo",
                        "params": [str(alt_key), {"encoding": "base64"}],
                    },
                    timeout=self._timeout,
                )
                resp.raise_for_status()
                data = resp.json()

                if not data.get("result") or not data["result"].get("value"):
                    _log_best_effort(logger.warning, "ALT not found: %s", alt_key)
                    continue

                # Parse ALT data
                raw_data = base64.b64decode(data["result"]["value"]["data"][0])
                addresses = self._parse_alt_addresses(raw_data)

                alt_account = AddressLookupTableAccount(
                    key=alt_key,
                    addresses=addresses,
                )
                alt_accounts.append(alt_account)

                logger.debug(
                    "Fetched ALT %s with %d addresses", alt_key, len(addresses)
                )

        return alt_accounts

    def _parse_alt_addresses(self, raw_data: bytes) -> List[Pubkey]:
        """
        Parse addresses from raw ALT account data.

        ALT format: 56-byte header followed by 32-byte pubkeys
        """
        addresses_data = raw_data[ALT_HEADER_SIZE_BYTES:]
        num_addresses = len(addresses_data) // PUBKEY_SIZE_BYTES

        addresses: List[Pubkey] = []
        for i in range(num_addresses):
            start = i * PUBKEY_SIZE_BYTES
            end = start + PUBKEY_SIZE_BYTES
            addr_bytes = addresses_data[start:end]
            addresses.append(Pubkey.from_bytes(addr_bytes))

        return addresses

    def _append_tip_and_recompile(
        self,
        original_tx: VersionedTransaction,
        alt_accounts: List[AddressLookupTableAccount],
        wallet: Keypair,
        tip_lamports: int,
    ) -> VersionedTransaction:
        """
        Decompile transaction, append tip instruction, and recompile.

        Args:
            original_tx: Original Jupiter swap transaction
            alt_accounts: Parsed ALT accounts for decompilation
            wallet: Wallet keypair (payer and signer)
            tip_lamports: Tip amount in lamports

        Returns:
            New transaction with tip instruction appended
        """
        message = original_tx.message

        # Build full account key list for index resolution
        static_keys = list(message.account_keys)
        full_keys = list(static_keys)

        # Resolve ALT addresses in order (writable first, then readonly)
        for lookup in message.address_table_lookups:
            alt_key_str = str(lookup.account_key)

            # Find matching ALT account
            alt_account = next(
                (a for a in alt_accounts if str(a.key) == alt_key_str), None
            )
            if not alt_account:
                continue

            addresses = alt_account.addresses

            # Add writable addresses first
            for idx in lookup.writable_indexes:
                if idx < len(addresses):
                    full_keys.append(addresses[idx])

            # Then readonly addresses
            for idx in lookup.readonly_indexes:
                if idx < len(addresses):
                    full_keys.append(addresses[idx])

        # Decompile instructions
        high_level_instructions = self._decompile_instructions(
            message=message,
            full_keys=full_keys,
            static_key_count=len(static_keys),
        )

        # Create tip instruction
        tip_account = Pubkey.from_string(random.choice(TIP_ACCOUNTS))
        tip_ix = transfer(
            TransferParams(
                from_pubkey=wallet.pubkey(),
                to_pubkey=tip_account,
                lamports=tip_lamports,
            )
        )

        logger.debug(
            "Appending tip: %d lamports to %s",
            tip_lamports,
            tip_account,
        )

        # Append tip to instructions
        all_instructions = high_level_instructions + [tip_ix]

        # Recompile message
        new_message = MessageV0.try_compile(
            payer=wallet.pubkey(),
            instructions=all_instructions,
            address_lookup_table_accounts=alt_accounts,
            recent_blockhash=message.recent_blockhash,
        )

        # Create and sign new transaction
        new_tx = VersionedTransaction(new_message, [wallet])

        return new_tx

    def _decompile_instructions(
        self,
        message: MessageV0,
        full_keys: List[Pubkey],
        static_key_count: int,
    ) -> List[Instruction]:
        """
        Decompile compiled instructions back to high-level form.

        Args:
            message: The MessageV0 containing compiled instructions
            full_keys: Full list of account keys (static + ALT resolved)
            static_key_count: Number of static keys (for signer/writable detection)

        Returns:
            List of high-level Instruction objects
        """
        header = message.header
        num_required_sigs = header.num_required_signatures
        num_readonly_signed = header.num_readonly_signed_accounts
        num_readonly_unsigned = header.num_readonly_unsigned_accounts

        instructions: List[Instruction] = []

        for cix in message.instructions:
            # Resolve program ID
            program_id = full_keys[cix.program_id_index]

            # Resolve account metas
            account_metas: List[AccountMeta] = []
            for acc_idx in cix.accounts:
                pubkey = full_keys[acc_idx]

                # Determine signer status
                is_signer = acc_idx < num_required_sigs

                # Determine writable status
                if acc_idx < num_required_sigs:
                    # Signed account: writable if before readonly_signed boundary
                    is_writable = acc_idx < (num_required_sigs - num_readonly_signed)
                elif acc_idx < static_key_count:
                    # Unsigned static account: writable if before readonly_unsigned boundary
                    is_writable = acc_idx < (static_key_count - num_readonly_unsigned)
                else:
                    # ALT-resolved account: conservatively mark as writable
                    # (actual writability was determined by writable_indexes vs readonly_indexes)
                    is_writable = True

                account_metas.append(
                    AccountMeta(
                        pubkey=pubkey,
                        is_signer=is_signer,
                        is_writable=is_writable,
                    )
                )

            # Create high-level instruction
            ix = Instruction(
                program_id=program_id,
                accounts=account_metas,
                data=bytes(cix.data),
            )
            instructions.append(ix)

        return instructions

    async def _submit_to_sender(self, tx: VersionedTransaction) -> str:
        """
        Submit transaction via Helius Sender endpoint.

        Args:
            tx: Signed transaction to submit

        Returns:
            Transaction signature as base58 string

        Raises:
            SenderError: If submission fails
        """
        serialized = bytes(tx)
        tx_base64 = base64.b64encode(serialized).decode()

        async with httpx.AsyncClient() as client:
            resp = await client.post(
                self._sender_endpoint,
                json={
                    "jsonrpc": "2.0",
                    "id": str(int(time.time() * 1000)),
                    "method": "sendTransaction",
                    "params": [
                        tx_base64,
                        {
                            "encoding": "base64",
                            "skipPreflight": True,  # Required for Sender
                            "maxRetries": 0,  # Sender handles retries
                        },
                    ],
                },
                timeout=self._timeout,
            )
            resp.raise_for_status()
            result = resp.json()

            if "error" in result:
                error_msg = result["error"].get("message", str(result["error"]))
                _log_best_effort(logger.error, "Sender error: %s", error_msg)
                raise SenderError(f"Sender rejected transaction: {error_msg}")

            signature = result.get("result")
            if not signature:
                raise SenderError(f"No signature in Sender response: {result}")

            logger.info("Transaction submitted via Sender: %s", signature)
            return signature

    async def send_without_tip(self, tx: VersionedTransaction) -> str:
        """
        Send a transaction via Sender without modifying it.

        Useful for pre-signed transactions that just need MEV protection.

        Args:
            tx: Signed transaction to submit

        Returns:
            Transaction signature
        """
        return await self._submit_to_sender(tx)
