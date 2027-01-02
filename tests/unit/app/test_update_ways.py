"""How each kind of installation gets a new version."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from tooling.release.inventory import LINUX_PACKAGES, TARGETS

from ethernity.app.desk.update_ways import Installed, UpdateWay

PACKAGED_IN = Path("/usr/lib/ethernity/ethernity")


def _python(prefix: Path) -> UpdateWay:
    return Installed(False, prefix / "bin/python", prefix, "darwin", "arm64").way_to("1.3.0")


def _package(root: Path, machine: str = "x86_64") -> UpdateWay:
    return Installed(True, PACKAGED_IN, Path("/"), "linux", machine, root).way_to("1.3.0")


def test_homebrew() -> None:
    way = _python(Path("/opt/homebrew/Cellar/ethernity/1.2.0/libexec"))
    assert way == UpdateWay("brew upgrade ethernity", needs_download=False)


@pytest.mark.parametrize(
    "marker,command",
    [
        ("uv-receipt.toml", "uv tool upgrade ethernity-backup"),
        ("pipx_metadata.json", "pipx upgrade ethernity-backup"),
    ],
)
def test_python_tools(tmp_path: Path, marker: str, command: str) -> None:
    (tmp_path / marker).touch()
    assert _python(tmp_path) == UpdateWay(command, needs_download=False)


def test_any_other_python_leads_to_the_page(tmp_path: Path) -> None:
    assert _python(tmp_path) == UpdateWay(None, needs_download=True)


@pytest.mark.parametrize(
    "marker,command",
    [
        ("var/lib/dpkg/info/ethernity.list", "sudo apt install ./{}.deb"),
        ("usr/bin/zypper", "sudo zypper install --allow-unsigned-rpm ./{}.rpm"),
        ("usr/bin/dnf", "sudo dnf install ./{}.rpm"),
    ],
)
@pytest.mark.parametrize("machine,arch", [("x86_64", "x64"), ("aarch64", "arm64")])
def test_linux_packages_have_the_names_that_a_release_has(
    tmp_path: Path, marker: str, command: str, machine: str, arch: str
) -> None:
    (tmp_path / marker).parent.mkdir(parents=True)
    (tmp_path / marker).touch()
    way = _package(tmp_path, machine)
    (target,) = (t for t in TARGETS if (t.target_os, t.target_arch) == ("linux", arch))
    assert way == UpdateWay(command.format(target.stem("v1.3.0")), needs_download=True)
    assert way.command is not None
    assert way.command.rpartition(".")[2] in LINUX_PACKAGES


@pytest.mark.parametrize(
    "executable,system,machine",
    [
        ("/Applications/Ethernity.app/Contents/MacOS/ethernity-desktop", "darwin", "arm64"),
        ("/home/me/.local/share/ethernity/app/current/ethernity", "linux", "x86_64"),
        (str(PACKAGED_IN), "linux", "riscv64"),
        ("C:/Users/me/AppData/Local/Programs/Ethernity/current/ethernity.exe", "win32", "AMD64"),
    ],
)
def test_other_downloads_have_no_command(executable: str, system: str, machine: str) -> None:
    installed = Installed(True, Path(executable), Path("/"), system, machine)
    assert installed.way_to("1.3.0") == UpdateWay(None, needs_download=True)


@pytest.mark.parametrize(
    "place,system,updates",
    [
        ("ethernity/app", "darwin", True),
        ("ethernity/app", "linux", True),
        ("somewhere/else", "linux", False),
    ],
)
def test_the_install_script_updates_what_it_installed(
    tmp_path: Path, place: str, system: str, updates: bool
) -> None:
    executable = tmp_path / place / "current/ethernity"
    executable.parent.mkdir(parents=True)
    (tmp_path / place / ".ethernity-install").touch()
    way = Installed(True, executable, Path("/"), system, "arm64").way_to("1.3.0")
    script = "https://raw.githubusercontent.com/MinorGlitch/ethernity/master/install.sh"
    command = f"curl -fsSL {script} | sh" if updates else None
    assert way == UpdateWay(command, needs_download=not updates)


def test_this_copy_is_described() -> None:
    here = Installed.here()
    assert (here.packaged, here.system) == (False, sys.platform)
    assert here.executable.is_absolute()
