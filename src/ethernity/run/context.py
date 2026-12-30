from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ethernity.config import ConfigSnapshot


@dataclass(frozen=True, slots=True)
class RunContext:
    config_path: Path | None
    settings: ConfigSnapshot | ValueError | OSError
    quiet: bool
