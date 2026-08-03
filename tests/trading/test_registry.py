"""Tests for `helios.trading.registry.OpenPositionRegistry`.

The registry is a thin async facade over `TradingDataAccess` that:
- passes through position lifecycle operations
- performs light input normalization (e.g. `exit_bucket` / `target_multiple`)
- handles `QueryError` by returning safe defaults
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, Mock, create_autospec

import pytest

from helios.config import AppConfig
from helios.constants import USDC_MINT_ADDRESS
from helios.database.exceptions import QueryError
from helios.database.trading import TradingDataAccess
from helios.trading.registry import (
    OpenPositionRegistry,
    RouteSpecificExitMetadataError,
    parse_route_specific_exit_metadata,
)
from helios.trading.result_types import (
    PositionCreateFailed,
    PositionCreated,
    PositionExists,
)
from helios.utils.frontier_runtime_contract import (
    FrontierProductionThresholds,
    FrontierRuntimeContract,
)


def _make_trading_dal() -> TradingDataAccess:
    trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading.insert_open_position = AsyncMock()
    trading.update_position_enrichment = AsyncMock()
    trading.update_position_status = AsyncMock()
    trading.get_positions_by_status = AsyncMock()
    return trading


class TestRouteSpecificExitMetadata:
    def test_absent_fields_return_none(self) -> None:
        """Null route-specific fields preserve current runtime defaults."""

        assert parse_route_specific_exit_metadata({}) is None

    def test_valid_fields_convert_seconds_to_exact_hours(self) -> None:
        """Outbox seconds convert exactly into open_positions max_hold_hours."""

        metadata = parse_route_specific_exit_metadata(
            {
                "exit_policy_id": "model_a_exit_v1",
                "exit_policy_version": "1.0.0",
                "exit_target_multiple": "3.5",
                "exit_max_hold_seconds": 7200,
            }
        )

        assert metadata is not None
        assert metadata.exit_policy_id == "model_a_exit_v1"
        assert metadata.exit_policy_version == "1.0.0"
        assert metadata.target_multiple == Decimal("3.5")
        assert metadata.max_hold_hours == 2

    def test_non_hour_seconds_reject_before_position_creation(self) -> None:
        """Sub-hour or fractional-hour holds need schema/product signoff."""

        with pytest.raises(RouteSpecificExitMetadataError, match="whole hours"):
            parse_route_specific_exit_metadata(
                {
                    "exit_policy_id": "model_a_exit_v1",
                    "exit_max_hold_seconds": 5400,
                }
            )

    def test_policy_id_without_resolved_fields_rejects(self) -> None:
        """Malformed active route metadata cannot silently become defaults."""

        with pytest.raises(RouteSpecificExitMetadataError, match="unresolved"):
            parse_route_specific_exit_metadata({"exit_policy_id": "model_a_exit_v1"})


class TestConstructor:
    @pytest.mark.asyncio
    async def test_init_sets_dependencies(self, mock_app_config: AppConfig) -> None:
        """Stores the DAL/config dependencies and creates a class-named logger."""
        trading = _make_trading_dal()

        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)

        assert registry.trading is trading
        assert registry.config is mock_app_config
        assert registry.logger.name == "OpenPositionRegistry"


class TestCreatePosition:
    @pytest.mark.asyncio
    async def test_create_position_success_returns_id_and_passes_session(
        self, mock_app_config: AppConfig
    ) -> None:
        """Returns the DAL-created id and forwards session plus live exit defaults."""
        trading = _make_trading_dal()
        trading.insert_open_position.return_value = PositionCreated(position_id=42)
        mock_app_config.S1_TARGET_MULTIPLE = Decimal("2.75")
        mock_app_config.S1_MAX_HOLD_HOURS = 9
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)
        session: object = object()

        position_id = await registry.create_position(
            pool_address="pool_123",
            token_mint_address="token_456",
            tx_sig_entry="sig_789",
            entry_price_usd=Decimal("1.25"),
            entry_qty=Decimal("100"),
            settlement_mint=USDC_MINT_ADDRESS,
            session=session,
        )

        assert position_id == PositionCreated(position_id=42)
        trading.insert_open_position.assert_awaited_once_with(
            "pool_123",
            "token_456",
            "sig_789",
            Decimal("1.25"),
            Decimal("100"),
            settlement_mint=USDC_MINT_ADDRESS,
            target_multiple=Decimal("2.75"),
            max_hold_hours=9,
            session=session,
        )

    @pytest.mark.asyncio
    async def test_create_position_legacy_enrichment_omits_target_multiple(
        self, mock_app_config: AppConfig
    ) -> None:
        """Legacy mode should pass `None` for target_multiple but still set max-hold."""
        trading = _make_trading_dal()
        trading.insert_open_position.return_value = PositionCreated(position_id=7)
        mock_app_config.TRADING_USE_LEGACY_EXIT_ENRICHMENT = True
        mock_app_config.S1_TARGET_MULTIPLE = Decimal("3.50")
        mock_app_config.S1_MAX_HOLD_HOURS = 12
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)

        position_id = await registry.create_position(
            pool_address="pool_legacy",
            token_mint_address="token_legacy",
            tx_sig_entry="sig_legacy",
            entry_price_usd=Decimal("2.00"),
            entry_qty=Decimal("50"),
            settlement_mint=USDC_MINT_ADDRESS,
        )

        assert position_id == PositionCreated(position_id=7)
        trading.insert_open_position.assert_awaited_once_with(
            "pool_legacy",
            "token_legacy",
            "sig_legacy",
            Decimal("2.00"),
            Decimal("50"),
            settlement_mint=USDC_MINT_ADDRESS,
            target_multiple=None,
            max_hold_hours=12,
            session=None,
        )

    @pytest.mark.asyncio
    async def test_create_position_frozen_t2_uses_metadata_exit_defaults(
        self,
        mock_app_config: AppConfig,
        mocker,
    ) -> None:
        """Frozen T+2 positions must inherit 2x / 60m defaults from sidecar metadata."""
        trading = _make_trading_dal()
        trading.insert_open_position.return_value = PositionCreated(position_id=11)
        mock_app_config.FRONTIER_RUNTIME_FAMILY = "frozen_t2_binary"
        mock_app_config.FRONTIER_RUNTIME_METADATA_PATH = "/tmp/frozen_t2.json"
        mock_app_config.S1_TARGET_MULTIPLE = Decimal("9.99")
        mock_app_config.S1_MAX_HOLD_HOURS = 24
        contract = FrontierRuntimeContract(
            model_id="pumpswap_t2min_bin4x_v1.0.0",
            cutoff_minutes=2,
            feature_cols=("f1", "f2"),
            thresholds=FrontierProductionThresholds(
                entry_liq_min_usd=5000.0,
                decision_threshold_p=0.9,
                training_threshold_x=4.0,
                production_sell_threshold_x=2.0,
            ),
            production_max_hold_minutes=60,
        )
        mocker.patch(
            "helios.trading.registry.load_frontier_runtime_contract",
            return_value=contract,
        )

        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)

        result = await registry.create_position(
            pool_address="pool_t2",
            token_mint_address="token_t2",
            tx_sig_entry="sig_t2",
            entry_price_usd=Decimal("1.00"),
            entry_qty=Decimal("5"),
            settlement_mint=USDC_MINT_ADDRESS,
        )

        assert result == PositionCreated(position_id=11)
        trading.insert_open_position.assert_awaited_once_with(
            "pool_t2",
            "token_t2",
            "sig_t2",
            Decimal("1.00"),
            Decimal("5"),
            settlement_mint=USDC_MINT_ADDRESS,
            target_multiple=Decimal("2.0"),
            max_hold_hours=1,
            session=None,
        )

    @pytest.mark.asyncio
    async def test_create_position_decision_funnel_uses_explicit_existing_default_policy(
        self,
        mock_app_config: AppConfig,
        mocker,
    ) -> None:
        """Decision funnel defaults are explicit even when legacy enrichment is requested."""
        trading = _make_trading_dal()
        trading.insert_open_position.return_value = PositionCreated(position_id=12)
        mock_app_config.FRONTIER_RUNTIME_FAMILY = "decision_funnel_v1"
        mock_app_config.TRADING_USE_LEGACY_EXIT_ENRICHMENT = True
        mock_app_config.S1_TARGET_MULTIPLE = Decimal("3.25")
        mock_app_config.S1_MAX_HOLD_HOURS = 7
        load_contract = mocker.patch(
            "helios.trading.registry.load_frontier_runtime_contract"
        )

        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)

        result = await registry.create_position(
            pool_address="pool_funnel",
            token_mint_address="token_funnel",
            tx_sig_entry="sig_funnel",
            entry_price_usd=Decimal("1.00"),
            entry_qty=Decimal("5"),
            settlement_mint=USDC_MINT_ADDRESS,
        )

        assert result == PositionCreated(position_id=12)
        load_contract.assert_not_called()
        trading.insert_open_position.assert_awaited_once_with(
            "pool_funnel",
            "token_funnel",
            "sig_funnel",
            Decimal("1.00"),
            Decimal("5"),
            settlement_mint=USDC_MINT_ADDRESS,
            target_multiple=Decimal("3.25"),
            max_hold_hours=7,
            session=None,
        )

    @pytest.mark.asyncio
    async def test_create_position_route_exit_overrides_defaults(
        self, mock_app_config: AppConfig
    ) -> None:
        """Valid route-specific metadata overrides target and hold persistence."""

        trading = _make_trading_dal()
        trading.insert_open_position.return_value = PositionCreated(position_id=13)
        mock_app_config.FRONTIER_RUNTIME_FAMILY = "decision_funnel_v1"
        mock_app_config.S1_TARGET_MULTIPLE = Decimal("3.25")
        mock_app_config.S1_MAX_HOLD_HOURS = 7
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)

        result = await registry.create_position(
            pool_address="pool_funnel",
            token_mint_address="token_funnel",
            tx_sig_entry="sig_funnel",
            entry_price_usd=Decimal("1.00"),
            entry_qty=Decimal("5"),
            settlement_mint=USDC_MINT_ADDRESS,
            exit_policy_id="model_a_exit_v1",
            exit_policy_version="1.0.0",
            exit_target_multiple="3.5",
            exit_max_hold_seconds=7200,
        )

        assert result == PositionCreated(position_id=13)
        trading.insert_open_position.assert_awaited_once_with(
            "pool_funnel",
            "token_funnel",
            "sig_funnel",
            Decimal("1.00"),
            Decimal("5"),
            settlement_mint=USDC_MINT_ADDRESS,
            target_multiple=Decimal("3.5"),
            max_hold_hours=2,
            session=None,
        )

    @pytest.mark.asyncio
    async def test_create_position_invalid_route_exit_metadata_fails_closed(
        self, mock_app_config: AppConfig
    ) -> None:
        """Malformed route exit metadata does not create an open position."""

        trading = _make_trading_dal()
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)

        result = await registry.create_position(
            pool_address="pool_funnel",
            token_mint_address="token_funnel",
            tx_sig_entry="sig_funnel",
            entry_price_usd=Decimal("1.00"),
            entry_qty=Decimal("5"),
            settlement_mint=USDC_MINT_ADDRESS,
            exit_policy_id="model_a_exit_v1",
            exit_max_hold_seconds=5400,
        )

        assert result == PositionCreateFailed(
            code="invalid_exit_metadata",
            message="exit_max_hold_seconds must convert exactly to positive whole hours.",
        )
        trading.insert_open_position.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_create_position_success_survives_info_logger_failure(
        self, mock_app_config: AppConfig
    ) -> None:
        """Keeps the DAL call/result even if pre/post success logging fails."""
        trading = _make_trading_dal()
        trading.insert_open_position.return_value = PositionCreated(position_id=99)
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)
        registry.logger.info = Mock(side_effect=RuntimeError("logger down"))

        result = await registry.create_position(
            pool_address="pool_ok",
            token_mint_address="token_ok",
            tx_sig_entry="sig_ok",
            entry_price_usd=Decimal("1.5"),
            entry_qty=Decimal("2"),
            settlement_mint=USDC_MINT_ADDRESS,
        )

        assert result == PositionCreated(position_id=99)
        trading.insert_open_position.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_create_position_duplicate_returns_position_exists(
        self, mock_app_config: AppConfig
    ) -> None:
        """Returns `PositionExists` when the DAL indicates a duplicate/no insert."""
        trading = _make_trading_dal()
        trading.insert_open_position.return_value = PositionExists(
            code="duplicate_tx_sig",
            message="duplicate",
        )
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)

        position_id = await registry.create_position(
            pool_address="pool",
            token_mint_address="token",
            tx_sig_entry="dup_sig",
            entry_price_usd=Decimal("1"),
            entry_qty=Decimal("1"),
            settlement_mint=USDC_MINT_ADDRESS,
        )

        assert position_id == PositionExists(
            code="duplicate_tx_sig",
            message="duplicate",
        )

    @pytest.mark.asyncio
    async def test_create_position_duplicate_survives_warning_logger_failure(
        self, mock_app_config: AppConfig
    ) -> None:
        """Keeps the duplicate/no-insert result even if warning logging fails."""
        trading = _make_trading_dal()
        trading.insert_open_position.return_value = PositionExists(
            code="duplicate_tx_sig",
            message="duplicate",
        )
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)
        registry.logger.warning = Mock(side_effect=RuntimeError("logger down"))

        result = await registry.create_position(
            pool_address="pool_dup",
            token_mint_address="token_dup",
            tx_sig_entry="sig_dup",
            entry_price_usd=Decimal("1"),
            entry_qty=Decimal("1"),
            settlement_mint=USDC_MINT_ADDRESS,
        )

        assert result == PositionExists(code="duplicate_tx_sig", message="duplicate")

    @pytest.mark.asyncio
    async def test_create_position_db_error_returns_failed_result_and_logs(
        self, mock_app_config: AppConfig, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Preserves a typed failure result from the DAL and logs it."""
        trading = _make_trading_dal()
        trading.insert_open_position.return_value = PositionCreateFailed(
            code="db_error",
            message="boom",
        )
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)

        with caplog.at_level(logging.ERROR):
            position_id = await registry.create_position(
                pool_address="pool",
                token_mint_address="token",
                tx_sig_entry="sig",
                entry_price_usd=Decimal("1"),
                entry_qty=Decimal("1"),
                settlement_mint=USDC_MINT_ADDRESS,
            )

        assert position_id == PositionCreateFailed(code="db_error", message="boom")
        assert "Failed to create position" in caplog.text

    @pytest.mark.asyncio
    async def test_create_position_db_error_survives_error_logger_failure(
        self, mock_app_config: AppConfig
    ) -> None:
        """Keeps the typed failure result even if error logging fails."""
        trading = _make_trading_dal()
        trading.insert_open_position.return_value = PositionCreateFailed(
            code="db_error",
            message="boom",
        )
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)
        registry.logger.error = Mock(side_effect=RuntimeError("logger down"))

        result = await registry.create_position(
            pool_address="pool_err",
            token_mint_address="token_err",
            tx_sig_entry="sig_err",
            entry_price_usd=Decimal("1"),
            entry_qty=Decimal("1"),
            settlement_mint=USDC_MINT_ADDRESS,
        )

        assert result == PositionCreateFailed(code="db_error", message="boom")


class TestEnrichPosition:
    @pytest.mark.asyncio
    async def test_enrich_position_normalizes_exit_bucket_and_target_multiple(
        self, mock_app_config: AppConfig
    ) -> None:
        """Converts `exit_bucket` to `int` and `target_multiple` to `Decimal`."""
        trading = _make_trading_dal()
        trading.update_position_enrichment.return_value = True
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)

        result = await registry.enrich_position(
            position_id=123,
            enrichment={"exit_bucket": "3", "target_multiple": "2.5"},
        )

        assert result is True
        trading.update_position_enrichment.assert_awaited_once_with(
            123, 3, Decimal("2.5"), session=None
        )

    @pytest.mark.asyncio
    async def test_enrich_position_accepts_payout_bucket_alias(
        self, mock_app_config: AppConfig
    ) -> None:
        """Uses `payout_bucket` when `exit_bucket` is absent."""
        trading = _make_trading_dal()
        trading.update_position_enrichment.return_value = True
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)

        result = await registry.enrich_position(
            position_id=1,
            enrichment={"payout_bucket": 7, "target_multiple": Decimal("1.1")},
        )

        assert result is True
        trading.update_position_enrichment.assert_awaited_once_with(
            1, 7, Decimal("1.1"), session=None
        )

    @pytest.mark.asyncio
    async def test_enrich_position_invalid_exit_bucket_returns_false_and_skips_dal(
        self, mock_app_config: AppConfig
    ) -> None:
        """Rejects non-int-like `exit_bucket` values without touching the DAL."""
        trading = _make_trading_dal()
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)

        result = await registry.enrich_position(
            position_id=1, enrichment={"exit_bucket": "nope"}
        )

        assert result is False
        trading.update_position_enrichment.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_enrich_position_invalid_exit_bucket_survives_logger_failure(
        self, mock_app_config: AppConfig
    ) -> None:
        """Keeps the reject-and-return-false path even if logging breaks."""
        trading = _make_trading_dal()
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)
        registry.logger.error = Mock(side_effect=RuntimeError("logger down"))

        result = await registry.enrich_position(
            position_id=1, enrichment={"exit_bucket": "nope"}
        )

        assert result is False
        trading.update_position_enrichment.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_enrich_position_invalid_target_multiple_returns_false_and_skips_dal(
        self, mock_app_config: AppConfig
    ) -> None:
        """Rejects non-decimal-like `target_multiple` values without touching the DAL."""
        trading = _make_trading_dal()
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)

        result = await registry.enrich_position(
            position_id=1, enrichment={"target_multiple": object()}
        )

        assert result is False
        trading.update_position_enrichment.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_enrich_position_query_error_returns_false(
        self, mock_app_config: AppConfig
    ) -> None:
        """Swallows `QueryError` and returns `False`."""
        trading = _make_trading_dal()
        trading.update_position_enrichment.side_effect = QueryError("boom")
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)

        result = await registry.enrich_position(
            position_id=1, enrichment={"exit_bucket": 1}
        )

        assert result is False

    @pytest.mark.asyncio
    async def test_enrich_position_query_error_survives_logger_failure(
        self, mock_app_config: AppConfig
    ) -> None:
        """Keeps the safe False fallback even if error logging fails."""
        trading = _make_trading_dal()
        trading.update_position_enrichment.side_effect = QueryError("boom")
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)
        registry.logger.error = Mock(side_effect=RuntimeError("logger down"))

        result = await registry.enrich_position(
            position_id=1, enrichment={"exit_bucket": 1}
        )

        assert result is False

    @pytest.mark.asyncio
    async def test_enrich_position_passes_session_through(
        self, mock_app_config: AppConfig
    ) -> None:
        """Forwards `session` unchanged to the DAL."""
        trading = _make_trading_dal()
        trading.update_position_enrichment.return_value = True
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)
        session: object = object()

        result = await registry.enrich_position(
            position_id=1, enrichment={"exit_bucket": 1}, session=session
        )

        assert result is True
        trading.update_position_enrichment.assert_awaited_once_with(
            1, 1, None, session=session
        )


class TestMarkClosed:
    @pytest.mark.asyncio
    async def test_mark_closed_calls_dal_with_session_when_supported(
        self, mock_app_config: AppConfig
    ) -> None:
        """Calls `update_position_status(..., session=...)` when accepted."""
        trading = _make_trading_dal()
        trading.update_position_status.return_value = True
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)
        session: object = object()

        result = await registry.mark_closed(
            position_id=1, final_status="SOLD", session=session
        )

        assert result is True
        trading.update_position_status.assert_awaited_once_with(
            1, "SOLD", session=session
        )

    @pytest.mark.asyncio
    async def test_mark_closed_survives_info_logger_failure(
        self, mock_app_config: AppConfig
    ) -> None:
        """Keeps the close-state transition even if the entry log fails."""
        trading = _make_trading_dal()
        trading.update_position_status.return_value = True
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)
        registry.logger.info = Mock(side_effect=RuntimeError("logger down"))

        result = await registry.mark_closed(position_id=1, final_status="SOLD")

        assert result is True
        trading.update_position_status.assert_awaited_once_with(1, "SOLD", session=None)

    @pytest.mark.asyncio
    async def test_mark_closed_falls_back_when_session_kw_unsupported(
        self, mock_app_config: AppConfig
    ) -> None:
        """Retries without `session` if the DAL raises `TypeError` on that kwarg."""
        trading = _make_trading_dal()
        trading.update_position_status.side_effect = [
            TypeError("unexpected keyword argument 'session'"),
            True,
        ]
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)
        session: object = object()

        result = await registry.mark_closed(
            position_id=1, final_status="SOLD", session=session
        )

        assert result is True
        assert trading.update_position_status.await_count == 2
        trading.update_position_status.assert_any_await(1, "SOLD", session=session)
        trading.update_position_status.assert_any_await(1, "SOLD")

    @pytest.mark.asyncio
    async def test_mark_closed_query_error_returns_false(
        self, mock_app_config: AppConfig
    ) -> None:
        """Swallows `QueryError` and returns `False`."""
        trading = _make_trading_dal()
        trading.update_position_status.side_effect = QueryError("boom")
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)

        result = await registry.mark_closed(position_id=1, final_status="SOLD")

        assert result is False

    @pytest.mark.asyncio
    async def test_mark_closed_query_error_survives_logger_failure(
        self, mock_app_config: AppConfig
    ) -> None:
        """Keeps the safe False fallback even if the error log fails."""
        trading = _make_trading_dal()
        trading.update_position_status.side_effect = QueryError("boom")
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)
        registry.logger.error = Mock(side_effect=RuntimeError("logger down"))

        result = await registry.mark_closed(position_id=1, final_status="SOLD")

        assert result is False


class TestGetOpenPositions:
    @pytest.mark.asyncio
    async def test_get_open_positions_default_limit(
        self, mock_app_config: AppConfig
    ) -> None:
        """Uses status `['OPEN']` and default limit 100."""
        trading = _make_trading_dal()
        expected: list[dict[str, Any]] = [{"id": 1}, {"id": 2}]
        trading.get_positions_by_status.return_value = expected
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)

        positions = await registry.get_open_positions()

        assert positions == expected
        trading.get_positions_by_status.assert_awaited_once_with(["OPEN"], 100)

    @pytest.mark.asyncio
    async def test_get_open_positions_survives_debug_logger_failure(
        self, mock_app_config: AppConfig
    ) -> None:
        """Still fetches positions even if the debug log fails."""
        trading = _make_trading_dal()
        trading.get_positions_by_status.return_value = [{"id": 7}]
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)
        registry.logger.debug = Mock(side_effect=RuntimeError("logger down"))

        positions = await registry.get_open_positions()

        assert positions == [{"id": 7}]
        trading.get_positions_by_status.assert_awaited_once_with(["OPEN"], 100)

    @pytest.mark.asyncio
    async def test_get_open_positions_custom_limit(
        self, mock_app_config: AppConfig
    ) -> None:
        """Passes through a custom limit to the DAL."""
        trading = _make_trading_dal()
        trading.get_positions_by_status.return_value = []
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)

        await registry.get_open_positions(limit=10)

        trading.get_positions_by_status.assert_awaited_once_with(["OPEN"], 10)

    @pytest.mark.asyncio
    async def test_get_open_positions_query_error_returns_empty_list(
        self, mock_app_config: AppConfig
    ) -> None:
        """Swallows `QueryError` and returns an empty list."""
        trading = _make_trading_dal()
        trading.get_positions_by_status.side_effect = QueryError("boom")
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)

        positions = await registry.get_open_positions()

        assert positions == []

    @pytest.mark.asyncio
    async def test_get_open_positions_query_error_survives_logger_failure(
        self, mock_app_config: AppConfig
    ) -> None:
        """Keeps the safe empty-list fallback even if error logging fails."""
        trading = _make_trading_dal()
        trading.get_positions_by_status.side_effect = QueryError("boom")
        registry = OpenPositionRegistry(trading=trading, config=mock_app_config)
        registry.logger.error = Mock(side_effect=RuntimeError("logger down"))

        positions = await registry.get_open_positions()

        assert positions == []
