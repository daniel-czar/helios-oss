# helios/trading/executor/providers/quicknode.py
"""QuickNode v6 public swap provider implementation."""
from typing import TYPE_CHECKING

from helios.constants import QUICKNODE_JUP_BASE_URL

from .base import BaseSwapProvider

if TYPE_CHECKING:
    from helios.config import AppConfig


class QuickNodeV6PublicProvider(BaseSwapProvider):
    """QuickNode-hosted public Jupiter v6-compatible endpoints (0.2% platform fee)."""

    def __init__(self, cfg: "AppConfig") -> None:
        base = (
            getattr(cfg, "QUICKNODE_JUP_BASE_URL", QUICKNODE_JUP_BASE_URL)
            or QUICKNODE_JUP_BASE_URL
        )
        super().__init__(base, {})
