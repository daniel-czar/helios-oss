# helios/trading/direct_swap/state_fetcher.py
"""Pool state fetcher for direct swaps.

Fetches pool account data from RPC and parses into PoolState.
Includes Serum account caching for Raydium V4 (24h TTL).
"""

from __future__ import annotations

import base64
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

from solana.rpc.async_api import AsyncClient

from helios.trading.direct_swap.protocol import PoolState
from helios.trading.direct_swap.errors import PoolStateParseError
from helios.trading.executor.rpc_pool import RpcClientPool
from helios.trading.direct_swap.registry import (
    RAYDIUM_V4_PROGRAM,
    RAYDIUM_CPMM_PROGRAM,
    METEORA_DAMM_V2_PROGRAM,
    PUMPSWAP_PROGRAM,
    get_default_fee_bps,
)
from helios.decoders.raydium_amm import parse_amm_pool_state_b64, parse_v4_fees_from_b64
from helios.decoders.raydium_layouts import RAYDIUM_AMM_V4_LAYOUT
from helios.decoders.raydium_cpmm import parse_raydium_cpmm_pool_state_b64
from helios.decoders.meteora_damm import parse_meteora_pool_state_b64
from helios.decoders.pumpswap_amm import (
    parse_pumpswap_global_config_b64,
    parse_pumpswap_pool_state_b64,
)
from helios.decoders.common import b58encode, parse_spl_amount

logger = logging.getLogger(__name__)
_T = TypeVar("_T")


class _RetryableEmptyRpcResponseError(RuntimeError):
    """Raised when one endpoint returns an empty response worth failing over."""


def _response_value(response: object) -> object | None:
    """Return the RPC `value` field across object and mapping response shapes."""
    value = getattr(response, "value", None)
    if value is None and isinstance(response, dict):
        value = response.get("value")
    return value


if TYPE_CHECKING:
    from solders.pubkey import Pubkey


# Serum account cache (V4 only) - 24h TTL, cleared on process restart
@dataclass
class SerumCacheEntry:
    """Cached Serum market account data for V4 pools."""

    market: str
    bids: str
    asks: str
    event_queue: str
    coin_vault: str
    pc_vault: str
    vault_signer: str
    amm_open_orders: str
    amm_target_orders: str
    fetched_at: float


_serum_cache: dict[str, SerumCacheEntry] = {}
SERUM_CACHE_TTL_SECONDS = 86400  # 24 hours
RAYDIUM_V4_NO_ORDERBOOK_STATUSES = frozenset({4, 6, 7})


class PoolStateFetcher:
    """Fetches and parses pool state from RPC.

    Supports all four target AMMs:
    - Raydium V4 (with Serum account resolution and caching)
    - Raydium CPMM
    - Meteora DAMM v2
    - Pumpswap
    """

    def __init__(self, rpc_client: AsyncClient | "RpcClientPool"):
        self._rpc_source = rpc_client
        self.logger = logging.getLogger(self.__class__.__name__)

    def _log_best_effort(
        self,
        log_method: Callable[..., object],
        message: str,
        *args: object,
        **kwargs: object,
    ) -> None:
        """Emit a log message without letting logger failures alter behavior."""
        try:
            log_method(message, *args, **kwargs)
        except Exception:
            pass

    async def _rpc_read(
        self,
        reader: Callable[[AsyncClient], Awaitable[_T]],
        *,
        operation_name: str,
    ) -> _T:
        """Execute an RPC read directly or via pool failover."""
        if isinstance(self._rpc_source, RpcClientPool):
            return await self._rpc_source.read_with_failover(
                reader,
                operation_name=operation_name,
            )
        return await reader(self._rpc_source)

    async def _get_account_info(
        self,
        pubkey: "Pubkey",
        *,
        encoding: str | None = None,
        operation_name: str,
        retry_on_empty_value: bool = False,
    ) -> Any:
        """Fetch a single account through the configured RPC source."""

        async def _reader(client: AsyncClient) -> Any:
            if encoding is None:
                response = await client.get_account_info(pubkey)
            else:
                response = await client.get_account_info(pubkey, encoding=encoding)
            if (
                retry_on_empty_value
                and isinstance(self._rpc_source, RpcClientPool)
                and _response_value(response) is None
            ):
                raise _RetryableEmptyRpcResponseError(
                    f"{operation_name} returned no value"
                )
            return response

        return await self._rpc_read(_reader, operation_name=operation_name)

    async def _get_multiple_accounts(
        self,
        pubkeys: Sequence["Pubkey"],
        *,
        encoding: str | None = None,
        operation_name: str,
        minimum_items: int | None = None,
        require_all_present: bool = False,
    ) -> Any:
        """Fetch multiple accounts through the configured RPC source."""

        async def _reader(client: AsyncClient) -> Any:
            if encoding is None:
                response = await client.get_multiple_accounts(list(pubkeys))
            else:
                response = await client.get_multiple_accounts(
                    list(pubkeys), encoding=encoding
                )
            if isinstance(self._rpc_source, RpcClientPool):
                raw_values = _response_value(response)
                if raw_values is None or not isinstance(raw_values, list | tuple):
                    raise _RetryableEmptyRpcResponseError(
                        f"{operation_name} returned no account list"
                    )
                values: Sequence[object] = raw_values
                if minimum_items is not None and len(values) < minimum_items:
                    raise _RetryableEmptyRpcResponseError(
                        f"{operation_name} returned too few accounts"
                    )
                if require_all_present and any(
                    value is None for value in values[: minimum_items or len(values)]
                ):
                    raise _RetryableEmptyRpcResponseError(
                        f"{operation_name} returned missing accounts"
                    )
            return response

        return await self._rpc_read(_reader, operation_name=operation_name)

    @staticmethod
    def _extract_account_data_b64(data: object) -> str:
        """Normalize RPC account-data payloads to a base64 string."""
        raw_payload = data
        if isinstance(data, tuple | list):
            if not data:
                raise PoolStateParseError("Account data payload was empty")
            raw_payload = data[0]
        if isinstance(raw_payload, str):
            return raw_payload
        if isinstance(raw_payload, bytes | bytearray | memoryview):
            return base64.b64encode(bytes(raw_payload)).decode("ascii")
        raise PoolStateParseError(
            "Unsupported account data payload type: " f"{type(raw_payload).__name__}"
        )

    @staticmethod
    def _select_pumpswap_protocol_fee_recipient(
        *,
        protocol_fee_recipients: tuple[str, ...],
        reserved_fee_recipient: str | None,
        reserved_fee_recipients: tuple[str, ...],
        is_mayhem_mode: bool,
    ) -> str | None:
        """Choose one valid PumpSwap protocol fee recipient from global config."""
        zero_pubkey = "11111111111111111111111111111111"
        if is_mayhem_mode:
            mayhem_candidates = [
                candidate
                for candidate in (reserved_fee_recipient, *reserved_fee_recipients)
                if candidate and candidate != zero_pubkey
            ]
            if mayhem_candidates:
                return mayhem_candidates[0]
        standard_candidates = [
            candidate
            for candidate in protocol_fee_recipients
            if candidate and candidate != zero_pubkey
        ]
        return standard_candidates[0] if standard_candidates else None

    @staticmethod
    def _parse_token_account_mint_and_authority(
        account_data_b64: str,
    ) -> tuple[str, str]:
        """Return the mint and token-account authority from SPL account bytes."""
        raw = base64.b64decode(account_data_b64)
        if len(raw) < 64:
            raise PoolStateParseError(
                "Token account payload too short to read mint/authority "
                f"(len={len(raw)} need>=64)"
            )
        buf = memoryview(raw)
        return (
            b58encode(bytes(buf[0:32])),
            b58encode(bytes(buf[32:64])),
        )

    def _validate_pumpswap_vault_account(
        self,
        *,
        label: str,
        account_data_b64: str,
        expected_mint: str,
        expected_authority: str,
    ) -> None:
        """Fail closed when a fetched PumpSwap vault no longer matches pool state."""
        if not expected_mint:
            raise PoolStateParseError(
                f"PumpSwap {label} vault was missing decoded mint"
            )
        mint, authority = self._parse_token_account_mint_and_authority(account_data_b64)
        if mint != expected_mint:
            raise PoolStateParseError(
                f"PumpSwap {label} vault mint mismatch: expected {expected_mint}, got {mint}"
            )
        if authority != expected_authority:
            raise PoolStateParseError(
                "PumpSwap "
                f"{label} vault authority mismatch: expected {expected_authority}, got {authority}"
            )

    async def fetch_pool_state(
        self,
        pool_address: str,
        program_id: str,
        base_decimals: int,
        quote_decimals: int,
        fee_bps: int | None = None,
    ) -> PoolState:
        """Fetch pool state from RPC.

        Args:
            pool_address: Pool state account address
            program_id: AMM program ID
            base_decimals: Decimals for base token
            quote_decimals: Decimals for quote token

        Returns:
            Fully populated PoolState

        Raises:
            PoolStateParseError: If pool state cannot be fetched or parsed
        """
        from solders.pubkey import Pubkey

        try:
            # Fetch pool account
            resp = await self._get_account_info(
                Pubkey.from_string(pool_address),
                encoding="base64",
                operation_name=f"pool state fetch for {pool_address}",
                retry_on_empty_value=True,
            )

            if not resp.value:
                raise PoolStateParseError(f"Pool account not found: {pool_address}")

            pool_data_b64 = self._extract_account_data_b64(resp.value.data)

            # Parse based on program
            if program_id == RAYDIUM_V4_PROGRAM:
                return await self._parse_v4_pool(
                    pool_address,
                    pool_data_b64,
                    base_decimals,
                    quote_decimals,
                    fee_bps,
                )
            elif program_id == RAYDIUM_CPMM_PROGRAM:
                return await self._parse_cpmm_pool(
                    pool_address,
                    pool_data_b64,
                    base_decimals,
                    quote_decimals,
                    fee_bps,
                )
            elif program_id == METEORA_DAMM_V2_PROGRAM:
                return await self._parse_meteora_pool(
                    pool_address,
                    pool_data_b64,
                    base_decimals,
                    quote_decimals,
                    fee_bps,
                )
            elif program_id == PUMPSWAP_PROGRAM:
                return await self._parse_pumpswap_pool(
                    pool_address,
                    pool_data_b64,
                    base_decimals,
                    quote_decimals,
                    fee_bps,
                )
            else:
                raise PoolStateParseError(f"Unknown program ID: {program_id}")

        except PoolStateParseError:
            raise
        except Exception as e:
            raise PoolStateParseError(f"Failed to fetch pool state: {e}") from e

    async def _parse_v4_pool(
        self,
        pool_address: str,
        pool_data_b64: str,
        base_decimals: int,
        quote_decimals: int,
        fee_bps: int | None = None,
    ) -> PoolState:
        """Parse Raydium V4 pool with Serum account resolution."""
        from solders.pubkey import Pubkey

        # Parse pool state
        amm_state = parse_amm_pool_state_b64(pool_address, pool_data_b64)

        # Parse fee from pool state
        try:
            fees = parse_v4_fees_from_b64(pool_data_b64)
            fee_bps_list = fees.as_bps()
            resolved_fee_bps = (
                fee_bps_list[0]
                if fee_bps_list[0] is not None
                else (
                    fee_bps
                    if fee_bps is not None
                    else get_default_fee_bps(RAYDIUM_V4_PROGRAM)
                )
            )
        except Exception:
            resolved_fee_bps = (
                fee_bps
                if fee_bps is not None
                else get_default_fee_bps(RAYDIUM_V4_PROGRAM)
            )

        # Fetch vault reserves
        vault_pubkeys = [
            Pubkey.from_string(amm_state.base_vault),
            Pubkey.from_string(amm_state.quote_vault),
        ]
        vault_resp = await self._get_multiple_accounts(
            vault_pubkeys,
            encoding="base64",
            operation_name=f"vault reserve fetch for {pool_address}",
            minimum_items=2,
            require_all_present=True,
        )

        if not vault_resp.value or len(vault_resp.value) < 2:
            raise PoolStateParseError("Failed to fetch vault accounts")

        base_vault_info = vault_resp.value[0]
        quote_vault_info = vault_resp.value[1]

        if not base_vault_info or not quote_vault_info:
            raise PoolStateParseError("Vault accounts not found")

        base_reserve = parse_spl_amount(
            self._extract_account_data_b64(base_vault_info.data)
        )
        quote_reserve = parse_spl_amount(
            self._extract_account_data_b64(quote_vault_info.data)
        )

        # Get token programs from vault owners
        base_token_program = str(base_vault_info.owner)
        quote_token_program = str(quote_vault_info.owner)

        # Resolve Serum accounts and AMM accounts (with cache)
        serum_accounts = await self._resolve_serum_accounts(pool_address, pool_data_b64)

        return PoolState(
            pool_address=pool_address,
            program_id=RAYDIUM_V4_PROGRAM,
            base_vault=amm_state.base_vault,
            quote_vault=amm_state.quote_vault,
            base_mint=amm_state.base_mint or "",
            quote_mint=amm_state.quote_mint or "",
            base_reserve=base_reserve,
            quote_reserve=quote_reserve,
            base_decimals=base_decimals,
            quote_decimals=quote_decimals,
            fee_bps=resolved_fee_bps,
            base_token_program=base_token_program,
            quote_token_program=quote_token_program,
            execution_base_vault=amm_state.base_vault,
            execution_quote_vault=amm_state.quote_vault,
            execution_base_mint=amm_state.base_mint or "",
            execution_quote_mint=amm_state.quote_mint or "",
            execution_base_token_program=base_token_program,
            execution_quote_token_program=quote_token_program,
            extra=serum_accounts,
        )

    async def _resolve_serum_accounts(
        self,
        pool_address: str,
        pool_data_b64: str,
    ) -> dict:
        """Resolve Serum market accounts for V4, with 24h caching."""
        # Check cache first
        cached = _serum_cache.get(pool_address)
        if cached and (time.time() - cached.fetched_at) < SERUM_CACHE_TTL_SECONDS:
            return {
                "serum_market": cached.market,
                "serum_bids": cached.bids,
                "serum_asks": cached.asks,
                "serum_event_queue": cached.event_queue,
                "serum_coin_vault": cached.coin_vault,
                "serum_pc_vault": cached.pc_vault,
                "serum_vault_signer": cached.vault_signer,
                "amm_open_orders": cached.amm_open_orders,
                "amm_target_orders": cached.amm_target_orders,
            }

        layout = RAYDIUM_AMM_V4_LAYOUT
        raw = base64.b64decode(pool_data_b64)
        amm_status = int.from_bytes(
            raw[layout.status_off : layout.status_off + 8], "little"
        )
        amm_nonce = int.from_bytes(
            raw[layout.nonce_off : layout.nonce_off + 8], "little"
        )
        serum_market = b58encode(raw[layout.market_off : layout.market_off + 32])
        market_program = b58encode(
            raw[layout.market_program_off : layout.market_program_off + 32]
        )

        # Parse AMM open orders and target orders from pool state
        amm_open_orders = b58encode(
            raw[layout.open_orders_off : layout.open_orders_off + 32]
        )
        amm_target_orders = b58encode(
            raw[layout.target_orders_off : layout.target_orders_off + 32]
        )
        amm_authority = self._derive_raydium_v4_amm_authority(amm_nonce)

        base_result = {
            "amm_authority": amm_authority,
            "amm_nonce": amm_nonce,
            "amm_open_orders": amm_open_orders,
            "amm_target_orders": amm_target_orders,
            "raydium_v4_market": serum_market,
            "raydium_v4_market_program": market_program,
            "raydium_v4_status": amm_status,
            "raydium_v4_uses_orderbook": amm_status
            not in RAYDIUM_V4_NO_ORDERBOOK_STATUSES,
        }

        if amm_status in RAYDIUM_V4_NO_ORDERBOOK_STATUSES:
            return {
                **base_result,
                # Raydium's no-orderbook client path pads these market accounts.
                "serum_program_id": amm_authority,
                "serum_market": amm_open_orders,
                "serum_bids": amm_open_orders,
                "serum_asks": amm_open_orders,
                "serum_event_queue": amm_open_orders,
                "serum_coin_vault": amm_open_orders,
                "serum_pc_vault": amm_open_orders,
                "serum_vault_signer": amm_authority,
            }

        # Fetch Serum market account
        from solders.pubkey import Pubkey

        market_resp = await self._get_account_info(
            Pubkey.from_string(serum_market),
            encoding="base64",
            operation_name=f"Serum market fetch for {serum_market}",
            retry_on_empty_value=True,
        )

        if not market_resp.value:
            self._log_best_effort(
                self.logger.warning, f"Serum market not found: {serum_market}"
            )
            return {
                **base_result,
                "serum_program_id": market_program,
                "serum_market": serum_market,
            }

        # Parse Serum market layout to get account addresses
        market_data = base64.b64decode(
            self._extract_account_data_b64(market_resp.value.data)
        )

        # Serum market layout offsets (empirically verified)
        # bids @ 40, asks @ 72, event_queue @ 136, coin_vault @ 168, pc_vault @ 200
        bids = b58encode(market_data[40:72])
        asks = b58encode(market_data[72:104])
        event_queue = b58encode(market_data[136:168])
        coin_vault = b58encode(market_data[168:200])
        pc_vault = b58encode(market_data[200:232])

        # Derive vault signer PDA
        # The nonce is at offset 232 (u64)
        nonce = int.from_bytes(market_data[232:240], "little")
        vault_signer = self._derive_serum_vault_signer(serum_market, nonce)

        # Cache the results
        entry = SerumCacheEntry(
            market=serum_market,
            bids=bids,
            asks=asks,
            event_queue=event_queue,
            coin_vault=coin_vault,
            pc_vault=pc_vault,
            vault_signer=vault_signer,
            amm_open_orders=amm_open_orders,
            amm_target_orders=amm_target_orders,
            fetched_at=time.time(),
        )
        _serum_cache[pool_address] = entry

        return {
            **base_result,
            "serum_program_id": market_program,
            "serum_market": serum_market,
            "serum_bids": bids,
            "serum_asks": asks,
            "serum_event_queue": event_queue,
            "serum_coin_vault": coin_vault,
            "serum_pc_vault": pc_vault,
            "serum_vault_signer": vault_signer,
        }

    def _derive_raydium_v4_amm_authority(self, nonce: int) -> str:
        """Derive the Raydium V4 AMM authority PDA from the pool nonce."""
        from solders.pubkey import Pubkey

        authority = Pubkey.create_program_address(
            [b"amm authority", bytes([nonce])],
            Pubkey.from_string(RAYDIUM_V4_PROGRAM),
        )
        return str(authority)

    def _derive_serum_vault_signer(self, market: str, nonce: int) -> str:
        """Derive Serum vault signer PDA."""
        from solders.pubkey import Pubkey

        # Serum DEX program ID
        serum_program = Pubkey.from_string(
            "srmqPvymJeFKQ4zGQed1GFppgkRHL9kaELCbyksJtPX"
        )
        market_pk = Pubkey.from_string(market)

        # Create PDA with nonce
        seeds = [bytes(market_pk), nonce.to_bytes(8, "little")]
        pda, _ = Pubkey.find_program_address(seeds, serum_program)
        return str(pda)

    async def _parse_cpmm_pool(
        self,
        pool_address: str,
        pool_data_b64: str,
        base_decimals: int,
        quote_decimals: int,
        fee_bps: int | None = None,
    ) -> PoolState:
        """Parse Raydium CPMM pool."""
        from solders.pubkey import Pubkey

        cpmm_state = parse_raydium_cpmm_pool_state_b64(pool_address, pool_data_b64)

        # Fetch vault reserves
        vault_pubkeys = [
            Pubkey.from_string(cpmm_state.base_vault),
            Pubkey.from_string(cpmm_state.quote_vault),
        ]
        vault_resp = await self._get_multiple_accounts(
            vault_pubkeys,
            encoding="base64",
            operation_name=f"vault reserve fetch for {pool_address}",
            minimum_items=2,
            require_all_present=True,
        )

        if not vault_resp.value or len(vault_resp.value) < 2:
            raise PoolStateParseError("Failed to fetch vault accounts")

        base_vault_info = vault_resp.value[0]
        quote_vault_info = vault_resp.value[1]

        if not base_vault_info or not quote_vault_info:
            raise PoolStateParseError("Vault accounts not found")

        base_reserve = parse_spl_amount(
            self._extract_account_data_b64(base_vault_info.data)
        )
        quote_reserve = parse_spl_amount(
            self._extract_account_data_b64(quote_vault_info.data)
        )

        return PoolState(
            pool_address=pool_address,
            program_id=RAYDIUM_CPMM_PROGRAM,
            base_vault=cpmm_state.base_vault,
            quote_vault=cpmm_state.quote_vault,
            base_mint=cpmm_state.base_mint,
            quote_mint=cpmm_state.quote_mint,
            base_reserve=base_reserve,
            quote_reserve=quote_reserve,
            base_decimals=base_decimals,
            quote_decimals=quote_decimals,
            fee_bps=(
                fee_bps
                if fee_bps is not None
                else get_default_fee_bps(RAYDIUM_CPMM_PROGRAM)
            ),
            base_token_program=str(base_vault_info.owner),
            quote_token_program=str(quote_vault_info.owner),
            execution_base_vault=cpmm_state.base_vault,
            execution_quote_vault=cpmm_state.quote_vault,
            execution_base_mint=cpmm_state.base_mint,
            execution_quote_mint=cpmm_state.quote_mint,
            execution_base_token_program=str(base_vault_info.owner),
            execution_quote_token_program=str(quote_vault_info.owner),
            extra=(
                {"amm_config": cpmm_state.amm_config} if cpmm_state.amm_config else {}
            ),
        )

    async def _parse_meteora_pool(
        self,
        pool_address: str,
        pool_data_b64: str,
        base_decimals: int,
        quote_decimals: int,
        fee_bps: int | None = None,
    ) -> PoolState:
        """Parse Meteora DAMM v2 pool."""
        from solders.pubkey import Pubkey

        meteora_state = parse_meteora_pool_state_b64(pool_address, pool_data_b64)

        # Fetch vault reserves
        vault_pubkeys = [
            Pubkey.from_string(meteora_state.base_vault),
            Pubkey.from_string(meteora_state.quote_vault),
        ]
        vault_resp = await self._get_multiple_accounts(
            vault_pubkeys,
            encoding="base64",
            operation_name=f"vault reserve fetch for {pool_address}",
            minimum_items=2,
            require_all_present=True,
        )

        if not vault_resp.value or len(vault_resp.value) < 2:
            raise PoolStateParseError("Failed to fetch vault accounts")

        base_vault_info = vault_resp.value[0]
        quote_vault_info = vault_resp.value[1]

        if not base_vault_info or not quote_vault_info:
            raise PoolStateParseError("Vault accounts not found")

        base_reserve = parse_spl_amount(
            self._extract_account_data_b64(base_vault_info.data)
        )
        quote_reserve = parse_spl_amount(
            self._extract_account_data_b64(quote_vault_info.data)
        )

        return PoolState(
            pool_address=pool_address,
            program_id=METEORA_DAMM_V2_PROGRAM,
            base_vault=meteora_state.base_vault,
            quote_vault=meteora_state.quote_vault,
            base_mint=meteora_state.base_mint or "",
            quote_mint=meteora_state.quote_mint or "",
            base_reserve=base_reserve,
            quote_reserve=quote_reserve,
            base_decimals=base_decimals,
            quote_decimals=quote_decimals,
            fee_bps=(
                fee_bps
                if fee_bps is not None
                else get_default_fee_bps(METEORA_DAMM_V2_PROGRAM)
            ),
            base_token_program=str(base_vault_info.owner),
            quote_token_program=str(quote_vault_info.owner),
            execution_base_vault=meteora_state.base_vault,
            execution_quote_vault=meteora_state.quote_vault,
            execution_base_mint=meteora_state.base_mint or "",
            execution_quote_mint=meteora_state.quote_mint or "",
            execution_base_token_program=str(base_vault_info.owner),
            execution_quote_token_program=str(quote_vault_info.owner),
            extra={},
        )

    async def _parse_pumpswap_pool(
        self,
        pool_address: str,
        pool_data_b64: str,
        base_decimals: int,
        quote_decimals: int,
        fee_bps: int | None = None,
    ) -> PoolState:
        """Parse Pumpswap pool."""
        from solders.pubkey import Pubkey

        pump_state = parse_pumpswap_pool_state_b64(pool_address, pool_data_b64)

        global_config_pubkey, _ = Pubkey.find_program_address(
            [b"global_config"],
            Pubkey.from_string(PUMPSWAP_PROGRAM),
        )

        # Fetch vault reserves and the PumpSwap global config.
        vault_pubkeys = [
            Pubkey.from_string(pump_state.base_vault),
            Pubkey.from_string(pump_state.quote_vault),
            global_config_pubkey,
        ]
        vault_resp = await self._get_multiple_accounts(
            vault_pubkeys,
            encoding="base64",
            operation_name=f"PumpSwap vault/config fetch for {pool_address}",
            minimum_items=3,
            require_all_present=True,
        )

        if not vault_resp.value or len(vault_resp.value) < 3:
            raise PoolStateParseError("Failed to fetch PumpSwap vault/config accounts")

        base_vault_info = vault_resp.value[0]
        quote_vault_info = vault_resp.value[1]
        global_config_info = vault_resp.value[2]

        if not base_vault_info or not quote_vault_info or not global_config_info:
            raise PoolStateParseError("PumpSwap vault/config accounts not found")

        if not pump_state.base_mint or not pump_state.quote_mint:
            raise PoolStateParseError(
                "PumpSwap pool state was missing semantic base/quote mints"
            )
        if not pump_state.coin_creator:
            raise PoolStateParseError("PumpSwap pool state was missing coin_creator")

        base_vault_data_b64 = self._extract_account_data_b64(base_vault_info.data)
        quote_vault_data_b64 = self._extract_account_data_b64(quote_vault_info.data)
        self._validate_pumpswap_vault_account(
            label="base",
            account_data_b64=base_vault_data_b64,
            expected_mint=pump_state.base_mint,
            expected_authority=pool_address,
        )
        self._validate_pumpswap_vault_account(
            label="quote",
            account_data_b64=quote_vault_data_b64,
            expected_mint=pump_state.quote_mint,
            expected_authority=pool_address,
        )

        base_reserve = parse_spl_amount(base_vault_data_b64)
        quote_reserve = parse_spl_amount(quote_vault_data_b64)
        base_token_program = str(base_vault_info.owner)
        quote_token_program = str(quote_vault_info.owner)
        token_program_by_vault = {
            pump_state.base_vault: base_token_program,
            pump_state.quote_vault: quote_token_program,
        }
        global_config = parse_pumpswap_global_config_b64(
            self._extract_account_data_b64(global_config_info.data)
        )
        protocol_fee_recipient = self._select_pumpswap_protocol_fee_recipient(
            protocol_fee_recipients=global_config.protocol_fee_recipients,
            reserved_fee_recipient=global_config.reserved_fee_recipient,
            reserved_fee_recipients=global_config.reserved_fee_recipients,
            is_mayhem_mode=pump_state.is_mayhem_mode,
        )
        if protocol_fee_recipient is None:
            raise PoolStateParseError(
                "PumpSwap global config had no usable fee recipient"
            )

        execution_base_vault = pump_state.raw_vault_a or pump_state.base_vault
        execution_quote_vault = pump_state.raw_vault_b or pump_state.quote_vault
        execution_base_mint = pump_state.raw_mint_a or pump_state.base_mint or ""
        execution_quote_mint = pump_state.raw_mint_b or pump_state.quote_mint or ""

        return PoolState(
            pool_address=pool_address,
            program_id=PUMPSWAP_PROGRAM,
            base_vault=pump_state.base_vault,
            quote_vault=pump_state.quote_vault,
            base_mint=pump_state.base_mint or "",
            quote_mint=pump_state.quote_mint or "",
            base_reserve=base_reserve,
            quote_reserve=quote_reserve,
            base_decimals=base_decimals,
            quote_decimals=quote_decimals,
            fee_bps=(
                fee_bps
                if fee_bps is not None
                else get_default_fee_bps(PUMPSWAP_PROGRAM)
            ),
            base_token_program=base_token_program,
            quote_token_program=quote_token_program,
            execution_base_vault=execution_base_vault,
            execution_quote_vault=execution_quote_vault,
            execution_base_mint=execution_base_mint,
            execution_quote_mint=execution_quote_mint,
            execution_base_token_program=token_program_by_vault.get(
                execution_base_vault, base_token_program
            ),
            execution_quote_token_program=token_program_by_vault.get(
                execution_quote_vault, quote_token_program
            ),
            extra={
                "coin_creator": pump_state.coin_creator,
                "global_config": str(global_config_pubkey),
                "is_cashback_coin": pump_state.is_cashback_coin,
                "is_cashback_enabled": global_config.is_cashback_enabled,
                "is_mayhem_mode": pump_state.is_mayhem_mode,
                "protocol_fee_recipient": protocol_fee_recipient,
                "protocol_fee_recipients": list(global_config.protocol_fee_recipients),
                "reserved_fee_recipient": global_config.reserved_fee_recipient,
                "reserved_fee_recipients": list(global_config.reserved_fee_recipients),
            },
        )
