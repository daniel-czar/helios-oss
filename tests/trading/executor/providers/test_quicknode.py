"""Unit tests for QuickNode swap provider implementations."""

from __future__ import annotations

from unittest.mock import MagicMock

from helios.trading.executor.providers.quicknode import QuickNodeV6PublicProvider


class TestQuickNodeV6PublicProvider:
    def test_init_uses_configured_quicknode_base_url_when_present(self) -> None:
        """Honors `cfg.QUICKNODE_JUP_BASE_URL` when set."""
        cfg = MagicMock()
        cfg.QUICKNODE_JUP_BASE_URL = "https://example.quicknode/jup/v6"

        provider = QuickNodeV6PublicProvider(cfg)

        assert provider.base_url == "https://example.quicknode/jup/v6"
        assert provider.headers == {}

    def test_init_defaults_to_public_jupiter_api_when_not_configured(self) -> None:
        """Falls back to the default public endpoint when config is unset."""
        cfg = MagicMock()
        cfg.QUICKNODE_JUP_BASE_URL = None

        provider = QuickNodeV6PublicProvider(cfg)

        assert provider.base_url == "https://public.jupiterapi.com"
        assert provider.headers == {}
