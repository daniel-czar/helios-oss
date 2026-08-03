import asyncio
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch
import pytest

from helios.collectors.pool_discovery_enhanced import EnhancedPoolDiscoveryCollector
from helios.collectors.token_age_verifier import TokenAgeVerifier
from helios.schemas.pool_discovery import DiscoveredPoolEnhanced, PoolValidationStatus
from helios.config import AppConfig
from decimal import Decimal
from helios.database.pipeline import PipelineDataAccess
from helios.providers.rpc_client import RpcClient
from helios.providers.slot_tracker import SlotTracker
from helios.providers.ws_client import WsClient
from helios.collectors.token_age_verifier import TokenAge
from helios.constants import USD1_MINT_ADDRESS, WSOL_MINT_ADDRESS


@pytest.fixture
def mock_deps():
    ws = create_autospec(WsClient, instance=True, spec_set=True)
    rpc = create_autospec(RpcClient, instance=True, spec_set=True)
    slots = create_autospec(SlotTracker, instance=True, spec_set=True)
    pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
    pipeline.store_discovered_pools.side_effect = lambda pools: len(pools)
    config = MagicMock(spec=AppConfig)
    # Default config values
    config.POOL_DISCOVERY_BATCH_SIZE = 2
    config.POOL_DISCOVERY_AUTO_INSERT = True
    config.TOKEN_AGE_GATING_ENABLED = True
    config.PRUNE_INTERVAL = 0.01
    config.TOKEN_AGE_USE_RESOLVED_RISK_MINT = False
    config.QUOTE_TOKEN_ADDRESSES = (WSOL_MINT_ADDRESS,)
    return ws, rpc, slots, pipeline, config


@pytest.mark.asyncio
async def test_process_batch_flow_valid_pool(mock_deps):
    """Verify the full flow: Parse -> Validate -> Persist -> Auto-Insert."""
    ws, rpc, slots, pipeline, config = mock_deps

    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)

    # Mock Parser Success
    now = datetime.now(timezone.utc)
    mock_pool = DiscoveredPoolEnhanced(
        pool_id="pool1",
        program_id="prog",
        init_tx="sig1",
        open_slot=100,
        open_time=now,
        discovered_at=now,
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
    collector.parser.parse_transaction = AsyncMock(
        return_value=MagicMock(success=True, pool=mock_pool)
    )

    # Mock Validator Success
    collector.validator.validate_pool = AsyncMock(
        return_value=(PoolValidationStatus.VALID, None)
    )

    # Execute batch manually
    batch = [
        {"signature": "sig1", "slot": 100, "timestamp": datetime.now(timezone.utc)}
    ]
    await collector._process_batch(batch)

    # 1. Verify DB Persistence (Discovery Log)
    pipeline.store_discovered_pools.assert_called_once()
    args = pipeline.store_discovered_pools.call_args[0][0]
    assert len(args) == 1
    assert args[0].pool_id == "pool1"
    assert args[0].validation_status == PoolValidationStatus.VALID

    # 2. Verify Auto-Insert Order (Stubs BEFORE Pool)
    # store_token_stubs_bulk must be called
    pipeline.store_token_stubs_bulk.assert_called_once()
    # store_pool must be called
    pipeline.store_pool.assert_called_once()


@pytest.mark.asyncio
async def test_prune_signatures_ttl(mock_deps):
    """Verify signature pruning logic."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)

    # Inject signatures
    now = datetime.now(timezone.utc)
    collector._processed_signatures = {
        "recent": now,
        "old": now - timedelta(hours=1, minutes=1),
    }

    # Run one cycle of pruning
    # We mock sleep to raise CancelledError after 1 call to break the loop
    with patch("asyncio.sleep", side_effect=[None, asyncio.CancelledError()]):
        collector._started = True
        await collector._prune_signatures_ttl()

    assert "recent" in collector._processed_signatures
    assert "old" not in collector._processed_signatures


@pytest.mark.asyncio
async def test_age_verification_fail_open(mock_deps):
    """Verify that if age gating is disabled, pool is set to ACTIVE even if age check fails."""
    ws, rpc, slots, pipeline, config = mock_deps
    config.TOKEN_AGE_GATING_ENABLED = False

    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)

    # Mock age verifier to fail or return OLD
    collector._age = MagicMock()
    collector._age.verify_age_for_pool = AsyncMock(side_effect=Exception("RPC Error"))

    now = datetime.now(timezone.utc)
    mock_pool = DiscoveredPoolEnhanced(
        pool_id="pool_fail_open",
        program_id="prog",
        init_tx="sigX",
        open_slot=0,
        open_time=now,
        discovered_at=now,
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
    )

    await collector._verify_age_background(mock_pool)

    # Should force update to ACTIVE because gating is disabled
    pipeline.update_pool_status.assert_called_with("pool_fail_open", "ACTIVE")


@pytest.mark.asyncio
async def test_process_one_returns_none_when_program_unconfigured(mock_deps) -> None:
    """Unknown program_id should return None without invoking parser/validator."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)

    out = await collector._process_one(  # type: ignore[attr-defined]
        "sig",
        1,
        datetime.now(timezone.utc),
        program_id="Unknown11111111111111111111111111111111111",
    )
    assert out is None


@pytest.mark.asyncio
async def test_process_one_parse_failure_does_not_validate(mock_deps) -> None:
    """If parsing fails, validation is not attempted and None is returned."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)

    collector.validator.validate_pool = AsyncMock()  # type: ignore[assignment]
    collector.parser.parse_transaction = AsyncMock(  # type: ignore[assignment]
        return_value=MagicMock(success=False, pool=None, error="nope")
    )

    out = await collector._process_one(  # type: ignore[attr-defined]
        "sig",
        1,
        datetime.now(timezone.utc),
        program_id=collector._default_program_id,  # type: ignore[attr-defined]
    )
    assert out is None
    collector.validator.validate_pool.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_one_retryable_fetch_failure_raises_for_requeue(
    mock_deps,
) -> None:
    """Transient transaction hydration failures bubble to the batch retry path."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)
    collector.validator.validate_pool = AsyncMock()  # type: ignore[assignment]
    collector.parser.parse_transaction = AsyncMock(  # type: ignore[assignment]
        return_value=MagicMock(
            success=False,
            pool=None,
            error="Failed to fetch transaction",
        )
    )

    with pytest.raises(RuntimeError, match="Failed to fetch transaction"):
        await collector._process_one(  # type: ignore[attr-defined]
            "sig",
            1,
            datetime.now(timezone.utc),
            program_id=collector._default_program_id,  # type: ignore[attr-defined]
        )

    collector.validator.validate_pool.assert_not_awaited()


@pytest.mark.asyncio
async def test_auto_insert_dedup_stubs_and_schedules_age_verification(
    mock_deps,
) -> None:
    """Auto-insert deduplicates token stubs and schedules age verification per pool."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)

    now = datetime.now(timezone.utc)
    p1 = DiscoveredPoolEnhanced(
        pool_id="pool1",
        program_id="prog",
        init_tx="sig1",
        open_slot=100,
        open_time=now,
        discovered_at=now,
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
        validation_status=PoolValidationStatus.VALID,
    )
    p2 = DiscoveredPoolEnhanced(
        pool_id="pool2",
        program_id="prog",
        init_tx="sig2",
        open_slot=101,
        open_time=now,
        discovered_at=now,
        base_mint="base",
        quote_mint="quote2",
        base_vault="base_v2",
        quote_vault="quote_v2",
        lp_mint="lp2",
        init_base_amount=0,
        init_quote_amount=0,
        init_base_ui=Decimal(0),
        init_quote_ui=Decimal(0),
        market_id="mkt2",
        creator_wallet="creator2",
        creation_fee=Decimal(0),
        validation_status=PoolValidationStatus.VALID,
    )

    collector._age = MagicMock()  # make scheduling branch active
    collector._verify_age_background = AsyncMock(return_value=None)  # type: ignore[assignment]

    created_coros = []

    def fake_create_task(coro):  # noqa: ANN001
        created_coros.append(coro)
        coro.close()
        return MagicMock()

    with patch("asyncio.create_task", side_effect=fake_create_task):
        await collector._auto_insert_pools([p1, p2])  # type: ignore[attr-defined]

    pipeline.store_token_stubs_bulk.assert_called_once_with(["base", "quote", "quote2"])
    assert pipeline.store_pool.call_count == 2
    first_row = pipeline.store_pool.call_args_list[0].args[0]
    second_row = pipeline.store_pool.call_args_list[1].args[0]
    assert first_row["token1_account"] == "base_v"
    assert first_row["token2_account"] == "quote_v"
    assert second_row["token1_account"] == "base_v2"
    assert second_row["token2_account"] == "quote_v2"
    assert len(created_coros) == 2


@pytest.mark.asyncio
async def test_on_log_matches_indicator_and_dedupes_signature(mock_deps) -> None:
    """Log callback only enqueues once per signature and only when indicator matches."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)

    collector._enqueue = AsyncMock(return_value=None)  # type: ignore[assignment]

    created_coros = []

    def fake_create_task(coro):  # noqa: ANN001
        created_coros.append(coro)
        coro.close()
        return MagicMock()

    notification = {
        "value": {
            "signature": "sig-1",
            "logs": ["initialize2: InitializeInstruction2"],
        }
    }

    with patch("asyncio.create_task", side_effect=fake_create_task):
        collector._on_log(notification)  # type: ignore[attr-defined]
        collector._on_log(notification)  # duplicate signature should be ignored

    assert "sig-1" in collector._processed_signatures  # type: ignore[attr-defined]
    assert len(created_coros) == 1


@pytest.mark.asyncio
async def test_on_log_uses_subscription_program_for_shared_indicators(
    mock_deps,
) -> None:
    """Shared marker text should not make one AMM steal another AMM's notification."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(
        ws,
        rpc,
        slots,
        pipeline,
        config,
        amm_programs={"prog_a": "pumpswap", "prog_b": "pumpswap"},
        logger=None,
    )
    collector._handlers["prog_a"]["log_indicator"] = "Instruction: CreatePool"  # type: ignore[attr-defined]
    collector._handlers["prog_b"]["log_indicator"] = "Instruction: CreatePool"  # type: ignore[attr-defined]
    collector._enqueue = AsyncMock(return_value=None)  # type: ignore[assignment]

    created_coros = []

    def fake_create_task(coro):  # noqa: ANN001
        created_coros.append(coro)
        coro.close()
        return MagicMock()

    notification = {
        "value": {
            "signature": "sig-shared",
            "logs": ["Instruction: CreatePool"],
        }
    }

    with patch("asyncio.create_task", side_effect=fake_create_task):
        collector._on_log(  # type: ignore[attr-defined]
            notification,
            subscribed_program_id="prog_b",
        )

    assert len(created_coros) == 1
    assert collector._enqueue.call_args.args[:2] == ("sig-shared", "prog_b")  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_start_is_idempotent_and_creates_background_tasks(mock_deps) -> None:
    """Start subscribes once and spawns processor/pruner background tasks."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)

    ws.subscribe_logs = AsyncMock(return_value=123)  # type: ignore[assignment]

    created_coros = []

    def fake_create_task(coro):  # noqa: ANN001
        created_coros.append(coro)
        coro.close()
        return MagicMock(cancel=MagicMock())

    with patch("asyncio.create_task", side_effect=fake_create_task):
        await collector.start()
        await collector.start()

    ws.subscribe_logs.assert_awaited_once()
    assert collector._subscription_ids == [123]  # type: ignore[attr-defined]
    assert len(created_coros) == 2


@pytest.mark.asyncio
async def test_stop_cancels_background_tasks_and_unsubscribes(mock_deps) -> None:
    """Stop cancels spawned tasks and unsubscribes from logs."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)

    ws.unsubscribe = AsyncMock(return_value=None)  # type: ignore[assignment]
    collector._started = True
    collector._subscription_ids = [7]  # type: ignore[attr-defined]
    processor_task = MagicMock(cancel=MagicMock())
    prune_task = MagicMock(cancel=MagicMock())
    collector._processor_task = processor_task  # type: ignore[attr-defined]
    collector._prune_task = prune_task  # type: ignore[attr-defined]

    await collector.stop()

    processor_task.cancel.assert_called_once()
    prune_task.cancel.assert_called_once()
    ws.unsubscribe.assert_awaited_once_with(7)
    assert collector._subscription_ids == []  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_start_subscribes_once_per_enabled_program(mock_deps) -> None:
    """Multi-AMM startup should create one logs subscription per program."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(
        ws,
        rpc,
        slots,
        pipeline,
        config,
        {
            "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8": "raydium_v4",
            "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C": "raydium_cpmm",
            "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA": "pumpswap",
        },
        None,
    )

    ws.subscribe_logs = AsyncMock(side_effect=[101, 102, 103])  # type: ignore[assignment]

    created_coros = []

    def fake_create_task(coro):  # noqa: ANN001
        created_coros.append(coro)
        coro.close()
        return MagicMock(cancel=MagicMock())

    with patch("asyncio.create_task", side_effect=fake_create_task):
        await collector.start()

    assert ws.subscribe_logs.await_count == 3
    assert collector._subscription_ids == [101, 102, 103]  # type: ignore[attr-defined]
    assert len(created_coros) == 2


@pytest.mark.asyncio
async def test_enqueue_attaches_slot_and_timestamp_from_sync_state(mock_deps) -> None:
    """Enqueue uses SlotTracker sync state for slot/time metadata."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)

    now = datetime.now(timezone.utc)
    slots.update_sync_state = AsyncMock(  # type: ignore[assignment]
        return_value=SimpleNamespace(latest_slot=123, latest_timestamp=now)
    )

    await collector._enqueue("sig", "prog")  # type: ignore[attr-defined]
    item = collector._queue.get_nowait()  # type: ignore[attr-defined]
    assert item == {
        "signature": "sig",
        "program_id": "prog",
        "slot": 123,
        "timestamp": now,
    }


@pytest.mark.asyncio
async def test_enqueue_falls_back_to_notification_slot_when_sync_state_fails(
    mock_deps,
) -> None:
    """Enqueue keeps discovery moving if slot sync fails but the WS notification has a slot."""
    ws, rpc, slots, pipeline, config = mock_deps
    logger = MagicMock()
    collector = EnhancedPoolDiscoveryCollector(
        ws, rpc, slots, pipeline, config, logger=logger
    )
    slots.update_sync_state = AsyncMock(side_effect=RuntimeError("slot rpc down"))  # type: ignore[assignment]

    await collector._enqueue("sig", "prog", fallback_slot=456)  # type: ignore[attr-defined]

    item = collector._queue.get_nowait()  # type: ignore[attr-defined]
    assert item["signature"] == "sig"
    assert item["program_id"] == "prog"
    assert item["slot"] == 456
    assert item["timestamp"].tzinfo is not None
    assert collector.get_health().details["enqueue_failures"] == 1
    assert logger.warning.call_count == 1


@pytest.mark.asyncio
async def test_enqueue_removes_processed_signature_when_sync_state_has_no_fallback(
    mock_deps,
) -> None:
    """A failed enqueue without fallback unblocks future duplicate handling."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)
    collector._processed_signatures["sig"] = datetime.now(timezone.utc)  # type: ignore[attr-defined]
    slots.update_sync_state = AsyncMock(side_effect=RuntimeError("slot rpc down"))  # type: ignore[assignment]

    await collector._enqueue("sig", "prog")  # type: ignore[attr-defined]

    assert collector._queue.empty()  # type: ignore[attr-defined]
    assert "sig" not in collector._processed_signatures  # type: ignore[attr-defined]
    assert collector.get_health().details["enqueue_failures"] == 1


def test_get_health_flags_dead_processor_task(mock_deps) -> None:
    """A dead processor task is unhealthy even while subscriptions remain active."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)
    collector._started = True  # type: ignore[attr-defined]
    collector._started_monotonic = 100.0  # type: ignore[attr-defined]
    collector._subscription_ids = [1]  # type: ignore[attr-defined]
    collector._processor_task = SimpleNamespace(done=lambda: True)  # type: ignore[assignment]

    health = collector.get_health(now_monotonic=200.0)

    assert health.is_healthy is False
    assert health.reason == "processor_stopped"


def test_get_health_flags_dead_pruner_task(mock_deps) -> None:
    """A dead dedup pruner is unhealthy because it can suppress future discovery."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)
    collector._started = True  # type: ignore[attr-defined]
    collector._started_monotonic = 100.0  # type: ignore[attr-defined]
    collector._subscription_ids = [1]  # type: ignore[attr-defined]
    collector._processor_task = SimpleNamespace(done=lambda: False)  # type: ignore[assignment]
    collector._prune_task = SimpleNamespace(done=lambda: True)  # type: ignore[assignment]

    health = collector.get_health(now_monotonic=200.0)

    assert health.is_healthy is False
    assert health.reason == "pruner_stopped"


def test_get_health_flags_stale_raw_discovery_logs(mock_deps) -> None:
    """No raw WS logs beyond threshold indicates a stale subscription."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)
    collector._started = True  # type: ignore[attr-defined]
    collector._started_monotonic = 100.0  # type: ignore[attr-defined]
    collector._subscription_ids = [1]  # type: ignore[attr-defined]
    collector._processor_task = SimpleNamespace(done=lambda: False)  # type: ignore[assignment]

    health = collector.get_health(
        stale_event_seconds=60.0,
        startup_grace_seconds=0.0,
        now_monotonic=200.0,
    )

    assert health.is_healthy is False
    assert health.reason == "stale_logs"
    assert health.details["raw_log_freshness_stage"] == "raw_log"


def test_get_health_allows_quiet_init_stream_when_raw_logs_are_fresh(mock_deps) -> None:
    """Fresh raw program logs without matching init logs should not force restarts."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)
    collector._started = True  # type: ignore[attr-defined]
    collector._started_monotonic = 100.0  # type: ignore[attr-defined]
    collector._last_log_monotonic = 195.0  # type: ignore[attr-defined]
    collector._last_log_by_program_monotonic[collector._default_program_id] = 195.0  # type: ignore[attr-defined]
    collector._subscription_ids = [1]  # type: ignore[attr-defined]
    collector._processor_task = SimpleNamespace(done=lambda: False)  # type: ignore[assignment]

    health = collector.get_health(
        stale_event_seconds=60.0,
        startup_grace_seconds=0.0,
        now_monotonic=200.0,
    )

    assert health.is_healthy is True
    assert health.reason == "ok"


def test_get_health_flags_stale_raw_logs_per_program(mock_deps) -> None:
    """Fresh logs for one AMM cannot mask a stale subscription for another."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(
        ws,
        rpc,
        slots,
        pipeline,
        config,
        amm_programs={"prog_ok": "pumpswap", "prog_stale": "pumpswap"},
        logger=None,
    )
    collector._started = True  # type: ignore[attr-defined]
    collector._started_monotonic = 100.0  # type: ignore[attr-defined]
    collector._last_log_monotonic = 198.0  # type: ignore[attr-defined]
    collector._last_log_by_program_monotonic["prog_ok"] = 198.0  # type: ignore[attr-defined]
    collector._last_log_by_program_monotonic["prog_stale"] = 120.0  # type: ignore[attr-defined]
    collector._subscription_ids = [1, 2]  # type: ignore[attr-defined]
    collector._processor_task = SimpleNamespace(done=lambda: False)  # type: ignore[assignment]

    health = collector.get_health(
        stale_event_seconds=60.0,
        startup_grace_seconds=0.0,
        now_monotonic=200.0,
    )

    assert health.is_healthy is False
    assert health.reason == "stale_program_logs"
    assert health.details["stale_program_id"] == "prog_stale"


def test_get_health_flags_requeued_processing_failures(mock_deps) -> None:
    """Requeued failures remain unhealthy even after matched freshness ages out."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)
    collector._started = True  # type: ignore[attr-defined]
    collector._started_monotonic = 100.0  # type: ignore[attr-defined]
    collector._last_log_monotonic = 198.0  # type: ignore[attr-defined]
    collector._last_log_by_program_monotonic[collector._default_program_id] = 198.0  # type: ignore[attr-defined]
    collector._events_by_stage_monotonic["matched"] = 120.0  # type: ignore[attr-defined]
    collector._events_by_program_stage_monotonic[collector._default_program_id] = {  # type: ignore[attr-defined]
        "matched": 120.0,
    }
    collector._requeued_batches = 10  # type: ignore[attr-defined]
    collector._process_loop_failures = 10  # type: ignore[attr-defined]
    collector._subscription_ids = [1]  # type: ignore[attr-defined]
    collector._processor_task = SimpleNamespace(done=lambda: False)  # type: ignore[assignment]

    health = collector.get_health(
        stale_event_seconds=60.0,
        startup_grace_seconds=0.0,
        now_monotonic=200.0,
    )

    assert health.is_healthy is False
    assert health.reason == "requeued_batches"


def test_get_health_reports_startup_grace_before_freshness_checks(mock_deps) -> None:
    """Startup grace is explicit so self-heal attempts are not reset prematurely."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)
    collector._started = True  # type: ignore[attr-defined]
    collector._started_monotonic = 100.0  # type: ignore[attr-defined]
    collector._subscription_ids = [1]  # type: ignore[attr-defined]
    collector._processor_task = SimpleNamespace(done=lambda: False)  # type: ignore[assignment]

    health = collector.get_health(
        stale_event_seconds=60.0,
        startup_grace_seconds=300.0,
        now_monotonic=200.0,
    )

    assert health.is_healthy is True
    assert health.reason == "startup_grace"
    assert health.details["startup_grace_active"] is True


def test_get_health_flags_stale_persistence_when_matches_continue(mock_deps) -> None:
    """Fresh matched init logs cannot mask a stale persistence path."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)
    collector._started = True  # type: ignore[attr-defined]
    collector._started_monotonic = 100.0  # type: ignore[attr-defined]
    collector._last_log_monotonic = 198.0  # type: ignore[attr-defined]
    collector._last_log_by_program_monotonic[collector._default_program_id] = 198.0  # type: ignore[attr-defined]
    collector._events_by_stage_monotonic["matched"] = 198.0  # type: ignore[attr-defined]
    collector._events_by_stage_monotonic["persisted"] = 120.0  # type: ignore[attr-defined]
    collector._events_by_program_stage_monotonic[collector._default_program_id] = {  # type: ignore[attr-defined]
        "matched": 198.0,
        "persisted": 120.0,
    }
    collector._subscription_ids = [1]  # type: ignore[attr-defined]
    collector._processor_task = SimpleNamespace(done=lambda: False)  # type: ignore[assignment]

    health = collector.get_health(
        stale_event_seconds=60.0,
        startup_grace_seconds=0.0,
        now_monotonic=200.0,
    )

    assert health.is_healthy is False
    assert health.reason == "stale_persistence"
    assert health.details["persistence_anchor_stage"] == "persisted"
    assert health.details["stale_program_id"] == collector._default_program_id  # type: ignore[attr-defined]


def test_get_health_flags_stale_persistence_per_program(mock_deps) -> None:
    """Fresh persistence from one AMM must not mask stale persistence in another."""
    ws, rpc, slots, pipeline, config = mock_deps
    collector = EnhancedPoolDiscoveryCollector(
        ws,
        rpc,
        slots,
        pipeline,
        config,
        amm_programs={"prog_ok": "pumpswap", "prog_stale": "pumpswap"},
        logger=None,
    )
    collector._started = True  # type: ignore[attr-defined]
    collector._started_monotonic = 100.0  # type: ignore[attr-defined]
    collector._last_log_monotonic = 198.0  # type: ignore[attr-defined]
    collector._last_log_by_program_monotonic["prog_ok"] = 198.0  # type: ignore[attr-defined]
    collector._last_log_by_program_monotonic["prog_stale"] = 198.0  # type: ignore[attr-defined]
    collector._events_by_stage_monotonic["matched"] = 198.0  # type: ignore[attr-defined]
    collector._events_by_stage_monotonic["persisted"] = 198.0  # type: ignore[attr-defined]
    collector._events_by_program_stage_monotonic["prog_ok"] = {  # type: ignore[attr-defined]
        "matched": 198.0,
        "persisted": 198.0,
    }
    collector._events_by_program_stage_monotonic["prog_stale"] = {  # type: ignore[attr-defined]
        "matched": 198.0,
        "persisted": 120.0,
    }
    collector._subscription_ids = [1, 2]  # type: ignore[attr-defined]
    collector._processor_task = SimpleNamespace(done=lambda: False)  # type: ignore[assignment]

    health = collector.get_health(
        stale_event_seconds=60.0,
        startup_grace_seconds=0.0,
        now_monotonic=200.0,
    )

    assert health.is_healthy is False
    assert health.reason == "stale_persistence"
    assert health.details["stale_program_id"] == "prog_stale"


@pytest.mark.asyncio
async def test_process_loop_batches_queue_items_and_invokes_process_batch(
    mock_deps,
) -> None:
    """Process loop drains up to batch size and calls `_process_batch` once per cycle."""
    ws, rpc, slots, pipeline, config = mock_deps
    config.POOL_DISCOVERY_BATCH_SIZE = 2
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)

    await collector._queue.put(
        {"signature": "s1", "slot": 1, "timestamp": datetime.now(timezone.utc)}
    )  # type: ignore[attr-defined]
    await collector._queue.put(
        {"signature": "s2", "slot": 2, "timestamp": datetime.now(timezone.utc)}
    )  # type: ignore[attr-defined]

    async def fake_process_batch(batch):  # noqa: ANN001
        collector._started = False
        return None

    collector._process_batch = AsyncMock(side_effect=fake_process_batch)  # type: ignore[assignment]
    collector._started = True

    await collector._process_loop()  # type: ignore[attr-defined]

    collector._process_batch.assert_awaited_once()
    passed_batch = collector._process_batch.await_args.args[0]
    assert len(passed_batch) == 2 and {b["signature"] for b in passed_batch} == {
        "s1",
        "s2",
    }


@pytest.mark.asyncio
async def test_process_loop_requeues_batch_after_timeout(mock_deps) -> None:
    """Timed-out batches stay discoverable instead of being dropped behind dedupe."""
    ws, rpc, slots, pipeline, config = mock_deps
    config.POOL_DISCOVERY_BATCH_SIZE = 1
    config.ENHANCED_DISCOVERY_BATCH_TIMEOUT_SECONDS = 0.01
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)
    collector._started = True  # type: ignore[attr-defined]
    collector._processed_signatures["s1"] = datetime.now(timezone.utc)  # type: ignore[attr-defined]
    await collector._queue.put(
        {"signature": "s1", "slot": 1, "timestamp": datetime.now(timezone.utc)}
    )  # type: ignore[attr-defined]

    async def slow_batch(_batch):  # noqa: ANN001
        try:
            await asyncio.Event().wait()
        finally:
            collector._started = False  # type: ignore[attr-defined]

    collector._process_batch = AsyncMock(side_effect=slow_batch)  # type: ignore[assignment]

    await collector._process_loop()  # type: ignore[attr-defined]

    item = collector._queue.get_nowait()  # type: ignore[attr-defined]
    assert item["signature"] == "s1"
    assert "s1" in collector._processed_signatures  # type: ignore[attr-defined]
    assert collector.get_health().details["batch_timeouts"] == 1
    assert collector.get_health().details["requeued_batches"] == 1


@pytest.mark.asyncio
async def test_process_loop_requeues_batch_after_discovery_persist_failure(
    mock_deps,
) -> None:
    """DB discovery-log failures bubble to the loop so the batch is retried."""
    ws, rpc, slots, pipeline, config = mock_deps
    config.POOL_DISCOVERY_BATCH_SIZE = 1
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)
    collector._started = True  # type: ignore[attr-defined]
    collector._processed_signatures["sigV"] = datetime.now(timezone.utc)  # type: ignore[attr-defined]
    now = datetime.now(timezone.utc)
    await collector._queue.put(
        {
            "signature": "sigV",
            "slot": 1,
            "timestamp": now,
            "program_id": collector._default_program_id,
        }
    )  # type: ignore[attr-defined]
    valid = DiscoveredPoolEnhanced(
        pool_id="pool_valid",
        program_id=collector._default_program_id,  # type: ignore[attr-defined]
        init_tx="sigV",
        open_slot=1,
        open_time=now,
        discovered_at=now,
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
        validation_status=PoolValidationStatus.VALID,
    )
    collector._process_one = AsyncMock(return_value=valid)  # type: ignore[assignment]
    collector._auto_insert_pools = AsyncMock(return_value=None)  # type: ignore[assignment]
    pipeline.store_discovered_pools.side_effect = RuntimeError("db down")

    async def stop_after_error(_seconds):  # noqa: ANN001
        collector._started = False  # type: ignore[attr-defined]

    with patch(
        "helios.collectors.pool_discovery_enhanced.asyncio.sleep", stop_after_error
    ):
        await collector._process_loop()  # type: ignore[attr-defined]

    item = collector._queue.get_nowait()  # type: ignore[attr-defined]
    assert item["signature"] == "sigV"
    assert "sigV" in collector._processed_signatures  # type: ignore[attr-defined]
    collector._auto_insert_pools.assert_not_awaited()
    assert collector.get_health().details["process_loop_failures"] == 1
    assert collector.get_health().details["requeued_batches"] == 1


@pytest.mark.asyncio
async def test_process_loop_requeues_batch_when_discovery_persist_returns_zero(
    mock_deps,
) -> None:
    """The production DAL returns 0 on write failure, so zero-count writes retry."""
    ws, rpc, slots, pipeline, config = mock_deps
    config.POOL_DISCOVERY_BATCH_SIZE = 1
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)
    collector._started = True  # type: ignore[attr-defined]
    now = datetime.now(timezone.utc)
    await collector._queue.put(
        {
            "signature": "sigZ",
            "slot": 1,
            "timestamp": now,
            "program_id": collector._default_program_id,
        }
    )  # type: ignore[attr-defined]
    valid = DiscoveredPoolEnhanced(
        pool_id="pool_zero",
        program_id=collector._default_program_id,  # type: ignore[attr-defined]
        init_tx="sigZ",
        open_slot=1,
        open_time=now,
        discovered_at=now,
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
        validation_status=PoolValidationStatus.VALID,
    )
    collector._process_one = AsyncMock(return_value=valid)  # type: ignore[assignment]
    collector._auto_insert_pools = AsyncMock(return_value=None)  # type: ignore[assignment]
    pipeline.store_discovered_pools.side_effect = None
    pipeline.store_discovered_pools.return_value = 0

    async def stop_after_error(_seconds):  # noqa: ANN001
        collector._started = False  # type: ignore[attr-defined]

    with patch(
        "helios.collectors.pool_discovery_enhanced.asyncio.sleep", stop_after_error
    ):
        await collector._process_loop()  # type: ignore[attr-defined]

    item = collector._queue.get_nowait()  # type: ignore[attr-defined]
    assert item["signature"] == "sigZ"
    collector._auto_insert_pools.assert_not_awaited()
    assert collector.get_health().details["process_loop_failures"] == 1
    assert collector.get_health().details["requeued_batches"] == 1


@pytest.mark.asyncio
async def test_process_loop_requeues_batch_after_auto_insert_failure(mock_deps) -> None:
    """A discovery-log write is not enough if the pool registry insert fails."""
    ws, rpc, slots, pipeline, config = mock_deps
    config.POOL_DISCOVERY_BATCH_SIZE = 1
    config.POOL_DISCOVERY_AUTO_INSERT = True
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)
    collector._started = True  # type: ignore[attr-defined]
    now = datetime.now(timezone.utc)
    await collector._queue.put(
        {
            "signature": "sigA",
            "slot": 1,
            "timestamp": now,
            "program_id": collector._default_program_id,
        }
    )  # type: ignore[attr-defined]
    valid = DiscoveredPoolEnhanced(
        pool_id="pool_auto_insert",
        program_id=collector._default_program_id,  # type: ignore[attr-defined]
        init_tx="sigA",
        open_slot=1,
        open_time=now,
        discovered_at=now,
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
        validation_status=PoolValidationStatus.VALID,
    )
    collector._process_one = AsyncMock(return_value=valid)  # type: ignore[assignment]
    pipeline.store_pool.side_effect = RuntimeError("pool insert down")

    async def stop_after_error(_seconds):  # noqa: ANN001
        collector._started = False  # type: ignore[attr-defined]

    with patch(
        "helios.collectors.pool_discovery_enhanced.asyncio.sleep", stop_after_error
    ):
        await collector._process_loop()  # type: ignore[attr-defined]

    item = collector._queue.get_nowait()  # type: ignore[attr-defined]
    assert item["signature"] == "sigA"
    assert collector.get_health().details["auto_insert_failures"] == 1
    assert collector.get_health().details["process_loop_failures"] == 1
    assert collector.get_health().details["requeued_batches"] == 1


@pytest.mark.asyncio
async def test_process_batch_persists_all_pools_and_auto_inserts_only_valid(
    mock_deps,
    monkeypatch,
) -> None:
    """Batch processing persists all discovered pools but only auto-inserts VALID ones."""
    ws, rpc, slots, pipeline, config = mock_deps
    config.POOL_DISCOVERY_AUTO_INSERT = True
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)
    to_thread_calls = []

    async def _record_to_thread(func, /, *args, **kwargs):
        to_thread_calls.append(func)
        return func(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", _record_to_thread)

    now = datetime.now(timezone.utc)
    valid = DiscoveredPoolEnhanced(
        pool_id="pool_valid",
        program_id="prog",
        init_tx="sigV",
        open_slot=1,
        open_time=now,
        discovered_at=now,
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
        validation_status=PoolValidationStatus.VALID,
    )
    invalid = DiscoveredPoolEnhanced(
        pool_id="pool_invalid",
        program_id="prog",
        init_tx="sigI",
        open_slot=2,
        open_time=now,
        discovered_at=now,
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
        validation_status=PoolValidationStatus.ERROR,
    )

    collector._process_one = AsyncMock(  # type: ignore[assignment]
        side_effect=[valid, invalid, None]
    )
    collector._auto_insert_pools = AsyncMock(return_value=None)  # type: ignore[assignment]

    batch = [
        {
            "signature": "sigV",
            "slot": 1,
            "timestamp": now,
            "program_id": collector._default_program_id,
        },  # type: ignore[attr-defined]
        {
            "signature": "sigI",
            "slot": 2,
            "timestamp": now,
            "program_id": collector._default_program_id,
        },  # type: ignore[attr-defined]
        {
            "signature": "sigN",
            "slot": 3,
            "timestamp": now,
            "program_id": collector._default_program_id,
        },  # type: ignore[attr-defined]
    ]
    await collector._process_batch(batch)  # type: ignore[attr-defined]

    pipeline.store_discovered_pools.assert_called_once()
    assert pipeline.store_discovered_pools in to_thread_calls
    persisted = pipeline.store_discovered_pools.call_args.args[0]
    assert [p.pool_id for p in persisted] == ["pool_valid", "pool_invalid"]

    collector._auto_insert_pools.assert_awaited_once_with([valid])


@pytest.mark.asyncio
async def test_process_batch_does_not_auto_insert_ambiguous_dual_quote_pool_in_dual_write_mode(
    mock_deps,
) -> None:
    """Dual-write should fail closed before ambiguous quote-like pools reach auto-insert."""
    ws, rpc, slots, pipeline, config = mock_deps
    config.POOL_DISCOVERY_AUTO_INSERT = True
    config.POOL_ROLE_DUAL_WRITE_ENABLED = True
    config.TOKEN_AGE_USE_RESOLVED_RISK_MINT = False
    config.QUOTE_TOKEN_ADDRESSES = (WSOL_MINT_ADDRESS, USD1_MINT_ADDRESS)
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)
    collector._auto_insert_pools = AsyncMock(return_value=None)  # type: ignore[assignment]

    now = datetime.now(timezone.utc)
    ambiguous = DiscoveredPoolEnhanced(
        pool_id="pool_ambiguous",
        program_id="prog",
        init_tx="sigA",
        open_slot=1,
        open_time=now,
        discovered_at=now,
        base_mint=WSOL_MINT_ADDRESS,
        quote_mint=USD1_MINT_ADDRESS,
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
    collector.parser.parse_transaction = AsyncMock(
        return_value=MagicMock(success=True, pool=ambiguous)
    )

    batch = [
        {
            "signature": "sigA",
            "slot": 1,
            "timestamp": now,
            "program_id": collector._default_program_id,
        }
    ]
    await collector._process_batch(batch)  # type: ignore[attr-defined]

    pipeline.store_discovered_pools.assert_called_once()
    persisted = pipeline.store_discovered_pools.call_args.args[0]
    assert len(persisted) == 1
    assert persisted[0].validation_status == PoolValidationStatus.INVALID_TRANSACTION
    collector._auto_insert_pools.assert_not_awaited()


@pytest.mark.asyncio
async def test_verify_age_background_marks_potentially_established_when_old(
    mock_deps,
) -> None:
    """When gating enabled and classification is OLD, set potentially_established=true."""
    ws, rpc, slots, pipeline, config = mock_deps
    config.TOKEN_AGE_GATING_ENABLED = True
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)

    now = datetime.now(timezone.utc)
    pool = DiscoveredPoolEnhanced(
        pool_id="pool_old",
        program_id="prog",
        init_tx="sig",
        open_slot=1,
        open_time=now,
        discovered_at=now,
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
        validation_status=PoolValidationStatus.VALID,
    )

    collector._age = MagicMock()
    collector._age.verify_age_for_pool = AsyncMock(  # type: ignore[assignment]
        return_value=SimpleNamespace(classification=TokenAge.OLD)
    )

    await collector._verify_age_background(pool)  # type: ignore[attr-defined]

    pipeline.update_pool_potentially_established.assert_called_once_with(
        "pool_old", True
    )
    pipeline.update_pool_status.assert_not_called()


@pytest.mark.asyncio
async def test_verify_age_background_uses_resolved_risky_token_when_enabled(
    mock_deps,
) -> None:
    """Resolved-risk mode should classify the memecoin side, not the WSOL base side."""
    ws, rpc, slots, pipeline, config = mock_deps
    config.TOKEN_AGE_GATING_ENABLED = True
    config.TOKEN_AGE_USE_RESOLVED_RISK_MINT = True
    config.QUOTE_TOKEN_ADDRESSES = (WSOL_MINT_ADDRESS,)
    collector = EnhancedPoolDiscoveryCollector(ws, rpc, slots, pipeline, config, None)

    old_epoch = int((datetime.now(timezone.utc) - timedelta(days=30)).timestamp())
    recent_epoch = int((datetime.now(timezone.utc) - timedelta(hours=1)).timestamp())

    def get_cached_age(mint: str):  # noqa: ANN001
        if mint == "TokenMain111":
            return old_epoch
        if mint == WSOL_MINT_ADDRESS:
            return recent_epoch
        return None

    pipeline.get_cached_token_age.side_effect = get_cached_age
    pipeline.get_pipeline_state_value.return_value = None
    pipeline.set_pipeline_state_value.return_value = None
    collector._age = TokenAgeVerifier(rpc, pipeline, config)

    now = datetime.now(timezone.utc)
    pool = DiscoveredPoolEnhanced(
        pool_id="pool_inverted_old",
        program_id="prog",
        init_tx="sig",
        open_slot=1,
        open_time=now,
        discovered_at=now,
        base_mint=WSOL_MINT_ADDRESS,
        quote_mint="TokenMain111",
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
        validation_status=PoolValidationStatus.VALID,
    )

    await collector._verify_age_background(pool)  # type: ignore[attr-defined]

    pipeline.update_pool_potentially_established.assert_called_once_with(
        "pool_inverted_old", True
    )
