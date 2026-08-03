# helios/trading/executor/providers/jupiter_v1.py
"""Jupiter v1 API swap provider implementation."""
from typing import TYPE_CHECKING

from helios.constants import JUPITER_V1_BASE_URL

from .base import BaseSwapProvider

if TYPE_CHECKING:
    from helios.config import AppConfig


class JupiterV1Provider(BaseSwapProvider):
    """Official Jupiter v1 endpoints (lite or pro)."""

    def __init__(self, cfg: "AppConfig") -> None:
        base = (
            getattr(cfg, "JUPITER_V1_BASE_URL", JUPITER_V1_BASE_URL)
            or JUPITER_V1_BASE_URL
        )
        headers: dict[str, str] = {}
        if getattr(cfg, "JUPITER_API_KEY", ""):
            headers["x-api-key"] = cfg.JUPITER_API_KEY
        super().__init__(base, headers)
