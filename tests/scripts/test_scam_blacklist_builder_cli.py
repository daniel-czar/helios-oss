from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

from helios.providers.helius_client import RateLimitConfig
from helios.scam_gate.blacklist_builder import (
    BlacklistBuildResult,
    BlacklistProgressSnapshot,
    BlacklistProvenanceRow,
    BlacklistRunResult,
    BlacklistTransferEdgeRow,
)
from helios.scripts import scam_blacklist_builder as cli


class _FakeAppConfig:
    Helius_RPC_URL = "unused"
    HELIUS_RPC_URL = "https://rpc.example"
    HELIUS_WSS_URL = "wss://wss.example"
    HELIUS_ENHANCED_API_BASE = "https://enhanced.example/v0"


def _args(**overrides: object) -> Namespace:
    values: dict[str, object] = {
        "rpc_rps": None,
        "wallet_api_rps": cli.DEFAULT_BLACKLIST_WALLET_API_RPS,
        "transfer_backend": cli.DEFAULT_BLACKLIST_TRANSFER_BACKEND,
    }
    values.update(overrides)
    return Namespace(**values)


def test_build_rate_limit_config_uses_script_default_without_overrides() -> None:
    assert cli._build_rate_limit_config(_args()) == RateLimitConfig(
        enhanced_api_credits_per_second=cli.DEFAULT_BLACKLIST_WALLET_API_RPS
    )


def test_build_rate_limit_config_applies_cli_overrides() -> None:
    rate_limits = cli._build_rate_limit_config(_args(rpc_rps=12, wallet_api_rps=34))

    assert rate_limits == RateLimitConfig(
        requests_per_second=12,
        burst_size=12,
        enhanced_api_credits_per_second=34,
    )


def test_build_helius_config_uses_app_config_urls_and_rate_limits() -> None:
    rate_limits = RateLimitConfig(
        requests_per_second=20,
        burst_size=20,
        enhanced_api_credits_per_second=30,
    )

    config = cli._build_helius_config(
        api_key="key123",
        app_config=_FakeAppConfig(),
        rate_limits=rate_limits,
    )

    assert config.api_key == "key123"
    assert config.rpc_url == "https://rpc.example"
    assert config.wss_url == "wss://wss.example"
    assert config.enhanced_api_base == "https://enhanced.example/v0"
    assert config.rate_limits == rate_limits


def test_argument_parser_accepts_rate_limit_flags() -> None:
    parser = cli.build_argument_parser()

    args = parser.parse_args(
        [
            "--seeds",
            "dev/local/scam_seeds.csv",
            "--version",
            "probe-v1",
            "--wallet-api-rps",
            "25",
            "--rpc-rps",
            "40",
            "--dry-run",
        ]
    )

    assert args.wallet_api_rps == 25
    assert args.rpc_rps == 40


def test_argument_parser_uses_default_wallet_api_rps() -> None:
    parser = cli.build_argument_parser()

    args = parser.parse_args(
        [
            "--seeds",
            "dev/local/scam_seeds.csv",
            "--version",
            "probe-v1",
            "--dry-run",
        ]
    )

    assert args.wallet_api_rps == cli.DEFAULT_BLACKLIST_WALLET_API_RPS
    assert args.rpc_rps is None
    assert args.transfer_backend == "get-transfers-by-address"


def test_argument_parser_accepts_transfer_backend_wallet_api() -> None:
    parser = cli.build_argument_parser()

    args = parser.parse_args(
        [
            "--seeds",
            "dev/local/scam_seeds.csv",
            "--version",
            "probe-v1",
            "--transfer-backend",
            "wallet-api",
            "--dry-run",
        ]
    )

    assert args.transfer_backend == "wallet-api"


def test_argument_parser_accepts_csv_output_dir() -> None:
    parser = cli.build_argument_parser()

    args = parser.parse_args(
        [
            "--seeds",
            "dev/local/scam_seeds.csv",
            "--version",
            "probe-v1",
            "--csv-output-dir",
            "dev/local/blacklist_exports",
            "--dry-run",
        ]
    )

    assert args.csv_output_dir == Path("dev/local/blacklist_exports")


def _build_result() -> BlacklistBuildResult:
    return BlacklistBuildResult(
        blacklist_version="probe-v1",
        seed_wallets=("seedA",),
        blacklist_wallets=("seedA", "walletB"),
        provenance_rows=(
            BlacklistProvenanceRow("seedA", "seedA", 0, "seed"),
            BlacklistProvenanceRow("walletB", "seedA", 1, "downstream"),
        ),
        transfer_edge_rows=(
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
                mint="So11111111111111111111111111111111111111111",
                signature="sig-walletB",
                slot=123,
                timestamp=1700000000,
                backend="get-transfers-by-address",
                edge_status="expanded",
                counterparty_exchange=False,
            ),
        ),
        static_exchange_wallets=(),
        discovered_exchange_wallets=(),
        exchange_terminations=0,
        transfers_examined=2,
        qualifying_sol_transfers=2,
        identity_lookup_failures=0,
        transfer_backend="get-transfers-by-address",
        server_side_amount_filter_applied=True,
        transfer_retention_window_days=365,
    )


def test_print_summary_includes_transfer_backend_metadata(
    capsys,
) -> None:
    cli._print_summary(
        BlacklistRunResult(build_result=_build_result(), wrote_to_db=False)
    )

    out = capsys.readouterr().out
    assert "transfer_backend=get-transfers-by-address" in out
    assert "server_side_amount_filter_applied=True" in out
    assert "transfer_retention_window_days=365" in out


def test_write_blacklist_csv_exports_from_build_result(tmp_path: Path) -> None:
    (
        serving_path,
        provenance_path,
        transfer_edges_path,
    ) = cli._write_blacklist_csv_exports_from_build_result(
        export_dir=tmp_path,
        build_result=_build_result(),
    )

    assert serving_path == tmp_path / cli.SERVING_EXPORT_FILENAME
    assert provenance_path == tmp_path / cli.PROVENANCE_EXPORT_FILENAME
    assert transfer_edges_path == tmp_path / cli.TRANSFER_EDGES_EXPORT_FILENAME
    assert serving_path.read_text(encoding="utf-8") == (
        "wallet_address,blacklist_version\n" "seedA,probe-v1\n" "walletB,probe-v1\n"
    )
    assert provenance_path.read_text(encoding="utf-8") == (
        "wallet_address,source_seed_wallet,hop_distance,propagation_direction,"
        "blacklist_version\n"
        "seedA,seedA,0,seed,probe-v1\n"
        "walletB,seedA,1,downstream,probe-v1\n"
    )
    assert transfer_edges_path.read_text(encoding="utf-8") == (
        "blacklist_version,source_seed_wallet,expanded_wallet,expanded_wallet_hop,"
        "counterparty_wallet,counterparty_hop,propagation_direction,"
        "transfer_direction_relative_to_expanded_wallet,funds_from_wallet,"
        "funds_to_wallet,amount_raw,decimals,mint,signature,slot,timestamp,"
        "backend,edge_status,counterparty_exchange\n"
        "probe-v1,seedA,seedA,0,walletB,1,downstream,out,seedA,walletB,"
        "2000000000,9,So11111111111111111111111111111111111111111,"
        "sig-walletB,123,1700000000,get-transfers-by-address,expanded,False\n"
    )


def test_write_blacklist_csv_exports_from_checkpoint(tmp_path: Path) -> None:
    checkpoint_path = tmp_path / "builder.checkpoint.json"
    checkpoint_path.write_text(
        json.dumps(
            {
                "builder_config": {"blacklist_version": "probe-v1"},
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
                "transfer_edge_rows": [
                    {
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
                        "mint": "So11111111111111111111111111111111111111111",
                        "signature": "sig-walletB",
                        "slot": 123,
                        "timestamp": 1700000000,
                        "backend": "get-transfers-by-address",
                        "edge_status": "expanded",
                        "counterparty_exchange": False,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    (
        serving_path,
        provenance_path,
        transfer_edges_path,
    ) = cli._write_blacklist_csv_exports_from_checkpoint(
        export_dir=tmp_path,
        checkpoint_path=checkpoint_path,
    )

    assert serving_path.exists()
    assert provenance_path.exists()
    assert transfer_edges_path.exists()
    assert "walletB,probe-v1" in serving_path.read_text(encoding="utf-8")
    assert "walletB,seedA,1,downstream,probe-v1" in provenance_path.read_text(
        encoding="utf-8"
    )
    assert (
        "probe-v1,seedA,seedA,0,walletB,1,downstream,out,seedA,walletB"
        in transfer_edges_path.read_text(encoding="utf-8")
    )


def test_checkpoint_csv_snapshot_exporter_updates_from_checkpoint(
    tmp_path: Path,
) -> None:
    checkpoint_path = tmp_path / "builder.checkpoint.json"
    checkpoint_path.write_text(
        json.dumps(
            {
                "builder_config": {"blacklist_version": "probe-v1"},
                "blacklist_wallets": ["seedA"],
                "provenance_rows": [
                    {
                        "wallet_address": "seedA",
                        "source_seed_wallet": "seedA",
                        "hop_distance": 0,
                        "propagation_direction": "seed",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    exporter = cli._CheckpointCsvSnapshotExporter(tmp_path)

    exporter.update_from_snapshot(
        BlacklistProgressSnapshot(
            event="checkpoint_written",
            message="checkpoint",
            current_seed="seedA",
            current_seed_number=1,
            total_seeds=1,
            current_wallet="seedA",
            current_hop=0,
            queue_depth=0,
            current_seed_wallets=1,
            total_blacklist_wallets=1,
            exchange_terminations=0,
            transfers_examined=0,
            qualifying_sol_transfers=0,
            threshold_filtered_transfers=0,
            non_sol_filtered_transfers=0,
            invalid_filtered_transfers=0,
            pages_fetched=0,
            edges_trimmed_by_wallet_cap=0,
            transfer_fetch_failures=0,
            checkpoints_written=1,
            elapsed_seconds=1.0,
            run_status="running",
            checkpoint_path=str(checkpoint_path),
            last_checkpoint_age_seconds=0.0,
        )
    )

    assert (tmp_path / cli.SERVING_EXPORT_FILENAME).exists()
    assert (tmp_path / cli.PROVENANCE_EXPORT_FILENAME).exists()
    assert (tmp_path / cli.TRANSFER_EDGES_EXPORT_FILENAME).exists()


def test_checkpoint_csv_snapshot_exporter_writes_final_result(
    tmp_path: Path,
) -> None:
    exporter = cli._CheckpointCsvSnapshotExporter(tmp_path)

    paths = exporter.write_final(
        BlacklistRunResult(
            build_result=_build_result(),
            wrote_to_db=False,
        )
    )

    assert paths is not None
    assert paths[0].exists()
    assert paths[1].exists()
    assert paths[2].exists()
