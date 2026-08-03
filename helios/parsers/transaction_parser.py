# helios/parsers/transaction_parser.py
"""Transaction parser for pool initialization transactions.

Parses full Solana transactions to extract pool initialization data for various
AMM types including Raydium V4.
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
from decimal import Decimal
from typing import Dict, Optional, Any, Tuple

from helios.constants import LAMPORTS_PER_SOL
from helios.schemas.pool_discovery import (
    PoolAccounts,
    DiscoveredPoolEnhanced,
    TransactionParseResult,
)
from helios.parsers.initialize2 import Initialize2Parser


class PoolInitializationParser:
    """Parse Raydium AMM V4 pool initialization transactions."""

    def __init__(self, rpc_client, *, program_id: str, fee_recipient: str):
        self.rpc = rpc_client
        self.program_id = program_id
        self.fee_recipient = fee_recipient
        self.init_parser = Initialize2Parser()

    async def parse_transaction(
        self, signature: str, slot: int, timestamp: datetime
    ) -> TransactionParseResult:
        try:
            tx_data = await self._fetch_transaction(signature)
            if not tx_data:
                return TransactionParseResult(
                    success=False, error="Failed to fetch transaction"
                )

            init_ix, _ = self._find_initialize2(tx_data)
            if not init_ix:
                return TransactionParseResult(
                    success=False, error="No Initialize2 instruction found"
                )

            instruction = self.init_parser.parse_base64(init_ix.get("data", ""))
            if not instruction:
                return TransactionParseResult(
                    success=False, error="Failed to parse Initialize2 data"
                )

            accounts = self._extract_accounts(init_ix)
            if not accounts:
                return TransactionParseResult(
                    success=False, error="Expected 21 accounts"
                )

            fee = self._calculate_creation_fee(tx_data)

            # Use instruction's open_time (Unix epoch) for accurate pool opening time
            pool_open_time = datetime.fromtimestamp(
                instruction.open_time, tz=timezone.utc
            )

            pool = DiscoveredPoolEnhanced(
                pool_id=accounts.pool_state,
                program_id=self.program_id,
                init_tx=signature,
                open_slot=slot,
                open_time=pool_open_time,
                discovered_at=datetime.now(timezone.utc),
                base_mint=accounts.base_mint,
                quote_mint=accounts.quote_mint,
                base_vault=accounts.base_vault,
                quote_vault=accounts.quote_vault,
                lp_mint=accounts.lp_mint,
                init_base_amount=instruction.init_coin_amount,
                init_quote_amount=instruction.init_pc_amount,
                init_base_ui=Decimal(0),
                init_quote_ui=Decimal(0),
                market_id=accounts.market,
                creator_wallet=accounts.user_wallet,
                creation_fee=fee,
            )

            return TransactionParseResult(success=True, pool=pool, raw_data=tx_data)
        except Exception as e:
            return TransactionParseResult(success=False, error=f"Parse error: {e}")

    async def _fetch_transaction(self, signature: str) -> Optional[Dict[str, Any]]:
        try:
            result = await self.rpc.call(
                "getTransaction",
                [
                    signature,
                    {
                        "encoding": "jsonParsed",
                        "commitment": "finalized",
                        "maxSupportedTransactionVersion": 0,
                    },
                ],
            )
            return result if result and not result.get("error") else None
        except Exception:
            return None

    def _find_initialize2(
        self, tx_data: Dict[str, Any]
    ) -> Tuple[Optional[Dict[str, Any]], Optional[int]]:
        try:
            instructions = (
                tx_data.get("transaction", {})
                .get("message", {})
                .get("instructions", [])
            )
            logs = tx_data.get("meta", {}).get("logMessages", [])

            for idx, ix in enumerate(instructions):
                if ix.get("programId") != self.program_id:
                    continue

                # Accept either log indicator OR discriminator + exact size
                has_log = any(
                    "initialize2: InitializeInstruction2" in log for log in logs
                )
                if has_log:
                    return ix, idx
                data_b64 = ix.get("data")
                if data_b64:
                    try:
                        data = base64.b64decode(data_b64)
                        if (
                            len(data) == Initialize2Parser.INSTRUCTION_SIZE
                            and data[0] == Initialize2Parser.DISCRIMINATOR
                        ):
                            return ix, idx
                    except Exception:
                        continue
            return None, None
        except Exception:
            return None, None

    def _extract_accounts(self, instruction: Dict[str, Any]) -> Optional[PoolAccounts]:
        accounts = instruction.get("accounts", [])
        if len(accounts) != 21:
            return None
        try:
            return PoolAccounts(
                token_program=accounts[0],
                ata_token_program=accounts[1],
                system_program=accounts[2],
                rent_sysvar=accounts[3],
                pool_state=accounts[4],
                amm_authority=accounts[5],
                amm_open_orders=accounts[6],
                lp_mint=accounts[7],
                base_mint=accounts[8],
                quote_mint=accounts[9],
                base_vault=accounts[10],
                quote_vault=accounts[11],
                amm_target_orders=accounts[12],
                amm_config=accounts[13],
                create_fee_destination=accounts[14],
                market_program=accounts[15],
                market=accounts[16],
                user_wallet=accounts[17],
                user_token_coin=accounts[18],
                user_token_pc=accounts[19],
                user_token_lp=accounts[20],
            )
        except Exception:
            return None

    def _calculate_creation_fee(self, tx_data: Dict[str, Any]) -> Decimal:
        try:
            inner = tx_data.get("meta", {}).get("innerInstructions", [])
            for group in inner:
                for ix in group.get("instructions", []):
                    parsed = ix.get("parsed")
                    if not parsed:
                        continue
                    if parsed.get("type") == "transfer":
                        info = parsed.get("info", {})
                        if info.get("destination") == self.fee_recipient:
                            lamports = int(info.get("lamports", 0))
                            return Decimal(lamports) / Decimal(LAMPORTS_PER_SOL)
            return Decimal(0)
        except Exception:
            return Decimal(0)
