"""CLI entrypoint for the offline scam blacklist builder."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import nullcontext
import csv
import json
import os
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

from helios.config import AppConfig
from helios.database.core import DbCore
from helios.providers.helius_client import (
    HeliusClient,
    HeliusConfig,
    RateLimitConfig,
)
from helios.scam_gate.blacklist_builder import (
    BlacklistBuildResult,
    BlacklistRunResult,
    BlacklistBudgetStop,
    BlacklistProgressSnapshot,
    BlacklistProvenanceRow,
    BlacklistTransferEdgeRow,
    ScamBlacklistBuilder,
    ScamBlacklistBuilderConfig,
    ScamBlacklistRuntimeConfig,
    ScamBlacklistRunner,
    cast_propagation_direction,
    cast_transfer_direction_relative_to_expanded_wallet,
    cast_transfer_edge_propagation_direction,
    cast_transfer_edge_status,
    load_known_wallets,
    load_static_exchange_wallets,
)
from helios.scam_gate.console_monitor import BlacklistConsoleMonitor
from helios.scam_gate.storage import (
    BlacklistVersionConflictError,
    ScamBlacklistStorage,
)
from helios.scam_gate.transfer_providers import (
    TRANSFER_BACKENDS,
    TransferBackend,
    build_transfer_provider,
    parse_transfer_backend,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TRACKED_CEX_WALLETS_PATH = REPO_ROOT / "config" / "cex_hot_wallets.toml"
DEFAULT_LOCAL_CEX_WALLETS_PATH = REPO_ROOT / "dev" / "local" / "cex_hot_wallets.toml"
DEFAULT_CEX_WALLETS_PATH = DEFAULT_TRACKED_CEX_WALLETS_PATH
# Heuristic operator default from the April 29, 2026 live probe loop:
# 15 wallet-api RPS stayed clean alongside a concurrently running pipeline
# while remaining in the same rough timing band for a narrow 35-hop seed.
DEFAULT_BLACKLIST_WALLET_API_RPS = 15
DEFAULT_BLACKLIST_TRANSFER_BACKEND: TransferBackend = "get-transfers-by-address"
SERVING_EXPORT_FILENAME = "scam_blacklist_serving.csv"
PROVENANCE_EXPORT_FILENAME = "scam_blacklist_provenance.csv"
TRANSFER_EDGES_EXPORT_FILENAME = "scam_blacklist_transfer_edges.csv"


def _decimal_value(raw: str) -> Decimal:
    """Parse a decimal CLI value."""
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError(f"Invalid decimal value: {raw}") from exc
    if value <= 0:
        raise argparse.ArgumentTypeError("Value must be > 0")
    return value


def _positive_int_value(raw: str) -> int:
    """Parse a positive integer CLI value."""
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Invalid integer value: {raw}") from exc
    if value <= 0:
        raise argparse.ArgumentTypeError("Value must be > 0")
    return value


def _transfer_backend_value(raw: str) -> TransferBackend:
    """Parse a transfer backend CLI value."""
    try:
        return parse_transfer_backend(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _build_rate_limit_config(args: argparse.Namespace) -> RateLimitConfig:
    """Return the per-run Helius rate-limit config for blacklist builds."""
    rate_limits = RateLimitConfig()
    if args.rpc_rps is not None:
        rate_limits.requests_per_second = args.rpc_rps
        rate_limits.burst_size = args.rpc_rps
    rate_limits.enhanced_api_credits_per_second = args.wallet_api_rps
    return rate_limits


def _build_helius_config(
    *,
    api_key: str,
    app_config: AppConfig | None,
    rate_limits: RateLimitConfig | None,
) -> HeliusConfig:
    """Return the Helius client config for one blacklist-builder run."""
    if app_config is None:
        return HeliusConfig(api_key=api_key, rate_limits=rate_limits)

    return HeliusConfig(
        api_key=api_key,
        rpc_url=app_config.HELIUS_RPC_URL,
        wss_url=app_config.HELIUS_WSS_URL,
        enhanced_api_base=app_config.HELIUS_ENHANCED_API_BASE,
        rate_limits=rate_limits,
    )


def _write_atomic_csv(
    path: Path,
    *,
    header: tuple[str, ...],
    rows: list[tuple[object, ...]],
) -> None:
    """Write one CSV atomically so readers never see a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with temp_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
    os.replace(temp_path, path)


def _optional_csv_value(value: object) -> str | None:
    """Return a stripped optional CSV value."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_csv_int(value: object) -> int | None:
    """Return a parsed optional integer for CSV exports."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return int(text)


def _write_blacklist_csv_exports(
    *,
    export_dir: Path,
    blacklist_version: str,
    memberships: tuple[str, ...],
    provenance_rows: tuple[BlacklistProvenanceRow, ...],
    transfer_edge_rows: tuple[BlacklistTransferEdgeRow, ...],
) -> tuple[Path, Path, Path]:
    """Write serving, provenance, and transfer-edge CSV exports."""
    serving_path = export_dir / SERVING_EXPORT_FILENAME
    provenance_path = export_dir / PROVENANCE_EXPORT_FILENAME
    transfer_edges_path = export_dir / TRANSFER_EDGES_EXPORT_FILENAME
    _write_atomic_csv(
        serving_path,
        header=("wallet_address", "blacklist_version"),
        rows=[(wallet_address, blacklist_version) for wallet_address in memberships],
    )
    _write_atomic_csv(
        provenance_path,
        header=(
            "wallet_address",
            "source_seed_wallet",
            "hop_distance",
            "propagation_direction",
            "blacklist_version",
        ),
        rows=[
            (
                row.wallet_address,
                row.source_seed_wallet,
                row.hop_distance,
                row.propagation_direction,
                blacklist_version,
            )
            for row in provenance_rows
        ],
    )
    _write_atomic_csv(
        transfer_edges_path,
        header=(
            "blacklist_version",
            "source_seed_wallet",
            "expanded_wallet",
            "expanded_wallet_hop",
            "counterparty_wallet",
            "counterparty_hop",
            "propagation_direction",
            "transfer_direction_relative_to_expanded_wallet",
            "funds_from_wallet",
            "funds_to_wallet",
            "amount_raw",
            "decimals",
            "mint",
            "signature",
            "slot",
            "timestamp",
            "backend",
            "edge_status",
            "counterparty_exchange",
        ),
        rows=[
            (
                blacklist_version,
                row.source_seed_wallet,
                row.expanded_wallet,
                row.expanded_wallet_hop,
                row.counterparty_wallet,
                row.counterparty_hop,
                row.propagation_direction,
                row.transfer_direction_relative_to_expanded_wallet,
                row.funds_from_wallet,
                row.funds_to_wallet,
                row.amount_raw,
                row.decimals,
                row.mint,
                row.signature or "",
                row.slot if row.slot is not None else "",
                row.timestamp if row.timestamp is not None else "",
                row.backend,
                row.edge_status,
                row.counterparty_exchange,
            )
            for row in transfer_edge_rows
        ],
    )
    return serving_path, provenance_path, transfer_edges_path


def _write_blacklist_csv_exports_from_build_result(
    *,
    export_dir: Path,
    build_result: BlacklistBuildResult,
) -> tuple[Path, Path, Path]:
    """Write CSV exports from the finalized build result."""
    return _write_blacklist_csv_exports(
        export_dir=export_dir,
        blacklist_version=build_result.blacklist_version,
        memberships=build_result.blacklist_wallets,
        provenance_rows=build_result.provenance_rows,
        transfer_edge_rows=build_result.transfer_edge_rows,
    )


def _write_blacklist_csv_exports_from_checkpoint(
    *,
    export_dir: Path,
    checkpoint_path: Path,
) -> tuple[Path, Path, Path]:
    """Write CSV exports from one on-disk checkpoint payload."""
    payload = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    builder_config = payload.get("builder_config")
    if not isinstance(builder_config, dict):
        raise ValueError(f"Checkpoint missing builder_config: {checkpoint_path}")
    blacklist_version = builder_config.get("blacklist_version")
    if not isinstance(blacklist_version, str) or not blacklist_version.strip():
        raise ValueError(f"Checkpoint missing blacklist_version: {checkpoint_path}")

    memberships = tuple(
        str(wallet).strip()
        for wallet in payload.get("blacklist_wallets", [])
        if str(wallet).strip()
    )

    parsed_provenance_rows: list[BlacklistProvenanceRow] = []
    for item in payload.get("provenance_rows", []):
        if not isinstance(item, dict):
            continue
        wallet_address = str(item.get("wallet_address", "")).strip()
        source_seed_wallet = str(item.get("source_seed_wallet", "")).strip()
        propagation_direction = str(item.get("propagation_direction", "")).strip()
        if not wallet_address or not source_seed_wallet or not propagation_direction:
            continue
        parsed_provenance_rows.append(
            BlacklistProvenanceRow(
                wallet_address=wallet_address,
                source_seed_wallet=source_seed_wallet,
                hop_distance=int(item.get("hop_distance", 0)),
                propagation_direction=cast_propagation_direction(propagation_direction),
            )
        )

    parsed_transfer_edge_rows: list[BlacklistTransferEdgeRow] = []
    for item in payload.get("transfer_edge_rows", []):
        if not isinstance(item, dict):
            continue
        parsed_transfer_edge_rows.append(
            BlacklistTransferEdgeRow(
                source_seed_wallet=str(item.get("source_seed_wallet", "")).strip(),
                expanded_wallet=str(item.get("expanded_wallet", "")).strip(),
                expanded_wallet_hop=int(item.get("expanded_wallet_hop", 0)),
                counterparty_wallet=str(item.get("counterparty_wallet", "")).strip(),
                counterparty_hop=int(item.get("counterparty_hop", 0)),
                propagation_direction=cast_transfer_edge_propagation_direction(
                    item.get("propagation_direction")
                ),
                transfer_direction_relative_to_expanded_wallet=(
                    cast_transfer_direction_relative_to_expanded_wallet(
                        item.get("transfer_direction_relative_to_expanded_wallet")
                    )
                ),
                funds_from_wallet=str(item.get("funds_from_wallet", "")).strip(),
                funds_to_wallet=str(item.get("funds_to_wallet", "")).strip(),
                amount_raw=str(item.get("amount_raw", "")).strip(),
                decimals=int(item.get("decimals", 0)),
                mint=str(item.get("mint", "")).strip(),
                signature=_optional_csv_value(item.get("signature")),
                slot=_optional_csv_int(item.get("slot")),
                timestamp=_optional_csv_int(item.get("timestamp")),
                backend=parse_transfer_backend(str(item.get("backend", "wallet-api"))),
                edge_status=cast_transfer_edge_status(item.get("edge_status")),
                counterparty_exchange=bool(item.get("counterparty_exchange", False)),
            )
        )

    return _write_blacklist_csv_exports(
        export_dir=export_dir,
        blacklist_version=blacklist_version,
        memberships=memberships,
        provenance_rows=tuple(parsed_provenance_rows),
        transfer_edge_rows=tuple(parsed_transfer_edge_rows),
    )


class _CheckpointCsvSnapshotExporter:
    """Best-effort exporter that refreshes CSV snapshots from checkpoints."""

    def __init__(self, output_dir: Path | None) -> None:
        self._output_dir = output_dir
        self._last_exported_checkpoint: tuple[str, int] | None = None

    def update_from_snapshot(self, snapshot: BlacklistProgressSnapshot) -> None:
        """Refresh CSV exports from the latest checkpoint when available."""
        if self._output_dir is None or snapshot.event != "checkpoint_written":
            return
        checkpoint_path = snapshot.checkpoint_path
        if checkpoint_path is None or not checkpoint_path.strip():
            return
        export_key = (checkpoint_path, snapshot.checkpoints_written)
        if export_key == self._last_exported_checkpoint:
            return
        _write_blacklist_csv_exports_from_checkpoint(
            export_dir=self._output_dir,
            checkpoint_path=Path(checkpoint_path),
        )
        self._last_exported_checkpoint = export_key

    def write_final(
        self,
        result: BlacklistRunResult,
    ) -> tuple[Path, Path, Path] | None:
        """Write the final CSV exports from the returned build result."""
        if self._output_dir is None:
            return None
        return _write_blacklist_csv_exports_from_build_result(
            export_dir=self._output_dir,
            build_result=result.build_result,
        )


def build_argument_parser() -> argparse.ArgumentParser:
    """Return the CLI argument parser."""
    default_transfer_backend = _transfer_backend_value(
        os.getenv("SCAM_BLACKLIST_TRANSFER_BACKEND", DEFAULT_BLACKLIST_TRANSFER_BACKEND)
    )
    parser = argparse.ArgumentParser(
        description="Build a versioned scam blacklist from seed wallets."
    )
    parser.add_argument(
        "--seeds",
        type=Path,
        required=True,
        help="Path to the seed-wallet CSV file.",
    )
    parser.add_argument(
        "--version",
        required=True,
        help="Blacklist version tag to write into the DB.",
    )
    parser.add_argument(
        "--max-hops",
        type=int,
        default=25,
        help="Maximum number of transfer hops to follow from each seed.",
    )
    parser.add_argument(
        "--min-sol",
        type=_decimal_value,
        default=Decimal("1.0"),
        help="Minimum SOL transfer threshold for propagation.",
    )
    parser.add_argument(
        "--cex-wallets",
        type=Path,
        action="append",
        default=None,
        help=(
            "Path to a static exchange-wallet TOML file. Repeat to merge multiple "
            "files. Defaults to the checked-in fallback list plus the local "
            "generated snapshot when present."
        ),
    )
    parser.add_argument(
        "--db-url",
        default=None,
        help="Optional DB URL override. Defaults to AppConfig().DATABASE_URL.",
    )
    parser.add_argument(
        "--api-key",
        default="",
        help="Optional Helius API key override for dry-run/local use.",
    )
    parser.add_argument(
        "--wallet-api-rps",
        type=_positive_int_value,
        default=DEFAULT_BLACKLIST_WALLET_API_RPS,
        help=(
            "Optional cap for Helius Wallet/Enhanced API requests per second. "
            "For getTransfersByAddress runs, historical transfer pages are paced "
            "by --rpc-rps while identity calls still use this cap. Useful for "
            "smoothing deep traversals and avoiding bursty "
            f"429s. Defaults to {DEFAULT_BLACKLIST_WALLET_API_RPS}."
        ),
    )
    parser.add_argument(
        "--rpc-rps",
        type=_positive_int_value,
        default=None,
        help=(
            "Optional cap for Helius RPC requests per second for this run. This "
            "paces getTransfersByAddress transfer pages when that backend is used."
        ),
    )
    parser.add_argument(
        "--transfer-backend",
        type=_transfer_backend_value,
        choices=TRANSFER_BACKENDS,
        default=default_transfer_backend,
        help=(
            "Transfer-history backend for graph expansion. Defaults to "
            f"{DEFAULT_BLACKLIST_TRANSFER_BACKEND}; override with "
            "SCAM_BLACKLIST_TRANSFER_BACKEND. Use wallet-api for older historical "
            "rebuilds outside getTransfersByAddress one-year retention."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Build the blacklist without writing to the database.",
    )
    parser.add_argument(
        "--replace-version",
        action="store_true",
        help="Delete and rebuild the target version transactionally.",
    )
    parser.add_argument(
        "--max-transfer-pages",
        type=int,
        default=20,
        help="Maximum wallet-transfer pages to fetch per wallet.",
    )
    parser.add_argument(
        "--transfer-page-size",
        type=int,
        default=100,
        help="Wallet-transfer page size (1-100).",
    )
    parser.add_argument(
        "--checkpoint-path",
        type=Path,
        default=None,
        help="Optional checkpoint file to update periodically during long runs.",
    )
    parser.add_argument(
        "--resume-from",
        type=Path,
        default=None,
        help="Optional checkpoint file to resume from.",
    )
    parser.add_argument(
        "--checkpoint-interval-seconds",
        type=_positive_int_value,
        default=30,
        help="Checkpoint write cadence in seconds when checkpointing is enabled.",
    )
    parser.add_argument(
        "--csv-output-dir",
        type=Path,
        default=None,
        help=(
            "Optional directory for local CSV snapshots. Writes "
            f"`{SERVING_EXPORT_FILENAME}`, `{PROVENANCE_EXPORT_FILENAME}`, and "
            f"`{TRANSFER_EDGES_EXPORT_FILENAME}` "
            "whenever a checkpoint is written when checkpointing is enabled, "
            "and always writes a final snapshot from the returned build result."
        ),
    )
    parser.add_argument(
        "--max-total-wallets",
        type=_positive_int_value,
        default=None,
        help=(
            "Optional safe-boundary stop for total blacklist wallet count. "
            "Checked after each wallet finishes processing; pair with "
            "--max-edges-per-wallet for tighter ceilings."
        ),
    )
    parser.add_argument(
        "--max-wallets-per-seed",
        type=_positive_int_value,
        default=None,
        help=(
            "Optional safe-boundary stop for one seed's blacklist wallet count. "
            "Checked after each wallet finishes processing; pair with "
            "--max-edges-per-wallet for tighter ceilings."
        ),
    )
    parser.add_argument(
        "--max-edges-per-wallet",
        type=_positive_int_value,
        default=None,
        help=(
            "Optional cap on qualifying counterparties to follow from a single "
            "wallet. Excess edges are dropped deterministically."
        ),
    )
    parser.add_argument(
        "--known-wallets-csv",
        type=Path,
        action="append",
        default=None,
        help=(
            "CSV containing already-known blacklist wallets to record for "
            "provenance but not expand. Repeat to merge multiple files. Must be "
            "paired with --skip-known-wallet-expansion."
        ),
    )
    parser.add_argument(
        "--skip-known-wallet-expansion",
        action="store_true",
        help=(
            "When traversal reaches a wallet loaded from --known-wallets-csv, "
            "record membership/provenance and prune deeper transfer expansion."
        ),
    )
    parser.add_argument(
        "--no-progress",
        action="store_true",
        help="Disable live console progress monitoring for the run.",
    )
    return parser


async def _run_builder(args: argparse.Namespace) -> int:
    """Execute the blacklist-builder CLI."""
    app_config: AppConfig | None = None
    if not args.dry_run or not args.api_key:
        app_config = AppConfig()

    api_key = args.api_key or (
        app_config.HELIUS_API_KEY if app_config and app_config.HELIUS_API_KEY else ""
    )
    if not api_key:
        raise RuntimeError("Helius API key is required via --api-key or AppConfig")

    cex_wallet_paths = _resolve_cex_wallet_paths(args.cex_wallets)
    cex_wallets = load_static_exchange_wallets(cex_wallet_paths)
    if args.known_wallets_csv and not args.skip_known_wallet_expansion:
        raise ValueError("--known-wallets-csv requires --skip-known-wallet-expansion")
    if args.skip_known_wallet_expansion and not args.known_wallets_csv:
        raise ValueError("--skip-known-wallet-expansion requires --known-wallets-csv")
    known_wallets = load_known_wallets(args.known_wallets_csv or ())
    builder_config = ScamBlacklistBuilderConfig(
        blacklist_version=args.version,
        max_hops=args.max_hops,
        min_sol=args.min_sol,
        transfer_backend=args.transfer_backend,
        max_transfer_pages=args.max_transfer_pages,
        transfer_page_size=args.transfer_page_size,
        max_total_wallets=args.max_total_wallets,
        max_wallets_per_seed=args.max_wallets_per_seed,
        max_edges_per_wallet=args.max_edges_per_wallet,
        skip_known_wallet_expansion=bool(args.skip_known_wallet_expansion),
    )

    db_core: DbCore | None = None
    storage: ScamBlacklistStorage | None = None
    if not args.dry_run:
        if app_config is None:
            app_config = AppConfig()
        db_url = args.db_url or app_config.DATABASE_URL
        db_core = DbCore(db_url, app_config)
        storage = ScamBlacklistStorage(db_core)

    rate_limits = _build_rate_limit_config(args)
    helius_config = _build_helius_config(
        api_key=api_key,
        app_config=app_config,
        rate_limits=rate_limits,
    )
    try:
        monitor_cm = (
            nullcontext(BlacklistConsoleMonitor(enabled=False))
            if args.no_progress
            else BlacklistConsoleMonitor(enabled=True)
        )
        with monitor_cm as monitor:
            csv_exporter = _CheckpointCsvSnapshotExporter(args.csv_output_dir)

            def _progress_callback(snapshot: BlacklistProgressSnapshot) -> None:
                try:
                    monitor.update(snapshot)
                except Exception:
                    pass
                try:
                    csv_exporter.update_from_snapshot(snapshot)
                except Exception:
                    pass

            runtime_config = ScamBlacklistRuntimeConfig(
                checkpoint_path=args.checkpoint_path or args.resume_from,
                resume_from=args.resume_from,
                checkpoint_interval_seconds=args.checkpoint_interval_seconds,
                progress_callback=_progress_callback,
            )
            async with HeliusClient(helius_config) as client:
                transfer_provider = build_transfer_provider(
                    args.transfer_backend,
                    client,
                )
                builder = ScamBlacklistBuilder(
                    client,
                    builder_config,
                    static_exchange_wallets=cex_wallets,
                    known_wallets=known_wallets,
                    transfer_provider=transfer_provider,
                )
                runner = ScamBlacklistRunner(builder, storage=storage)
                result = await runner.run(
                    seeds_path=args.seeds,
                    dry_run=bool(args.dry_run),
                    replace_version=bool(args.replace_version),
                    runtime=runtime_config,
                )
            csv_export_paths = csv_exporter.write_final(result)
    finally:
        if db_core is not None:
            db_core.close_pool()

    _print_summary(result, csv_export_paths=csv_export_paths)
    if not args.dry_run and not result.wrote_to_db:
        return 3
    return 0


def _print_summary(
    result: BlacklistRunResult,
    *,
    csv_export_paths: tuple[Path, Path, Path] | None = None,
) -> None:
    """Print a concise run summary for operators."""
    build = result.build_result
    print(f"run_status={build.run_status}")
    print(f"blacklist_version={build.blacklist_version}")
    print(f"seed_wallets={len(build.seed_wallets)}")
    print(f"blacklist_wallets={len(build.blacklist_wallets)}")
    print(f"provenance_rows={len(build.provenance_rows)}")
    print(f"transfer_edge_rows={len(build.transfer_edge_rows)}")
    print(f"exchange_terminations={build.exchange_terminations}")
    print(f"identity_lookup_failures={build.identity_lookup_failures}")
    print(f"transfers_examined={build.transfers_examined}")
    print(f"qualifying_sol_transfers={build.qualifying_sol_transfers}")
    print(f"pages_fetched={build.pages_fetched}")
    print(f"threshold_filtered_transfers={build.threshold_filtered_transfers}")
    print(f"non_sol_filtered_transfers={build.non_sol_filtered_transfers}")
    print(f"invalid_filtered_transfers={build.invalid_filtered_transfers}")
    print(f"edges_trimmed_by_wallet_cap={build.edges_trimmed_by_wallet_cap}")
    print(f"transfer_fetch_failures={build.transfer_fetch_failures}")
    print(f"known_wallet_expansion_prunes={build.known_wallet_expansion_prunes}")
    print(f"skip_known_wallet_expansion={build.skip_known_wallet_expansion}")
    print(f"known_wallets_count={build.known_wallets_count}")
    print(f"known_wallets_hash={build.known_wallets_hash}")
    print(f"transfer_backend={build.transfer_backend}")
    print(
        "server_side_amount_filter_applied="
        f"{build.server_side_amount_filter_applied}"
    )
    print(
        "transfer_retention_window_days="
        f"{build.transfer_retention_window_days or ''}"
    )
    print(f"resumed_from_checkpoint={build.resumed_from_checkpoint}")
    print(f"checkpoint_path={build.checkpoint_path or ''}")
    print(f"checkpoints_written={build.checkpoints_written}")
    if csv_export_paths is not None:
        print(f"csv_serving_path={csv_export_paths[0]}")
        print(f"csv_provenance_path={csv_export_paths[1]}")
        print(f"csv_transfer_edges_path={csv_export_paths[2]}")
    if build.budget_stop is not None:
        print(f"budget_stop={_format_budget_stop(build.budget_stop)}")
    print(f"wrote_to_db={result.wrote_to_db}")
    if result.db_write_skipped_reason is not None:
        print(f"db_write_skipped_reason={result.db_write_skipped_reason}")
    if result.write_result is not None:
        print(
            "write_result="
            f"serving:{result.write_result.serving_rows},"
            f"provenance:{result.write_result.provenance_rows},"
            f"replaced:{result.write_result.replaced_existing_version}"
        )
    for index, seed_stat in enumerate(build.seed_stats, start=1):
        print(
            "seed_stat["
            f"{index}"
            "]=seed:"
            f"{seed_stat.seed_wallet},wallets:{seed_stat.blacklist_wallets},"
            f"exchanges:{seed_stat.exchange_terminations},"
            f"pages:{seed_stat.pages_fetched},"
            f"qualifying:{seed_stat.qualifying_sol_transfers},"
            f"threshold_filtered:{seed_stat.threshold_filtered_transfers},"
            f"edges_trimmed:{seed_stat.edges_trimmed_by_wallet_cap},"
            f"transfer_fetch_failures:{seed_stat.transfer_fetch_failures},"
            f"known_prunes:{seed_stat.known_wallet_expansion_prunes}"
        )
    for hop_stat in build.hop_growth:
        print(
            "hop_stat["
            f"{hop_stat.hop_distance}"
            "]=wallets:"
            f"{hop_stat.discovered_wallets},"
            f"exchange_terminations:{hop_stat.exchange_terminations}"
        )


def _format_budget_stop(budget_stop: BlacklistBudgetStop) -> str:
    """Return a compact budget-stop summary string."""
    return (
        f"{budget_stop.budget_name},limit:{budget_stop.limit},"
        f"observed:{budget_stop.observed},seed:{budget_stop.seed_wallet},"
        f"wallet:{budget_stop.wallet_address},hop:{budget_stop.hop_distance}"
    )


def _resolve_cex_wallet_paths(raw_paths: list[Path] | None) -> tuple[Path, ...]:
    """Return the CEX wallet TOML paths to use for this run."""
    if raw_paths:
        return tuple(raw_paths)

    default_paths: list[Path] = [DEFAULT_TRACKED_CEX_WALLETS_PATH]
    if DEFAULT_LOCAL_CEX_WALLETS_PATH.exists():
        default_paths.append(DEFAULT_LOCAL_CEX_WALLETS_PATH)
    return tuple(default_paths)


def main() -> int:
    """CLI entrypoint."""
    parser = build_argument_parser()
    args = parser.parse_args()
    try:
        return asyncio.run(_run_builder(args))
    except KeyboardInterrupt:
        checkpoint_path = args.checkpoint_path or args.resume_from
        if checkpoint_path is not None:
            print(
                "blacklist build interrupted by user; latest checkpoint remains at "
                f"{checkpoint_path}",
                file=sys.stderr,
            )
            if args.csv_output_dir is not None:
                print(
                    "latest CSV snapshots remain under " f"{args.csv_output_dir}",
                    file=sys.stderr,
                )
        else:
            print("blacklist build interrupted by user", file=sys.stderr)
        return 130
    except BlacklistVersionConflictError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"blacklist build failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
