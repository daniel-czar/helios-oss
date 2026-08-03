"""Helpers for static exchange-wallet snapshots used by the scam gate."""

from __future__ import annotations

import csv
import io
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Sequence


def _utc_date_today() -> str:
    """Return today's UTC date in ISO format."""
    return datetime.now(tz=UTC).date().isoformat()


def _dedupe_wallets(values: Sequence[str]) -> tuple[str, ...]:
    """Return deterministic, deduplicated wallet addresses."""
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        cleaned = value.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        ordered.append(cleaned)
    return tuple(sorted(ordered))


def _toml_escape(value: str) -> str:
    """Return a TOML-safe double-quoted string literal."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


@dataclass(frozen=True)
class ExchangeWalletSnapshot:
    """A deterministic static exchange-wallet snapshot."""

    addresses: tuple[str, ...]
    version: int = 1
    updated: str = field(default_factory=_utc_date_today)
    source: str = ""
    chain: str = "solana"
    dune_execution_id: str | None = None

    @property
    def address_count(self) -> int:
        """Return the number of unique addresses in the snapshot."""
        return len(self.addresses)


def build_exchange_wallet_snapshot(
    addresses: Sequence[str],
    *,
    source: str,
    updated: str | None = None,
    chain: str = "solana",
    dune_execution_id: str | None = None,
) -> ExchangeWalletSnapshot:
    """Build a normalized snapshot from raw wallet addresses."""
    normalized_addresses = _dedupe_wallets(addresses)
    if not normalized_addresses:
        raise ValueError("Exchange wallet snapshot must contain at least one address")
    return ExchangeWalletSnapshot(
        addresses=normalized_addresses,
        updated=updated or _utc_date_today(),
        source=source.strip(),
        chain=chain.strip() or "solana",
        dune_execution_id=(dune_execution_id or "").strip() or None,
    )


def build_exchange_wallet_snapshot_from_csv(
    csv_text: str,
    *,
    source: str,
    address_column: str = "wallet_address",
    updated: str | None = None,
    chain: str = "solana",
    dune_execution_id: str | None = None,
) -> ExchangeWalletSnapshot:
    """Build a snapshot from CSV text produced by an external provider."""
    reader = csv.DictReader(io.StringIO(csv_text))
    if reader.fieldnames is None:
        raise ValueError("CSV results must include a header row")
    if address_column not in reader.fieldnames:
        raise ValueError(
            f"CSV results must include a {address_column!r} column; "
            f"columns={reader.fieldnames!r}"
        )
    addresses = [
        str(row.get(address_column, "")).strip()
        for row in reader
        if str(row.get(address_column, "")).strip()
    ]
    return build_exchange_wallet_snapshot(
        addresses,
        source=source,
        updated=updated,
        chain=chain,
        dune_execution_id=dune_execution_id,
    )


def render_exchange_wallet_snapshot(snapshot: ExchangeWalletSnapshot) -> str:
    """Render a snapshot into the TOML format consumed by the builder."""
    lines = [
        "# Generated exchange-wallet snapshot for the offline blacklist builder.",
        "# The builder unions this file with the checked-in fallback list.",
        f"version = {snapshot.version}",
        f"updated = {_toml_escape(snapshot.updated)}",
        f"source = {_toml_escape(snapshot.source)}",
        f"chain = {_toml_escape(snapshot.chain)}",
        f"address_count = {snapshot.address_count}",
    ]
    if snapshot.dune_execution_id is not None:
        lines.append(f"dune_execution_id = {_toml_escape(snapshot.dune_execution_id)}")
    lines.append("")
    lines.append("addresses = [")
    for address in snapshot.addresses:
        lines.append(f"  {_toml_escape(address)},")
    lines.append("]")
    lines.append("")
    return "\n".join(lines)


def write_exchange_wallet_snapshot(
    path: Path,
    snapshot: ExchangeWalletSnapshot,
) -> None:
    """Write a snapshot TOML file to disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_exchange_wallet_snapshot(snapshot), encoding="utf-8")


def load_static_exchange_wallets(
    paths: Path | Sequence[Path],
) -> set[str]:
    """Load one or more static exchange-wallet TOML snapshots."""
    candidate_paths: tuple[Path, ...]
    if isinstance(paths, Path):
        candidate_paths = (paths,)
    else:
        candidate_paths = tuple(paths)

    wallets: set[str] = set()
    for path in candidate_paths:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        addresses = data.get("addresses", [])
        if not isinstance(addresses, list):
            raise ValueError(
                f"TOML file must contain a top-level addresses list: {path}"
            )
        wallets.update(str(item).strip() for item in addresses if str(item).strip())
    return wallets
