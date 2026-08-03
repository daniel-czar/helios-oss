"""Unit tests for `helios.orchestrator.pipeline.stages.pool_fetch_stage`."""

from __future__ import annotations

from unittest.mock import create_autospec

import pytest

from helios.constants import USDC_MINT_ADDRESS, USD1_MINT_ADDRESS, WSOL_MINT_ADDRESS
from helios.database.pipeline import PipelineDataAccess
from helios.orchestrator.pipeline.interfaces import (
    CycleContext,
    CriticalStageError,
    StageAbort,
)
from helios.orchestrator.pipeline.stages.pool_fetch_stage import PoolFetchStage


class TestPoolFetchStage:
    @pytest.mark.asyncio
    async def test_process_raises_stage_abort_when_no_pools(
        self, mock_app_config
    ) -> None:
        """Aborts the cycle when there are no pools to monitor."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        pipeline.get_pools_by_status.return_value = []
        stage = PoolFetchStage(pipeline=pipeline, config=mock_app_config)

        with pytest.raises(StageAbort, match="No pools found"):
            await stage.process(CycleContext())

    @pytest.mark.asyncio
    async def test_process_filters_by_quote_whitelist_xor(
        self, mock_app_config
    ) -> None:
        """Keeps reference pools but applies XOR filtering to ordinary pools."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        mock_app_config.MONITOR_ONLY_ALLOWED_QUOTES = True
        mock_app_config.ALLOWED_MONITOR_QUOTE_TOKENS = [
            USDC_MINT_ADDRESS,
            WSOL_MINT_ADDRESS,
        ]
        stage = PoolFetchStage(pipeline=pipeline, config=mock_app_config)

        # Eligible: memecoin <-> USDC
        eligible = {
            "pool_address": "P_OK",
            "program_id": "PROG",
            "token1_address": USDC_MINT_ADDRESS,
            "token1_account": "a1",
            "token2_address": "MEME",
            "token2_account": "a2",
            "status": "ACTIVE",
            "is_reference_pool": False,
        }
        # Excluded: base <-> base (both allowed)
        base_base = {
            **eligible,
            "pool_address": "P_BASE",
            "token2_address": WSOL_MINT_ADDRESS,
        }
        # Included: explicit reference pool bypasses the ordinary XOR rule.
        reference_base_base = {
            **base_base,
            "pool_address": "P_REF",
            "is_reference_pool": True,
        }
        # Excluded: memecoin <-> memecoin (neither allowed)
        meme_meme = {
            **eligible,
            "pool_address": "P_MEME",
            "token1_address": "M1",
            "token2_address": "M2",
        }
        # Excluded: missing token address treated as non-allowed
        missing = {**eligible, "pool_address": "P_MISS", "token1_address": ""}

        pipeline.get_pools_by_status.return_value = [
            eligible,
            base_base,
            reference_base_base,
            meme_meme,
            missing,
        ]
        out = await stage.process(CycleContext())

        assert [p.pool_address for p in out.pools_monitored] == ["P_OK", "P_REF"]

    @pytest.mark.asyncio
    async def test_process_keeps_reference_pools_when_xor_would_filter_everything(
        self, mock_app_config
    ) -> None:
        """Reference pools survive even when no ordinary pool passes the whitelist."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        mock_app_config.MONITOR_ONLY_ALLOWED_QUOTES = True
        mock_app_config.ALLOWED_MONITOR_QUOTE_TOKENS = [
            USDC_MINT_ADDRESS,
            WSOL_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
        ]
        stage = PoolFetchStage(pipeline=pipeline, config=mock_app_config)

        pipeline.get_pools_by_status.return_value = [
            {
                "pool_address": "P_REF_USDC",
                "program_id": "PROG",
                "token1_address": WSOL_MINT_ADDRESS,
                "token1_account": "a1",
                "token2_address": USDC_MINT_ADDRESS,
                "token2_account": "a2",
                "status": "ACTIVE",
                "is_reference_pool": True,
            },
            {
                "pool_address": "P_REF_USD1",
                "program_id": "PROG",
                "token1_address": WSOL_MINT_ADDRESS,
                "token1_account": "b1",
                "token2_address": USD1_MINT_ADDRESS,
                "token2_account": "b2",
                "status": "ACTIVE",
                "is_reference_pool": True,
            },
        ]

        out = await stage.process(CycleContext())

        assert [p.pool_address for p in out.pools_monitored] == [
            "P_REF_USDC",
            "P_REF_USD1",
        ]

    @pytest.mark.asyncio
    async def test_process_pool_allowlist_keeps_target_and_reference_pools(
        self, mock_app_config
    ) -> None:
        """An explicit pool allow-list narrows monitoring without dropping references."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        mock_app_config.MONITOR_ONLY_ALLOWED_QUOTES = True
        mock_app_config.ALLOWED_MONITOR_QUOTE_TOKENS = [
            USDC_MINT_ADDRESS,
            WSOL_MINT_ADDRESS,
        ]
        mock_app_config.MONITOR_POOL_ADDRESS_ALLOWLIST = ["P_TARGET"]
        stage = PoolFetchStage(pipeline=pipeline, config=mock_app_config)

        pipeline.get_pools_by_status.return_value = [
            {
                "pool_address": "P_REF",
                "program_id": "PROG",
                "token1_address": WSOL_MINT_ADDRESS,
                "token1_account": "a1",
                "token2_address": USDC_MINT_ADDRESS,
                "token2_account": "a2",
                "status": "ACTIVE",
                "is_reference_pool": True,
            },
            {
                "pool_address": "P_TARGET",
                "program_id": "PROG",
                "token1_address": WSOL_MINT_ADDRESS,
                "token1_account": "b1",
                "token2_address": "MEME_TARGET",
                "token2_account": "b2",
                "status": "ACTIVE",
                "is_reference_pool": False,
            },
            {
                "pool_address": "P_OTHER",
                "program_id": "PROG",
                "token1_address": WSOL_MINT_ADDRESS,
                "token1_account": "c1",
                "token2_address": "MEME_OTHER",
                "token2_account": "c2",
                "status": "ACTIVE",
                "is_reference_pool": False,
            },
        ]

        out = await stage.process(CycleContext())

        assert [p.pool_address for p in out.pools_monitored] == ["P_REF", "P_TARGET"]

    @pytest.mark.asyncio
    async def test_process_accepts_usd1_quote_in_either_orientation(
        self, mock_app_config
    ) -> None:
        """USD1 quotes pass the XOR whitelist whether stored on token1 or token2."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        mock_app_config.MONITOR_ONLY_ALLOWED_QUOTES = True
        mock_app_config.ALLOWED_MONITOR_QUOTE_TOKENS = [USD1_MINT_ADDRESS]
        stage = PoolFetchStage(pipeline=pipeline, config=mock_app_config)

        pipeline.get_pools_by_status.return_value = [
            {
                "pool_address": "P_USD1_T1",
                "program_id": "PROG",
                "token1_address": USD1_MINT_ADDRESS,
                "token1_account": "a1",
                "token2_address": "MEME_A",
                "token2_account": "a2",
                "status": "ACTIVE",
                "is_reference_pool": False,
            },
            {
                "pool_address": "P_USD1_T2",
                "program_id": "PROG",
                "token1_address": "MEME_B",
                "token1_account": "b1",
                "token2_address": USD1_MINT_ADDRESS,
                "token2_account": "b2",
                "status": "ACTIVE",
                "is_reference_pool": False,
            },
        ]

        out = await stage.process(CycleContext())

        assert [p.pool_address for p in out.pools_monitored] == [
            "P_USD1_T1",
            "P_USD1_T2",
        ]

    @pytest.mark.asyncio
    async def test_process_raises_stage_abort_when_all_filtered(
        self, mock_app_config
    ) -> None:
        """Aborts the cycle if whitelist removes all pools."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        mock_app_config.MONITOR_ONLY_ALLOWED_QUOTES = True
        mock_app_config.ALLOWED_MONITOR_QUOTE_TOKENS = [USDC_MINT_ADDRESS]
        stage = PoolFetchStage(pipeline=pipeline, config=mock_app_config)

        # Both sides allowed -> excluded by XOR; here neither side is allowed -> excluded too.
        pipeline.get_pools_by_status.return_value = [
            {
                "pool_address": "P1",
                "program_id": "PROG",
                "token1_address": USDC_MINT_ADDRESS,
                "token1_account": "a1",
                "token2_address": USDC_MINT_ADDRESS,
                "token2_account": "a2",
                "status": "ACTIVE",
                "is_reference_pool": False,
            }
        ]

        with pytest.raises(StageAbort, match="filtered out"):
            await stage.process(CycleContext())

    @pytest.mark.asyncio
    async def test_process_wraps_unexpected_errors_as_critical(
        self, mock_app_config
    ) -> None:
        """Raises CriticalStageError when unexpected exceptions occur."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        pipeline.get_pools_by_status.side_effect = RuntimeError("db down")
        stage = PoolFetchStage(pipeline=pipeline, config=mock_app_config)

        with pytest.raises(CriticalStageError, match="Failed to fetch monitored pools"):
            await stage.process(CycleContext())
