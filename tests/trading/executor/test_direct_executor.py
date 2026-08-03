"""
Unit tests for `helios.trading.executor.direct_executor.DirectSwapExecutor`.

These tests mock the direct-swap subsystem and Solana transaction building to
verify control-flow, argument wiring, and receipt formatting without hitting
the network or chain.
"""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from solders.pubkey import Pubkey

from helios.constants import (
    USDC_DECIMALS,
    USDC_MINT_ADDRESS,
    USD1_DECIMALS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.trading.direct_swap.builders.pumpswap import PumpswapBuilder
from helios.trading.executor.direct_executor import DirectSwapExecutor
from helios.trading.executor.types import ExecutorError, TransactionFailedError


@dataclass(frozen=True)
class _LatestBlockhashValue:
    blockhash: Any


@dataclass(frozen=True)
class _LatestBlockhashResp:
    value: _LatestBlockhashValue


@dataclass(frozen=True)
class _AccountResp:
    value: Any


@dataclass(frozen=True)
class _TokenBalanceValue:
    amount: str


@dataclass(frozen=True)
class _TokenBalanceResp:
    value: _TokenBalanceValue


@pytest.fixture
def rpc_client() -> Any:
    client = AsyncMock()
    client.get_latest_blockhash = AsyncMock(
        return_value=_LatestBlockhashResp(value=_LatestBlockhashValue(blockhash="bh"))
    )
    client.get_account_info = AsyncMock(return_value=_AccountResp(value=None))
    return client


@pytest.fixture
def rpc_pool(rpc_client: Any) -> Any:
    pool = MagicMock()
    pool.current = rpc_client
    pool.__len__.return_value = 0

    async def _read_with_failover(reader, *, operation_name):
        return await reader(rpc_client)

    pool.read_with_failover = AsyncMock(side_effect=_read_with_failover)
    return pool


@pytest.fixture
def decimals_cache() -> Any:
    cache = AsyncMock()
    cache.get_or_fetch = AsyncMock(return_value=9)
    return cache


@pytest.fixture
def tx_sender() -> Any:
    sender = AsyncMock()
    sender.send_and_confirm = AsyncMock(return_value=("sig", 111, 222, 5000))
    return sender


@pytest.fixture
def direct_executor(
    mock_app_config: Any,
    mock_wallet: Any,
    rpc_pool: Any,
    decimals_cache: Any,
    tx_sender: Any,
    mock_metrics: Any,
) -> DirectSwapExecutor:
    mock_app_config.PRIORITY_FEE_LAMPORTS = 0
    mock_app_config.ENABLED_STABLE_SETTLEMENT_MINTS = (
        USDC_MINT_ADDRESS,
        USD1_MINT_ADDRESS,
    )
    return DirectSwapExecutor(
        config=mock_app_config,
        wallet=mock_wallet,
        rpc_pool=rpc_pool,
        decimals_cache=decimals_cache,
        tx_sender=tx_sender,
        metrics=mock_metrics,
    )


class TestDirectSwapExecutorSupport:
    def test_is_supported_delegates_to_registry(
        self, direct_executor: DirectSwapExecutor
    ) -> None:
        """`is_supported` returns the registry decision for the given program id."""
        with patch(
            "helios.trading.direct_swap.registry.is_supported_program",
            return_value=True,
        ) as is_supported_program:
            assert direct_executor.is_supported("Prog111") is True
            is_supported_program.assert_called_once_with("Prog111")


class TestDirectSwapExecutorDecimals:
    @pytest.mark.asyncio
    async def test_get_decimals_known_usdc_returns_constant(
        self, direct_executor: DirectSwapExecutor, decimals_cache: Any
    ) -> None:
        """USDC decimals short-circuit and do not hit the cache."""
        got = await direct_executor._get_decimals(USDC_MINT_ADDRESS)
        assert got == USDC_DECIMALS
        decimals_cache.get_or_fetch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_get_decimals_known_wsol_returns_constant(
        self, direct_executor: DirectSwapExecutor, decimals_cache: Any
    ) -> None:
        """wSOL decimals short-circuit and do not hit the cache."""
        got = await direct_executor._get_decimals(WSOL_MINT_ADDRESS)
        assert got > 0
        decimals_cache.get_or_fetch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_get_decimals_known_usd1_returns_constant(
        self, direct_executor: DirectSwapExecutor, decimals_cache: Any
    ) -> None:
        """USD1 decimals short-circuit and do not hit the cache."""
        got = await direct_executor._get_decimals(USD1_MINT_ADDRESS)
        assert got == USD1_DECIMALS
        decimals_cache.get_or_fetch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_get_decimals_unknown_mint_calls_cache(
        self, direct_executor: DirectSwapExecutor, decimals_cache: Any, rpc_pool: Any
    ) -> None:
        """Unknown mints are resolved via the decimals cache against the shared RPC pool."""
        got = await direct_executor._get_decimals("TokenMint111")
        assert got == 9
        decimals_cache.get_or_fetch.assert_awaited_once_with("TokenMint111", rpc_pool)

    def test_get_associated_token_address_delegates_to_spl(
        self, direct_executor: DirectSwapExecutor
    ) -> None:
        """Associated token address derivation delegates to spl helper."""
        owner = MagicMock(name="owner")
        mint = MagicMock(name="mint")
        token_program = MagicMock(name="token_program")
        expected = MagicMock(name="ata")

        with patch(
            "spl.token.instructions.get_associated_token_address", return_value=expected
        ) as get_ata:
            got = direct_executor._get_associated_token_address(
                owner,
                mint,
                token_program_id=token_program,
            )

        assert got is expected
        get_ata.assert_called_once_with(
            owner,
            mint,
            token_program_id=token_program,
        )

    def test_get_associated_token_address_defaults_to_legacy_helper(
        self, direct_executor: DirectSwapExecutor
    ) -> None:
        """Legacy derivation still works when no token program is supplied."""
        owner = MagicMock(name="owner")
        mint = MagicMock(name="mint")
        expected = MagicMock(name="ata")

        with patch(
            "spl.token.instructions.get_associated_token_address", return_value=expected
        ) as get_ata:
            got = direct_executor._get_associated_token_address(owner, mint)

        assert got is expected
        get_ata.assert_called_once_with(owner, mint)


class TestDirectSwapExecutorCashbackLifecycle:
    @pytest.mark.asyncio
    async def test_cashback_setup_initializes_missing_accumulator_and_creates_wsol_ata(
        self,
        direct_executor: DirectSwapExecutor,
    ) -> None:
        """Cashback swaps should initialize first-wallet accumulator state."""
        builder = PumpswapBuilder()
        pool_state = MagicMock(name="pool_state")
        pool_state.extra = {"is_cashback_coin": True, "is_cashback_enabled": True}
        user = Pubkey.new_unique()
        direct_executor._account_exists_strict = AsyncMock(return_value=False)  # type: ignore[method-assign]

        with patch(
            "spl.token.instructions.create_idempotent_associated_token_account",
            return_value=MagicMock(name="cashback_ata_ix"),
        ) as create_ata:
            instructions = (
                await direct_executor._build_pumpswap_cashback_setup_instructions(
                    builder=builder,
                    pool_state=pool_state,
                    user_pubkey=user,
                )
            )

        assert len(instructions) == 2
        assert instructions[0].data.hex() == "5e06ca73ff60e8b7"
        expected_accumulator = builder.derive_user_volume_accumulator(user)
        direct_executor._account_exists_strict.assert_awaited_once_with(  # type: ignore[attr-defined]
            expected_accumulator,
            operation_name="pumpswap user volume accumulator lookup",
        )
        create_ata.assert_called_once()
        assert create_ata.call_args.kwargs["owner"] == expected_accumulator

    @pytest.mark.asyncio
    async def test_cashback_setup_skips_init_when_accumulator_exists(
        self,
        direct_executor: DirectSwapExecutor,
    ) -> None:
        """Existing cashback users only need idempotent accumulator ATA setup."""
        builder = PumpswapBuilder()
        pool_state = MagicMock(name="pool_state")
        pool_state.extra = {"is_cashback_coin": True, "is_cashback_enabled": True}
        direct_executor._account_exists_strict = AsyncMock(return_value=True)  # type: ignore[method-assign]

        with patch(
            "spl.token.instructions.create_idempotent_associated_token_account",
            return_value=MagicMock(name="cashback_ata_ix"),
        ):
            instructions = (
                await direct_executor._build_pumpswap_cashback_setup_instructions(
                    builder=builder,
                    pool_state=pool_state,
                    user_pubkey=Pubkey.new_unique(),
                )
            )

        assert len(instructions) == 1

    @pytest.mark.asyncio
    async def test_cashback_setup_skips_non_cashback_pools(
        self,
        direct_executor: DirectSwapExecutor,
    ) -> None:
        """Normal PumpSwap pools keep the previous instruction shape."""
        builder = PumpswapBuilder()
        pool_state = MagicMock(name="pool_state")
        pool_state.extra = {"is_cashback_coin": False, "is_cashback_enabled": True}
        direct_executor._account_exists_strict = AsyncMock()  # type: ignore[method-assign]

        instructions = (
            await direct_executor._build_pumpswap_cashback_setup_instructions(
                builder=builder,
                pool_state=pool_state,
                user_pubkey=Pubkey.new_unique(),
            )
        )

        assert instructions == []
        direct_executor._account_exists_strict.assert_not_awaited()  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_account_exists_strict_treats_any_endpoint_hit_as_existing(
        self,
        direct_executor: DirectSwapExecutor,
        rpc_pool: Any,
    ) -> None:
        """Lagging RPC misses must not trigger duplicate accumulator init."""
        missing_client = AsyncMock()
        missing_client.get_account_info = AsyncMock(return_value=_AccountResp(None))
        hit_client = AsyncMock()
        hit_client.get_account_info = AsyncMock(return_value=_AccountResp(object()))
        rpc_pool.__len__.return_value = 2
        rpc_pool.get_client_at_index.side_effect = [missing_client, hit_client]

        exists = await direct_executor._account_exists_strict(
            Pubkey.new_unique(),
            operation_name="strict account check",
        )

        assert exists is True
        missing_client.get_account_info.assert_awaited_once()
        hit_client.get_account_info.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_account_exists_strict_skips_endpoint_errors_before_later_hit(
        self,
        direct_executor: DirectSwapExecutor,
        rpc_pool: Any,
    ) -> None:
        """One failing RPC endpoint must not hide a later affirmative account hit."""
        failing_client = AsyncMock()
        failing_client.get_account_info = AsyncMock(side_effect=RuntimeError("boom"))
        hit_client = AsyncMock()
        hit_client.get_account_info = AsyncMock(return_value=_AccountResp(object()))
        rpc_pool.__len__.return_value = 2
        rpc_pool.get_client_at_index.side_effect = [failing_client, hit_client]

        exists = await direct_executor._account_exists_strict(
            Pubkey.new_unique(),
            operation_name="strict account check",
        )

        assert exists is True
        failing_client.get_account_info.assert_awaited_once()
        hit_client.get_account_info.assert_awaited_once()
        rpc_pool.read_with_failover.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_account_exists_strict_raises_when_mixed_results_are_ambiguous(
        self,
        direct_executor: DirectSwapExecutor,
        rpc_pool: Any,
    ) -> None:
        """Missing-plus-error results must fail closed instead of returning false."""
        missing_client = AsyncMock()
        missing_client.get_account_info = AsyncMock(
            side_effect=[_AccountResp(None), _AccountResp(None)]
        )
        failing_client = AsyncMock()
        failing_client.get_account_info = AsyncMock(
            side_effect=[RuntimeError("boom"), RuntimeError("boom")]
        )
        rpc_pool.__len__.return_value = 2
        rpc_pool.get_client_at_index.side_effect = [missing_client, failing_client]

        with pytest.raises(
            ExecutorError,
            match="could not safely determine account existence",
        ):
            await direct_executor._account_exists_strict(
                Pubkey.new_unique(),
                operation_name="strict account check",
            )

        assert missing_client.get_account_info.await_count == 2
        assert failing_client.get_account_info.await_count == 2
        rpc_pool.read_with_failover.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_account_exists_strict_retries_ambiguous_round_before_success(
        self,
        direct_executor: DirectSwapExecutor,
        rpc_pool: Any,
    ) -> None:
        """A second strict sweep can rescue transient ambiguous read results."""
        missing_client = AsyncMock()
        missing_client.get_account_info = AsyncMock(
            side_effect=[_AccountResp(None), _AccountResp(None)]
        )
        recovering_client = AsyncMock()
        recovering_client.get_account_info = AsyncMock(
            side_effect=[RuntimeError("boom"), _AccountResp(object())]
        )
        rpc_pool.__len__.return_value = 2
        rpc_pool.get_client_at_index.side_effect = [missing_client, recovering_client]

        exists = await direct_executor._account_exists_strict(
            Pubkey.new_unique(),
            operation_name="strict account check",
        )

        assert exists is True
        assert missing_client.get_account_info.await_count == 2
        assert recovering_client.get_account_info.await_count == 2
        rpc_pool.read_with_failover.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_account_exists_strict_falls_back_when_no_strict_clients_available(
        self,
        direct_executor: DirectSwapExecutor,
        rpc_pool: Any,
    ) -> None:
        """Legacy test pools without endpoint enumeration still use generic failover."""
        rpc_pool.__len__.return_value = 0
        rpc_pool.read_with_failover = AsyncMock(return_value=_AccountResp(object()))

        exists = await direct_executor._account_exists_strict(
            Pubkey.new_unique(),
            operation_name="strict account check",
        )

        assert exists is True
        rpc_pool.read_with_failover.assert_awaited_once()
        assert rpc_pool.read_with_failover.await_args.kwargs["operation_name"] == (
            "strict account check"
        )

    @pytest.mark.asyncio
    async def test_get_pumpswap_cashback_balance_returns_zero_when_ata_missing(
        self,
        direct_executor: DirectSwapExecutor,
        rpc_pool: Any,
    ) -> None:
        """Missing accumulator WSOL ATA means no unclaimed PumpSwap cashback."""
        direct_executor._wallet.pubkey.return_value = Pubkey.new_unique()
        direct_executor._account_exists_strict = AsyncMock(return_value=False)  # type: ignore[method-assign]

        balance = await direct_executor.get_pumpswap_cashback_balance_lamports()

        assert balance == 0
        direct_executor._account_exists_strict.assert_awaited_once()  # type: ignore[attr-defined]
        assert direct_executor._account_exists_strict.await_args.kwargs[
            "operation_name"
        ] == (  # type: ignore[attr-defined]
            "pumpswap cashback accumulator WSOL ATA lookup"
        )

    @pytest.mark.asyncio
    async def test_get_pumpswap_cashback_balance_reads_token_amount(
        self,
        direct_executor: DirectSwapExecutor,
        rpc_pool: Any,
    ) -> None:
        """Existing accumulator WSOL ATA balance is parsed as raw lamports."""
        direct_executor._wallet.pubkey.return_value = Pubkey.new_unique()
        direct_executor._account_exists_strict = AsyncMock(return_value=True)  # type: ignore[method-assign]
        rpc_pool.read_with_failover = AsyncMock(
            return_value=_TokenBalanceResp(value=_TokenBalanceValue(amount="12345"))
        )

        balance = await direct_executor.get_pumpswap_cashback_balance_lamports()

        assert balance == 12345
        assert rpc_pool.read_with_failover.await_args.kwargs["operation_name"] == (
            "pumpswap cashback accumulator balance"
        )

    @pytest.mark.asyncio
    async def test_claim_pumpswap_cashback_skips_when_below_threshold(
        self,
        direct_executor: DirectSwapExecutor,
        tx_sender: Any,
    ) -> None:
        """Claim path avoids fees when no meaningful cashback is available."""
        direct_executor.get_pumpswap_cashback_balance_lamports = AsyncMock(  # type: ignore[method-assign]
            return_value=0
        )

        receipt = await direct_executor.claim_pumpswap_cashback(min_lamports=1)

        assert receipt is None
        tx_sender.send_and_confirm.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_claim_pumpswap_cashback_does_not_unwrap_existing_wsol_ata(
        self,
        direct_executor: DirectSwapExecutor,
        rpc_pool: Any,
        tx_sender: Any,
    ) -> None:
        """Existing user WSOL must stay open even when the caller requests unwrap."""
        direct_executor._wallet.pubkey.return_value = Pubkey.new_unique()
        direct_executor.get_pumpswap_cashback_balance_lamports = AsyncMock(  # type: ignore[method-assign]
            return_value=12_345
        )
        direct_executor._account_exists_strict = AsyncMock(return_value=True)  # type: ignore[method-assign]
        rpc_pool.read_with_failover = AsyncMock(
            return_value=_LatestBlockhashResp(
                value=_LatestBlockhashValue(blockhash="bh")
            )
        )
        set_cu_limit_ix = MagicMock(name="set_cu_limit_ix")
        create_user_wsol_ix = MagicMock(name="create_user_wsol_ix")
        message = MagicMock(name="message")

        class _FakeTx:
            def __bytes__(self) -> bytes:  # noqa: D105
                return b"cashback-tx"

        with (
            patch(
                "helios.trading.direct_swap.get_compute_units",
                return_value=200_000,
            ),
            patch(
                "solders.compute_budget.set_compute_unit_limit",
                return_value=set_cu_limit_ix,
            ),
            patch(
                "spl.token.instructions.create_idempotent_associated_token_account",
                return_value=create_user_wsol_ix,
            ) as create_ata,
            patch("spl.token.instructions.close_account") as close_account,
            patch(
                "solders.message.MessageV0.try_compile", return_value=message
            ) as try_compile,
            patch(
                "solders.transaction.VersionedTransaction",
                return_value=_FakeTx(),
            ),
        ):
            receipt = await direct_executor.claim_pumpswap_cashback(unwrap_to_sol=True)

        assert receipt == {
            "tx_sig": "sig",
            "cashback_lamports": 12_345,
            "fee_lamports": 5000,
            "slot": 111,
            "block_time": 222,
            "output_mint": WSOL_MINT_ADDRESS,
            "unwrapped_to_sol": False,
            "user_wsol_ata_existed": True,
        }
        create_ata.assert_called_once()
        close_account.assert_not_called()
        compiled_instructions = try_compile.call_args.kwargs["instructions"]
        assert compiled_instructions[0] is set_cu_limit_ix
        assert compiled_instructions[1] is create_user_wsol_ix
        assert compiled_instructions[2].data.hex() == "253a237ebe35e4c5"
        assert len(compiled_instructions) == 3
        tx_sender.send_and_confirm.assert_awaited_once()
        assert tx_sender.send_and_confirm.await_args.args[0] == "Y2FzaGJhY2stdHg="
        assert tx_sender.send_and_confirm.await_args.kwargs["trade_value_usd"] is None

    @pytest.mark.asyncio
    async def test_claim_pumpswap_cashback_unwraps_when_this_call_created_wsol_ata(
        self,
        direct_executor: DirectSwapExecutor,
        rpc_pool: Any,
        tx_sender: Any,
    ) -> None:
        """Explicit unwrap is safe when claim created the user's WSOL ATA."""
        direct_executor._wallet.pubkey.return_value = Pubkey.new_unique()
        direct_executor.get_pumpswap_cashback_balance_lamports = AsyncMock(  # type: ignore[method-assign]
            return_value=12_345
        )
        direct_executor._account_exists_strict = AsyncMock(return_value=False)  # type: ignore[method-assign]
        rpc_pool.read_with_failover = AsyncMock(
            return_value=_LatestBlockhashResp(
                value=_LatestBlockhashValue(blockhash="bh")
            )
        )
        set_cu_limit_ix = MagicMock(name="set_cu_limit_ix")
        create_user_wsol_ix = MagicMock(name="create_user_wsol_ix")
        close_user_wsol_ix = MagicMock(name="close_user_wsol_ix")
        message = MagicMock(name="message")

        class _FakeTx:
            def __bytes__(self) -> bytes:  # noqa: D105
                return b"cashback-tx"

        with (
            patch(
                "helios.trading.direct_swap.get_compute_units",
                return_value=200_000,
            ),
            patch(
                "solders.compute_budget.set_compute_unit_limit",
                return_value=set_cu_limit_ix,
            ),
            patch(
                "spl.token.instructions.create_idempotent_associated_token_account",
                return_value=create_user_wsol_ix,
            ) as create_ata,
            patch(
                "spl.token.instructions.close_account",
                return_value=close_user_wsol_ix,
            ) as close_account,
            patch(
                "solders.message.MessageV0.try_compile", return_value=message
            ) as try_compile,
            patch(
                "solders.transaction.VersionedTransaction",
                return_value=_FakeTx(),
            ),
        ):
            receipt = await direct_executor.claim_pumpswap_cashback(unwrap_to_sol=True)

        assert receipt == {
            "tx_sig": "sig",
            "cashback_lamports": 12_345,
            "fee_lamports": 5000,
            "slot": 111,
            "block_time": 222,
            "output_mint": WSOL_MINT_ADDRESS,
            "unwrapped_to_sol": True,
            "user_wsol_ata_existed": False,
        }
        create_ata.assert_called_once()
        close_account.assert_called_once()
        compiled_instructions = try_compile.call_args.kwargs["instructions"]
        assert compiled_instructions[0] is set_cu_limit_ix
        assert compiled_instructions[1] is create_user_wsol_ix
        assert compiled_instructions[2].data.hex() == "253a237ebe35e4c5"
        assert compiled_instructions[3] is close_user_wsol_ix
        tx_sender.send_and_confirm.assert_awaited_once()
        assert tx_sender.send_and_confirm.await_args.args[0] == "Y2FzaGJhY2stdHg="
        assert tx_sender.send_and_confirm.await_args.kwargs["trade_value_usd"] is None


class TestDirectSwapExecutorExecute:
    @pytest.fixture
    def program_id(self) -> str:
        return "Program111"

    @pytest.fixture
    def pool_address(self) -> str:
        return "Pool111"

    @pytest.fixture
    def token_mint(self, sample_pool_address: str) -> str:
        # Any valid Pubkey string works; this is deterministic and already available as a fixture.
        return sample_pool_address

    def _patch_direct_swap_happy_path(
        self,
        *,
        expected_out: int = 2_500_000_000,
        base_mint: str = "TokenMint111",
        quote_mint: str = USDC_MINT_ADDRESS,
    ) -> Any:
        pool_state = MagicMock(name="pool_state")
        pool_state.base_mint = base_mint
        pool_state.quote_mint = quote_mint
        pool_state.base_token_program = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
        pool_state.quote_token_program = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"

        fetcher = MagicMock()
        fetcher.fetch_pool_state = AsyncMock(return_value=pool_state)

        builder = MagicMock()
        builder.calculate_output = MagicMock(return_value=expected_out)

        swap_result = MagicMock()
        swap_result.instructions = [MagicMock(name="swap_ix")]
        builder.build_swap_instructions = MagicMock(return_value=swap_result)

        patches = [
            patch(
                "helios.trading.direct_swap.registry.get_amm_type_label",
                return_value="amm",
            ),
            patch(
                "helios.trading.direct_swap.registry.get_default_fee_bps",
                return_value=25,
            ),
            patch("helios.trading.direct_swap.PoolStateFetcher", return_value=fetcher),
            patch("helios.trading.direct_swap.get_swap_builder", return_value=builder),
            patch(
                "helios.trading.direct_swap.calculate_min_output",
                return_value=expected_out - 1,
            ),
            patch("helios.trading.direct_swap.get_compute_units", return_value=200_000),
            patch("helios.trading.direct_swap.record_swap_attempt"),
            patch("helios.trading.direct_swap.record_swap_success"),
            patch("helios.trading.direct_swap.record_swap_failure"),
            patch("helios.trading.direct_swap.observe_swap_latency"),
        ]

        return pool_state, fetcher, builder, swap_result, patches

    @pytest.mark.asyncio
    async def test_execute_buy_happy_path_builds_and_sends_tx_and_returns_receipt(
        self,
        direct_executor: DirectSwapExecutor,
        mock_app_config: Any,
        rpc_pool: Any,
        decimals_cache: Any,
        tx_sender: Any,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """Successful execution records swap metrics, calls tx sender, and formats receipt."""
        amount = 1_000_000  # 1 USDC
        slippage_bps = 50

        pool_state, fetcher, builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(base_mint=token_mint)
        )

        set_cu_limit_ix = MagicMock(name="set_cu_limit_ix")
        ata_ix = MagicMock(name="ata_ix")
        message = MagicMock(name="message")

        class _FakeTx:
            def __bytes__(self) -> bytes:  # noqa: D105
                return b"tx-bytes"

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)

            set_cu_limit = stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_limit",
                    return_value=set_cu_limit_ix,
                )
            )
            create_ata = stack.enter_context(
                patch(
                    "spl.token.instructions.create_idempotent_associated_token_account",
                    return_value=ata_ix,
                )
            )
            try_compile = stack.enter_context(
                patch("solders.message.MessageV0.try_compile", return_value=message)
            )
            versioned_tx = stack.enter_context(
                patch(
                    "solders.transaction.VersionedTransaction", return_value=_FakeTx()
                )
            )
            stack.enter_context(
                patch(
                    "solders.pubkey.Pubkey.from_string",
                    return_value=MagicMock(name="pubkey"),
                )
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_get_associated_token_address",
                    side_effect=[MagicMock(name="in_ata"), MagicMock(name="out_ata")],
                )
            )

            receipt = await direct_executor.execute(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=USDC_MINT_ADDRESS,
                output_mint=token_mint,
                amount=amount,
                slippage_bps=slippage_bps,
            )

        # Decimals: USDC is constant, output mint uses cache.
        decimals_cache.get_or_fetch.assert_awaited_once()

        # State fetch wired with base/quote decimals for buy direction.
        fetcher.fetch_pool_state.assert_awaited_once()
        fetch_kwargs = fetcher.fetch_pool_state.call_args.kwargs
        assert fetch_kwargs["pool_address"] == pool_address
        assert fetch_kwargs["program_id"] == program_id
        assert fetch_kwargs["base_decimals"] == 9
        assert fetch_kwargs["quote_decimals"] == USDC_DECIMALS
        assert fetch_kwargs["fee_bps"] == 25

        # Builder output and instruction build wired correctly.
        builder.calculate_output.assert_called_once_with(
            pool_state, USDC_MINT_ADDRESS, amount
        )
        builder.build_swap_instructions.assert_called_once()

        # Compute units always set; priority fee is disabled in this fixture.
        set_cu_limit.assert_called_once_with(200_000)
        assert mock_app_config.PRIORITY_FEE_LAMPORTS == 0
        assert rpc_pool.read_with_failover.await_args.kwargs["operation_name"] == (
            "direct swap recent blockhash"
        )

        # Output ATA create instruction is always added.
        create_ata.assert_called_once()
        try_compile.assert_called_once()
        versioned_tx.assert_called_once()

        # Sent transaction includes USD trade value for USDC input.
        args, kwargs = tx_sender.send_and_confirm.call_args
        assert kwargs["trade_value_usd"] == Decimal(amount) / Decimal(10**USDC_DECIMALS)
        assert kwargs["attempt"] == 0
        assert args[0] == "dHgtYnl0ZXM="  # base64("tx-bytes")

        assert receipt["tx_sig"] == "sig"
        assert receipt["input_mint"] == USDC_MINT_ADDRESS
        assert receipt["output_mint"] == token_mint
        assert receipt["slippage_bps"] == slippage_bps
        assert receipt["fee_lamports"] == 5000
        assert receipt["slot"] == 111
        assert receipt["block_time"] == 222
        assert receipt["price_usd"] == Decimal("0.4")
        assert receipt["qty_in"] == Decimal("1")
        assert receipt["qty_out"] == Decimal("2.5")
        assert receipt["fill_actualized"] is False

    @pytest.mark.asyncio
    async def test_execute_wsol_buy_wraps_input_and_uses_idempotent_atas(
        self,
        direct_executor: DirectSwapExecutor,
        rpc_pool: Any,
        tx_sender: Any,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """WSOL-funded direct buys should wrap SOL before submitting the swap."""
        amount = 500_000_000
        pool_state, fetcher, builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(
                base_mint=token_mint, quote_mint=WSOL_MINT_ADDRESS
            )
        )
        pool_state.base_mint = token_mint
        pool_state.quote_mint = WSOL_MINT_ADDRESS
        pool_state.base_token_program = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
        pool_state.quote_token_program = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"

        compute_ix = MagicMock(name="compute_ix")
        wrap_ata_ix = MagicMock(name="wrap_ata_ix")
        transfer_ix = MagicMock(name="transfer_ix")
        sync_ix = MagicMock(name="sync_ix")
        output_ata_ix = MagicMock(name="output_ata_ix")
        close_ix = MagicMock(name="close_ix")
        message = MagicMock(name="message")

        class _FakeTx:
            def __bytes__(self) -> bytes:  # noqa: D105
                return b"tx-bytes"

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)

            stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_limit",
                    return_value=compute_ix,
                )
            )
            create_ata = stack.enter_context(
                patch(
                    "spl.token.instructions.create_idempotent_associated_token_account",
                    side_effect=[wrap_ata_ix, output_ata_ix],
                )
            )
            transfer_lamports = stack.enter_context(
                patch(
                    "solders.system_program.transfer",
                    return_value=transfer_ix,
                )
            )
            sync_native_ix = stack.enter_context(
                patch(
                    "spl.token.instructions.sync_native",
                    return_value=sync_ix,
                )
            )
            close_account_ix = stack.enter_context(
                patch(
                    "spl.token.instructions.close_account",
                    return_value=close_ix,
                )
            )
            try_compile = stack.enter_context(
                patch("solders.message.MessageV0.try_compile", return_value=message)
            )
            stack.enter_context(
                patch(
                    "solders.transaction.VersionedTransaction", return_value=_FakeTx()
                )
            )
            stack.enter_context(
                patch(
                    "solders.pubkey.Pubkey.from_string",
                    return_value=MagicMock(name="pubkey"),
                )
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_get_associated_token_address",
                    side_effect=[
                        MagicMock(name="input_ata"),
                        MagicMock(name="output_ata"),
                    ],
                )
            )

            await direct_executor.execute(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=WSOL_MINT_ADDRESS,
                output_mint=token_mint,
                amount=amount,
                slippage_bps=50,
            )

        assert create_ata.call_count == 2
        transfer_lamports.assert_called_once()
        sync_native_ix.assert_called_once()
        close_account_ix.assert_called_once()
        compile_instructions = try_compile.call_args.kwargs["instructions"]
        assert compile_instructions[:5] == [
            compute_ix,
            wrap_ata_ix,
            transfer_ix,
            sync_ix,
            output_ata_ix,
        ]
        assert compile_instructions[-1] == close_ix
        tx_sender.send_and_confirm.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_execute_wsol_buy_keeps_existing_input_wsol_ata_open(
        self,
        direct_executor: DirectSwapExecutor,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """WSOL-funded buys must not close a pre-existing user WSOL ATA."""
        amount = 500_000_000
        _pool_state, _fetcher, _builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(
                base_mint=token_mint, quote_mint=WSOL_MINT_ADDRESS
            )
        )

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)
            stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_limit",
                    return_value=MagicMock(name="compute_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.create_idempotent_associated_token_account",
                    return_value=MagicMock(name="ata_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.system_program.transfer",
                    return_value=MagicMock(name="transfer_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.sync_native",
                    return_value=MagicMock(name="sync_ix"),
                )
            )
            close_account_ix = stack.enter_context(
                patch("spl.token.instructions.close_account")
            )
            stack.enter_context(
                patch(
                    "solders.message.MessageV0.try_compile",
                    return_value=MagicMock(name="message"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.transaction.VersionedTransaction",
                    return_value=MagicMock(__bytes__=lambda self: b"tx-bytes"),
                )
            )
            stack.enter_context(patch("base64.b64encode", return_value=b"dHgtYnl0ZXM="))
            stack.enter_context(
                patch(
                    "solders.pubkey.Pubkey.from_string",
                    return_value=MagicMock(name="pubkey"),
                )
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_get_associated_token_address",
                    side_effect=[
                        MagicMock(name="input_ata"),
                        MagicMock(name="output_ata"),
                    ],
                )
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_account_exists_strict",
                    new=AsyncMock(return_value=True),
                )
            )

            await direct_executor.execute(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=WSOL_MINT_ADDRESS,
                output_mint=token_mint,
                amount=amount,
                slippage_bps=50,
            )

        close_account_ix.assert_not_called()

    @pytest.mark.asyncio
    async def test_execute_wsol_buy_ambiguous_cleanup_lookup_keeps_ata_open_and_sends(
        self,
        direct_executor: DirectSwapExecutor,
        tx_sender: Any,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """Ambiguous WSOL cleanup reads should preserve the ATA, not abort the buy."""
        amount = 500_000_000
        _pool_state, _fetcher, _builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(
                base_mint=token_mint, quote_mint=WSOL_MINT_ADDRESS
            )
        )

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)
            stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_limit",
                    return_value=MagicMock(name="compute_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.create_idempotent_associated_token_account",
                    return_value=MagicMock(name="ata_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.system_program.transfer",
                    return_value=MagicMock(name="transfer_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.sync_native",
                    return_value=MagicMock(name="sync_ix"),
                )
            )
            close_account_ix = stack.enter_context(
                patch("spl.token.instructions.close_account")
            )
            stack.enter_context(
                patch(
                    "solders.message.MessageV0.try_compile",
                    return_value=MagicMock(name="message"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.transaction.VersionedTransaction",
                    return_value=MagicMock(__bytes__=lambda self: b"tx-bytes"),
                )
            )
            stack.enter_context(patch("base64.b64encode", return_value=b"dHgtYnl0ZXM="))
            stack.enter_context(
                patch(
                    "solders.pubkey.Pubkey.from_string",
                    return_value=MagicMock(name="pubkey"),
                )
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_get_associated_token_address",
                    side_effect=[
                        MagicMock(name="input_ata"),
                        MagicMock(name="output_ata"),
                    ],
                )
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_account_exists_strict",
                    new=AsyncMock(
                        side_effect=ExecutorError("ambiguous cleanup lookup")
                    ),
                )
            )

            await direct_executor.execute(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=WSOL_MINT_ADDRESS,
                output_mint=token_mint,
                amount=amount,
                slippage_bps=50,
            )

        close_account_ix.assert_not_called()
        tx_sender.send_and_confirm.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_execute_wsol_buy_derives_token_program_aware_atas(
        self,
        direct_executor: DirectSwapExecutor,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """WSOL buys must derive user ATAs with the pool-side token program ids."""
        amount = 500_000_000
        pool_state, _fetcher, _builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(
                base_mint=token_mint, quote_mint=WSOL_MINT_ADDRESS
            )
        )
        pool_state.base_mint = token_mint
        pool_state.quote_mint = WSOL_MINT_ADDRESS
        pool_state.base_token_program = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
        pool_state.quote_token_program = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)

            stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_limit",
                    return_value=MagicMock(name="compute_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.create_idempotent_associated_token_account",
                    return_value=MagicMock(name="ata_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.system_program.transfer",
                    return_value=MagicMock(name="transfer_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.sync_native",
                    return_value=MagicMock(name="sync_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.close_account",
                    return_value=MagicMock(name="close_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.message.MessageV0.try_compile",
                    return_value=MagicMock(name="message"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.transaction.VersionedTransaction",
                    return_value=MagicMock(__bytes__=lambda self: b"tx-bytes"),
                )
            )
            stack.enter_context(patch("base64.b64encode", return_value=b"dHgtYnl0ZXM="))

            def _pubkey_from_string(value: str) -> str:
                return f"pubkey:{value}"

            stack.enter_context(
                patch(
                    "solders.pubkey.Pubkey.from_string",
                    side_effect=_pubkey_from_string,
                )
            )
            get_ata = stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_get_associated_token_address",
                    side_effect=[
                        MagicMock(name="input_ata"),
                        MagicMock(name="output_ata"),
                    ],
                )
            )

            await direct_executor.execute(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=WSOL_MINT_ADDRESS,
                output_mint=token_mint,
                amount=amount,
                slippage_bps=50,
            )

        input_call, output_call = get_ata.call_args_list
        assert input_call.kwargs["token_program_id"] == (
            "pubkey:TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
        )
        assert output_call.kwargs["token_program_id"] == (
            "pubkey:TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
        )

    @pytest.mark.asyncio
    async def test_execute_usd1_buy_route_is_classified_as_buy_and_valued_in_usd(
        self,
        direct_executor: DirectSwapExecutor,
        rpc_pool: Any,
        decimals_cache: Any,
        tx_sender: Any,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """USD1 -> token direct routes should behave like entry-shaped buy paths."""
        amount = 2_000_000  # 2 USD1
        slippage_bps = 50
        pool_state, fetcher, builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(
                base_mint=token_mint, quote_mint=USD1_MINT_ADDRESS
            )
        )

        set_cu_limit_ix = MagicMock(name="set_cu_limit_ix")
        ata_ix = MagicMock(name="ata_ix")
        message = MagicMock(name="message")

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)
            record_attempt = stack.enter_context(
                patch("helios.trading.direct_swap.record_swap_attempt")
            )
            stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_limit",
                    return_value=set_cu_limit_ix,
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.create_idempotent_associated_token_account",
                    return_value=ata_ix,
                )
            )
            stack.enter_context(
                patch("solders.message.MessageV0.try_compile", return_value=message)
            )
            stack.enter_context(
                patch(
                    "solders.transaction.VersionedTransaction",
                    return_value=MagicMock(__bytes__=lambda self: b"tx-bytes"),
                )
            )
            stack.enter_context(patch("base64.b64encode", return_value=b"dHgtYnl0ZXM="))
            stack.enter_context(
                patch(
                    "solders.pubkey.Pubkey.from_string",
                    return_value=MagicMock(name="pubkey"),
                )
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_get_associated_token_address",
                    side_effect=[MagicMock(name="in_ata"), MagicMock(name="out_ata")],
                )
            )

            receipt = await direct_executor.execute(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=USD1_MINT_ADDRESS,
                output_mint=token_mint,
                amount=amount,
                slippage_bps=slippage_bps,
            )

        record_attempt.assert_called_with("amm", "buy")
        args, kwargs = tx_sender.send_and_confirm.call_args
        assert kwargs["trade_value_usd"] == Decimal("2")
        assert args[0] == "dHgtYnl0ZXM="
        assert receipt["input_mint"] == USD1_MINT_ADDRESS
        assert receipt["price_usd"] == Decimal("0.8")

    @pytest.mark.asyncio
    async def test_execute_wsol_buy_route_normalizes_price_and_trade_value_when_flag_enabled(
        self,
        direct_executor: DirectSwapExecutor,
        mock_app_config: Any,
        tx_sender: Any,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """WSOL direct BUYs should carry FX metadata and USD trade value in Phase 3 mode."""
        mock_app_config.SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING = True
        amount = 2_000_000_000  # 2 SOL
        sol_price_usd = Decimal("25")
        slippage_bps = 50
        _pool_state, _fetcher, _builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(
                base_mint=token_mint, quote_mint=WSOL_MINT_ADDRESS
            )
        )

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)
            stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_limit",
                    return_value=MagicMock(name="set_cu_limit_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.create_idempotent_associated_token_account",
                    return_value=MagicMock(name="ata_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.system_program.transfer",
                    return_value=MagicMock(name="transfer_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.sync_native",
                    return_value=MagicMock(name="sync_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.close_account",
                    return_value=MagicMock(name="close_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.message.MessageV0.try_compile",
                    return_value=MagicMock(name="message"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.transaction.VersionedTransaction",
                    return_value=MagicMock(__bytes__=lambda self: b"tx-bytes"),
                )
            )
            stack.enter_context(patch("base64.b64encode", return_value=b"dHgtYnl0ZXM="))
            stack.enter_context(
                patch(
                    "solders.pubkey.Pubkey.from_string",
                    return_value=MagicMock(name="pubkey"),
                )
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_get_associated_token_address",
                    side_effect=[MagicMock(name="in_ata"), MagicMock(name="out_ata")],
                )
            )

            receipt = await direct_executor.execute(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=WSOL_MINT_ADDRESS,
                output_mint=token_mint,
                amount=amount,
                sol_price_usd=sol_price_usd,
                fx_estimated=True,
                slippage_bps=slippage_bps,
            )

        call_kwargs = tx_sender.send_and_confirm.call_args.kwargs
        assert call_kwargs["trade_value_usd"] == Decimal("50")
        assert call_kwargs["sol_price_usd"] == sol_price_usd
        assert receipt["price_usd"] == Decimal("20")
        assert receipt["fx_rate"] == sol_price_usd
        assert receipt["fx_estimated"] is True
        assert receipt["fill_actualized"] is False

    @pytest.mark.asyncio
    async def test_execute_wsol_buy_route_preserves_legacy_zero_price_when_flag_disabled(
        self,
        direct_executor: DirectSwapExecutor,
        mock_app_config: Any,
        tx_sender: Any,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """Flag-off WSOL direct BUYs should keep the legacy non-normalized contract."""
        mock_app_config.SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING = False
        amount = 2_000_000_000
        _pool_state, _fetcher, _builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(
                base_mint=token_mint, quote_mint=WSOL_MINT_ADDRESS
            )
        )

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)
            stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_limit",
                    return_value=MagicMock(name="set_cu_limit_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.create_idempotent_associated_token_account",
                    return_value=MagicMock(name="ata_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.system_program.transfer",
                    return_value=MagicMock(name="transfer_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.sync_native",
                    return_value=MagicMock(name="sync_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.close_account",
                    return_value=MagicMock(name="close_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.message.MessageV0.try_compile",
                    return_value=MagicMock(name="message"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.transaction.VersionedTransaction",
                    return_value=MagicMock(__bytes__=lambda self: b"tx-bytes"),
                )
            )
            stack.enter_context(patch("base64.b64encode", return_value=b"dHgtYnl0ZXM="))
            stack.enter_context(
                patch(
                    "solders.pubkey.Pubkey.from_string",
                    return_value=MagicMock(name="pubkey"),
                )
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_get_associated_token_address",
                    side_effect=[MagicMock(name="in_ata"), MagicMock(name="out_ata")],
                )
            )

            receipt = await direct_executor.execute(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=WSOL_MINT_ADDRESS,
                output_mint=token_mint,
                amount=amount,
                sol_price_usd=Decimal("25"),
                fx_estimated=False,
                slippage_bps=50,
            )

        call_kwargs = tx_sender.send_and_confirm.call_args.kwargs
        assert call_kwargs["trade_value_usd"] is None
        assert call_kwargs["sol_price_usd"] is None
        assert receipt["price_usd"] == Decimal("0")
        assert "fx_rate" not in receipt
        assert receipt["fill_actualized"] is False

    @pytest.mark.asyncio
    async def test_execute_wsol_sell_route_normalizes_price_and_trade_value_when_flag_enabled(
        self,
        direct_executor: DirectSwapExecutor,
        mock_app_config: Any,
        tx_sender: Any,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """WSOL direct SELLs should carry USD-normalized price and Jito trade value."""
        mock_app_config.SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING = True
        amount = 1_500_000_000
        sol_price_usd = Decimal("25")
        slippage_bps = 50
        expected_out = 2_000_000_000
        _pool_state, _fetcher, _builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(
                expected_out=expected_out,
                base_mint=token_mint,
                quote_mint=WSOL_MINT_ADDRESS,
            )
        )

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)
            stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_limit",
                    return_value=MagicMock(name="set_cu_limit_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.create_idempotent_associated_token_account",
                    return_value=MagicMock(name="ata_ix"),
                )
            )
            close_account_ix = stack.enter_context(
                patch(
                    "spl.token.instructions.close_account",
                    return_value=MagicMock(name="close_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.message.MessageV0.try_compile",
                    return_value=MagicMock(name="message"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.transaction.VersionedTransaction",
                    return_value=MagicMock(__bytes__=lambda self: b"tx-bytes"),
                )
            )
            stack.enter_context(patch("base64.b64encode", return_value=b"dHgtYnl0ZXM="))
            stack.enter_context(
                patch(
                    "solders.pubkey.Pubkey.from_string",
                    return_value=MagicMock(name="pubkey"),
                )
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_get_associated_token_address",
                    side_effect=[MagicMock(name="in_ata"), MagicMock(name="out_ata")],
                )
            )

            receipt = await direct_executor.execute(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=token_mint,
                output_mint=WSOL_MINT_ADDRESS,
                amount=amount,
                sol_price_usd=sol_price_usd,
                fx_estimated=False,
                slippage_bps=slippage_bps,
            )

        call_kwargs = tx_sender.send_and_confirm.call_args.kwargs
        close_account_ix.assert_called_once()
        assert call_kwargs["trade_value_usd"] == Decimal("50")
        assert call_kwargs["sol_price_usd"] == sol_price_usd
        # USD-normalized price = trade value / input qty (50 / 1.5). Compute the
        # expectation with the same division so the assertion holds regardless of
        # the active decimal context precision (helios.utils.price_liquidity sets
        # getcontext().prec = 60 at import time when it is in the import graph).
        assert receipt["price_usd"] == Decimal("50") / Decimal("1.5")
        assert receipt["fx_rate"] == sol_price_usd
        assert receipt["fx_estimated"] is False
        assert receipt["fill_actualized"] is False

    @pytest.mark.asyncio
    async def test_execute_wsol_sell_keeps_existing_output_wsol_ata_open(
        self,
        direct_executor: DirectSwapExecutor,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """Token -> WSOL exits must not close a pre-existing user WSOL ATA."""
        amount = 1_500_000_000
        expected_out = 2_000_000_000
        _pool_state, _fetcher, _builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(
                expected_out=expected_out,
                base_mint=token_mint,
                quote_mint=WSOL_MINT_ADDRESS,
            )
        )

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)
            stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_limit",
                    return_value=MagicMock(name="set_cu_limit_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.create_idempotent_associated_token_account",
                    return_value=MagicMock(name="ata_ix"),
                )
            )
            close_account_ix = stack.enter_context(
                patch("spl.token.instructions.close_account")
            )
            stack.enter_context(
                patch(
                    "solders.message.MessageV0.try_compile",
                    return_value=MagicMock(name="message"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.transaction.VersionedTransaction",
                    return_value=MagicMock(__bytes__=lambda self: b"tx-bytes"),
                )
            )
            stack.enter_context(patch("base64.b64encode", return_value=b"dHgtYnl0ZXM="))
            stack.enter_context(
                patch(
                    "solders.pubkey.Pubkey.from_string",
                    return_value=MagicMock(name="pubkey"),
                )
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_get_associated_token_address",
                    side_effect=[
                        MagicMock(name="input_ata"),
                        MagicMock(name="output_ata"),
                    ],
                )
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_account_exists_strict",
                    new=AsyncMock(return_value=True),
                )
            )

            await direct_executor.execute(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=token_mint,
                output_mint=WSOL_MINT_ADDRESS,
                amount=amount,
                sol_price_usd=Decimal("25"),
                fx_estimated=False,
                slippage_bps=50,
            )

        close_account_ix.assert_not_called()

    @pytest.mark.asyncio
    async def test_execute_wsol_sell_closes_output_ata_back_to_native_sol(
        self,
        direct_executor: DirectSwapExecutor,
        tx_sender: Any,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """Token -> WSOL exits should close the wrapped output ATA after the swap."""
        amount = 1_500_000_000
        expected_out = 2_000_000_000
        _pool_state, _fetcher, _builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(
                expected_out=expected_out,
                base_mint=token_mint,
                quote_mint=WSOL_MINT_ADDRESS,
            )
        )

        compute_ix = MagicMock(name="compute_ix")
        output_ata_ix = MagicMock(name="output_ata_ix")
        close_ix = MagicMock(name="close_ix")
        message = MagicMock(name="message")

        class _FakeTx:
            def __bytes__(self) -> bytes:  # noqa: D105
                return b"tx-bytes"

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)
            stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_limit",
                    return_value=compute_ix,
                )
            )
            create_ata = stack.enter_context(
                patch(
                    "spl.token.instructions.create_idempotent_associated_token_account",
                    return_value=output_ata_ix,
                )
            )
            close_account_ix = stack.enter_context(
                patch(
                    "spl.token.instructions.close_account",
                    return_value=close_ix,
                )
            )
            try_compile = stack.enter_context(
                patch("solders.message.MessageV0.try_compile", return_value=message)
            )
            stack.enter_context(
                patch(
                    "solders.transaction.VersionedTransaction", return_value=_FakeTx()
                )
            )
            stack.enter_context(patch("base64.b64encode", return_value=b"dHgtYnl0ZXM="))
            stack.enter_context(
                patch(
                    "solders.pubkey.Pubkey.from_string",
                    return_value=MagicMock(name="pubkey"),
                )
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_get_associated_token_address",
                    side_effect=[
                        MagicMock(name="input_ata"),
                        MagicMock(name="output_ata"),
                    ],
                )
            )

            await direct_executor.execute(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=token_mint,
                output_mint=WSOL_MINT_ADDRESS,
                amount=amount,
                sol_price_usd=Decimal("25"),
                fx_estimated=False,
                slippage_bps=50,
            )

        create_ata.assert_called_once()
        close_account_ix.assert_called_once()
        compile_instructions = try_compile.call_args.kwargs["instructions"]
        assert compile_instructions[:2] == [
            compute_ix,
            output_ata_ix,
        ]
        assert compile_instructions[-1] == close_ix
        tx_sender.send_and_confirm.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_probe_route_builds_usd1_buy_without_sending(
        self,
        direct_executor: DirectSwapExecutor,
        tx_sender: Any,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """Startup probes should build direct USD1 routes without broadcasting."""
        amount = 2_000_000
        expected_out = 2_500_000_000
        _pool_state, _fetcher, _builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(
                expected_out=expected_out,
                base_mint=token_mint,
                quote_mint=USD1_MINT_ADDRESS,
            )
        )

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)
            stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_limit",
                    return_value=MagicMock(name="set_cu_limit_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.create_idempotent_associated_token_account",
                    return_value=MagicMock(name="ata_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.message.MessageV0.try_compile",
                    return_value=MagicMock(name="message"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.transaction.VersionedTransaction",
                    return_value=MagicMock(__bytes__=lambda self: b"tx-bytes"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.pubkey.Pubkey.from_string",
                    return_value=MagicMock(name="pubkey"),
                )
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_get_associated_token_address",
                    side_effect=[MagicMock(name="in_ata"), MagicMock(name="out_ata")],
                )
            )

            result = await direct_executor.probe_route(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=USD1_MINT_ADDRESS,
                output_mint=token_mint,
                amount=amount,
                slippage_bps=50,
            )

        assert result == {
            "in_amount_lamports": amount,
            "out_amount_lamports": expected_out,
        }
        tx_sender.send_and_confirm.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_probe_route_wsol_buy_ambiguous_cleanup_lookup_keeps_ata_open_and_builds(
        self,
        direct_executor: DirectSwapExecutor,
        tx_sender: Any,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """Ambiguous cleanup reads should not block WSOL direct probes."""
        amount = 500_000_000
        expected_out = 2_500_000_000
        _pool_state, _fetcher, _builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(
                expected_out=expected_out,
                base_mint=token_mint,
                quote_mint=WSOL_MINT_ADDRESS,
            )
        )

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)
            stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_limit",
                    return_value=MagicMock(name="set_cu_limit_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.create_idempotent_associated_token_account",
                    return_value=MagicMock(name="ata_ix"),
                )
            )
            close_account_ix = stack.enter_context(
                patch("spl.token.instructions.close_account")
            )
            stack.enter_context(
                patch(
                    "solders.system_program.transfer",
                    return_value=MagicMock(name="transfer_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.sync_native",
                    return_value=MagicMock(name="sync_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.message.MessageV0.try_compile",
                    return_value=MagicMock(name="message"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.transaction.VersionedTransaction",
                    return_value=MagicMock(__bytes__=lambda self: b"tx-bytes"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.pubkey.Pubkey.from_string",
                    return_value=MagicMock(name="pubkey"),
                )
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_get_associated_token_address",
                    side_effect=[MagicMock(name="in_ata"), MagicMock(name="out_ata")],
                )
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_account_exists_strict",
                    new=AsyncMock(
                        side_effect=ExecutorError("ambiguous cleanup lookup")
                    ),
                )
            )

            result = await direct_executor.probe_route(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=WSOL_MINT_ADDRESS,
                output_mint=token_mint,
                amount=amount,
                slippage_bps=50,
            )

        assert result == {
            "in_amount_lamports": amount,
            "out_amount_lamports": expected_out,
        }
        close_account_ix.assert_not_called()
        tx_sender.send_and_confirm.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_probe_route_includes_cashback_setup_instructions_when_present(
        self,
        direct_executor: DirectSwapExecutor,
        tx_sender: Any,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """Route probes should include the same cashback lifecycle setup as live sends."""
        amount = 2_000_000
        expected_out = 2_500_000_000
        _pool_state, _fetcher, _builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(
                expected_out=expected_out,
                base_mint=token_mint,
                quote_mint=USD1_MINT_ADDRESS,
            )
        )
        cashback_setup_ix = MagicMock(name="cashback_setup_ix")

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)
            stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_limit",
                    return_value=MagicMock(name="set_cu_limit_ix"),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.create_idempotent_associated_token_account",
                    return_value=MagicMock(name="ata_ix"),
                )
            )
            try_compile = stack.enter_context(
                patch(
                    "solders.message.MessageV0.try_compile",
                    return_value=MagicMock(name="message"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.transaction.VersionedTransaction",
                    return_value=MagicMock(__bytes__=lambda self: b"tx-bytes"),
                )
            )
            stack.enter_context(
                patch(
                    "solders.pubkey.Pubkey.from_string",
                    return_value=MagicMock(name="pubkey"),
                )
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_get_associated_token_address",
                    side_effect=[MagicMock(name="in_ata"), MagicMock(name="out_ata")],
                )
            )
            cashback_setup = stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_build_pumpswap_cashback_setup_instructions",
                    new=AsyncMock(return_value=[cashback_setup_ix]),
                )
            )

            result = await direct_executor.probe_route(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=USD1_MINT_ADDRESS,
                output_mint=token_mint,
                amount=amount,
                slippage_bps=50,
            )

        assert result == {
            "in_amount_lamports": amount,
            "out_amount_lamports": expected_out,
        }
        cashback_setup.assert_awaited_once()
        compiled_instructions = try_compile.call_args.kwargs["instructions"]
        assert cashback_setup_ix in compiled_instructions
        tx_sender.send_and_confirm.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_execute_includes_priority_fee_instruction_when_configured(
        self,
        direct_executor: DirectSwapExecutor,
        mock_app_config: Any,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """Adds compute unit price instruction when `PRIORITY_FEE_LAMPORTS > 0`."""
        mock_app_config.PRIORITY_FEE_LAMPORTS = 123

        _pool_state, _fetcher, _builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(base_mint=token_mint)
        )

        class _FakeTx:
            def __bytes__(self) -> bytes:  # noqa: D105
                return b"tx-bytes"

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)

            stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_limit",
                    return_value=MagicMock(),
                )
            )
            set_cu_price = stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_price",
                    return_value=MagicMock(),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.create_idempotent_associated_token_account",
                    return_value=MagicMock(),
                )
            )
            stack.enter_context(
                patch("solders.message.MessageV0.try_compile", return_value=MagicMock())
            )
            stack.enter_context(
                patch(
                    "solders.transaction.VersionedTransaction", return_value=_FakeTx()
                )
            )
            stack.enter_context(
                patch("solders.pubkey.Pubkey.from_string", return_value=MagicMock())
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_get_associated_token_address",
                    side_effect=[MagicMock(), MagicMock()],
                )
            )

            await direct_executor.execute(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=USDC_MINT_ADDRESS,
                output_mint=token_mint,
                amount=1_000_000,
                slippage_bps=50,
            )

        set_cu_price.assert_called_once_with(123)

    @pytest.mark.asyncio
    async def test_execute_sell_direction_uses_reversed_base_quote_decimals_and_usd_like_exit_value(
        self,
        direct_executor: DirectSwapExecutor,
        decimals_cache: Any,
        tx_sender: Any,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """Token -> stable exits should be classified as sells and valued in USD."""
        amount = 10_000_000_000

        _pool_state, fetcher, builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(
                expected_out=5_000_000,
                base_mint=token_mint,
                quote_mint=USDC_MINT_ADDRESS,
            )
        )

        class _FakeTx:
            def __bytes__(self) -> bytes:  # noqa: D105
                return b"tx-bytes"

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)

            stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_limit",
                    return_value=MagicMock(),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.create_idempotent_associated_token_account",
                    return_value=MagicMock(),
                )
            )
            stack.enter_context(
                patch("solders.message.MessageV0.try_compile", return_value=MagicMock())
            )
            stack.enter_context(
                patch(
                    "solders.transaction.VersionedTransaction", return_value=_FakeTx()
                )
            )
            stack.enter_context(
                patch("solders.pubkey.Pubkey.from_string", return_value=MagicMock())
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_get_associated_token_address",
                    side_effect=[MagicMock(), MagicMock()],
                )
            )

            receipt = await direct_executor.execute(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=token_mint,
                output_mint=USDC_MINT_ADDRESS,
                amount=amount,
                slippage_bps=50,
            )

        # Input mint was unknown so cache used for input decimals.
        assert decimals_cache.get_or_fetch.await_count == 1

        fetch_kwargs = fetcher.fetch_pool_state.call_args.kwargs
        assert fetch_kwargs["base_decimals"] == 9  # input decimals for sell
        assert fetch_kwargs["quote_decimals"] == USDC_DECIMALS

        args, kwargs = tx_sender.send_and_confirm.call_args
        assert kwargs["trade_value_usd"] == Decimal("5")
        assert args[0] == "dHgtYnl0ZXM="

        assert receipt["price_usd"] == Decimal("0.5")
        assert receipt["qty_in"] == Decimal("10")
        assert receipt["qty_out"] == Decimal("5")
        assert receipt["fill_actualized"] is False

    @pytest.mark.asyncio
    async def test_execute_success_logger_failure_still_returns_receipt(
        self,
        direct_executor: DirectSwapExecutor,
        decimals_cache: Any,
        tx_sender: Any,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """Logger failures must not override a successful direct-swap receipt."""
        _pool_state, _fetcher, _builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(base_mint=token_mint)
        )

        class _FakeTx:
            def __bytes__(self) -> bytes:  # noqa: D105
                return b"tx-bytes"

        direct_executor._logger = MagicMock()
        direct_executor._logger.info.side_effect = RuntimeError("logger broken")

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)

            stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_limit",
                    return_value=MagicMock(),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.create_idempotent_associated_token_account",
                    return_value=MagicMock(),
                )
            )
            stack.enter_context(
                patch("solders.message.MessageV0.try_compile", return_value=MagicMock())
            )
            stack.enter_context(
                patch(
                    "solders.transaction.VersionedTransaction", return_value=_FakeTx()
                )
            )
            stack.enter_context(
                patch("solders.pubkey.Pubkey.from_string", return_value=MagicMock())
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_get_associated_token_address",
                    side_effect=[MagicMock(), MagicMock()],
                )
            )

            receipt = await direct_executor.execute(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=USDC_MINT_ADDRESS,
                output_mint=token_mint,
                amount=1_000_000,
                slippage_bps=50,
            )

        assert receipt["tx_sig"] == "sig"
        decimals_cache.get_or_fetch.assert_awaited_once()
        tx_sender.send_and_confirm.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_execute_passes_tx_sig_hook_to_transaction_sender(
        self,
        direct_executor: DirectSwapExecutor,
        rpc_pool: Any,
        pool_address: str,
        program_id: str,
        token_mint: str,
        tx_sender: Any,
    ) -> None:
        """Direct executor forwards tx hooks to the transaction sender immediately after send."""
        tx_sig_hook = AsyncMock(return_value=None)
        _pool_state, _fetcher, _builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(base_mint=token_mint)
        )

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)

            stack.enter_context(
                patch(
                    "solders.compute_budget.set_compute_unit_limit",
                    return_value=MagicMock(),
                )
            )
            stack.enter_context(
                patch(
                    "spl.token.instructions.create_idempotent_associated_token_account",
                    return_value=MagicMock(),
                )
            )
            stack.enter_context(
                patch("solders.message.MessageV0.try_compile", return_value=MagicMock())
            )

            class _FakeTx:
                def __bytes__(self) -> bytes:  # noqa: D105
                    return b"tx-bytes"

            stack.enter_context(
                patch(
                    "solders.transaction.VersionedTransaction", return_value=_FakeTx()
                )
            )
            stack.enter_context(
                patch("solders.pubkey.Pubkey.from_string", return_value=MagicMock())
            )
            stack.enter_context(
                patch.object(
                    DirectSwapExecutor,
                    "_get_associated_token_address",
                    side_effect=[MagicMock(), MagicMock()],
                )
            )

            await direct_executor.execute(
                pool_address=pool_address,
                program_id=program_id,
                input_mint=USDC_MINT_ADDRESS,
                output_mint=token_mint,
                amount=1_000_000,
                slippage_bps=50,
                tx_sig_hook=tx_sig_hook,
            )

        assert (
            tx_sender.send_and_confirm.await_args.kwargs["tx_sig_hook"] is tx_sig_hook
        )

    @pytest.mark.asyncio
    async def test_execute_rejects_route_mint_mismatch_before_building_swap(
        self,
        direct_executor: DirectSwapExecutor,
        tx_sender: Any,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """Direct execution should fail closed when the requested route disagrees with pool mints."""
        _pool_state, _fetcher, builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(base_mint=token_mint)
        )

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)

            with pytest.raises(ExecutorError, match="route mints did not match"):
                await direct_executor.execute(
                    pool_address=pool_address,
                    program_id=program_id,
                    input_mint=WSOL_MINT_ADDRESS,
                    output_mint=token_mint,
                    amount=1_000_000_000,
                    slippage_bps=50,
                )

        builder.calculate_output.assert_not_called()
        builder.build_swap_instructions.assert_not_called()
        tx_sender.send_and_confirm.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_execute_rejects_non_positive_expected_out_before_tx_build(
        self,
        direct_executor: DirectSwapExecutor,
        tx_sender: Any,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """Direct execution should fail closed on zero/negative simulated out amounts."""
        _pool_state, _fetcher, builder, _swap_result, ds_patches = (
            self._patch_direct_swap_happy_path(
                expected_out=0,
                base_mint=token_mint,
                quote_mint=USDC_MINT_ADDRESS,
            )
        )

        with ExitStack() as stack:
            for p in ds_patches:
                stack.enter_context(p)

            with pytest.raises(ExecutorError, match="non-positive out amount"):
                await direct_executor.execute(
                    pool_address=pool_address,
                    program_id=program_id,
                    input_mint=USDC_MINT_ADDRESS,
                    output_mint=token_mint,
                    amount=1_000_000,
                    slippage_bps=50,
                )

        builder.build_swap_instructions.assert_not_called()
        tx_sender.send_and_confirm.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "exception_name", ["UnsupportedAMMError", "PoolStateParseError"]
    )
    async def test_execute_known_direct_swap_errors_are_reraised(
        self,
        direct_executor: DirectSwapExecutor,
        pool_address: str,
        program_id: str,
        token_mint: str,
        exception_name: str,
    ) -> None:
        """Unsupported/parse errors are not wrapped in `ExecutorError`."""
        import helios.trading.direct_swap as ds

        expected_exc = getattr(ds, exception_name)

        fetcher = MagicMock()
        fetcher.fetch_pool_state = AsyncMock(side_effect=expected_exc("bad pool"))

        with (
            patch(
                "helios.trading.direct_swap.registry.get_amm_type_label",
                return_value="amm",
            ),
            patch("helios.trading.direct_swap.record_swap_attempt") as record_attempt,
            patch("helios.trading.direct_swap.record_swap_failure") as record_failure,
            patch("helios.trading.direct_swap.PoolStateFetcher", return_value=fetcher),
        ):
            with pytest.raises(expected_exc):
                await direct_executor.execute(
                    pool_address=pool_address,
                    program_id=program_id,
                    input_mint=USDC_MINT_ADDRESS,
                    output_mint=token_mint,
                    amount=1_000_000,
                    slippage_bps=50,
                )

        record_attempt.assert_called_once_with("amm", "buy")
        record_failure.assert_called_once_with("amm", "buy", exception_name)

    @pytest.mark.asyncio
    async def test_execute_known_executor_errors_are_reraised(
        self,
        direct_executor: DirectSwapExecutor,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """Known executor errors must preserve their type for worker policy."""
        fetcher = MagicMock()
        fetcher.fetch_pool_state = AsyncMock(
            side_effect=TransactionFailedError("tx failed on-chain")
        )

        with (
            patch(
                "helios.trading.direct_swap.registry.get_amm_type_label",
                return_value="amm",
            ),
            patch("helios.trading.direct_swap.record_swap_attempt") as record_attempt,
            patch("helios.trading.direct_swap.record_swap_failure") as record_failure,
            patch("helios.trading.direct_swap.PoolStateFetcher", return_value=fetcher),
        ):
            with pytest.raises(TransactionFailedError, match="tx failed on-chain"):
                await direct_executor.execute(
                    pool_address=pool_address,
                    program_id=program_id,
                    input_mint=USDC_MINT_ADDRESS,
                    output_mint=token_mint,
                    amount=1_000_000,
                    slippage_bps=50,
                )

        record_attempt.assert_called_once_with("amm", "buy")
        record_failure.assert_called_once_with("amm", "buy", "TransactionFailedError")

    @pytest.mark.asyncio
    async def test_execute_unexpected_error_is_wrapped_in_executor_error(
        self,
        direct_executor: DirectSwapExecutor,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """Unexpected exceptions are recorded and raised as `ExecutorError`."""
        fetcher = MagicMock()
        fetcher.fetch_pool_state = AsyncMock(side_effect=ValueError("boom"))

        with (
            patch(
                "helios.trading.direct_swap.registry.get_amm_type_label",
                return_value="amm",
            ),
            patch("helios.trading.direct_swap.record_swap_attempt"),
            patch("helios.trading.direct_swap.record_swap_failure") as record_failure,
            patch("helios.trading.direct_swap.PoolStateFetcher", return_value=fetcher),
        ):
            with pytest.raises(
                ExecutorError, match="Direct swap execution failed: boom"
            ):
                await direct_executor.execute(
                    pool_address=pool_address,
                    program_id=program_id,
                    input_mint=USDC_MINT_ADDRESS,
                    output_mint=token_mint,
                    amount=1_000_000,
                    slippage_bps=50,
                )

        record_failure.assert_called_once_with("amm", "buy", "ValueError")

    @pytest.mark.asyncio
    async def test_execute_known_error_logger_failure_still_reraises_original(
        self,
        direct_executor: DirectSwapExecutor,
        pool_address: str,
        program_id: str,
        token_mint: str,
    ) -> None:
        """Logger failures must not replace known direct-swap exceptions."""
        import helios.trading.direct_swap as ds

        fetcher = MagicMock()
        fetcher.fetch_pool_state = AsyncMock(
            side_effect=ds.UnsupportedAMMError("bad pool")
        )
        direct_executor._logger = MagicMock()
        direct_executor._logger.error.side_effect = RuntimeError("logger broken")

        with (
            patch(
                "helios.trading.direct_swap.registry.get_amm_type_label",
                return_value="amm",
            ),
            patch("helios.trading.direct_swap.record_swap_attempt"),
            patch("helios.trading.direct_swap.record_swap_failure"),
            patch("helios.trading.direct_swap.PoolStateFetcher", return_value=fetcher),
        ):
            with pytest.raises(ds.UnsupportedAMMError, match="bad pool"):
                await direct_executor.execute(
                    pool_address=pool_address,
                    program_id=program_id,
                    input_mint=USDC_MINT_ADDRESS,
                    output_mint=token_mint,
                    amount=1_000_000,
                    slippage_bps=50,
                )
