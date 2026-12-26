"""Distribution metadata must describe the actual bytes and preserve release policy."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from scripts import package_pyinstaller
from tooling.release import installers, inventory, python_package, winget


def test_windows_archive_preserves_tiny_files_without_dangerous_expansion(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    files = {
        "ethernity.exe": b"executable" * 1000,
        "_internal/INSTALLER": b"uv",
        "_internal/flag": b"1",
        "_internal/py.typed": b"",
    }
    for name, content in files.items():
        path = tmp_path / "dist/ethernity" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    for name, value in {
        "RELEASE_TAG": "v1.2.0",
        "TARGET_OS": "windows",
        "TARGET_ARCH": "x64",
        "RUNNER_ARCH": "x64",
        "PACKAGER": "pyinstaller",
        "PACKAGE_MODE": "onedir",
    }.items():
        monkeypatch.setenv(name, value)
    package_pyinstaller.main()
    archive = tmp_path / "ethernity-v1.2.0-windows-x64.zip"
    with zipfile.ZipFile(archive) as zipped:
        assert len(zipped.infolist()) == len(files)
        for name, content in files.items():
            info = zipped.getinfo(f"ethernity-v1.2.0-windows-x64/{name}")
            assert zipped.read(info) == content
            assert info.compress_size <= info.file_size


@pytest.mark.parametrize("tag", ["v1.2.0", "v1.2.0rc1"])
def test_installer_assets_are_bound_to_the_same_release(tmp_path, tag):
    generated = {"install.sh", "install.ps1", "SHA256SUMS", *inventory.WINGET_MANIFESTS}
    for name in inventory.release_files(tag, signed=False):
        if name not in generated:
            (tmp_path / name).write_bytes(name.encode())
    installers.prepare(tmp_path, tag, "MinorGlitch/ethernity")
    inventory.validate_files(tmp_path, inventory.release_files(tag, signed=False))
    for line in (tmp_path / "SHA256SUMS").read_text().splitlines():
        checksum, name = line.split("  ")
        assert checksum == hashlib.sha256((tmp_path / name).read_bytes()).hexdigest()
    version = tag.removeprefix("v")
    assert f"version='{version}'" in (tmp_path / "install.sh").read_text()
    assert f"[string]$Version = '{version}'" in (tmp_path / "install.ps1").read_text()
    written = {path.name for path in tmp_path.glob("*.yaml")}
    assert written == (set(inventory.WINGET_MANIFESTS) if tag == "v1.2.0" else set())


def test_winget_gets_a_set_of_three_manifests_for_the_published_archive(tmp_path):
    archive = tmp_path / "ethernity-v1.2.0-windows-x64.zip"
    archive.write_bytes(b"archive")
    url = f"https://example.org/{archive.name}"
    manifests = winget.manifests(archive, "v1.2.0", url)

    kinds = {
        "MinorGlitch.Ethernity.yaml": "version",
        "MinorGlitch.Ethernity.installer.yaml": "installer",
        "MinorGlitch.Ethernity.locale.en-US.yaml": "defaultLocale",
    }
    assert manifests.keys() == kinds.keys()
    for name, kind in kinds.items():
        lines = manifests[name].splitlines()
        schema = f"https://aka.ms/winget-manifest.{kind}.{winget.SCHEMA}.schema.json"
        assert lines[0] == f"# yaml-language-server: $schema={schema}"
        assert lines[2:4] == ["PackageIdentifier: MinorGlitch.Ethernity", "PackageVersion: 1.2.0"]
        assert lines[-2:] == [f"ManifestType: {kind}", f"ManifestVersion: {winget.SCHEMA}"]
    installer = manifests["MinorGlitch.Ethernity.installer.yaml"]
    assert f"RelativeFilePath: {archive.stem}/ethernity.exe\n" in installer
    assert f"InstallerUrl: {url}\n" in installer
    assert f"InstallerSha256: {hashlib.sha256(b'archive').hexdigest().upper()}\n" in installer


def test_winget_takes_no_version_before_a_release(tmp_path):
    with pytest.raises(ValueError, match="stable"):
        winget.manifests(tmp_path / "archive.zip", "v1.2.0rc1", "https://example.org/archive.zip")


def test_incomplete_release_cannot_generate_checksums(tmp_path):
    with pytest.raises(FileNotFoundError):
        installers.prepare(tmp_path, "v1.2.0", "MinorGlitch/ethernity")
    assert not (tmp_path / "SHA256SUMS").exists()


@pytest.fixture
def python_release(monkeypatch):
    class Release:
        state = {"draft": False, "prerelease": False}

        def __init__(self, repo):
            self.repo = repo

        def release(self, tag):
            return self.state

        def download(self, tag, name, directory):
            path = directory / name
            path.write_bytes(name.encode())
            return path

    monkeypatch.setattr(python_package, "GitHub", Release)
    return Release


def test_pypi_uses_verified_release_bytes_without_rebuilding(tmp_path, monkeypatch, python_release):
    commands = []
    monkeypatch.setattr(python_package, "run", lambda *args: commands.append(args))
    python_package.prepare("MinorGlitch/ethernity", "v1.2.0", tmp_path)
    assert (
        tmp_path / "ethernity_backup-1.2.0.tar.gz"
    ).read_bytes() == b"ethernity-source-v1.2.0.tar.gz"
    assert (tmp_path / "ethernity_backup-1.2.0-py3-none-any.whl").exists()
    assert len(commands) == 2
    assert all(command[:2] == ("cosign", "verify-blob") for command in commands)
    assert all("--certificate-identity-regexp" in command for command in commands)
    assert all("--certificate-oidc-issuer" in command for command in commands)


@pytest.mark.parametrize("state", [None, {"draft": True}, {"draft": False, "prerelease": True}])
def test_pypi_refuses_unpublished_or_prerelease(tmp_path, python_release, state):
    python_release.state = state
    with pytest.raises(ValueError, match="published stable"):
        python_package.prepare("MinorGlitch/ethernity", "v1.2.0", tmp_path)
    assert not list(tmp_path.iterdir())


def test_pypi_stops_on_bad_signature(tmp_path, monkeypatch, python_release):
    def bad_signature(*args):
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(python_package, "run", bad_signature)
    with pytest.raises(subprocess.CalledProcessError):
        python_package.prepare("MinorGlitch/ethernity", "v1.2.0", tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(sys.platform == "win32", reason="install.sh is for Linux")
@pytest.mark.parametrize("missing", ["awk", "curl", "tar"])
def test_linux_installer_names_a_missing_tool(tmp_path, missing):
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("mkdir", "rm", "rmdir"):
        (tools / name).symlink_to(shutil.which(name))
    stubs = dict.fromkeys(("awk", "curl", "grep", "gzip", "mktemp", "sha256sum", "tar"), "exit 0")
    stubs["uname"] = 'if [ "$1" = -s ]; then echo Linux; else echo x86_64; fi'
    del stubs[missing]
    for name, body in stubs.items():
        (tools / name).write_text(f"#!/bin/sh\n{body}\n")
        (tools / name).chmod(0o755)
    script = Path(__file__).parents[2] / "install.sh"
    result = subprocess.run(
        ["/bin/sh", script, "--install-root", tmp_path / "app", "--bin-dir", tmp_path / "bin"],
        env={"HOME": str(tmp_path), "PATH": str(tools)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert result.stderr == f"Error: Install these tools first, then retry: {missing}\n"
