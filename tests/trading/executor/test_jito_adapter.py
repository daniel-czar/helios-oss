"""Unit tests for JitoAdapter.

Focus:
- Jito integration initialization and RPC URL construction
- SOL price selection (explicit, oracle, fallback)
- send() behavior and error handling
- fallback metrics recording (best-effort, never raises)
"""

from __future__ import annotations

import builtins
import importlib.util
import logging
import sys
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Callable
from unittest.mock import AsyncMock, MagicMock

import pytest

import helios.trading.executor.jito_adapter as mod


def _make_config(**overrides: object) -> SimpleNamespace:
    defaults: dict[str, object] = {
        "JITO_ENABLED": True,
        "JITO_TIP_CACHE_TTL_SECONDS": 30,
        "JITO_TIP_PERCENTILES": ["p50", "p50", "p75", "p95"],
        "JITO_MAX_TIP_PCT": Decimal("0.05"),
        "JITO_MIN_TIP_LAMPORTS": 10_000,
        "JITO_CB_FAILURE_THRESHOLD": 3,
        "JITO_CB_SUSPENSION_SECONDS": 60,
        "HELIUS_RPC_URL": "https://rpc.example",
        "HELIUS_WSS_URL": "wss://rpc.example",
        "HELIUS_API_KEY": "test-api-key",
        "HELIUS_SENDER_ENDPOINT": "https://sender.example/fast",
        "SOL_USD_FALLBACK_DISPLAY": 200.0,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _install_jito_fakes(
    monkeypatch: pytest.MonkeyPatch,
    *,
    integration: MagicMock,
) -> tuple[MagicMock, MagicMock, MagicMock, MagicMock]:
    oracle_factory = MagicMock(name="JitoTipOracle")
    strategy_factory = MagicMock(name="AdaptiveTipStrategy")
    sender_factory = MagicMock(name="HeliusSender")
    integration_factory = MagicMock(
        name="JitoExecutorIntegration", return_value=integration
    )

    monkeypatch.setattr(mod, "JITO_AVAILABLE", True, raising=False)
    monkeypatch.setattr(mod, "JitoTipOracle", oracle_factory, raising=False)
    monkeypatch.setattr(mod, "AdaptiveTipStrategy", strategy_factory, raising=False)
    monkeypatch.setattr(mod, "HeliusSender", sender_factory, raising=False)
    monkeypatch.setattr(
        mod, "JitoExecutorIntegration", integration_factory, raising=False
    )
    return oracle_factory, strategy_factory, sender_factory, integration_factory


def test_init_appends_api_key_to_rpc_url(monkeypatch: pytest.MonkeyPatch) -> None:
    integration = MagicMock()
    integration.is_available.return_value = True
    _, _, sender_factory, _ = _install_jito_fakes(monkeypatch, integration=integration)

    cfg = _make_config(HELIUS_RPC_URL="https://rpc.example", HELIUS_API_KEY="abc")
    adapter = mod.JitoAdapter(cfg)

    assert adapter.is_configured is True
    assert (
        sender_factory.call_args.kwargs["rpc_url"] == "https://rpc.example?api-key=abc"
    )


def test_init_does_not_double_append_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    integration = MagicMock()
    integration.is_available.return_value = True
    _, _, sender_factory, _ = _install_jito_fakes(monkeypatch, integration=integration)

    cfg = _make_config(
        HELIUS_RPC_URL="https://rpc.example?api-key=existing", HELIUS_API_KEY="abc"
    )
    _ = mod.JitoAdapter(cfg)

    assert (
        sender_factory.call_args.kwargs["rpc_url"]
        == "https://rpc.example?api-key=existing"
    )


def test_init_failure_disables_jito(monkeypatch: pytest.MonkeyPatch) -> None:
    integration = MagicMock()
    integration.is_available.return_value = True
    _install_jito_fakes(monkeypatch, integration=integration)
    monkeypatch.setattr(
        mod, "JitoTipOracle", MagicMock(side_effect=RuntimeError("boom")), raising=False
    )

    cfg = _make_config()
    adapter = mod.JitoAdapter(cfg)

    assert adapter.is_configured is False
    assert adapter.is_available() is False


def test_init_failure_logger_failure_still_disables_jito(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Logger failures must not override the init-disable fallback."""
    integration = MagicMock()
    integration.is_available.return_value = True
    _install_jito_fakes(monkeypatch, integration=integration)
    monkeypatch.setattr(
        mod, "JitoTipOracle", MagicMock(side_effect=RuntimeError("boom")), raising=False
    )
    broken_logger = MagicMock()
    broken_logger.error.side_effect = RuntimeError("logger broken")
    monkeypatch.setattr(mod.logging, "getLogger", MagicMock(return_value=broken_logger))

    adapter = mod.JitoAdapter(_make_config())

    assert adapter.is_configured is False
    assert adapter.is_available() is False


def test_is_available_false_when_not_configured() -> None:
    cfg = _make_config(JITO_ENABLED=False)
    adapter = mod.JitoAdapter(cfg)
    assert adapter.is_available() is False
    assert adapter.is_configured is False


@pytest.mark.asyncio
async def test_get_effective_sol_price_prefers_explicit_value() -> None:
    cfg = _make_config(JITO_ENABLED=False, SOL_USD_FALLBACK_DISPLAY=123.0)
    adapter = mod.JitoAdapter(cfg)

    price = await adapter.get_effective_sol_price(sol_price_usd=250.0)
    assert price == Decimal("250.0")


@pytest.mark.asyncio
async def test_get_effective_sol_price_uses_oracle_when_set() -> None:
    cfg = _make_config(JITO_ENABLED=False)
    adapter = mod.JitoAdapter(cfg)

    price_oracle = MagicMock()
    price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("321.45"))
    adapter.set_price_oracle(price_oracle)

    price = await adapter.get_effective_sol_price(sol_price_usd=None)
    assert price == Decimal("321.45")


@pytest.mark.asyncio
async def test_get_effective_sol_price_falls_back_when_oracle_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    cfg = _make_config(JITO_ENABLED=False, SOL_USD_FALLBACK_DISPLAY=111.11)
    adapter = mod.JitoAdapter(cfg)

    price_oracle = MagicMock()
    price_oracle.get_best_effort_sol_usd = AsyncMock(
        side_effect=RuntimeError("oracle down")
    )
    adapter.set_price_oracle(price_oracle)

    price = await adapter.get_effective_sol_price(sol_price_usd=None)
    assert price == Decimal("111.11")
    assert any("PriceOracle failed" in rec.getMessage() for rec in caplog.records)


@pytest.mark.asyncio
async def test_get_effective_sol_price_logger_failure_still_falls_back() -> None:
    """Logger failures must not override fallback SOL price selection."""
    cfg = _make_config(JITO_ENABLED=False, SOL_USD_FALLBACK_DISPLAY=111.11)
    adapter = mod.JitoAdapter(cfg)

    price_oracle = MagicMock()
    price_oracle.get_best_effort_sol_usd = AsyncMock(
        side_effect=RuntimeError("oracle down")
    )
    adapter.set_price_oracle(price_oracle)
    adapter._logger = MagicMock()
    adapter._logger.debug.side_effect = RuntimeError("logger broken")

    price = await adapter.get_effective_sol_price(sol_price_usd=None)

    assert price == Decimal("111.11")


@pytest.mark.asyncio
async def test_send_raises_when_not_available() -> None:
    from solders.keypair import Keypair

    cfg = _make_config(JITO_ENABLED=False)
    adapter = mod.JitoAdapter(cfg)

    with pytest.raises(RuntimeError, match="not available"):
        await adapter.send(
            swap_tx_b64="Cg==",
            wallet=Keypair(),
            trade_value_usd=Decimal("10.0"),
            sol_price_usd=Decimal("250.0"),
            attempt=0,
        )


@pytest.mark.asyncio
async def test_send_calls_integration_with_effective_price(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from solders.keypair import Keypair

    integration = MagicMock()
    integration.is_available.return_value = True
    integration.send_with_mev_protection = AsyncMock(return_value=("sig123", 42_000))
    _install_jito_fakes(monkeypatch, integration=integration)

    cfg = _make_config()
    adapter = mod.JitoAdapter(cfg)
    monkeypatch.setattr(
        adapter, "get_effective_sol_price", AsyncMock(return_value=Decimal("250.0"))
    )

    tx_sig, tip_paid = await adapter.send(
        swap_tx_b64="Cg==",
        wallet=Keypair(),
        trade_value_usd=Decimal("10.0"),
        sol_price_usd=None,
        attempt=2,
    )

    assert (tx_sig, tip_paid) == ("sig123", 42_000)
    integration.send_with_mev_protection.assert_awaited_once()
    assert integration.send_with_mev_protection.call_args.kwargs[
        "sol_price_usd"
    ] == Decimal("250.0")
    assert integration.send_with_mev_protection.call_args.kwargs["attempt"] == 2


@pytest.mark.asyncio
async def test_send_logger_failure_still_returns_signature_and_tip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Logger failures must not override a successful Jito send result."""
    from solders.keypair import Keypair

    integration = MagicMock()
    integration.is_available.return_value = True
    integration.send_with_mev_protection = AsyncMock(return_value=("sig123", 42_000))
    _install_jito_fakes(monkeypatch, integration=integration)

    adapter = mod.JitoAdapter(_make_config())
    adapter._logger = MagicMock()
    adapter._logger.info.side_effect = RuntimeError("logger broken")

    tx_sig, tip_paid = await adapter.send(
        swap_tx_b64="Cg==",
        wallet=Keypair(),
        trade_value_usd=Decimal("10.0"),
        sol_price_usd=Decimal("250.0"),
        attempt=0,
    )

    assert (tx_sig, tip_paid) == ("sig123", 42_000)


def test_record_fallback_increments_counter_best_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inc = MagicMock(name="inc")
    labeled = MagicMock(name="labeled_metric")
    labeled.inc = inc

    monkeypatch.setattr(mod, "JITO_AVAILABLE", True, raising=False)
    monkeypatch.setattr(mod, "c_jito_fallback_total", object(), raising=False)
    monkeypatch.setattr(
        mod, "jito_safe_label", MagicMock(return_value=labeled), raising=False
    )

    adapter = mod.JitoAdapter(_make_config(JITO_ENABLED=False))
    adapter.record_fallback("cb_open")
    inc.assert_called_once()


def test_record_fallback_swallows_label_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod, "JITO_AVAILABLE", True, raising=False)
    monkeypatch.setattr(mod, "c_jito_fallback_total", object(), raising=False)
    monkeypatch.setattr(
        mod,
        "jito_safe_label",
        MagicMock(side_effect=RuntimeError("metrics down")),
        raising=False,
    )

    adapter = mod.JitoAdapter(_make_config(JITO_ENABLED=False))
    adapter.record_fallback("cb_open")


def _load_adapter_module_with_forced_import_error(
    monkeypatch: pytest.MonkeyPatch, module_name: str
) -> ModuleType:
    src_path = Path(mod.__file__).resolve()
    spec = importlib.util.spec_from_file_location(module_name, src_path)
    assert spec is not None
    loaded = importlib.util.module_from_spec(spec)
    assert spec.loader is not None

    original_import: Callable[..., object] = builtins.__import__

    def _import(name: str, globals=None, locals=None, fromlist=(), level: int = 0):  # type: ignore[override]
        if name == "helios.trading.jito":
            raise ImportError("forced for tests")
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", _import)
    sys.modules[module_name] = loaded
    spec.loader.exec_module(loaded)
    return loaded


def test_import_error_fallback_disables_jito_and_warns(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    isolated = _load_adapter_module_with_forced_import_error(
        monkeypatch, "tests._jito_adapter_nojito"
    )

    assert isolated.JITO_AVAILABLE is False
    assert isolated.SenderError is Exception
    assert isolated.TransactionTooLargeError is Exception

    cfg = SimpleNamespace(JITO_ENABLED=True)
    adapter = isolated.JitoAdapter(cfg)
    assert adapter.is_configured is False
    assert any(
        "JITO_ENABLED=true but Jito module not available" in rec.getMessage()
        for rec in caplog.records
    )
