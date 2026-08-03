"""Comprehensive tests for helios.parsers.ray_log module.

This module tests the RayLogParser which decodes ray_log entries from Raydium V4
swap transactions. The parser handles direction remapping from pool perspective
to user perspective, which is critical for correct volume tracking.

Key semantics tested:
- raw_direction=1: Pool sends BASE → User receives base → User sold QUOTE → QUOTE_TO_BASE
- raw_direction=2: Pool sends QUOTE → User receives quote → User sold BASE → BASE_TO_QUOTE
"""

from __future__ import annotations

import base64


from helios.parsers.ray_log import RayLogParser
from helios.schemas.volume import SwapDirection, SwapLogEntry


# --- Helper Functions ---


def make_ray_log_bytes(
    log_type: int,
    amount_in: int = 0,
    minimum_out: int = 0,
    raw_direction: int = 1,
    user_source: int = 0,
    pool_coin_after: int = 0,
    pool_pc_after: int = 0,
    out_amount: int = 0,
) -> bytes:
    """Construct a 57-byte ray_log payload.

    Layout (57 bytes total):
      [0]:      log_type (u8)
      [1-9]:    amount_in (u64) - for SWAP_BASE_IN; max_in for SWAP_BASE_OUT
      [9-17]:   minimum_out (u64) - for SWAP_BASE_IN; amount_out_requested for SWAP_BASE_OUT
      [17-25]:  raw_direction (u64) - 1=pool sends base, 2=pool sends quote
      [25-33]:  user_source (u64)
      [33-41]:  pool_coin_after (u64) - base reserves after swap
      [41-49]:  pool_pc_after (u64) - quote reserves after swap
      [49-57]:  out_amount (u64) - for SWAP_BASE_IN; deduct_in for SWAP_BASE_OUT
    """
    buf = bytearray(RayLogParser.RAY_LOG_SIZE)
    buf[0] = log_type
    buf[1:9] = amount_in.to_bytes(8, "little")
    buf[9:17] = minimum_out.to_bytes(8, "little")
    buf[17:25] = raw_direction.to_bytes(8, "little")
    buf[25:33] = user_source.to_bytes(8, "little")
    buf[33:41] = pool_coin_after.to_bytes(8, "little")
    buf[41:49] = pool_pc_after.to_bytes(8, "little")
    buf[49:57] = out_amount.to_bytes(8, "little")
    return bytes(buf)


def make_log_message(ray_log_bytes: bytes) -> str:
    """Create a log message string with ray_log: prefix."""
    b64 = base64.b64encode(ray_log_bytes).decode()
    return f"ray_log: {b64}"


# --- Test Constants ---


class TestRayLogConstants:
    """Tests for RayLogParser constants."""

    def test_ray_log_size(self):
        """RAY_LOG_SIZE should be 57 bytes."""
        assert RayLogParser.RAY_LOG_SIZE == 57

    def test_log_type_values(self):
        """Log type constants should match Raydium spec."""
        assert RayLogParser.LOG_TYPE_DEPOSIT == 1
        assert RayLogParser.LOG_TYPE_WITHDRAW == 2
        assert RayLogParser.LOG_TYPE_SWAP_BASE_IN == 3
        assert RayLogParser.LOG_TYPE_SWAP_BASE_OUT == 4

    def test_ray_log_pattern(self):
        """Ray log pattern should match base64 content."""
        pattern = RayLogParser.RAY_LOG_PATTERN
        match = pattern.search("ray_log: AAAA")
        assert match is not None
        assert match.group(1) == "AAAA"


# --- Test parse_swap_log ---


class TestParseSwapLogBasic:
    """Basic tests for parse_swap_log method."""

    def test_wrong_size_returns_none(self):
        """Should return None for wrong-sized data."""
        assert RayLogParser.parse_swap_log(b"") is None
        assert RayLogParser.parse_swap_log(b"\x00") is None
        assert RayLogParser.parse_swap_log(b"\x00" * 56) is None
        assert RayLogParser.parse_swap_log(b"\x00" * 58) is None

    def test_correct_size_with_invalid_type_returns_none(self):
        """Should return None for non-swap log types."""
        deposit_log = make_ray_log_bytes(log_type=RayLogParser.LOG_TYPE_DEPOSIT)
        assert RayLogParser.parse_swap_log(deposit_log) is None

        withdraw_log = make_ray_log_bytes(log_type=RayLogParser.LOG_TYPE_WITHDRAW)
        assert RayLogParser.parse_swap_log(withdraw_log) is None

    def test_unknown_log_type_returns_none(self):
        """Should return None for unknown log types."""
        unknown_log = make_ray_log_bytes(log_type=99)
        assert RayLogParser.parse_swap_log(unknown_log) is None


class TestParseSwapLogSwapBaseIn:
    """Tests for SWAP_BASE_IN log type parsing."""

    def test_basic_swap_base_in(self):
        """Should parse SWAP_BASE_IN log correctly."""
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            amount_in=1_000_000_000,  # 1 SOL input
            minimum_out=900_000_000,  # Minimum output
            raw_direction=1,  # Pool sends base → QUOTE_TO_BASE
            user_source=12345,
            pool_coin_after=500_000_000_000,  # Base reserves
            pool_pc_after=50_000_000_000,  # Quote reserves
            out_amount=950_000_000,  # Actual output
        )

        entry = RayLogParser.parse_swap_log(log_bytes)
        assert entry is not None
        assert entry.log_type == RayLogParser.LOG_TYPE_SWAP_BASE_IN
        assert entry.amount_in == 1_000_000_000
        assert entry.minimum_out == 900_000_000
        assert entry.out_amount == 950_000_000
        assert entry.user_source == 12345
        assert entry.pool_coin_after == 500_000_000_000
        assert entry.pool_pc_after == 50_000_000_000

    def test_swap_base_in_direction_1(self):
        """raw_direction=1 should map to QUOTE_TO_BASE (user buys base)."""
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            raw_direction=1,
        )
        entry = RayLogParser.parse_swap_log(log_bytes)
        assert entry is not None
        # Pool sends base → user receives base → user sold quote
        assert entry.direction == SwapDirection.QUOTE_TO_BASE

    def test_swap_base_in_direction_2(self):
        """raw_direction=2 should map to BASE_TO_QUOTE (user sells base)."""
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            raw_direction=2,
        )
        entry = RayLogParser.parse_swap_log(log_bytes)
        assert entry is not None
        # Pool sends quote → user receives quote → user sold base
        assert entry.direction == SwapDirection.BASE_TO_QUOTE


class TestParseSwapLogSwapBaseOut:
    """Tests for SWAP_BASE_OUT log type parsing."""

    def test_basic_swap_base_out(self):
        """Should parse SWAP_BASE_OUT log correctly."""
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_OUT,
            amount_in=1_100_000_000,  # max_in for SWAP_BASE_OUT
            minimum_out=1_000_000_000,  # amount_out_requested
            raw_direction=2,
            user_source=67890,
            pool_coin_after=499_000_000_000,
            pool_pc_after=51_000_000_000,
            out_amount=1_050_000_000,  # deduct_in for SWAP_BASE_OUT
        )

        entry = RayLogParser.parse_swap_log(log_bytes)
        assert entry is not None
        assert entry.log_type == RayLogParser.LOG_TYPE_SWAP_BASE_OUT
        assert entry.max_in == 1_100_000_000
        assert entry.amount_out_requested == 1_000_000_000
        assert entry.deduct_in == 1_050_000_000

    def test_swap_base_out_direction_1(self):
        """raw_direction=1 should map to QUOTE_TO_BASE."""
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_OUT,
            raw_direction=1,
        )
        entry = RayLogParser.parse_swap_log(log_bytes)
        assert entry is not None
        assert entry.direction == SwapDirection.QUOTE_TO_BASE

    def test_swap_base_out_direction_2(self):
        """raw_direction=2 should map to BASE_TO_QUOTE."""
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_OUT,
            raw_direction=2,
        )
        entry = RayLogParser.parse_swap_log(log_bytes)
        assert entry is not None
        assert entry.direction == SwapDirection.BASE_TO_QUOTE


class TestParseSwapLogDirectionEdgeCases:
    """Tests for direction remapping edge cases."""

    def test_unknown_direction_returns_none(self):
        """Unknown direction values should return None."""
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            raw_direction=0,
        )
        assert RayLogParser.parse_swap_log(log_bytes) is None

    def test_direction_3_returns_none(self):
        """Direction value 3 should return None."""
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            raw_direction=3,
        )
        assert RayLogParser.parse_swap_log(log_bytes) is None

    def test_large_direction_returns_none(self):
        """Very large direction value should return None."""
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            raw_direction=999999,
        )
        assert RayLogParser.parse_swap_log(log_bytes) is None


class TestParseSwapLogAmounts:
    """Tests for amount parsing with various values."""

    def test_zero_amounts(self):
        """Should handle zero amounts."""
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            amount_in=0,
            minimum_out=0,
            out_amount=0,
            raw_direction=1,
        )
        entry = RayLogParser.parse_swap_log(log_bytes)
        assert entry is not None
        assert entry.amount_in == 0
        assert entry.minimum_out == 0
        assert entry.out_amount == 0

    def test_large_amounts(self):
        """Should handle large u64 amounts (near max)."""
        large_val = 2**63 - 1  # Large but fits in signed i64
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            amount_in=large_val,
            pool_coin_after=large_val,
            raw_direction=1,
        )
        entry = RayLogParser.parse_swap_log(log_bytes)
        assert entry is not None
        assert entry.amount_in == large_val
        assert entry.pool_coin_after == large_val

    def test_realistic_memecoin_amounts(self):
        """Should handle realistic memecoin amounts (billions of tokens)."""
        # 14 billion tokens with 6 decimals = 14_048_853_246_584_176 raw
        memecoin_amount = 14_048_853_246_584_176
        wsol_amount = 80_972_924  # ~0.08 WSOL
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            amount_in=memecoin_amount,
            out_amount=wsol_amount,
            raw_direction=2,  # BASE_TO_QUOTE (selling memecoin)
        )
        entry = RayLogParser.parse_swap_log(log_bytes)
        assert entry is not None
        assert entry.amount_in == memecoin_amount
        assert entry.out_amount == wsol_amount


# --- Test extract_from_logs ---


class TestExtractFromLogs:
    """Tests for extract_from_logs method."""

    def test_single_valid_log(self):
        """Should extract single valid ray_log entry."""
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            amount_in=1000,
            raw_direction=1,
        )
        logs = [make_log_message(log_bytes)]
        entries = RayLogParser.extract_from_logs(logs)
        assert len(entries) == 1
        assert entries[0].amount_in == 1000

    def test_multiple_valid_logs(self):
        """Should extract multiple ray_log entries."""
        log1 = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            amount_in=1000,
            raw_direction=1,
        )
        log2 = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_OUT,
            amount_in=2000,
            raw_direction=2,
        )
        logs = [make_log_message(log1), make_log_message(log2)]
        entries = RayLogParser.extract_from_logs(logs)
        assert len(entries) == 2

    def test_mixed_log_messages(self):
        """Should only extract ray_log entries, ignoring others."""
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            raw_direction=1,
        )
        logs = [
            "Program log: Init market",
            make_log_message(log_bytes),
            "Program data: ABCDEF",
            "random text",
        ]
        entries = RayLogParser.extract_from_logs(logs)
        assert len(entries) == 1

    def test_empty_logs(self):
        """Should return empty list for no logs."""
        entries = RayLogParser.extract_from_logs([])
        assert entries == []

    def test_no_ray_logs(self):
        """Should return empty list when no ray_log entries present."""
        logs = ["Program log: Test", "random message"]
        entries = RayLogParser.extract_from_logs(logs)
        assert entries == []

    def test_invalid_base64_ignored(self):
        """Invalid base64 in ray_log should be ignored."""
        logs = ["ray_log: not_valid_base64!!!"]
        entries = RayLogParser.extract_from_logs(logs)
        assert entries == []

    def test_wrong_size_base64_ignored(self):
        """Correct base64 but wrong size should be ignored."""
        short_b64 = base64.b64encode(b"\x00" * 10).decode()
        logs = [f"ray_log: {short_b64}"]
        entries = RayLogParser.extract_from_logs(logs)
        assert entries == []

    def test_non_swap_logs_ignored(self):
        """Deposit/withdraw logs should be ignored."""
        deposit_log = make_ray_log_bytes(log_type=RayLogParser.LOG_TYPE_DEPOSIT)
        logs = [make_log_message(deposit_log)]
        entries = RayLogParser.extract_from_logs(logs)
        assert entries == []


# --- Test get_actual_amounts ---


class TestGetActualAmounts:
    """Tests for get_actual_amounts method."""

    def test_swap_base_in_amounts(self):
        """SWAP_BASE_IN: returns (amount_in, out_amount)."""
        entry = SwapLogEntry(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            direction=SwapDirection.QUOTE_TO_BASE,
            user_source=0,
            pool_coin_after=1000,
            pool_pc_after=2000,
            amount_in=500,
            minimum_out=400,
            out_amount=450,
        )
        inp, outp = RayLogParser.get_actual_amounts(entry)
        assert inp == 500
        assert outp == 450

    def test_swap_base_out_amounts(self):
        """SWAP_BASE_OUT: returns (deduct_in, amount_out_requested)."""
        entry = SwapLogEntry(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_OUT,
            direction=SwapDirection.BASE_TO_QUOTE,
            user_source=0,
            pool_coin_after=1000,
            pool_pc_after=2000,
            max_in=600,
            amount_out_requested=500,
            deduct_in=550,
        )
        inp, outp = RayLogParser.get_actual_amounts(entry)
        assert inp == 550
        assert outp == 500

    def test_none_amounts_default_to_zero(self):
        """None amounts should be treated as zero."""
        entry = SwapLogEntry(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            direction=SwapDirection.QUOTE_TO_BASE,
            user_source=0,
            pool_coin_after=1000,
            pool_pc_after=2000,
            # amount_in and out_amount default to None
        )
        inp, outp = RayLogParser.get_actual_amounts(entry)
        assert inp == 0
        assert outp == 0


# --- Test get_direction_tokens ---


class TestGetDirectionTokens:
    """Tests for get_direction_tokens method."""

    def test_base_to_quote(self):
        """BASE_TO_QUOTE: input is base, output is quote."""
        inp, outp = RayLogParser.get_direction_tokens(SwapDirection.BASE_TO_QUOTE)
        assert inp == "base"
        assert outp == "quote"

    def test_quote_to_base(self):
        """QUOTE_TO_BASE: input is quote, output is base."""
        inp, outp = RayLogParser.get_direction_tokens(SwapDirection.QUOTE_TO_BASE)
        assert inp == "quote"
        assert outp == "base"


# --- Integration Tests with Real-World Patterns ---


class TestRealWorldPatterns:
    """Tests using patterns from real Raydium V4 transactions."""

    def test_user_buys_memecoin_with_wsol(self):
        """User buys FIGHT with WSOL - should be QUOTE_TO_BASE.

        Real example: 120 WSOL → 2,806,430.576943 FIGHT
        From pool perspective: pool sends BASE (FIGHT) to user
        raw_direction = 1
        """
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            amount_in=120_000_000_000,  # 120 WSOL in lamports
            minimum_out=2_500_000_000_000,  # Minimum FIGHT expected
            raw_direction=1,  # Pool sends base
            pool_coin_after=100_000_000_000_000,  # FIGHT reserves
            pool_pc_after=50_000_000_000_000,  # WSOL reserves
            out_amount=2_806_430_576_943,  # Actual FIGHT received
        )

        entry = RayLogParser.parse_swap_log(log_bytes)
        assert entry is not None
        assert entry.direction == SwapDirection.QUOTE_TO_BASE  # User sold quote
        inp_token, out_token = RayLogParser.get_direction_tokens(entry.direction)
        assert inp_token == "quote"  # WSOL was input
        assert out_token == "base"  # FIGHT was output

    def test_user_sells_memecoin_for_wsol(self):
        """User sells FIGHT for WSOL - should be BASE_TO_QUOTE.

        Real example: 14,048,853,246.584176 FIGHT → 0.080972924 WSOL
        From pool perspective: pool sends QUOTE (WSOL) to user
        raw_direction = 2
        """
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            amount_in=14_048_853_246_584_176,  # FIGHT in raw units
            minimum_out=75_000_000,  # Minimum WSOL expected
            raw_direction=2,  # Pool sends quote
            pool_coin_after=100_000_000_000_000,
            pool_pc_after=50_000_000_000_000,
            out_amount=80_972_924,  # Actual WSOL received
        )

        entry = RayLogParser.parse_swap_log(log_bytes)
        assert entry is not None
        assert entry.direction == SwapDirection.BASE_TO_QUOTE  # User sold base
        inp_token, out_token = RayLogParser.get_direction_tokens(entry.direction)
        assert inp_token == "base"  # FIGHT was input
        assert out_token == "quote"  # WSOL was output

    def test_small_trade_decimal_handling(self):
        """Small trade to verify no precision issues.

        Real example: 0.014890782 WSOL → 2,606.468302984 PRIX
        """
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            amount_in=14_890_782,  # 0.014890782 WSOL
            minimum_out=2_500_000_000,  # Minimum PRIX
            raw_direction=1,
            out_amount=2_606_468_302_984,  # 2606.468302984 PRIX (9 decimals)
        )

        entry = RayLogParser.parse_swap_log(log_bytes)
        assert entry is not None
        inp, outp = RayLogParser.get_actual_amounts(entry)
        assert inp == 14_890_782
        assert outp == 2_606_468_302_984


# --- Test Post-Swap Reserves ---


class TestPostSwapReserves:
    """Tests for post-swap reserve extraction."""

    def test_reserves_extracted_correctly(self):
        """pool_coin_after and pool_pc_after should be extracted."""
        base_reserves = 500_000_000_000_000  # 500M tokens
        quote_reserves = 50_000_000_000_000  # 50K WSOL
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            raw_direction=1,
            pool_coin_after=base_reserves,
            pool_pc_after=quote_reserves,
        )

        entry = RayLogParser.parse_swap_log(log_bytes)
        assert entry is not None
        assert entry.pool_coin_after == base_reserves
        assert entry.pool_pc_after == quote_reserves

    def test_reserves_can_be_zero(self):
        """Zero reserves should be valid (though unusual)."""
        log_bytes = make_ray_log_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            raw_direction=1,
            pool_coin_after=0,
            pool_pc_after=0,
        )

        entry = RayLogParser.parse_swap_log(log_bytes)
        assert entry is not None
        assert entry.pool_coin_after == 0
        assert entry.pool_pc_after == 0
