"""Public models for config snapshots and patches."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, TypeAlias

ConfigTargetSource: TypeAlias = Literal["default", "user", "explicit"]


@dataclass(frozen=True)
class ConfigPatchError(ValueError):
    code: str
    message: str
    details: dict[str, Any]

    def __post_init__(self) -> None:
        ValueError.__init__(self, self.message)


@dataclass(frozen=True)
class ConfigSnapshot:
    path: str
    source: ConfigTargetSource
    status: Literal["valid", "invalid_toml", "invalid_values"]
    errors: tuple[dict[str, object], ...]
    values: dict[str, object]
    options: dict[str, object]
    onboarding: dict[str, object]
    # Where a save kept the previous file because it was not readable TOML.
    kept_invalid_path: str | None = None


__all__ = ["ConfigSnapshot", "ConfigPatchError", "ConfigTargetSource"]
