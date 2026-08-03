"""Resolve pool creator wallets from a CSV of pool addresses."""

from __future__ import annotations

import argparse
import asyncio
import csv
from pathlib import Path
import sys
from typing import Any, TextIO

from helios.config import AppConfig
from helios.providers.helius_client import HeliusClient, HeliusConfig
from helios.scam_gate.pool_creator_resolver import (
    DEFAULT_RESOLUTION_CONCURRENCY,
    PoolCreatorResolution,
    PoolCreatorResolver,
    load_pool_addresses,
)


def build_argument_parser() -> argparse.ArgumentParser:
    """Return the CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Resolve pool creator wallets from a CSV of pool addresses."
    )
    parser.add_argument(
        "--pools",
        type=Path,
        required=True,
        help="Path to the pool-address CSV file.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Optional CSV output path. Defaults to stdout.",
    )
    parser.add_argument(
        "--api-key",
        default="",
        help="Optional Helius API key override. Defaults to AppConfig().HELIUS_API_KEY.",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=DEFAULT_RESOLUTION_CONCURRENCY,
        help="Maximum number of pool lookups to run concurrently.",
    )
    return parser


async def _run_resolution(args: argparse.Namespace) -> int:
    """Resolve creator wallets for the requested pool CSV."""
    if args.concurrency <= 0:
        raise ValueError("--concurrency must be > 0")

    app_config: AppConfig | None = None
    try:
        app_config = AppConfig()
    except Exception:
        if not args.api_key:
            raise

    api_key = args.api_key or (
        app_config.HELIUS_API_KEY if app_config and app_config.HELIUS_API_KEY else ""
    )
    if not api_key:
        raise RuntimeError("Helius API key is required via --api-key or AppConfig")

    pool_addresses = load_pool_addresses(args.pools)
    helius_config = HeliusConfig(api_key=api_key)
    if app_config is not None:
        helius_config = HeliusConfig(
            api_key=api_key,
            rpc_url=app_config.HELIUS_RPC_URL,
            wss_url=app_config.HELIUS_WSS_URL,
            enhanced_api_base=app_config.HELIUS_ENHANCED_API_BASE,
        )

    progress_stream = sys.stderr
    async with HeliusClient(helius_config) as client:
        resolver = PoolCreatorResolver(client)
        results = await resolver.resolve_pools(
            pool_addresses,
            concurrency=args.concurrency,
            progress_callback=lambda current, total, resolution: _print_progress(
                current=current,
                total=total,
                resolution=resolution,
                stream=progress_stream,
            ),
        )

    _write_results_csv(results=results, out_path=args.out)
    return _print_summary(results=results, out_path=args.out, stream=progress_stream)


def _write_results_csv(
    *,
    results: list[PoolCreatorResolution],
    out_path: Path | None,
) -> None:
    if out_path is None:
        writer = csv.writer(sys.stdout, lineterminator="\n")
        _emit_results_rows(writer=writer, results=results)
        return

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        _emit_results_rows(writer=writer, results=results)


def _emit_results_rows(
    *,
    writer: Any,
    results: list[PoolCreatorResolution],
) -> None:
    writer.writerow(["pool_address", "creator_wallet"])
    for result in results:
        writer.writerow([result.pool_address, result.creator_wallet or ""])


def _print_progress(
    *,
    current: int,
    total: int,
    resolution: PoolCreatorResolution,
    stream: TextIO,
) -> None:
    status = "resolved" if resolution.creator_wallet else "unresolved"
    detail = resolution.creator_wallet or resolution.error or ""
    print(
        f"[{current}/{total}] {resolution.pool_address} {status} {detail}",
        file=stream,
    )


def _print_summary(
    *,
    results: list[PoolCreatorResolution],
    out_path: Path | None,
    stream: TextIO,
) -> int:
    resolved = sum(1 for result in results if result.creator_wallet)
    unresolved = len(results) - resolved
    print(f"pools={len(results)}", file=stream)
    print(f"resolved={resolved}", file=stream)
    print(f"unresolved={unresolved}", file=stream)
    print(f"output_path={out_path or 'stdout'}", file=stream)
    return 0 if resolved > 0 else 2


def main() -> int:
    """CLI entrypoint."""
    parser = build_argument_parser()
    args = parser.parse_args()
    try:
        return asyncio.run(_run_resolution(args))
    except Exception as exc:
        print(f"pool creator resolution failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
