from __future__ import annotations

import json
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Literal, cast

import pytest

from helios.scam_gate.blacklist_builder import (
    BlacklistProvenanceRow,
    BlacklistTransferEdgeRow,
    ScamBlacklistBuilder,
    ScamBlacklistBuilderConfig,
    ScamBlacklistRuntimeConfig,
    ScamBlacklistRunner,
    WalletIdentityLookupError,
    load_known_wallets,
)
from helios.scam_gate.transfer_providers import (
    NormalizedTransferPage,
    NormalizedWalletTransfer,
    TransferBackend,
)
from helios.scripts.scam_blacklist_builder import DEFAULT_CEX_WALLETS_PATH


class _FakeHeliusClient:
    def __init__(
        self,
        *,
        identities: dict[str, dict[str, object] | None] | None = None,
        transfer_pages: dict[str, list[list[dict[str, object]]]] | None = None,
        identity_errors: set[str] | None = None,
        transfer_errors: dict[str, BaseException] | None = None,
        force_batch_identity_error: bool = False,
        force_batch_identity_error_for_sizes: set[int] | None = None,
    ) -> None:
        self.identities = identities or {}
        self.transfer_pages = transfer_pages or {}
        self.identity_errors = identity_errors or set()
        self.transfer_errors = transfer_errors or {}
        self.force_batch_identity_error = force_batch_identity_error
        self.force_batch_identity_error_for_sizes = (
            force_batch_identity_error_for_sizes or set()
        )
        self.identity_calls: list[str] = []
        self.batch_identity_calls: list[tuple[str, ...]] = []
        self.transfer_calls: list[str] = []

    async def get_wallet_identity(
        self,
        address: str,
    ) -> dict[str, object] | None:
        self.identity_calls.append(address)
        if address in self.identity_errors:
            raise RuntimeError(f"identity failure for {address}")
        return self.identities.get(address)

    async def get_wallet_identities(
        self,
        addresses: Sequence[str],
    ) -> dict[str, dict[str, object] | None]:
        batch = tuple(addresses)
        self.batch_identity_calls.append(batch)
        if self.force_batch_identity_error or len(batch) in (
            self.force_batch_identity_error_for_sizes
        ):
            raise RuntimeError("batch identity failure")
        if any(address in self.identity_errors for address in batch):
            failing = next(
                address for address in batch if address in self.identity_errors
            )
            raise RuntimeError(f"identity failure for {failing}")
        return {address: self.identities.get(address) for address in batch}

    async def get_wallet_transfers(
        self,
        wallet: str,
        *,
        limit: int = 100,
        cursor: str | None = None,
    ) -> dict[str, object]:
        self.transfer_calls.append(wallet)
        transfer_error = self.transfer_errors.get(wallet)
        if transfer_error is not None:
            raise transfer_error
        pages = self.transfer_pages.get(wallet, [])
        index = int(cursor) if cursor is not None else 0
        page_rows = pages[index] if index < len(pages) else []
        has_more = index + 1 < len(pages)
        pagination: dict[str, object] = {"hasMore": has_more}
        if has_more:
            pagination["nextCursor"] = str(index + 1)
        return {"data": page_rows[:limit], "pagination": pagination}


class _FakeStorage:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def write_blacklist_version(
        self,
        *,
        blacklist_version: str,
        memberships,
        provenance_rows,
        replace_existing: bool,
    ):
        self.calls.append(
            {
                "blacklist_version": blacklist_version,
                "memberships": tuple(memberships),
                "provenance_rows": tuple(provenance_rows),
                "replace_existing": replace_existing,
            }
        )
        return None


class _FakeTransferProvider:
    def __init__(
        self,
        *,
        backend: TransferBackend,
        pages_by_wallet: dict[str, list[NormalizedTransferPage]],
    ) -> None:
        self.backend = backend
        self.pages_by_wallet = pages_by_wallet
        self.calls: list[dict[str, object]] = []

    async def fetch_transfers(
        self,
        wallet: str,
        *,
        limit: int,
        cursor: str | None,
        min_lamports: int | None = None,
        direction: str = "any",
        block_time_gte: int | None = None,
        block_time_lt: int | None = None,
    ) -> NormalizedTransferPage:
        self.calls.append(
            {
                "wallet": wallet,
                "limit": limit,
                "cursor": cursor,
                "min_lamports": min_lamports,
                "direction": direction,
                "block_time_gte": block_time_gte,
                "block_time_lt": block_time_lt,
            }
        )
        page_index = int(cursor or "0")
        return self.pages_by_wallet[wallet][page_index]


def _transfer(
    *,
    direction: str,
    counterparty: str,
    amount_raw: str,
    mint: str = "So11111111111111111111111111111111111111112",
    symbol: str = "SOL",
) -> dict[str, object]:
    return {
        "signature": f"sig-{direction}-{counterparty}-{amount_raw}",
        "timestamp": 1700000000,
        "direction": direction,
        "counterparty": counterparty,
        "mint": mint,
        "symbol": symbol,
        "amountRaw": amount_raw,
        "decimals": 9,
    }


def _normalized_page(
    rows: list[NormalizedWalletTransfer],
    *,
    backend: TransferBackend = "get-transfers-by-address",
    has_more: bool = False,
    next_cursor: str | None = None,
    server_side_amount_filter_applied: bool = True,
) -> NormalizedTransferPage:
    page: NormalizedTransferPage = {
        "data": rows,
        "has_more": has_more,
        "backend": backend,
        "raw_rows": len(rows),
        "invalid_rows": 0,
        "server_side_amount_filter_applied": server_side_amount_filter_applied,
        "transfer_retention_window_days": (
            365 if backend == "get-transfers-by-address" else None
        ),
        "query_filters": {},
        "pagination_valid": True,
    }
    if next_cursor is not None:
        page["next_cursor"] = next_cursor
    return page


def _normalized_transfer(
    *,
    direction: str,
    counterparty: str,
    amount_raw: str,
    mint: str = "So11111111111111111111111111111111111111111",
) -> NormalizedWalletTransfer:
    return {
        "signature": f"sig-{direction}-{counterparty}-{amount_raw}",
        "timestamp": 1700000000,
        "slot": 123,
        "direction": cast(Literal["in", "out"], direction),
        "counterparty": counterparty,
        "mint": mint,
        "amountRaw": amount_raw,
        "decimals": 9,
        "symbol": "SOL",
        "backend": "get-transfers-by-address",
    }


def _write_seed_csv(path: Path, wallets: list[str]) -> None:
    path.write_text(
        "wallet_address\n" + "\n".join(wallets) + "\n",
        encoding="utf-8",
    )


@pytest.mark.asyncio
async def test_builder_follows_upstream_and_downstream_and_dedups_multi_seed(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA", "seedB"])

    client = _FakeHeliusClient(
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out", counterparty="child1", amount_raw="1500000000"
                    ),
                    _transfer(
                        direction="in", counterparty="funder1", amount_raw="2000000000"
                    ),
                    _transfer(
                        direction="out",
                        counterparty="binance_static",
                        amount_raw="3000000000",
                    ),
                    _transfer(
                        direction="out",
                        counterparty="dust_wallet",
                        amount_raw="800000000",
                    ),
                ]
            ],
            "child1": [
                [
                    _transfer(
                        direction="out", counterparty="shared", amount_raw="1200000000"
                    )
                ]
            ],
            "seedB": [
                [
                    _transfer(
                        direction="out", counterparty="shared", amount_raw="2000000000"
                    )
                ]
            ],
        }
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-04-25-v1",
        max_hops=2,
        min_sol=Decimal("1.0"),
    )
    builder = ScamBlacklistBuilder(
        client,
        config,
        static_exchange_wallets={"binance_static"},
    )

    result = await builder.build_from_csv(seeds_path)

    assert result.blacklist_wallets == (
        "child1",
        "funder1",
        "seedA",
        "seedB",
        "shared",
    )
    assert result.exchange_terminations == 1
    assert "binance_static" in result.discovered_exchange_wallets
    assert "dust_wallet" not in result.blacklist_wallets
    assert "binance_static" not in result.blacklist_wallets
    assert result.provenance_rows == (
        BlacklistProvenanceRow("child1", "seedA", 1, "downstream"),
        BlacklistProvenanceRow("funder1", "seedA", 1, "upstream"),
        BlacklistProvenanceRow("seedA", "seedA", 0, "seed"),
        BlacklistProvenanceRow("seedB", "seedB", 0, "seed"),
        BlacklistProvenanceRow("shared", "seedA", 2, "downstream"),
        BlacklistProvenanceRow("shared", "seedB", 1, "downstream"),
    )


@pytest.mark.asyncio
async def test_builder_terminates_on_identity_exchange_and_does_not_propagate(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA"])

    client = _FakeHeliusClient(
        identities={
            "exchange_wallet": {
                "address": "exchange_wallet",
                "type": "exchange",
                "category": "Centralized Exchange",
                "name": "Exchange Wallet",
            }
        },
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="exchange_wallet",
                        amount_raw="3000000000",
                    )
                ]
            ],
            "exchange_wallet": [
                [
                    _transfer(
                        direction="out", counterparty="leaf", amount_raw="4000000000"
                    )
                ]
            ],
        },
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-04-25-v1",
        max_hops=3,
        min_sol=Decimal("1.0"),
    )
    builder = ScamBlacklistBuilder(client, config)

    result = await builder.build_from_csv(seeds_path)

    assert result.blacklist_wallets == ("seedA",)
    assert result.exchange_terminations == 1
    assert result.discovered_exchange_wallets == ("exchange_wallet",)
    assert client.identity_calls == []
    assert client.batch_identity_calls == [("exchange_wallet",)]


@pytest.mark.asyncio
async def test_runner_skips_db_write_in_dry_run(tmp_path: Path) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA"])

    client = _FakeHeliusClient()
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-04-25-v1",
        max_hops=1,
        min_sol=Decimal("1.0"),
    )
    builder = ScamBlacklistBuilder(client, config)
    storage = _FakeStorage()
    runner = ScamBlacklistRunner(builder, storage=storage)

    result = await runner.run(
        seeds_path=seeds_path,
        dry_run=True,
        replace_version=False,
    )

    assert result.wrote_to_db is False
    assert result.write_result is None
    assert storage.calls == []


@pytest.mark.asyncio
async def test_builder_raises_when_identity_lookup_fails_for_nonstatic_wallet(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA"])

    client = _FakeHeliusClient(
        identity_errors={"unknown_wallet"},
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="unknown_wallet",
                        amount_raw="3000000000",
                    )
                ]
            ]
        },
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-04-25-v1",
        max_hops=2,
        min_sol=Decimal("1.0"),
    )
    builder = ScamBlacklistBuilder(client, config)

    with pytest.raises(WalletIdentityLookupError):
        await builder.build_from_csv(seeds_path)

    assert client.identity_calls == ["unknown_wallet"]
    assert client.batch_identity_calls == [("unknown_wallet",)]


@pytest.mark.asyncio
async def test_builder_prefers_deterministic_provenance_direction_on_ties(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA"])

    upstream_first_client = _FakeHeliusClient(
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="in",
                        counterparty="same_wallet",
                        amount_raw="2000000000",
                    ),
                    _transfer(
                        direction="out",
                        counterparty="same_wallet",
                        amount_raw="2000000000",
                    ),
                ]
            ]
        }
    )
    downstream_first_client = _FakeHeliusClient(
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="same_wallet",
                        amount_raw="2000000000",
                    ),
                    _transfer(
                        direction="in",
                        counterparty="same_wallet",
                        amount_raw="2000000000",
                    ),
                ]
            ]
        }
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-04-25-v1",
        max_hops=1,
        min_sol=Decimal("1.0"),
    )

    upstream_first = await ScamBlacklistBuilder(
        upstream_first_client, config
    ).build_from_csv(seeds_path)
    downstream_first = await ScamBlacklistBuilder(
        downstream_first_client,
        config,
    ).build_from_csv(seeds_path)

    expected_provenance = (
        BlacklistProvenanceRow("same_wallet", "seedA", 1, "upstream"),
        BlacklistProvenanceRow("seedA", "seedA", 0, "seed"),
    )
    assert upstream_first.provenance_rows == expected_provenance
    assert downstream_first.provenance_rows == expected_provenance


@pytest.mark.asyncio
async def test_builder_falls_back_to_single_identity_lookup_after_batch_failure(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA"])

    client = _FakeHeliusClient(
        identities={
            "exchange_wallet": {
                "address": "exchange_wallet",
                "type": "exchange",
                "category": "Centralized Exchange",
            }
        },
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="exchange_wallet",
                        amount_raw="3000000000",
                    )
                ]
            ]
        },
        force_batch_identity_error=True,
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-04-25-v1",
        max_hops=1,
        min_sol=Decimal("1.0"),
    )

    result = await ScamBlacklistBuilder(client, config).build_from_csv(seeds_path)

    assert result.exchange_terminations == 1
    assert client.batch_identity_calls == [("exchange_wallet",)]
    assert client.identity_calls == ["exchange_wallet"]


@pytest.mark.asyncio
async def test_builder_shards_failed_identity_batch_before_single_lookups(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA"])

    client = _FakeHeliusClient(
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="wallet1",
                        amount_raw="3000000000",
                    ),
                    _transfer(
                        direction="out",
                        counterparty="wallet2",
                        amount_raw="3000000000",
                    ),
                    _transfer(
                        direction="out",
                        counterparty="wallet3",
                        amount_raw="3000000000",
                    ),
                    _transfer(
                        direction="out",
                        counterparty="wallet4",
                        amount_raw="3000000000",
                    ),
                ]
            ]
        },
        force_batch_identity_error_for_sizes={4},
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-04-25-v1",
        max_hops=1,
        min_sol=Decimal("1.0"),
    )

    result = await ScamBlacklistBuilder(client, config).build_from_csv(seeds_path)

    assert result.blacklist_wallets == (
        "seedA",
        "wallet1",
        "wallet2",
        "wallet3",
        "wallet4",
    )
    assert client.batch_identity_calls == [
        ("wallet1", "wallet2", "wallet3", "wallet4"),
        ("wallet1", "wallet2"),
        ("wallet3", "wallet4"),
    ]
    assert client.identity_calls == []


@pytest.mark.asyncio
async def test_builder_caches_shared_wallet_transfers_across_seed_traversals(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA", "seedB"])

    client = _FakeHeliusClient(
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out", counterparty="shared", amount_raw="2000000000"
                    )
                ]
            ],
            "seedB": [
                [
                    _transfer(
                        direction="out", counterparty="shared", amount_raw="2000000000"
                    )
                ]
            ],
            "shared": [
                [
                    _transfer(
                        direction="out", counterparty="leaf", amount_raw="2000000000"
                    )
                ]
            ],
        }
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-04-25-v1",
        max_hops=2,
        min_sol=Decimal("1.0"),
    )

    result = await ScamBlacklistBuilder(client, config).build_from_csv(seeds_path)

    assert result.blacklist_wallets == ("leaf", "seedA", "seedB", "shared")
    assert client.transfer_calls.count("shared") == 1
    assert result.pages_fetched == 3
    assert result.transfers_examined == 3
    assert result.qualifying_sol_transfers == 3


@pytest.mark.asyncio
async def test_builder_records_transfer_edge_rows_with_money_flow(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA"])

    client = _FakeHeliusClient(
        identities={
            "exchange_wallet": {
                "address": "exchange_wallet",
                "type": "exchange",
                "category": "Centralized Exchange",
            }
        },
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="child",
                        amount_raw="2000000000",
                    ),
                    _transfer(
                        direction="in",
                        counterparty="known_wallet",
                        amount_raw="3000000000",
                    ),
                    _transfer(
                        direction="out",
                        counterparty="exchange_wallet",
                        amount_raw="4000000000",
                    ),
                ]
            ],
            "child": [[]],
        },
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-05-12-v1",
        max_hops=2,
        min_sol=Decimal("1.0"),
        skip_known_wallet_expansion=True,
    )

    result = await ScamBlacklistBuilder(
        client,
        config,
        known_wallets={"known_wallet"},
    ).build_from_csv(seeds_path)

    assert result.transfer_edge_rows == (
        BlacklistTransferEdgeRow(
            source_seed_wallet="seedA",
            expanded_wallet="seedA",
            expanded_wallet_hop=0,
            counterparty_wallet="child",
            counterparty_hop=1,
            propagation_direction="downstream",
            transfer_direction_relative_to_expanded_wallet="out",
            funds_from_wallet="seedA",
            funds_to_wallet="child",
            amount_raw="2000000000",
            decimals=9,
            mint="So11111111111111111111111111111111111111112",
            signature="sig-out-child-2000000000",
            slot=None,
            timestamp=1700000000,
            backend="wallet-api",
            edge_status="expanded",
            counterparty_exchange=False,
        ),
        BlacklistTransferEdgeRow(
            source_seed_wallet="seedA",
            expanded_wallet="seedA",
            expanded_wallet_hop=0,
            counterparty_wallet="exchange_wallet",
            counterparty_hop=1,
            propagation_direction="downstream",
            transfer_direction_relative_to_expanded_wallet="out",
            funds_from_wallet="seedA",
            funds_to_wallet="exchange_wallet",
            amount_raw="4000000000",
            decimals=9,
            mint="So11111111111111111111111111111111111111112",
            signature="sig-out-exchange_wallet-4000000000",
            slot=None,
            timestamp=1700000000,
            backend="wallet-api",
            edge_status="exchange_terminated",
            counterparty_exchange=True,
        ),
        BlacklistTransferEdgeRow(
            source_seed_wallet="seedA",
            expanded_wallet="seedA",
            expanded_wallet_hop=0,
            counterparty_wallet="known_wallet",
            counterparty_hop=1,
            propagation_direction="upstream",
            transfer_direction_relative_to_expanded_wallet="in",
            funds_from_wallet="known_wallet",
            funds_to_wallet="seedA",
            amount_raw="3000000000",
            decimals=9,
            mint="So11111111111111111111111111111111111111112",
            signature="sig-in-known_wallet-3000000000",
            slot=None,
            timestamp=1700000000,
            backend="wallet-api",
            edge_status="known_pruned",
            counterparty_exchange=False,
        ),
    )


@pytest.mark.asyncio
async def test_builder_marks_transfer_edge_at_hop_limit_terminal(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA"])

    client = _FakeHeliusClient(
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="terminal",
                        amount_raw="2000000000",
                    )
                ]
            ],
            "terminal": [
                [
                    _transfer(
                        direction="out",
                        counterparty="should_not_fetch",
                        amount_raw="2000000000",
                    )
                ]
            ],
        }
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-05-12-v1",
        max_hops=1,
        min_sol=Decimal("1.0"),
    )

    result = await ScamBlacklistBuilder(client, config).build_from_csv(seeds_path)

    assert result.transfer_edge_rows[0].edge_status == "hop_limit_terminal"
    assert result.transfer_edge_rows[0].counterparty_wallet == "terminal"
    assert client.transfer_calls == ["seedA"]


@pytest.mark.asyncio
async def test_builder_prunes_known_counterparty_after_recording_provenance(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA"])

    client = _FakeHeliusClient(
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="known_wallet",
                        amount_raw="2000000000",
                    ),
                    _transfer(
                        direction="out",
                        counterparty="fresh_wallet",
                        amount_raw="2000000000",
                    ),
                ]
            ],
            "known_wallet": [
                [
                    _transfer(
                        direction="out",
                        counterparty="should_not_fetch",
                        amount_raw="2000000000",
                    )
                ]
            ],
            "fresh_wallet": [
                [
                    _transfer(
                        direction="out",
                        counterparty="leaf",
                        amount_raw="2000000000",
                    )
                ]
            ],
        }
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-05-12-v1",
        max_hops=3,
        min_sol=Decimal("1.0"),
        skip_known_wallet_expansion=True,
    )

    result = await ScamBlacklistBuilder(
        client,
        config,
        known_wallets={"known_wallet"},
    ).build_from_csv(seeds_path)

    assert result.blacklist_wallets == (
        "fresh_wallet",
        "known_wallet",
        "leaf",
        "seedA",
    )
    assert (
        BlacklistProvenanceRow("known_wallet", "seedA", 1, "downstream")
        in result.provenance_rows
    )
    assert "should_not_fetch" not in result.blacklist_wallets
    assert client.transfer_calls == ["seedA", "fresh_wallet", "leaf"]
    assert client.batch_identity_calls == [("fresh_wallet",), ("leaf",)]
    assert result.known_wallet_expansion_prunes == 1
    assert result.seed_stats[0].known_wallet_expansion_prunes == 1
    assert result.skip_known_wallet_expansion is True
    assert result.known_wallets_count == 1
    assert result.known_wallets_hash


@pytest.mark.asyncio
async def test_builder_records_known_wallet_provenance_per_seed_without_fetch(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA", "seedB"])

    client = _FakeHeliusClient(
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="known_wallet",
                        amount_raw="2000000000",
                    )
                ]
            ],
            "seedB": [
                [
                    _transfer(
                        direction="in",
                        counterparty="known_wallet",
                        amount_raw="2000000000",
                    )
                ]
            ],
            "known_wallet": [
                [
                    _transfer(
                        direction="out",
                        counterparty="should_not_fetch",
                        amount_raw="2000000000",
                    )
                ]
            ],
        }
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-05-12-v1",
        max_hops=3,
        min_sol=Decimal("1.0"),
        skip_known_wallet_expansion=True,
    )

    result = await ScamBlacklistBuilder(
        client,
        config,
        known_wallets={"known_wallet"},
    ).build_from_csv(seeds_path)

    assert result.blacklist_wallets == ("known_wallet", "seedA", "seedB")
    assert result.provenance_rows == (
        BlacklistProvenanceRow("known_wallet", "seedA", 1, "downstream"),
        BlacklistProvenanceRow("known_wallet", "seedB", 1, "upstream"),
        BlacklistProvenanceRow("seedA", "seedA", 0, "seed"),
        BlacklistProvenanceRow("seedB", "seedB", 0, "seed"),
    )
    assert client.transfer_calls == ["seedA", "seedB"]
    assert client.batch_identity_calls == []
    assert result.known_wallet_expansion_prunes == 2
    assert [stats.known_wallet_expansion_prunes for stats in result.seed_stats] == [
        1,
        1,
    ]


@pytest.mark.asyncio
async def test_builder_prunes_known_seed_without_transfer_fetch(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["known_seed"])

    client = _FakeHeliusClient(
        transfer_pages={
            "known_seed": [
                [
                    _transfer(
                        direction="out",
                        counterparty="should_not_fetch",
                        amount_raw="2000000000",
                    )
                ]
            ]
        }
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-05-12-v1",
        max_hops=3,
        min_sol=Decimal("1.0"),
        skip_known_wallet_expansion=True,
    )

    result = await ScamBlacklistBuilder(
        client,
        config,
        known_wallets={"known_seed"},
    ).build_from_csv(seeds_path)

    assert result.blacklist_wallets == ("known_seed",)
    assert result.provenance_rows == (
        BlacklistProvenanceRow("known_seed", "known_seed", 0, "seed"),
    )
    assert client.transfer_calls == []
    assert result.known_wallet_expansion_prunes == 1
    assert result.seed_stats[0].known_wallet_expansion_prunes == 1


@pytest.mark.asyncio
async def test_builder_checkpoint_records_known_wallet_pruning_contract(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    checkpoint_path = tmp_path / "blacklist_checkpoint.json"
    _write_seed_csv(seeds_path, ["seedA"])

    client = _FakeHeliusClient(
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="known_wallet",
                        amount_raw="2000000000",
                    )
                ]
            ]
        }
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-05-12-v1",
        max_hops=3,
        min_sol=Decimal("1.0"),
        skip_known_wallet_expansion=True,
    )

    result = await ScamBlacklistBuilder(
        client,
        config,
        known_wallets={"known_wallet"},
    ).build_from_csv(
        seeds_path,
        runtime=ScamBlacklistRuntimeConfig(
            checkpoint_path=checkpoint_path,
            checkpoint_interval_seconds=1,
        ),
    )

    payload = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    assert payload["builder_config"]["skip_known_wallet_expansion"] is True
    assert payload["builder_config"]["known_wallets_count"] == 1
    assert payload["builder_config"]["known_wallets_hash"] == result.known_wallets_hash
    assert payload["known_wallet_expansion_prunes"] == 1
    assert payload["seed_stats"]["seedA"]["known_wallet_expansion_prunes"] == 1

    with pytest.raises(ValueError, match="Checkpoint traversal config"):
        await ScamBlacklistBuilder(
            _FakeHeliusClient(),
            config,
            known_wallets={"different_known_wallet"},
        ).build_from_csv(
            seeds_path,
            runtime=ScamBlacklistRuntimeConfig(resume_from=checkpoint_path),
        )


def test_load_known_wallets_merges_seed_shaped_csvs(tmp_path: Path) -> None:
    first_path = tmp_path / "known_1.csv"
    second_path = tmp_path / "known_2.csv"
    _write_seed_csv(first_path, ["walletA", "walletB"])
    second_path.write_text(
        "address,source\nwalletB,batch1\nwalletC,batch2\n",
        encoding="utf-8",
    )

    assert load_known_wallets((first_path, second_path)) == [
        "walletA",
        "walletB",
        "walletC",
    ]


@pytest.mark.asyncio
async def test_builder_fetch_side_wallet_edge_budget_short_circuits_pagination(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA"])

    client = _FakeHeliusClient(
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="child1",
                        amount_raw="2000000000",
                    ),
                    _transfer(
                        direction="out",
                        counterparty="child2",
                        amount_raw="2000000000",
                    ),
                ],
                [
                    _transfer(
                        direction="out",
                        counterparty="child3",
                        amount_raw="2000000000",
                    )
                ],
            ]
        }
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-04-25-v1",
        max_hops=1,
        min_sol=Decimal("1.0"),
        max_edges_per_wallet=2,
        max_transfer_pages=5,
    )

    result = await ScamBlacklistBuilder(client, config).build_from_csv(seeds_path)

    assert result.blacklist_wallets == ("child1", "child2", "seedA")
    assert client.transfer_calls.count("seedA") == 1
    assert result.pages_fetched == 1


@pytest.mark.asyncio
async def test_builder_reports_raw_qualifying_transfer_rows_before_collapse(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA"])

    client = _FakeHeliusClient(
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="same_wallet",
                        amount_raw="2000000000",
                    ),
                    _transfer(
                        direction="out",
                        counterparty="same_wallet",
                        amount_raw="3000000000",
                    ),
                ]
            ]
        }
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-04-25-v1",
        max_hops=1,
        min_sol=Decimal("1.0"),
    )

    result = await ScamBlacklistBuilder(client, config).build_from_csv(seeds_path)

    assert result.blacklist_wallets == ("same_wallet", "seedA")
    assert result.qualifying_sol_transfers == 2
    assert result.threshold_filtered_transfers == 0


@pytest.mark.asyncio
async def test_builder_tracks_threshold_and_non_sol_filtered_counts(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA"])

    client = _FakeHeliusClient(
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="dust_wallet",
                        amount_raw="500000000",
                    ),
                    _transfer(
                        direction="out",
                        counterparty="usdc_wallet",
                        amount_raw="1000000",
                        mint="EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
                        symbol="USDC",
                    ),
                    _transfer(
                        direction="out",
                        counterparty="good_wallet",
                        amount_raw="2000000000",
                    ),
                ]
            ]
        }
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-04-25-v1",
        max_hops=1,
        min_sol=Decimal("1.0"),
    )

    result = await ScamBlacklistBuilder(client, config).build_from_csv(seeds_path)

    assert result.blacklist_wallets == ("good_wallet", "seedA")
    assert result.threshold_filtered_transfers == 1
    assert result.non_sol_filtered_transfers == 1
    assert result.pages_fetched == 1


@pytest.mark.asyncio
async def test_builder_uses_selected_transfer_provider_and_records_metadata(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA"])
    provider = _FakeTransferProvider(
        backend="get-transfers-by-address",
        pages_by_wallet={
            "seedA": [
                _normalized_page(
                    [
                        _normalized_transfer(
                            direction="out",
                            counterparty="child1",
                            amount_raw="2000000000",
                        )
                    ]
                )
            ]
        },
    )
    client = _FakeHeliusClient()
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-05-11-v1",
        max_hops=1,
        min_sol=Decimal("1.0"),
        transfer_backend="get-transfers-by-address",
    )

    result = await ScamBlacklistBuilder(
        client,
        config,
        transfer_provider=provider,
    ).build_from_csv(seeds_path)

    assert result.blacklist_wallets == ("child1", "seedA")
    assert result.transfer_backend == "get-transfers-by-address"
    assert result.server_side_amount_filter_applied is True
    assert result.transfer_retention_window_days == 365
    assert result.transfer_query_filters == {
        "direction": "any",
        "mint": "So11111111111111111111111111111111111111111",
        "solMode": "merged",
        "commitment": "finalized",
        "sortOrder": "desc",
        "amount_gte": 1_000_000_000,
    }
    assert provider.calls == [
        {
            "wallet": "seedA",
            "limit": 100,
            "cursor": None,
            "min_lamports": 1_000_000_000,
            "direction": "any",
            "block_time_gte": None,
            "block_time_lt": None,
        }
    ]


@pytest.mark.asyncio
async def test_builder_checkpoint_records_transfer_backend_and_filters(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    checkpoint_path = tmp_path / "blacklist_checkpoint.json"
    _write_seed_csv(seeds_path, ["seedA"])
    provider = _FakeTransferProvider(
        backend="get-transfers-by-address",
        pages_by_wallet={"seedA": [_normalized_page([])]},
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-05-11-v1",
        max_hops=1,
        min_sol=Decimal("1.0"),
        transfer_backend="get-transfers-by-address",
    )

    await ScamBlacklistBuilder(
        _FakeHeliusClient(),
        config,
        transfer_provider=provider,
    ).build_from_csv(
        seeds_path,
        runtime=ScamBlacklistRuntimeConfig(
            checkpoint_path=checkpoint_path,
            checkpoint_interval_seconds=1,
        ),
    )

    payload = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    assert payload["builder_config"]["transfer_backend"] == "get-transfers-by-address"
    assert payload["builder_config"]["transfer_query_filters"] == (
        config.transfer_query_filters
    )
    assert payload["transfer_backend"] == "get-transfers-by-address"
    assert payload["server_side_amount_filter_applied"] is True
    assert payload["transfer_retention_window_days"] == 365


@pytest.mark.asyncio
async def test_builder_rejects_resume_with_different_transfer_backend(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    checkpoint_path = tmp_path / "blacklist_checkpoint.json"
    _write_seed_csv(seeds_path, ["seedA"])
    checkpoint_path.write_text(
        json.dumps(
            {
                "format_version": 1,
                "builder_config": {
                    "blacklist_version": "2026-05-11-v1",
                    "max_hops": 1,
                    "min_sol": "1.0",
                    "transfer_backend": "wallet-api",
                    "max_transfer_pages": 20,
                    "transfer_page_size": 100,
                    "transfer_query_filters": {},
                },
                "seed_wallets": ["seedA"],
                "current_seed_index": 0,
                "current_seed_wallet": "seedA",
                "current_seed_queue": [],
                "current_seed_visited_wallets": ["seedA"],
                "blacklist_wallets": ["seedA"],
                "provenance_rows": [
                    {
                        "wallet_address": "seedA",
                        "source_seed_wallet": "seedA",
                        "hop_distance": 0,
                        "propagation_direction": "seed",
                    }
                ],
                "run_status": "running",
            }
        ),
        encoding="utf-8",
    )
    provider = _FakeTransferProvider(
        backend="get-transfers-by-address",
        pages_by_wallet={},
    )

    with pytest.raises(ValueError, match="Checkpoint traversal config"):
        await ScamBlacklistBuilder(
            _FakeHeliusClient(),
            ScamBlacklistBuilderConfig(
                blacklist_version="2026-05-11-v1",
                max_hops=1,
                min_sol=Decimal("1.0"),
                transfer_backend="get-transfers-by-address",
            ),
            transfer_provider=provider,
        ).build_from_csv(
            seeds_path,
            runtime=ScamBlacklistRuntimeConfig(resume_from=checkpoint_path),
        )


@pytest.mark.asyncio
async def test_builder_stops_cleanly_at_safe_budget_boundary(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA"])

    client = _FakeHeliusClient(
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="child1",
                        amount_raw="2000000000",
                    ),
                    _transfer(
                        direction="out",
                        counterparty="child2",
                        amount_raw="2000000000",
                    ),
                ]
            ]
        }
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-04-25-v1",
        max_hops=2,
        min_sol=Decimal("1.0"),
        max_wallets_per_seed=2,
    )

    result = await ScamBlacklistBuilder(client, config).build_from_csv(seeds_path)

    assert result.run_status == "budget_exhausted"
    assert result.budget_stop is not None
    assert result.budget_stop.budget_name == "max_wallets_per_seed"
    assert result.budget_stop.observed == 3
    assert result.blacklist_wallets == ("child1", "child2", "seedA")


@pytest.mark.asyncio
async def test_builder_resume_from_checkpoint_continues_partial_run(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    checkpoint_path = tmp_path / "blacklist_checkpoint.json"
    _write_seed_csv(seeds_path, ["seedA"])

    client = _FakeHeliusClient(
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="child1",
                        amount_raw="2000000000",
                    ),
                    _transfer(
                        direction="out",
                        counterparty="child2",
                        amount_raw="2000000000",
                    ),
                ]
            ],
            "child1": [
                [
                    _transfer(
                        direction="out",
                        counterparty="leaf1",
                        amount_raw="2000000000",
                    )
                ]
            ],
            "child2": [
                [
                    _transfer(
                        direction="out",
                        counterparty="leaf2",
                        amount_raw="2000000000",
                    )
                ]
            ],
        }
    )
    partial_config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-04-25-v1",
        max_hops=2,
        min_sol=Decimal("1.0"),
        max_wallets_per_seed=2,
    )
    partial_runtime = ScamBlacklistRuntimeConfig(
        checkpoint_path=checkpoint_path,
        checkpoint_interval_seconds=1,
    )

    partial_result = await ScamBlacklistBuilder(
        client,
        partial_config,
    ).build_from_csv(seeds_path, runtime=partial_runtime)

    assert partial_result.run_status == "budget_exhausted"
    assert checkpoint_path.is_file()

    resumed_client = _FakeHeliusClient(
        transfer_pages=client.transfer_pages,
    )
    resumed_config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-04-25-v1",
        max_hops=2,
        min_sol=Decimal("1.0"),
    )
    resumed_runtime = ScamBlacklistRuntimeConfig(
        resume_from=checkpoint_path,
        checkpoint_interval_seconds=1,
    )

    resumed_result = await ScamBlacklistBuilder(
        resumed_client,
        resumed_config,
    ).build_from_csv(seeds_path, runtime=resumed_runtime)

    assert resumed_result.run_status == "completed"
    assert resumed_result.resumed_from_checkpoint is True
    assert resumed_result.blacklist_wallets == (
        "child1",
        "child2",
        "leaf1",
        "leaf2",
        "seedA",
    )


@pytest.mark.asyncio
async def test_builder_forces_checkpoint_flush_on_keyboard_interrupt(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    checkpoint_path = tmp_path / "blacklist_checkpoint.json"
    _write_seed_csv(seeds_path, ["seedA"])

    interrupting_client = _FakeHeliusClient(
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="child1",
                        amount_raw="2000000000",
                    )
                ]
            ]
        },
        transfer_errors={"child1": KeyboardInterrupt()},
    )
    runtime = ScamBlacklistRuntimeConfig(
        checkpoint_path=checkpoint_path,
        checkpoint_interval_seconds=3600,
    )

    with pytest.raises(KeyboardInterrupt):
        await ScamBlacklistBuilder(
            interrupting_client,
            ScamBlacklistBuilderConfig(
                blacklist_version="2026-04-25-v1",
                max_hops=2,
                min_sol=Decimal("1.0"),
            ),
        ).build_from_csv(seeds_path, runtime=runtime)

    assert checkpoint_path.is_file()

    resumed_client = _FakeHeliusClient(
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="child1",
                        amount_raw="2000000000",
                    )
                ]
            ],
            "child1": [
                [
                    _transfer(
                        direction="out",
                        counterparty="leaf1",
                        amount_raw="2000000000",
                    )
                ]
            ],
        }
    )
    resumed_result = await ScamBlacklistBuilder(
        resumed_client,
        ScamBlacklistBuilderConfig(
            blacklist_version="2026-04-25-v1",
            max_hops=2,
            min_sol=Decimal("1.0"),
        ),
    ).build_from_csv(
        seeds_path,
        runtime=ScamBlacklistRuntimeConfig(
            resume_from=checkpoint_path,
            checkpoint_interval_seconds=1,
        ),
    )

    assert resumed_result.run_status == "completed"
    assert resumed_result.blacklist_wallets == ("child1", "leaf1", "seedA")


@pytest.mark.asyncio
async def test_builder_skips_wallet_transfer_fetch_failures_and_continues(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA"])

    client = _FakeHeliusClient(
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="bad_wallet",
                        amount_raw="2000000000",
                    ),
                    _transfer(
                        direction="out",
                        counterparty="good_wallet",
                        amount_raw="2000000000",
                    ),
                ]
            ],
            "good_wallet": [
                [
                    _transfer(
                        direction="out",
                        counterparty="leaf1",
                        amount_raw="2000000000",
                    )
                ]
            ],
        },
        transfer_errors={"bad_wallet": RuntimeError("502 Bad Gateway")},
    )

    result = await ScamBlacklistBuilder(
        client,
        ScamBlacklistBuilderConfig(
            blacklist_version="2026-04-25-v1",
            max_hops=2,
            min_sol=Decimal("1.0"),
        ),
    ).build_from_csv(seeds_path)

    assert result.run_status == "completed"
    assert result.transfer_fetch_failures == 1
    assert result.blacklist_wallets == ("bad_wallet", "good_wallet", "leaf1", "seedA")
    assert result.seed_stats[0].transfer_fetch_failures == 1
    assert client.transfer_calls == ["seedA", "bad_wallet", "good_wallet"]


@pytest.mark.asyncio
async def test_builder_resume_restores_skipped_transfer_wallets_from_checkpoint(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    checkpoint_path = tmp_path / "blacklist_checkpoint.json"
    _write_seed_csv(seeds_path, ["seedA"])
    checkpoint_path.write_text(
        json.dumps(
            {
                "format_version": 1,
                "builder_config": {
                    "blacklist_version": "2026-04-25-v1",
                    "max_hops": 2,
                    "min_sol": "1.0",
                    "max_transfer_pages": 20,
                    "transfer_page_size": 100,
                },
                "seed_wallets": ["seedA"],
                "current_seed_index": 0,
                "current_seed_wallet": "seedA",
                "current_seed_queue": [
                    {"wallet_address": "bad_wallet", "hop_distance": 1},
                    {"wallet_address": "good_wallet", "hop_distance": 1},
                ],
                "current_seed_visited_wallets": [
                    "seedA",
                    "bad_wallet",
                    "good_wallet",
                ],
                "blacklist_wallets": ["seedA", "bad_wallet", "good_wallet"],
                "provenance_rows": [
                    {
                        "wallet_address": "seedA",
                        "source_seed_wallet": "seedA",
                        "hop_distance": 0,
                        "propagation_direction": "seed",
                    },
                    {
                        "wallet_address": "bad_wallet",
                        "source_seed_wallet": "seedA",
                        "hop_distance": 1,
                        "propagation_direction": "downstream",
                    },
                    {
                        "wallet_address": "good_wallet",
                        "source_seed_wallet": "seedA",
                        "hop_distance": 1,
                        "propagation_direction": "downstream",
                    },
                ],
                "exchange_wallets_seen": [],
                "exchange_terminations": 0,
                "transfers_examined": 2,
                "qualifying_sol_transfers": 2,
                "threshold_filtered_transfers": 0,
                "non_sol_filtered_transfers": 0,
                "invalid_filtered_transfers": 0,
                "pages_fetched": 1,
                "edges_trimmed_by_wallet_cap": 0,
                "transfer_fetch_failures": 1,
                "seed_stats": {
                    "seedA": {
                        "blacklist_wallets": 3,
                        "exchange_terminations": 0,
                        "transfers_examined": 2,
                        "qualifying_sol_transfers": 2,
                        "threshold_filtered_transfers": 0,
                        "non_sol_filtered_transfers": 0,
                        "invalid_filtered_transfers": 0,
                        "pages_fetched": 1,
                        "max_queue_depth": 2,
                        "edges_trimmed_by_wallet_cap": 0,
                        "transfer_fetch_failures": 1,
                    }
                },
                "hop_growth": {
                    "1": {
                        "discovered_wallets": 2,
                        "exchange_terminations": 0,
                    }
                },
                "run_status": "running",
                "budget_stop": None,
                "checkpoints_written": 1,
                "resumed_from_checkpoint": False,
                "skipped_transfer_wallets": ["bad_wallet"],
                "identity_cache": {},
            }
        ),
        encoding="utf-8",
    )

    resumed_client = _FakeHeliusClient(
        transfer_pages={
            "good_wallet": [
                [
                    _transfer(
                        direction="out",
                        counterparty="leaf1",
                        amount_raw="2000000000",
                    )
                ]
            ]
        },
        transfer_errors={"bad_wallet": RuntimeError("should not be called")},
    )

    resumed_result = await ScamBlacklistBuilder(
        resumed_client,
        ScamBlacklistBuilderConfig(
            blacklist_version="2026-04-25-v1",
            max_hops=2,
            min_sol=Decimal("1.0"),
        ),
    ).build_from_csv(
        seeds_path,
        runtime=ScamBlacklistRuntimeConfig(
            resume_from=checkpoint_path,
            checkpoint_interval_seconds=1,
        ),
    )

    assert resumed_result.run_status == "completed"
    assert resumed_result.resumed_from_checkpoint is True
    assert resumed_result.transfer_fetch_failures == 1
    assert resumed_result.blacklist_wallets == (
        "bad_wallet",
        "good_wallet",
        "leaf1",
        "seedA",
    )
    assert resumed_client.transfer_calls == ["good_wallet"]


@pytest.mark.asyncio
async def test_builder_resume_dedupes_checkpoint_transfer_edge_rows(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    checkpoint_path = tmp_path / "blacklist_checkpoint.json"
    _write_seed_csv(seeds_path, ["seedA"])
    edge_payload = {
        "source_seed_wallet": "seedA",
        "expanded_wallet": "seedA",
        "expanded_wallet_hop": 0,
        "counterparty_wallet": "walletB",
        "counterparty_hop": 1,
        "propagation_direction": "downstream",
        "transfer_direction_relative_to_expanded_wallet": "out",
        "funds_from_wallet": "seedA",
        "funds_to_wallet": "walletB",
        "amount_raw": "2000000000",
        "decimals": 9,
        "mint": "So11111111111111111111111111111111111111112",
        "signature": "sig-walletB",
        "slot": 123,
        "timestamp": 1700000000,
        "backend": "wallet-api",
        "edge_status": "expanded",
        "counterparty_exchange": False,
    }
    checkpoint_path.write_text(
        json.dumps(
            {
                "format_version": 1,
                "builder_config": {
                    "blacklist_version": "2026-04-25-v1",
                    "max_hops": 1,
                    "min_sol": "1.0",
                    "transfer_backend": "wallet-api",
                    "max_transfer_pages": 20,
                    "transfer_page_size": 100,
                    "transfer_query_filters": {},
                },
                "seed_wallets": ["seedA"],
                "current_seed_index": 1,
                "current_seed_wallet": None,
                "current_seed_queue": [],
                "current_seed_visited_wallets": [],
                "blacklist_wallets": ["seedA", "walletB"],
                "provenance_rows": [
                    {
                        "wallet_address": "seedA",
                        "source_seed_wallet": "seedA",
                        "hop_distance": 0,
                        "propagation_direction": "seed",
                    },
                    {
                        "wallet_address": "walletB",
                        "source_seed_wallet": "seedA",
                        "hop_distance": 1,
                        "propagation_direction": "downstream",
                    },
                ],
                "transfer_edge_rows": [edge_payload, edge_payload],
                "exchange_wallets_seen": [],
                "exchange_terminations": 0,
                "transfers_examined": 1,
                "qualifying_sol_transfers": 1,
                "threshold_filtered_transfers": 0,
                "non_sol_filtered_transfers": 0,
                "invalid_filtered_transfers": 0,
                "pages_fetched": 1,
                "edges_trimmed_by_wallet_cap": 0,
                "transfer_fetch_failures": 0,
                "seed_stats": {
                    "seedA": {
                        "blacklist_wallets": 2,
                        "exchange_terminations": 0,
                        "transfers_examined": 1,
                        "qualifying_sol_transfers": 1,
                        "threshold_filtered_transfers": 0,
                        "non_sol_filtered_transfers": 0,
                        "invalid_filtered_transfers": 0,
                        "pages_fetched": 1,
                        "max_queue_depth": 1,
                        "edges_trimmed_by_wallet_cap": 0,
                        "transfer_fetch_failures": 0,
                    }
                },
                "hop_growth": {"1": {"discovered_wallets": 1}},
                "run_status": "running",
                "budget_stop": None,
                "checkpoints_written": 1,
                "resumed_from_checkpoint": False,
                "skipped_transfer_wallets": [],
                "identity_cache": {},
            }
        ),
        encoding="utf-8",
    )

    resumed_result = await ScamBlacklistBuilder(
        _FakeHeliusClient(),
        ScamBlacklistBuilderConfig(
            blacklist_version="2026-04-25-v1",
            max_hops=1,
            min_sol=Decimal("1.0"),
        ),
    ).build_from_csv(
        seeds_path,
        runtime=ScamBlacklistRuntimeConfig(
            resume_from=checkpoint_path,
            checkpoint_interval_seconds=1,
        ),
    )

    assert resumed_result.transfer_edge_rows == (
        BlacklistTransferEdgeRow(
            source_seed_wallet="seedA",
            expanded_wallet="seedA",
            expanded_wallet_hop=0,
            counterparty_wallet="walletB",
            counterparty_hop=1,
            propagation_direction="downstream",
            transfer_direction_relative_to_expanded_wallet="out",
            funds_from_wallet="seedA",
            funds_to_wallet="walletB",
            amount_raw="2000000000",
            decimals=9,
            mint="So11111111111111111111111111111111111111112",
            signature="sig-walletB",
            slot=123,
            timestamp=1700000000,
            backend="wallet-api",
            edge_status="expanded",
            counterparty_exchange=False,
        ),
    )


@pytest.mark.asyncio
async def test_builder_resume_restores_identity_cache_from_checkpoint(
    tmp_path: Path,
) -> None:
    seeds_path = tmp_path / "seeds.csv"
    checkpoint_path = tmp_path / "blacklist_checkpoint.json"
    _write_seed_csv(seeds_path, ["seedA", "seedB"])

    identities: dict[str, dict[str, object] | None] = {
        "exchange_wallet": {
            "address": "exchange_wallet",
            "type": "exchange",
            "category": "Centralized Exchange",
        }
    }
    transfer_pages = {
        "seedA": [
            [
                _transfer(
                    direction="out",
                    counterparty="exchange_wallet",
                    amount_raw="2000000000",
                )
            ]
        ],
        "seedB": [
            [
                _transfer(
                    direction="out",
                    counterparty="exchange_wallet",
                    amount_raw="2000000000",
                )
            ]
        ],
    }
    partial_client = _FakeHeliusClient(
        identities=identities,
        transfer_pages=transfer_pages,
    )
    partial_config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-04-25-v1",
        max_hops=1,
        min_sol=Decimal("1.0"),
        max_total_wallets=1,
    )
    partial_runtime = ScamBlacklistRuntimeConfig(
        checkpoint_path=checkpoint_path,
        checkpoint_interval_seconds=1,
    )

    partial_result = await ScamBlacklistBuilder(
        partial_client,
        partial_config,
    ).build_from_csv(seeds_path, runtime=partial_runtime)

    assert partial_result.run_status == "budget_exhausted"
    assert partial_client.batch_identity_calls == [("exchange_wallet",)]
    assert checkpoint_path.is_file()

    resumed_client = _FakeHeliusClient(
        identities=identities,
        transfer_pages=transfer_pages,
    )
    resumed_config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-04-25-v1",
        max_hops=1,
        min_sol=Decimal("1.0"),
    )
    resumed_runtime = ScamBlacklistRuntimeConfig(
        resume_from=checkpoint_path,
        checkpoint_interval_seconds=1,
    )

    resumed_result = await ScamBlacklistBuilder(
        resumed_client,
        resumed_config,
    ).build_from_csv(seeds_path, runtime=resumed_runtime)

    assert resumed_result.run_status == "completed"
    assert resumed_result.resumed_from_checkpoint is True
    assert resumed_result.exchange_terminations == 2
    assert resumed_client.batch_identity_calls == []


@pytest.mark.asyncio
async def test_runner_skips_db_write_for_partial_build(tmp_path: Path) -> None:
    seeds_path = tmp_path / "seeds.csv"
    _write_seed_csv(seeds_path, ["seedA"])

    client = _FakeHeliusClient(
        transfer_pages={
            "seedA": [
                [
                    _transfer(
                        direction="out",
                        counterparty="child1",
                        amount_raw="2000000000",
                    ),
                    _transfer(
                        direction="out",
                        counterparty="child2",
                        amount_raw="2000000000",
                    ),
                ]
            ]
        }
    )
    config = ScamBlacklistBuilderConfig(
        blacklist_version="2026-04-25-v1",
        max_hops=1,
        min_sol=Decimal("1.0"),
        max_wallets_per_seed=2,
    )
    builder = ScamBlacklistBuilder(client, config)
    storage = _FakeStorage()
    runner = ScamBlacklistRunner(builder, storage=storage)

    result = await runner.run(
        seeds_path=seeds_path,
        dry_run=False,
        replace_version=False,
    )

    assert result.wrote_to_db is False
    assert result.db_write_skipped_reason == "partial_build"
    assert storage.calls == []


def test_cli_default_cex_wallets_path_exists() -> None:
    assert DEFAULT_CEX_WALLETS_PATH.is_file()
