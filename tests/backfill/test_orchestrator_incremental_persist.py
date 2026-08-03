"""Incremental persistence tests for `helios.backfill.orchestrator`.

These tests ensure backfill persists 15s windows beyond the in-memory 24h rolling
buffer horizon by flushing closed windows during swap processing.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from helios.backfill.orchestrator import BackfillOrchestrator, PoolContext
from helios.constants import USDC_MINT_ADDRESS
from helios.providers.rpc_client import RpcClient
from helios.schemas.volume import InstructionType, SwapDirection, SwapTransaction
from helios.utils.pricing_leg import BaseCurrencyLeg


@dataclass
class _DecoderStub:
    swaps: list[SwapTransaction]

    def parse_swap(self, _tx: dict[str, Any]) -> SwapTransaction | None:
        if not self.swaps:
            return None
        return self.swaps.pop(0)


@pytest.fixture
def metrics_factory_stub() -> MagicMock:
    """Provide a no-op MetricsFactory-like stub for orchestrator init."""
    fac = MagicMock()
    counter = MagicMock()
    counter.labels.return_value = counter
    counter.inc = MagicMock()
    hist = MagicMock()
    hist.labels.return_value = hist
    hist.observe = MagicMock()
    fac.mk_counter.side_effect = lambda *args, **kwargs: counter
    fac.mk_histogram.side_effect = lambda *args, **kwargs: hist
    return fac


@pytest.fixture
def rpc_stub() -> AsyncMock:
    """RpcClient-like stub with `call` mocked."""
    rpc = AsyncMock(spec=RpcClient)
    rpc.call = AsyncMock()
    return rpc


@pytest.fixture
def orchestrator(
    rpc_stub: AsyncMock, metrics_factory_stub: MagicMock
) -> BackfillOrchestrator:
    """BackfillOrchestrator with metrics patched to no-op stubs."""
    dal = object()
    with patch(
        "helios.backfill.orchestrator.init_metrics", return_value=metrics_factory_stub
    ):
        return BackfillOrchestrator(
            rpc_stub, dal, run_id="run_123", duration_minutes=2, max_concurrency=2
        )


@pytest.mark.asyncio
async def test_incremental_flush_persists_windows_older_than_24h(
    orchestrator: BackfillOrchestrator,
) -> None:
    """Persists windows that would otherwise be pruned from rolling_24h_buckets."""
    pool_id = "P"
    t0 = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(hours=25, seconds=1)

    swaps = [
        SwapTransaction(
            signature="S0",
            slot=1,
            timestamp=t0 + timedelta(seconds=1),
            pool_id=pool_id,
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint="BASE",
            quote_mint="QUOTE",
            base_decimals=9,
            quote_decimals=6,
            input_amount_raw=1,
            output_amount_raw=2,
            input_amount_ui=Decimal("0.1"),
            output_amount_ui=Decimal("0.2"),
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="base",
            output_token="quote",
            trader_wallet="TRADER_A",
        ),
        SwapTransaction(
            signature="S1",
            slot=2,
            timestamp=t1,
            pool_id=pool_id,
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint="BASE",
            quote_mint="QUOTE",
            base_decimals=9,
            quote_decimals=6,
            input_amount_raw=1,
            output_amount_raw=2,
            input_amount_ui=Decimal("0.1"),
            output_amount_ui=Decimal("0.2"),
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="base",
            output_token="quote",
            trader_wallet="TRADER_B",
        ),
    ]

    decoder = _DecoderStub(swaps=list(swaps))

    # DAL stubs for persistence
    dal = SimpleNamespace(
        store_volume_windows=MagicMock(),
        store_pool_timeseries_batch=MagicMock(),
        store_swap_transactions=MagicMock(),
    )
    orchestrator._dal = dal  # type: ignore[assignment]
    orchestrator._calc.pool_states.clear()
    orchestrator._duration = 2000  # minutes; ensure end_time covers t1
    orchestrator._incremental_window_flush = True
    orchestrator._window_flush_batch_size = 1

    orchestrator._resolve_pool_context = AsyncMock(
        return_value=PoolContext(
            pool_id=pool_id,
            dex_type="raydium_v4",
            base_mint="BASE",
            quote_mint="QUOTE",
            base_decimals=9,
            quote_decimals=6,
            base_vault="BV",
            quote_vault="QV",
        )
    )  # type: ignore[assignment]
    orchestrator._ensure_pool_registered = AsyncMock(return_value=None)  # type: ignore[assignment]

    async def _tx_iter(*_args, **_kwargs):
        for tx in [{"sig": "0"}, {"sig": "1"}]:
            yield tx

    orchestrator._iter_transactions_window = lambda *_a, **_kw: _tx_iter()  # type: ignore[assignment]

    with (
        patch("helios.backfill.orchestrator.make_decoder", return_value=decoder),
        # Swaps must be priced (volume_usd set) to be aggregated into windows;
        # stub a USDC leg so the strict unpriced-swap skip does not drop them.
        patch(
            "helios.backfill.orchestrator.select_base_currency_leg",
            return_value=BaseCurrencyLeg(
                mint=USDC_MINT_ADDRESS, side="quote", amount_raw=2, decimals=6
            ),
        ),
        patch(
            "helios.backfill.orchestrator.calculate_swap_price",
            return_value=SimpleNamespace(
                price=Decimal("1"), status="ok", source="unit"
            ),
        ),
    ):
        ok = await orchestrator._process_row(
            {
                "pool_address": pool_id,
                "dex_type": "raydium_v4",
                "t_inception": t0,
            }
        )
    assert ok is True

    # Collect all persisted volume window rows from all batch calls
    volume_rows: list[dict[str, Any]] = []
    for c in dal.store_volume_windows.call_args_list:
        volume_rows.extend(list(c.args[0]))
    assert len(volume_rows) == 2

    # Ensure earliest window_start matches the inception window (15s-aligned).
    earliest_ws = min(r["window_start"] for r in volume_rows)
    assert earliest_ws == t0

    # Ensure pool_timeseries coverage matches the same horizon (window_end aligned).
    ts_rows: list[dict[str, Any]] = []
    for c in dal.store_pool_timeseries_batch.call_args_list:
        ts_rows.extend(list(c.args[0]))
    assert len(ts_rows) == 2
    earliest_ts = min(r["timestamp"] for r in ts_rows)
    assert earliest_ts == t0 + timedelta(seconds=15)
