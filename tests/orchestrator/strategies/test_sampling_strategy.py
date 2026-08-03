"""Unit tests for `SamplingStrategy.should_snapshot`."""

from __future__ import annotations

from typing import Any

import pytest

from helios.orchestrator.strategies.sampling_strategy import SamplingStrategy


class _BrokenConfig:
    def __getattr__(
        self, name: str
    ) -> Any:  # pragma: no cover - used for failure-path only
        raise RuntimeError("config attribute access failed")


class TestSamplingStrategyShouldSnapshot:
    """Behavioral tests for status- and cycle-based snapshot selection."""

    def test_should_snapshot_master_flag_disabled_returns_true_for_any_status(
        self, mock_app_config: Any
    ) -> None:
        """Disabling per-status sampling forces snapshots on every cycle."""
        mock_app_config.ENABLE_PER_STATUS_SAMPLING = False

        assert (
            SamplingStrategy.should_snapshot(
                "INACTIVE", 123, is_reference=False, config=mock_app_config
            )
            is True
        )
        assert (
            SamplingStrategy.should_snapshot(
                "EARLY_COOLDOWN", 123, is_reference=False, config=mock_app_config
            )
            is True
        )
        assert (
            SamplingStrategy.should_snapshot(
                "LATE_COOLDOWN", 123, is_reference=True, config=mock_app_config
            )
            is True
        )

    def test_should_snapshot_master_flag_attribute_error_defaults_to_true(self) -> None:
        """Config attribute access failures default to safe behavior (snapshot)."""
        assert (
            SamplingStrategy.should_snapshot(
                "INACTIVE", 1, is_reference=False, config=_BrokenConfig()
            )
            is True
        )

    def test_should_snapshot_inactive_is_never_selected_even_if_reference(
        self, mock_app_config: Any
    ) -> None:
        """INACTIVE pools are excluded (even if reference) when sampling is enabled."""
        mock_app_config.ENABLE_PER_STATUS_SAMPLING = True

        assert (
            SamplingStrategy.should_snapshot(
                "INACTIVE", 0, is_reference=True, config=mock_app_config
            )
            is False
        )

    def test_should_snapshot_active_always_selected(self, mock_app_config: Any) -> None:
        """ACTIVE pools are always selected."""
        mock_app_config.ENABLE_PER_STATUS_SAMPLING = True
        assert (
            SamplingStrategy.should_snapshot(
                "ACTIVE", 999, is_reference=False, config=mock_app_config
            )
            is True
        )

    def test_should_snapshot_reference_selected_for_non_inactive(
        self, mock_app_config: Any
    ) -> None:
        """Reference pools are always selected unless explicitly INACTIVE."""
        mock_app_config.ENABLE_PER_STATUS_SAMPLING = True
        assert (
            SamplingStrategy.should_snapshot(
                "EARLY_COOLDOWN", 2, is_reference=True, config=mock_app_config
            )
            is True
        )

    @pytest.mark.parametrize(
        ("cycle_index", "expected"),
        [(0, True), (1, False), (2, False), (3, True), (4, False), (5, False)],
    )
    def test_should_snapshot_early_cooldown_respects_config_modulo(
        self, mock_app_config: Any, cycle_index: int, expected: bool
    ) -> None:
        """EARLY_COOLDOWN sampling uses `SAMPLE_EARLY_EVERY_N` modulo logic."""
        mock_app_config.ENABLE_PER_STATUS_SAMPLING = True
        mock_app_config.SAMPLE_EARLY_EVERY_N = 3
        assert (
            SamplingStrategy.should_snapshot(
                "EARLY_COOLDOWN",
                cycle_index,
                is_reference=False,
                config=mock_app_config,
            )
            is expected
        )

    def test_should_snapshot_early_cooldown_invalid_n_falls_back_to_1(
        self, mock_app_config: Any
    ) -> None:
        """Non-positive `SAMPLE_EARLY_EVERY_N` means sample every cycle."""
        mock_app_config.ENABLE_PER_STATUS_SAMPLING = True
        mock_app_config.SAMPLE_EARLY_EVERY_N = 0

        assert (
            SamplingStrategy.should_snapshot(
                "EARLY_COOLDOWN", 1, is_reference=False, config=mock_app_config
            )
            is True
        )
        assert (
            SamplingStrategy.should_snapshot(
                "EARLY_COOLDOWN", 2, is_reference=False, config=mock_app_config
            )
            is True
        )

    def test_should_snapshot_early_cooldown_bad_n_uses_default_4(
        self, mock_app_config: Any
    ) -> None:
        """Non-int SAMPLE_EARLY_EVERY_N falls back to default (4)."""
        mock_app_config.ENABLE_PER_STATUS_SAMPLING = True
        mock_app_config.SAMPLE_EARLY_EVERY_N = "nope"

        assert (
            SamplingStrategy.should_snapshot(
                "EARLY_COOLDOWN", 0, is_reference=False, config=mock_app_config
            )
            is True
        )
        assert (
            SamplingStrategy.should_snapshot(
                "EARLY_COOLDOWN", 1, is_reference=False, config=mock_app_config
            )
            is False
        )

    @pytest.mark.parametrize(
        ("cycle_index", "expected"),
        [(0, True), (1, False), (19, False), (20, True), (40, True)],
    )
    def test_should_snapshot_late_cooldown_respects_config_modulo(
        self, mock_app_config: Any, cycle_index: int, expected: bool
    ) -> None:
        """LATE_COOLDOWN sampling uses `SAMPLE_LATE_EVERY_M` modulo logic."""
        mock_app_config.ENABLE_PER_STATUS_SAMPLING = True
        mock_app_config.SAMPLE_LATE_EVERY_M = 20
        assert (
            SamplingStrategy.should_snapshot(
                "LATE_COOLDOWN", cycle_index, is_reference=False, config=mock_app_config
            )
            is expected
        )

    def test_should_snapshot_late_cooldown_bad_m_uses_default_20(
        self, mock_app_config: Any
    ) -> None:
        """Non-int SAMPLE_LATE_EVERY_M falls back to default (20)."""
        mock_app_config.ENABLE_PER_STATUS_SAMPLING = True
        mock_app_config.SAMPLE_LATE_EVERY_M = object()

        assert (
            SamplingStrategy.should_snapshot(
                "LATE_COOLDOWN", 0, is_reference=False, config=mock_app_config
            )
            is True
        )
        assert (
            SamplingStrategy.should_snapshot(
                "LATE_COOLDOWN", 1, is_reference=False, config=mock_app_config
            )
            is False
        )

    def test_should_snapshot_late_cooldown_non_positive_m_falls_back_to_1(
        self, mock_app_config: Any
    ) -> None:
        """Non-positive SAMPLE_LATE_EVERY_M means sample every cycle."""
        mock_app_config.ENABLE_PER_STATUS_SAMPLING = True
        mock_app_config.SAMPLE_LATE_EVERY_M = 0

        assert (
            SamplingStrategy.should_snapshot(
                "LATE_COOLDOWN", 1, is_reference=False, config=mock_app_config
            )
            is True
        )

    def test_should_snapshot_unknown_status_defaults_to_true(
        self, mock_app_config: Any
    ) -> None:
        """Unknown/empty statuses default to snapshot (safe behavior)."""
        mock_app_config.ENABLE_PER_STATUS_SAMPLING = True
        assert (
            SamplingStrategy.should_snapshot(
                "SOMETHING_NEW", 0, is_reference=False, config=mock_app_config
            )
            is True
        )
        assert (
            SamplingStrategy.should_snapshot(
                "", 0, is_reference=False, config=mock_app_config
            )
            is True
        )
        assert (
            SamplingStrategy.should_snapshot(
                None, 0, is_reference=False, config=mock_app_config
            )
            is True
        )
