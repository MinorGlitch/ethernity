"""The .deb and .rpm must sort correctly and carry the files the release expects."""

from __future__ import annotations

import subprocess
import tomllib
from pathlib import Path

import pytest
from packaging.version import Version
from tooling.release import inventory, linux_packages


@pytest.mark.parametrize(
    "version,expected",
    [
        ("1.2.0", "1.2.0"),
        ("1.2.0b1", "1.2.0~b1"),
        ("1.2.0rc2", "1.2.0~rc2"),
        ("1.2.0.dev1", "1.2.0~~dev1"),
        ("1.2.0b1.dev2", "1.2.0~b1~~dev2"),
        ("1.2.0.post1", "1.2.0.post1"),
    ],
)
def test_prereleases_sort_before_the_final_release(version, expected):
    # apt and rpm sort a tilde before the end of the version, and two tildes before one.
    assert linux_packages.package_version(Version(version)) == expected


@pytest.fixture
def source(tmp_path):
    directory = tmp_path / "ethernity"
    directory.mkdir()
    (directory / "ethernity").write_bytes(b"executable")
    return directory


@pytest.mark.parametrize("arch,package_arch", [("x64", "amd64"), ("arm64", "arm64")])
def test_packages_match_the_release_inventory(monkeypatch, source, tmp_path, arch, package_arch):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda command, **kw: calls.append((command, kw)))
    results = linux_packages.build(source, tmp_path, "v1.2.0rc1", arch, Path("nfpm"))
    assert {path.name for path in results} == {
        name
        for name in inventory.release_files("v1.2.0rc1", signed=False)
        if name.endswith((f"{arch}.deb", f"{arch}.rpm"))
    }
    for path, (command, options) in zip(results, calls, strict=True):
        assert command[-1] == str(path)
        assert command[command.index("--packager") + 1] == path.suffix.removeprefix(".")
        assert options["check"]
        assert options["env"]["PACKAGE_ARCH"] == package_arch
        assert options["env"]["PACKAGE_VERSION"] == "1.2.0~rc1"
        assert options["env"]["PACKAGE_SOURCE"] == str(source)


def test_missing_executable_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="Missing PyInstaller executable"):
        linux_packages.build(tmp_path, tmp_path, "v1.2.0", "x64", Path("nfpm"))


def test_package_details_match_the_project():
    config = (linux_packages.ROOT / "packaging/linux/nfpm.yaml").read_text(encoding="utf-8")
    project = tomllib.loads((linux_packages.ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert f"license: {project['project']['license']}\n" in config
    # The bundled libraries are checked against the same glibc in tooling/release/smoke.py.
    assert "libc6 (>= 2.35)" in config
    assert "glibc >= 2.35" in config
