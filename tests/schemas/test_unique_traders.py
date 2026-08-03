"""
Unit tests for `helios.schemas.unique_traders`.

These tests validate core schema contracts used throughout the unique-trader pipeline:
- Enum value stability
- Default factories (no shared mutable defaults)
- SYSTEM_ADDRESSES contains critical system/program addresses
"""

from __future__ import annotations

from datetime import datetime, timezone


from helios.schemas.unique_traders import (
    AddressType,
    PoolTraderState,
    SYSTEM_ADDRESSES,
    TraderWindow,
    TransactionWithTrader,
)


class TestAddressType:
    def test_enum_values_are_stable(self) -> None:
        """Address types are persisted/observability-facing and should not drift."""
        assert AddressType.USER.value == "user"
        assert AddressType.PROGRAM.value == "program"
        assert AddressType.SYSTEM.value == "system"
        assert AddressType.EXCLUDED.value == "excluded"


class TestSystemAddresses:
    def test_contains_known_system_programs(self) -> None:
        """Includes core system/program addresses that must be excluded from trader counts."""
        expected = {
            "11111111111111111111111111111111",  # System Program
            "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",  # SPL Token Program
            "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL",  # Associated Token Program
            "SysvarRent111111111111111111111111111111111",  # Rent Sysvar
            "SysvarC1ock11111111111111111111111111111111",  # Clock Sysvar
            "ComputeBudget111111111111111111111111111111",  # Compute Budget Program
        }
        assert expected.issubset(SYSTEM_ADDRESSES)


class TestTraderWindow:
    def test_defaults_and_mutable_factories(self) -> None:
        """Defaults are independent between instances and counters begin at 0."""
        now = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        w1 = TraderWindow(
            pool_id="p", window_start=now, window_end=now, window_type="15s"
        )
        w2 = TraderWindow(
            pool_id="p", window_start=now, window_end=now, window_type="15s"
        )

        assert w1.unique_addresses == set()
        assert w1.unique_count == 0
        assert w1.new_traders == 0
        assert w1.hll_sketch is None
        assert w1.capped is False
        assert w1.cap_dropped_count == 0
        assert w1.addresses_cleared is False

        w1.unique_addresses.add("X")
        assert w2.unique_addresses == set()


class TestPoolTraderState:
    def test_defaults_and_mutable_factories(self) -> None:
        """Rolling windows list is not shared; default counters are 0."""
        s1 = PoolTraderState(pool_id="p")
        s2 = PoolTraderState(pool_id="p")

        assert s1.current_15s_window is None
        assert s1.rolling_24h_windows == []
        assert s1.unique_traders_15s == 0
        assert s1.unique_traders_24h == 0

        s1.rolling_24h_windows.append(
            TraderWindow(
                pool_id="p",
                window_start=datetime(2025, 1, 1, tzinfo=timezone.utc),
                window_end=datetime(2025, 1, 1, tzinfo=timezone.utc),
                window_type="15s",
            )
        )
        assert s2.rolling_24h_windows == []


class TestTransactionWithTrader:
    def test_basic_fields(self) -> None:
        """TransactionWithTrader carries key identity and classification info."""
        now = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        tx = TransactionWithTrader(
            signature="sig",
            slot=1,
            timestamp=now,
            pool_id="pool",
            fee_payer="payer",
            is_valid_trader=True,
            address_type=AddressType.USER,
        )
        assert tx.signature == "sig"
        assert tx.address_type is AddressType.USER
        assert tx.transaction_count_by_trader is None
        assert tx.is_bot_likely is None
