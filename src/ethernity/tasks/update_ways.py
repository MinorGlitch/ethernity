"""How this copy of Ethernity gets a new version. The app never installs one itself."""

from __future__ import annotations

import platform
import sys
from dataclasses import dataclass
from pathlib import Path

_LINUX_PACKAGE = Path("/usr/lib/ethernity")
_SCRIPT = "https://raw.githubusercontent.com/MinorGlitch/ethernity/master/install.sh"
_ARCHITECTURES = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}


@dataclass(frozen=True, slots=True)
class UpdateWay:
    """``command`` updates this copy, or is None when no command does.

    With ``needs_download`` a file from the page of the release comes first.
    """

    command: str | None
    needs_download: bool


@dataclass(frozen=True, slots=True)
class Installed:
    """Where this copy is, and on what computer. ``root`` is where its files are looked up."""

    packaged: bool
    executable: Path
    prefix: Path
    system: str
    machine: str
    root: Path = Path("/")

    @classmethod
    def here(cls) -> Installed:
        return cls(
            packaged=bool(getattr(sys, "frozen", False)),
            executable=Path(sys.executable).resolve(),
            prefix=Path(sys.prefix).resolve(),
            system=sys.platform,
            machine=platform.machine(),
        )

    def way_to(self, version: str) -> UpdateWay:
        """How this copy gets to ``version``, which is like "1.3.0"."""

        if not self.packaged:
            command = self._python_command()
            return UpdateWay(command, needs_download=command is None)
        if self._is_from_script():
            return UpdateWay(f"curl -fsSL {_SCRIPT} | sh", needs_download=False)
        return UpdateWay(self._linux_command(version), needs_download=True)

    def _is_from_script(self) -> bool:
        """Whether install.sh put this copy in its usual place, where it also updates it."""

        return (
            self.executable.parts[-4:] == ("ethernity", "app", "current", "ethernity")
            and (self.executable.parents[1] / ".ethernity-install").is_file()
        )

    def _python_command(self) -> str | None:
        if "Cellar" in self.prefix.parts:
            return "brew upgrade ethernity"
        if (self.prefix / "uv-receipt.toml").is_file():
            return "uv tool upgrade ethernity-backup"
        if (self.prefix / "pipx_metadata.json").is_file():
            return "pipx upgrade ethernity-backup"
        return None

    def _linux_command(self, version: str) -> str | None:
        """The command for the .deb or .rpm, when one of them put this copy here."""

        architecture = _ARCHITECTURES.get(self.machine.lower())
        if (
            not self.system.startswith("linux")
            or architecture is None
            or not self.executable.is_relative_to(_LINUX_PACKAGE)
        ):
            return None
        file = f"./ethernity-v{version}-linux-{architecture}"
        if (self.root / "var/lib/dpkg/info/ethernity.list").is_file():
            return f"sudo apt install {file}.deb"
        if (self.root / "usr/bin/zypper").is_file():
            return f"sudo zypper install --allow-unsigned-rpm {file}.rpm"
        return f"sudo dnf install {file}.rpm"


__all__ = ["Installed", "UpdateWay"]
