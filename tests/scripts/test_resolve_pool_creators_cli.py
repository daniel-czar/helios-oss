from __future__ import annotations

from argparse import Namespace
from typing import cast

from helios.providers.helius_client import HeliusConfig
from helios.scripts import resolve_pool_creators as cli


class _FakeAppConfig:
    HELIUS_API_KEY = "key123"
    HELIUS_RPC_URL = "https://rpc.example"
    HELIUS_WSS_URL = "wss://wss.example"
    HELIUS_ENHANCED_API_BASE = "https://enhanced.example/v0"


def test_run_resolution_uses_helius_wss_url_from_app_config(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class _FakeClient:
        def __init__(self, config) -> None:
            captured["config"] = config

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb) -> None:
            return None

    class _FakeResolver:
        def __init__(self, client) -> None:
            self.client = client

        async def resolve_pools(self, pool_addresses, concurrency, progress_callback):
            captured["pool_addresses"] = list(pool_addresses)
            captured["concurrency"] = concurrency
            return []

    monkeypatch.setattr(cli, "AppConfig", lambda: _FakeAppConfig())
    monkeypatch.setattr(cli, "HeliusClient", _FakeClient)
    monkeypatch.setattr(cli, "PoolCreatorResolver", _FakeResolver)
    monkeypatch.setattr(cli, "load_pool_addresses", lambda path: ["poolA"])
    monkeypatch.setattr(cli, "_write_results_csv", lambda **kwargs: None)

    args = Namespace(
        pools="ignored.csv",
        out=None,
        api_key="",
        concurrency=2,
    )

    import asyncio

    exit_code = asyncio.run(cli._run_resolution(args))

    assert exit_code == 2
    config = cast(HeliusConfig, captured["config"])
    assert config.rpc_url == "https://rpc.example"
    assert config.wss_url == "wss://wss.example"
    assert config.enhanced_api_base == "https://enhanced.example/v0"
    assert captured["pool_addresses"] == ["poolA"]
    assert captured["concurrency"] == 2
