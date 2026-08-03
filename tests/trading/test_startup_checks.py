"""Unit tests for trading startup capability checks."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec

import pytest
from solders.pubkey import Pubkey

from helios.constants import (
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    RAYDIUM_CLMM_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    RAYDIUM_V4_PROGRAM_DEFAULT,
    USDC_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    USDT_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.trading.executor.rpc_pool import RpcClientPool, RpcReadUnavailableError
from helios.trading.startup_checks import (
    PHASE0_COMMITTEE_POOL_EXPECTATIONS,
    LiveTradeRouteProbe,
    SolQuotedLiveRouteProbe,
    assess_sol_quoted_direct_exit_runtime,
    assess_usd1_settlement_runtime,
    load_usd1_trade_route_probe,
    load_sol_quoted_trade_route_probes,
    validate_phase0_pool_role_runtime,
    validate_sol_quoted_runtime_routes,
    validate_usd1_settlement_runtime_routes,
    verify_stable_atas,
)


def _config(**overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "ENABLE_USD1_SETTLEMENT": False,
        "SWAP_PROVIDER": "jupiter",
        "JUP_PROVIDER": "JUP_V1",
        "ENABLED_STABLE_SETTLEMENT_MINTS": (USDC_MINT_ADDRESS,),
        "QUOTE_TOKEN_ADDRESSES": (
            USDC_MINT_ADDRESS,
            WSOL_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
        ),
        "SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT": False,
        "TOKEN_AGE_USE_RESOLVED_RISK_MINT": False,
        "ENABLE_SOL_INPUT": False,
        "SOL_QUOTED_TRADING_USE_DIRECT_EXITS": False,
        "SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING": False,
        "ENABLE_DISCOVERY_RAYDIUM_V4": False,
        "ENABLE_ENHANCED_DISCOVERY_RAYDIUM_V4": False,
        "ENABLE_DISCOVERY_RAYDIUM_CPMM": False,
        "ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CPMM": False,
        "ENABLE_DISCOVERY_PUMPSWAP_AMM": False,
        "ENABLE_ENHANCED_DISCOVERY_PUMPSWAP_AMM": False,
        "SOL_MIN_TRADE_LAMPORTS": 10_000_000,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _live_trade_probe() -> LiveTradeRouteProbe:
    return LiveTradeRouteProbe(
        pool_address="Pool111",
        program_id="Program111",
        token_mint="TokenMint111",
    )


def _sol_probe(
    *,
    pool_address: str,
    program_id: str,
    token_mint: str,
) -> SolQuotedLiveRouteProbe:
    return SolQuotedLiveRouteProbe(
        pool_address=pool_address,
        program_id=program_id,
        token_mint=token_mint,
    )


def _phase0_columns() -> list[dict[str, str]]:
    return [
        {"column_name": "main_token_mint"},
        {"column_name": "settlement_mint"},
        {"column_name": "main_token_side"},
        {"column_name": "settlement_side"},
        {"column_name": "pair_role_version"},
        {"column_name": "base_mint"},
        {"column_name": "quote_mint"},
    ]


def _committee_rows() -> list[dict[str, object]]:
    return [
        {
            "pool_address": expectation.pool_address,
            "program_id": expectation.program_id,
            "status": "ACTIVE",
            "is_reference_pool": True,
            "token1_address": expectation.token1_address,
            "token2_address": expectation.token2_address,
            "main_token_mint": None,
            "settlement_mint": None,
            "main_token_side": None,
            "settlement_side": None,
            "pair_role_version": 1,
            "base_mint": None,
            "quote_mint": None,
        }
        for expectation in PHASE0_COMMITTEE_POOL_EXPECTATIONS
    ]


class TestUsd1SettlementRuntimeAssessment:
    """Fail-fast startup checks for USD1 settlement runtime support."""

    def test_returns_none_when_usd1_settlement_disabled(self) -> None:
        assert assess_usd1_settlement_runtime(_config()) is None

    def test_accepts_valid_aggregated_runtime_once_ws2_2_routing_is_wired(self) -> None:
        assessment = assess_usd1_settlement_runtime(
            _config(
                ENABLE_USD1_SETTLEMENT=True,
                ENABLED_STABLE_SETTLEMENT_MINTS=(
                    USDC_MINT_ADDRESS,
                    USD1_MINT_ADDRESS,
                ),
            )
        )

        assert assessment is not None
        assert assessment.swap_provider == "jupiter"
        assert assessment.backend == "JUP_V1"

    def test_rejects_missing_usd1_enabled_rail(self) -> None:
        with pytest.raises(
            ValueError,
            match=r"requires USD1 to be present in the enabled stable settlement rails",
        ):
            assess_usd1_settlement_runtime(_config(ENABLE_USD1_SETTLEMENT=True))

    def test_accepts_direct_runtime_for_usd1_after_directional_fixes(self) -> None:
        assessment = assess_usd1_settlement_runtime(
            _config(
                ENABLE_USD1_SETTLEMENT=True,
                SWAP_PROVIDER="direct",
                JUP_PROVIDER="QNODE_V6_PUBLIC",
                ENABLED_STABLE_SETTLEMENT_MINTS=(
                    USDC_MINT_ADDRESS,
                    USD1_MINT_ADDRESS,
                ),
            )
        )

        assert assessment is not None
        assert assessment.swap_provider == "direct"
        assert assessment.backend == "QNODE_V6_PUBLIC"

    def test_rejects_direct_runtime_without_valid_maintenance_backend(self) -> None:
        with pytest.raises(
            ValueError,
            match=r"requires a validated aggregated backend for maintenance swaps",
        ):
            assess_usd1_settlement_runtime(
                _config(
                    ENABLE_USD1_SETTLEMENT=True,
                    SWAP_PROVIDER="direct",
                    JUP_PROVIDER="unknown",
                    ENABLED_STABLE_SETTLEMENT_MINTS=(
                        USDC_MINT_ADDRESS,
                        USD1_MINT_ADDRESS,
                    ),
                )
            )

    def test_rejects_unknown_aggregated_backend(self) -> None:
        with pytest.raises(
            ValueError,
            match=r"Unsupported JUP_PROVIDER='UNKNOWN'",
        ):
            assess_usd1_settlement_runtime(
                _config(
                    ENABLE_USD1_SETTLEMENT=True,
                    JUP_PROVIDER="unknown",
                    ENABLED_STABLE_SETTLEMENT_MINTS=(
                        USDC_MINT_ADDRESS,
                        USD1_MINT_ADDRESS,
                    ),
                )
            )

    @pytest.mark.asyncio
    async def test_load_usd1_trade_route_probe_returns_active_pool_from_token_columns(
        self,
    ) -> None:
        db_core = SimpleNamespace(
            _execute_query_async=AsyncMock(
                return_value=[
                    {
                        "pool_address": "Pool111",
                        "program_id": "Program111",
                        "token_mint": "TokenMint111",
                    }
                ]
            )
        )

        probe = await load_usd1_trade_route_probe(db_core)

        assert probe == _live_trade_probe()

    @pytest.mark.asyncio
    async def test_load_usd1_trade_route_probe_query_falls_back_to_raw_pair_columns(
        self,
    ) -> None:
        async def _execute_query_async(
            query: str, params: tuple[object, ...], *, fetch: str
        ):
            assert "token1_address = %s" in query
            assert "token2_address = %s" in query
            assert "candidate_pools" in query
            assert fetch == "all"
            return [
                {
                    "pool_address": "Pool111",
                    "program_id": "Program111",
                    "token_mint": WSOL_MINT_ADDRESS,
                }
            ]

        db_core = SimpleNamespace(_execute_query_async=_execute_query_async)

        probe = await load_usd1_trade_route_probe(db_core)

        assert probe == LiveTradeRouteProbe(
            pool_address="Pool111",
            program_id="Program111",
            token_mint=WSOL_MINT_ADDRESS,
        )

    @pytest.mark.asyncio
    async def test_load_usd1_trade_route_probe_raises_when_no_pool_exists(self) -> None:
        db_core = SimpleNamespace(_execute_query_async=AsyncMock(return_value=[]))

        with pytest.raises(
            ValueError,
            match=r"requires at least one active USD1-quoted non-stable pool",
        ):
            await load_usd1_trade_route_probe(db_core)

    @pytest.mark.asyncio
    async def test_load_usd1_trade_route_probe_skips_excluded_direct_programs(
        self,
    ) -> None:
        db_core = SimpleNamespace(
            _execute_query_async=AsyncMock(
                return_value=[
                    {
                        "pool_address": "Pool111",
                        "program_id": RAYDIUM_CLMM_PROGRAM_DEFAULT,
                        "token_mint": WSOL_MINT_ADDRESS,
                    }
                ]
            )
        )

        probe = await load_usd1_trade_route_probe(
            db_core,
            config=_config(
                ENABLE_USD1_SETTLEMENT=True,
                SWAP_PROVIDER="direct",
                JUP_PROVIDER="QNODE_V6_PUBLIC",
                ENABLED_STABLE_SETTLEMENT_MINTS=(
                    USDC_MINT_ADDRESS,
                    USD1_MINT_ADDRESS,
                ),
                PREDICTION_EXCLUDED_PROGRAM_IDS=(RAYDIUM_CLMM_PROGRAM_DEFAULT,),
            ),
        )

        assert probe is None

    @pytest.mark.asyncio
    async def test_validate_probes_live_trade_and_maintenance_routes(self) -> None:
        assessment = assess_usd1_settlement_runtime(
            _config(
                ENABLE_USD1_SETTLEMENT=True,
                ENABLED_STABLE_SETTLEMENT_MINTS=(
                    USDC_MINT_ADDRESS,
                    USD1_MINT_ADDRESS,
                ),
            )
        )
        assert assessment is not None

        executor = SimpleNamespace(
            probe_entry_route=AsyncMock(
                return_value={
                    "in_amount_lamports": 25 * 10**6,
                    "out_amount_lamports": 2_500_000_000,
                }
            ),
            probe_exit_route=AsyncMock(
                return_value={
                    "in_amount_lamports": 2_500_000_000,
                    "out_amount_lamports": 2_400_000,
                }
            ),
            probe_aggregated_usd_route=AsyncMock(
                return_value={
                    "in_amount_lamports": 25 * 10**6,
                    "out_amount_lamports": 25 * 10**6,
                }
            ),
            probe_aggregated_route=AsyncMock(
                return_value={
                    "in_amount_lamports": 100_000_000,
                    "out_amount_lamports": 25 * 10**6,
                }
            ),
        )

        resolved = await validate_usd1_settlement_runtime_routes(
            _config(
                ENABLE_USD1_SETTLEMENT=True,
                ENABLED_STABLE_SETTLEMENT_MINTS=(
                    USDC_MINT_ADDRESS,
                    USD1_MINT_ADDRESS,
                ),
            ),
            executor,
            assessment=assessment,
            live_trade_probe=_live_trade_probe(),
        )

        assert resolved == assessment
        executor.probe_entry_route.assert_awaited_once_with(
            input_mint=USD1_MINT_ADDRESS,
            output_mint="TokenMint111",
            qty_usd=Decimal("25"),
            pool_address="Pool111",
            program_id="Program111",
        )
        executor.probe_exit_route.assert_awaited_once_with(
            input_mint="TokenMint111",
            output_mint=USD1_MINT_ADDRESS,
            amount_lamports=2_500_000_000,
            pool_address="Pool111",
            program_id="Program111",
        )
        assert executor.probe_aggregated_usd_route.await_count == 4
        assert executor.probe_aggregated_route.await_count == 2
        usd_route_pairs = {
            (call.kwargs["input_mint"], call.kwargs["output_mint"])
            for call in executor.probe_aggregated_usd_route.await_args_list
        }
        assert usd_route_pairs == {
            (USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS),
            (USD1_MINT_ADDRESS, WSOL_MINT_ADDRESS),
            (USDC_MINT_ADDRESS, USD1_MINT_ADDRESS),
            (USD1_MINT_ADDRESS, USDC_MINT_ADDRESS),
        }
        lamport_route_pairs = {
            (call.kwargs["input_mint"], call.kwargs["output_mint"])
            for call in executor.probe_aggregated_route.await_args_list
        }
        assert lamport_route_pairs == {
            (WSOL_MINT_ADDRESS, USDC_MINT_ADDRESS),
            (WSOL_MINT_ADDRESS, USD1_MINT_ADDRESS),
        }

    @pytest.mark.asyncio
    async def test_validate_requires_live_probe_source(self) -> None:
        executor = SimpleNamespace(
            probe_entry_route=AsyncMock(),
            probe_exit_route=AsyncMock(),
            probe_aggregated_usd_route=AsyncMock(),
            probe_aggregated_route=AsyncMock(),
        )

        with pytest.raises(
            ValueError,
            match=r"requires either db_core or a live_trade_probe",
        ):
            await validate_usd1_settlement_runtime_routes(
                _config(
                    ENABLE_USD1_SETTLEMENT=True,
                    ENABLED_STABLE_SETTLEMENT_MINTS=(
                        USDC_MINT_ADDRESS,
                        USD1_MINT_ADDRESS,
                    ),
                ),
                executor,
            )

    @pytest.mark.asyncio
    async def test_validate_skips_live_trade_probe_when_direct_runtime_has_no_eligible_pool(
        self,
    ) -> None:
        assessment = assess_usd1_settlement_runtime(
            _config(
                ENABLE_USD1_SETTLEMENT=True,
                SWAP_PROVIDER="direct",
                JUP_PROVIDER="QNODE_V6_PUBLIC",
                ENABLED_STABLE_SETTLEMENT_MINTS=(
                    USDC_MINT_ADDRESS,
                    USD1_MINT_ADDRESS,
                ),
                PREDICTION_EXCLUDED_PROGRAM_IDS=(RAYDIUM_CLMM_PROGRAM_DEFAULT,),
            )
        )
        assert assessment is not None

        db_core = SimpleNamespace(
            _execute_query_async=AsyncMock(
                return_value=[
                    {
                        "pool_address": "Pool111",
                        "program_id": RAYDIUM_CLMM_PROGRAM_DEFAULT,
                        "token_mint": WSOL_MINT_ADDRESS,
                    }
                ]
            )
        )
        executor = SimpleNamespace(
            probe_entry_route=AsyncMock(),
            probe_exit_route=AsyncMock(),
            probe_aggregated_usd_route=AsyncMock(
                return_value={
                    "in_amount_lamports": 25 * 10**6,
                    "out_amount_lamports": 25 * 10**6,
                }
            ),
            probe_aggregated_route=AsyncMock(
                return_value={
                    "in_amount_lamports": 100_000_000,
                    "out_amount_lamports": 25 * 10**6,
                }
            ),
        )

        resolved = await validate_usd1_settlement_runtime_routes(
            _config(
                ENABLE_USD1_SETTLEMENT=True,
                SWAP_PROVIDER="direct",
                JUP_PROVIDER="QNODE_V6_PUBLIC",
                ENABLED_STABLE_SETTLEMENT_MINTS=(
                    USDC_MINT_ADDRESS,
                    USD1_MINT_ADDRESS,
                ),
                PREDICTION_EXCLUDED_PROGRAM_IDS=(RAYDIUM_CLMM_PROGRAM_DEFAULT,),
            ),
            executor,
            assessment=assessment,
            db_core=db_core,
        )

        assert resolved == assessment
        executor.probe_entry_route.assert_not_awaited()
        executor.probe_exit_route.assert_not_awaited()
        assert executor.probe_aggregated_usd_route.await_count == 4
        assert executor.probe_aggregated_route.await_count == 2

    @pytest.mark.asyncio
    async def test_validate_raises_when_live_entry_probe_fails(self) -> None:
        executor = SimpleNamespace(
            probe_entry_route=AsyncMock(side_effect=RuntimeError("no quote")),
            probe_exit_route=AsyncMock(return_value=None),
            probe_aggregated_usd_route=AsyncMock(return_value=None),
            probe_aggregated_route=AsyncMock(return_value=None),
        )

        with pytest.raises(
            ValueError,
            match=r"requires quote/build support for live entry route USD1->TokenMint111",
        ):
            await validate_usd1_settlement_runtime_routes(
                _config(
                    ENABLE_USD1_SETTLEMENT=True,
                    ENABLED_STABLE_SETTLEMENT_MINTS=(
                        USDC_MINT_ADDRESS,
                        USD1_MINT_ADDRESS,
                    ),
                ),
                executor,
                live_trade_probe=_live_trade_probe(),
            )

    @pytest.mark.asyncio
    async def test_validate_raises_when_required_maintenance_probe_fails(self) -> None:
        executor = SimpleNamespace(
            probe_entry_route=AsyncMock(
                return_value={
                    "in_amount_lamports": 25 * 10**6,
                    "out_amount_lamports": 2_500_000_000,
                }
            ),
            probe_exit_route=AsyncMock(
                return_value={
                    "in_amount_lamports": 2_500_000_000,
                    "out_amount_lamports": 2_400_000,
                }
            ),
            probe_aggregated_usd_route=AsyncMock(side_effect=RuntimeError("no quote")),
            probe_aggregated_route=AsyncMock(return_value=None),
        )

        with pytest.raises(
            ValueError,
            match=r"requires quote/build support for maintenance route",
        ):
            await validate_usd1_settlement_runtime_routes(
                _config(
                    ENABLE_USD1_SETTLEMENT=True,
                    ENABLED_STABLE_SETTLEMENT_MINTS=(
                        USDC_MINT_ADDRESS,
                        USD1_MINT_ADDRESS,
                    ),
                ),
                executor,
                live_trade_probe=_live_trade_probe(),
            )


class TestVerifyStableAtas:
    @pytest.mark.asyncio
    async def test_skips_when_usd1_settlement_disabled(self) -> None:
        rpc_client = AsyncMock()

        await verify_stable_atas(
            _config(ENABLE_USD1_SETTLEMENT=False),
            rpc_client,
            Pubkey.default(),
        )

        rpc_client.get_account_info.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_missing_ata_raises_missing_account_error(self) -> None:
        rpc_client = AsyncMock()
        rpc_client.get_account_info.return_value = SimpleNamespace(value=None)

        with pytest.raises(
            RuntimeError,
            match="wallet is missing Associated Token Accounts",
        ):
            await verify_stable_atas(
                _config(
                    ENABLE_USD1_SETTLEMENT=True,
                    ENABLED_STABLE_SETTLEMENT_MINTS=(
                        USDC_MINT_ADDRESS,
                        USD1_MINT_ADDRESS,
                    ),
                ),
                rpc_client,
                Pubkey.default(),
            )

    @pytest.mark.asyncio
    async def test_rpc_pool_failover_success_does_not_mark_ata_missing(self) -> None:
        rpc_pool = create_autospec(RpcClientPool, instance=True)
        first_client = AsyncMock()
        second_client = AsyncMock()
        first_client.get_account_info.return_value = SimpleNamespace(value=None)
        second_client.get_account_info.return_value = SimpleNamespace(
            value=SimpleNamespace(data="present")
        )

        async def _read_with_failover(reader, *, operation_name):
            assert operation_name == f"stable ATA verification for {USDC_MINT_ADDRESS}"
            try:
                await reader(first_client)
            except Exception:
                return await reader(second_client)
            raise AssertionError("expected first endpoint to be rejected")

        rpc_pool.read_with_failover = AsyncMock(side_effect=_read_with_failover)

        await verify_stable_atas(
            _config(
                ENABLE_USD1_SETTLEMENT=True,
                ENABLED_STABLE_SETTLEMENT_MINTS=(USDC_MINT_ADDRESS,),
            ),
            rpc_pool,
            Pubkey.default(),
        )

        rpc_pool.read_with_failover.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_rpc_pool_failover_exhaustion_raises_rpc_unavailable_error(
        self,
    ) -> None:
        rpc_pool = create_autospec(RpcClientPool, instance=True)
        rpc_pool.read_with_failover = AsyncMock(
            side_effect=RpcReadUnavailableError("stable ATA verification unavailable")
        )

        with pytest.raises(
            RuntimeError,
            match="could not reach a healthy RPC endpoint",
        ):
            await verify_stable_atas(
                _config(
                    ENABLE_USD1_SETTLEMENT=True,
                    ENABLED_STABLE_SETTLEMENT_MINTS=(USDC_MINT_ADDRESS,),
                ),
                rpc_pool,
                Pubkey.default(),
            )


class TestSolQuotedDirectExitRuntimeAssessment:
    def test_returns_none_when_direct_exits_disabled(self) -> None:
        assert assess_sol_quoted_direct_exit_runtime(_config()) is None

    def test_rejects_sol_input_without_direct_exits(self) -> None:
        with pytest.raises(
            ValueError,
            match=r"ENABLE_SOL_INPUT=true requires "
            r"SOL_QUOTED_TRADING_USE_DIRECT_EXITS=true",
        ):
            assess_sol_quoted_direct_exit_runtime(
                _config(
                    ENABLE_SOL_INPUT=True,
                    SOL_QUOTED_TRADING_USE_DIRECT_EXITS=False,
                    SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=True,
                )
            )

    def test_rejects_fx_aware_accounting_without_sol_input(self) -> None:
        with pytest.raises(
            ValueError,
            match=r"SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=true requires "
            r"ENABLE_SOL_INPUT=true",
        ):
            assess_sol_quoted_direct_exit_runtime(
                _config(
                    ENABLE_SOL_INPUT=False,
                    SOL_QUOTED_TRADING_USE_DIRECT_EXITS=False,
                    SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=True,
                )
            )

    def test_resolves_enabled_program_matrix_from_existing_flags(self) -> None:
        assessment = assess_sol_quoted_direct_exit_runtime(
            _config(
                ENABLE_SOL_INPUT=True,
                SOL_QUOTED_TRADING_USE_DIRECT_EXITS=True,
                SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=True,
                SWAP_PROVIDER="direct",
                ENABLE_ENHANCED_DISCOVERY_PUMPSWAP_AMM=True,
                ENABLE_DISCOVERY_RAYDIUM_V4=True,
                ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CPMM=True,
            )
        )

        assert assessment is not None
        assert tuple(program.program_id for program in assessment.enabled_programs) == (
            PUMPSWAP_AMM_PROGRAM_DEFAULT,
            RAYDIUM_V4_PROGRAM_DEFAULT,
            RAYDIUM_CPMM_PROGRAM_DEFAULT,
        )
        assert assessment.probe_amount_lamports == 100_000_000
        assert USDT_MINT_ADDRESS in assessment.disallowed_probe_token_mints
        assert WSOL_MINT_ADDRESS in assessment.disallowed_probe_token_mints

    def test_rejects_non_fx_aware_accounting(self) -> None:
        with pytest.raises(
            ValueError,
            match=r"requires SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=true",
        ):
            assess_sol_quoted_direct_exit_runtime(
                _config(
                    ENABLE_SOL_INPUT=True,
                    SOL_QUOTED_TRADING_USE_DIRECT_EXITS=True,
                    SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=False,
                    SWAP_PROVIDER="direct",
                    ENABLE_DISCOVERY_RAYDIUM_V4=True,
                )
            )

    def test_rejects_non_direct_swap_provider(self) -> None:
        with pytest.raises(
            ValueError,
            match=r"requires SWAP_PROVIDER='direct'",
        ):
            assess_sol_quoted_direct_exit_runtime(
                _config(
                    ENABLE_SOL_INPUT=True,
                    SOL_QUOTED_TRADING_USE_DIRECT_EXITS=True,
                    SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=True,
                    SWAP_PROVIDER="jupiter",
                    ENABLE_DISCOVERY_RAYDIUM_V4=True,
                )
            )

    def test_rejects_empty_enabled_program_matrix(self) -> None:
        with pytest.raises(
            ValueError,
            match=r"Resolved program matrix is empty",
        ):
            assess_sol_quoted_direct_exit_runtime(
                _config(
                    ENABLE_SOL_INPUT=True,
                    SOL_QUOTED_TRADING_USE_DIRECT_EXITS=True,
                    SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=True,
                    SWAP_PROVIDER="direct",
                )
            )

    def test_rejects_unsupported_enabled_program(self, monkeypatch) -> None:
        monkeypatch.setattr(
            "helios.trading.startup_checks._is_supported_direct_exit_program",
            lambda program_id: program_id != RAYDIUM_CPMM_PROGRAM_DEFAULT,
        )

        with pytest.raises(
            ValueError,
            match=r"Unsupported program\(s\): Raydium CPMM",
        ):
            assess_sol_quoted_direct_exit_runtime(
                _config(
                    ENABLE_SOL_INPUT=True,
                    SOL_QUOTED_TRADING_USE_DIRECT_EXITS=True,
                    SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=True,
                    SWAP_PROVIDER="direct",
                    ENABLE_DISCOVERY_RAYDIUM_CPMM=True,
                )
            )

    @pytest.mark.asyncio
    async def test_load_sol_quoted_trade_route_probes_returns_one_per_enabled_program(
        self,
    ) -> None:
        assessment = assess_sol_quoted_direct_exit_runtime(
            _config(
                ENABLE_SOL_INPUT=True,
                SOL_QUOTED_TRADING_USE_DIRECT_EXITS=True,
                SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=True,
                SWAP_PROVIDER="direct",
                ENABLE_DISCOVERY_RAYDIUM_V4=True,
                ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CPMM=True,
            )
        )
        assert assessment is not None
        db_core = SimpleNamespace(
            _execute_query_async=AsyncMock(
                return_value=[
                    {
                        "pool_address": "RayPool111",
                        "program_id": RAYDIUM_V4_PROGRAM_DEFAULT,
                        "token_mint": "TokenV4111",
                    },
                    {
                        "pool_address": "CpmmPool111",
                        "program_id": RAYDIUM_CPMM_PROGRAM_DEFAULT,
                        "token_mint": "TokenCpmm111",
                    },
                ]
            )
        )

        probes = await load_sol_quoted_trade_route_probes(db_core, assessment)

        assert probes == (
            _sol_probe(
                pool_address="RayPool111",
                program_id=RAYDIUM_V4_PROGRAM_DEFAULT,
                token_mint="TokenV4111",
            ),
            _sol_probe(
                pool_address="CpmmPool111",
                program_id=RAYDIUM_CPMM_PROGRAM_DEFAULT,
                token_mint="TokenCpmm111",
            ),
        )
        query_params = db_core._execute_query_async.await_args.args[1]
        assert USDT_MINT_ADDRESS in query_params[3]
        assert WSOL_MINT_ADDRESS in query_params[3]

    @pytest.mark.asyncio
    async def test_load_sol_quoted_trade_route_probes_query_falls_back_to_raw_pair_columns(
        self,
    ) -> None:
        assessment = assess_sol_quoted_direct_exit_runtime(
            _config(
                ENABLE_SOL_INPUT=True,
                SOL_QUOTED_TRADING_USE_DIRECT_EXITS=True,
                SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=True,
                SWAP_PROVIDER="direct",
                ENABLE_DISCOVERY_RAYDIUM_V4=True,
            )
        )
        assert assessment is not None

        async def _execute_query_async(
            query: str, params: tuple[object, ...], *, fetch: str
        ):
            assert "token1_address = %s" in query
            assert "token2_address = %s" in query
            assert "candidate_pools" in query
            assert fetch == "all"
            return [
                {
                    "pool_address": "RayPool111",
                    "program_id": RAYDIUM_V4_PROGRAM_DEFAULT,
                    "token_mint": "TokenV4111",
                }
            ]

        db_core = SimpleNamespace(_execute_query_async=_execute_query_async)

        probes = await load_sol_quoted_trade_route_probes(db_core, assessment)

        assert probes == (
            _sol_probe(
                pool_address="RayPool111",
                program_id=RAYDIUM_V4_PROGRAM_DEFAULT,
                token_mint="TokenV4111",
            ),
        )

    @pytest.mark.asyncio
    async def test_load_sol_quoted_trade_route_probes_uses_explicit_overrides(
        self,
    ) -> None:
        assessment = assess_sol_quoted_direct_exit_runtime(
            _config(
                ENABLE_SOL_INPUT=True,
                SOL_QUOTED_TRADING_USE_DIRECT_EXITS=True,
                SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=True,
                SWAP_PROVIDER="direct",
                ENABLE_ENHANCED_DISCOVERY_PUMPSWAP_AMM=True,
            )
        )
        assert assessment is not None

        probes = await load_sol_quoted_trade_route_probes(
            None,
            assessment,
            probe_overrides={
                PUMPSWAP_AMM_PROGRAM_DEFAULT: _sol_probe(
                    pool_address="PumpPool111",
                    program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT,
                    token_mint="PumpToken111",
                )
            },
        )

        assert probes == (
            _sol_probe(
                pool_address="PumpPool111",
                program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT,
                token_mint="PumpToken111",
            ),
        )

    @pytest.mark.asyncio
    async def test_validate_sol_quoted_runtime_routes_probes_each_enabled_program(
        self,
    ) -> None:
        assessment = assess_sol_quoted_direct_exit_runtime(
            _config(
                ENABLE_SOL_INPUT=True,
                SOL_QUOTED_TRADING_USE_DIRECT_EXITS=True,
                SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=True,
                SWAP_PROVIDER="direct",
                ENABLE_DISCOVERY_RAYDIUM_V4=True,
                ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CPMM=True,
            )
        )
        assert assessment is not None
        executor = SimpleNamespace(
            probe_entry_route=AsyncMock(),
            probe_exit_route=AsyncMock(
                side_effect=[
                    {
                        "in_amount_lamports": 100_000_000,
                        "out_amount_lamports": 1_111_111,
                    },
                    {
                        "in_amount_lamports": 1_111_111,
                        "out_amount_lamports": 99_000_000,
                    },
                    {
                        "in_amount_lamports": 100_000_000,
                        "out_amount_lamports": 2_222_222,
                    },
                    {
                        "in_amount_lamports": 2_222_222,
                        "out_amount_lamports": 98_000_000,
                    },
                ]
            ),
            probe_aggregated_usd_route=AsyncMock(),
            probe_aggregated_route=AsyncMock(),
        )

        resolved = await validate_sol_quoted_runtime_routes(
            _config(
                ENABLE_SOL_INPUT=True,
                SOL_QUOTED_TRADING_USE_DIRECT_EXITS=True,
                SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=True,
                SWAP_PROVIDER="direct",
                ENABLE_DISCOVERY_RAYDIUM_V4=True,
                ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CPMM=True,
            ),
            executor,
            assessment=assessment,
            probe_overrides={
                RAYDIUM_V4_PROGRAM_DEFAULT: _sol_probe(
                    pool_address="RayPool111",
                    program_id=RAYDIUM_V4_PROGRAM_DEFAULT,
                    token_mint="TokenV4111",
                ),
                RAYDIUM_CPMM_PROGRAM_DEFAULT: _sol_probe(
                    pool_address="CpmmPool111",
                    program_id=RAYDIUM_CPMM_PROGRAM_DEFAULT,
                    token_mint="TokenCpmm111",
                ),
            },
        )

        assert resolved == assessment
        assert executor.probe_exit_route.await_count == 4
        assert executor.probe_entry_route.await_count == 0
        assert executor.probe_aggregated_route.await_count == 0
        first_call = executor.probe_exit_route.await_args_list[0].kwargs
        second_call = executor.probe_exit_route.await_args_list[1].kwargs
        third_call = executor.probe_exit_route.await_args_list[2].kwargs
        fourth_call = executor.probe_exit_route.await_args_list[3].kwargs
        assert first_call == {
            "input_mint": WSOL_MINT_ADDRESS,
            "output_mint": "TokenV4111",
            "amount_lamports": 100_000_000,
            "pool_address": "RayPool111",
            "program_id": RAYDIUM_V4_PROGRAM_DEFAULT,
        }
        assert second_call == {
            "input_mint": "TokenV4111",
            "output_mint": WSOL_MINT_ADDRESS,
            "amount_lamports": 1_111_111,
            "pool_address": "RayPool111",
            "program_id": RAYDIUM_V4_PROGRAM_DEFAULT,
        }
        assert third_call == {
            "input_mint": WSOL_MINT_ADDRESS,
            "output_mint": "TokenCpmm111",
            "amount_lamports": 100_000_000,
            "pool_address": "CpmmPool111",
            "program_id": RAYDIUM_CPMM_PROGRAM_DEFAULT,
        }
        assert fourth_call == {
            "input_mint": "TokenCpmm111",
            "output_mint": WSOL_MINT_ADDRESS,
            "amount_lamports": 2_222_222,
            "pool_address": "CpmmPool111",
            "program_id": RAYDIUM_CPMM_PROGRAM_DEFAULT,
        }

    @pytest.mark.asyncio
    async def test_validate_sol_quoted_runtime_routes_fails_on_missing_proof_row(
        self,
    ) -> None:
        assessment = assess_sol_quoted_direct_exit_runtime(
            _config(
                ENABLE_SOL_INPUT=True,
                SOL_QUOTED_TRADING_USE_DIRECT_EXITS=True,
                SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=True,
                SWAP_PROVIDER="direct",
                ENABLE_DISCOVERY_RAYDIUM_V4=True,
                ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CPMM=True,
            )
        )
        assert assessment is not None
        db_core = SimpleNamespace(
            _execute_query_async=AsyncMock(
                return_value=[
                    {
                        "pool_address": "RayPool111",
                        "program_id": RAYDIUM_V4_PROGRAM_DEFAULT,
                        "token_mint": "TokenV4111",
                    }
                ]
            )
        )
        executor = SimpleNamespace(
            probe_entry_route=AsyncMock(),
            probe_exit_route=AsyncMock(),
            probe_aggregated_usd_route=AsyncMock(),
            probe_aggregated_route=AsyncMock(),
        )

        with pytest.raises(
            ValueError,
            match=r"Missing proof row\(s\): Raydium CPMM",
        ):
            await validate_sol_quoted_runtime_routes(
                _config(
                    ENABLE_SOL_INPUT=True,
                    SOL_QUOTED_TRADING_USE_DIRECT_EXITS=True,
                    SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=True,
                    SWAP_PROVIDER="direct",
                    ENABLE_DISCOVERY_RAYDIUM_V4=True,
                    ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CPMM=True,
                ),
                executor,
                assessment=assessment,
                db_core=db_core,
            )

    @pytest.mark.asyncio
    async def test_validate_sol_quoted_runtime_routes_fails_when_bidirectional_probe_breaks(
        self,
    ) -> None:
        executor = SimpleNamespace(
            probe_entry_route=AsyncMock(),
            probe_exit_route=AsyncMock(
                side_effect=[
                    {
                        "in_amount_lamports": 100_000_000,
                        "out_amount_lamports": 1_111_111,
                    },
                    RuntimeError("build failed"),
                ]
            ),
            probe_aggregated_usd_route=AsyncMock(),
            probe_aggregated_route=AsyncMock(),
        )

        with pytest.raises(
            ValueError,
            match=r"requires quote/build support for route proof TokenV4111->WSOL",
        ):
            await validate_sol_quoted_runtime_routes(
                _config(
                    ENABLE_SOL_INPUT=True,
                    SOL_QUOTED_TRADING_USE_DIRECT_EXITS=True,
                    SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=True,
                    SWAP_PROVIDER="direct",
                    ENABLE_DISCOVERY_RAYDIUM_V4=True,
                ),
                executor,
                probe_overrides={
                    RAYDIUM_V4_PROGRAM_DEFAULT: _sol_probe(
                        pool_address="RayPool111",
                        program_id=RAYDIUM_V4_PROGRAM_DEFAULT,
                        token_mint="TokenV4111",
                    )
                },
            )


class TestPhase0PoolRoleRuntimeValidation:
    @pytest.mark.asyncio
    async def test_startup_query_selects_program_id_for_committee_validation(
        self,
    ) -> None:
        async def _execute_query_async(  # type: ignore[no-untyped-def]
            query,
            params=(),
            fetch=None,
            session=None,
        ):
            del params, fetch, session
            if "information_schema.columns" in query:
                return _phase0_columns()
            assert "program_id" in query
            return _committee_rows()

        db_core = SimpleNamespace(_execute_query_async=_execute_query_async)

        assessment = await validate_phase0_pool_role_runtime(db_core, _config())

        assert assessment.committee_rows_checked == len(
            PHASE0_COMMITTEE_POOL_EXPECTATIONS
        )

    @pytest.mark.asyncio
    async def test_accepts_hydrated_tradable_rows_and_committee_null_shape(
        self,
    ) -> None:
        db_core = SimpleNamespace(
            _execute_query_async=AsyncMock(
                side_effect=[
                    _phase0_columns(),
                    [
                        {
                            "pool_address": "PoolTradable111",
                            "program_id": "ProgramTradable111",
                            "status": "ACTIVE",
                            "is_reference_pool": False,
                            "token1_address": "TokenMain111",
                            "token2_address": USDC_MINT_ADDRESS,
                            "main_token_mint": "TokenMain111",
                            "settlement_mint": USDC_MINT_ADDRESS,
                            "main_token_side": "token1",
                            "settlement_side": "token2",
                            "pair_role_version": 1,
                            "base_mint": "TokenMain111",
                            "quote_mint": USDC_MINT_ADDRESS,
                        },
                        *_committee_rows(),
                    ],
                ]
            )
        )

        assessment = await validate_phase0_pool_role_runtime(db_core, _config())

        assert assessment.active_tradable_rows_checked == 1
        assert assessment.active_tradable_unresolved_rows == 0
        assert assessment.active_tradable_inconsistent_rows == 0
        assert assessment.committee_rows_checked == len(
            PHASE0_COMMITTEE_POOL_EXPECTATIONS
        )
        assert assessment.requires_resolved_read_gate is False

    @pytest.mark.asyncio
    async def test_rejects_unresolved_active_tradable_rows_once_resolved_reads_enable(
        self,
    ) -> None:
        db_core = SimpleNamespace(
            _execute_query_async=AsyncMock(
                side_effect=[
                    _phase0_columns(),
                    [
                        {
                            "pool_address": "PoolTradable111",
                            "program_id": "ProgramTradable111",
                            "status": "ACTIVE",
                            "is_reference_pool": False,
                            "token1_address": "TokenMain111",
                            "token2_address": USDC_MINT_ADDRESS,
                            "main_token_mint": None,
                            "settlement_mint": None,
                            "main_token_side": None,
                            "settlement_side": None,
                            "pair_role_version": 0,
                            "base_mint": None,
                            "quote_mint": None,
                        },
                        *_committee_rows(),
                    ],
                ]
            )
        )

        with pytest.raises(
            RuntimeError,
            match=r"Resolved pool-role read flags require hydrated active tradable rows",
        ):
            await validate_phase0_pool_role_runtime(
                db_core,
                _config(SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT=True),
            )

    @pytest.mark.asyncio
    async def test_rejects_swapped_committee_raw_pair_at_startup(self) -> None:
        swapped_committee_rows = _committee_rows()
        swapped_committee_rows[0]["token1_address"] = USDC_MINT_ADDRESS
        swapped_committee_rows[0]["token2_address"] = WSOL_MINT_ADDRESS

        db_core = SimpleNamespace(
            _execute_query_async=AsyncMock(
                side_effect=[
                    _phase0_columns(),
                    swapped_committee_rows,
                ]
            )
        )

        with pytest.raises(
            RuntimeError,
            match=r"Committee row raw-pair metadata drifted",
        ):
            await validate_phase0_pool_role_runtime(db_core, _config())
