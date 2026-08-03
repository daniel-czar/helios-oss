from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from helios.constants import (
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    RAYDIUM_V4_PROGRAM_DEFAULT,
    RAYDIUM_CLMM_PROGRAM_DEFAULT,
    METEORA_DAMM_V2_PROGRAM_DEFAULT,
)
from helios.orchestrator.rpc_pipeline_orchestrator import RpcPipelineOrchestrator


def _make_config(**overrides):
    # Minimal config object with attributes used by the orchestrator __init__
    base = {
        # Helius endpoints (string placeholders; not contacted until start())
        "HELIUS_API_KEY": "",
        "HELIUS_RPC_URL": "https://mainnet.helius-rpc.com",
        "HELIUS_WSS_URL": "wss://mainnet.helius-rpc.com",
        "HELIUS_ENHANCED_API_BASE": "https://api-mainnet.helius-rpc.com/v0",
        # Discovery flags
        "POOL_DISCOVERY_ENABLE": False,
        "POOL_DISCOVERY_AUTO_INSERT": False,
        # Per-AMM discovery flags (defaults)
        "ENABLE_DISCOVERY_RAYDIUM_V4": True,
        "ENABLE_DISCOVERY_RAYDIUM_CLMM": False,
        "ENABLE_DISCOVERY_RAYDIUM_CPMM": False,
        "ENABLE_DISCOVERY_METEORA_DAMM_V2": False,
        "ENABLE_DISCOVERY_PUMPSWAP_AMM": False,
        # Program overrides
        "RAYDIUM_V4_PROGRAM": RAYDIUM_V4_PROGRAM_DEFAULT,
        "RAYDIUM_CLMM_PROGRAM": RAYDIUM_CLMM_PROGRAM_DEFAULT,
        "METEORA_DAMM_V2_PROGRAM": METEORA_DAMM_V2_PROGRAM_DEFAULT,
        # Avoid optional collectors in __init__
        "ENABLE_VOLUME_TRACKING": False,
        "ENABLE_UNIQUE_TRADERS": False,
        # Caches
        "DECIMALS_CACHE_MAX_SIZE": 1000,
        "PROBE_CACHE_MAX_SIZE": 1000,
        # Decoder probe cache TTL
        "DECODER_PROBE_TTL_SECONDS": 1800,
        # Reaper config (required for __init__)
        "REAPER_ENABLED": False,  # Disabled for tests
        "REAPER_DRY_RUN": True,
        "REAPER_LIQUIDITY_THRESHOLD_USD": 50.0,
        "REAPER_GRACE_MINUTES": 31,
        "REAPER_CONSEC_WINDOWS": 8,
        "REAPER_LOOKBACK_WINDOWS": 40,
        "REAPER_MIN_VALID_SAMPLES": 20,
        # Creator-funding scam-gate config read by PoolReaper.__init__
        # (production defaults from AppConfig)
        "CREATOR_FUNDING_ACTION_ENABLED": False,
        "CREATOR_FUNDING_ACTIVE_BLACKLIST_VERSION": "",
        "CREATOR_FUNDING_ACTIVE_BLACKLIST_SNAPSHOT_HASH": "",
        "CREATOR_FUNDING_TRIGGER_CONTRACT_VERSION": "v1",
        "CREATOR_FUNDING_PROBE_CONTRACT_VERSION": "v1",
        "CREATOR_FUNDING_POLICY_CONTRACT_VERSION": "v1",
        "CREATOR_FUNDING_SERVICE_WALLET_SET_VERSION": "v1",
        "CREATOR_FUNDING_JOB_BATCH_SIZE": 25,
        # Canary toggles (not used in __init__ paths under test)
        "ENABLE_SOL_USD_CANARY": False,
        "ENABLE_SOL_USD_CANARY_GUARD": False,
        "ENABLE_CANARY_TIMESERIES": False,
        "ENABLE_CANARY_ALERTS": False,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_program_list_composed_from_flags(
    mock_pipeline_dal, mock_db_core, mock_reaper_dal
):
    config = _make_config(
        ENABLE_DISCOVERY_RAYDIUM_V4=True,
        ENABLE_DISCOVERY_RAYDIUM_CLMM=False,
        ENABLE_DISCOVERY_METEORA_DAMM_V2=True,
    )
    orch = RpcPipelineOrchestrator(
        config, mock_pipeline_dal, mock_db_core, mock_reaper_dal
    )
    disc = orch._discovery
    assert disc is not None, "basic discovery should be created when programs present"
    programs = getattr(disc, "_programs", None)
    assert isinstance(programs, list)
    assert programs == [RAYDIUM_V4_PROGRAM_DEFAULT, METEORA_DAMM_V2_PROGRAM_DEFAULT]


def test_discovery_disabled_when_all_flags_disabled(
    mock_pipeline_dal, mock_db_core, mock_reaper_dal
):
    config = _make_config(
        ENABLE_DISCOVERY_RAYDIUM_V4=False,
        ENABLE_DISCOVERY_RAYDIUM_CLMM=False,
        ENABLE_DISCOVERY_RAYDIUM_CPMM=False,
        ENABLE_DISCOVERY_METEORA_DAMM_V2=False,
        ENABLE_DISCOVERY_PUMPSWAP_AMM=False,
    )
    orch = RpcPipelineOrchestrator(
        config, mock_pipeline_dal, mock_db_core, mock_reaper_dal
    )
    assert orch._discovery is None


def test_duplicate_v4_warning_when_both_enabled(
    caplog: pytest.LogCaptureFixture, mock_pipeline_dal, mock_db_core, mock_reaper_dal
):
    caplog.set_level(logging.WARNING)
    config = _make_config(
        POOL_DISCOVERY_ENABLE=True,  # Enhanced
        ENABLE_DISCOVERY_RAYDIUM_V4=True,  # Basic V4
        ENABLE_DISCOVERY_RAYDIUM_CLMM=False,
        ENABLE_DISCOVERY_METEORA_DAMM_V2=False,
    )
    _ = RpcPipelineOrchestrator(
        config, mock_pipeline_dal, mock_db_core, mock_reaper_dal
    )
    # Expect a startup warning about duplicate subscriptions
    assert any(
        "Both Enhanced and basic discovery enabled for Raydium V4" in rec.getMessage()
        for rec in caplog.records
    )


def test_steady_state_posture_uses_enhanced_only_for_pumpswap_v4_cpmm(
    mock_pipeline_dal, mock_db_core, mock_reaper_dal
):
    config = _make_config(
        POOL_DISCOVERY_ENABLE=True,
        ENABLE_DISCOVERY_RAYDIUM_V4=False,
        ENABLE_DISCOVERY_RAYDIUM_CPMM=False,
        ENABLE_DISCOVERY_PUMPSWAP_AMM=False,
        ENABLE_ENHANCED_DISCOVERY_RAYDIUM_V4=True,
        ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CPMM=True,
        ENABLE_ENHANCED_DISCOVERY_PUMPSWAP_AMM=True,
    )
    orch = RpcPipelineOrchestrator(
        config, mock_pipeline_dal, mock_db_core, mock_reaper_dal
    )

    assert orch._discovery is None
    enhanced = orch._discovery_enhanced
    assert enhanced is not None
    assert getattr(enhanced, "_program_ids", None) == [
        RAYDIUM_V4_PROGRAM_DEFAULT,
        RAYDIUM_CPMM_PROGRAM_DEFAULT,
        PUMPSWAP_AMM_PROGRAM_DEFAULT,
    ]


def test_program_override_fields_do_not_affect_discovery(
    mock_pipeline_dal, mock_db_core, mock_reaper_dal
):
    config = _make_config(
        ENABLE_DISCOVERY_RAYDIUM_V4=True,
        RAYDIUM_V4_PROGRAM="not-base58",
    )
    orch = RpcPipelineOrchestrator(
        config, mock_pipeline_dal, mock_db_core, mock_reaper_dal
    )
    disc = orch._discovery
    assert disc is not None
    programs = getattr(disc, "_programs", None)
    assert programs == [RAYDIUM_V4_PROGRAM_DEFAULT]
