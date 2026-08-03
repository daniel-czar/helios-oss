from __future__ import annotations

from pathlib import Path

import pytest

from helios.scam_gate.cex_wallets import (
    build_exchange_wallet_snapshot_from_csv,
    load_static_exchange_wallets,
    render_exchange_wallet_snapshot,
    write_exchange_wallet_snapshot,
)
from helios.scripts import scam_blacklist_builder as blacklist_builder_script


def test_build_snapshot_from_csv_round_trips_through_toml(tmp_path: Path) -> None:
    csv_text = "\n".join(
        [
            "wallet_address,cex_name",
            "wallet_b,Binance",
            "wallet_a,Coinbase",
            "wallet_b,Binance",
            "",
        ]
    )

    snapshot = build_exchange_wallet_snapshot_from_csv(
        csv_text,
        source="dune:cex.addresses",
        dune_execution_id="exec-123",
    )

    assert snapshot.addresses == ("wallet_a", "wallet_b")
    assert snapshot.address_count == 2
    assert snapshot.dune_execution_id == "exec-123"

    out_path = tmp_path / "cex_hot_wallets.toml"
    write_exchange_wallet_snapshot(out_path, snapshot)

    rendered = out_path.read_text(encoding="utf-8")
    assert 'source = "dune:cex.addresses"' in rendered
    assert 'dune_execution_id = "exec-123"' in rendered
    assert load_static_exchange_wallets(out_path) == {"wallet_a", "wallet_b"}


def test_load_static_exchange_wallets_merges_multiple_snapshots(
    tmp_path: Path,
) -> None:
    first_path = tmp_path / "first.toml"
    second_path = tmp_path / "second.toml"
    first_path.write_text(
        "\n".join(
            [
                'updated = "2026-04-28"',
                'source = "test"',
                "addresses = [",
                '  "wallet_a",',
                '  "wallet_b",',
                "]",
                "",
            ]
        ),
        encoding="utf-8",
    )
    second_path.write_text(
        "\n".join(
            [
                'updated = "2026-04-28"',
                'source = "test"',
                "addresses = [",
                '  "wallet_b",',
                '  "wallet_c",',
                "]",
                "",
            ]
        ),
        encoding="utf-8",
    )

    wallets = load_static_exchange_wallets((first_path, second_path))

    assert wallets == {"wallet_a", "wallet_b", "wallet_c"}


def test_build_snapshot_from_csv_requires_wallet_address_column() -> None:
    with pytest.raises(ValueError, match="wallet_address"):
        build_exchange_wallet_snapshot_from_csv(
            "address\nwallet_a\n",
            source="dune:cex.addresses",
        )


def test_resolve_cex_wallet_paths_defaults_include_local_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracked_path = tmp_path / "tracked.toml"
    local_path = tmp_path / "local.toml"
    tracked_path.write_text(
        render_exchange_wallet_snapshot(
            build_exchange_wallet_snapshot_from_csv(
                "wallet_address\nwallet_tracked\n",
                source="test",
            )
        ),
        encoding="utf-8",
    )
    local_path.write_text(
        render_exchange_wallet_snapshot(
            build_exchange_wallet_snapshot_from_csv(
                "wallet_address\nwallet_local\n",
                source="test",
            )
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        blacklist_builder_script,
        "DEFAULT_TRACKED_CEX_WALLETS_PATH",
        tracked_path,
    )
    monkeypatch.setattr(
        blacklist_builder_script,
        "DEFAULT_LOCAL_CEX_WALLETS_PATH",
        local_path,
    )

    assert blacklist_builder_script._resolve_cex_wallet_paths(None) == (
        tracked_path,
        local_path,
    )


def test_resolve_cex_wallet_paths_prefers_explicit_overrides(tmp_path: Path) -> None:
    explicit_path = tmp_path / "explicit.toml"

    assert blacklist_builder_script._resolve_cex_wallet_paths([explicit_path]) == (
        explicit_path,
    )
