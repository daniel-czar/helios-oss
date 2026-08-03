# helios/trading/executor/providers/base.py
"""Base classes and protocol for swap providers."""

from typing import TYPE_CHECKING, Dict, Optional, Protocol

if TYPE_CHECKING:
    from helios.config import AppConfig


class SwapProvider(Protocol):
    """Protocol for swap providers to enable multiple backend support."""

    base_url: str
    headers: Dict[str, str]

    async def get_quote(self, params: dict) -> dict: ...
    async def build_swap(self, payload: dict) -> dict: ...


class BaseSwapProvider:
    """Base provider that supplies base_url and default headers."""

    def __init__(self, base_url: str, headers: Optional[Dict[str, str]] = None) -> None:
        self.base_url = base_url
        self.headers = headers or {}


def build_swap_provider(cfg: "AppConfig") -> BaseSwapProvider:
    """Factory function to build the appropriate swap provider based on config."""
    from .jupiter_v1 import JupiterV1Provider
    from .quicknode import QuickNodeV6PublicProvider

    prov = cfg.JUP_PROVIDER.upper()
    if prov == "QNODE_V6_PUBLIC":
        return QuickNodeV6PublicProvider(cfg)
    return JupiterV1Provider(cfg)
