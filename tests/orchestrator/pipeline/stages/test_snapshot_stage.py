"""Unit tests for SnapshotStage.

These tests focus on the stage's behavioral contract:
- Context building (probe cache, RPC fetch, decoder routing, orientation guard)
- Snapshot execution (prefetch batching, fallback paths, row shaping)
- Top-level process() orchestration
"""

from __future__ import annotations

import aiohttp
import base64
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from helios.constants import (
    ORCA_WHIRLPOOL_PROGRAM_DEFAULT,
    RAYDIUM_CLMM_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    RAYDIUM_V4_PROGRAM_DEFAULT,
    USDC_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.collectors.pool_snapshotter import PoolContext, PoolSnapshotter
from helios.decoders.orca_layouts import ORCA_WHIRLPOOL_LAYOUT
from helios.orchestrator.pipeline.interfaces import CycleContext, PoolRecord
from helios.orchestrator.pipeline.stages.snapshot_stage import SnapshotStage
from helios.orchestrator.state.decoder_probe_cache import DecoderProbeCache
from helios.providers.rpc_client import RpcClient, RpcResponseError


def _b64(data: bytes = b"payload") -> str:
    return base64.b64encode(data).decode("ascii")


def _response_error(
    *,
    status: int,
    message: str = "error",
) -> aiohttp.ClientResponseError:
    request_info = MagicMock()
    request_info.real_url = "https://example.invalid"
    return aiohttp.ClientResponseError(
        request_info=request_info,
        history=(),
        status=status,
        message=message,
    )


def _pool(
    *,
    pool_address: str = "P1",
    program_id: str = RAYDIUM_V4_PROGRAM_DEFAULT,
    token1: str = WSOL_MINT_ADDRESS,
    token2: str = USDC_MINT_ADDRESS,
    status: str = "ACTIVE",
    is_reference_pool: bool = False,
    settlement_mint: str | None = None,
    settlement_side: str | None = None,
    pair_role_version: int = 0,
) -> PoolRecord:
    return PoolRecord(
        pool_address=pool_address,
        program_id=program_id,
        token1_address=token1,
        token1_account="t1_acc",
        token2_address=token2,
        token2_account="t2_acc",
        status=status,
        is_reference_pool=is_reference_pool,
        settlement_mint=settlement_mint,
        settlement_side=settlement_side,
        pair_role_version=pair_role_version,
    )


@pytest.fixture
def snapshot_stage(monkeypatch, mock_app_config):
    """Create a SnapshotStage with strict mocks and metrics disabled."""
    import helios.orchestrator.pipeline.stages.snapshot_stage as snapshot_stage_module

    def _raise_metrics(*_args, **_kwargs):
        raise RuntimeError("metrics disabled for unit tests")

    monkeypatch.setattr(snapshot_stage_module, "init_metrics", _raise_metrics)

    rpc = create_autospec(RpcClient, instance=True, spec_set=True)
    snapshotter = create_autospec(PoolSnapshotter, instance=True, spec_set=True)
    probe_cache = create_autospec(DecoderProbeCache, instance=True, spec_set=True)
    probe_cache.should_probe.return_value = True

    stage = SnapshotStage(
        config=mock_app_config,
        rpc=rpc,
        snapshotter=snapshotter,
        probe_cache=probe_cache,
        price_oracle=None,
    )
    return stage, rpc, snapshotter, probe_cache


@pytest.fixture
def snapshot_stage_with_metrics(monkeypatch, mock_app_config):
    """Create a SnapshotStage with stubbed metrics enabled (no Prometheus registry use)."""
    import helios.orchestrator.pipeline.stages.snapshot_stage as snapshot_stage_module

    snap_err = MagicMock()
    snap_err.labels.return_value = snap_err
    decimals_unknown = MagicMock()
    decimals_unknown.labels.return_value = decimals_unknown
    probe = MagicMock()
    probe.labels.return_value = probe
    attempts = MagicMock()
    attempts.labels.return_value = attempts
    success = MagicMock()
    success.labels.return_value = success
    failure = MagicMock()
    failure.labels.return_value = failure
    hist = MagicMock()
    hist.labels.return_value = hist

    fac = MagicMock()
    fac.mk_counter.side_effect = [
        snap_err,
        decimals_unknown,
        probe,
        attempts,
        success,
        failure,
    ]
    fac.mk_histogram.return_value = hist
    monkeypatch.setattr(snapshot_stage_module, "init_metrics", lambda *_a, **_k: fac)

    rpc = create_autospec(RpcClient, instance=True, spec_set=True)
    snapshotter = create_autospec(PoolSnapshotter, instance=True, spec_set=True)
    probe_cache = create_autospec(DecoderProbeCache, instance=True, spec_set=True)
    probe_cache.should_probe.return_value = True

    stage = SnapshotStage(
        config=mock_app_config,
        rpc=rpc,
        snapshotter=snapshotter,
        probe_cache=probe_cache,
        price_oracle=None,
    )
    return (
        stage,
        rpc,
        snapshotter,
        probe_cache,
        (snap_err, decimals_unknown, probe, attempts, success, failure, hist),
    )


class TestSnapshotStageProcess:
    @pytest.mark.asyncio
    async def test_process_no_pools_returns_empty_snapshots(self, snapshot_stage):
        """process() returns snapshots=[] early when no pools are sampled."""
        stage, _rpc, _snap, probe_cache = snapshot_stage
        ctx = CycleContext(pools_sampled=[], snapshots=[{"pool_address": "X"}])

        out = await stage.process(ctx)

        assert out.snapshots == []
        probe_cache.purge_expired.assert_not_called()

    @pytest.mark.asyncio
    async def test_process_purge_expired_error_swallowed(self, snapshot_stage):
        """process() must not fail if probe_cache.purge_expired() raises."""
        stage, _rpc, _snap, probe_cache = snapshot_stage
        probe_cache.purge_expired.side_effect = RuntimeError("boom")

        stage._build_pool_contexts = AsyncMock(return_value=[])
        stage._execute_snapshots = AsyncMock(return_value=[{"pool_address": "P1"}])

        ctx = CycleContext(pools_sampled=[_pool()], decimals_map={})
        out = await stage.process(ctx)

        assert out.snapshots == []
        stage._build_pool_contexts.assert_awaited_once()
        stage._execute_snapshots.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_process_happy_path_returns_snapshots(self, snapshot_stage):
        """process() wires contexts -> snapshot execution -> ctx.with_updates()."""
        stage, _rpc, _snap, probe_cache = snapshot_stage
        probe_cache.purge_expired.return_value = 0

        p = _pool(pool_address="P_OK")
        c = PoolContext(
            pool_id=p.pool_address,
            kind="AMM",
            pool_state=p.pool_address,
            base_vault="B",
            quote_vault="Q",
            base_mint=p.token1_address,
            quote_mint=p.token2_address,
            base_decimals=9,
            quote_decimals=6,
        )
        stage._build_pool_contexts = AsyncMock(return_value=[(p, c)])
        stage._execute_snapshots = AsyncMock(
            return_value=[{"pool_address": p.pool_address}]
        )

        ctx = CycleContext(
            pools_sampled=[p],
            decimals_map={},
            slot=1,
            tx_counts={},
            slot_time=datetime.now(timezone.utc),
        )
        out = await stage.process(ctx)

        assert out.snapshots == [{"pool_address": p.pool_address}]
        stage._build_pool_contexts.assert_awaited_once()
        stage._execute_snapshots.assert_awaited_once()


class TestSnapshotStageBuildPoolContexts:
    @pytest.mark.asyncio
    async def test_build_pool_contexts_should_probe_false_skips_pool(
        self, snapshot_stage
    ):
        """Pools suppressed by probe_cache.should_probe() are skipped."""
        stage, rpc, _snap, probe_cache = snapshot_stage
        probe_cache.should_probe.return_value = False

        out = await stage._build_pool_contexts([_pool()], decimals_map={})

        assert out == []
        rpc.call.assert_not_awaited()
        probe_cache.mark_supported.assert_not_called()
        probe_cache.mark_unsupported.assert_not_called()

    @pytest.mark.asyncio
    async def test_build_pool_contexts_unknown_program_marks_unsupported(
        self, snapshot_stage
    ):
        """Unknown programs are marked UNSUPPORTED without an RPC fetch."""
        stage, rpc, _snap, probe_cache = snapshot_stage
        p = _pool(program_id="UNKNOWN_PROGRAM")

        out = await stage._build_pool_contexts([p], decimals_map={})

        assert out == []
        rpc.call.assert_not_awaited()
        probe_cache.mark_unsupported.assert_called_once_with(p.pool_address)

    @pytest.mark.asyncio
    async def test_build_pool_contexts_unknown_program_emits_metrics(
        self, snapshot_stage_with_metrics
    ):
        """Even unknown programs increment decode attempts + failure counters (visibility)."""
        stage, rpc, _snap, probe_cache, metrics = snapshot_stage_with_metrics
        _snap_err, _decimals_unknown, _probe, attempts, _success, failure, hist = (
            metrics
        )
        p = _pool(program_id="UNKNOWN_PROGRAM")

        out = await stage._build_pool_contexts([p], decimals_map={})
        assert out == []
        rpc.call.assert_not_awaited()
        probe_cache.mark_unsupported.assert_called_once_with(p.pool_address)

        attempts.labels.assert_called_once_with(
            program="UNKNOWN_PROGRAM", decoder_kind="unknown"
        )
        attempts.inc.assert_called_once_with()
        failure.labels.assert_called_once_with(
            program="UNKNOWN_PROGRAM", decoder_kind="unknown", reason="no_spec"
        )
        failure.inc.assert_called_once_with()
        hist.labels.assert_called()

    @pytest.mark.asyncio
    async def test_build_pool_contexts_metrics_failures_do_not_break_decoding(
        self, snapshot_stage_with_metrics
    ):
        """Metrics emission is best-effort and must not affect decoding output."""
        stage, rpc, _snap, probe_cache, metrics = snapshot_stage_with_metrics
        _snap_err, _decimals_unknown, _probe, attempts, _success, _failure, _hist = (
            metrics
        )

        # Force metrics label call to raise so the stage hits the defensive except blocks.
        attempts.labels.side_effect = RuntimeError("metrics down")

        p = _pool(pool_address="P_OK", program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}

        @dataclass(frozen=True)
        class _State:
            base_vault: str
            quote_vault: str

        stage._decoder_registry[p.program_id]["state_decoder"] = (
            lambda *_a, **_k: _State("BV", "QV")
        )
        out = await stage._build_pool_contexts(
            [p], decimals_map={p.token1_address: 9, p.token2_address: 6}
        )
        assert len(out) == 1
        probe_cache.mark_supported.assert_called_once_with(p.pool_address)

    @pytest.mark.asyncio
    async def test_build_pool_contexts_empty_account_marks_unsupported(
        self, snapshot_stage
    ):
        """Empty getAccountInfo results mark pool UNSUPPORTED."""
        stage, rpc, _snap, probe_cache = snapshot_stage
        p = _pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.return_value = {}

        out = await stage._build_pool_contexts([p], decimals_map={})

        assert out == []
        rpc.call.assert_awaited_once()
        probe_cache.mark_unsupported.assert_called_once_with(p.pool_address)

    @pytest.mark.asyncio
    async def test_build_pool_contexts_bad_base64_marks_unsupported(
        self, snapshot_stage
    ):
        """Invalid base64 payloads mark pool UNSUPPORTED."""
        stage, rpc, _snap, probe_cache = snapshot_stage
        p = _pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": ["%%%NOT_BASE64%%%"]}}

        out = await stage._build_pool_contexts([p], decimals_map={})

        assert out == []
        probe_cache.mark_unsupported.assert_called_once_with(p.pool_address)

    @pytest.mark.asyncio
    async def test_build_pool_contexts_data_list_not_list_marks_unsupported(
        self, snapshot_stage
    ):
        """Non-list account data payloads mark pool UNSUPPORTED."""
        stage, rpc, _snap, probe_cache = snapshot_stage
        p = _pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": "not-a-list"}}

        out = await stage._build_pool_contexts([p], decimals_map={})

        assert out == []
        probe_cache.mark_unsupported.assert_called_once_with(p.pool_address)

    @pytest.mark.asyncio
    async def test_build_pool_contexts_amm_orientation_guard_swaps_vaults(
        self, snapshot_stage
    ):
        """If decoder mints are inverted vs discovery, vaults are swapped."""
        stage, rpc, _snap, probe_cache = snapshot_stage
        p = _pool(pool_address="P_ORIENT", program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}

        @dataclass(frozen=True)
        class _State:
            base_vault: str
            quote_vault: str
            base_mint: str
            quote_mint: str

        def _decoder(_pool_addr: str, _b64_payload: str):
            return _State(
                base_vault="VAULT_BASE",
                quote_vault="VAULT_QUOTE",
                base_mint=p.token2_address,  # inverted vs discovery
                quote_mint=p.token1_address,
            )

        stage._decoder_registry[p.program_id]["state_decoder"] = _decoder

        out = await stage._build_pool_contexts(
            [p], decimals_map={p.token1_address: 9, p.token2_address: 6}
        )

        assert len(out) == 1
        _p, ctx = out[0]
        assert ctx.base_mint == p.token1_address
        assert ctx.quote_mint == p.token2_address
        assert ctx.base_vault == "VAULT_QUOTE"
        assert ctx.quote_vault == "VAULT_BASE"
        probe_cache.mark_supported.assert_called_once_with(p.pool_address)

    @pytest.mark.asyncio
    async def test_build_pool_contexts_clmm_offsets_passed_to_decoder(
        self, snapshot_stage
    ):
        """CLMM decoders receive expected vault offsets when a layout is provided (Raydium CLMM)."""
        stage, rpc, _snap, probe_cache = snapshot_stage
        p = _pool(pool_address="P_CLMM", program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}

        import helios.orchestrator.pipeline.stages.snapshot_stage as snapshot_stage_module

        layout = snapshot_stage_module.RAYDIUM_CLMM_LAYOUT
        expected = {
            "token_vault_0_off": layout.token_vault_0_off,
            "token_vault_1_off": layout.token_vault_1_off,
        }

        def _decoder(_pool_addr: str, _b64_payload: str, *, offsets=None):
            assert offsets == expected
            return SimpleNamespace(base_vault="BV", quote_vault="QV")

        stage._decoder_registry[p.program_id]["state_decoder"] = _decoder

        out = await stage._build_pool_contexts([p], decimals_map={})

        assert len(out) == 1
        probe_cache.mark_supported.assert_called_once_with(p.pool_address)

    @pytest.mark.asyncio
    async def test_build_pool_contexts_orca_layout_attribute_mismatch_marks_unsupported(
        self, snapshot_stage
    ):
        """Orca CLMM pools should build contexts with the real decoder and offset aliases."""
        stage, rpc, _snap, probe_cache = snapshot_stage
        p = _pool(pool_address="P_ORCA", program_id=ORCA_WHIRLPOOL_PROGRAM_DEFAULT)
        raw = bytearray(245)
        raw[
            ORCA_WHIRLPOOL_LAYOUT.token_vault_a_offset : ORCA_WHIRLPOOL_LAYOUT.token_vault_a_offset
            + 32
        ] = bytes(range(10, 42))
        raw[
            ORCA_WHIRLPOOL_LAYOUT.token_vault_b_offset : ORCA_WHIRLPOOL_LAYOUT.token_vault_b_offset
            + 32
        ] = bytes(range(11, 43))
        rpc.call.return_value = {"value": {"data": [_b64(bytes(raw))]}}

        out = await stage._build_pool_contexts([p], decimals_map={})

        assert len(out) == 1
        _pool_record, ctx = out[0]
        assert ctx.kind == "CLMM"
        probe_cache.mark_supported.assert_called_once_with(p.pool_address)

    @pytest.mark.asyncio
    async def test_build_pool_contexts_decoder_exception_marks_unsupported(
        self, snapshot_stage
    ):
        """Decoder exceptions mark pool UNSUPPORTED."""
        stage, rpc, _snap, probe_cache = snapshot_stage
        p = _pool(pool_address="P_BAD_DEC", program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}

        def _decoder(_pool_addr: str, _b64_payload: str):
            raise ValueError("decode failed")

        stage._decoder_registry[p.program_id]["state_decoder"] = _decoder

        out = await stage._build_pool_contexts([p], decimals_map={})

        assert out == []
        probe_cache.mark_unsupported.assert_called_once_with(p.pool_address)

    @pytest.mark.asyncio
    async def test_build_pool_contexts_logger_failure_on_decoder_exception_is_best_effort(
        self, snapshot_stage, monkeypatch
    ):
        """Decode fallback still returns None when warning logging itself fails."""
        stage, rpc, _snap, probe_cache = snapshot_stage
        p = _pool(pool_address="P_BAD_DEC_LOG", program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}

        def _decoder(_pool_addr: str, _b64_payload: str):
            raise ValueError("decode failed")

        def _raise_warning(*_args, **_kwargs):
            raise RuntimeError("logger down")

        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.snapshot_stage.logger.warning",
            _raise_warning,
        )
        stage._decoder_registry[p.program_id]["state_decoder"] = _decoder

        out = await stage._build_pool_contexts([p], decimals_map={})

        assert out == []
        probe_cache.mark_unsupported.assert_called_once_with(p.pool_address)

    @pytest.mark.asyncio
    async def test_build_pool_contexts_missing_vault_fields_marks_unsupported(
        self, snapshot_stage
    ):
        """Decoded states missing vault fields mark pool UNSUPPORTED."""
        stage, rpc, _snap, probe_cache = snapshot_stage
        p = _pool(
            pool_address="P_MISSING_FIELDS", program_id=RAYDIUM_V4_PROGRAM_DEFAULT
        )
        rpc.call.return_value = {"value": {"data": [_b64()]}}

        @dataclass(frozen=True)
        class _State:
            base_vault: str | None
            quote_vault: str | None

        def _decoder(_pool_addr: str, _b64_payload: str):
            return _State(base_vault=None, quote_vault="QV")

        stage._decoder_registry[p.program_id]["state_decoder"] = _decoder

        out = await stage._build_pool_contexts([p], decimals_map={})

        assert out == []
        probe_cache.mark_unsupported.assert_called_once_with(p.pool_address)

    @pytest.mark.asyncio
    async def test_build_pool_contexts_logger_failure_on_unexpected_error_is_best_effort(
        self, snapshot_stage, monkeypatch
    ):
        """Unexpected decode-path errors still degrade to None when warning logging fails."""
        stage, rpc, _snap, probe_cache = snapshot_stage
        p = _pool(pool_address="P_RPC_ERR_LOG", program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.side_effect = RuntimeError("rpc down")

        def _raise_warning(*_args, **_kwargs):
            raise RuntimeError("logger down")

        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.snapshot_stage.logger.warning",
            _raise_warning,
        )

        out = await stage._build_pool_contexts([p], decimals_map={})

        assert out == []
        probe_cache.mark_unsupported.assert_called_once_with(p.pool_address)

    @pytest.mark.asyncio
    async def test_build_pool_contexts_retryable_response_error_does_not_mark_unsupported(
        self, snapshot_stage
    ):
        """Retryable RPC probe failures should retry next cycle instead of poisoning the cache."""
        stage, rpc, _snap, probe_cache = snapshot_stage
        p = _pool(pool_address="P_RETRYABLE", program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.side_effect = _response_error(status=429, message="Too Many Requests")

        out = await stage._build_pool_contexts([p], decimals_map={})

        assert out == []
        probe_cache.mark_supported.assert_not_called()
        probe_cache.mark_unsupported.assert_not_called()

    @pytest.mark.asyncio
    async def test_build_pool_contexts_retryable_rpc_error_payload_does_not_mark_unsupported(
        self, snapshot_stage
    ):
        """Retryable JSON-RPC error payloads should not poison the probe cache."""
        stage, rpc, _snap, probe_cache = snapshot_stage
        p = _pool(pool_address="P_RPC_RETRYABLE", program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.side_effect = RpcResponseError(
            "getAccountInfo",
            {"code": -32005, "message": "Node is behind, try again"},
            retryable=True,
        )

        out = await stage._build_pool_contexts([p], decimals_map={})

        assert out == []
        probe_cache.mark_supported.assert_not_called()
        probe_cache.mark_unsupported.assert_not_called()

    @pytest.mark.asyncio
    async def test_build_pool_contexts_non_retryable_response_error_marks_unsupported(
        self, snapshot_stage
    ):
        """Non-retryable RPC response errors still count as unsupported probe failures."""
        stage, rpc, _snap, probe_cache = snapshot_stage
        p = _pool(pool_address="P_NON_RETRYABLE", program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.side_effect = _response_error(status=404, message="Not Found")

        out = await stage._build_pool_contexts([p], decimals_map={})

        assert out == []
        probe_cache.mark_unsupported.assert_called_once_with(p.pool_address)

    @pytest.mark.asyncio
    async def test_build_pool_contexts_clmm_decoder_exception_marks_unsupported(
        self, snapshot_stage
    ):
        """CLMM decoder exceptions mark pool UNSUPPORTED."""
        stage, rpc, _snap, probe_cache = snapshot_stage
        p = _pool(pool_address="P_CLMM_BAD", program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}

        def _decoder(_pool_addr: str, _b64_payload: str, *, offsets=None):
            raise ValueError("clmm decode failed")

        stage._decoder_registry[p.program_id]["state_decoder"] = _decoder

        out = await stage._build_pool_contexts([p], decimals_map={})

        assert out == []
        probe_cache.mark_unsupported.assert_called_once_with(p.pool_address)

    @pytest.mark.asyncio
    async def test_build_pool_contexts_cpmm_decodes_and_returns_context(
        self, snapshot_stage
    ):
        """CPMM pools route through the CPMM decoder branch and produce a valid PoolContext."""
        stage, rpc, _snap, probe_cache = snapshot_stage
        p = _pool(pool_address="P_CPMM", program_id=RAYDIUM_CPMM_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}

        @dataclass(frozen=True)
        class _State:
            base_vault: str
            quote_vault: str
            base_mint: str
            quote_mint: str

        def _decoder(_pool_addr: str, _b64_payload: str):
            return _State(
                base_vault="CPMM_BV",
                quote_vault="CPMM_QV",
                base_mint=p.token1_address,
                quote_mint=p.token2_address,
            )

        stage._decoder_registry[p.program_id]["state_decoder"] = _decoder

        out = await stage._build_pool_contexts(
            [p], decimals_map={p.token1_address: 9, p.token2_address: 6}
        )

        assert len(out) == 1
        _p, ctx = out[0]
        assert ctx.kind == "CPMM"
        assert ctx.base_vault == "CPMM_BV"
        assert ctx.quote_vault == "CPMM_QV"
        probe_cache.mark_supported.assert_called_once_with(p.pool_address)

    @pytest.mark.asyncio
    async def test_build_pool_contexts_cpmm_orientation_guard_swaps_vaults(
        self, snapshot_stage
    ):
        """CPMM orientation guard swaps vaults when decoder mints are inverted vs discovery."""
        stage, rpc, _snap, probe_cache = snapshot_stage
        p = _pool(pool_address="P_CPMM_ORIENT", program_id=RAYDIUM_CPMM_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}

        @dataclass(frozen=True)
        class _State:
            base_vault: str
            quote_vault: str
            base_mint: str
            quote_mint: str

        def _decoder(_pool_addr: str, _b64_payload: str):
            return _State(
                base_vault="CPMM_BV",
                quote_vault="CPMM_QV",
                base_mint=p.token2_address,  # inverted vs discovery
                quote_mint=p.token1_address,
            )

        stage._decoder_registry[p.program_id]["state_decoder"] = _decoder

        out = await stage._build_pool_contexts(
            [p], decimals_map={p.token1_address: 9, p.token2_address: 6}
        )

        assert len(out) == 1
        _p, ctx = out[0]
        assert ctx.base_vault == "CPMM_QV"  # swapped
        assert ctx.quote_vault == "CPMM_BV"  # swapped
        probe_cache.mark_supported.assert_called_once_with(p.pool_address)

    def test_all_registered_decoder_kinds_are_routable(self, snapshot_stage):
        """Every decoder kind in the registry must have a routing branch in _build_pool_contexts.

        Guards against silently dropping pools when new decoder kinds are registered
        but the if/elif chain is not updated to match.
        """
        stage, _rpc, _snap, _probe_cache = snapshot_stage
        registered_kinds = {spec["kind"] for spec in stage._decoder_registry.values()}
        routable_kinds = {"AMM", "CPMM", "CLMM"}
        assert registered_kinds <= routable_kinds, (
            f"Registered decoder kinds {registered_kinds - routable_kinds} "
            f"have no routing branch in snapshot_stage — pools with these kinds "
            f"will silently fall through to the else branch and be dropped"
        )


class TestSnapshotStageExecuteSnapshots:
    @pytest.mark.asyncio
    async def test_execute_snapshots_prefetch_success_uses_tick_with_prefetched(
        self, snapshot_stage
    ):
        """Prefetch success routes each pool to tick_with_prefetched() and shapes rows."""
        stage, rpc, snapshotter, _probe_cache = snapshot_stage
        now = datetime.now(timezone.utc)
        slot = 123

        p1 = _pool(
            pool_address="P1",
            token1=WSOL_MINT_ADDRESS,
            token2=USDC_MINT_ADDRESS,
            status="ACTIVE",
        )
        p2 = _pool(
            pool_address="P2",
            token1=WSOL_MINT_ADDRESS,
            token2=USDC_MINT_ADDRESS,
            status="ACTIVE",
        )
        c1 = PoolContext(
            pool_id=p1.pool_address,
            kind="AMM",
            pool_state="S1",
            base_vault="B1",
            quote_vault="Q1",
            base_mint=p1.token1_address,
            quote_mint=p1.token2_address,
            base_decimals=9,
            quote_decimals=6,
        )
        c2 = PoolContext(
            pool_id=p2.pool_address,
            kind="AMM",
            pool_state="S2",
            base_vault="B2",
            quote_vault="Q2",
            base_mint=p2.token1_address,
            quote_mint=p2.token2_address,
            base_decimals=9,
            quote_decimals=6,
        )

        rpc.get_multiple_accounts.return_value = {
            "context": {"slot": slot},
            "value": [{"v": 0}, {"v": 1}, {"v": 2}, {"v": 3}, {"v": 4}, {"v": 5}],
        }

        async def _tick_with_prefetched(pool_ctx, _swaps, *, current_slot, prefetched):
            assert current_slot == slot
            assert isinstance(prefetched, dict)
            assert prefetched.get("context", {}).get("slot") == slot
            assert isinstance(prefetched.get("value"), list)
            assert len(prefetched["value"]) <= 3
            return {"slot": slot, "price": Decimal("2"), "tvl_quote": Decimal("100")}

        snapshotter.tick_with_prefetched.side_effect = _tick_with_prefetched

        rows = await stage._execute_snapshots(
            [(p1, c1), (p2, c2)],
            slot=slot,
            tx_counts={"P1": 7},
            slot_time=now,
        )

        assert len(rows) == 2
        assert {r["pool_address"] for r in rows} == {"P1", "P2"}
        for r in rows:
            assert r["timestamp"] == now
            assert r["token1_price_vs_token2"] == Decimal("2")
            assert r["token2_price_vs_token1"] == Decimal("0.5")
            assert r["liquidity_usd"] == Decimal("100")
            assert r["lifecycle_stage"] == 1  # PoolStatus.ACTIVE -> 1
        assert [r for r in rows if r["pool_address"] == "P1"][0]["tx_count_15s"] == 7
        assert [r for r in rows if r["pool_address"] == "P2"][0]["tx_count_15s"] == 0

        snapshotter.tick.assert_not_awaited()
        assert snapshotter.tick_with_prefetched.await_count == 2

    @pytest.mark.asyncio
    async def test_execute_snapshots_prefetch_failure_falls_back_to_tick(
        self, snapshot_stage
    ):
        """Prefetch failure falls back to per-pool tick()."""
        stage, rpc, snapshotter, _probe_cache = snapshot_stage
        now = datetime.now(timezone.utc)
        slot = 555

        p = _pool(pool_address="P_FALLBACK")
        c = PoolContext(
            pool_id=p.pool_address,
            kind="AMM",
            pool_state="S",
            base_vault="B",
            quote_vault="Q",
            base_mint=p.token1_address,
            quote_mint=p.token2_address,
            base_decimals=9,
            quote_decimals=6,
        )

        rpc.get_multiple_accounts.side_effect = RuntimeError("rpc down")
        snapshotter.tick.return_value = {
            "slot": slot,
            "price": Decimal("1"),
            "tvl_quote": Decimal("12"),
        }

        rows = await stage._execute_snapshots(
            [(p, c)], slot=slot, tx_counts={}, slot_time=now
        )

        assert len(rows) == 1
        assert rows[0]["pool_address"] == p.pool_address
        snapshotter.tick.assert_awaited_once()
        snapshotter.tick_with_prefetched.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_execute_snapshots_prefetch_value_not_list_still_uses_tick_with_prefetched(
        self, snapshot_stage
    ):
        """Non-list prefetched 'value' is treated as empty list but still routes via tick_with_prefetched()."""
        stage, rpc, snapshotter, _probe_cache = snapshot_stage
        now = datetime.now(timezone.utc)
        slot = 42

        p = _pool(pool_address="P_PREFETCH_SHAPE")
        c = PoolContext(
            pool_id=p.pool_address,
            kind="AMM",
            pool_state="S",
            base_vault="B",
            quote_vault="Q",
            base_mint=p.token1_address,
            quote_mint=p.token2_address,
            base_decimals=9,
            quote_decimals=6,
        )

        rpc.get_multiple_accounts.return_value = {
            "context": {"slot": slot},
            "value": "not-a-list",
        }

        async def _tick_with_prefetched(_pool_ctx, _swaps, *, current_slot, prefetched):
            assert current_slot == slot
            assert prefetched["value"] == []
            return {"slot": slot, "price": Decimal("3"), "tvl_quote": Decimal("5")}

        snapshotter.tick_with_prefetched.side_effect = _tick_with_prefetched

        rows = await stage._execute_snapshots(
            [(p, c)], slot=slot, tx_counts={}, slot_time=now
        )

        assert len(rows) == 1
        snapshotter.tick_with_prefetched.assert_awaited_once()
        snapshotter.tick.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_execute_snapshots_snapshotter_error_is_skipped_and_metric_inc(
        self, snapshot_stage
    ):
        """Snapshotter errors are caught; the pool's row is dropped and error counter increments."""
        stage, rpc, snapshotter, _probe_cache = snapshot_stage
        now = datetime.now(timezone.utc)
        slot = 999

        p = _pool(pool_address="P_ERR")
        c = PoolContext(
            pool_id=p.pool_address,
            kind="AMM",
            pool_state="S",
            base_vault="B",
            quote_vault="Q",
            base_mint=p.token1_address,
            quote_mint=p.token2_address,
            base_decimals=9,
            quote_decimals=6,
        )

        rpc.get_multiple_accounts.side_effect = RuntimeError("force tick path")
        snapshotter.tick.side_effect = ValueError("bad snapshot")

        counter = MagicMock()
        stage._c_snap_err = MagicMock()
        stage._c_snap_err.labels.return_value = counter

        rows = await stage._execute_snapshots(
            [(p, c)], slot=slot, tx_counts={}, slot_time=now
        )

        assert rows == []
        stage._c_snap_err.labels.assert_called_with(reason="decode")
        counter.inc.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_execute_snapshots_prefetch_failure_uses_tick_and_sets_tx_counts(
        self, snapshot_stage
    ):
        """Prefetch failures fall back to tick(); tx_count_15s is applied from tx_counts map."""
        stage, rpc, snapshotter, _probe_cache = snapshot_stage
        now = datetime.now(timezone.utc)
        slot = 1000

        p = _pool(
            pool_address="P_FALLBACK",
            token1=WSOL_MINT_ADDRESS,
            token2=USDC_MINT_ADDRESS,
            status="ACTIVE",
        )
        c = PoolContext(
            pool_id=p.pool_address,
            kind="AMM",
            pool_state="S",
            base_vault="B",
            quote_vault="Q",
            base_mint=p.token1_address,
            quote_mint=p.token2_address,
            base_decimals=9,
            quote_decimals=6,
        )

        rpc.get_multiple_accounts.side_effect = RuntimeError("prefetch down")

        async def _tick(_ctx, _events, *, current_slot):
            return {
                "slot": current_slot,
                "price": Decimal("2"),
                "tvl_quote": Decimal("10"),
            }

        snapshotter.tick.side_effect = _tick

        rows = await stage._execute_snapshots(
            [(p, c)], slot=slot, tx_counts={p.pool_address: 7}, slot_time=now
        )
        assert len(rows) == 1
        assert rows[0]["pool_address"] == p.pool_address
        assert rows[0]["tx_count_15s"] == 7
        assert rows[0]["token2_price_vs_token1"] == Decimal("0.5")
        snapshotter.tick.assert_awaited_once()
        snapshotter.tick_with_prefetched.assert_not_awaited()


class TestSnapshotStageToTimeseriesRow:
    def test_to_timeseries_row_inverse_price_none_when_missing_or_nonpositive(
        self, snapshot_stage
    ):
        """Inverse price is only computed for positive Decimal prices."""
        stage, _rpc, _snap, _probe_cache = snapshot_stage
        now = datetime.now(timezone.utc)
        p = _pool(pool_address="P_ROW", token2=USDC_MINT_ADDRESS, status="ACTIVE")

        row = stage._to_timeseries_row(
            p, {"slot": 1, "price": Decimal("0"), "tvl_quote": Decimal("1")}, now
        )
        assert row["token2_price_vs_token1"] is None

        row2 = stage._to_timeseries_row(
            p, {"slot": 1, "price": None, "tvl_quote": Decimal("1")}, now
        )
        assert row2["token2_price_vs_token1"] is None

    def test_to_timeseries_row_wsol_quote_uses_canary_price(
        self, monkeypatch, mock_app_config
    ):
        """WSOL-quoted liquidity uses canary SOL price when provided."""
        import helios.orchestrator.pipeline.stages.snapshot_stage as snapshot_stage_module

        def _raise_metrics(*_args, **_kwargs):
            raise RuntimeError("metrics disabled for unit tests")

        monkeypatch.setattr(snapshot_stage_module, "init_metrics", _raise_metrics)

        rpc = create_autospec(RpcClient, instance=True, spec_set=True)
        snapshotter = create_autospec(PoolSnapshotter, instance=True, spec_set=True)
        probe_cache = create_autospec(DecoderProbeCache, instance=True, spec_set=True)

        price_oracle = MagicMock()
        price_oracle.get_canary.return_value = (Decimal("10"),)

        stage = SnapshotStage(
            config=mock_app_config,
            rpc=rpc,
            snapshotter=snapshotter,
            probe_cache=probe_cache,
            price_oracle=price_oracle,
        )

        now = datetime.now(timezone.utc)
        p = _pool(pool_address="P_WSOL", token2=WSOL_MINT_ADDRESS, status="ACTIVE")
        row = stage._to_timeseries_row(
            p, {"slot": 1, "price": Decimal("2"), "tvl_quote": Decimal("3")}, now
        )
        assert row["liquidity_usd"] == Decimal("30")

    def test_to_timeseries_row_usd1_quote_uses_direct_usd_parity(self, snapshot_stage):
        """USD1-quoted liquidity uses direct USD semantics without oracle input."""
        stage, _rpc, _snap, _probe_cache = snapshot_stage

        now = datetime.now(timezone.utc)
        p = _pool(pool_address="P_USD1", token2=USD1_MINT_ADDRESS, status="ACTIVE")
        row = stage._to_timeseries_row(
            p, {"slot": 1, "price": Decimal("2"), "tvl_quote": Decimal("3")}, now
        )
        assert row["liquidity_usd"] == Decimal("3")

    def test_to_timeseries_row_usd1_on_token1_returns_none_under_token2_quote_invariant(
        self, snapshot_stage
    ):
        """Document the pre-existing token2=quote invariant for USD1 pools.

        `_to_timeseries_row` hardcodes `quote_mint = p.token2_address`, so a pool
        row where USD1 lands in token1 cannot resolve to direct USD at this stage.
        Discovery (`QUOTE_TOKEN_ADDRESSES_DEFAULT`-based base/quote classification
        in the CLMM/Pumpswap parsers; `token1=base, token2=quote` insertion in
        `pool_discovery_enhanced`) enforces that invariant upstream, so this
        orientation should not occur in practice for WS1 paths. This test pins
        the current behaviour so any future change to cross-DEX orientation
        handling is an explicit decision, not a silent regression.
        """
        stage, _rpc, _snap, _probe_cache = snapshot_stage

        now = datetime.now(timezone.utc)
        p = _pool(
            pool_address="P_USD1_T1",
            token1=USD1_MINT_ADDRESS,
            token2="MEME_MINT",
            status="ACTIVE",
        )
        row = stage._to_timeseries_row(
            p, {"slot": 1, "price": Decimal("2"), "tvl_quote": Decimal("3")}, now
        )
        assert row["liquidity_usd"] is None

    def test_to_timeseries_row_price_resolver_error_sets_liquidity_none(
        self, snapshot_stage, monkeypatch
    ):
        """Exceptions from PriceResolver.calculate_usd_metrics() are swallowed."""
        stage, _rpc, _snap, _probe_cache = snapshot_stage

        def _boom(*_args, **_kwargs):
            raise RuntimeError("resolver failed")

        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.snapshot_stage.PriceResolver.calculate_usd_metrics",
            _boom,
        )

        now = datetime.now(timezone.utc)
        p = _pool(
            pool_address="P_RESOLVER_ERR", token2=USDC_MINT_ADDRESS, status="ACTIVE"
        )
        row = stage._to_timeseries_row(
            p, {"slot": 1, "price": Decimal("1"), "tvl_quote": Decimal("1")}, now
        )
        assert row["liquidity_usd"] is None

    def test_to_timeseries_row_sets_liquidity_from_price_resolver(
        self, snapshot_stage, monkeypatch
    ):
        """Normal path forwards tvl_quote/quote_mint into PriceResolver.calculate_usd_metrics()."""
        stage, _rpc, _snap, _probe_cache = snapshot_stage

        calls = {}

        def _ok(calc_in, sol_price):
            calls["calc_in"] = calc_in
            calls["sol_price"] = sol_price
            return {"liquidity_usd": Decimal("123.45")}

        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.snapshot_stage.PriceResolver.calculate_usd_metrics",
            _ok,
        )

        now = datetime.now(timezone.utc)
        p = _pool(pool_address="P_USDC", token2=USDC_MINT_ADDRESS, status="ACTIVE")
        row = stage._to_timeseries_row(
            p, {"slot": 1, "price": Decimal("2"), "tvl_quote": Decimal("10")}, now
        )
        assert row["liquidity_usd"] == Decimal("123.45")
        assert calls["calc_in"]["tvl_quote"] == Decimal("10")
        assert calls["calc_in"]["quote_mint"] == USDC_MINT_ADDRESS
        assert calls["sol_price"] is None

    def test_to_timeseries_row_uses_validation_harness_fallback_sol_price(
        self, snapshot_stage, monkeypatch
    ):
        """Validation harness mode uses the configured SOL/USD fallback for WSOL liquidity."""
        stage, _rpc, _snap, _probe_cache = snapshot_stage
        stage._config.VALIDATION_HARNESS_MODE = True
        stage._config.SOL_USD_FALLBACK_DISPLAY = Decimal("210")

        calls = {}

        def _ok(calc_in, sol_price):
            calls["calc_in"] = calc_in
            calls["sol_price"] = sol_price
            return {"liquidity_usd": Decimal("456.78")}

        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.snapshot_stage.PriceResolver.calculate_usd_metrics",
            _ok,
        )

        now = datetime.now(timezone.utc)
        p = _pool(pool_address="P_WSOL", token2=WSOL_MINT_ADDRESS, status="ACTIVE")
        row = stage._to_timeseries_row(
            p, {"slot": 1, "price": Decimal("2"), "tvl_quote": Decimal("10")}, now
        )

        assert row["liquidity_usd"] == Decimal("456.78")
        assert calls["calc_in"]["quote_mint"] == WSOL_MINT_ADDRESS
        assert calls["sol_price"] == Decimal("210")

    def test_to_timeseries_row_resolved_liquidity_uses_token1_settlement_side(
        self, snapshot_stage, monkeypatch
    ):
        """Resolved-liquidity mode converts raw reserves into settlement-side units."""
        stage, _rpc, _snap, _probe_cache = snapshot_stage
        stage._config.SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT = True

        calls = {}

        def _ok(calc_in, sol_price):
            calls["calc_in"] = calc_in
            calls["sol_price"] = sol_price
            return {"liquidity_usd": Decimal("600")}

        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.snapshot_stage.PriceResolver.calculate_usd_metrics",
            _ok,
        )

        now = datetime.now(timezone.utc)
        p = _pool(
            pool_address="P_RESOLVED_TOKEN1",
            token1=WSOL_MINT_ADDRESS,
            token2="MEME_MINT",
            status="ACTIVE",
            settlement_mint=WSOL_MINT_ADDRESS,
            settlement_side="token1",
            pair_role_version=1,
        )

        row = stage._to_timeseries_row(
            p,
            {
                "slot": 1,
                "base_reserve": Decimal("2"),
                "quote_reserve": Decimal("100"),
                "price": Decimal("50"),
                "tvl_quote": Decimal("200"),
            },
            now,
        )

        assert row["liquidity_usd"] == Decimal("600")
        assert row["token1_price_vs_token2"] == Decimal("50")
        assert row["token2_price_vs_token1"] == Decimal("0.02")
        assert calls["calc_in"]["tvl_quote"] == Decimal("4")
        assert calls["calc_in"]["quote_mint"] == WSOL_MINT_ADDRESS
        assert calls["sol_price"] is None

    def test_to_timeseries_row_resolved_liquidity_keeps_token2_settlement_shape(
        self, snapshot_stage, monkeypatch
    ):
        """Already-canonical pools keep the legacy token2 liquidity semantics."""
        stage, _rpc, _snap, _probe_cache = snapshot_stage
        stage._config.SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT = True

        calls = {}

        def _ok(calc_in, sol_price):
            calls["calc_in"] = calc_in
            calls["sol_price"] = sol_price
            return {"liquidity_usd": Decimal("123.45")}

        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.snapshot_stage.PriceResolver.calculate_usd_metrics",
            _ok,
        )

        now = datetime.now(timezone.utc)
        p = _pool(
            pool_address="P_RESOLVED_TOKEN2",
            token2=USDC_MINT_ADDRESS,
            status="ACTIVE",
            settlement_mint=USDC_MINT_ADDRESS,
            settlement_side="token2",
            pair_role_version=1,
        )

        row = stage._to_timeseries_row(
            p,
            {"slot": 1, "price": Decimal("2"), "tvl_quote": Decimal("10")},
            now,
        )

        assert row["liquidity_usd"] == Decimal("123.45")
        assert calls["calc_in"]["tvl_quote"] == Decimal("10")
        assert calls["calc_in"]["quote_mint"] == USDC_MINT_ADDRESS
        assert calls["sol_price"] is None

    def test_to_timeseries_row_resolved_liquidity_keeps_reference_pools_on_legacy_path(
        self, snapshot_stage, monkeypatch
    ):
        """Reference pools must not take the resolved-liquidity path."""
        stage, _rpc, _snap, _probe_cache = snapshot_stage
        stage._config.SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT = True

        calls = {}

        def _ok(calc_in, sol_price):
            calls["calc_in"] = calc_in
            calls["sol_price"] = sol_price
            return {"liquidity_usd": Decimal("3")}

        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.snapshot_stage.PriceResolver.calculate_usd_metrics",
            _ok,
        )

        now = datetime.now(timezone.utc)
        p = _pool(
            pool_address="P_REFERENCE",
            token1=WSOL_MINT_ADDRESS,
            token2=USDC_MINT_ADDRESS,
            status="ACTIVE",
            is_reference_pool=True,
            pair_role_version=1,
        )

        row = stage._to_timeseries_row(
            p, {"slot": 1, "price": Decimal("2"), "tvl_quote": Decimal("3")}, now
        )

        assert row["liquidity_usd"] == Decimal("3")
        assert calls["calc_in"]["tvl_quote"] == Decimal("3")
        assert calls["calc_in"]["quote_mint"] == USDC_MINT_ADDRESS
        assert calls["sol_price"] is None

    def test_to_timeseries_row_resolved_liquidity_missing_price_fails_closed(
        self, snapshot_stage, monkeypatch
    ):
        """Token1-settlement rows do not fall back to raw token2 assumptions."""
        stage, _rpc, _snap, _probe_cache = snapshot_stage
        stage._config.SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT = True

        calc = MagicMock(return_value={"liquidity_usd": Decimal("1")})
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.snapshot_stage.PriceResolver.calculate_usd_metrics",
            calc,
        )

        now = datetime.now(timezone.utc)
        p = _pool(
            pool_address="P_TOKEN1_NO_PRICE",
            token1=WSOL_MINT_ADDRESS,
            token2="MEME_MINT",
            status="ACTIVE",
            settlement_mint=WSOL_MINT_ADDRESS,
            settlement_side="token1",
            pair_role_version=1,
        )

        row = stage._to_timeseries_row(
            p,
            {
                "slot": 1,
                "base_reserve": Decimal("2"),
                "quote_reserve": Decimal("100"),
                "price": None,
                "tvl_quote": Decimal("200"),
            },
            now,
        )

        assert row["liquidity_usd"] is None
        calc.assert_not_called()

    def test_to_timeseries_row_resolved_liquidity_inconsistent_row_fails_closed(
        self, snapshot_stage, monkeypatch
    ):
        """Impossible resolved rows do not silently fall back to token2 quote mode."""
        stage, _rpc, _snap, _probe_cache = snapshot_stage
        stage._config.SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT = True

        calc = MagicMock(return_value={"liquidity_usd": Decimal("1")})
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.snapshot_stage.PriceResolver.calculate_usd_metrics",
            calc,
        )

        now = datetime.now(timezone.utc)
        p = _pool(
            pool_address="P_INCONSISTENT_ROLE",
            token1=WSOL_MINT_ADDRESS,
            token2="MEME_MINT",
            status="ACTIVE",
            settlement_mint=USDC_MINT_ADDRESS,
            settlement_side="token1",
            pair_role_version=1,
        )

        row = stage._to_timeseries_row(
            p,
            {
                "slot": 1,
                "base_reserve": Decimal("2"),
                "quote_reserve": Decimal("100"),
                "price": Decimal("50"),
                "tvl_quote": Decimal("200"),
            },
            now,
        )

        assert row["liquidity_usd"] is None
        calc.assert_not_called()

    def test_to_timeseries_row_resolved_liquidity_unresolved_row_fails_closed(
        self, snapshot_stage, monkeypatch
    ):
        """Legacy/unresolved rows do not silently reuse token2 liquidity when flagged on."""
        stage, _rpc, _snap, _probe_cache = snapshot_stage
        stage._config.SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT = True

        calc = MagicMock(return_value={"liquidity_usd": Decimal("1")})
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.snapshot_stage.PriceResolver.calculate_usd_metrics",
            calc,
        )

        now = datetime.now(timezone.utc)
        p = _pool(
            pool_address="P_UNRESOLVED_ROLE",
            token1=WSOL_MINT_ADDRESS,
            token2="MEME_MINT",
            status="ACTIVE",
            pair_role_version=0,
        )

        row = stage._to_timeseries_row(
            p,
            {
                "slot": 1,
                "base_reserve": Decimal("2"),
                "quote_reserve": Decimal("100"),
                "price": Decimal("50"),
                "tvl_quote": Decimal("200"),
            },
            now,
        )

        assert row["liquidity_usd"] is None
        calc.assert_not_called()

    def test_to_timeseries_row_pool_status_error_sets_lifecycle_none(
        self, snapshot_stage, monkeypatch
    ):
        """Exceptions from PoolStatus.get_stage_code() are swallowed."""
        stage, _rpc, _snap, _probe_cache = snapshot_stage

        def _boom(_status: str):
            raise RuntimeError("status mapping failed")

        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.snapshot_stage.PoolStatus.get_stage_code",
            _boom,
        )

        now = datetime.now(timezone.utc)
        p = _pool(
            pool_address="P_STATUS_ERR", token2=USDC_MINT_ADDRESS, status="ACTIVE"
        )
        row = stage._to_timeseries_row(
            p, {"slot": 1, "price": Decimal("1"), "tvl_quote": Decimal("1")}, now
        )
        assert row["lifecycle_stage"] is None


# ────────────────────────────────────────────────────────────────────────────
# Metrics-emission coverage
# ────────────────────────────────────────────────────────────────────────────


class TestSnapshotStageMetricsPaths:
    """Tests targeting the ``if self._c_X is not None`` branches (and their
    ``except Exception: pass`` guards) inside _build_pool_contexts.

    Uses ``snapshot_stage_with_metrics`` for working counters and broken-counter
    variants for the defensive except guards.
    """

    # ── no-spec broken metrics (lines 235-236) ──────────────────────────────

    @pytest.mark.asyncio
    async def test_no_spec_broken_metrics_swallowed(self, snapshot_stage_with_metrics):
        """Broken metrics in unknown-program path still mark pool unsupported."""
        stage, _, _, pc, metrics = snapshot_stage_with_metrics
        _, _, probe, _, _, _, _ = metrics
        probe.labels.side_effect = RuntimeError("metrics broken")

        out = await stage._build_pool_contexts(
            [_pool(program_id="UNKNOWN")], decimals_map={}
        )
        assert out == []
        pc.mark_unsupported.assert_called_once()

    # ── empty-account metrics (lines 247, 253, 259, 263-265) ────────────────

    @pytest.mark.asyncio
    async def test_empty_account_emits_metrics(self, snapshot_stage_with_metrics):
        """Empty RPC response fires probe/failure/latency/snap_err counters."""
        stage, rpc, _, _, metrics = snapshot_stage_with_metrics
        snap_err, _, probe, _, _, failure, hist = metrics
        p = _pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": None}

        await stage._build_pool_contexts([p], decimals_map={})

        probe.labels.assert_any_call(
            program=p.program_id, decoder_kind="AMM", outcome="unsupported"
        )
        failure.labels.assert_any_call(
            program=p.program_id, decoder_kind="AMM", reason="empty_account"
        )
        hist.labels.assert_any_call(program=p.program_id, decoder_kind="AMM")
        snap_err.labels.assert_any_call(reason="decode")

    @pytest.mark.asyncio
    async def test_empty_account_broken_metrics_swallowed(
        self, snapshot_stage_with_metrics
    ):
        """Broken metrics in empty-account path still mark pool unsupported."""
        stage, rpc, _, pc, metrics = snapshot_stage_with_metrics
        _, _, probe, _, _, _, _ = metrics
        probe.labels.side_effect = RuntimeError("boom")
        rpc.call.return_value = {"value": None}

        out = await stage._build_pool_contexts(
            [_pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)], decimals_map={}
        )
        assert out == []
        pc.mark_unsupported.assert_called_once()

    # ── data-not-list metrics (lines 272, 278, 284, 288-290) ────────────────

    @pytest.mark.asyncio
    async def test_data_not_list_emits_metrics(self, snapshot_stage_with_metrics):
        """Non-list data payload fires probe/failure metrics."""
        stage, rpc, _, _, metrics = snapshot_stage_with_metrics
        _, _, _, _, _, failure, _ = metrics
        p = _pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": "not-a-list"}}

        await stage._build_pool_contexts([p], decimals_map={})

        failure.labels.assert_any_call(
            program=p.program_id, decoder_kind="AMM", reason="empty_account"
        )

    @pytest.mark.asyncio
    async def test_data_not_list_broken_metrics_swallowed(
        self, snapshot_stage_with_metrics
    ):
        """Broken metrics in data-not-list path still mark pool unsupported."""
        stage, rpc, _, pc, metrics = snapshot_stage_with_metrics
        _, _, probe, _, _, _, _ = metrics
        probe.labels.side_effect = RuntimeError("boom")
        rpc.call.return_value = {"value": {"data": "not-a-list"}}

        out = await stage._build_pool_contexts(
            [_pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)], decimals_map={}
        )
        assert out == []
        pc.mark_unsupported.assert_called_once()

    # ── bad-base64 metrics (lines 300, 306, 312, 316-318) ───────────────────

    @pytest.mark.asyncio
    async def test_bad_base64_emits_metrics(
        self, snapshot_stage_with_metrics, monkeypatch
    ):
        """Invalid base64 fires failure counter with reason=bad_encoding."""
        import helios.orchestrator.pipeline.stages.snapshot_stage as ssm

        monkeypatch.setattr(
            ssm,
            "base64",
            MagicMock(b64decode=MagicMock(side_effect=Exception("bad b64"))),
        )
        stage, rpc, _, _, metrics = snapshot_stage_with_metrics
        _, _, _, _, _, failure, _ = metrics
        rpc.call.return_value = {"value": {"data": [_b64()]}}

        await stage._build_pool_contexts(
            [_pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)], decimals_map={}
        )

        failure.labels.assert_any_call(
            program=RAYDIUM_V4_PROGRAM_DEFAULT,
            decoder_kind="AMM",
            reason="bad_encoding",
        )

    @pytest.mark.asyncio
    async def test_bad_base64_broken_metrics_swallowed(
        self, snapshot_stage_with_metrics, monkeypatch
    ):
        """Broken metrics in bad-base64 path still mark pool unsupported."""
        import helios.orchestrator.pipeline.stages.snapshot_stage as ssm

        monkeypatch.setattr(
            ssm,
            "base64",
            MagicMock(b64decode=MagicMock(side_effect=Exception("bad b64"))),
        )
        stage, rpc, _, pc, metrics = snapshot_stage_with_metrics
        _, _, probe, _, _, _, _ = metrics
        probe.labels.side_effect = RuntimeError("boom")
        rpc.call.return_value = {"value": {"data": [_b64()]}}

        out = await stage._build_pool_contexts(
            [_pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)], decimals_map={}
        )
        assert out == []
        pc.mark_unsupported.assert_called_once()

    # ── AMM decoder exception metrics (lines 332, 338, 344, 348-350) ────────

    @pytest.mark.asyncio
    async def test_amm_decode_exception_emits_metrics(
        self, snapshot_stage_with_metrics
    ):
        """AMM decoder exception fires failure counter with reason=exception."""
        stage, rpc, _, _, metrics = snapshot_stage_with_metrics
        _, _, _, _, _, failure, _ = metrics
        p = _pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}
        stage._decoder_registry[p.program_id]["state_decoder"] = MagicMock(
            side_effect=ValueError("bad")
        )

        await stage._build_pool_contexts([p], decimals_map={})

        failure.labels.assert_any_call(
            program=p.program_id, decoder_kind="AMM", reason="exception"
        )

    @pytest.mark.asyncio
    async def test_amm_decode_exception_broken_metrics_swallowed(
        self, snapshot_stage_with_metrics
    ):
        """Broken metrics in AMM decode-exception path still mark unsupported."""
        stage, rpc, _, pc, metrics = snapshot_stage_with_metrics
        _, _, probe, _, _, _, _ = metrics
        probe.labels.side_effect = RuntimeError("boom")
        p = _pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}
        stage._decoder_registry[p.program_id]["state_decoder"] = MagicMock(
            side_effect=ValueError("bad")
        )

        out = await stage._build_pool_contexts([p], decimals_map={})
        assert out == []
        pc.mark_unsupported.assert_called_once()

    # ── CPMM decoder exception metrics (lines 378-407) ──────────────────────

    @pytest.mark.asyncio
    async def test_cpmm_decode_exception_emits_metrics(
        self, snapshot_stage_with_metrics
    ):
        """CPMM decoder exception fires failure counter and marks unsupported."""
        stage, rpc, _, pc, metrics = snapshot_stage_with_metrics
        _, _, _, _, _, failure, _ = metrics
        p = _pool(program_id=RAYDIUM_CPMM_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}
        stage._decoder_registry[p.program_id]["state_decoder"] = MagicMock(
            side_effect=ValueError("bad cpmm")
        )

        await stage._build_pool_contexts([p], decimals_map={})

        failure.labels.assert_any_call(
            program=p.program_id, decoder_kind="CPMM", reason="exception"
        )
        pc.mark_unsupported.assert_called_once()

    @pytest.mark.asyncio
    async def test_cpmm_decode_exception_broken_metrics_swallowed(
        self, snapshot_stage_with_metrics
    ):
        """Broken metrics in CPMM decode-exception path still mark unsupported."""
        stage, rpc, _, pc, metrics = snapshot_stage_with_metrics
        _, _, probe, _, _, _, _ = metrics
        probe.labels.side_effect = RuntimeError("boom")
        p = _pool(program_id=RAYDIUM_CPMM_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}
        stage._decoder_registry[p.program_id]["state_decoder"] = MagicMock(
            side_effect=ValueError("bad cpmm")
        )

        out = await stage._build_pool_contexts([p], decimals_map={})
        assert out == []
        pc.mark_unsupported.assert_called_once()

    # ── CLMM decoder exception metrics (lines 447, 453, 459, 463-465) ──────

    @pytest.mark.asyncio
    async def test_clmm_decode_exception_emits_metrics(
        self, snapshot_stage_with_metrics
    ):
        """CLMM decoder exception fires failure counter."""
        stage, rpc, _, _, metrics = snapshot_stage_with_metrics
        _, _, _, _, _, failure, _ = metrics
        p = _pool(program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}
        stage._decoder_registry[p.program_id]["state_decoder"] = MagicMock(
            side_effect=ValueError("bad clmm")
        )

        await stage._build_pool_contexts([p], decimals_map={})

        failure.labels.assert_any_call(
            program=p.program_id, decoder_kind="CLMM", reason="exception"
        )

    @pytest.mark.asyncio
    async def test_clmm_decode_exception_broken_metrics_swallowed(
        self, snapshot_stage_with_metrics
    ):
        """Broken metrics in CLMM decode-exception path still mark unsupported."""
        stage, rpc, _, pc, metrics = snapshot_stage_with_metrics
        _, _, probe, _, _, _, _ = metrics
        probe.labels.side_effect = RuntimeError("boom")
        p = _pool(program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}
        stage._decoder_registry[p.program_id]["state_decoder"] = MagicMock(
            side_effect=ValueError("bad clmm")
        )

        out = await stage._build_pool_contexts([p], decimals_map={})
        assert out == []
        pc.mark_unsupported.assert_called_once()

    # ── missing-fields metrics (lines 537, 543, 549, 553-555) ───────────────

    @pytest.mark.asyncio
    async def test_missing_fields_emits_metrics(self, snapshot_stage_with_metrics):
        """Decoded state with missing vaults fires failure counter (reason=missing_fields)."""
        stage, rpc, _, _, metrics = snapshot_stage_with_metrics
        _, _, _, _, _, failure, _ = metrics
        p = _pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}
        stage._decoder_registry[p.program_id]["state_decoder"] = lambda *a, **k: (
            SimpleNamespace(base_vault=None, quote_vault="QV")
        )

        await stage._build_pool_contexts([p], decimals_map={})

        failure.labels.assert_any_call(
            program=p.program_id, decoder_kind="AMM", reason="missing_fields"
        )

    @pytest.mark.asyncio
    async def test_missing_fields_broken_metrics_swallowed(
        self, snapshot_stage_with_metrics
    ):
        """Broken metrics in missing-fields path don't crash."""
        stage, rpc, _, _, metrics = snapshot_stage_with_metrics
        _, _, probe, _, _, _, _ = metrics
        probe.labels.side_effect = RuntimeError("boom")
        p = _pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}
        stage._decoder_registry[p.program_id]["state_decoder"] = lambda *a, **k: (
            SimpleNamespace(base_vault=None, quote_vault="QV")
        )

        out = await stage._build_pool_contexts([p], decimals_map={})
        assert out == []

    # ── outer exception metrics (lines 561, 567, 573, 577-579) ──────────────

    @pytest.mark.asyncio
    async def test_outer_exception_emits_metrics(self, snapshot_stage_with_metrics):
        """RPC call failure (outer except) fires probe/failure metrics."""
        stage, rpc, _, _, metrics = snapshot_stage_with_metrics
        _, _, _, _, _, failure, _ = metrics
        p = _pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.side_effect = RuntimeError("rpc down")

        await stage._build_pool_contexts([p], decimals_map={})

        failure.labels.assert_any_call(
            program=p.program_id, decoder_kind="AMM", reason="exception"
        )

    @pytest.mark.asyncio
    async def test_outer_retryable_exception_emits_transient_metrics(
        self, snapshot_stage_with_metrics
    ):
        """Retryable outer probe failures emit transient metrics without poisoning the cache."""
        stage, rpc, _, pc, metrics = snapshot_stage_with_metrics
        _snap_err, _decimals_unknown, probe, _attempts, _success, failure, _hist = (
            metrics
        )
        p = _pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.side_effect = _response_error(status=429, message="Too Many Requests")

        await stage._build_pool_contexts([p], decimals_map={})

        probe.labels.assert_any_call(
            program=p.program_id, decoder_kind="AMM", outcome="transient"
        )
        failure.labels.assert_any_call(
            program=p.program_id,
            decoder_kind="AMM",
            reason="transient_exception",
        )
        pc.mark_unsupported.assert_not_called()

    @pytest.mark.asyncio
    async def test_outer_retryable_rpc_error_payload_emits_transient_metrics(
        self, snapshot_stage_with_metrics
    ):
        """Retryable JSON-RPC error payloads stay transient in outer exception handling."""
        stage, rpc, _, pc, metrics = snapshot_stage_with_metrics
        _snap_err, _decimals_unknown, probe, _attempts, _success, failure, _hist = (
            metrics
        )
        p = _pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.side_effect = RpcResponseError(
            "getAccountInfo",
            {"code": -32005, "message": "Node is behind, try again"},
            retryable=True,
        )

        await stage._build_pool_contexts([p], decimals_map={})

        probe.labels.assert_any_call(
            program=p.program_id, decoder_kind="AMM", outcome="transient"
        )
        failure.labels.assert_any_call(
            program=p.program_id,
            decoder_kind="AMM",
            reason="transient_exception",
        )
        pc.mark_unsupported.assert_not_called()

    @pytest.mark.asyncio
    async def test_outer_exception_broken_metrics_swallowed(
        self, snapshot_stage_with_metrics
    ):
        """Broken metrics in outer-exception path still mark unsupported."""
        stage, rpc, _, pc, metrics = snapshot_stage_with_metrics
        _, _, probe, _, _, _, _ = metrics
        probe.labels.side_effect = RuntimeError("boom")
        rpc.call.side_effect = RuntimeError("rpc down")

        out = await stage._build_pool_contexts(
            [_pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)], decimals_map={}
        )
        assert out == []
        pc.mark_unsupported.assert_called_once()

    # ── success-path metrics (lines 508-522) ────────────────────────────────

    @pytest.mark.asyncio
    async def test_success_path_emits_all_metrics(self, snapshot_stage_with_metrics):
        """Successful decode emits probe(supported)/success/latency counters."""
        stage, rpc, _, pc, metrics = snapshot_stage_with_metrics
        _, _, probe, _, success, _, hist = metrics
        p = _pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}
        stage._decoder_registry[p.program_id]["state_decoder"] = lambda *a, **k: (
            SimpleNamespace(base_vault="BV", quote_vault="QV")
        )

        out = await stage._build_pool_contexts(
            [p], decimals_map={p.token1_address: 9, p.token2_address: 6}
        )
        assert len(out) == 1

        probe.labels.assert_any_call(
            program=p.program_id, decoder_kind="AMM", outcome="supported"
        )
        success.labels.assert_any_call(program=p.program_id, decoder_kind="AMM")
        hist.labels.assert_any_call(program=p.program_id, decoder_kind="AMM")
        hist.observe.assert_called()

    @pytest.mark.asyncio
    async def test_success_path_broken_metrics_swallowed(
        self, snapshot_stage_with_metrics
    ):
        """Broken success-path metrics don't prevent PoolContext creation."""
        stage, rpc, _, pc, metrics = snapshot_stage_with_metrics
        _, _, probe, _, _, _, _ = metrics
        probe.labels.side_effect = RuntimeError("boom")
        p = _pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}
        stage._decoder_registry[p.program_id]["state_decoder"] = lambda *a, **k: (
            SimpleNamespace(base_vault="BV", quote_vault="QV")
        )

        out = await stage._build_pool_contexts(
            [p], decimals_map={p.token1_address: 9, p.token2_address: 6}
        )
        assert len(out) == 1
        pc.mark_supported.assert_called_once()

    # ── missing-decimals metrics (lines 488-504) ────────────────────────────

    @pytest.mark.asyncio
    async def test_missing_decimals_emits_metric(self, snapshot_stage_with_metrics):
        """Unknown decimals fire decimals_unknown counter and skip pool."""
        stage, rpc, _, _, metrics = snapshot_stage_with_metrics
        _, dec_unk, _, _, _, _, _ = metrics
        p = _pool(
            program_id=RAYDIUM_V4_PROGRAM_DEFAULT,
            token1="UNKNOWN_MINT_A",
            token2="UNKNOWN_MINT_B",
        )
        rpc.call.return_value = {"value": {"data": [_b64()]}}
        stage._decoder_registry[p.program_id]["state_decoder"] = lambda *a, **k: (
            SimpleNamespace(base_vault="BV", quote_vault="QV")
        )

        out = await stage._build_pool_contexts([p], decimals_map={})
        assert out == []
        dec_unk.labels.assert_any_call(component="snapshot_stage")

    @pytest.mark.asyncio
    async def test_missing_decimals_broken_metric_swallowed(
        self, snapshot_stage_with_metrics
    ):
        """Broken decimals_unknown metric doesn't prevent pool skip."""
        stage, rpc, _, _, metrics = snapshot_stage_with_metrics
        _, dec_unk, _, _, _, _, _ = metrics
        dec_unk.labels.side_effect = RuntimeError("boom")
        p = _pool(
            program_id=RAYDIUM_V4_PROGRAM_DEFAULT,
            token1="UNKNOWN_MINT_A",
            token2="UNKNOWN_MINT_B",
        )
        rpc.call.return_value = {"value": {"data": [_b64()]}}
        stage._decoder_registry[p.program_id]["state_decoder"] = lambda *a, **k: (
            SimpleNamespace(base_vault="BV", quote_vault="QV")
        )

        out = await stage._build_pool_contexts([p], decimals_map={})
        assert out == []


# ────────────────────────────────────────────────────────────────────────────
# Edge cases and poison pills
# ────────────────────────────────────────────────────────────────────────────


class TestSnapshotStageEdgeCasesAndPoisonPills:
    """Orientation guard exceptions, unknown kinds, poisoned states, etc."""

    # ── Orientation guard exceptions (AMM: lines 372-373, CPMM: lines 419-420)

    @pytest.mark.asyncio
    async def test_amm_orientation_guard_exception_swallowed(self, snapshot_stage):
        """Property that raises during orientation check is swallowed; vaults unchanged."""
        stage, rpc, _, pc = snapshot_stage
        p = _pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}

        class _Poisoned:
            base_vault = "BV"
            quote_vault = "QV"

            @property
            def base_mint(self):
                raise RuntimeError("property explodes")

            @property
            def quote_mint(self):
                raise RuntimeError("property explodes")

        stage._decoder_registry[p.program_id][
            "state_decoder"
        ] = lambda *a, **k: _Poisoned()

        out = await stage._build_pool_contexts(
            [p], decimals_map={p.token1_address: 9, p.token2_address: 6}
        )
        assert len(out) == 1
        _, ctx = out[0]
        assert ctx.base_vault == "BV"
        assert ctx.quote_vault == "QV"
        pc.mark_supported.assert_called_once()

    @pytest.mark.asyncio
    async def test_cpmm_orientation_guard_exception_swallowed(self, snapshot_stage):
        """CPMM orientation guard exception swallowed; vaults unchanged."""
        stage, rpc, _, pc = snapshot_stage
        p = _pool(program_id=RAYDIUM_CPMM_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}

        class _Poisoned:
            base_vault = "BV"
            quote_vault = "QV"

            @property
            def base_mint(self):
                raise RuntimeError("property explodes")

            @property
            def quote_mint(self):
                raise RuntimeError("property explodes")

        stage._decoder_registry[p.program_id][
            "state_decoder"
        ] = lambda *a, **k: _Poisoned()

        out = await stage._build_pool_contexts(
            [p], decimals_map={p.token1_address: 9, p.token2_address: 6}
        )
        assert len(out) == 1
        _, ctx = out[0]
        assert ctx.base_vault == "BV"
        assert ctx.quote_vault == "QV"

    # ── CPMM decoder exception without metrics (lines 378, 400-407) ─────────

    @pytest.mark.asyncio
    async def test_cpmm_decoder_exception_marks_unsupported(self, snapshot_stage):
        """CPMM decoder exceptions mark pool UNSUPPORTED."""
        stage, rpc, _, pc = snapshot_stage
        p = _pool(program_id=RAYDIUM_CPMM_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}
        stage._decoder_registry[p.program_id]["state_decoder"] = MagicMock(
            side_effect=ValueError("cpmm decode failed")
        )

        out = await stage._build_pool_contexts([p], decimals_map={})
        assert out == []
        pc.mark_unsupported.assert_called_once()

    # ── Unknown decoder kind (lines 477-478) ────────────────────────────────

    @pytest.mark.asyncio
    async def test_unknown_decoder_kind_falls_through_to_unsupported(
        self, snapshot_stage
    ):
        """Registry entry with unrecognized kind falls to else branch and marks unsupported."""
        stage, rpc, _, pc = snapshot_stage
        p = _pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": [_b64()]}}
        stage._decoder_registry[p.program_id]["kind"] = "HYBRID"

        out = await stage._build_pool_contexts(
            [p], decimals_map={p.token1_address: 9, p.token2_address: 6}
        )
        assert out == []
        pc.mark_unsupported.assert_called_once()

    # ── Missing decimals without metrics (lines 488-504) ────────────────────

    @pytest.mark.asyncio
    async def test_missing_decimals_skips_pool(self, snapshot_stage):
        """Unknown decimals for non-well-known mints skip the pool."""
        stage, rpc, _, _ = snapshot_stage
        p = _pool(
            program_id=RAYDIUM_V4_PROGRAM_DEFAULT,
            token1="UNKNOWN_MINT_A",
            token2="UNKNOWN_MINT_B",
        )
        rpc.call.return_value = {"value": {"data": [_b64()]}}
        stage._decoder_registry[p.program_id]["state_decoder"] = lambda *a, **k: (
            SimpleNamespace(base_vault="BV", quote_vault="QV")
        )

        out = await stage._build_pool_contexts([p], decimals_map={})
        assert out == []

    # ── Canary oracle exception (lines 686-687) ────────────────────────────

    def test_to_timeseries_row_canary_exception_falls_back(
        self, monkeypatch, mock_app_config
    ):
        """Exception from price_oracle.get_canary() is swallowed; sol_price=None."""
        import helios.orchestrator.pipeline.stages.snapshot_stage as ssm

        def _raise_metrics(*_a, **_k):
            raise RuntimeError("metrics disabled")

        monkeypatch.setattr(ssm, "init_metrics", _raise_metrics)

        oracle = MagicMock()
        oracle.get_canary.side_effect = RuntimeError("canary dead")

        stage = SnapshotStage(
            config=mock_app_config,
            rpc=create_autospec(RpcClient, instance=True, spec_set=True),
            snapshotter=create_autospec(PoolSnapshotter, instance=True, spec_set=True),
            probe_cache=create_autospec(
                DecoderProbeCache, instance=True, spec_set=True
            ),
            price_oracle=oracle,
        )

        now = datetime.now(timezone.utc)
        p = _pool(pool_address="P_CANARY", token2=USDC_MINT_ADDRESS, status="ACTIVE")
        row = stage._to_timeseries_row(
            p, {"slot": 1, "price": Decimal("2"), "tvl_quote": Decimal("10")}, now
        )
        assert row is not None
        assert row["pool_address"] == "P_CANARY"
        # sol_price fell back to None; direct-USD quote → liquidity_usd still computed
        assert row["liquidity_usd"] is not None

    # ── Snapshotter error with broken metrics (lines 653-654) ───────────────

    @pytest.mark.asyncio
    async def test_execute_snapshots_error_broken_metrics_swallowed(
        self, snapshot_stage
    ):
        """Snapshotter error + broken snap_err counter → both exceptions swallowed."""
        stage, rpc, snapshotter, _ = snapshot_stage
        now = datetime.now(timezone.utc)
        p = _pool(pool_address="P_ERR_MET")
        c = PoolContext(
            pool_id=p.pool_address,
            kind="AMM",
            pool_state="S",
            base_vault="B",
            quote_vault="Q",
            base_mint=p.token1_address,
            quote_mint=p.token2_address,
            base_decimals=9,
            quote_decimals=6,
        )
        rpc.get_multiple_accounts.side_effect = RuntimeError("prefetch fail")
        snapshotter.tick.side_effect = ValueError("bad snapshot")
        stage._c_snap_err = MagicMock()
        stage._c_snap_err.labels.side_effect = RuntimeError("metrics broken")

        rows = await stage._execute_snapshots(
            [(p, c)], slot=999, tx_counts={}, slot_time=now
        )
        assert rows == []

    # ── Poison pill: partial success across multiple pools ──────────────────

    @pytest.mark.asyncio
    async def test_partial_decode_success_mixed_pools(self, snapshot_stage):
        """One pool decodes successfully while another fails; only good pool returned."""
        stage, rpc, _, pc = snapshot_stage
        p_good = _pool(pool_address="P_GOOD", program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        p_bad = _pool(pool_address="P_BAD", program_id="UNKNOWN_PROGRAM")
        rpc.call.return_value = {"value": {"data": [_b64()]}}
        stage._decoder_registry[RAYDIUM_V4_PROGRAM_DEFAULT]["state_decoder"] = (
            lambda *a, **k: SimpleNamespace(base_vault="BV", quote_vault="QV")
        )

        out = await stage._build_pool_contexts(
            [p_good, p_bad],
            decimals_map={
                p_good.token1_address: 9,
                p_good.token2_address: 6,
            },
        )
        assert len(out) == 1
        assert out[0][0].pool_address == "P_GOOD"

    # ── Poison pill: negative price ─────────────────────────────────────────

    def test_to_timeseries_row_negative_price_returns_none_inverse(
        self, snapshot_stage
    ):
        """Negative price yields None for inverse (not an arithmetic error)."""
        stage, _, _, _ = snapshot_stage
        now = datetime.now(timezone.utc)
        p = _pool(pool_address="P_NEG", token2=USDC_MINT_ADDRESS, status="ACTIVE")

        row = stage._to_timeseries_row(
            p,
            {"slot": 1, "price": Decimal("-1"), "tvl_quote": Decimal("1")},
            now,
        )
        assert row["token2_price_vs_token1"] is None

    # ── Poison pill: float price instead of Decimal ─────────────────────────

    def test_to_timeseries_row_float_price_returns_none_inverse(self, snapshot_stage):
        """Float price (not Decimal) yields None for inverse."""
        stage, _, _, _ = snapshot_stage
        now = datetime.now(timezone.utc)
        p = _pool(pool_address="P_FLOAT", token2=USDC_MINT_ADDRESS, status="ACTIVE")

        row = stage._to_timeseries_row(
            p,
            {"slot": 1, "price": 2.5, "tvl_quote": Decimal("1")},
            now,
        )
        assert row["token2_price_vs_token1"] is None
        assert row["token1_price_vs_token2"] == 2.5

    # ── Poison pill: empty data list ────────────────────────────────────────

    @pytest.mark.asyncio
    async def test_empty_data_list_marks_unsupported(self, snapshot_stage):
        """Empty data list (valid list but no elements) marks pool unsupported."""
        stage, rpc, _, pc = snapshot_stage
        p = _pool(program_id=RAYDIUM_V4_PROGRAM_DEFAULT)
        rpc.call.return_value = {"value": {"data": []}}

        out = await stage._build_pool_contexts([p], decimals_map={})
        assert out == []
        pc.mark_unsupported.assert_called_once()
