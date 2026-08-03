"""Base Pydantic helpers for ML lab spec models."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from dev.ml_lab.lib.types import SchemaVersion


class SpecBaseModel(BaseModel):
    """Base model with strict validation for ML lab specs."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class IdentifiedSpec(SpecBaseModel):
    """Common fields shared by top-level ML lab specs."""

    schema_version: SchemaVersion = Field(default="v1")
    title: str
    notes: str | None = None

    @property
    def spec_id(self) -> str:
        """Return the canonical identifier for this spec."""

        raise NotImplementedError

    def normalized_payload(self) -> dict[str, Any]:
        """Return a stable JSON-compatible representation.

        Returns:
            dict[str, Any]: A normalized payload suitable for future fingerprinting.
        """

        payload = self.model_dump(mode="json", exclude_none=True)
        return json.loads(json.dumps(payload, sort_keys=True))
