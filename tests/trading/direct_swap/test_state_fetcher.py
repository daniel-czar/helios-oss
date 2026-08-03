"""Unit tests for `helios.trading.direct_swap.state_fetcher.PoolStateFetcher`.

These tests mock RPC and decoder boundaries and validate:
- Program routing and error handling in fetch_pool_state()
- Vault reserve fetching and token-program extraction
- Raydium V4 Serum account resolution + 24h cache behavior
- CPMM/Meteora/Pumpswap parsing paths
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest
from solana.rpc.async_api import AsyncClient
from solders.pubkey import Pubkey

from helios.trading.direct_swap.errors import PoolStateParseError
from helios.trading.executor.rpc_pool import RpcClientPool
from helios.trading.direct_swap.registry import (
    METEORA_DAMM_V2_PROGRAM,
    PUMPSWAP_PROGRAM,
    RAYDIUM_CPMM_PROGRAM,
    RAYDIUM_V4_PROGRAM,
)
from helios.trading.direct_swap.state_fetcher import PoolStateFetcher
from helios.trading.direct_swap import state_fetcher as sf


@dataclass
class _AccountInfo:
    data: Any
    owner: Any


@dataclass
class _AccountInfoResp:
    value: Optional[_AccountInfo]


@dataclass
class _MultipleAccountsResp:
    value: Optional[list[Optional[_AccountInfo]]]


@dataclass
class _AmmState:
    base_vault: str
    quote_vault: str
    base_mint: Optional[str]
    quote_mint: Optional[str]


@dataclass
class _CpmmState:
    base_vault: str
    quote_vault: str
    base_mint: str
    quote_mint: str
    amm_config: Optional[str] = None


@dataclass
class _OtherState:
    base_vault: str
    quote_vault: str
    base_mint: str
    quote_mint: str
    raw_vault_a: str | None = None
    raw_vault_b: str | None = None
    raw_mint_a: str | None = None
    raw_mint_b: str | None = None
    coin_creator: str | None = None
    is_mayhem_mode: bool = False
    is_cashback_coin: bool = False


class _Fees:
    def __init__(self, fee_bps: Optional[int]) -> None:
        self._fee_bps = fee_bps

    def as_bps(self) -> list[Optional[int]]:
        return [self._fee_bps]


def _make_pumpswap_global_config_bytes(
    *,
    recipients: list[Pubkey] | None = None,
    reserved_fee_recipient: Pubkey | None = None,
    reserved_fee_recipients: list[Pubkey] | None = None,
    is_cashback_enabled: bool = False,
) -> bytes:
    """Build a minimal PumpSwap global config buffer for tests."""
    if recipients is None:
        recipients = [Pubkey.new_unique()]
    if reserved_fee_recipients is None:
        reserved_fee_recipients = []
    zero = Pubkey.default()
    raw = bytearray(643)
    offset = 8 + 32 + 8 + 8 + 1
    for idx in range(8):
        recipient = recipients[idx] if idx < len(recipients) else zero
        raw[offset + (idx * 32) : offset + ((idx + 1) * 32)] = bytes(recipient)
    offset += 32 * 8
    offset += 8 + 32 + 32
    raw[offset : offset + 32] = bytes(reserved_fee_recipient or zero)
    offset += 32
    offset += 1
    for idx in range(7):
        recipient = (
            reserved_fee_recipients[idx] if idx < len(reserved_fee_recipients) else zero
        )
        raw[offset + (idx * 32) : offset + ((idx + 1) * 32)] = bytes(recipient)
    offset += 32 * 7
    raw[offset] = 1 if is_cashback_enabled else 0
    return bytes(raw)


def _make_token_account_bytes(
    *,
    mint: Pubkey,
    authority: Pubkey,
    amount: int = 0,
) -> bytes:
    """Build minimal SPL/Token-2022 account bytes for state-fetcher tests."""
    raw = bytearray(165)
    raw[0:32] = bytes(mint)
    raw[32:64] = bytes(authority)
    raw[64:72] = int(amount).to_bytes(8, "little")
    return bytes(raw)


class TestPumpSwapProtocolFeeRecipientSelection:
    @pytest.mark.parametrize(
        (
            "protocol_fee_recipients",
            "reserved_fee_recipient",
            "reserved_fee_recipients",
            "is_mayhem_mode",
            "expected",
        ),
        [
            pytest.param(
                ("standard-1", "standard-2"),
                "reserved-1",
                ("reserved-2",),
                False,
                "standard-1",
                id="non-mayhem-prefers-standard",
            ),
            pytest.param(
                ("standard-1",),
                "reserved-1",
                (),
                True,
                "reserved-1",
                id="mayhem-prefers-single-reserved",
            ),
            pytest.param(
                ("standard-1",),
                "11111111111111111111111111111111",
                ("11111111111111111111111111111111", "reserved-2"),
                True,
                "reserved-2",
                id="mayhem-falls-through-reserved-list",
            ),
            pytest.param(
                ("standard-1",),
                None,
                (),
                True,
                "standard-1",
                id="mayhem-falls-back-to-standard",
            ),
            pytest.param(
                ("11111111111111111111111111111111",),
                None,
                (),
                False,
                None,
                id="no-usable-recipient",
            ),
        ],
    )
    def test_select_pumpswap_protocol_fee_recipient(
        self,
        protocol_fee_recipients: tuple[str, ...],
        reserved_fee_recipient: str | None,
        reserved_fee_recipients: tuple[str, ...],
        is_mayhem_mode: bool,
        expected: str | None,
    ) -> None:
        """Selection logic honors mayhem precedence and ignores zero pubkeys."""
        assert (
            PoolStateFetcher._select_pumpswap_protocol_fee_recipient(
                protocol_fee_recipients=protocol_fee_recipients,
                reserved_fee_recipient=reserved_fee_recipient,
                reserved_fee_recipients=reserved_fee_recipients,
                is_mayhem_mode=is_mayhem_mode,
            )
            == expected
        )


@pytest.fixture(autouse=True)
def _clear_serum_cache() -> None:
    sf._serum_cache.clear()  # type: ignore[attr-defined]


@pytest.fixture
def rpc_client() -> AsyncMock:
    client = AsyncMock(spec=AsyncClient)
    client.get_account_info = AsyncMock()
    client.get_multiple_accounts = AsyncMock()
    return client


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _make_pool_bytes(
    *,
    amm_status: int,
    amm_nonce: int,
    serum_market: Pubkey,
    market_program: Pubkey,
    amm_open_orders: Pubkey,
    amm_target_orders: Pubkey,
    total_len: int = 752,
) -> bytes:
    raw = bytearray(total_len)
    raw[0:8] = amm_status.to_bytes(8, "little")
    raw[8:16] = amm_nonce.to_bytes(8, "little")
    raw[496:528] = bytes(amm_open_orders)
    raw[528:560] = bytes(serum_market)
    raw[560:592] = bytes(market_program)
    raw[592:624] = bytes(amm_target_orders)
    return bytes(raw)


def _make_market_bytes(
    *,
    bids: Pubkey,
    asks: Pubkey,
    event_queue: Pubkey,
    coin_vault: Pubkey,
    pc_vault: Pubkey,
    nonce: int,
    total_len: int = 240,
) -> bytes:
    raw = bytearray(total_len)
    raw[40:72] = bytes(bids)
    raw[72:104] = bytes(asks)
    raw[136:168] = bytes(event_queue)
    raw[168:200] = bytes(coin_vault)
    raw[200:232] = bytes(pc_vault)
    raw[232:240] = nonce.to_bytes(8, "little")
    return bytes(raw)


class TestFetchPoolStateRouting:
    @pytest.mark.asyncio
    async def test_fetch_pool_state_raises_when_pool_account_missing(
        self, rpc_client: AsyncMock
    ) -> None:
        """Missing pool account produces PoolStateParseError."""
        rpc_client.get_account_info.return_value = _AccountInfoResp(value=None)
        fetcher = PoolStateFetcher(rpc_client)

        with pytest.raises(PoolStateParseError, match="Pool account not found"):
            await fetcher.fetch_pool_state(
                pool_address=str(Pubkey.new_unique()),
                program_id=RAYDIUM_CPMM_PROGRAM,
                base_decimals=6,
                quote_decimals=6,
            )

    @pytest.mark.asyncio
    async def test_fetch_pool_state_unknown_program_raises(
        self, rpc_client: AsyncMock
    ) -> None:
        """Unknown program_id is rejected."""
        pool_b64 = _b64(b"pool")
        rpc_client.get_account_info.return_value = _AccountInfoResp(
            value=_AccountInfo(data=(pool_b64, "base64"), owner=Pubkey.new_unique())
        )
        fetcher = PoolStateFetcher(rpc_client)

        with pytest.raises(PoolStateParseError, match="Unknown program ID"):
            await fetcher.fetch_pool_state(
                pool_address=str(Pubkey.new_unique()),
                program_id=str(Pubkey.new_unique()),
                base_decimals=6,
                quote_decimals=6,
            )

    @pytest.mark.asyncio
    async def test_fetch_pool_state_wraps_unexpected_errors(
        self, rpc_client: AsyncMock
    ) -> None:
        """Unexpected RPC errors are wrapped as PoolStateParseError."""
        rpc_client.get_account_info.side_effect = RuntimeError("rpc down")
        fetcher = PoolStateFetcher(rpc_client)

        with pytest.raises(PoolStateParseError, match="Failed to fetch pool state"):
            await fetcher.fetch_pool_state(
                pool_address=str(Pubkey.new_unique()),
                program_id=RAYDIUM_CPMM_PROGRAM,
                base_decimals=6,
                quote_decimals=6,
            )


class TestRaydiumV4ParsingAndCache:
    @pytest.mark.asyncio
    async def test_v4_parses_serum_accounts_and_uses_cache(
        self, monkeypatch: pytest.MonkeyPatch, rpc_client: AsyncMock
    ) -> None:
        """V4 parsing resolves Serum accounts and caches them for subsequent calls."""
        now = 1_700_000_000.0
        monkeypatch.setattr(sf.time, "time", lambda: now)

        serum_market_pk = Pubkey.new_unique()
        open_orders_pk = Pubkey.new_unique()
        target_orders_pk = Pubkey.new_unique()
        market_program_pk = Pubkey.new_unique()
        amm_nonce = 254
        pool_bytes = _make_pool_bytes(
            amm_status=1,
            amm_nonce=amm_nonce,
            serum_market=serum_market_pk,
            market_program=market_program_pk,
            amm_open_orders=open_orders_pk,
            amm_target_orders=target_orders_pk,
        )
        pool_b64 = _b64(pool_bytes)

        bids_pk = Pubkey.new_unique()
        asks_pk = Pubkey.new_unique()
        event_queue_pk = Pubkey.new_unique()
        coin_vault_pk = Pubkey.new_unique()
        pc_vault_pk = Pubkey.new_unique()
        nonce = 7
        market_b64 = _b64(
            _make_market_bytes(
                bids=bids_pk,
                asks=asks_pk,
                event_queue=event_queue_pk,
                coin_vault=coin_vault_pk,
                pc_vault=pc_vault_pk,
                nonce=nonce,
            )
        )

        base_vault = str(Pubkey.new_unique())
        quote_vault = str(Pubkey.new_unique())
        base_owner = Pubkey.new_unique()
        quote_owner = Pubkey.new_unique()

        # Decoder boundary mocks
        monkeypatch.setattr(
            sf,
            "parse_amm_pool_state_b64",
            lambda pool_address, pool_data_b64: _AmmState(
                base_vault=base_vault,
                quote_vault=quote_vault,
                base_mint=None,  # exercise "or ''" fallback
                quote_mint=str(Pubkey.new_unique()),
            ),
        )
        monkeypatch.setattr(
            sf, "parse_v4_fees_from_b64", lambda pool_data_b64: _Fees(30)
        )
        # Called twice per fetch (base + quote reserves); this test fetches twice.
        monkeypatch.setattr(
            sf, "parse_spl_amount", MagicMock(side_effect=[111, 222, 111, 222])
        )

        # RPC responses: pool info and serum market info share the same method.
        serum_market_b58 = sf.b58encode(pool_bytes[528:560])

        def _get_account_info_side_effect(
            pubkey: Pubkey, encoding: str = "base64"
        ) -> _AccountInfoResp:
            if str(pubkey) == str(Pubkey.from_string(serum_market_b58)):
                return _AccountInfoResp(
                    value=_AccountInfo(
                        data=(market_b64, "base64"), owner=Pubkey.new_unique()
                    )
                )
            return _AccountInfoResp(
                value=_AccountInfo(data=(pool_b64, "base64"), owner=Pubkey.new_unique())
            )

        rpc_client.get_account_info.side_effect = _get_account_info_side_effect
        rpc_client.get_multiple_accounts.return_value = _MultipleAccountsResp(
            value=[
                _AccountInfo(data=("vault_a", "base64"), owner=base_owner),
                _AccountInfo(data=("vault_b", "base64"), owner=quote_owner),
            ]
        )

        fetcher = PoolStateFetcher(rpc_client)
        pool_address = str(Pubkey.new_unique())
        state1 = await fetcher.fetch_pool_state(
            pool_address=pool_address,
            program_id=RAYDIUM_V4_PROGRAM,
            base_decimals=6,
            quote_decimals=6,
        )
        assert state1.base_reserve == 111
        assert state1.quote_reserve == 222
        assert state1.fee_bps == 30
        assert state1.base_mint == ""  # from None -> ""
        assert state1.execution_base_vault == base_vault
        assert state1.execution_quote_vault == quote_vault
        assert state1.execution_base_mint == ""
        assert state1.execution_quote_mint == state1.quote_mint
        assert state1.extra["serum_market"] == serum_market_b58
        assert state1.extra["amm_open_orders"] == sf.b58encode(pool_bytes[496:528])
        assert state1.extra["amm_target_orders"] == sf.b58encode(pool_bytes[592:624])
        assert state1.extra["serum_program_id"] == str(market_program_pk)
        assert state1.extra["amm_nonce"] == amm_nonce
        assert state1.extra["raydium_v4_uses_orderbook"] is True

        expected_vault_signer = fetcher._derive_serum_vault_signer(
            serum_market_b58, nonce
        )  # type: ignore[attr-defined]
        assert state1.extra["serum_vault_signer"] == expected_vault_signer
        assert state1.extra[
            "amm_authority"
        ] == fetcher._derive_raydium_v4_amm_authority(  # type: ignore[attr-defined]
            amm_nonce
        )

        # Assert ALL Serum-derived accounts (triage: 20 survivors on offset slices)
        assert state1.extra["serum_bids"] == sf.b58encode(bytes(bids_pk))
        assert state1.extra["serum_asks"] == sf.b58encode(bytes(asks_pk))
        assert state1.extra["serum_event_queue"] == sf.b58encode(bytes(event_queue_pk))
        assert state1.extra["serum_coin_vault"] == sf.b58encode(bytes(coin_vault_pk))
        assert state1.extra["serum_pc_vault"] == sf.b58encode(bytes(pc_vault_pk))

        # Second call should use cache (no second market fetch).
        state2 = await fetcher.fetch_pool_state(
            pool_address=pool_address,
            program_id=RAYDIUM_V4_PROGRAM,
            base_decimals=6,
            quote_decimals=6,
        )
        assert state2.extra["serum_market"] == serum_market_b58

        market_calls = [
            c
            for c in rpc_client.get_account_info.call_args_list
            if str(c.args[0]) == str(Pubkey.from_string(serum_market_b58))
        ]
        assert len(market_calls) == 1

    @pytest.mark.asyncio
    async def test_v4_swap_only_pool_uses_padding_accounts_without_market_fetch(
        self, rpc_client: AsyncMock
    ) -> None:
        """SwapOnly pools should use Raydium's no-orderbook padding account layout."""
        serum_market_pk = Pubkey.new_unique()
        open_orders_pk = Pubkey.new_unique()
        target_orders_pk = Pubkey.new_unique()
        market_program_pk = Pubkey.new_unique()
        amm_nonce = 254
        pool_bytes = _make_pool_bytes(
            amm_status=6,
            amm_nonce=amm_nonce,
            serum_market=serum_market_pk,
            market_program=market_program_pk,
            amm_open_orders=open_orders_pk,
            amm_target_orders=target_orders_pk,
        )
        pool_b64 = _b64(pool_bytes)

        fetcher = PoolStateFetcher(rpc_client)
        extra = await fetcher._resolve_serum_accounts("pool", pool_b64)  # type: ignore[attr-defined]

        expected_authority = fetcher._derive_raydium_v4_amm_authority(amm_nonce)  # type: ignore[attr-defined]
        expected_open_orders = str(open_orders_pk)
        assert extra["amm_authority"] == expected_authority
        assert extra["amm_nonce"] == amm_nonce
        assert extra["serum_program_id"] == expected_authority
        assert extra["serum_market"] == expected_open_orders
        assert extra["serum_bids"] == expected_open_orders
        assert extra["serum_asks"] == expected_open_orders
        assert extra["serum_event_queue"] == expected_open_orders
        assert extra["serum_coin_vault"] == expected_open_orders
        assert extra["serum_pc_vault"] == expected_open_orders
        assert extra["serum_vault_signer"] == expected_authority
        assert extra["amm_open_orders"] == expected_open_orders
        assert extra["amm_target_orders"] == str(target_orders_pk)
        assert extra["raydium_v4_uses_orderbook"] is False
        rpc_client.get_account_info.assert_not_called()

    @pytest.mark.asyncio
    async def test_v4_fee_parser_exception_falls_back_to_default(
        self, monkeypatch: pytest.MonkeyPatch, rpc_client: AsyncMock
    ) -> None:
        """If fee parsing fails, V4 parsing falls back to 25 bps."""
        monkeypatch.setattr(
            sf,
            "parse_amm_pool_state_b64",
            lambda *_: _AmmState(
                base_vault=str(Pubkey.new_unique()),
                quote_vault=str(Pubkey.new_unique()),
                base_mint=str(Pubkey.new_unique()),
                quote_mint=str(Pubkey.new_unique()),
            ),
        )
        monkeypatch.setattr(
            sf,
            "parse_v4_fees_from_b64",
            lambda *_: (_ for _ in ()).throw(RuntimeError("bad")),
        )
        monkeypatch.setattr(sf, "parse_spl_amount", MagicMock(side_effect=[1, 2]))

        pool_bytes = _make_pool_bytes(
            amm_status=1,
            amm_nonce=7,
            serum_market=Pubkey.new_unique(),
            market_program=Pubkey.new_unique(),
            amm_open_orders=Pubkey.new_unique(),
            amm_target_orders=Pubkey.new_unique(),
        )
        pool_b64 = _b64(pool_bytes)
        rpc_client.get_account_info.return_value = _AccountInfoResp(
            value=_AccountInfo(data=(pool_b64, "base64"), owner=Pubkey.new_unique())
        )
        rpc_client.get_multiple_accounts.return_value = _MultipleAccountsResp(
            value=[
                _AccountInfo(data=("vault_a", "base64"), owner=Pubkey.new_unique()),
                _AccountInfo(data=("vault_b", "base64"), owner=Pubkey.new_unique()),
            ]
        )

        # Market fetch path: return missing market to keep test minimal.
        rpc_client.get_account_info.side_effect = [
            _AccountInfoResp(
                value=_AccountInfo(data=(pool_b64, "base64"), owner=Pubkey.new_unique())
            ),
            _AccountInfoResp(value=None),
        ]

        fetcher = PoolStateFetcher(rpc_client)
        state = await fetcher.fetch_pool_state(
            pool_address=str(Pubkey.new_unique()),
            program_id=RAYDIUM_V4_PROGRAM,
            base_decimals=6,
            quote_decimals=6,
        )
        assert state.fee_bps == 25

    @pytest.mark.asyncio
    async def test_resolve_serum_accounts_market_missing_returns_partial_and_does_not_cache(
        self, monkeypatch: pytest.MonkeyPatch, rpc_client: AsyncMock
    ) -> None:
        """If Serum market account is missing, only minimal extra is returned."""
        now = 1_700_000_000.0
        monkeypatch.setattr(sf.time, "time", lambda: now)

        serum_market_pk = Pubkey.new_unique()
        open_orders_pk = Pubkey.new_unique()
        target_orders_pk = Pubkey.new_unique()
        market_program_pk = Pubkey.new_unique()
        pool_bytes = _make_pool_bytes(
            amm_status=1,
            amm_nonce=7,
            serum_market=serum_market_pk,
            market_program=market_program_pk,
            amm_open_orders=open_orders_pk,
            amm_target_orders=target_orders_pk,
        )
        pool_b64 = _b64(pool_bytes)

        # get_account_info: missing market
        rpc_client.get_account_info.return_value = _AccountInfoResp(value=None)

        fetcher = PoolStateFetcher(rpc_client)
        extra = await fetcher._resolve_serum_accounts("pool", pool_b64)  # type: ignore[attr-defined]

        assert "serum_market" in extra
        assert "amm_open_orders" in extra
        assert "amm_target_orders" in extra
        assert "serum_bids" not in extra
        assert sf._serum_cache == {}  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_resolve_serum_accounts_market_missing_logger_failure_still_returns_partial_and_does_not_cache(
        self, monkeypatch: pytest.MonkeyPatch, rpc_client: AsyncMock
    ) -> None:
        """Logger failures must not override the missing-market partial fallback."""
        now = 1_700_000_000.0
        monkeypatch.setattr(sf.time, "time", lambda: now)

        serum_market_pk = Pubkey.new_unique()
        open_orders_pk = Pubkey.new_unique()
        target_orders_pk = Pubkey.new_unique()
        market_program_pk = Pubkey.new_unique()
        pool_bytes = _make_pool_bytes(
            amm_status=1,
            amm_nonce=7,
            serum_market=serum_market_pk,
            market_program=market_program_pk,
            amm_open_orders=open_orders_pk,
            amm_target_orders=target_orders_pk,
        )
        pool_b64 = _b64(pool_bytes)

        rpc_client.get_account_info.return_value = _AccountInfoResp(value=None)

        fetcher = PoolStateFetcher(rpc_client)
        fetcher.logger = MagicMock()
        fetcher.logger.warning.side_effect = RuntimeError("logger broken")

        extra = await fetcher._resolve_serum_accounts("pool", pool_b64)  # type: ignore[attr-defined]

        assert "serum_market" in extra
        assert "amm_open_orders" in extra
        assert "amm_target_orders" in extra
        assert "serum_bids" not in extra
        assert sf._serum_cache == {}  # type: ignore[attr-defined]


class TestOtherProgramsParsing:
    @pytest.mark.asyncio
    async def test_cpmm_parses_vaults_and_includes_amm_config_when_present(
        self, monkeypatch: pytest.MonkeyPatch, rpc_client: AsyncMock
    ) -> None:
        """CPMM returns PoolState with reserves and optional amm_config in extra."""
        base_vault = str(Pubkey.new_unique())
        quote_vault = str(Pubkey.new_unique())
        base_mint = str(Pubkey.new_unique())
        quote_mint = str(Pubkey.new_unique())
        monkeypatch.setattr(
            sf,
            "parse_raydium_cpmm_pool_state_b64",
            lambda *_: _CpmmState(
                base_vault=base_vault,
                quote_vault=quote_vault,
                base_mint=base_mint,
                quote_mint=quote_mint,
                amm_config=str(Pubkey.new_unique()),
            ),
        )
        monkeypatch.setattr(sf, "parse_spl_amount", MagicMock(side_effect=[10, 20]))

        pool_b64 = _b64(b"pool")
        rpc_client.get_account_info.return_value = _AccountInfoResp(
            value=_AccountInfo(data=(pool_b64, "base64"), owner=Pubkey.new_unique())
        )
        rpc_client.get_multiple_accounts.return_value = _MultipleAccountsResp(
            value=[
                _AccountInfo(data=("va", "base64"), owner=Pubkey.new_unique()),
                _AccountInfo(data=("vb", "base64"), owner=Pubkey.new_unique()),
            ]
        )

        fetcher = PoolStateFetcher(rpc_client)
        state = await fetcher.fetch_pool_state(
            pool_address=str(Pubkey.new_unique()),
            program_id=RAYDIUM_CPMM_PROGRAM,
            base_decimals=6,
            quote_decimals=6,
        )
        assert state.base_reserve == 10
        assert state.quote_reserve == 20
        assert state.execution_base_vault == base_vault
        assert state.execution_quote_vault == quote_vault
        assert state.execution_base_mint == base_mint
        assert state.execution_quote_mint == quote_mint
        assert "amm_config" in state.extra

    @pytest.mark.asyncio
    async def test_cpmm_uses_rpc_pool_failover_for_pool_and_vault_reads(
        self, monkeypatch: pytest.MonkeyPatch, rpc_client: AsyncMock
    ) -> None:
        """Pool-backed fetchers should route both pool and vault reads through the shared helper."""
        monkeypatch.setattr(
            sf,
            "parse_raydium_cpmm_pool_state_b64",
            lambda *_: _CpmmState(
                base_vault=str(Pubkey.new_unique()),
                quote_vault=str(Pubkey.new_unique()),
                base_mint=str(Pubkey.new_unique()),
                quote_mint=str(Pubkey.new_unique()),
            ),
        )
        monkeypatch.setattr(sf, "parse_spl_amount", MagicMock(side_effect=[10, 20]))

        pool_b64 = _b64(b"pool")
        rpc_client.get_account_info.return_value = _AccountInfoResp(
            value=_AccountInfo(data=(pool_b64, "base64"), owner=Pubkey.new_unique())
        )
        rpc_client.get_multiple_accounts.return_value = _MultipleAccountsResp(
            value=[
                _AccountInfo(data=("va", "base64"), owner=Pubkey.new_unique()),
                _AccountInfo(data=("vb", "base64"), owner=Pubkey.new_unique()),
            ]
        )
        empty_pool_client = AsyncMock(spec=AsyncClient)
        empty_pool_client.get_account_info.return_value = _AccountInfoResp(value=None)
        empty_pool_client.get_multiple_accounts.return_value = _MultipleAccountsResp(
            value=[None, None]
        )

        async def _read_with_failover(reader, *, operation_name):
            if "pool state fetch" in operation_name:
                try:
                    await reader(empty_pool_client)
                except Exception:
                    return await reader(rpc_client)
                raise AssertionError("expected empty pool response to trigger fallback")
            if "vault reserve fetch" in operation_name:
                try:
                    await reader(empty_pool_client)
                except Exception:
                    return await reader(rpc_client)
                raise AssertionError(
                    "expected empty vault response to trigger fallback"
                )
            raise AssertionError(f"unexpected operation: {operation_name}")

        rpc_pool = create_autospec(RpcClientPool, instance=True)
        rpc_pool.read_with_failover = AsyncMock(side_effect=_read_with_failover)

        fetcher = PoolStateFetcher(rpc_pool)
        state = await fetcher.fetch_pool_state(
            pool_address=str(Pubkey.new_unique()),
            program_id=RAYDIUM_CPMM_PROGRAM,
            base_decimals=6,
            quote_decimals=6,
        )

        assert state.base_reserve == 10
        assert state.quote_reserve == 20
        assert rpc_pool.read_with_failover.await_count == 2

    @pytest.mark.asyncio
    async def test_meteora_parses_vaults(
        self, monkeypatch: pytest.MonkeyPatch, rpc_client: AsyncMock
    ) -> None:
        """Meteora parsing returns PoolState with fee default and reserves."""
        monkeypatch.setattr(
            sf,
            "parse_meteora_pool_state_b64",
            lambda *_: _OtherState(
                base_vault=str(Pubkey.new_unique()),
                quote_vault=str(Pubkey.new_unique()),
                base_mint=str(Pubkey.new_unique()),
                quote_mint=str(Pubkey.new_unique()),
            ),
        )
        monkeypatch.setattr(sf, "parse_spl_amount", MagicMock(side_effect=[1, 2]))

        pool_b64 = _b64(b"pool")
        rpc_client.get_account_info.return_value = _AccountInfoResp(
            value=_AccountInfo(data=(pool_b64, "base64"), owner=Pubkey.new_unique())
        )
        rpc_client.get_multiple_accounts.return_value = _MultipleAccountsResp(
            value=[
                _AccountInfo(data=("va", "base64"), owner=Pubkey.new_unique()),
                _AccountInfo(data=("vb", "base64"), owner=Pubkey.new_unique()),
            ]
        )

        fetcher = PoolStateFetcher(rpc_client)
        state = await fetcher.fetch_pool_state(
            pool_address=str(Pubkey.new_unique()),
            program_id=METEORA_DAMM_V2_PROGRAM,
            base_decimals=6,
            quote_decimals=6,
        )
        assert state.fee_bps == 100
        assert state.base_reserve == 1
        assert state.quote_reserve == 2

    @pytest.mark.asyncio
    async def test_pumpswap_parses_vaults(
        self, monkeypatch: pytest.MonkeyPatch, rpc_client: AsyncMock
    ) -> None:
        """Pumpswap parsing keeps semantic and raw execution orientation separate."""
        pool_address = str(Pubkey.new_unique())
        coin_creator = str(Pubkey.new_unique())
        fee_recipient = Pubkey.new_unique()
        token_mint = Pubkey.new_unique()
        semantic_token_vault = str(Pubkey.new_unique())
        raw_wsol_vault = str(Pubkey.new_unique())
        wsol_mint = "So11111111111111111111111111111111111111112"
        semantic_owner = Pubkey.new_unique()
        raw_owner = Pubkey.new_unique()
        monkeypatch.setattr(
            sf,
            "parse_pumpswap_pool_state_b64",
            lambda *_: _OtherState(
                base_vault=semantic_token_vault,
                quote_vault=raw_wsol_vault,
                base_mint=str(token_mint),
                quote_mint=wsol_mint,
                raw_vault_a=raw_wsol_vault,
                raw_vault_b=semantic_token_vault,
                raw_mint_a=wsol_mint,
                raw_mint_b=str(token_mint),
                coin_creator=coin_creator,
                is_mayhem_mode=False,
                is_cashback_coin=False,
            ),
        )
        monkeypatch.setattr(sf, "parse_spl_amount", MagicMock(side_effect=[3, 4]))

        pool_b64 = _b64(b"pool")
        rpc_client.get_account_info.return_value = _AccountInfoResp(
            value=_AccountInfo(data=(pool_b64, "base64"), owner=Pubkey.new_unique())
        )
        rpc_client.get_multiple_accounts.return_value = _MultipleAccountsResp(
            value=[
                _AccountInfo(
                    data=(
                        _b64(
                            _make_token_account_bytes(
                                mint=token_mint,
                                authority=Pubkey.from_string(pool_address),
                                amount=3,
                            )
                        ),
                        "base64",
                    ),
                    owner=semantic_owner,
                ),
                _AccountInfo(
                    data=(
                        _b64(
                            _make_token_account_bytes(
                                mint=Pubkey.from_string(wsol_mint),
                                authority=Pubkey.from_string(pool_address),
                                amount=4,
                            )
                        ),
                        "base64",
                    ),
                    owner=raw_owner,
                ),
                _AccountInfo(
                    data=(
                        _b64(
                            _make_pumpswap_global_config_bytes(
                                recipients=[fee_recipient],
                                is_cashback_enabled=True,
                            )
                        ),
                        "base64",
                    ),
                    owner=Pubkey.new_unique(),
                ),
            ]
        )

        fetcher = PoolStateFetcher(rpc_client)
        state = await fetcher.fetch_pool_state(
            pool_address=pool_address,
            program_id=PUMPSWAP_PROGRAM,
            base_decimals=6,
            quote_decimals=6,
        )
        assert state.fee_bps == 100
        assert state.base_reserve == 3
        assert state.quote_reserve == 4
        assert state.base_vault == semantic_token_vault
        assert state.quote_vault == raw_wsol_vault
        assert state.base_mint == str(token_mint)
        assert state.quote_mint == wsol_mint
        assert state.execution_base_vault == raw_wsol_vault
        assert state.execution_quote_vault == semantic_token_vault
        assert state.execution_base_mint == wsol_mint
        assert state.execution_quote_mint == str(token_mint)
        assert state.base_token_program == str(semantic_owner)
        assert state.quote_token_program == str(raw_owner)
        assert state.execution_base_token_program == str(raw_owner)
        assert state.execution_quote_token_program == str(semantic_owner)
        assert state.extra["coin_creator"] == coin_creator
        assert state.extra["protocol_fee_recipient"] == str(fee_recipient)
        assert state.extra["is_cashback_coin"] is False
        assert state.extra["is_cashback_enabled"] is True

    @pytest.mark.asyncio
    async def test_pumpswap_accepts_raw_bytes_account_payloads(
        self, monkeypatch: pytest.MonkeyPatch, rpc_client: AsyncMock
    ) -> None:
        """Bytes-like RPC payloads should normalize to base64 before parsing."""
        pool_address = str(Pubkey.new_unique())
        reserved_fee_recipient = Pubkey.new_unique()
        base_mint = Pubkey.new_unique()
        quote_mint = Pubkey.new_unique()
        monkeypatch.setattr(
            sf,
            "parse_pumpswap_pool_state_b64",
            lambda *_: _OtherState(
                base_vault=str(Pubkey.new_unique()),
                quote_vault=str(Pubkey.new_unique()),
                base_mint=str(base_mint),
                quote_mint=str(quote_mint),
                coin_creator=str(Pubkey.new_unique()),
                is_mayhem_mode=True,
            ),
        )
        monkeypatch.setattr(sf, "parse_spl_amount", MagicMock(side_effect=[3, 4]))

        rpc_client.get_account_info.return_value = _AccountInfoResp(
            value=_AccountInfo(data=b"pool-bytes", owner=Pubkey.new_unique())
        )
        rpc_client.get_multiple_accounts.return_value = _MultipleAccountsResp(
            value=[
                _AccountInfo(
                    data=_make_token_account_bytes(
                        mint=base_mint,
                        authority=Pubkey.from_string(pool_address),
                        amount=3,
                    ),
                    owner=Pubkey.new_unique(),
                ),
                _AccountInfo(
                    data=_make_token_account_bytes(
                        mint=quote_mint,
                        authority=Pubkey.from_string(pool_address),
                        amount=4,
                    ),
                    owner=Pubkey.new_unique(),
                ),
                _AccountInfo(
                    data=_make_pumpswap_global_config_bytes(
                        reserved_fee_recipient=reserved_fee_recipient
                    ),
                    owner=Pubkey.new_unique(),
                ),
            ]
        )

        fetcher = PoolStateFetcher(rpc_client)
        state = await fetcher.fetch_pool_state(
            pool_address=pool_address,
            program_id=PUMPSWAP_PROGRAM,
            base_decimals=6,
            quote_decimals=6,
        )

        assert state.fee_bps == 100
        assert state.base_reserve == 3
        assert state.quote_reserve == 4
        assert state.extra["protocol_fee_recipient"] == str(reserved_fee_recipient)


class TestVaultGuardEdgeCases:
    """Vault-response guard checks across CPMM, Meteora, and Pumpswap parsing paths."""

    @pytest.mark.asyncio
    async def test_cpmm_short_vault_response_raises(
        self, monkeypatch: pytest.MonkeyPatch, rpc_client: AsyncMock
    ) -> None:
        """get_multiple_accounts returning fewer than 2 vaults raises PoolStateParseError."""
        monkeypatch.setattr(
            sf,
            "parse_raydium_cpmm_pool_state_b64",
            lambda *_: _CpmmState(
                base_vault=str(Pubkey.new_unique()),
                quote_vault=str(Pubkey.new_unique()),
                base_mint=str(Pubkey.new_unique()),
                quote_mint=str(Pubkey.new_unique()),
            ),
        )
        pool_b64 = _b64(b"pool")
        rpc_client.get_account_info.return_value = _AccountInfoResp(
            value=_AccountInfo(data=(pool_b64, "base64"), owner=Pubkey.new_unique())
        )
        rpc_client.get_multiple_accounts.return_value = _MultipleAccountsResp(
            value=[_AccountInfo(data=("va", "base64"), owner=Pubkey.new_unique())]
        )

        fetcher = PoolStateFetcher(rpc_client)
        with pytest.raises(PoolStateParseError, match="Failed to fetch vault accounts"):
            await fetcher.fetch_pool_state(
                pool_address=str(Pubkey.new_unique()),
                program_id=RAYDIUM_CPMM_PROGRAM,
                base_decimals=6,
                quote_decimals=6,
            )

    @pytest.mark.asyncio
    async def test_cpmm_null_vault_response_raises(
        self, monkeypatch: pytest.MonkeyPatch, rpc_client: AsyncMock
    ) -> None:
        """get_multiple_accounts returning None value raises PoolStateParseError."""
        monkeypatch.setattr(
            sf,
            "parse_raydium_cpmm_pool_state_b64",
            lambda *_: _CpmmState(
                base_vault=str(Pubkey.new_unique()),
                quote_vault=str(Pubkey.new_unique()),
                base_mint=str(Pubkey.new_unique()),
                quote_mint=str(Pubkey.new_unique()),
            ),
        )
        pool_b64 = _b64(b"pool")
        rpc_client.get_account_info.return_value = _AccountInfoResp(
            value=_AccountInfo(data=(pool_b64, "base64"), owner=Pubkey.new_unique())
        )
        rpc_client.get_multiple_accounts.return_value = _MultipleAccountsResp(
            value=None
        )

        fetcher = PoolStateFetcher(rpc_client)
        with pytest.raises(PoolStateParseError, match="Failed to fetch vault accounts"):
            await fetcher.fetch_pool_state(
                pool_address=str(Pubkey.new_unique()),
                program_id=RAYDIUM_CPMM_PROGRAM,
                base_decimals=6,
                quote_decimals=6,
            )

    @pytest.mark.asyncio
    async def test_meteora_none_base_vault_raises(
        self, monkeypatch: pytest.MonkeyPatch, rpc_client: AsyncMock
    ) -> None:
        """Meteora parsing raises when base vault account is missing from response."""
        monkeypatch.setattr(
            sf,
            "parse_meteora_pool_state_b64",
            lambda *_: _OtherState(
                base_vault=str(Pubkey.new_unique()),
                quote_vault=str(Pubkey.new_unique()),
                base_mint=str(Pubkey.new_unique()),
                quote_mint=str(Pubkey.new_unique()),
            ),
        )
        pool_b64 = _b64(b"pool")
        rpc_client.get_account_info.return_value = _AccountInfoResp(
            value=_AccountInfo(data=(pool_b64, "base64"), owner=Pubkey.new_unique())
        )
        rpc_client.get_multiple_accounts.return_value = _MultipleAccountsResp(
            value=[
                None,
                _AccountInfo(data=("vb", "base64"), owner=Pubkey.new_unique()),
            ]
        )

        fetcher = PoolStateFetcher(rpc_client)
        with pytest.raises(PoolStateParseError, match="Vault accounts not found"):
            await fetcher.fetch_pool_state(
                pool_address=str(Pubkey.new_unique()),
                program_id=METEORA_DAMM_V2_PROGRAM,
                base_decimals=6,
                quote_decimals=6,
            )

    @pytest.mark.asyncio
    async def test_pumpswap_none_quote_vault_raises(
        self, monkeypatch: pytest.MonkeyPatch, rpc_client: AsyncMock
    ) -> None:
        """Pumpswap parsing raises when quote vault account is missing from response."""
        monkeypatch.setattr(
            sf,
            "parse_pumpswap_pool_state_b64",
            lambda *_: _OtherState(
                base_vault=str(Pubkey.new_unique()),
                quote_vault=str(Pubkey.new_unique()),
                base_mint=str(Pubkey.new_unique()),
                quote_mint=str(Pubkey.new_unique()),
            ),
        )
        pool_b64 = _b64(b"pool")
        rpc_client.get_account_info.return_value = _AccountInfoResp(
            value=_AccountInfo(data=(pool_b64, "base64"), owner=Pubkey.new_unique())
        )
        rpc_client.get_multiple_accounts.return_value = _MultipleAccountsResp(
            value=[
                _AccountInfo(data=("va", "base64"), owner=Pubkey.new_unique()),
                None,
                _AccountInfo(data=("cfg", "base64"), owner=Pubkey.new_unique()),
            ]
        )

        fetcher = PoolStateFetcher(rpc_client)
        with pytest.raises(
            PoolStateParseError, match="PumpSwap vault/config accounts not found"
        ):
            await fetcher.fetch_pool_state(
                pool_address=str(Pubkey.new_unique()),
                program_id=PUMPSWAP_PROGRAM,
                base_decimals=6,
                quote_decimals=6,
            )

    @pytest.mark.asyncio
    async def test_pumpswap_missing_global_config_raises(
        self, monkeypatch: pytest.MonkeyPatch, rpc_client: AsyncMock
    ) -> None:
        """Pumpswap parsing fails closed when the global config is unavailable."""
        monkeypatch.setattr(
            sf,
            "parse_pumpswap_pool_state_b64",
            lambda *_: _OtherState(
                base_vault=str(Pubkey.new_unique()),
                quote_vault=str(Pubkey.new_unique()),
                base_mint=str(Pubkey.new_unique()),
                quote_mint=str(Pubkey.new_unique()),
            ),
        )
        pool_b64 = _b64(b"pool")
        rpc_client.get_account_info.return_value = _AccountInfoResp(
            value=_AccountInfo(data=(pool_b64, "base64"), owner=Pubkey.new_unique())
        )
        rpc_client.get_multiple_accounts.return_value = _MultipleAccountsResp(
            value=[
                _AccountInfo(data=("va", "base64"), owner=Pubkey.new_unique()),
                _AccountInfo(data=("vb", "base64"), owner=Pubkey.new_unique()),
                None,
            ]
        )

        fetcher = PoolStateFetcher(rpc_client)
        with pytest.raises(
            PoolStateParseError, match="PumpSwap vault/config accounts not found"
        ):
            await fetcher.fetch_pool_state(
                pool_address=str(Pubkey.new_unique()),
                program_id=PUMPSWAP_PROGRAM,
                base_decimals=6,
                quote_decimals=6,
            )

    @pytest.mark.asyncio
    async def test_pumpswap_missing_usable_fee_recipient_raises(
        self, monkeypatch: pytest.MonkeyPatch, rpc_client: AsyncMock
    ) -> None:
        """Pumpswap parsing fails closed when global config has only zero fee recipients."""
        pool_address = str(Pubkey.new_unique())
        base_mint = Pubkey.new_unique()
        quote_mint = Pubkey.new_unique()
        monkeypatch.setattr(
            sf,
            "parse_pumpswap_pool_state_b64",
            lambda *_: _OtherState(
                base_vault=str(Pubkey.new_unique()),
                quote_vault=str(Pubkey.new_unique()),
                base_mint=str(base_mint),
                quote_mint=str(quote_mint),
                is_mayhem_mode=False,
                coin_creator=str(Pubkey.new_unique()),
            ),
        )
        pool_b64 = _b64(b"pool")
        rpc_client.get_account_info.return_value = _AccountInfoResp(
            value=_AccountInfo(data=(pool_b64, "base64"), owner=Pubkey.new_unique())
        )
        rpc_client.get_multiple_accounts.return_value = _MultipleAccountsResp(
            value=[
                _AccountInfo(
                    data=(
                        _b64(
                            _make_token_account_bytes(
                                mint=base_mint,
                                authority=Pubkey.from_string(pool_address),
                            )
                        ),
                        "base64",
                    ),
                    owner=Pubkey.new_unique(),
                ),
                _AccountInfo(
                    data=(
                        _b64(
                            _make_token_account_bytes(
                                mint=quote_mint,
                                authority=Pubkey.from_string(pool_address),
                            )
                        ),
                        "base64",
                    ),
                    owner=Pubkey.new_unique(),
                ),
                _AccountInfo(
                    data=(
                        _b64(_make_pumpswap_global_config_bytes(recipients=[])),
                        "base64",
                    ),
                    owner=Pubkey.new_unique(),
                ),
            ]
        )

        fetcher = PoolStateFetcher(rpc_client)
        with pytest.raises(
            PoolStateParseError,
            match="PumpSwap global config had no usable fee recipient",
        ):
            await fetcher.fetch_pool_state(
                pool_address=pool_address,
                program_id=PUMPSWAP_PROGRAM,
                base_decimals=6,
                quote_decimals=6,
            )

    @pytest.mark.asyncio
    async def test_pumpswap_vault_mint_mismatch_raises(
        self, monkeypatch: pytest.MonkeyPatch, rpc_client: AsyncMock
    ) -> None:
        """Execution-facing PumpSwap fetches fail closed on vault mint drift."""
        pool_address = str(Pubkey.new_unique())
        expected_base_mint = Pubkey.new_unique()
        actual_base_mint = Pubkey.new_unique()
        quote_mint = Pubkey.new_unique()
        monkeypatch.setattr(
            sf,
            "parse_pumpswap_pool_state_b64",
            lambda *_: _OtherState(
                base_vault=str(Pubkey.new_unique()),
                quote_vault=str(Pubkey.new_unique()),
                base_mint=str(expected_base_mint),
                quote_mint=str(quote_mint),
                coin_creator=str(Pubkey.new_unique()),
            ),
        )
        monkeypatch.setattr(sf, "parse_spl_amount", MagicMock(side_effect=[3, 4]))
        pool_b64 = _b64(b"pool")
        rpc_client.get_account_info.return_value = _AccountInfoResp(
            value=_AccountInfo(data=(pool_b64, "base64"), owner=Pubkey.new_unique())
        )
        rpc_client.get_multiple_accounts.return_value = _MultipleAccountsResp(
            value=[
                _AccountInfo(
                    data=(
                        _b64(
                            _make_token_account_bytes(
                                mint=actual_base_mint,
                                authority=Pubkey.from_string(pool_address),
                                amount=3,
                            )
                        ),
                        "base64",
                    ),
                    owner=Pubkey.new_unique(),
                ),
                _AccountInfo(
                    data=(
                        _b64(
                            _make_token_account_bytes(
                                mint=quote_mint,
                                authority=Pubkey.from_string(pool_address),
                                amount=4,
                            )
                        ),
                        "base64",
                    ),
                    owner=Pubkey.new_unique(),
                ),
                _AccountInfo(
                    data=(_b64(_make_pumpswap_global_config_bytes()), "base64"),
                    owner=Pubkey.new_unique(),
                ),
            ]
        )

        fetcher = PoolStateFetcher(rpc_client)
        with pytest.raises(PoolStateParseError, match="base vault mint mismatch"):
            await fetcher.fetch_pool_state(
                pool_address=pool_address,
                program_id=PUMPSWAP_PROGRAM,
                base_decimals=6,
                quote_decimals=6,
            )

    @pytest.mark.asyncio
    async def test_pumpswap_vault_authority_mismatch_raises(
        self, monkeypatch: pytest.MonkeyPatch, rpc_client: AsyncMock
    ) -> None:
        """Execution-facing PumpSwap fetches fail closed on vault authority drift."""
        pool_address = str(Pubkey.new_unique())
        wrong_authority = Pubkey.new_unique()
        base_mint = Pubkey.new_unique()
        quote_mint = Pubkey.new_unique()
        monkeypatch.setattr(
            sf,
            "parse_pumpswap_pool_state_b64",
            lambda *_: _OtherState(
                base_vault=str(Pubkey.new_unique()),
                quote_vault=str(Pubkey.new_unique()),
                base_mint=str(base_mint),
                quote_mint=str(quote_mint),
                coin_creator=str(Pubkey.new_unique()),
            ),
        )
        monkeypatch.setattr(sf, "parse_spl_amount", MagicMock(side_effect=[3, 4]))
        pool_b64 = _b64(b"pool")
        rpc_client.get_account_info.return_value = _AccountInfoResp(
            value=_AccountInfo(data=(pool_b64, "base64"), owner=Pubkey.new_unique())
        )
        rpc_client.get_multiple_accounts.return_value = _MultipleAccountsResp(
            value=[
                _AccountInfo(
                    data=(
                        _b64(
                            _make_token_account_bytes(
                                mint=base_mint,
                                authority=wrong_authority,
                                amount=3,
                            )
                        ),
                        "base64",
                    ),
                    owner=Pubkey.new_unique(),
                ),
                _AccountInfo(
                    data=(
                        _b64(
                            _make_token_account_bytes(
                                mint=quote_mint,
                                authority=Pubkey.from_string(pool_address),
                                amount=4,
                            )
                        ),
                        "base64",
                    ),
                    owner=Pubkey.new_unique(),
                ),
                _AccountInfo(
                    data=(_b64(_make_pumpswap_global_config_bytes()), "base64"),
                    owner=Pubkey.new_unique(),
                ),
            ]
        )

        fetcher = PoolStateFetcher(rpc_client)
        with pytest.raises(PoolStateParseError, match="base vault authority mismatch"):
            await fetcher.fetch_pool_state(
                pool_address=pool_address,
                program_id=PUMPSWAP_PROGRAM,
                base_decimals=6,
                quote_decimals=6,
            )
