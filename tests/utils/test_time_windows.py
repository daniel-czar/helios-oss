# tests/utils/test_time_windows.py
"""
Comprehensive test suite for time_windows utilities.

Tests 15-second window alignment, boundary calculations, and event sorting
for the RPC pipeline's time-based operations.
"""
from datetime import datetime, timedelta, timezone

from helios.utils.time_windows import (
    _ensure_aware,
    window_15s_anchor,
    seconds_until_next_boundary,
    next_boundary,
    sort_key_event,
)


# ====================== _ensure_aware TESTS ======================


class TestEnsureAware:
    """Test _ensure_aware timezone handling."""

    def test_naive_datetime_becomes_utc(self):
        """Naive datetime should be treated as UTC."""
        naive = datetime(2024, 1, 1, 12, 0, 0)
        result = _ensure_aware(naive)

        assert result.tzinfo is not None
        assert result.tzinfo == timezone.utc
        assert result.hour == 12

    def test_already_aware_utc_unchanged(self):
        """UTC-aware datetime should be unchanged."""
        aware = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        result = _ensure_aware(aware)

        assert result == aware
        assert result.tzinfo == timezone.utc

    def test_non_utc_timezone_preserved(self):
        """Non-UTC timezone should be preserved."""
        tz_plus_5 = timezone(timedelta(hours=5))
        aware = datetime(2024, 1, 1, 12, 0, 0, tzinfo=tz_plus_5)
        result = _ensure_aware(aware)

        assert result == aware
        assert result.tzinfo == tz_plus_5


# ====================== window_15s_anchor TESTS ======================


class TestWindow15sAnchor:
    """Test 15-second window alignment."""

    def test_align_exactly_at_0_seconds(self):
        """Timestamp at :00 should stay at :00."""
        dt = datetime(2024, 1, 1, 12, 30, 0, tzinfo=timezone.utc)
        result = window_15s_anchor(dt)

        assert result.second == 0
        assert result.microsecond == 0

    def test_align_exactly_at_15_seconds(self):
        """Timestamp at :15 should stay at :15."""
        dt = datetime(2024, 1, 1, 12, 30, 15, tzinfo=timezone.utc)
        result = window_15s_anchor(dt)

        assert result.second == 15
        assert result.microsecond == 0

    def test_align_exactly_at_30_seconds(self):
        """Timestamp at :30 should stay at :30."""
        dt = datetime(2024, 1, 1, 12, 30, 30, tzinfo=timezone.utc)
        result = window_15s_anchor(dt)

        assert result.second == 30
        assert result.microsecond == 0

    def test_align_exactly_at_45_seconds(self):
        """Timestamp at :45 should stay at :45."""
        dt = datetime(2024, 1, 1, 12, 30, 45, tzinfo=timezone.utc)
        result = window_15s_anchor(dt)

        assert result.second == 45
        assert result.microsecond == 0

    def test_align_between_0_and_15(self):
        """Timestamp at :07 should align to :00."""
        dt = datetime(2024, 1, 1, 12, 30, 7, tzinfo=timezone.utc)
        result = window_15s_anchor(dt)

        assert result.second == 0

    def test_align_between_15_and_30(self):
        """Timestamp at :22 should align to :15."""
        dt = datetime(2024, 1, 1, 12, 30, 22, tzinfo=timezone.utc)
        result = window_15s_anchor(dt)

        assert result.second == 15

    def test_align_between_30_and_45(self):
        """Timestamp at :37 should align to :30."""
        dt = datetime(2024, 1, 1, 12, 30, 37, tzinfo=timezone.utc)
        result = window_15s_anchor(dt)

        assert result.second == 30

    def test_align_between_45_and_60(self):
        """Timestamp at :52 should align to :45."""
        dt = datetime(2024, 1, 1, 12, 30, 52, tzinfo=timezone.utc)
        result = window_15s_anchor(dt)

        assert result.second == 45

    def test_align_at_14_seconds(self):
        """Timestamp at :14 should align to :00."""
        dt = datetime(2024, 1, 1, 12, 30, 14, tzinfo=timezone.utc)
        result = window_15s_anchor(dt)

        assert result.second == 0

    def test_align_at_59_seconds(self):
        """Timestamp at :59 should align to :45."""
        dt = datetime(2024, 1, 1, 12, 30, 59, tzinfo=timezone.utc)
        result = window_15s_anchor(dt)

        assert result.second == 45

    def test_clears_microseconds(self):
        """Should clear microseconds."""
        dt = datetime(2024, 1, 1, 12, 30, 15, 999999, tzinfo=timezone.utc)
        result = window_15s_anchor(dt)

        assert result.microsecond == 0
        assert result.second == 15

    def test_handles_naive_datetime(self):
        """Should handle naive datetime by treating as UTC."""
        naive = datetime(2024, 1, 1, 12, 30, 7)
        result = window_15s_anchor(naive)

        assert result.second == 0
        assert result.tzinfo == timezone.utc

    def test_preserves_hour_and_minute(self):
        """Should preserve hour and minute."""
        dt = datetime(2024, 1, 1, 23, 59, 52, tzinfo=timezone.utc)
        result = window_15s_anchor(dt)

        assert result.hour == 23
        assert result.minute == 59
        assert result.second == 45


# ====================== seconds_until_next_boundary TESTS ======================


class TestSecondsUntilNextBoundary:
    """Test seconds_until_next_boundary calculations."""

    def test_exactly_at_boundary(self):
        """At exactly :00, next boundary is :15 (15 seconds away)."""
        dt = datetime(2024, 1, 1, 12, 30, 0, tzinfo=timezone.utc)
        result = seconds_until_next_boundary(dt)

        assert result == 15.0

    def test_one_second_after_boundary(self):
        """At :01, next boundary is :15 (14 seconds away)."""
        dt = datetime(2024, 1, 1, 12, 30, 1, tzinfo=timezone.utc)
        result = seconds_until_next_boundary(dt)

        assert result == 14.0

    def test_one_second_before_boundary(self):
        """At :14, next boundary is :15 (1 second away)."""
        dt = datetime(2024, 1, 1, 12, 30, 14, tzinfo=timezone.utc)
        result = seconds_until_next_boundary(dt)

        assert result == 1.0

    def test_at_44_seconds(self):
        """At :44, next boundary is :45 (1 second away)."""
        dt = datetime(2024, 1, 1, 12, 30, 44, tzinfo=timezone.utc)
        result = seconds_until_next_boundary(dt)

        assert result == 1.0

    def test_at_45_seconds(self):
        """At :45, next boundary is :00 of next minute (15 seconds away)."""
        dt = datetime(2024, 1, 1, 12, 30, 45, tzinfo=timezone.utc)
        result = seconds_until_next_boundary(dt)

        assert result == 15.0

    def test_at_59_seconds(self):
        """At :59, next boundary is :00 of next minute (1 second away)."""
        dt = datetime(2024, 1, 1, 12, 30, 59, tzinfo=timezone.utc)
        result = seconds_until_next_boundary(dt)

        assert result == 1.0

    def test_with_microseconds(self):
        """Should account for microseconds in calculation."""
        dt = datetime(2024, 1, 1, 12, 30, 0, 500000, tzinfo=timezone.utc)  # 0.5 seconds
        result = seconds_until_next_boundary(dt)

        assert 14.0 < result < 15.0  # Should be ~14.5 seconds

    def test_custom_interval_30_seconds(self):
        """Should work with 30-second interval."""
        dt = datetime(2024, 1, 1, 12, 30, 10, tzinfo=timezone.utc)
        result = seconds_until_next_boundary(dt, interval=30)

        assert result == 20.0

    def test_custom_interval_60_seconds(self):
        """Should work with 60-second (1 minute) interval."""
        dt = datetime(2024, 1, 1, 12, 30, 45, tzinfo=timezone.utc)
        result = seconds_until_next_boundary(dt, interval=60)

        assert result == 15.0

    def test_invalid_interval_defaults_to_1(self):
        """Invalid interval should default to 1."""
        dt = datetime(2024, 1, 1, 12, 30, 0, tzinfo=timezone.utc)
        result = seconds_until_next_boundary(dt, interval=0)

        # With interval=1, should be 1 second to next boundary
        assert result == 1.0

    def test_never_returns_negative(self):
        """Should never return negative values."""
        dt = datetime(2024, 1, 1, 12, 30, 0, tzinfo=timezone.utc)
        result = seconds_until_next_boundary(dt)

        assert result >= 0.0

    def test_handles_naive_datetime(self):
        """Should handle naive datetime."""
        naive = datetime(2024, 1, 1, 12, 30, 0)
        result = seconds_until_next_boundary(naive)

        assert result == 15.0


# ====================== next_boundary TESTS ======================


class TestNextBoundary:
    """Test next_boundary datetime calculation."""

    def test_returns_next_15s_boundary(self):
        """Should return datetime at next 15s boundary."""
        dt = datetime(2024, 1, 1, 12, 30, 7, tzinfo=timezone.utc)
        result = next_boundary(dt)

        assert result.second == 15
        assert result.minute == 30
        assert result.hour == 12

    def test_at_boundary_returns_next(self):
        """At exactly :00, should return :15."""
        dt = datetime(2024, 1, 1, 12, 30, 0, tzinfo=timezone.utc)
        result = next_boundary(dt)

        assert result.second == 15
        assert result.minute == 30

    def test_at_45_returns_next_minute(self):
        """At :45, should return :00 of next minute."""
        dt = datetime(2024, 1, 1, 12, 30, 45, tzinfo=timezone.utc)
        result = next_boundary(dt)

        assert result.second == 0
        assert result.minute == 31
        assert result.hour == 12

    def test_at_59_59_returns_next_minute(self):
        """At :59, should return :00 of next minute."""
        dt = datetime(2024, 1, 1, 12, 59, 59, tzinfo=timezone.utc)
        result = next_boundary(dt)

        assert result.second == 0
        assert result.minute == 0
        assert result.hour == 13

    def test_custom_interval_30(self):
        """Should work with 30-second interval."""
        dt = datetime(2024, 1, 1, 12, 30, 15, tzinfo=timezone.utc)
        result = next_boundary(dt, interval=30)

        assert result.second == 30
        assert result.minute == 30

    def test_midnight_crossing(self):
        """Should handle crossing midnight correctly."""
        dt = datetime(2024, 1, 1, 23, 59, 50, tzinfo=timezone.utc)
        result = next_boundary(dt)

        assert result.second == 0
        assert result.minute == 0
        assert result.hour == 0
        assert result.day == 2

    def test_result_is_strictly_after_input(self):
        """Result should always be strictly after input."""
        dt = datetime(2024, 1, 1, 12, 30, 0, tzinfo=timezone.utc)
        result = next_boundary(dt)

        assert result > dt

    def test_handles_naive_datetime(self):
        """Should handle naive datetime."""
        naive = datetime(2024, 1, 1, 12, 30, 7)
        result = next_boundary(naive)

        assert result.second == 15
        assert result.tzinfo == timezone.utc


# ====================== sort_key_event TESTS ======================


class TestSortKeyEvent:
    """Test sort_key_event for deterministic ordering."""

    def test_returns_three_element_tuple(self):
        """Should return a 3-element tuple."""
        dt = datetime(2024, 1, 1, 12, 30, 15, tzinfo=timezone.utc)
        result = sort_key_event(dt, 100, 5)

        assert isinstance(result, tuple)
        assert len(result) == 3

    def test_all_integers_in_tuple(self):
        """All elements should be integers."""
        dt = datetime(2024, 1, 1, 12, 30, 15, tzinfo=timezone.utc)
        result = sort_key_event(dt, 100, 5)

        assert all(isinstance(x, int) for x in result)

    def test_none_values_become_zero(self):
        """None values should become 0."""
        result = sort_key_event(None, None, None)

        assert result == (0, 0, 0)

    def test_timestamp_anchored_to_15s(self):
        """Timestamp should be anchored to 15s boundary."""
        dt1 = datetime(2024, 1, 1, 12, 30, 7, tzinfo=timezone.utc)
        dt2 = datetime(2024, 1, 1, 12, 30, 14, tzinfo=timezone.utc)

        result1 = sort_key_event(dt1, 100, 1)
        result2 = sort_key_event(dt2, 100, 1)

        # Both should anchor to :00, so first element should be same
        assert result1[0] == result2[0]

    def test_different_windows_sort_correctly(self):
        """Events in different 15s windows should sort by window."""
        dt1 = datetime(2024, 1, 1, 12, 30, 0, tzinfo=timezone.utc)
        dt2 = datetime(2024, 1, 1, 12, 30, 20, tzinfo=timezone.utc)

        result1 = sort_key_event(dt1, 100, 1)
        result2 = sort_key_event(dt2, 100, 1)

        # dt2 is in :15 window, which comes after :00 window
        assert result1 < result2

    def test_same_window_sorts_by_slot(self):
        """Events in same window should sort by slot."""
        dt = datetime(2024, 1, 1, 12, 30, 5, tzinfo=timezone.utc)

        result1 = sort_key_event(dt, 100, 1)
        result2 = sort_key_event(dt, 200, 1)

        assert result1 < result2

    def test_same_slot_sorts_by_sig_index(self):
        """Events with same slot should sort by sig_index."""
        dt = datetime(2024, 1, 1, 12, 30, 5, tzinfo=timezone.utc)

        result1 = sort_key_event(dt, 100, 1)
        result2 = sort_key_event(dt, 100, 2)

        assert result1 < result2

    def test_handles_invalid_slot_types(self):
        """Should handle non-int slot values gracefully."""
        dt = datetime(2024, 1, 1, 12, 30, 5, tzinfo=timezone.utc)

        result = sort_key_event(dt, "not_an_int", 1)  # type: ignore

        assert result[1] == 0  # Invalid slot becomes 0

    def test_handles_invalid_sig_index_types(self):
        """Should handle non-int sig_index values gracefully."""
        dt = datetime(2024, 1, 1, 12, 30, 5, tzinfo=timezone.utc)

        result = sort_key_event(dt, 100, "not_an_int")  # type: ignore

        assert result[2] == 0  # Invalid sig_index becomes 0

    def test_sorting_list_of_events(self):
        """Should enable correct sorting of event list."""
        events = [
            (
                datetime(2024, 1, 1, 12, 30, 20, tzinfo=timezone.utc),
                100,
                1,
            ),  # Window :15
            (
                datetime(2024, 1, 1, 12, 30, 5, tzinfo=timezone.utc),
                100,
                1,
            ),  # Window :00
            (
                datetime(2024, 1, 1, 12, 30, 5, tzinfo=timezone.utc),
                100,
                2,
            ),  # Window :00, higher sig
            (
                datetime(2024, 1, 1, 12, 30, 5, tzinfo=timezone.utc),
                50,
                1,
            ),  # Window :00, lower slot
        ]

        sorted_events = sorted(events, key=lambda e: sort_key_event(e[0], e[1], e[2]))

        # Expected order: :00 window events by slot then sig, then :15 window
        assert sorted_events[0][1] == 50  # Lowest slot in :00 window
        assert sorted_events[1][1] == 100  # Higher slot, sig_index=1
        assert sorted_events[2][2] == 2  # Same slot, higher sig_index
        assert sorted_events[3][0].second == 20  # :15 window event

    def test_timestamp_epoch_conversion(self):
        """Should convert anchored timestamp to epoch seconds."""
        dt = datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        result = sort_key_event(dt, 0, 0)

        # 2024-01-01 00:00:00 UTC epoch
        expected_epoch = int(dt.timestamp())
        assert result[0] == expected_epoch


# ====================== INTEGRATION TESTS ======================


class TestIntegration:
    """Integration tests combining multiple utilities."""

    def test_anchor_and_next_boundary_relationship(self):
        """next_boundary should be anchor + 15 seconds."""
        dt = datetime(2024, 1, 1, 12, 30, 7, tzinfo=timezone.utc)

        anchor = window_15s_anchor(dt)
        next_b = next_boundary(dt)

        # Next boundary from a non-boundary time should be anchor + 15s
        assert next_b == anchor + timedelta(seconds=15)

    def test_seconds_until_and_next_boundary_consistency(self):
        """seconds_until + current should equal next_boundary."""
        dt = datetime(2024, 1, 1, 12, 30, 7, 500000, tzinfo=timezone.utc)

        seconds = seconds_until_next_boundary(dt)
        next_b = next_boundary(dt)

        # dt + seconds should equal next_b
        computed = dt + timedelta(seconds=seconds)
        assert abs((computed - next_b).total_seconds()) < 0.001

    def test_continuous_15s_windows(self):
        """Test generating continuous 15s windows."""
        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

        windows = []
        current = start
        for _ in range(8):  # Generate 8 windows (2 minutes)
            window_start = window_15s_anchor(current)
            windows.append(window_start)
            current = next_boundary(current)

        # Should have 8 consecutive 15s windows
        assert len(windows) == 8
        for i in range(len(windows) - 1):
            assert (windows[i + 1] - windows[i]).total_seconds() == 15

    def test_sort_key_uses_anchored_time(self):
        """Verify sort_key_event uses anchored (not raw) time."""
        # Two timestamps in same 15s window should have same time component
        dt1 = datetime(2024, 1, 1, 12, 30, 1, tzinfo=timezone.utc)
        dt2 = datetime(2024, 1, 1, 12, 30, 14, tzinfo=timezone.utc)

        key1 = sort_key_event(dt1, 100, 1)
        key2 = sort_key_event(dt2, 100, 1)

        # Time component should be identical (both anchor to :00)
        assert key1[0] == key2[0]
