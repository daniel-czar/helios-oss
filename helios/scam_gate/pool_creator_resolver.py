"""Resolve pool creator wallets from pool addresses via Helius history."""

from __future__ import annotations

import asyncio
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Protocol, Sequence, TypedDict, cast

from helios.constants import (
    METEORA_DAMM_V2_PROGRAM_DEFAULT,
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    RAYDIUM_CLMM_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    RAYDIUM_CREATION_FEE_RECIPIENT_DEFAULT,
    RAYDIUM_V4_PROGRAM_DEFAULT,
)
from helios.parsers.meteora_damm_initialization import MeteoraDammInitializationParser
from helios.parsers.pumpswap_initialization import PumpswapInitializationParser
from helios.parsers.raydium_clmm_initialization import RaydiumClmmInitializationParser
from helios.parsers.raydium_cpmm_initialization import RaydiumCpmmInitializationParser
from helios.parsers.transaction_parser import PoolInitializationParser
from helios.providers.helius_client import GetTransactionsForAddressParams, HeliusClient
from helios.providers.rpc_client import RpcResponseError
from helios.schemas.pool_discovery import TransactionParseResult

POOL_COLUMNS: tuple[str, ...] = (
    "pool_address",
    "pool",
    "pool_id",
    "address",
)
DEFAULT_CANDIDATE_TRANSACTION_LIMIT = 5
DEFAULT_RESOLUTION_CONCURRENCY = 5


class _TransactionEnvelope(TypedDict):
    blockTime: int | None
    meta: dict[str, Any]
    transaction: dict[str, Any]


class _TransactionHistoryRecord(TypedDict, total=False):
    blockTime: int | None
    meta: dict[str, Any]
    slot: int
    transaction: dict[str, Any]


@dataclass(frozen=True)
class PoolCreatorResolution:
    """Resolution result for one pool address."""

    pool_address: str
    creator_wallet: str | None
    init_tx: str | None
    program_id: str | None
    error: str | None = None


@dataclass(frozen=True)
class _CandidateTransaction:
    pool_address: str
    signature: str
    slot: int
    timestamp: datetime
    tx_data: _TransactionEnvelope


class _ParserProtocol(Protocol):
    """Protocol shared by the pool-init parsers used here."""

    async def parse_transaction(
        self,
        signature: str,
        slot: int,
        timestamp: datetime,
    ) -> TransactionParseResult: ...


ParserFactory = Callable[[Any], _ParserProtocol]


def load_pool_addresses(path: Path) -> list[str]:
    """Load pool addresses from a CSV file."""
    raw = path.read_text(encoding="utf-8").splitlines()
    if not raw:
        raise ValueError(f"Pool CSV is empty: {path}")

    preferred_column = _find_pool_column(raw)
    if preferred_column is not None:
        dict_reader = csv.DictReader(raw)
        pools = [
            str(row.get(preferred_column, "")).strip()
            for row in dict_reader
            if str(row.get(preferred_column, "")).strip()
        ]
    else:
        csv_reader = csv.reader(raw)
        pools = [row[0].strip() for row in csv_reader if row and row[0].strip()]

    deduped = _dedupe_preserve_order(pools)
    if not deduped:
        raise ValueError(f"No pool addresses found in CSV: {path}")
    return deduped


class PoolCreatorResolver:
    """Resolve pool creator wallets from Helius transaction history."""

    def __init__(
        self,
        helius_client: HeliusClient,
        *,
        candidate_transaction_limit: int = DEFAULT_CANDIDATE_TRANSACTION_LIMIT,
        parser_factories: Sequence[ParserFactory] | None = None,
    ) -> None:
        if candidate_transaction_limit <= 0:
            raise ValueError("candidate_transaction_limit must be > 0")
        self._helius = helius_client
        self._candidate_transaction_limit = candidate_transaction_limit
        self._parser_factories = tuple(parser_factories or _default_parser_factories())

    async def resolve_pool(self, pool_address: str) -> PoolCreatorResolution:
        """Resolve one pool address to its creator wallet."""
        normalized_pool_address = pool_address.strip()
        if not normalized_pool_address:
            raise ValueError("pool_address must not be blank")

        try:
            candidate_transactions = await self._fetch_candidate_transactions(
                normalized_pool_address
            )
        except Exception as exc:
            return PoolCreatorResolution(
                pool_address=normalized_pool_address,
                creator_wallet=None,
                init_tx=None,
                program_id=None,
                error=f"history lookup failed: {exc}",
            )

        if not candidate_transactions:
            return PoolCreatorResolution(
                pool_address=normalized_pool_address,
                creator_wallet=None,
                init_tx=None,
                program_id=None,
                error="no successful transactions found for pool address",
            )

        parse_failures: list[str] = []
        for candidate in candidate_transactions:
            resolution = await self._resolve_from_candidate(candidate)
            if resolution.creator_wallet:
                return resolution
            if resolution.error:
                parse_failures.append(
                    f"{candidate.signature[:12]}...: {resolution.error}"
                )

        detail = (
            "; ".join(parse_failures[:3])
            if parse_failures
            else "no parser matched pool"
        )
        return PoolCreatorResolution(
            pool_address=normalized_pool_address,
            creator_wallet=None,
            init_tx=candidate_transactions[0].signature,
            program_id=None,
            error=detail,
        )

    async def resolve_pools(
        self,
        pool_addresses: Sequence[str],
        *,
        concurrency: int = DEFAULT_RESOLUTION_CONCURRENCY,
        progress_callback: (
            Callable[[int, int, PoolCreatorResolution], None] | None
        ) = None,
    ) -> list[PoolCreatorResolution]:
        """Resolve a list of pool addresses with bounded concurrency."""
        if concurrency <= 0:
            raise ValueError("concurrency must be > 0")
        normalized_pools = _dedupe_preserve_order(pool_addresses)
        semaphore = asyncio.Semaphore(concurrency)
        results: list[PoolCreatorResolution | None] = [None] * len(normalized_pools)

        async def _one(index: int, pool_address: str) -> None:
            async with semaphore:
                resolution = await self.resolve_pool(pool_address)
            results[index] = resolution
            if progress_callback is not None:
                progress_callback(index + 1, len(normalized_pools), resolution)

        await asyncio.gather(
            *[
                _one(index, pool_address)
                for index, pool_address in enumerate(normalized_pools)
            ]
        )
        return [resolution for resolution in results if resolution is not None]

    async def _resolve_from_candidate(
        self,
        candidate: _CandidateTransaction,
    ) -> PoolCreatorResolution:
        proxy = _CachedTransactionRpcProxy(
            delegate_rpc=self._helius.rpc,
            cached_signature=candidate.signature,
            cached_transaction=candidate.tx_data,
        )
        for factory in self._parser_factories:
            parser = factory(proxy)
            parsed = await parser.parse_transaction(
                candidate.signature,
                candidate.slot,
                candidate.timestamp,
            )
            if not parsed.success or not parsed.pool:
                continue
            if parsed.pool.pool_id != candidate.pool_address:
                continue
            return PoolCreatorResolution(
                pool_address=candidate.pool_address,
                creator_wallet=parsed.pool.creator_wallet,
                init_tx=parsed.pool.init_tx,
                program_id=parsed.pool.program_id,
                error=None,
            )

        return PoolCreatorResolution(
            pool_address=candidate.pool_address,
            creator_wallet=None,
            init_tx=candidate.signature,
            program_id=None,
            error="no supported initialization parser matched transaction",
        )

    async def _fetch_candidate_transactions(
        self,
        pool_address: str,
    ) -> list[_CandidateTransaction]:
        params: GetTransactionsForAddressParams = {
            "transactionDetails": "full",
            "sortOrder": "asc",
            "limit": self._candidate_transaction_limit,
            "filters": {"status": "succeeded"},
        }
        try:
            response = await self._helius.get_transactions_for_address(
                pool_address,
                params,
            )
            records = _extract_transaction_history_records(response)
            return [
                _build_candidate_transaction(pool_address, record)
                for record in records
                if _is_usable_history_record(record)
            ]
        except RpcResponseError:
            fallback_candidate = await self._fetch_candidate_transaction_via_signatures(
                pool_address
            )
            return [fallback_candidate] if fallback_candidate is not None else []

    async def _fetch_candidate_transaction_via_signatures(
        self,
        pool_address: str,
    ) -> _CandidateTransaction | None:
        before: str | None = None
        oldest_signature: str | None = None

        while True:
            pagination_kwargs: dict[str, Any] = {"commitment": "finalized"}
            if before is not None:
                pagination_kwargs["before"] = before
            signatures = await self._helius.get_signatures_for_address(
                pool_address,
                limit=1000,
                **pagination_kwargs,
            )
            if not signatures:
                break
            oldest_signature = signatures[-1]
            if len(signatures) < 1000:
                break
            before = oldest_signature

        if not oldest_signature:
            return None

        tx_data = await self._helius.rpc.call(
            "getTransaction",
            [
                oldest_signature,
                {
                    "encoding": "jsonParsed",
                    "commitment": "finalized",
                    "maxSupportedTransactionVersion": 0,
                },
            ],
        )
        if not isinstance(tx_data, dict):
            return None

        return _CandidateTransaction(
            pool_address=pool_address,
            signature=oldest_signature,
            slot=int(tx_data.get("slot") or 0),
            timestamp=_timestamp_from_block_time(tx_data.get("blockTime")),
            tx_data=_coerce_transaction_envelope(tx_data),
        )


class _CachedTransactionRpcProxy:
    """Serve one known transaction from memory while delegating other RPC calls."""

    def __init__(
        self,
        *,
        delegate_rpc: Any,
        cached_signature: str,
        cached_transaction: _TransactionEnvelope,
    ) -> None:
        self._delegate_rpc = delegate_rpc
        self._cached_signature = cached_signature
        self._cached_transaction = cached_transaction

    async def call(self, method: str, params: Any) -> Any:
        if (
            method == "getTransaction"
            and isinstance(params, list)
            and params
            and params[0] == self._cached_signature
        ):
            return self._cached_transaction
        return await self._delegate_rpc.call(method, params)

    async def get_multiple_accounts(
        self,
        pubkeys: list[str],
        **kwargs: Any,
    ) -> dict[str, Any]:
        return await self._delegate_rpc.get_multiple_accounts(pubkeys, **kwargs)


def _default_parser_factories() -> tuple[ParserFactory, ...]:
    """Return parser factories in the preferred AMM probe order."""
    return (
        lambda rpc: PoolInitializationParser(
            rpc,
            program_id=RAYDIUM_V4_PROGRAM_DEFAULT,
            fee_recipient=RAYDIUM_CREATION_FEE_RECIPIENT_DEFAULT,
        ),
        lambda rpc: RaydiumClmmInitializationParser(
            rpc,
            program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT,
        ),
        lambda rpc: RaydiumCpmmInitializationParser(
            rpc,
            program_id=RAYDIUM_CPMM_PROGRAM_DEFAULT,
        ),
        lambda rpc: PumpswapInitializationParser(
            rpc,
            program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT,
        ),
        lambda rpc: MeteoraDammInitializationParser(
            rpc,
            program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT,
        ),
    )


def _build_candidate_transaction(
    pool_address: str,
    record: _TransactionHistoryRecord,
) -> _CandidateTransaction:
    transaction = record.get("transaction")
    signature = _extract_signature(transaction)
    return _CandidateTransaction(
        pool_address=pool_address,
        signature=signature,
        slot=int(record.get("slot") or 0),
        timestamp=_timestamp_from_block_time(record.get("blockTime")),
        tx_data=_coerce_transaction_envelope(cast(dict[str, Any], record)),
    )


def _extract_transaction_history_records(
    response: dict[str, Any],
) -> list[_TransactionHistoryRecord]:
    normalized = response.get("result") if "result" in response else response
    data = normalized.get("data") if isinstance(normalized, dict) else None
    if not isinstance(data, list):
        return []
    return [
        cast(_TransactionHistoryRecord, record)
        for record in data
        if isinstance(record, dict)
    ]


def _coerce_transaction_envelope(data: dict[str, Any]) -> _TransactionEnvelope:
    meta = data.get("meta")
    transaction = data.get("transaction")
    return _TransactionEnvelope(
        blockTime=data.get("blockTime"),
        meta=cast(dict[str, Any], meta if isinstance(meta, dict) else {}),
        transaction=cast(
            dict[str, Any],
            transaction if isinstance(transaction, dict) else {},
        ),
    )


def _is_usable_history_record(record: _TransactionHistoryRecord) -> bool:
    transaction = record.get("transaction")
    if not isinstance(transaction, dict):
        return False
    try:
        _extract_signature(transaction)
    except ValueError:
        return False
    return True


def _extract_signature(transaction: dict[str, Any] | None) -> str:
    if not isinstance(transaction, dict):
        raise ValueError("missing transaction payload")
    signatures = transaction.get("signatures")
    if not isinstance(signatures, list) or not signatures:
        raise ValueError("missing transaction signatures")
    signature = signatures[0]
    if not isinstance(signature, str) or not signature:
        raise ValueError("missing transaction signature")
    return signature


def _timestamp_from_block_time(block_time: object) -> datetime:
    if isinstance(block_time, int) and block_time > 0:
        return datetime.fromtimestamp(block_time, tz=timezone.utc)
    return datetime.now(timezone.utc)


def _dedupe_preserve_order(values: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        cleaned = value.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        out.append(cleaned)
    return out


def _find_pool_column(lines: Sequence[str]) -> Optional[str]:
    reader = csv.DictReader(lines)
    if reader.fieldnames is None:
        return None
    lowered_to_original = {name.strip().lower(): name for name in reader.fieldnames}
    for column in POOL_COLUMNS:
        original = lowered_to_original.get(column)
        if original is not None:
            return original
    return None
