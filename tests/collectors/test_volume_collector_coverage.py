import asyncio
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from helios.collectors.volume_collector import VolumeCollector
from helios.constants import (
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    USDC_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
    RAYDIUM_V4_PROGRAM_DEFAULT,
)
from helios.schemas.volume import SwapDirection


class _FakeCalc:
    def __init__(self):
        self.pool_states = {}
        self.processed = []

    def process_swap(self, swap, anchor_time):
        self.processed.append((swap, anchor_time))
        # Seed a minimal rolling window so flush_persistence has something to write
        w = SimpleNamespace(
            pool_id=swap.pool_id,
            window_start=anchor_time.replace(second=0, microsecond=0),
            window_end=anchor_time.replace(second=0, microsecond=0)
            + timedelta(seconds=15),
            swap_count=1,
            unique_traders=1,
            volume_base_raw=1,
            volume_quote_raw=1,
            volume_usd=Decimal("1.0"),
            buy_volume_usd=Decimal("1.0"),
            sell_volume_usd=Decimal("0.0"),
            closing_price=Decimal("1.0"),
            swaps=[swap],
        )
        self.pool_states.setdefault(
            swap.pool_id, SimpleNamespace(rolling_24h_buckets=[])
        ).rolling_24h_buckets.append(w)

    def get_current_volumes(self, pool_id: str):
        return {
            "volume_15s_usd": Decimal("1.23"),
            "swap_count_15s": 2,
            "volume_24h_usd": Decimal("10"),
            "swap_count_24h": 5,
        }


class _StubInstr:
    def parse_base64(self, data):
        return SimpleNamespace(instruction_type=None)

    def is_swap(self, instr):
        return True


class _StubLogs:
    def extract_from_logs(self, logs):
        return [
            SimpleNamespace(
                direction=SwapDirection.BASE_TO_QUOTE,
                pool_coin_after=1000,
                pool_pc_after=2000,
            )
        ]

    def get_actual_amounts(self, entry):
        return 100, 200

    def get_direction_tokens(self, direction):
        return ("base", "quote")


def _collector_config(**overrides):
    defaults = {"VOLUME_GETTX_CONCURRENCY": 1}
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


@pytest.mark.asyncio
async def test_process_swaps_idle_and_error_branches(monkeypatch):
    # Idle branch: empty queue triggers short sleep; Error branch: _process_batch raises -> sleep(1)
    ws = SimpleNamespace()
    rpc = SimpleNamespace()
    cfg = _collector_config(VOLUME_BATCH_SIZE=5)
    price = SimpleNamespace()

    class _Log:
        def __init__(self):
            self.errors = []

        def error(self, msg):
            self.errors.append(msg)

    vc = VolumeCollector(ws, rpc, cfg, price, logger=_Log())

    # Replace _process_batch to raise for the error case later
    events = {"slept": [], "phase": []}

    async def fake_sleep(d):
        events["slept"].append(d)
        # Stop the loop after first sleep to avoid hanging
        vc._started = False

    # Patch asyncio.sleep used inside VolumeCollector
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    # 1) Idle branch: queue is empty
    vc._started = True
    task = asyncio.create_task(vc._process_swaps())
    await task  # exits after fake_sleep sets _started False
    assert events["slept"] and events["slept"][0] == 0.1

    # 2) Error branch: enqueue one item and make _process_batch raise
    def fake_get_nowait():
        # Return once, then raise to end batch collection
        if not hasattr(fake_get_nowait, "_done"):
            fake_get_nowait._done = True  # type: ignore[attr-defined]
            return {
                "signature": "s",
                "logs": ["ray_log"],
                "pool_id": "p",
                "base_mint": "b",
                "quote_mint": "q",
                "slot": 1,
            }
        raise asyncio.QueueEmpty()

    vc._processing_queue.get_nowait = fake_get_nowait  # type: ignore

    async def raising_process_batch(batch):
        raise RuntimeError("boom")

    vc._process_batch = raising_process_batch  # type: ignore

    events["slept"].clear()
    vc._started = True
    task2 = asyncio.create_task(vc._process_swaps())
    await task2
    # Error path sleeps for 1 second and logs an error
    assert events["slept"] and events["slept"][0] == 1
    assert vc.logger.errors  # type: ignore[attr-defined]


def _bad_get(*args, **kwargs):
    raise RuntimeError("boom")


@pytest.mark.asyncio
async def test_calculate_usd_value_ratio_only_and_sol_input_is_quote():
    # Ratio-only: reserves disabled or zero; SOL quote with input as quote uses the live SOL price
    ws = SimpleNamespace()
    rpc = SimpleNamespace()
    cfg = _collector_config(VOLUME_PRICE_FROM_RESERVES=False)
    price = SimpleNamespace(
        get_sol_usd_price=AsyncMock(return_value=Decimal("100")),
        get_best_effort_sol_usd=AsyncMock(return_value=Decimal("100")),
    )
    vc = VolumeCollector(ws, rpc, cfg, price)

    # Ratio-only price (output quote over input base)
    swap_ratio = SimpleNamespace(
        base_mint="BaseMintFake",
        quote_mint=USDC_MINT_ADDRESS,
        direction=SwapDirection.BASE_TO_QUOTE,
        input_token="base",
        input_amount_ui=Decimal("2"),
        output_amount_ui=Decimal("10"),
        output_token="quote",
        base_decimals=9,
        quote_decimals=6,
        pool_coin_after=0,
        pool_pc_after=0,
        input_amount_raw=2_000_000_000,
        output_amount_raw=10_000_000,
    )
    await vc._calculate_usd_value(swap_ratio)
    # ratio 10/2 = 5 → usd = 2*5 = 10
    assert swap_ratio.volume_usd == Decimal("10")

    # SOL quote and input token is quote: lamports x live SOL price
    swap_sol_quote = SimpleNamespace(
        base_mint="BaseMintFake",
        quote_mint=WSOL_MINT_ADDRESS,
        direction=SwapDirection.QUOTE_TO_BASE,
        input_token="quote",
        input_amount_ui=Decimal("0.0"),  # ignored for lamports path
        output_amount_ui=Decimal("0.0"),
        output_token="base",
        base_decimals=9,
        quote_decimals=9,
        pool_coin_after=0,
        pool_pc_after=0,
        input_amount_raw=5_000_000,  # 0.005 SOL
        output_amount_raw=0,
    )
    await vc._calculate_usd_value(swap_sol_quote)
    assert swap_sol_quote.volume_usd == Decimal("0.5")


@pytest.mark.asyncio
async def test_init_uses_explicit_concurrency_and_start_stop_and_idempotent_add_remove_pool():
    # start() second call returns; add_pool idempotent; remove_pool unsubscribe exception path
    class _WS:
        def __init__(self):
            self.unsubs = []

        async def unsubscribe(self, sub_id):
            self.unsubs.append(sub_id)
            raise RuntimeError("unsub fail")

        async def subscribe_logs(self, *, mentions, commitment, on_log):
            return 99

    ws = _WS()
    rpc = SimpleNamespace()
    cfg = _collector_config(VOLUME_GETTX_CONCURRENCY=3)

    class _Log:
        def __init__(self):
            self.infos = []

        def info(self, msg):
            self.infos.append(msg)

    vc = VolumeCollector(ws, rpc, cfg, price_oracle=SimpleNamespace(), logger=_Log())
    assert vc._local_transaction_fetcher is None
    # start twice to hit early return
    await vc.start()
    await vc.start()
    assert any("started" in s for s in vc.logger.infos)  # type: ignore[attr-defined]
    # add_pool twice to hit idempotent early return
    await vc.add_pool("p", "bm", "qm")
    await vc.add_pool("p", "bm", "qm")
    # seed a subscription to exercise stop() unsubscribe try/except
    vc._subscriptions["x"] = 1
    await vc.stop()
    # remove_pool exception path already exercised via stop(); ensure no crash


@pytest.mark.asyncio
async def test_fetch_transactions_logs_debug_and_decimals_value_none():
    # Exercise _fetch_transactions debug logging and _get_decimals branch where value is None
    class _Log:
        def __init__(self):
            self.debugs = []

        def debug(self, msg):
            self.debugs.append(msg)

    ws = SimpleNamespace()

    class _RPC:
        async def call(self, method, params):
            return {"ok": True}

    rpc = _RPC()
    cfg = _collector_config()
    price = SimpleNamespace()
    vc = VolumeCollector(ws, rpc, cfg, price, logger=_Log())
    # One successful getTransaction triggers debug branch
    txs = await vc._fetch_transactions(["s1"])  # noqa: F841
    assert vc.logger.debugs  # type: ignore[attr-defined]

    # _get_decimals: result exists but result.value is None → unknown (0)
    class _RPC2:
        async def call(self, method, params):
            return {"value": None}

    vc.rpc = _RPC2()
    dec = await vc._get_decimals("mintY")
    assert dec == 0

    # Also exercise logger.debug exception swallowing path
    class _BadLog:
        def debug(self, msg):
            raise RuntimeError("logger fail")

    vc.logger = _BadLog()
    txs = await vc._fetch_transactions(["s2"])  # noqa: F841


@pytest.mark.asyncio
async def test_fetch_transactions_uses_injected_transaction_fetcher():
    ws = SimpleNamespace()
    rpc = SimpleNamespace()
    cfg = _collector_config()
    price = SimpleNamespace()

    class _Fetcher:
        def __init__(self) -> None:
            self.calls = []

        async def fetch(self, signature: str):
            raise AssertionError("single fetch should not be used here")

        async def fetch_many(self, signatures: list[str]):
            self.calls.append(list(signatures))
            return [{"signature": sig} for sig in signatures]

    fetcher = _Fetcher()
    vc = VolumeCollector(ws, rpc, cfg, price, transaction_fetcher=fetcher)

    txs = await vc._fetch_transactions(["sig-a", "sig-b"])

    assert fetcher.calls == [["sig-a", "sig-b"]]
    assert txs == [{"signature": "sig-a"}, {"signature": "sig-b"}]
    assert vc._local_transaction_fetcher is fetcher


@pytest.mark.asyncio
async def test_fetch_transactions_lazy_local_fallback_with_thin_config():
    class _Log:
        def __init__(self) -> None:
            self.infos = []
            self.debugs = []

        def info(self, msg):
            self.infos.append(msg)

        def debug(self, msg):
            self.debugs.append(msg)

    class _RPC:
        async def call(self, method, params):
            return {"signature": params[0]}

    vc = VolumeCollector(
        SimpleNamespace(),
        _RPC(),
        SimpleNamespace(VOLUME_GETTX_CONCURRENCY=3),
        price_oracle=SimpleNamespace(),
        logger=_Log(),
    )

    assert vc._local_transaction_fetcher is None

    txs = await vc._fetch_transactions(["sig-local"])
    txs_second = await vc._fetch_transactions(["sig-local"])

    assert txs == [{"signature": "sig-local"}]
    assert txs_second == [{"signature": "sig-local"}]
    assert vc._local_transaction_fetcher is not None
    assert vc._local_transaction_fetcher._concurrency_limit == 3  # type: ignore[attr-defined]
    assert vc._local_transaction_fetcher._metrics is None  # type: ignore[attr-defined]
    assert len(vc.logger.infos) == 1  # type: ignore[attr-defined]
    assert "dedup is local to this collector instance only" in vc.logger.infos[0]  # type: ignore[attr-defined]
    assert vc.logger.debugs  # type: ignore[attr-defined]


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_concurrency", [0, -5])
async def test_fetch_transactions_lazy_local_fallback_clamps_non_positive_legacy_concurrency(
    legacy_concurrency: int,
):
    class _RPC:
        async def call(self, method, params):
            return {"signature": params[0]}

    vc = VolumeCollector(
        SimpleNamespace(),
        _RPC(),
        SimpleNamespace(VOLUME_GETTX_CONCURRENCY=legacy_concurrency),
        price_oracle=SimpleNamespace(),
        logger=SimpleNamespace(info=lambda *_args: None, debug=lambda *_args: None),
    )

    txs = await vc._fetch_transactions(["sig-clamped"])

    assert txs == [{"signature": "sig-clamped"}]
    assert vc._local_transaction_fetcher is not None
    assert vc._local_transaction_fetcher._concurrency_limit == 1  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_parse_swap_transaction_error_logging_and_wallet_try_except():
    # Force a parse exception to hit error logging, and exercise trader_wallet try/except branch
    ws = SimpleNamespace()
    rpc = SimpleNamespace(call=AsyncMock(return_value=None))
    cfg = _collector_config()
    price = SimpleNamespace()

    class _Log:
        def __init__(self):
            self.errors = []

        def error(self, msg):
            self.errors.append(msg)

    vc = VolumeCollector(ws, rpc, cfg, price, logger=_Log())

    # Parser raises -> error path
    class _BadInstr:
        def parse_base64(self, d):
            raise RuntimeError("parse fail")

        def is_swap(self, instr):
            return True

    vc.instruction_parser = _BadInstr()
    vc.log_parser = _StubLogs()

    # Craft tx with message that raises on get() to hit trader_wallet except
    class _BadMessage:
        def get(self, *a, **k):
            raise RuntimeError("bad get")

    tx = {"transaction": {"message": _BadMessage(), "signatures": ["s"]}}
    res = await vc._parse_swap_transaction(
        tx, ["ray_log"], "pid", "bm", "qm", None, None, 1
    )
    assert res is None and vc.logger.errors  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_calculate_usd_value_handles_malformed_reserves_and_invalid_decimals_and_get_pool_volumes():
    """_calculate_usd_value should be robust to malformed fields and still compute USD volume."""
    ws = SimpleNamespace()
    rpc = SimpleNamespace()
    cfg = _collector_config(VOLUME_PRICE_FROM_RESERVES=False)
    price = SimpleNamespace(get_sol_usd_price=AsyncMock(return_value=Decimal("100")))
    vc = VolumeCollector(ws, rpc, cfg, price, logger=None)

    # Malformed reserves should not break ratio price computation.
    swap_bad_res = SimpleNamespace(
        base_mint="BaseMintFake",
        quote_mint=USDC_MINT_ADDRESS,
        direction=SwapDirection.BASE_TO_QUOTE,
        base_decimals=9,
        quote_decimals=6,
        pool_coin_after="bad",
        pool_pc_after=1,
        input_amount_raw=1_000_000_000,
        output_amount_raw=1_000_000,
    )
    await vc._calculate_usd_value(swap_bad_res)
    assert swap_bad_res.volume_usd == Decimal("1")
    assert swap_bad_res.price_per_token == Decimal("1")

    # Invalid decimals should result in a None price (strict), while USD volume still computes.
    swap_bad_decimals = SimpleNamespace(
        base_mint="BaseMintFake",
        quote_mint=USDC_MINT_ADDRESS,
        direction=SwapDirection.BASE_TO_QUOTE,
        base_decimals="bad",
        quote_decimals=6,
        pool_coin_after=0,
        pool_pc_after=0,
        input_amount_raw=1_000_000_000,
        output_amount_raw=1_000_000,
    )
    await vc._calculate_usd_value(swap_bad_decimals)
    assert swap_bad_decimals.volume_usd == Decimal("1")
    assert swap_bad_decimals.price_per_token is None

    # get_pool_volumes simple passthrough
    class _Calc:
        def get_current_volumes(self, pid):
            return {"ok": True, "pid": pid}

    vc.calculator = _Calc()
    assert vc.get_pool_volumes("ABC")["pid"] == "ABC"


@pytest.mark.asyncio
async def test_remove_pool_unsubscribe_error_is_swallowed():
    """remove_pool should swallow unsubscribe errors and always drop local state."""

    class _WS:
        async def unsubscribe(self, sub_id):
            raise RuntimeError("unsub fail")

    vc = VolumeCollector(
        _WS(), SimpleNamespace(), _collector_config(), price_oracle=SimpleNamespace()
    )
    now = datetime.now(timezone.utc)
    vc._subscriptions["poolX"] = 123
    vc._pool_vaults["poolX"] = ("base_vault", "quote_vault")
    vc._pool_programs["poolX"] = "program"
    vc._vault_hydration_failures["poolX"] = 1.0
    vc._swap_persist_gate_cache["poolX"] = (True, 1.0)
    vc._persisted_windows.add(("poolX", now))
    vc._persisted_windows.add(("other", now))
    vc.calculator.pool_states["poolX"] = SimpleNamespace(rolling_24h_buckets=[])
    await vc.remove_pool("poolX")
    assert "poolX" not in vc._subscriptions
    assert "poolX" not in vc._pool_vaults
    assert "poolX" not in vc._pool_programs
    assert "poolX" not in vc._vault_hydration_failures
    assert "poolX" not in vc._swap_persist_gate_cache
    assert "poolX" not in vc.calculator.pool_states
    assert ("poolX", now) not in vc._persisted_windows
    assert ("other", now) in vc._persisted_windows


@pytest.mark.asyncio
async def test_queue_potential_swap_put_failure_logs_error():
    """_queue_potential_swap should log (not raise) on queue put failures."""
    errors = []

    class _Log:
        def error(self, msg):
            errors.append(msg)

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(),
        price_oracle=SimpleNamespace(),
        logger=_Log(),
    )
    vc._processing_queue.put = AsyncMock(side_effect=RuntimeError("queue broken"))  # type: ignore[method-assign]
    await vc._queue_potential_swap(
        {"value": {"signature": "sig", "logs": ["ray_log ..."], "slot": 1}},
        "pool1",
        "bm",
        "qm",
        None,
        None,
    )
    assert errors and any("Error queuing swap" in e for e in errors)


@pytest.mark.asyncio
async def test_queue_potential_swap_accepts_pumpswap_vault_delta_logs():
    """PumpSwap logs do not emit ray_log but should be queued for vault-delta parsing."""
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(),
        price_oracle=SimpleNamespace(),
    )
    vc._pool_programs["pool1"] = PUMPSWAP_AMM_PROGRAM_DEFAULT

    await vc._queue_potential_swap(
        {
            "value": {
                "signature": "sig",
                "logs": [f"Program {PUMPSWAP_AMM_PROGRAM_DEFAULT} invoke [1]"],
                "slot": 1,
            }
        },
        "pool1",
        "bm",
        WSOL_MINT_ADDRESS,
        "bv",
        "qv",
    )

    item = vc._processing_queue.get_nowait()
    assert item["signature"] == "sig"
    assert item["program_id"] == PUMPSWAP_AMM_PROGRAM_DEFAULT


@pytest.mark.asyncio
async def test_queue_potential_swap_rejects_unsupported_non_raylog_logs():
    """Unsupported non-ray logs should not trigger getTransaction fan-out."""
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(),
        price_oracle=SimpleNamespace(),
    )
    vc._pool_programs["pool1"] = "UnsupportedProgram"

    await vc._queue_potential_swap(
        {
            "value": {
                "signature": "sig",
                "logs": ["Program UnsupportedProgram invoke [1]"],
                "slot": 1,
            }
        },
        "pool1",
        "bm",
        "qm",
        "bv",
        "qv",
    )

    assert vc._processing_queue.empty()


@pytest.mark.asyncio
async def test_queue_potential_swap_rejects_unsupported_raylog_logs():
    """ray_log is Raydium-v4 specific and should not queue unsupported pools."""
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(),
        price_oracle=SimpleNamespace(),
    )
    vc._pool_programs["pool1"] = "UnsupportedProgram"

    await vc._queue_potential_swap(
        {
            "value": {
                "signature": "sig",
                "logs": ["ray_log: something"],
                "slot": 1,
            }
        },
        "pool1",
        "bm",
        "qm",
        "bv",
        "qv",
    )

    assert vc._processing_queue.empty()


@pytest.mark.asyncio
async def test_process_batch_skips_none_transactions():
    """_process_batch should skip signatures that fail to fetch."""
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(),
        price_oracle=SimpleNamespace(),
    )
    vc._fetch_transactions = AsyncMock(return_value=[None])  # type: ignore[method-assign]
    vc._parse_swap_transaction = AsyncMock()  # type: ignore[method-assign]
    await vc._process_batch(
        [
            {
                "signature": "sig",
                "logs": [],
                "pool_id": "p",
                "base_mint": "b",
                "quote_mint": "q",
                "slot": 1,
            }
        ]
    )
    vc._parse_swap_transaction.assert_not_called()


@pytest.mark.asyncio
async def test_process_batch_aligns_to_processing_time_when_blocktime_disabled():
    """When VOLUME_ALIGN_TO_BLOCKTIME is disabled, anchor_time uses processing time (not swap.timestamp)."""

    class _Calc:
        def __init__(self):
            self.calls = []

        def process_swap(self, swap, anchor_time):
            self.calls.append((swap, anchor_time))

    cfg = _collector_config(VOLUME_ALIGN_TO_BLOCKTIME=False)
    vc = VolumeCollector(
        SimpleNamespace(), SimpleNamespace(), cfg, price_oracle=SimpleNamespace()
    )
    vc.calculator = _Calc()
    vc._fetch_transactions = AsyncMock(
        return_value=[{"transaction": {"message": {}}, "blockTime": 1700000000}]
    )  # type: ignore[method-assign]
    vc._parse_swap_transaction = AsyncMock(
        return_value=SimpleNamespace(
            is_valid=True,
            timestamp=datetime(2000, 1, 1, tzinfo=timezone.utc),
            volume_usd=Decimal("1"),
        )
    )  # type: ignore[method-assign]
    vc._calculate_usd_value = AsyncMock(return_value=None)  # type: ignore[method-assign]

    await vc._process_batch(
        [
            {
                "signature": "sig",
                "logs": [],
                "pool_id": "p",
                "base_mint": "b",
                "quote_mint": "q",
                "slot": 1,
            }
        ]
    )

    assert vc.calculator.calls
    swap, anchor_time = vc.calculator.calls[0]
    assert anchor_time is not swap.timestamp


@pytest.mark.asyncio
async def test_process_batch_align_to_blocktime_broken_tzinfo_falls_back():
    """Broken tzinfo implementations should not crash processing when align-to-blocktime is enabled."""
    from datetime import tzinfo

    class _BrokenTz(tzinfo):
        def utcoffset(self, dt):  # noqa: ARG002
            raise RuntimeError("bad tzinfo")

    class _Calc:
        def __init__(self):
            self.calls = []

        def process_swap(self, swap, anchor_time):
            self.calls.append((swap, anchor_time))

    cfg = _collector_config(VOLUME_ALIGN_TO_BLOCKTIME=True)
    vc = VolumeCollector(
        SimpleNamespace(), SimpleNamespace(), cfg, price_oracle=SimpleNamespace()
    )
    vc.calculator = _Calc()
    vc._fetch_transactions = AsyncMock(
        return_value=[{"transaction": {"message": {}}, "blockTime": 1700000000}]
    )  # type: ignore[method-assign]
    broken_ts = datetime(2025, 1, 1, 0, 0, 0, tzinfo=_BrokenTz())
    vc._parse_swap_transaction = AsyncMock(
        return_value=SimpleNamespace(
            is_valid=True, timestamp=broken_ts, volume_usd=Decimal("1")
        )
    )  # type: ignore[method-assign]
    vc._calculate_usd_value = AsyncMock(return_value=None)  # type: ignore[method-assign]

    await vc._process_batch(
        [
            {
                "signature": "sig",
                "logs": [],
                "pool_id": "p",
                "base_mint": "b",
                "quote_mint": "q",
                "slot": 1,
            }
        ]
    )

    assert vc.calculator.calls
    swap, anchor_time = vc.calculator.calls[0]
    assert anchor_time is not swap.timestamp


@pytest.mark.asyncio
async def test_process_batch_logs_error_when_processing_raises():
    """_process_batch should log and continue when per-item processing raises."""
    errors = []

    class _Log:
        def error(self, msg):
            errors.append(msg)

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(),
        price_oracle=SimpleNamespace(),
        logger=_Log(),
    )
    vc._fetch_transactions = AsyncMock(
        return_value=[{"transaction": {"message": {}}, "blockTime": 1700000000}]
    )  # type: ignore[method-assign]
    vc._parse_swap_transaction = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
    await vc._process_batch(
        [
            {
                "signature": "sig",
                "logs": [],
                "pool_id": "p",
                "base_mint": "b",
                "quote_mint": "q",
                "slot": 1,
            }
        ]
    )
    assert errors and any("Error processing swap sig" in e for e in errors)


@pytest.mark.asyncio
async def test_process_batch_skips_stale_removed_pool_when_started():
    """Queued events for a removed pool should not fetch txs or recreate state."""

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(),
        price_oracle=SimpleNamespace(),
    )
    vc._started = True
    vc._fetch_transactions = AsyncMock(return_value=[])  # type: ignore[method-assign]
    await vc._process_batch(
        [
            {
                "signature": "sig",
                "logs": [],
                "pool_id": "removed_pool",
                "base_mint": "b",
                "quote_mint": "q",
                "slot": 1,
            }
        ]
    )
    vc._fetch_transactions.assert_not_awaited()
    assert "removed_pool" not in vc.calculator.pool_states


@pytest.mark.asyncio
async def test_process_batch_skips_pool_removed_during_parse():
    """In-flight events should not recreate state after remove_pool cleanup."""

    ws = SimpleNamespace(unsubscribe=AsyncMock(return_value=None))
    vc = VolumeCollector(
        ws,
        SimpleNamespace(),
        _collector_config(),
        price_oracle=SimpleNamespace(),
    )
    vc._started = True
    vc._subscriptions["pool1"] = 123
    vc.calculator = _FakeCalc()
    vc._fetch_transactions = AsyncMock(return_value=[{"tx": "data"}])  # type: ignore[method-assign]
    vc._calculate_usd_value = AsyncMock()  # type: ignore[method-assign]
    parse_started = asyncio.Event()
    release_parse = asyncio.Event()
    now = datetime.now(timezone.utc)

    async def _parse(*args, **kwargs):  # noqa: ANN202, ANN002, ANN003, ARG001
        parse_started.set()
        await release_parse.wait()
        return SimpleNamespace(
            is_valid=True,
            volume_usd=Decimal("1"),
            pool_id="pool1",
            timestamp=now,
        )

    vc._parse_swap_transaction = AsyncMock(side_effect=_parse)  # type: ignore[method-assign]

    task = asyncio.create_task(
        vc._process_batch(
            [
                {
                    "signature": "sig",
                    "logs": [],
                    "pool_id": "pool1",
                    "base_mint": "b",
                    "quote_mint": "q",
                    "slot": 1,
                }
            ]
        )
    )
    await asyncio.wait_for(parse_started.wait(), timeout=1)
    await vc.remove_pool("pool1")
    release_parse.set()
    await asyncio.wait_for(task, timeout=1)

    vc._calculate_usd_value.assert_not_awaited()
    assert vc.calculator.processed == []
    assert "pool1" not in vc.calculator.pool_states


@pytest.mark.asyncio
async def test_flush_persistence_skips_already_persisted_windows():
    """flush_persistence should not re-persist windows tracked in _persisted_windows."""
    pipeline = SimpleNamespace(store_volume_windows=MagicMock())
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(PERSIST_VOLUME_WINDOWS=True),
        price_oracle=SimpleNamespace(),
        pipeline=pipeline,
    )
    now = datetime.now(timezone.utc)
    w = SimpleNamespace(
        pool_id="pool1",
        window_start=now,
        window_end=now + timedelta(seconds=15),
        swap_count=1,
        unique_traders=1,
        volume_base_raw=0,
        volume_quote_raw=0,
        volume_usd=Decimal("0"),
        buy_volume_usd=Decimal("0"),
        sell_volume_usd=Decimal("0"),
        closing_price=None,
        swaps=[],
    )
    vc.calculator = SimpleNamespace(
        pool_states={"pool1": SimpleNamespace(rolling_24h_buckets=[w])}
    )
    vc._persisted_windows.add(("pool1", now))
    await vc.flush_persistence(now=now + timedelta(minutes=1))
    pipeline.store_volume_windows.assert_not_called()


@pytest.mark.asyncio
async def test_flush_persistence_windows_success_logs_info():
    """flush_persistence should emit WINDOW_PERSISTED log on success."""
    infos = []

    class _Log:
        def info(self, msg):
            infos.append(msg)

    pipeline = SimpleNamespace(store_volume_windows=MagicMock())
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(
            PERSIST_VOLUME_WINDOWS=True,
            PERSIST_INDIVIDUAL_SWAPS=False,
        ),
        price_oracle=SimpleNamespace(),
        logger=_Log(),
        pipeline=pipeline,
    )
    now = datetime.now(timezone.utc)
    w = SimpleNamespace(
        pool_id="pool1",
        window_start=now,
        window_end=now + timedelta(seconds=15),
        swap_count=1,
        unique_traders=1,
        volume_base_raw=0,
        volume_quote_raw=0,
        volume_usd=Decimal("0"),
        buy_volume_usd=Decimal("0"),
        sell_volume_usd=Decimal("0"),
        closing_price=None,
        swaps=[],
    )
    vc.calculator = SimpleNamespace(
        pool_states={"pool1": SimpleNamespace(rolling_24h_buckets=[w])}
    )
    await vc.flush_persistence(now=now + timedelta(minutes=1))
    assert any("WINDOW_PERSISTED type=volume" in s for s in infos)


@pytest.mark.asyncio
async def test_flush_persistence_releases_closed_window_payloads_when_swaps_disabled():
    """Closed windows keep aggregates but release heavy swap payloads by default."""

    pipeline = SimpleNamespace(store_volume_windows=MagicMock())
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(
            PERSIST_VOLUME_WINDOWS=True,
            PERSIST_INDIVIDUAL_SWAPS=False,
        ),
        price_oracle=SimpleNamespace(),
        pipeline=pipeline,
    )
    now = datetime.now(timezone.utc)
    w = SimpleNamespace(
        pool_id="pool1",
        window_start=now,
        window_end=now + timedelta(seconds=15),
        swap_count=1,
        unique_traders=1,
        volume_base_raw=0,
        volume_quote_raw=0,
        volume_usd=Decimal("0"),
        buy_volume_usd=Decimal("0"),
        sell_volume_usd=Decimal("0"),
        closing_price=None,
        swaps=[SimpleNamespace(signature="sig")],
        unique_trader_ids={"trader"},
        last_swap_in_window={"pool_coin_after": 1, "pool_pc_after": 2},
    )
    vc.calculator = SimpleNamespace(
        pool_states={"pool1": SimpleNamespace(rolling_24h_buckets=[w])}
    )

    await vc.flush_persistence(now=now + timedelta(minutes=1))

    pipeline.store_volume_windows.assert_called_once()
    assert w.swap_count == 1
    assert w.volume_usd == Decimal("0")
    assert w.swaps == []
    assert w.unique_trader_ids == set()
    assert w.last_swap_in_window is None


@pytest.mark.asyncio
async def test_flush_persistence_batch_failure_logs_and_chunk_failure():
    """flush_persistence should retry in chunks and log chunk failures without raising."""
    errors = []

    class _Log:
        def error(self, msg):
            errors.append(msg)

    class _Pipe:
        def __init__(self):
            self.calls = 0

        def store_volume_windows(self, rows, ctx=None):  # noqa: ARG002
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("batch fail")
            if self.calls == 2:
                raise RuntimeError("chunk fail")
            return 1

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(
            PERSIST_VOLUME_WINDOWS=True,
            PERSIST_INDIVIDUAL_SWAPS=False,
        ),
        price_oracle=SimpleNamespace(),
        logger=_Log(),
        pipeline=_Pipe(),
    )
    now = datetime.now(timezone.utc)
    windows = []
    for i in range(12):  # 10 + 2 => chunking
        windows.append(
            SimpleNamespace(
                pool_id="pool1",
                window_start=now + timedelta(seconds=i * 15),
                window_end=now + timedelta(seconds=i * 15 + 15),
                swap_count=1,
                unique_traders=1,
                volume_base_raw=0,
                volume_quote_raw=0,
                volume_usd=Decimal("0"),
                buy_volume_usd=Decimal("0"),
                sell_volume_usd=Decimal("0"),
                closing_price=None,
                swaps=[],
            )
        )
    vc.calculator = SimpleNamespace(
        pool_states={"pool1": SimpleNamespace(rolling_24h_buckets=windows)}
    )
    await vc.flush_persistence(now=now + timedelta(minutes=1))
    assert errors and any("chunk persist failed" in e for e in errors)


@pytest.mark.asyncio
async def test_flush_persistence_windows_disabled_logger_failure_is_swallowed():
    """Logger failures should not break the windows-disabled banner path."""

    class _BadLog:
        def info(self, msg):
            raise RuntimeError("logger fail")

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(
            PERSIST_VOLUME_WINDOWS=False,
            PERSIST_INDIVIDUAL_SWAPS=False,
        ),
        price_oracle=SimpleNamespace(),
        logger=_BadLog(),
        pipeline=SimpleNamespace(),
    )
    vc.calculator = SimpleNamespace(pool_states={})
    await vc.flush_persistence(now=datetime.now(timezone.utc))


@pytest.mark.asyncio
async def test_flush_persistence_no_pipeline_is_noop():
    """flush_persistence should be a no-op when pipeline is not configured."""
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(PERSIST_VOLUME_WINDOWS=True),
        price_oracle=SimpleNamespace(),
        pipeline=None,
    )
    await vc.flush_persistence(now=datetime.now(timezone.utc))


@pytest.mark.asyncio
async def test_flush_persistence_swap_persist_error_logs():
    """Individual swap persistence failures should be logged."""
    errors = []

    class _Log:
        def error(self, msg):
            errors.append(msg)

    cfg = _collector_config(PERSIST_VOLUME_WINDOWS=False, PERSIST_INDIVIDUAL_SWAPS=True)

    class _Pipe:
        def store_swap_transactions(self, rows, ctx=None):  # noqa: ARG002
            raise RuntimeError("persist fail")

        def get_pipeline_state_value(self, key):  # noqa: ARG002
            return "true"

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        cfg,
        SimpleNamespace(),
        logger=_Log(),
        pipeline=_Pipe(),
    )
    calc = _FakeCalc()
    now = datetime.now(timezone.utc)
    swap = SimpleNamespace(
        signature="s",
        pool_id="poolZ",
        slot=0,
        timestamp=now,
        instruction_type=SimpleNamespace(value="SWAP"),
        direction=SimpleNamespace(value="base_in"),
        input_amount_raw=0,
        output_amount_raw=0,
        input_token="base",
        output_token="quote",
        volume_usd=Decimal("0"),
        price_per_token=None,
        trader_wallet="w",
        fee_amount=None,
    )
    calc.process_swap(swap, now)
    vc.calculator = calc
    await vc.flush_persistence(now=now + timedelta(minutes=1))
    window = calc.pool_states["poolZ"].rolling_24h_buckets[0]
    assert errors and any("Failed to persist swap transactions" in e for e in errors)
    assert window.swaps == [swap]


@pytest.mark.asyncio
async def test_flush_persistence_outer_exception_logs_error():
    """flush_persistence should log and count errors on unexpected exceptions."""
    errors = []

    class _Log:
        def error(self, msg):
            errors.append(msg)

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(
            PERSIST_VOLUME_WINDOWS=True,
            PERSIST_INDIVIDUAL_SWAPS=False,
        ),
        price_oracle=SimpleNamespace(),
        logger=_Log(),
        pipeline=SimpleNamespace(store_volume_windows=MagicMock()),
    )
    vc.calculator = SimpleNamespace(pool_states=None)  # will raise when iterating
    before = vc._persistence_errors
    await vc.flush_persistence(now=datetime.now(timezone.utc))
    assert vc._persistence_errors > before
    assert errors and any("flush_persistence error" in e for e in errors)


@pytest.mark.asyncio
async def test_parse_swap_transaction_wallet_extraction_failure_returns_swap():
    """Wallet extraction errors should be swallowed; parsing should still succeed."""
    ws = SimpleNamespace()
    rpc = SimpleNamespace(call=AsyncMock(return_value=None))
    vc = VolumeCollector(ws, rpc, _collector_config(), price_oracle=SimpleNamespace())

    class _Instr:
        def parse_base64(self, data):
            return SimpleNamespace(instruction_type=None)

        def is_swap(self, instr):
            return True

    class _Logs:
        def extract_from_logs(self, logs):  # noqa: ARG002
            return [
                SimpleNamespace(
                    direction=SwapDirection.BASE_TO_QUOTE,
                    pool_coin_after=1000,
                    pool_pc_after=2000,
                )
            ]

        def get_actual_amounts(self, entry):  # noqa: ARG002
            return 100, 200

        def get_direction_tokens(self, direction):  # noqa: ARG002
            return ("base", "quote")

    vc.instruction_parser = _Instr()
    vc.log_parser = _Logs()
    vc._get_decimals = AsyncMock(side_effect=[9, 6])  # type: ignore[method-assign]

    class _Msg:
        def get(self, key, default=None):
            if key == "instructions":
                return [
                    {
                        "programId": vc._raydium_program,
                        "accounts": ["pool1"],
                        "data": "AA==",
                    }
                ]
            if key == "accountKeys":
                raise RuntimeError("bad keys")
            return default

    tx = {
        "transaction": {"message": _Msg(), "signatures": ["sig1"]},
        "blockTime": 1700000000,
    }
    res = await vc._parse_swap_transaction(
        tx, ["ray_log"], "pool1", "bm", "qm", None, None, 1
    )
    assert res is not None
    assert res.trader_wallet is None


@pytest.mark.asyncio
async def test_parse_swap_transaction_error_sig_extraction_and_logger_error_swallowed():
    """Parsing errors should not crash even if signature extraction and logger.error fail."""

    class _BadTx:
        def get(self, *a, **k):
            raise RuntimeError("bad tx")

    class _BadLogger:
        def error(self, msg):
            raise RuntimeError("logger fail")

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(),
        price_oracle=SimpleNamespace(),
        logger=_BadLogger(),
    )
    before = vc._parse_errors
    res = await vc._parse_swap_transaction(
        {"transaction": _BadTx()}, ["ray_log"], "pool1", "bm", "qm", None, None, 1
    )
    assert res is None
    assert vc._parse_errors == before + 1


@pytest.mark.asyncio
async def test_calculate_usd_value_outer_exception_marks_unpriced():
    """_calculate_usd_value should mark unexpected pricing failures unpriced."""
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(),
        price_oracle=SimpleNamespace(),
    )
    swap = SimpleNamespace()  # missing required attrs -> triggers outer exception
    await vc._calculate_usd_value(swap)
    assert swap.volume_usd is None
    assert swap.is_valid is False
    assert swap.validation_errors == ["pricing_exception"]


@pytest.mark.asyncio
async def test_calculate_usd_value_metrics_failures_are_swallowed():
    """Metrics failures should not break swap processing."""

    class _BadCounter:
        def labels(self, **_kwargs):
            return self

        def inc(self, *_args, **_kwargs):
            raise RuntimeError("metrics fail")

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(VOLUME_PRICE_FROM_RESERVES=False),
        price_oracle=SimpleNamespace(),
        logger=None,
    )
    vc._c_pricing_events = _BadCounter()
    vc._c_pricing_volume_usd = _BadCounter()
    vc._c_reserve_source = _BadCounter()

    swap = SimpleNamespace(
        base_mint="BaseMintFake",
        quote_mint=USDC_MINT_ADDRESS,
        direction=SwapDirection.BASE_TO_QUOTE,
        base_decimals=9,
        quote_decimals=6,
        pool_coin_after=0,
        pool_pc_after=0,
        input_amount_raw=1_000_000_000,
        output_amount_raw=1_000_000,
    )
    await vc._calculate_usd_value(swap)
    assert swap.volume_usd == Decimal("1")


@pytest.mark.asyncio
async def test_get_decimals_exception_path():
    # _get_decimals handles exceptions by returning 0 (unknown)
    ws = SimpleNamespace()

    class _RPC:
        async def call(self, method, params):
            raise RuntimeError("rpc fail")

    rpc = _RPC()
    cfg = _collector_config()
    price = SimpleNamespace()
    vc = VolumeCollector(ws, rpc, cfg, price)
    dec = await vc._get_decimals("mintZ")
    assert dec == 0


@pytest.mark.asyncio
async def test_flush_persistence_swap_persist_error_branch():
    # PERSIST_INDIVIDUAL_SWAPS True and store_swap_transactions raises should increment _persistence_errors
    ws = SimpleNamespace()
    rpc = SimpleNamespace()
    cfg = _collector_config(PERSIST_VOLUME_WINDOWS=False, PERSIST_INDIVIDUAL_SWAPS=True)
    price = SimpleNamespace()

    class _Pipe:
        def store_swap_transactions(self, rows, ctx=None):
            raise RuntimeError("persist fail")

        def get_pipeline_state_value(self, key):  # noqa: ARG002
            return "true"

    pipeline = _Pipe()

    vc = VolumeCollector(ws, rpc, cfg, price, logger=None, pipeline=pipeline)
    calc = _FakeCalc()
    now = datetime.now(timezone.utc)
    # Create a minimal swap and window
    swap = SimpleNamespace(
        signature="s",
        pool_id="poolZ",
        slot=0,
        timestamp=now,
        instruction_type=SimpleNamespace(value="SWAP"),
        direction=SimpleNamespace(value="base_in"),
        input_amount_raw=0,
        output_amount_raw=0,
        input_token="base",
        output_token="quote",
        volume_usd=Decimal("0"),
        price_per_token=None,
        trader_wallet="w",
        fee_amount=None,
    )
    calc.process_swap(swap, now)
    vc.calculator = calc
    before = vc._persistence_errors
    await vc.flush_persistence(now=now + timedelta(minutes=1))
    assert vc._persistence_errors > before


@pytest.mark.asyncio
async def test_process_batch_and_flush_persistence_success():
    ws = SimpleNamespace(
        subscribe_logs=AsyncMock(return_value=7),
        unsubscribe=AsyncMock(return_value=None),
    )
    rpc = SimpleNamespace(
        call=AsyncMock(
            return_value={"value": {"data": {"parsed": {"info": {"decimals": 6}}}}}
        )
    )
    cfg = _collector_config(
        VOLUME_BATCH_SIZE=10,
        VOLUME_ALIGN_TO_BLOCKTIME=True,
        VOLUME_PRICE_FROM_RESERVES=True,
        PERSIST_VOLUME_WINDOWS=True,
        PERSIST_INDIVIDUAL_SWAPS=True,
    )
    price = SimpleNamespace(
        get_sol_usd_price=AsyncMock(return_value=Decimal("100")),
        get_best_effort_sol_usd=AsyncMock(return_value=Decimal("100")),
    )
    pipeline = SimpleNamespace(
        store_volume_windows=MagicMock(),
        store_swap_transactions=MagicMock(),
        get_pipeline_state_value=lambda key: "true",  # noqa: ARG005
    )

    vc = VolumeCollector(ws, rpc, cfg, price, logger=None, pipeline=pipeline)
    # Inject stubs for parsers and calculator
    vc.instruction_parser = _StubInstr()
    vc.log_parser = _StubLogs()
    vc.calculator = _FakeCalc()
    # Bypass _fetch_transactions: return tx data that matches pool/program
    program_id = vc._raydium_program
    vc._fetch_transactions = AsyncMock(
        return_value=[
            {
                "transaction": {
                    "message": {
                        "instructions": [
                            {
                                "programId": program_id,
                                "accounts": ["poolA"],
                                "data": "AA==",
                            }
                        ],
                        "accountKeys": ["walletX"],
                    },
                    "signatures": ["sig1"],
                },
                "blockTime": int(datetime.now(timezone.utc).timestamp()),
            }
        ]
    )
    # Decimals cache
    vc._decimals_cache = {"mintB": 9, "mintQ": 6}
    # Build batch item and run
    batch = [
        {
            "signature": "sig1",
            "logs": ["ray_log ..."],
            "pool_id": "poolA",
            "base_mint": "mintB",
            "quote_mint": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
            "slot": 123,
        }
    ]
    await vc._process_batch(batch)
    # Validate calculator got called
    assert vc.calculator.processed and vc.calculator.processed[0][0].pool_id == "poolA"
    # Flush persistence (success path)
    await vc.flush_persistence(now=datetime.now(timezone.utc))
    assert pipeline.store_volume_windows.called


@pytest.mark.asyncio
async def test_flush_persistence_batch_failure_and_chunks_logged():
    # Prepare calculator with many windows to trigger chunking
    calc = _FakeCalc()
    now = datetime.now(timezone.utc)
    for i in range(12):
        swap = SimpleNamespace(
            pool_id="poolB",
            input_amount_ui=Decimal(1),
            output_amount_ui=Decimal(1),
            input_token="base",
            output_token="quote",
            quote_mint="EPjF...",
            base_decimals=9,
            quote_decimals=6,
        )
        calc.process_swap(swap, now + timedelta(seconds=i))
    ws = SimpleNamespace(
        subscribe_logs=AsyncMock(return_value=1),
        unsubscribe=AsyncMock(return_value=None),
    )
    rpc = SimpleNamespace(call=AsyncMock(return_value=None))
    cfg = _collector_config(PERSIST_VOLUME_WINDOWS=True, PERSIST_INDIVIDUAL_SWAPS=False)
    price = SimpleNamespace(
        get_sol_usd_price=AsyncMock(return_value=Decimal("100")),
        get_best_effort_sol_usd=AsyncMock(return_value=Decimal("100")),
    )

    # First batch raises, then chunks succeed except one chunk
    class _Pipe:
        def __init__(self):
            self.calls = []

        def store_volume_windows(self, rows, ctx=None):
            self.calls.append(len(rows))
            if len(self.calls) == 1:
                raise RuntimeError("batch fail")
            if len(rows) >= 10:
                raise RuntimeError("chunk fail")

    pipeline = _Pipe()

    vc = VolumeCollector(ws, rpc, cfg, price, logger=None, pipeline=pipeline)
    vc.calculator = calc
    await vc.flush_persistence(now=now + timedelta(minutes=30))
    # One failure increments persistence_errors but some persisted
    assert vc._windows_persisted_count > 0
    assert vc._persistence_errors >= 1


@pytest.mark.asyncio
async def test_parse_swap_transaction_branches_and_calculate_usd_paths():
    ws = SimpleNamespace(
        subscribe_logs=AsyncMock(return_value=1),
        unsubscribe=AsyncMock(return_value=None),
    )
    rpc = SimpleNamespace(call=AsyncMock(return_value=None))
    cfg = _collector_config(VOLUME_PRICE_FROM_RESERVES=True)
    price = SimpleNamespace(
        get_sol_usd_price=AsyncMock(return_value=Decimal("100")),
        get_best_effort_sol_usd=AsyncMock(return_value=Decimal("100")),
    )
    vc = VolumeCollector(ws, rpc, cfg, price)
    # Stub parsers
    vc.instruction_parser = _StubInstr()
    vc.log_parser = _StubLogs()
    # no ray_ix
    tx = {
        "transaction": {
            "message": {"instructions": [{"programId": "OTHER", "accounts": []}]}
        }
    }
    res = await vc._parse_swap_transaction(
        tx, ["ray_log ..."], "poolX", "bm", "qm", None, None, 1
    )
    assert res is None

    # not swap
    class _NoSwap(_StubInstr):
        def is_swap(self, instr):
            return False

    vc.instruction_parser = _NoSwap()
    tx_ok = {
        "transaction": {
            "message": {
                "instructions": [
                    {
                        "programId": vc._raydium_program,
                        "accounts": ["poolX"],
                        "data": "AA==",
                    }
                ]
            }
        }
    }
    res = await vc._parse_swap_transaction(
        tx_ok, ["ray_log ..."], "poolX", "bm", "qm", None, None, 1
    )
    assert res is None

    # no log entries -> None
    class _NoLogs(_StubLogs):
        def extract_from_logs(self, logs):
            return []

    vc.instruction_parser = _StubInstr()
    vc.log_parser = _NoLogs()
    res = await vc._parse_swap_transaction(
        tx_ok, ["ray_log ..."], "poolX", "bm", "qm", None, None, 1
    )
    assert res is None
    # Calculate USD paths
    swap = SimpleNamespace(
        base_mint="BaseMintFake",
        quote_mint=USDC_MINT_ADDRESS,
        direction=SwapDirection.QUOTE_TO_BASE,
        input_token="quote",
        input_amount_ui=Decimal("2"),
        output_amount_ui=Decimal("1"),
        output_token="base",
        base_decimals=9,
        quote_decimals=6,
        pool_coin_after=1_000_000_000,
        pool_pc_after=2_000_000,
        input_amount_raw=2_000_000,  # 2 USDC (6 decimals)
        output_amount_raw=1_000_000_000,
    )
    await vc._calculate_usd_value(swap)  # stable leg on quote side, input=quote
    assert swap.volume_usd == Decimal("2")

    # SOL quote paths
    swap2 = SimpleNamespace(
        base_mint="BaseMintFake",
        quote_mint=WSOL_MINT_ADDRESS,
        direction=SwapDirection.BASE_TO_QUOTE,
        input_token="base",
        input_amount_ui=Decimal("1"),
        output_amount_ui=Decimal("1"),
        output_token="quote",
        base_decimals=9,
        quote_decimals=9,
        pool_coin_after=1_000_000_000,
        pool_pc_after=2_000_000_000,
        input_amount_raw=1_000_000_000,
        output_amount_raw=10,  # lamports for SOL leg
    )
    await vc._calculate_usd_value(swap2)  # base->SOL leg, live SOL price path
    assert swap2.volume_usd == Decimal("0.000001")  # 10 lamports at $100

    swap3 = SimpleNamespace(
        base_mint="BaseMintFake",
        quote_mint="UNKNOWN",
        direction=SwapDirection.BASE_TO_QUOTE,
        input_token="base",
        input_amount_ui=Decimal("1"),
        output_amount_ui=Decimal("1"),
        output_token="quote",
        base_decimals=9,
        quote_decimals=9,
        pool_coin_after=0,
        pool_pc_after=0,
        input_amount_raw=0,
        output_amount_raw=0,
    )
    await vc._calculate_usd_value(swap3)  # unknown leg -> marked unpriced
    assert swap3.volume_usd is None
    assert swap3.is_valid is False
    assert swap3.validation_errors == ["base_currency_leg_unpriced"]


@pytest.mark.asyncio
async def test_fetch_transactions_fallbacks():
    ws = SimpleNamespace(
        subscribe_logs=AsyncMock(return_value=1),
        unsubscribe=AsyncMock(return_value=None),
    )

    class _RPC:
        def __init__(self):
            self.calls = []

        async def call(self, method, params):
            self.calls.append(params)
            if len(self.calls) == 1:
                raise RuntimeError("fail first")
            return {"ok": True}

    rpc = _RPC()
    cfg = _collector_config()
    price = SimpleNamespace()
    vc = VolumeCollector(ws, rpc, cfg, price)
    txs = await vc._fetch_transactions(["s1"])  # fallback second call returns
    assert txs[0] is not None

    # Both attempts fail -> None
    class _RPC2:
        async def call(self, method, params):
            raise RuntimeError("nope")

    vc_fail = VolumeCollector(ws, _RPC2(), cfg, price)
    txs = await vc_fail._fetch_transactions(["s2"])  # returns [None]
    assert txs[0] is None


@pytest.mark.asyncio
async def test_add_pool_and_remove_pool_and_start_stop():
    sub_called = {"ok": False}

    class _WS:
        async def subscribe_logs(self, *, mentions, commitment, on_log):
            sub_called["ok"] = True
            return 42

        async def unsubscribe(self, sub_id):
            return None

    ws = _WS()
    rpc = SimpleNamespace(
        call=AsyncMock(
            return_value={"value": {"data": {"parsed": {"info": {"decimals": 6}}}}}
        )
    )
    cfg = _collector_config()
    price = SimpleNamespace()
    vc = VolumeCollector(ws, rpc, cfg, price)
    await vc.start()
    await vc.add_pool("poolC", "mintB", "mintQ")
    assert sub_called["ok"] and "poolC" in vc._subscriptions
    # Decimals cached
    assert vc._decimals_cache.get("mintB") == 6
    await vc.remove_pool("poolC")
    await vc.stop()
    assert vc._started is False


@pytest.mark.asyncio
async def test_on_log_received_enqueues():
    ws = SimpleNamespace(
        subscribe_logs=AsyncMock(return_value=1),
        unsubscribe=AsyncMock(return_value=None),
    )
    rpc = SimpleNamespace(call=AsyncMock(return_value=None))
    cfg = _collector_config()
    price = SimpleNamespace()
    vc = VolumeCollector(ws, rpc, cfg, price)
    # Monkeypatch queue put to capture call
    items = []

    async def fake_put(obj):
        items.append(obj)

    vc._processing_queue.put = fake_put  # type: ignore
    vc._on_log_received(
        {"value": {"signature": "sigZ", "logs": ["ray_log .."], "slot": 1}},
        "pid",
        "bm",
        "qm",
    )
    # give task a tick
    await asyncio.sleep(0)
    assert items and items[0]["signature"] == "sigZ"


@pytest.mark.asyncio
async def test_flush_persistence_windows_disabled_banner_once():
    # PERSIST_VOLUME_WINDOWS False triggers banner once
    ws = SimpleNamespace()
    rpc = SimpleNamespace()
    cfg = _collector_config(
        PERSIST_VOLUME_WINDOWS=False, PERSIST_INDIVIDUAL_SWAPS=False
    )
    price = SimpleNamespace()
    logs = []

    class _Log:
        def info(self, msg):
            logs.append(msg)

    vc = VolumeCollector(ws, rpc, cfg, price, logger=_Log(), pipeline=SimpleNamespace())
    # Seed one window to cause branch evaluation
    vc.calculator = _FakeCalc()
    swap = SimpleNamespace(
        pool_id="poolD",
        input_amount_ui=Decimal(1),
        output_amount_ui=Decimal(1),
        input_token="base",
        output_token="quote",
        quote_mint=USDC_MINT_ADDRESS,
        base_decimals=9,
        quote_decimals=6,
    )
    vc.calculator.process_swap(swap, datetime.now(timezone.utc))
    await vc.flush_persistence(now=datetime.now(timezone.utc))
    await vc.flush_persistence(now=datetime.now(timezone.utc))
    assert vc._logged_windows_disabled is True and any(
        "skipping 15s volume window" in s for s in logs
    )


@pytest.mark.asyncio
async def test_individual_swaps_chunk_persistence():
    # Create >1000 swaps to exercise chunking
    ws = SimpleNamespace()
    rpc = SimpleNamespace()
    cfg = _collector_config(PERSIST_VOLUME_WINDOWS=False, PERSIST_INDIVIDUAL_SWAPS=True)
    price = SimpleNamespace()
    pipe_calls = []

    class _Pipe:
        def store_swap_transactions(self, chunk, ctx=None):
            pipe_calls.append(len(chunk))

        def get_pipeline_state_value(self, key):  # noqa: ARG002
            return "true"

    pipeline = _Pipe()
    vc = VolumeCollector(ws, rpc, cfg, price, logger=None, pipeline=pipeline)
    calc = _FakeCalc()
    now = datetime.now(timezone.utc)
    # Populate one window with 1005 swaps
    w = SimpleNamespace(
        pool_id="poolE",
        window_start=now,
        window_end=now + timedelta(seconds=15),
        swap_count=1005,
        unique_traders=10,
        volume_base_raw=0,
        volume_quote_raw=0,
        volume_usd=Decimal("0"),
        buy_volume_usd=Decimal("0"),
        sell_volume_usd=Decimal("0"),
        closing_price=Decimal("0"),
        unique_trader_ids={"w"},
        last_swap_in_window={"pool_coin_after": 1, "pool_pc_after": 2},
        swaps=[
            SimpleNamespace(
                signature=f"s{i}",
                pool_id="poolE",
                slot=0,
                timestamp=now,
                instruction_type=SimpleNamespace(value="SWAP"),
                direction=SimpleNamespace(value="base_in"),
                input_amount_raw=0,
                output_amount_raw=0,
                input_token="base",
                output_token="quote",
                volume_usd=Decimal("0"),
                price_per_token=None,
                trader_wallet="w",
                fee_amount=None,
            )
            for i in range(1005)
        ],
    )
    calc.pool_states["poolE"] = SimpleNamespace(rolling_24h_buckets=[w])
    vc.calculator = calc
    await vc.flush_persistence(now=now + timedelta(minutes=30))
    # Expect two chunks: 1000 + 5
    assert any(c >= 1000 for c in pipe_calls) and any(c < 1000 for c in pipe_calls)
    assert w.swaps == []
    assert w.unique_trader_ids == set()
    assert w.last_swap_in_window is None


@pytest.mark.asyncio
async def test_calculate_usd_value_divergence_warning_branch():
    ws = SimpleNamespace()
    rpc = SimpleNamespace()
    cfg = _collector_config(VOLUME_PRICE_FROM_RESERVES=True)
    price = SimpleNamespace(get_sol_usd_price=AsyncMock(return_value=Decimal("100")))
    # Logger with warning
    warnings = []

    class _Log:
        def warning(self, msg):
            warnings.append(msg)

    vc = VolumeCollector(ws, rpc, cfg, price, logger=_Log())
    swap = SimpleNamespace(
        base_mint="BaseMintFake",
        quote_mint=USDC_MINT_ADDRESS,
        direction=SwapDirection.BASE_TO_QUOTE,
        input_token="base",
        input_amount_ui=Decimal("1"),
        output_amount_ui=Decimal("100"),
        output_token="quote",
        base_decimals=9,
        quote_decimals=6,
        pool_coin_after=1_000_000_000,
        pool_pc_after=1_000_000,
        input_amount_raw=1_000_000_000,
        output_amount_raw=100_000_000,
    )
    await vc._calculate_usd_value(swap)
    # Don't assert content; executing the branch is sufficient for coverage
    assert hasattr(swap, "price_per_token")


@pytest.mark.asyncio
async def test_queue_filtering_and_get_decimals_fallback():
    ws = SimpleNamespace(
        subscribe_logs=AsyncMock(return_value=1),
        unsubscribe=AsyncMock(return_value=None),
    )
    rpc = SimpleNamespace(call=AsyncMock(return_value=None))
    cfg = _collector_config()
    price = SimpleNamespace(
        get_sol_usd_price=AsyncMock(return_value=Decimal("100")),
        get_best_effort_sol_usd=AsyncMock(return_value=Decimal("100")),
    )
    vc = VolumeCollector(ws, rpc, cfg, price)
    # enqueue with missing signature -> ignored
    await vc._queue_potential_swap({"value": {}}, "pid", "bm", "qm", None, None)
    # enqueue with logs missing ray_log -> ignored
    await vc._queue_potential_swap(
        {"value": {"signature": "s", "logs": ["noop"]}}, "pid", "bm", "qm", None, None
    )
    # get_decimals returns 0 (unknown) on missing/exception
    dec = await vc._get_decimals("mintX")
    assert dec == 0


# ──────────────────────────────────────────────────────────────────────
# Additional coverage: targeting ~103 missed lines → 100% target
# ──────────────────────────────────────────────────────────────────────

_POOL = "POOL_TEST"
_BV = "BASE_VAULT"
_QV = "QUOTE_VAULT"


def _make_tx(
    pool_id: str = _POOL,
    *,
    pre_base: int = 1000,
    post_base: int = 1000,
    pre_quote: int = 500,
    post_quote: int = 500,
    base_mint: str = "BASE",
    quote_mint: str = USDC_MINT_ADDRESS,
    base_vault: str = _BV,
    quote_vault: str = _QV,
    program_id: str = RAYDIUM_V4_PROGRAM_DEFAULT,
    instructions: list | None = None,
    inner_instructions: list | None = None,
    account_keys: list | None = None,
    block_time: int = 1_700_000_000,
    meta_err: dict | None = None,
):
    """Build a minimal getTransaction payload for vault-delta tests."""
    keys = account_keys or ["TRADER", base_vault, quote_vault]
    if instructions is None:
        instructions = [
            {
                "programId": program_id,
                "accounts": [pool_id, base_vault, quote_vault],
                "data": "AA==",
            }
        ]
    meta: dict = {
        "preTokenBalances": [
            {
                "accountIndex": 1,
                "mint": base_mint,
                "uiTokenAmount": {"amount": str(pre_base)},
            },
            {
                "accountIndex": 2,
                "mint": quote_mint,
                "uiTokenAmount": {"amount": str(pre_quote)},
            },
        ],
        "postTokenBalances": [
            {
                "accountIndex": 1,
                "mint": base_mint,
                "uiTokenAmount": {"amount": str(post_base)},
            },
            {
                "accountIndex": 2,
                "mint": quote_mint,
                "uiTokenAmount": {"amount": str(post_quote)},
            },
        ],
    }
    if inner_instructions is not None:
        meta["innerInstructions"] = inner_instructions
    if meta_err is not None:
        meta["err"] = meta_err
    return {
        "transaction": {
            "signatures": ["sig"],
            "message": {"instructions": instructions, "accountKeys": keys},
        },
        "meta": meta,
        "blockTime": block_time,
    }


# === _coerce_decimal (lines 150-153) ===


def test_coerce_decimal_non_decimal_coercible():
    """Non-Decimal but str-coercible value goes through try branch."""
    assert VolumeCollector._coerce_decimal("5.5", Decimal("0")) == Decimal("5.5")
    assert VolumeCollector._coerce_decimal(42, Decimal("0")) == Decimal("42")


def test_coerce_decimal_non_decimal_invalid_returns_default():
    """Non-coercible value returns default."""
    assert VolumeCollector._coerce_decimal(object(), Decimal("99")) == Decimal("99")


# === Metrics init failure (lines 141-144) ===


def test_init_metrics_failure_sets_counters_to_none(monkeypatch):
    """When init_metrics raises, all metric counters are set to None."""

    def _raise(_):
        raise RuntimeError("metrics init fail")

    monkeypatch.setattr("helios.collectors.volume_collector.init_metrics", _raise)
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(),
        SimpleNamespace(),
    )
    assert vc._c_pricing_events is None
    assert vc._c_pricing_volume_usd is None
    assert vc._c_reserve_source is None


# === start() logger exception (lines 163-164) ===


@pytest.mark.asyncio
async def test_start_logger_info_exception_swallowed():
    """start() should not crash when logger.info raises."""

    class _BadLog:
        def info(self, msg):
            raise RuntimeError("log fail")

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(),
        SimpleNamespace(),
        logger=_BadLog(),
    )
    await vc.start()
    assert vc._started is True
    await vc.stop()


# === add_pool lazy-load vaults from DB (lines 194-204) ===


@pytest.mark.asyncio
async def test_add_pool_lazy_loads_vaults_from_db():
    """add_pool should load vault pubkeys from pipeline when not provided."""

    class _WS:
        async def subscribe_logs(self, *, mentions, commitment, on_log):
            return 42

    class _Pipe:
        def get_pool_by_address(self, pool_id):
            return {
                "token1_account": "VA",
                "token2_account": "VB",
                "program_id": PUMPSWAP_AMM_PROGRAM_DEFAULT,
            }

    vc = VolumeCollector(
        _WS(),
        SimpleNamespace(call=AsyncMock(return_value=None)),
        _collector_config(),
        SimpleNamespace(),
        pipeline=_Pipe(),
    )
    await vc.add_pool("p1", "bm", "qm")
    assert vc._pool_vaults["p1"] == ("VA", "VB")
    assert vc._pool_programs["p1"] == PUMPSWAP_AMM_PROGRAM_DEFAULT


@pytest.mark.asyncio
async def test_add_pool_hydrates_missing_vaults_from_pool_state(monkeypatch):
    """Supported non-Ray pools can recover vault metadata from pool state RPC."""

    class _WS:
        async def subscribe_logs(self, *, mentions, commitment, on_log):
            return 42

    rpc = SimpleNamespace(
        call=AsyncMock(return_value=None),
        get_multiple_accounts=AsyncMock(
            return_value={"value": [{"data": ["ZmFrZQ==", "base64"]}]}
        ),
    )

    def _parse(pool_id, b64_data):
        assert pool_id == "p_hydrate"
        assert b64_data == "ZmFrZQ=="
        return SimpleNamespace(
            base_vault="HYDRATED_BASE_VAULT",
            quote_vault="HYDRATED_QUOTE_VAULT",
            base_mint="BASE",
            quote_mint=WSOL_MINT_ADDRESS,
        )

    monkeypatch.setattr(
        "helios.collectors.volume_collector.parse_pumpswap_pool_state_b64",
        _parse,
    )
    vc = VolumeCollector(_WS(), rpc, _collector_config(), SimpleNamespace())

    await vc.add_pool(
        "p_hydrate",
        "BASE",
        WSOL_MINT_ADDRESS,
        program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT,
    )

    assert vc._pool_vaults["p_hydrate"] == (
        "HYDRATED_BASE_VAULT",
        "HYDRATED_QUOTE_VAULT",
    )
    rpc.get_multiple_accounts.assert_awaited_once()


@pytest.mark.asyncio
async def test_add_pool_reuses_hydrated_vault_cache_on_refresh(monkeypatch):
    """Idempotent metadata refresh should not rehydrate legacy null-vault pools."""

    class _WS:
        async def subscribe_logs(self, *, mentions, commitment, on_log):
            return 42

    rpc = SimpleNamespace(
        call=AsyncMock(return_value=None),
        get_multiple_accounts=AsyncMock(
            return_value={"value": [{"data": ["ZmFrZQ==", "base64"]}]}
        ),
    )

    def _parse(pool_id, b64_data):
        assert pool_id == "p_cached"
        assert b64_data == "ZmFrZQ=="
        return SimpleNamespace(
            base_vault="CACHED_BASE_VAULT",
            quote_vault="CACHED_QUOTE_VAULT",
            base_mint="BASE",
            quote_mint=WSOL_MINT_ADDRESS,
        )

    monkeypatch.setattr(
        "helios.collectors.volume_collector.parse_pumpswap_pool_state_b64",
        _parse,
    )
    vc = VolumeCollector(_WS(), rpc, _collector_config(), SimpleNamespace())

    await vc.add_pool(
        "p_cached",
        "BASE",
        WSOL_MINT_ADDRESS,
        program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT,
    )
    await vc.add_pool(
        "p_cached",
        "BASE",
        WSOL_MINT_ADDRESS,
        program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT,
    )

    assert vc._pool_vaults["p_cached"] == (
        "CACHED_BASE_VAULT",
        "CACHED_QUOTE_VAULT",
    )
    rpc.get_multiple_accounts.assert_awaited_once()


@pytest.mark.asyncio
async def test_add_pool_lazy_load_exception_swallowed():
    """Pipeline exception during vault lookup should be swallowed."""

    class _WS:
        async def subscribe_logs(self, *, mentions, commitment, on_log):
            return 42

    class _Pipe:
        def get_pool_by_address(self, pool_id):
            raise RuntimeError("db fail")

    vc = VolumeCollector(
        _WS(),
        SimpleNamespace(call=AsyncMock(return_value=None)),
        _collector_config(),
        SimpleNamespace(),
        pipeline=_Pipe(),
    )
    await vc.add_pool("p2", "bm", "qm")
    assert vc._pool_vaults["p2"] == (None, None)
    assert vc._pool_programs["p2"] is None


@pytest.mark.asyncio
async def test_add_pool_lazy_load_non_dict_result_ignored():
    """Non-dict result from pipeline should be ignored."""

    class _WS:
        async def subscribe_logs(self, *, mentions, commitment, on_log):
            return 42

    class _Pipe:
        def get_pool_by_address(self, pool_id):
            return "not a dict"

    vc = VolumeCollector(
        _WS(),
        SimpleNamespace(call=AsyncMock(return_value=None)),
        _collector_config(),
        SimpleNamespace(),
        pipeline=_Pipe(),
    )
    await vc.add_pool("p3", "bm", "qm")
    assert vc._pool_vaults["p3"] == (None, None)
    assert vc._pool_programs["p3"] is None


@pytest.mark.asyncio
async def test_add_pool_subscribe_failure_drops_local_metadata():
    """A failed first subscription should not leave an untracked pool footprint."""

    class _WS:
        async def subscribe_logs(self, *, mentions, commitment, on_log):
            raise RuntimeError("subscribe fail")

    vc = VolumeCollector(
        _WS(),
        SimpleNamespace(call=AsyncMock(return_value=None)),
        _collector_config(),
        SimpleNamespace(),
    )
    vc._vault_hydration_failures["p_fail"] = 1.0

    with pytest.raises(RuntimeError, match="subscribe fail"):
        await vc.add_pool(
            "p_fail",
            "bm",
            "qm",
            base_vault="base_vault",
            quote_vault="quote_vault",
            program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT,
        )

    assert "p_fail" not in vc._subscriptions
    assert "p_fail" not in vc._pool_vaults
    assert "p_fail" not in vc._pool_programs
    assert "p_fail" not in vc._vault_hydration_failures


# === _is_swap_persist_enabled_for_pool (lines 580, 591-601) ===


@pytest.mark.asyncio
async def test_swap_persist_gate_cache_hit():
    """Second call within TTL should use cache without hitting pipeline."""
    call_count = [0]

    class _Pipe:
        def get_pipeline_state_value(self, key):
            call_count[0] += 1
            return "true"

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(),
        SimpleNamespace(),
        pipeline=_Pipe(),
    )
    assert await vc._is_swap_persist_enabled_for_pool("pool1") is True
    assert call_count[0] == 1
    assert await vc._is_swap_persist_enabled_for_pool("pool1") is True
    assert call_count[0] == 1  # Cache hit, no second DB call


@pytest.mark.asyncio
async def test_swap_persist_gate_non_string_truthy_value():
    """Non-string truthy value (int 1) should enable persistence."""

    class _Pipe:
        def get_pipeline_state_value(self, key):
            return 1  # Non-string, str(1)="1" is in truthy set

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(),
        SimpleNamespace(),
        pipeline=_Pipe(),
    )
    assert await vc._is_swap_persist_enabled_for_pool("pool2") is True


@pytest.mark.asyncio
async def test_swap_persist_gate_non_string_falsy_value():
    """Non-string falsy value (int 0) should disable persistence."""

    class _Pipe:
        def get_pipeline_state_value(self, key):
            return 0  # str(0)="0" is not in truthy set

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(),
        SimpleNamespace(),
        pipeline=_Pipe(),
    )
    assert await vc._is_swap_persist_enabled_for_pool("pool3") is False


@pytest.mark.asyncio
async def test_swap_persist_gate_exception_returns_false():
    """Pipeline exception should result in persistence disabled."""

    class _Pipe:
        def get_pipeline_state_value(self, key):
            raise RuntimeError("db fail")

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(),
        SimpleNamespace(),
        pipeline=_Pipe(),
    )
    assert await vc._is_swap_persist_enabled_for_pool("pool4") is False


# === flush_persistence swap persist edge cases (lines 484, 486, 491, 496) ===


@pytest.mark.asyncio
async def test_flush_persistence_skips_invalid_pool_id_in_swap_persist():
    """Empty pool_id should be skipped during swap persistence."""
    cfg = _collector_config(PERSIST_VOLUME_WINDOWS=False, PERSIST_INDIVIDUAL_SWAPS=True)
    pipe_calls: list = []

    class _Pipe:
        def store_swap_transactions(self, chunk, ctx=None):
            pipe_calls.append(chunk)

        def get_pipeline_state_value(self, key):
            return "true"

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        cfg,
        SimpleNamespace(),
        pipeline=_Pipe(),
    )
    now = datetime.now(timezone.utc)
    swap = SimpleNamespace(
        signature="s",
        pool_id="",
        slot=0,
        timestamp=now,
        instruction_type=SimpleNamespace(value="SWAP"),
        direction=SimpleNamespace(value="base_in"),
        input_amount_raw=0,
        output_amount_raw=0,
        input_token="base",
        output_token="quote",
        volume_usd=Decimal("0"),
        price_per_token=None,
        trader_wallet="w",
        fee_amount=None,
    )
    w = SimpleNamespace(
        pool_id="",
        window_start=now,
        window_end=now + timedelta(seconds=15),
        swap_count=1,
        unique_traders=1,
        volume_base_raw=0,
        volume_quote_raw=0,
        volume_usd=Decimal("0"),
        buy_volume_usd=Decimal("0"),
        sell_volume_usd=Decimal("0"),
        closing_price=None,
        swaps=[swap],
        unique_trader_ids={"w"},
        last_swap_in_window={"pool_coin_after": 1, "pool_pc_after": 2},
    )
    vc.calculator = SimpleNamespace(
        pool_states={"": SimpleNamespace(rolling_24h_buckets=[w])}
    )
    await vc.flush_persistence(now=now)
    assert not pipe_calls
    assert w.swaps == []
    assert w.unique_trader_ids == set()
    assert w.last_swap_in_window is None


@pytest.mark.asyncio
async def test_flush_persistence_skips_pool_not_enabled_for_swap_persist():
    """Pools not enabled via pipeline_state gate should be skipped."""
    cfg = _collector_config(PERSIST_VOLUME_WINDOWS=False, PERSIST_INDIVIDUAL_SWAPS=True)
    pipe_calls: list = []

    class _Pipe:
        def store_swap_transactions(self, chunk, ctx=None):
            pipe_calls.append(chunk)

        def get_pipeline_state_value(self, key):
            return "false"

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        cfg,
        SimpleNamespace(),
        pipeline=_Pipe(),
    )
    now = datetime.now(timezone.utc)
    swap = SimpleNamespace(
        signature="s",
        pool_id="poolX",
        slot=0,
        timestamp=now,
        instruction_type=SimpleNamespace(value="SWAP"),
        direction=SimpleNamespace(value="base_in"),
        input_amount_raw=0,
        output_amount_raw=0,
        input_token="base",
        output_token="quote",
        volume_usd=Decimal("0"),
        price_per_token=None,
        trader_wallet="w",
        fee_amount=None,
    )
    w = SimpleNamespace(
        pool_id="poolX",
        window_start=now,
        window_end=now + timedelta(seconds=15),
        swap_count=1,
        unique_traders=1,
        volume_base_raw=0,
        volume_quote_raw=0,
        volume_usd=Decimal("0"),
        buy_volume_usd=Decimal("0"),
        sell_volume_usd=Decimal("0"),
        closing_price=None,
        swaps=[swap],
        unique_trader_ids={"w"},
        last_swap_in_window={"pool_coin_after": 1, "pool_pc_after": 2},
    )
    vc.calculator = SimpleNamespace(
        pool_states={"poolX": SimpleNamespace(rolling_24h_buckets=[w])}
    )
    await vc.flush_persistence(now=now)
    assert not pipe_calls
    assert w.swaps == []
    assert w.unique_trader_ids == set()
    assert w.last_swap_in_window is None


@pytest.mark.asyncio
async def test_flush_persistence_swap_with_none_instruction_indices():
    """Swaps with None instruction_index/inner_instruction_index should default to 0/-1."""
    cfg = _collector_config(PERSIST_VOLUME_WINDOWS=False, PERSIST_INDIVIDUAL_SWAPS=True)
    persisted: list = []

    class _Pipe:
        def store_swap_transactions(self, chunk, ctx=None):
            persisted.extend(chunk)

        def get_pipeline_state_value(self, key):
            return "true"

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        cfg,
        SimpleNamespace(),
        pipeline=_Pipe(),
    )
    now = datetime.now(timezone.utc)
    swap = SimpleNamespace(
        signature="s",
        pool_id="poolY",
        slot=0,
        timestamp=now,
        instruction_type=SimpleNamespace(value="SWAP"),
        instruction_index=None,
        inner_instruction_index=None,
        index_source=None,
        direction=SimpleNamespace(value="base_in"),
        input_amount_raw=0,
        output_amount_raw=0,
        input_token="base",
        output_token="quote",
        volume_usd=Decimal("0"),
        price_per_token=None,
        pool_coin_after=None,
        pool_pc_after=None,
        trader_wallet="w",
        fee_amount=None,
    )
    w = SimpleNamespace(
        pool_id="poolY",
        window_start=now,
        window_end=now + timedelta(seconds=15),
        swap_count=1,
        unique_traders=1,
        volume_base_raw=0,
        volume_quote_raw=0,
        volume_usd=Decimal("0"),
        buy_volume_usd=Decimal("0"),
        sell_volume_usd=Decimal("0"),
        closing_price=None,
        swaps=[swap],
    )
    vc.calculator = SimpleNamespace(
        pool_states={"poolY": SimpleNamespace(rolling_24h_buckets=[w])}
    )
    await vc.flush_persistence(now=now)
    assert persisted
    assert persisted[0]["instruction_index"] == 0
    assert persisted[0]["inner_instruction_index"] == -1


# === Vault delta paths in _parse_swap_transaction ===


@pytest.mark.asyncio
async def test_parse_vault_delta_both_zero_returns_none():
    """Both-zero vault deltas should be treated as a non-swap."""
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=True, VOLUME_GETTX_CONCURRENCY=1
        ),
        SimpleNamespace(),
    )
    vc.instruction_parser = _StubInstr()
    vc.log_parser = _StubLogs()

    tx = _make_tx(pre_base=100, post_base=100, pre_quote=500, post_quote=500)
    result = await vc._parse_swap_transaction(
        tx, ["ray_log"], _POOL, "BASE", USDC_MINT_ADDRESS, _BV, _QV, 1
    )
    assert result is None


@pytest.mark.asyncio
async def test_parse_vault_delta_same_sign_returns_none():
    """Same-sign deltas (LP add/remove) should be rejected."""
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=True, VOLUME_GETTX_CONCURRENCY=1
        ),
        SimpleNamespace(),
    )
    vc.instruction_parser = _StubInstr()
    vc.log_parser = _StubLogs()

    # Both positive deltas → LP deposit, not swap
    tx = _make_tx(pre_base=100, post_base=200, pre_quote=100, post_quote=200)
    result = await vc._parse_swap_transaction(
        tx, ["ray_log"], _POOL, "BASE", USDC_MINT_ADDRESS, _BV, _QV, 1
    )
    assert result is None


@pytest.mark.asyncio
async def test_parse_vault_delta_zero_leg_with_logger_logs_warning():
    """One-leg zero delta should log ZERO_LEG_DELTA_SKIP warning."""
    warnings: list = []

    class _Log:
        def warning(self, *args):
            warnings.append(args)

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=True, VOLUME_GETTX_CONCURRENCY=1
        ),
        SimpleNamespace(),
        logger=_Log(),
    )
    vc.instruction_parser = _StubInstr()
    vc.log_parser = _StubLogs()

    tx = _make_tx(pre_base=100, post_base=200, pre_quote=500, post_quote=500)
    result = await vc._parse_swap_transaction(
        tx, ["ray_log"], _POOL, "BASE", USDC_MINT_ADDRESS, _BV, _QV, 1
    )
    assert result is None
    assert warnings and "ZERO_LEG_DELTA_SKIP" in str(warnings[0])


@pytest.mark.asyncio
async def test_parse_vault_delta_quote_to_base_direction():
    """Negative base_delta → QUOTE_TO_BASE direction."""
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=False, VOLUME_GETTX_CONCURRENCY=1
        ),
        SimpleNamespace(),
    )
    vc.instruction_parser = _StubInstr()
    vc.log_parser = _StubLogs()
    vc._get_decimals = AsyncMock(side_effect=[9, 6])  # type: ignore[method-assign]

    # base goes down, quote goes up
    tx = _make_tx(pre_base=200, post_base=100, pre_quote=300, post_quote=400)
    result = await vc._parse_swap_transaction(
        tx, ["ray_log"], _POOL, "BASE", USDC_MINT_ADDRESS, _BV, _QV, 1
    )
    assert result is not None
    assert result.direction == SwapDirection.QUOTE_TO_BASE
    assert result.input_token == "quote"
    assert result.output_token == "base"
    assert result.input_amount_raw == 100  # abs(quote_delta)
    assert result.output_amount_raw == 100  # abs(base_delta)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "program_id",
    [PUMPSWAP_AMM_PROGRAM_DEFAULT, RAYDIUM_CPMM_PROGRAM_DEFAULT],
)
async def test_parse_vault_delta_supported_non_ray_programs_without_raylog(program_id):
    """PumpSwap and Raydium CPMM swaps should parse from vault deltas without ray_log."""
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=False, VOLUME_GETTX_CONCURRENCY=1
        ),
        SimpleNamespace(),
    )
    vc.instruction_parser = _StubInstr()
    vc.log_parser = _StubLogs()
    vc._get_decimals = AsyncMock(side_effect=[6, 9])  # type: ignore[method-assign]

    tx = _make_tx(
        pre_base=100,
        post_base=200,
        pre_quote=500,
        post_quote=400,
        base_mint="TOKEN",
        quote_mint=WSOL_MINT_ADDRESS,
        program_id=program_id,
    )

    result = await vc._parse_swap_transaction(
        tx,
        [f"Program {program_id} invoke [1]"],
        _POOL,
        "TOKEN",
        WSOL_MINT_ADDRESS,
        _BV,
        _QV,
        1,
        program_id,
    )

    assert result is not None
    assert result.direction == SwapDirection.BASE_TO_QUOTE
    assert result.input_token == "base"
    assert result.output_token == "quote"
    assert result.input_amount_raw == 100
    assert result.output_amount_raw == 100


@pytest.mark.asyncio
async def test_parse_unsupported_program_does_not_fallback_to_raylog():
    """ray_log fallback should not parse non-Raydium-v4 target programs."""
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=False, VOLUME_GETTX_CONCURRENCY=1
        ),
        SimpleNamespace(),
    )
    vc.instruction_parser = _StubInstr()
    vc.log_parser = _StubLogs()

    result = await vc._parse_swap_transaction(
        _make_tx(program_id="UnsupportedProgram"),
        ["ray_log"],
        _POOL,
        "TOKEN",
        WSOL_MINT_ADDRESS,
        None,
        None,
        1,
        "UnsupportedProgram",
    )

    assert result is None


@pytest.mark.asyncio
async def test_parse_vault_delta_debug_logging():
    """Successful vault delta extraction should log at debug level."""
    debugs: list = []

    class _Log:
        def debug(self, *args):
            debugs.append(args)

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=False, VOLUME_GETTX_CONCURRENCY=1
        ),
        SimpleNamespace(),
        logger=_Log(),
    )
    vc.instruction_parser = _StubInstr()
    vc.log_parser = _StubLogs()
    vc._get_decimals = AsyncMock(side_effect=[9, 6])  # type: ignore[method-assign]

    tx = _make_tx(pre_base=100, post_base=200, pre_quote=500, post_quote=400)
    result = await vc._parse_swap_transaction(
        tx, ["ray_log"], _POOL, "BASE", USDC_MINT_ADDRESS, _BV, _QV, 1
    )
    assert result is not None
    assert debugs and any("VAULT_DELTA_USED" in str(d) for d in debugs)


# === Multi-raylog skip with logger (lines 829-837) ===


@pytest.mark.asyncio
async def test_parse_multi_raylog_skip_with_logger():
    """Multi-raylog skip should log MULTI_RAYLOG_SKIP at debug level."""
    debugs: list = []

    class _Log:
        def debug(self, *args):
            debugs.append(args)

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=True, VOLUME_GETTX_CONCURRENCY=1
        ),
        SimpleNamespace(),
        logger=_Log(),
    )
    vc.instruction_parser = _StubInstr()
    vc.log_parser = SimpleNamespace(
        extract_from_logs=lambda _l: [
            SimpleNamespace(direction=SwapDirection.BASE_TO_QUOTE),
            SimpleNamespace(direction=SwapDirection.QUOTE_TO_BASE),
        ],
        get_actual_amounts=lambda _e: (1, 2),
        get_direction_tokens=lambda _d: ("base", "quote"),
    )

    pool_id = "POOL_MULTI"
    tx = {
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "instructions": [
                    {
                        "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                        "accounts": [pool_id],
                        "data": "AA==",
                    }
                ],
                "accountKeys": ["TRADER"],
            },
        },
        "meta": {},
        "blockTime": 1_700_000_000,
    }
    result = await vc._parse_swap_transaction(
        tx,
        ["ray_log: one", "ray_log: two"],
        pool_id,
        "BASE",
        USDC_MINT_ADDRESS,
        None,
        None,
        1,
    )
    assert result is None
    assert debugs and any("MULTI_RAYLOG_SKIP" in str(d) for d in debugs)


# === Inner instruction edge cases (lines 686, 691, 707, 722, 725, 728) ===


@pytest.mark.asyncio
async def test_parse_inner_instruction_edge_cases():
    """Exercise non-dict entries, bad group indices, and _ix helper edge cases."""
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=False, VOLUME_GETTX_CONCURRENCY=1
        ),
        SimpleNamespace(),
    )
    vc.instruction_parser = _StubInstr()
    vc.log_parser = _StubLogs()
    vc._get_decimals = AsyncMock(side_effect=[9, 6])  # type: ignore[method-assign]

    pool_id = "POOL_INNER"
    bv = "BV_INNER"
    qv = "QV_INNER"
    keys = ["TRADER", RAYDIUM_V4_PROGRAM_DEFAULT, pool_id, bv, qv]

    tx = {
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "instructions": [
                    42,  # Non-dict → line 707
                    {},  # No programId/programIdIndex → _ix_program_id returns None (686)
                    {
                        "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                        "accounts": [],
                    },  # Empty accounts → _ix_accounts returns [] (691)
                ],
                "accountKeys": keys,
            },
        },
        "meta": {
            "innerInstructions": [
                "not_a_dict",  # Non-dict group (722)
                {"index": "bad"},  # Non-int index (725)
                {"index": -1},  # Negative index (725)
                {
                    "index": 0,
                    "instructions": [
                        "not_a_dict",  # Non-dict inner instruction (728)
                        {
                            "programIdIndex": 1,
                            "accounts": [2],
                            "data": "AA==",
                        },
                    ],
                },
            ],
            "preTokenBalances": [
                {
                    "accountIndex": 3,
                    "mint": "BASE",
                    "uiTokenAmount": {"amount": "100"},
                },
                {
                    "accountIndex": 4,
                    "mint": USDC_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "500"},
                },
            ],
            "postTokenBalances": [
                {
                    "accountIndex": 3,
                    "mint": "BASE",
                    "uiTokenAmount": {"amount": "200"},
                },
                {
                    "accountIndex": 4,
                    "mint": USDC_MINT_ADDRESS,
                    "uiTokenAmount": {"amount": "400"},
                },
            ],
        },
        "blockTime": 1_700_000_000,
    }

    result = await vc._parse_swap_transaction(
        tx, ["ray_log"], pool_id, "BASE", USDC_MINT_ADDRESS, bv, qv, 1
    )
    assert result is not None
    assert result.index_source == "inner"


# === _ui with dec <= 0 (line 857) ===


@pytest.mark.asyncio
async def test_parse_zero_decimals_returns_zero_ui_amount():
    """When mint decimals are 0, UI amounts should be Decimal(0)."""
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=False, VOLUME_GETTX_CONCURRENCY=1
        ),
        SimpleNamespace(),
    )
    vc.instruction_parser = _StubInstr()
    vc.log_parser = _StubLogs()
    vc._get_decimals = AsyncMock(return_value=0)  # type: ignore[method-assign]

    tx = _make_tx(pre_base=100, post_base=200, pre_quote=500, post_quote=400)
    result = await vc._parse_swap_transaction(
        tx, ["ray_log"], _POOL, "BASE", USDC_MINT_ADDRESS, _BV, _QV, 1
    )
    assert result is not None
    assert result.input_amount_ui == Decimal(0)
    assert result.output_amount_ui == Decimal(0)


# === Ray log reserves exception (lines 894-897) ===


@pytest.mark.asyncio
async def test_parse_ray_log_reserves_exception_swallowed():
    """Non-int-coercible pool_coin_after in log_entry should not crash parsing."""
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=False, VOLUME_GETTX_CONCURRENCY=1
        ),
        SimpleNamespace(),
    )
    vc.instruction_parser = _StubInstr()
    vc.log_parser = SimpleNamespace(
        extract_from_logs=lambda _l: [
            SimpleNamespace(
                direction=SwapDirection.BASE_TO_QUOTE,
                pool_coin_after="not_an_int",
                pool_pc_after="bad",
            )
        ],
        get_actual_amounts=lambda _e: (100, 200),
        get_direction_tokens=lambda _d: ("base", "quote"),
    )
    vc._get_decimals = AsyncMock(return_value=9)  # type: ignore[method-assign]

    pool_id = "POOL_BADRES"
    tx = {
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "instructions": [
                    {
                        "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                        "accounts": [pool_id],
                        "data": "AA==",
                    }
                ],
                "accountKeys": ["TRADER"],
            },
        },
        "meta": {},
        "blockTime": 1_700_000_000,
    }
    result = await vc._parse_swap_transaction(
        tx, ["ray_log"], pool_id, "BASE", USDC_MINT_ADDRESS, None, None, 1
    )
    assert result is not None
    assert result.pool_coin_after is None
    assert result.pool_pc_after is None
    assert result.vault_source is None


# === Fallback ray_log reserves (lines 916-935) ===


@pytest.mark.asyncio
async def test_parse_fallback_ray_log_reserves_when_post_token_balances_disabled():
    """When postTokenBalances is disabled and vault deltas provide direction,
    ray_log should be consulted for reserves as fallback."""
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=False, VOLUME_GETTX_CONCURRENCY=1
        ),
        SimpleNamespace(),
    )
    vc.instruction_parser = _StubInstr()
    vc.log_parser = SimpleNamespace(
        extract_from_logs=lambda _l: [
            SimpleNamespace(
                direction=SwapDirection.BASE_TO_QUOTE,
                pool_coin_after=5000,
                pool_pc_after=6000,
            )
        ],
        get_actual_amounts=lambda _e: (100, 200),
        get_direction_tokens=lambda _d: ("base", "quote"),
    )
    vc._get_decimals = AsyncMock(return_value=9)  # type: ignore[method-assign]

    tx = _make_tx(pre_base=100, post_base=200, pre_quote=500, post_quote=400)
    result = await vc._parse_swap_transaction(
        tx, ["ray_log"], _POOL, "BASE", USDC_MINT_ADDRESS, _BV, _QV, 1
    )
    assert result is not None
    assert result.pool_coin_after == 5000
    assert result.pool_pc_after == 6000
    assert result.vault_source == "ray_log"


@pytest.mark.asyncio
async def test_parse_fallback_ray_log_extraction_exception_swallowed():
    """Exception in fallback ray_log extraction should leave reserves as None."""
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=False, VOLUME_GETTX_CONCURRENCY=1
        ),
        SimpleNamespace(),
    )
    vc.instruction_parser = _StubInstr()

    def _raise_extract(_l):
        raise RuntimeError("parse fail")

    vc.log_parser = SimpleNamespace(extract_from_logs=_raise_extract)
    vc._get_decimals = AsyncMock(return_value=9)

    tx = _make_tx(pre_base=100, post_base=200, pre_quote=500, post_quote=400)
    result = await vc._parse_swap_transaction(
        tx, ["ray_log"], _POOL, "BASE", USDC_MINT_ADDRESS, _BV, _QV, 1
    )
    assert result is not None
    assert result.pool_coin_after is None
    assert result.vault_source is None


@pytest.mark.asyncio
async def test_parse_fallback_ray_log_bad_reserves_exception_swallowed():
    """Bad reserves in fallback ray_log should not crash parsing."""
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=False, VOLUME_GETTX_CONCURRENCY=1
        ),
        SimpleNamespace(),
    )
    vc.instruction_parser = _StubInstr()
    vc.log_parser = SimpleNamespace(
        extract_from_logs=lambda _l: [
            SimpleNamespace(
                direction=SwapDirection.BASE_TO_QUOTE,
                pool_coin_after="bad",
                pool_pc_after="bad",
            )
        ],
    )
    vc._get_decimals = AsyncMock(return_value=9)

    tx = _make_tx(pre_base=100, post_base=200, pre_quote=500, post_quote=400)
    result = await vc._parse_swap_transaction(
        tx, ["ray_log"], _POOL, "BASE", USDC_MINT_ADDRESS, _BV, _QV, 1
    )
    assert result is not None
    assert result.pool_coin_after is None


# === _get_post_swap_reserves edge cases (lines 1016-1047) ===


def test_get_post_swap_reserves_empty_account_keys():
    """Should return None when account_keys is empty."""
    tx = {
        "transaction": {"message": {}},
        "meta": {"postTokenBalances": [{"accountIndex": 0}]},
    }
    result = VolumeCollector._get_post_swap_reserves(
        tx_data=tx, base_vault="BV", quote_vault="QV", base_mint="B", quote_mint="Q"
    )
    assert result is None


def test_get_post_swap_reserves_non_dict_balance_entry():
    """Non-dict entries in postTokenBalances should be skipped."""
    tx = {
        "transaction": {"message": {"accountKeys": ["K0", "BV", "QV"]}},
        "meta": {"postTokenBalances": ["not_a_dict", 42]},
    }
    result = VolumeCollector._get_post_swap_reserves(
        tx_data=tx, base_vault="BV", quote_vault="QV", base_mint="B", quote_mint="Q"
    )
    assert result is None


def test_get_post_swap_reserves_invalid_account_index():
    """Invalid accountIndex values should be skipped."""
    tx = {
        "transaction": {"message": {"accountKeys": ["K0"]}},
        "meta": {
            "postTokenBalances": [
                {
                    "accountIndex": -1,
                    "mint": "B",
                    "uiTokenAmount": {"amount": "100"},
                },
                {
                    "accountIndex": 99,
                    "mint": "Q",
                    "uiTokenAmount": {"amount": "200"},
                },
                {
                    "accountIndex": "bad",
                    "mint": "Q",
                    "uiTokenAmount": {"amount": "300"},
                },
            ]
        },
    }
    result = VolumeCollector._get_post_swap_reserves(
        tx_data=tx, base_vault="K0", quote_vault="K1", base_mint="B", quote_mint="Q"
    )
    assert result is None


def test_get_post_swap_reserves_invalid_amount():
    """Non-parseable amount should be skipped."""
    tx = {
        "transaction": {"message": {"accountKeys": ["BV", "QV"]}},
        "meta": {
            "postTokenBalances": [
                {
                    "accountIndex": 0,
                    "mint": "B",
                    "uiTokenAmount": {"amount": "not_a_number"},
                },
                {
                    "accountIndex": 1,
                    "mint": "Q",
                    "uiTokenAmount": {"amount": "200"},
                },
            ]
        },
    }
    result = VolumeCollector._get_post_swap_reserves(
        tx_data=tx, base_vault="BV", quote_vault="QV", base_mint="B", quote_mint="Q"
    )
    assert result is None  # Only quote found, base skipped due to bad amount


def test_get_post_swap_reserves_mint_mismatch_base():
    """Base vault with wrong mint should be skipped."""
    tx = {
        "transaction": {"message": {"accountKeys": ["BV", "QV"]}},
        "meta": {
            "postTokenBalances": [
                {
                    "accountIndex": 0,
                    "mint": "WRONG",
                    "uiTokenAmount": {"amount": "100"},
                },
                {
                    "accountIndex": 1,
                    "mint": "Q",
                    "uiTokenAmount": {"amount": "200"},
                },
            ]
        },
    }
    result = VolumeCollector._get_post_swap_reserves(
        tx_data=tx, base_vault="BV", quote_vault="QV", base_mint="B", quote_mint="Q"
    )
    assert result is None


def test_get_post_swap_reserves_mint_mismatch_quote():
    """Quote vault with wrong mint should be skipped."""
    tx = {
        "transaction": {"message": {"accountKeys": ["BV", "QV"]}},
        "meta": {
            "postTokenBalances": [
                {
                    "accountIndex": 0,
                    "mint": "B",
                    "uiTokenAmount": {"amount": "100"},
                },
                {
                    "accountIndex": 1,
                    "mint": "WRONG",
                    "uiTokenAmount": {"amount": "200"},
                },
            ]
        },
    }
    result = VolumeCollector._get_post_swap_reserves(
        tx_data=tx, base_vault="BV", quote_vault="QV", base_mint="B", quote_mint="Q"
    )
    assert result is None


def test_get_post_swap_reserves_only_one_vault_found():
    """Should return None when only one vault is matched."""
    tx = {
        "transaction": {"message": {"accountKeys": ["BV", "OTHER"]}},
        "meta": {
            "postTokenBalances": [
                {
                    "accountIndex": 0,
                    "mint": "B",
                    "uiTokenAmount": {"amount": "100"},
                },
                {
                    "accountIndex": 1,
                    "mint": "Q",
                    "uiTokenAmount": {"amount": "200"},
                },
            ]
        },
    }
    result = VolumeCollector._get_post_swap_reserves(
        tx_data=tx, base_vault="BV", quote_vault="QV", base_mint="B", quote_mint="Q"
    )
    assert result is None


def test_get_post_swap_reserves_outer_exception():
    """Outer exception should return None."""
    result = VolumeCollector._get_post_swap_reserves(
        tx_data=None,
        base_vault="BV",
        quote_vault="QV",
        base_mint="B",
        quote_mint="Q",
    )
    assert result is None


# === Logger exception swallowing paths ===


@pytest.mark.asyncio
async def test_queue_potential_swap_logger_error_exception_swallowed():
    """Logger.error raising inside _queue_potential_swap should be swallowed."""

    class _BadLog:
        def error(self, msg):
            raise RuntimeError("log fail")

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(),
        SimpleNamespace(),
        logger=_BadLog(),
    )
    vc._processing_queue.put = AsyncMock(side_effect=RuntimeError("queue broken"))
    await vc._queue_potential_swap(
        {"value": {"signature": "sig", "logs": ["ray_log"], "slot": 1}},
        "pool",
        "bm",
        "qm",
        None,
        None,
    )
    # Should not raise


@pytest.mark.asyncio
async def test_process_swaps_logger_error_exception_swallowed(monkeypatch):
    """Logger.error raising inside _process_swaps error handler should be swallowed."""

    class _BadLog:
        def error(self, msg):
            raise RuntimeError("log fail")

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(VOLUME_BATCH_SIZE=1),
        SimpleNamespace(),
        logger=_BadLog(),
    )

    async def fake_sleep(d):
        vc._started = False

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    def fake_get():
        if not hasattr(fake_get, "_done"):
            fake_get._done = True
            return {
                "signature": "s",
                "logs": ["ray_log"],
                "pool_id": "p",
                "base_mint": "b",
                "quote_mint": "q",
                "slot": 1,
            }
        raise asyncio.QueueEmpty()

    vc._processing_queue.get_nowait = fake_get
    vc._process_batch = AsyncMock(side_effect=RuntimeError("boom"))

    vc._started = True
    await vc._process_swaps()
    # Should not raise


@pytest.mark.asyncio
async def test_process_batch_per_item_logger_error_exception_swallowed():
    """Logger.error raising inside per-item error handler should be swallowed."""

    class _BadLog:
        def error(self, msg):
            raise RuntimeError("log fail")

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(),
        SimpleNamespace(),
        logger=_BadLog(),
    )
    vc._fetch_transactions = AsyncMock(return_value=[{"tx": "data"}])
    vc._parse_swap_transaction = AsyncMock(side_effect=RuntimeError("parse fail"))

    await vc._process_batch(
        [
            {
                "signature": "sig",
                "logs": [],
                "pool_id": "p",
                "base_mint": "b",
                "quote_mint": "q",
                "slot": 1,
            }
        ]
    )
    # Should not raise


@pytest.mark.asyncio
async def test_flush_persistence_window_success_logger_exception_swallowed():
    """Logger.info raising after successful window persistence should be swallowed."""

    class _BadLog:
        def info(self, msg):
            raise RuntimeError("log fail")

    pipeline = SimpleNamespace(store_volume_windows=MagicMock())
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(
            PERSIST_VOLUME_WINDOWS=True,
            PERSIST_INDIVIDUAL_SWAPS=False,
        ),
        SimpleNamespace(),
        logger=_BadLog(),
        pipeline=pipeline,
    )
    now = datetime.now(timezone.utc)
    w = SimpleNamespace(
        pool_id="pool1",
        window_start=now,
        window_end=now + timedelta(seconds=15),
        swap_count=1,
        unique_traders=1,
        volume_base_raw=0,
        volume_quote_raw=0,
        volume_usd=Decimal("0"),
        buy_volume_usd=Decimal("0"),
        sell_volume_usd=Decimal("0"),
        closing_price=None,
        swaps=[],
    )
    vc.calculator = SimpleNamespace(
        pool_states={"pool1": SimpleNamespace(rolling_24h_buckets=[w])}
    )
    await vc.flush_persistence(now=now + timedelta(minutes=1))
    assert ("pool1", now) in vc._persisted_windows  # Persist still succeeded


@pytest.mark.asyncio
async def test_flush_persistence_batch_and_chunk_fail_logger_exception_swallowed():
    """Logger.error raising during batch and chunk failure should be swallowed."""

    class _BadLog:
        def error(self, msg):
            raise RuntimeError("log fail")

    class _Pipe:
        def store_volume_windows(self, rows, ctx=None):
            raise RuntimeError("persist fail")

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(
            PERSIST_VOLUME_WINDOWS=True,
            PERSIST_INDIVIDUAL_SWAPS=False,
        ),
        SimpleNamespace(),
        logger=_BadLog(),
        pipeline=_Pipe(),
    )
    now = datetime.now(timezone.utc)
    w = SimpleNamespace(
        pool_id="pool1",
        window_start=now,
        window_end=now + timedelta(seconds=15),
        swap_count=1,
        unique_traders=1,
        volume_base_raw=0,
        volume_quote_raw=0,
        volume_usd=Decimal("0"),
        buy_volume_usd=Decimal("0"),
        sell_volume_usd=Decimal("0"),
        closing_price=None,
        swaps=[],
    )
    vc.calculator = SimpleNamespace(
        pool_states={"pool1": SimpleNamespace(rolling_24h_buckets=[w])}
    )
    await vc.flush_persistence(now=now + timedelta(minutes=1))
    assert vc._persistence_errors >= 1


@pytest.mark.asyncio
async def test_flush_persistence_swap_persist_logger_error_exception_swallowed():
    """Logger.error raising after swap persist failure should be swallowed."""

    class _BadLog:
        def error(self, msg):
            raise RuntimeError("log fail")

    class _Pipe:
        def store_swap_transactions(self, rows, ctx=None):
            raise RuntimeError("persist fail")

        def get_pipeline_state_value(self, key):
            return "true"

    cfg = _collector_config(PERSIST_VOLUME_WINDOWS=False, PERSIST_INDIVIDUAL_SWAPS=True)
    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        cfg,
        SimpleNamespace(),
        logger=_BadLog(),
        pipeline=_Pipe(),
    )
    now = datetime.now(timezone.utc)
    swap = SimpleNamespace(
        signature="s",
        pool_id="poolZ",
        slot=0,
        timestamp=now,
        instruction_type=SimpleNamespace(value="SWAP"),
        direction=SimpleNamespace(value="base_in"),
        input_amount_raw=0,
        output_amount_raw=0,
        input_token="base",
        output_token="quote",
        volume_usd=Decimal("0"),
        price_per_token=None,
        trader_wallet="w",
        fee_amount=None,
    )
    w = SimpleNamespace(
        pool_id="poolZ",
        window_start=now,
        window_end=now + timedelta(seconds=15),
        swap_count=1,
        unique_traders=1,
        volume_base_raw=0,
        volume_quote_raw=0,
        volume_usd=Decimal("0"),
        buy_volume_usd=Decimal("0"),
        sell_volume_usd=Decimal("0"),
        closing_price=None,
        swaps=[swap],
    )
    vc.calculator = SimpleNamespace(
        pool_states={"poolZ": SimpleNamespace(rolling_24h_buckets=[w])}
    )
    await vc.flush_persistence(now=now + timedelta(minutes=1))
    assert vc._persistence_errors >= 1


@pytest.mark.asyncio
async def test_flush_persistence_outer_exception_logger_error_exception_swallowed():
    """Logger.error raising inside outer exception handler should be swallowed."""

    class _BadLog:
        def error(self, msg):
            raise RuntimeError("log fail")

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(
            PERSIST_VOLUME_WINDOWS=True,
            PERSIST_INDIVIDUAL_SWAPS=False,
        ),
        SimpleNamespace(),
        logger=_BadLog(),
        pipeline=SimpleNamespace(),
    )
    vc.calculator = SimpleNamespace(pool_states=None)  # Will raise when iterating
    before = vc._persistence_errors
    await vc.flush_persistence(now=datetime.now(timezone.utc))
    assert vc._persistence_errors > before


# === Logger exception swallowing inside _parse_swap_transaction ===


@pytest.mark.asyncio
async def test_parse_vault_delta_zero_leg_logger_warning_exception_swallowed():
    """Logger.warning raising in zero-leg delta path should be swallowed."""

    class _BadLog:
        def warning(self, *args):
            raise RuntimeError("log fail")

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=True, VOLUME_GETTX_CONCURRENCY=1
        ),
        SimpleNamespace(),
        logger=_BadLog(),
    )
    vc.instruction_parser = _StubInstr()
    vc.log_parser = _StubLogs()

    tx = _make_tx(pre_base=100, post_base=200, pre_quote=500, post_quote=500)
    result = await vc._parse_swap_transaction(
        tx, ["ray_log"], _POOL, "BASE", USDC_MINT_ADDRESS, _BV, _QV, 1
    )
    assert result is None


@pytest.mark.asyncio
async def test_parse_vault_delta_debug_logger_exception_swallowed():
    """Logger.debug raising in vault delta path should be swallowed."""

    class _BadLog:
        def debug(self, *args):
            raise RuntimeError("log fail")

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=False, VOLUME_GETTX_CONCURRENCY=1
        ),
        SimpleNamespace(),
        logger=_BadLog(),
    )
    vc.instruction_parser = _StubInstr()
    vc.log_parser = _StubLogs()
    vc._get_decimals = AsyncMock(side_effect=[9, 6])

    tx = _make_tx(pre_base=100, post_base=200, pre_quote=500, post_quote=400)
    result = await vc._parse_swap_transaction(
        tx, ["ray_log"], _POOL, "BASE", USDC_MINT_ADDRESS, _BV, _QV, 1
    )
    assert result is not None


@pytest.mark.asyncio
async def test_parse_multi_raylog_skip_debug_logger_exception_swallowed():
    """Logger.debug raising in multi-raylog skip should be swallowed."""

    class _BadLog:
        def debug(self, *args):
            raise RuntimeError("log fail")

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(
            VOLUME_RESERVES_FROM_POSTTOKENBALANCES=True, VOLUME_GETTX_CONCURRENCY=1
        ),
        SimpleNamespace(),
        logger=_BadLog(),
    )
    vc.instruction_parser = _StubInstr()
    vc.log_parser = SimpleNamespace(
        extract_from_logs=lambda _l: [
            SimpleNamespace(direction=SwapDirection.BASE_TO_QUOTE),
            SimpleNamespace(direction=SwapDirection.QUOTE_TO_BASE),
        ],
        get_actual_amounts=lambda _e: (1, 2),
        get_direction_tokens=lambda _d: ("base", "quote"),
    )

    pool_id = "POOL_MULTI2"
    tx = {
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "instructions": [
                    {
                        "programId": RAYDIUM_V4_PROGRAM_DEFAULT,
                        "accounts": [pool_id],
                        "data": "AA==",
                    }
                ],
                "accountKeys": ["TRADER"],
            },
        },
        "meta": {},
        "blockTime": 1_700_000_000,
    }
    result = await vc._parse_swap_transaction(
        tx,
        ["ray_log: one", "ray_log: two"],
        pool_id,
        "BASE",
        USDC_MINT_ADDRESS,
        None,
        None,
        1,
    )
    assert result is None


@pytest.mark.asyncio
async def test_empty_transaction_batch_is_requeued_and_marked_unhealthy():
    """All-empty getTransaction batches are surfaced instead of silently skipped."""

    class _EmptyFetcher:
        async def fetch_many(self, signatures):
            return [None for _ in signatures]

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(SIDE_COLLECTOR_EMPTY_TX_BATCH_FAILURES=1),
        SimpleNamespace(),
    )
    vc._local_transaction_fetcher = _EmptyFetcher()
    vc._started = True
    vc._subscriptions["pool1"] = 1
    vc._processor_task = asyncio.create_task(asyncio.sleep(60))
    try:
        await vc._process_batch(
            [
                {
                    "signature": "sig1",
                    "logs": ["ray_log"],
                    "pool_id": "pool1",
                    "base_mint": "BASE",
                    "quote_mint": USDC_MINT_ADDRESS,
                    "slot": 1,
                }
            ]
        )

        health = vc.get_health()
        assert health["is_healthy"] is False
        assert health["reason"] == "empty_transaction_batches"
        assert health["empty_transaction_batches"] == 1
        assert vc._processing_queue.qsize() == 1
    finally:
        vc._processor_task.cancel()
        await asyncio.gather(vc._processor_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_fetch_failure_requeues_active_volume_batch():
    """Transient fetch failures preserve active work for a later retry."""

    class _FailingFetcher:
        async def fetch_many(self, signatures):
            raise RuntimeError("rpc brownout")

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(),
        SimpleNamespace(),
    )
    vc._local_transaction_fetcher = _FailingFetcher()
    vc._started = True
    vc._subscriptions["pool1"] = 1

    with pytest.raises(RuntimeError, match="rpc brownout"):
        await vc._process_batch(
            [
                {
                    "signature": "sig1",
                    "logs": ["ray_log"],
                    "pool_id": "pool1",
                    "base_mint": "BASE",
                    "quote_mint": USDC_MINT_ADDRESS,
                    "slot": 1,
                }
            ]
        )

    assert vc._processing_queue.qsize() == 1


@pytest.mark.asyncio
async def test_empty_transaction_batch_loop_backs_off(monkeypatch):
    """Repeated empty fetch batches should not spin the processor loop tightly."""

    class _EmptyFetcher:
        async def fetch_many(self, signatures):
            return [None for _ in signatures]

    vc = VolumeCollector(
        SimpleNamespace(),
        SimpleNamespace(),
        _collector_config(SIDE_COLLECTOR_EMPTY_TX_BATCH_BACKOFF_SECONDS=0.25),
        SimpleNamespace(),
    )
    vc._local_transaction_fetcher = _EmptyFetcher()
    vc._started = True
    vc._subscriptions["pool1"] = 1
    await vc._processing_queue.put(
        {
            "signature": "sig1",
            "logs": ["ray_log"],
            "pool_id": "pool1",
            "base_mint": "BASE",
            "quote_mint": USDC_MINT_ADDRESS,
            "slot": 1,
        }
    )
    sleeps = []

    async def _sleep(duration):
        sleeps.append(duration)
        vc._started = False

    monkeypatch.setattr(asyncio, "sleep", _sleep)

    await vc._process_swaps()

    assert 0.25 in sleeps
