"""Additional unit tests for `EnhancedPoolDiscoveryCollector` uncovered branches."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest

import helios.collectors.pool_discovery_enhanced as enhanced_module
from helios.constants import USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS
from helios.collectors.pool_discovery_enhanced import EnhancedPoolDiscoveryCollector
from helios.collectors.token_age_verifier import TokenAge, TokenAgeVerifier
from helios.database.pipeline import PipelineDataAccess
from helios.providers.rpc_client import RpcClient
from helios.providers.slot_tracker import SlotTracker
from helios.providers.ws_client import WsClient
from helios.schemas.pool_discovery import DiscoveredPoolEnhanced, PoolValidationStatus


@pytest.fixture
def deps():
    ws = create_autospec(WsClient, instance=True, spec_set=True)
    rpc = create_autospec(RpcClient, instance=True, spec_set=True)
    slots = create_autospec(SlotTracker, instance=True, spec_set=True)
    pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
    pipeline.store_discovered_pools.side_effect = lambda pools: len(pools)
    config = SimpleNamespace(
        POOL_DISCOVERY_BATCH_SIZE=2,
        POOL_DISCOVERY_AUTO_INSERT=False,
        TOKEN_AGE_GATING_ENABLED=True,
        TOKEN_AGE_USE_RESOLVED_RISK_MINT=False,
        QUOTE_TOKEN_ADDRESSES=(USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS),
        PRUNE_INTERVAL=0.01,
    )
    return ws, rpc, slots, pipeline, config


def _pool(
    *, pool_id: str = "pool1", now: datetime | None = None
) -> DiscoveredPoolEnhanced:
    ts = now or datetime.now(timezone.utc)
    return DiscoveredPoolEnhanced(
        pool_id=pool_id,
        program_id="prog",
        init_tx="sig",
        open_slot=1,
        open_time=ts,
        discovered_at=ts,
        base_mint="base",
        quote_mint="quote",
        base_vault="base_v",
        quote_vault="quote_v",
        lp_mint="lp",
        init_base_amount=0,
        init_quote_amount=0,
        init_base_ui=Decimal(0),
        init_quote_ui=Decimal(0),
        market_id="mkt",
        creator_wallet="creator",
        creation_fee=Decimal(0),
        validation_status=PoolValidationStatus.PENDING,
    )


class TestEnhancedDiscoveryInit:
    def test_init_skips_blank_program_ids_and_unknown_amms(self, deps) -> None:
        """Blank program IDs and unknown AMM keys are ignored."""
        ws, rpc, slots, pipeline, config = deps
        collector = EnhancedPoolDiscoveryCollector(
            ws,
            rpc,
            slots,
            pipeline,
            config,
            amm_programs={
                "": "raydium_v4",
                "   ": "raydium_v4",
                "prog_unknown": "not_supported",
                "prog_cpmm": "raydium_cpmm",
            },
        )

        assert "prog_cpmm" in collector._handlers  # type: ignore[attr-defined]
        assert "prog_unknown" not in collector._handlers  # type: ignore[attr-defined]

    def test_init_registers_all_supported_amm_types(self, deps) -> None:
        """Registers handlers and log indicators for each supported AMM type."""
        ws, rpc, slots, pipeline, config = deps
        collector = EnhancedPoolDiscoveryCollector(
            ws,
            rpc,
            slots,
            pipeline,
            config,
            amm_programs={
                "prog_v4": "raydium_v4",
                "prog_clmm": "raydium_clmm",
                "prog_cpmm": "raydium_cpmm",
                "prog_pump": "pumpswap",
                "prog_met": "meteora_damm_v2",
            },
        )

        handlers = collector._handlers  # type: ignore[attr-defined]
        assert (
            handlers["prog_v4"]["log_indicator"]
            == "initialize2: InitializeInstruction2"
        )
        assert handlers["prog_clmm"]["log_indicator"] == "Instruction: CreatePool"
        assert handlers["prog_cpmm"]["log_indicator"] == "liquidity:"
        assert handlers["prog_pump"]["log_indicator"] == "Instruction: CreatePool"
        assert handlers["prog_met"]["log_indicator"] == "InitializePool"

    def test_init_raises_when_no_handlers_remain(self, deps) -> None:
        """Requires at least one enabled/recognized AMM program."""
        ws, rpc, slots, pipeline, config = deps
        with pytest.raises(ValueError, match="at least one enabled AMM program"):
            EnhancedPoolDiscoveryCollector(
                ws,
                rpc,
                slots,
                pipeline,
                config,
                amm_programs={"": "raydium_v4", "prog": "unknown"},
            )

    def test_init_swallows_token_age_verifier_and_gauge_failures(
        self, deps, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """TokenAgeVerifier and metrics gauge failures are non-fatal."""
        ws, rpc, slots, pipeline, config = deps

        monkeypatch.setattr(
            enhanced_module,
            "TokenAgeVerifier",
            MagicMock(side_effect=RuntimeError("nope")),
        )
        monkeypatch.setattr(
            enhanced_module.token_age_gating_enabled,
            "set",
            MagicMock(side_effect=RuntimeError("nope")),
        )

        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )

        assert collector._age is None  # type: ignore[attr-defined]

    def test_parser_property_setter_updates_default_handler(self, deps) -> None:
        """Setting `collector.parser` updates the default handler's parser."""
        ws, rpc, slots, pipeline, config = deps
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )
        new_parser = MagicMock()
        collector.parser = new_parser
        assert collector.parser is new_parser


class TestEnhancedDiscoveryLifecycle:
    @pytest.mark.asyncio
    async def test_start_is_idempotent(self, deps) -> None:
        """Calling start twice returns early and does not resubscribe."""
        ws, rpc, slots, pipeline, config = deps
        ws.subscribe_logs = AsyncMock(return_value=123)  # type: ignore[assignment]

        created = []

        def fake_create_task(coro):  # noqa: ANN001
            created.append(coro)
            coro.close()
            return MagicMock(cancel=MagicMock())

        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )
        with patch("asyncio.create_task", side_effect=fake_create_task):
            await collector.start()
            await collector.start()

        ws.subscribe_logs.assert_awaited_once()
        assert len(created) == 2

    @pytest.mark.asyncio
    async def test_stop_swallows_unsubscribe_errors(self, deps) -> None:
        """unsubscribe failures do not raise during stop()."""
        ws, rpc, slots, pipeline, config = deps
        ws.unsubscribe = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[assignment]
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )
        collector._subscription_ids = [1]  # type: ignore[attr-defined]
        collector._processor_task = MagicMock(cancel=MagicMock())  # type: ignore[attr-defined]
        collector._prune_task = MagicMock(cancel=MagicMock())  # type: ignore[attr-defined]

        await collector.stop()

    def test_get_stats_includes_queue_processed_and_subscription_state(
        self, deps
    ) -> None:
        """Stats snapshot includes queue size, processed signatures, and subscription flag."""
        ws, rpc, slots, pipeline, config = deps
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )
        collector._processed_signatures["sig"] = datetime.now(timezone.utc)  # type: ignore[attr-defined]
        assert collector.get_stats() == {
            "queue_size": 0,
            "processed_signatures": 1,
            "subscription_active": False,
        }

    @pytest.mark.asyncio
    async def test_short_lived_enqueue_task_success_is_not_critical(self, deps) -> None:
        """Successful enqueue tasks should not look like dead long-running workers."""
        ws, rpc, slots, pipeline, config = deps
        logger = MagicMock()
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, logger=logger, amm_programs=None
        )
        collector._started = True  # type: ignore[attr-defined]

        async def _done() -> None:
            return None

        task = asyncio.create_task(_done())
        await task
        collector._on_background_task_done(  # type: ignore[attr-defined]
            task,
            task_name="enqueue",
            long_running=False,
        )

        assert collector.get_health().details["last_error"] is None
        logger.critical.assert_not_called()


class TestEnhancedDiscoveryOnLog:
    def test_on_log_ignores_missing_signature_and_unmatched_indicator(
        self, deps
    ) -> None:
        """Does nothing when missing signature or no indicator match."""
        ws, rpc, slots, pipeline, config = deps
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )

        with patch("asyncio.create_task") as create_task:
            collector._on_log(
                {"value": {"logs": ["initialize2: InitializeInstruction2"]}}
            )  # type: ignore[attr-defined]
            collector._on_log({"value": {"signature": "sig", "logs": ["no match"]}})  # type: ignore[attr-defined]
            create_task.assert_not_called()

        assert "sig" not in collector._processed_signatures  # type: ignore[attr-defined]

    def test_on_log_exception_is_logged_when_logger_present(self, deps) -> None:
        """Callback errors are caught and logged."""
        ws, rpc, slots, pipeline, config = deps
        logger = MagicMock()
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, logger=logger, amm_programs=None
        )

        collector._on_log({"value": "not-a-dict"})  # type: ignore[arg-type]

        assert logger.error.call_count == 1
        assert "Enhanced discovery log callback error" in logger.error.call_args.args[0]

    def test_on_log_enqueues_when_indicator_matches_and_dedupes_signature(
        self, deps
    ) -> None:
        """Indicator match schedules enqueue and signature is deduped on subsequent logs."""
        ws, rpc, slots, pipeline, config = deps
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )

        created = []

        def fake_create_task(coro):  # noqa: ANN001
            created.append(coro)
            coro.close()
            return MagicMock()

        notification = {
            "value": {
                "signature": "sig-1",
                "logs": ["initialize2: InitializeInstruction2"],
            },
        }
        with patch("asyncio.create_task", side_effect=fake_create_task) as create_task:
            collector._on_log(notification)  # type: ignore[attr-defined]
            collector._on_log(notification)  # duplicate signature
            assert create_task.call_count == 1

        assert "sig-1" in collector._processed_signatures  # type: ignore[attr-defined]


class TestEnhancedDiscoveryLoops:
    @pytest.mark.asyncio
    async def test_process_loop_sleeps_when_queue_empty(
        self, deps, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Empty queue path sleeps and continues until stopped."""
        ws, rpc, slots, pipeline, config = deps
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )
        collector._started = True  # type: ignore[attr-defined]

        sleep_calls = 0

        async def fake_sleep(seconds: float) -> None:
            nonlocal sleep_calls
            sleep_calls += 1
            collector._started = False  # type: ignore[attr-defined]

        monkeypatch.setattr(enhanced_module.asyncio, "sleep", fake_sleep)

        await collector._process_loop()  # type: ignore[attr-defined]
        assert sleep_calls == 1

    @pytest.mark.asyncio
    async def test_process_loop_logs_error_on_unhandled_exception(self, deps) -> None:
        """Unexpected errors in loop are logged and the loop returns."""
        ws, rpc, slots, pipeline, config = deps
        logger = MagicMock()
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, logger=logger, amm_programs=None
        )
        collector._started = True  # type: ignore[attr-defined]

        await collector._queue.put(
            {"signature": "sig", "slot": 1, "timestamp": datetime.now(timezone.utc)}
        )  # type: ignore[attr-defined]
        collector._process_batch = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[assignment]

        with patch.object(
            enhanced_module.asyncio,
            "sleep",
            AsyncMock(side_effect=asyncio.CancelledError()),
        ):
            # CancelledError is handled separately; we only need one iteration.
            await collector._process_loop()  # type: ignore[attr-defined]

        assert logger.error.call_count == 1
        assert "Enhanced discovery loop error" in logger.error.call_args.args[0]

    @pytest.mark.asyncio
    async def test_process_loop_cancelled_error_exits_cleanly(self, deps) -> None:
        """Cancellation during sleep exits the processing loop without logging errors."""
        ws, rpc, slots, pipeline, config = deps
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )
        collector._started = True  # type: ignore[attr-defined]

        with patch.object(
            enhanced_module.asyncio,
            "sleep",
            AsyncMock(side_effect=asyncio.CancelledError()),
        ):
            await collector._process_loop()  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_prune_signatures_inner_exception_is_swallowed(
        self, deps, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Pruner ignores internal exceptions and continues sleeping."""
        ws, rpc, slots, pipeline, config = deps
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )
        collector._started = True  # type: ignore[attr-defined]
        collector._processed_signatures = None  # type: ignore[assignment]

        monkeypatch.setattr(
            enhanced_module.asyncio,
            "sleep",
            AsyncMock(side_effect=asyncio.CancelledError()),
        )
        await collector._prune_signatures_ttl()  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_enqueue_attaches_slot_and_timestamp(self, deps) -> None:
        """Enqueue attaches SlotTracker sync state metadata."""
        ws, rpc, slots, pipeline, config = deps
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )

        now = datetime.now(timezone.utc)
        slots.update_sync_state = AsyncMock(
            return_value=SimpleNamespace(latest_slot=123, latest_timestamp=now)
        )  # type: ignore[assignment]

        await collector._enqueue("sig", "prog")  # type: ignore[attr-defined]
        item = collector._queue.get_nowait()  # type: ignore[attr-defined]
        assert item["slot"] == 123
        assert item["timestamp"] == now


class TestEnhancedDiscoveryProcessing:
    @pytest.mark.asyncio
    async def test_process_batch_persist_errors_are_logged(self, deps) -> None:
        """Persist errors are logged and re-raised for loop-level retry."""
        ws, rpc, slots, pipeline, config = deps
        logger = MagicMock()
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, logger=logger, amm_programs=None
        )

        pipeline.store_discovered_pools.side_effect = RuntimeError("db down")
        collector._process_one = AsyncMock(return_value=_pool(pool_id="p1"))  # type: ignore[assignment]

        with pytest.raises(RuntimeError, match="db down"):
            await collector._process_batch(  # type: ignore[attr-defined]
                [
                    {
                        "signature": "sig",
                        "slot": 1,
                        "timestamp": datetime.now(timezone.utc),
                    }
                ]
            )

        assert logger.error.call_count == 1
        assert "Failed to persist discovery log" in logger.error.call_args.args[0]

    @pytest.mark.asyncio
    async def test_process_one_logs_warnings_and_errors(self, deps) -> None:
        """Covers warning/error logging branches in _process_one."""
        ws, rpc, slots, pipeline, config = deps
        logger = MagicMock()
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, logger=logger, amm_programs=None
        )

        # Unconfigured program_id -> warning
        out = await collector._process_one(
            "sig", 1, datetime.now(timezone.utc), program_id="unknown"
        )  # type: ignore[attr-defined]
        assert out is None
        assert "No parser configured" in logger.warning.call_args.args[0]

        # Parse failure -> warning
        collector.parser.parse_transaction = AsyncMock(  # type: ignore[assignment]
            return_value=SimpleNamespace(success=False, pool=None, error="nope")
        )
        out2 = await collector._process_one("sig2", 1, datetime.now(timezone.utc))  # type: ignore[attr-defined]
        assert out2 is None
        assert "Parse failed" in logger.warning.call_args.args[0]

        # Invalid pool -> warning and returned pool has status set
        pool = _pool(pool_id="bad_pool")
        collector.parser.parse_transaction = AsyncMock(
            return_value=SimpleNamespace(success=True, pool=pool)
        )  # type: ignore[assignment]
        collector.validator.validate_pool = AsyncMock(  # type: ignore[assignment]
            return_value=(PoolValidationStatus.ERROR, ["bad"])
        )
        out3 = await collector._process_one("sig3", 1, datetime.now(timezone.utc))  # type: ignore[attr-defined]
        assert out3 is pool
        assert out3.validation_status == PoolValidationStatus.ERROR
        assert "invalid" in logger.warning.call_args.args[0]

        # Exception in parsing -> error and retryable failure
        collector.parser.parse_transaction = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[assignment]
        with pytest.raises(RuntimeError, match="boom"):
            await collector._process_one("sig4", 1, datetime.now(timezone.utc))  # type: ignore[attr-defined]
        assert "Discovery process error" in logger.error.call_args.args[0]

    @pytest.mark.asyncio
    async def test_auto_insert_raises_token_stub_errors(self, deps) -> None:
        """Auto-insert token-stub failure is retryable through the batch loop."""
        ws, rpc, slots, pipeline, config = deps
        logger = MagicMock()
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, logger=logger, amm_programs=None
        )

        pipeline.store_token_stubs_bulk.side_effect = RuntimeError("stub down")
        collector._age = None  # type: ignore[attr-defined]

        now = datetime.now(timezone.utc)
        with pytest.raises(RuntimeError, match="stub down"):
            await collector._auto_insert_pools([_pool(pool_id="p1", now=now)])  # type: ignore[attr-defined]

        assert any(
            "Token stub insertion failed" in call.args[0]
            for call in logger.error.call_args_list
        )
        assert collector.get_health().details["auto_insert_failures"] == 1

    @pytest.mark.asyncio
    async def test_auto_insert_raises_pool_insert_errors(self, deps) -> None:
        """Auto-insert pool failure is retryable through the batch loop."""
        ws, rpc, slots, pipeline, config = deps
        logger = MagicMock()
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, logger=logger, amm_programs=None
        )

        pipeline.store_pool.side_effect = RuntimeError("pool down")
        collector._age = None  # type: ignore[attr-defined]

        with pytest.raises(RuntimeError, match="auto-insert failed"):
            await collector._auto_insert_pools([_pool(pool_id="p1")])  # type: ignore[attr-defined]

        assert any(
            "Auto-insert pool failed" in call.args[0]
            for call in logger.error.call_args_list
        )
        assert collector.get_health().details["auto_insert_failures"] == 1

    @pytest.mark.asyncio
    async def test_process_batch_auto_inserts_only_valid_pools(self, deps) -> None:
        """Auto-insert runs only for pools validated as VALID."""
        ws, rpc, slots, pipeline, config = deps
        config.POOL_DISCOVERY_AUTO_INSERT = True
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )

        now = datetime.now(timezone.utc)
        valid = _pool(pool_id="p_valid", now=now)
        valid.validation_status = PoolValidationStatus.VALID
        invalid = _pool(pool_id="p_invalid", now=now)
        invalid.validation_status = PoolValidationStatus.ERROR

        collector._process_one = AsyncMock(side_effect=[valid, invalid])  # type: ignore[assignment]
        collector._auto_insert_pools = AsyncMock(return_value=None)  # type: ignore[assignment]

        await collector._process_batch(  # type: ignore[attr-defined]
            [
                {"signature": "sig1", "slot": 1, "timestamp": now},
                {"signature": "sig2", "slot": 2, "timestamp": now},
            ]
        )

        pipeline.store_discovered_pools.assert_called_once()
        collector._auto_insert_pools.assert_awaited_once_with([valid])

    @pytest.mark.asyncio
    async def test_auto_insert_schedules_age_verification_when_enabled(
        self, deps
    ) -> None:
        """Auto-insert schedules background age verification when verifier is available."""
        ws, rpc, slots, pipeline, config = deps
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )

        collector._age = MagicMock()

        created = []

        def fake_create_task(coro):  # noqa: ANN001
            created.append(coro)
            coro.close()
            return MagicMock()

        with patch("asyncio.create_task", side_effect=fake_create_task):
            await collector._auto_insert_pools([_pool(pool_id="p1")])  # type: ignore[attr-defined]

        assert len(created) == 1

    @pytest.mark.asyncio
    async def test_auto_insert_dual_write_adds_canonical_pool_role_fields(
        self, deps
    ) -> None:
        """Dual-write derives canonical role fields without mutating raw token order."""
        ws, rpc, slots, pipeline, config = deps
        config.POOL_ROLE_DUAL_WRITE_ENABLED = True
        config.QUOTE_TOKEN_ADDRESSES = (USDC_MINT_ADDRESS,)
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )
        collector._age = None  # type: ignore[attr-defined]

        pool = _pool(pool_id="p1")
        pool.base_mint = "TokenMain111"
        pool.quote_mint = USDC_MINT_ADDRESS

        await collector._auto_insert_pools([pool])  # type: ignore[attr-defined]

        stored_row = pipeline.store_pool.call_args.args[0]
        assert stored_row["token1_address"] == "TokenMain111"
        assert stored_row["token2_address"] == USDC_MINT_ADDRESS
        assert stored_row["pair_role_version"] == 1
        assert stored_row["main_token_mint"] == "TokenMain111"
        assert stored_row["settlement_mint"] == USDC_MINT_ADDRESS
        assert stored_row["main_token_side"] == "token1"
        assert stored_row["settlement_side"] == "token2"
        assert stored_row["base_mint"] == "TokenMain111"
        assert stored_row["quote_mint"] == USDC_MINT_ADDRESS

    @pytest.mark.asyncio
    async def test_auto_insert_dual_write_disabled_keeps_legacy_insert_shape(
        self, deps
    ) -> None:
        """Default-off dual-write preserves the legacy discovery insert contract."""
        ws, rpc, slots, pipeline, config = deps
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )
        collector._age = None  # type: ignore[attr-defined]

        await collector._auto_insert_pools([_pool(pool_id="p1")])  # type: ignore[attr-defined]

        stored_row = pipeline.store_pool.call_args.args[0]
        assert "pair_role_version" not in stored_row
        assert "main_token_mint" not in stored_row
        assert "settlement_mint" not in stored_row


class TestEnhancedDiscoveryTokenAgeGating:
    @pytest.mark.asyncio
    async def test_verify_age_background_returns_early_when_no_result(
        self, deps
    ) -> None:
        """No verifier result means no side effects."""
        ws, rpc, slots, pipeline, config = deps
        config.TOKEN_AGE_GATING_ENABLED = True
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )

        collector._age = MagicMock()
        collector._age.verify_age_for_pool = AsyncMock(return_value=None)  # type: ignore[assignment]

        await collector._verify_age_background(_pool(pool_id="p1"))  # type: ignore[attr-defined]

        pipeline.update_pool_status.assert_not_called()
        pipeline.update_pool_potentially_established.assert_not_called()

    @pytest.mark.asyncio
    async def test_verify_age_background_old_classification_logs_info_when_logger_present(
        self, deps
    ) -> None:
        """OLD classification triggers enrichment and optional logging."""
        ws, rpc, slots, pipeline, config = deps
        config.TOKEN_AGE_GATING_ENABLED = True
        logger = MagicMock()
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, logger=logger, amm_programs=None
        )

        collector._age = MagicMock()
        collector._age.verify_age_for_pool = AsyncMock(  # type: ignore[assignment]
            return_value=SimpleNamespace(classification=TokenAge.OLD)
        )

        await collector._verify_age_background(_pool(pool_id="p_old"))  # type: ignore[attr-defined]
        pipeline.update_pool_potentially_established.assert_called_once_with(
            "p_old", True
        )
        assert logger.info.call_count == 1

    @pytest.mark.asyncio
    async def test_verify_age_background_gating_disabled_forces_active_and_emits_decision_metric(
        self, deps, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """When gating disabled, always keep pool ACTIVE and emit what decision would be."""
        ws, rpc, slots, pipeline, config = deps
        config.TOKEN_AGE_GATING_ENABLED = False
        logger = MagicMock()
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, logger=logger, amm_programs=None
        )

        collector._age = MagicMock()
        collector._age.verify_age_for_pool = AsyncMock(  # type: ignore[assignment]
            return_value=SimpleNamespace(classification=TokenAge.OLD)
        )

        inc = MagicMock()
        monkeypatch.setattr(
            enhanced_module.token_age_pool_decisions,
            "labels",
            MagicMock(return_value=SimpleNamespace(inc=inc)),
        )

        await collector._verify_age_background(_pool(pool_id="p_gate_off"))  # type: ignore[attr-defined]
        inc.assert_called_once()
        pipeline.update_pool_status.assert_called_once_with("p_gate_off", "ACTIVE")
        assert logger.info.call_count == 1

    @pytest.mark.asyncio
    async def test_verify_age_background_gating_disabled_swallows_metric_label_errors(
        self, deps, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Metrics emission failures are swallowed when gating is disabled."""
        ws, rpc, slots, pipeline, config = deps
        config.TOKEN_AGE_GATING_ENABLED = False
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )

        collector._age = MagicMock()
        collector._age.verify_age_for_pool = AsyncMock(  # type: ignore[assignment]
            return_value=SimpleNamespace(classification=TokenAge.OLD)
        )

        monkeypatch.setattr(
            enhanced_module.token_age_pool_decisions,
            "labels",
            MagicMock(side_effect=RuntimeError("metrics down")),
        )

        await collector._verify_age_background(_pool(pool_id="p_metrics"))  # type: ignore[attr-defined]
        pipeline.update_pool_status.assert_called_once_with("p_metrics", "ACTIVE")

    @pytest.mark.asyncio
    async def test_verify_age_background_gating_disabled_swallows_update_pool_status_errors(
        self, deps
    ) -> None:
        """Status update failures are swallowed when gating is disabled."""
        ws, rpc, slots, pipeline, config = deps
        config.TOKEN_AGE_GATING_ENABLED = False
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )

        collector._age = MagicMock()
        collector._age.verify_age_for_pool = AsyncMock(  # type: ignore[assignment]
            return_value=SimpleNamespace(classification=TokenAge.OLD)
        )
        pipeline.update_pool_status.side_effect = RuntimeError("db down")

        await collector._verify_age_background(_pool(pool_id="p_status_fail"))  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_verify_age_background_logs_error_and_fail_opens_when_disabled(
        self, deps
    ) -> None:
        """If gating disabled and verification errors, ensure pool remains ACTIVE and log error."""
        ws, rpc, slots, pipeline, config = deps
        config.TOKEN_AGE_GATING_ENABLED = False
        logger = MagicMock()
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, logger=logger, amm_programs=None
        )

        collector._age = MagicMock()
        collector._age.verify_age_for_pool = AsyncMock(
            side_effect=RuntimeError("rpc down")
        )  # type: ignore[assignment]

        await collector._verify_age_background(_pool(pool_id="p_err"))  # type: ignore[attr-defined]

        assert logger.error.call_count == 1
        pipeline.update_pool_status.assert_called_once_with("p_err", "ACTIVE")

    @pytest.mark.asyncio
    async def test_verify_age_background_fail_open_swallows_update_pool_status_errors(
        self, deps
    ) -> None:
        """Fail-open path swallows update_pool_status exceptions."""
        ws, rpc, slots, pipeline, config = deps
        config.TOKEN_AGE_GATING_ENABLED = False
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )

        collector._age = MagicMock()
        collector._age.verify_age_for_pool = AsyncMock(
            side_effect=RuntimeError("rpc down")
        )  # type: ignore[assignment]
        pipeline.update_pool_status.side_effect = RuntimeError("db down")

        await collector._verify_age_background(_pool(pool_id="p_err2"))  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_verify_age_background_old_enrichment_swallows_update_errors(
        self, deps
    ) -> None:
        """Old-age enrichment swallows update errors."""
        ws, rpc, slots, pipeline, config = deps
        config.TOKEN_AGE_GATING_ENABLED = True
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, None
        )

        collector._age = MagicMock()
        collector._age.verify_age_for_pool = AsyncMock(  # type: ignore[assignment]
            return_value=SimpleNamespace(classification=TokenAge.OLD)
        )
        pipeline.update_pool_potentially_established.side_effect = RuntimeError(
            "db down"
        )

        await collector._verify_age_background(_pool(pool_id="p_old_fail"))  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_verify_age_background_resolved_mode_fails_closed_for_ambiguous_row(
        self, deps
    ) -> None:
        """Resolved mode should not enrich ambiguous reference-like quote pairs."""
        ws, rpc, slots, pipeline, config = deps
        config.TOKEN_AGE_GATING_ENABLED = True
        config.TOKEN_AGE_USE_RESOLVED_RISK_MINT = True
        logger = MagicMock()
        collector = EnhancedPoolDiscoveryCollector(
            ws, rpc, slots, pipeline, config, logger=logger, amm_programs=None
        )
        collector._age = TokenAgeVerifier(rpc, pipeline, config)

        pipeline.get_cached_token_age.return_value = int(
            datetime.now(timezone.utc).timestamp()
        )

        pool = _pool(pool_id="p_ambiguous")
        pool.base_mint = WSOL_MINT_ADDRESS
        pool.quote_mint = USDC_MINT_ADDRESS

        await collector._verify_age_background(pool)  # type: ignore[attr-defined]

        pipeline.update_pool_potentially_established.assert_not_called()
        assert logger.error.call_count == 1
