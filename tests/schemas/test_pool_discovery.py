"""
Unit tests for `helios.schemas.pool_discovery`.

These are schema/data-structure tests intended to prevent accidental contract drift:
- Enum value stability
- Frozen dataclass immutability for parsed instruction shapes
- Default factories (no shared mutable defaults)
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from helios.schemas.pool_discovery import (
    DiscoveredPoolEnhanced,
    Initialize2Instruction,
    PoolAccounts,
    PoolValidationStatus,
    TransactionParseResult,
)


class TestPoolValidationStatus:
    def test_enum_values_are_stable(self) -> None:
        """Pool validation status strings are persisted/interop-facing and should not drift."""
        assert PoolValidationStatus.PENDING.value == "pending"
        assert PoolValidationStatus.VALID.value == "valid"
        assert PoolValidationStatus.INVALID_FREEZE.value == "invalid_freeze"
        assert PoolValidationStatus.INVALID_LIQUIDITY.value == "invalid_liquidity"
        assert PoolValidationStatus.INVALID_FEE.value == "invalid_fee"
        assert PoolValidationStatus.INVALID_MARKET.value == "invalid_market"
        assert PoolValidationStatus.INVALID_TRANSACTION.value == "invalid_transaction"
        assert PoolValidationStatus.ERROR.value == "error"


class TestInitialize2Instruction:
    def test_frozen_and_fields(self) -> None:
        """Parsed Initialize2 is immutable and carries the expected numeric fields."""
        instr = Initialize2Instruction(
            discriminator=1,
            nonce=255,
            open_time=1_700_000_000,
            init_pc_amount=123,
            init_coin_amount=456,
        )
        assert instr.discriminator == 1
        assert instr.nonce == 255
        assert instr.open_time == 1_700_000_000
        assert instr.init_pc_amount == 123
        assert instr.init_coin_amount == 456
        with pytest.raises(AttributeError):
            instr.nonce = 0  # type: ignore[misc]


class TestPoolAccounts:
    def test_frozen_and_has_21_fields(self) -> None:
        """Initialize2 account list shape is fixed (21 accounts) and should remain immutable."""
        accounts = PoolAccounts(
            token_program="token",
            ata_token_program="ata",
            system_program="system",
            rent_sysvar="rent",
            pool_state="pool_state",
            amm_authority="amm_auth",
            amm_open_orders="amm_oo",
            lp_mint="lp",
            base_mint="base",
            quote_mint="quote",
            base_vault="base_vault",
            quote_vault="quote_vault",
            amm_target_orders="amm_to",
            amm_config="amm_cfg",
            create_fee_destination="fee_dst",
            market_program="market_prog",
            market="market",
            user_wallet="user",
            user_token_coin="user_coin",
            user_token_pc="user_pc",
            user_token_lp="user_lp",
        )
        assert len(accounts.__dataclass_fields__) == 21
        with pytest.raises(AttributeError):
            accounts.market = "other"  # type: ignore[misc]


class TestDiscoveredPoolEnhanced:
    def test_defaults_and_mutable_factories(self) -> None:
        """Defaults use factories so lists are not shared across instances."""
        now = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        pool1 = DiscoveredPoolEnhanced(
            pool_id="pool",
            program_id="program",
            init_tx="sig",
            open_slot=1,
            open_time=now,
            discovered_at=now,
            base_mint="base",
            quote_mint="quote",
            base_vault="base_vault",
            quote_vault="quote_vault",
            lp_mint="lp",
            init_base_amount=1,
            init_quote_amount=2,
            init_base_ui=Decimal("1"),
            init_quote_ui=Decimal("2"),
            market_id="market",
            creator_wallet="creator",
            creation_fee=Decimal("0.01"),
        )
        pool2 = DiscoveredPoolEnhanced(
            pool_id="pool2",
            program_id="program",
            init_tx="sig2",
            open_slot=2,
            open_time=now,
            discovered_at=now,
            base_mint="base",
            quote_mint="quote",
            base_vault="base_vault",
            quote_vault="quote_vault",
            lp_mint="lp",
            init_base_amount=1,
            init_quote_amount=2,
            init_base_ui=Decimal("1"),
            init_quote_ui=Decimal("2"),
            market_id="market",
            creator_wallet="creator",
            creation_fee=Decimal("0.01"),
        )

        assert pool1.validation_status is PoolValidationStatus.PENDING
        assert pool1.validation_errors == []
        pool1.validation_errors.append("err")
        assert pool2.validation_errors == []

        assert pool1.base_symbol is None
        assert pool1.quote_symbol is None
        assert pool1.base_decimals is None
        assert pool1.quote_decimals is None


class TestTransactionParseResult:
    def test_defaults_and_success_case(self) -> None:
        """Parse results are explicit about success and carry optional raw_data."""
        ok = TransactionParseResult(success=True)
        assert ok.success is True
        assert ok.pool is None
        assert ok.error is None
        assert ok.raw_data is None

        fail = TransactionParseResult(success=False, error="bad", raw_data={"x": 1})
        assert fail.success is False
        assert fail.error == "bad"
        assert fail.raw_data == {"x": 1}
