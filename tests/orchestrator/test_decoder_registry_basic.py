"""Test decoder registry configuration and setup."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from helios.constants import (
    METEORA_DAMM_V2_PROGRAM_DEFAULT,
    ORCA_WHIRLPOOL_PROGRAM_DEFAULT,
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    RAYDIUM_CLMM_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    RAYDIUM_V4_PROGRAM_DEFAULT,
)
from helios.orchestrator.pipeline.stages.snapshot_stage import SnapshotStage
from helios.orchestrator.state.decoder_probe_cache import DecoderProbeCache


def _make_cfg():
    return SimpleNamespace(
        DECODER_PROBE_TTL_SECONDS=1234,
    )


def test_registry_contains_programs_and_orientation():
    """Test that decoder registry contains expected programs with correct metadata."""
    cfg = _make_cfg()
    rpc = MagicMock()
    snapshotter = MagicMock()
    probe_cache = DecoderProbeCache(
        ttl_seconds=cfg.DECODER_PROBE_TTL_SECONDS, max_size=100
    )

    stage = SnapshotStage(
        config=cfg,
        rpc=rpc,
        snapshotter=snapshotter,
        probe_cache=probe_cache,
        price_oracle=None,
    )

    # Check that registry contains the expected programs
    reg = stage._decoder_registry
    assert RAYDIUM_V4_PROGRAM_DEFAULT in reg
    assert RAYDIUM_CLMM_PROGRAM_DEFAULT in reg
    assert RAYDIUM_CPMM_PROGRAM_DEFAULT in reg
    assert METEORA_DAMM_V2_PROGRAM_DEFAULT in reg
    assert ORCA_WHIRLPOOL_PROGRAM_DEFAULT in reg
    assert PUMPSWAP_AMM_PROGRAM_DEFAULT in reg

    # Check metadata
    assert reg[RAYDIUM_V4_PROGRAM_DEFAULT]["kind"] == "AMM"
    assert reg[RAYDIUM_CLMM_PROGRAM_DEFAULT]["kind"] == "CLMM"
    assert reg[RAYDIUM_CPMM_PROGRAM_DEFAULT]["kind"] == "CPMM"
    assert reg[METEORA_DAMM_V2_PROGRAM_DEFAULT]["kind"] == "AMM"
    assert reg[ORCA_WHIRLPOOL_PROGRAM_DEFAULT]["kind"] == "CLMM"
    assert reg[PUMPSWAP_AMM_PROGRAM_DEFAULT]["kind"] == "AMM"

    # Check that decoders are present
    assert reg[RAYDIUM_V4_PROGRAM_DEFAULT]["state_decoder"] is not None
    assert reg[RAYDIUM_CLMM_PROGRAM_DEFAULT]["state_decoder"] is not None
    assert reg[RAYDIUM_CPMM_PROGRAM_DEFAULT]["state_decoder"] is not None
    assert reg[METEORA_DAMM_V2_PROGRAM_DEFAULT]["state_decoder"] is not None
    assert reg[ORCA_WHIRLPOOL_PROGRAM_DEFAULT]["state_decoder"] is not None
    assert reg[PUMPSWAP_AMM_PROGRAM_DEFAULT]["state_decoder"] is not None


def test_configurable_probe_ttl_present():
    """Test that probe cache is initialized with configured TTL."""
    cfg = _make_cfg()
    rpc = MagicMock()
    snapshotter = MagicMock()
    probe_cache = DecoderProbeCache(
        ttl_seconds=cfg.DECODER_PROBE_TTL_SECONDS, max_size=100
    )

    stage = SnapshotStage(
        config=cfg,
        rpc=rpc,
        snapshotter=snapshotter,
        probe_cache=probe_cache,
        price_oracle=None,
    )

    # Verify probe cache is configured with correct TTL
    assert probe_cache._ttl == 1234
    assert stage._probe_cache._ttl == 1234
