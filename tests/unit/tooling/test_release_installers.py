"""Distribution metadata must describe the actual bytes and preserve release policy."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from scripts import package_pyinstaller
from tooling.release import (
    checksums,
    install_smoke,
    installers,
    inventory,
    python_package,
    winget,
)
from tooling.release.publish import digest

from tests import PROJECT_ROOT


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
    files, sboms, manifests = built(tmp_path, tag)
    installers.prepare(files, tag, "MinorGlitch/ethernity", sboms=sboms, manifests=manifests)

    unsigned = tuple(name for name in inventory.release_files(tag) if name != inventory.SIGNATURE)
    inventory.validate_files(files, unsigned)
    lines = (files / "SHA256SUMS").read_text().splitlines()
    assert {line.split("  ")[1] for line in lines} == {*unsigned} - {"SHA256SUMS"}
    for line in lines:
        checksum, name = line.split("  ")
        assert checksum == hashlib.sha256((files / name).read_bytes()).hexdigest()
    version = tag.removeprefix("v")
    assert f"version='{version}'" in (files / "install.sh").read_text()
    written = {path.name for path in manifests.glob("*")}
    assert written == (set(inventory.WINGET_MANIFESTS) if tag == "v1.2.0" else set())


def test_a_release_has_the_component_lists_in_one_zip_that_is_the_same_each_time(tmp_path):
    archives = []
    for name in ("first", "second"):
        files, sboms, manifests = built(tmp_path / name, "v1.2.0")
        installers.prepare(files, "v1.2.0", "a/b", sboms=sboms, manifests=manifests)
        archives.append(files / "ethernity-v1.2.0-sboms.zip")
        for path in sboms.iterdir():
            os.utime(path, (0, 0))
    assert archives[0].read_bytes() == archives[1].read_bytes()
    with zipfile.ZipFile(archives[0]) as zipped:
        assert sorted(zipped.namelist()) == sorted(inventory.sbom_files("v1.2.0"))
        for name in zipped.namelist():
            assert zipped.read(name) == name.encode()


def built(directory, tag):
    """What the build jobs leave for a release, before anything is added to it."""
    files, sboms = directory / "files", directory / "sboms"
    made_later = {
        "install.sh",
        inventory.CHECKSUMS,
        inventory.SIGNATURE,
        inventory.sboms_archive(tag),
    }
    for folder, names in (
        (files, set(inventory.release_files(tag)) - made_later),
        (sboms, inventory.sbom_files(tag)),
    ):
        folder.mkdir(parents=True)
        for name in names:
            (folder / name).write_bytes(name.encode())
    return files, sboms, directory / "manifests"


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
    files, sboms, manifests = built(tmp_path, "v1.2.0")
    (files / "ethernity-v1.2.0-linux-x64.deb").unlink()
    with pytest.raises(ValueError, match="mismatch"):
        installers.prepare(files, "v1.2.0", "a/b", sboms=sboms, manifests=manifests)
    assert not (files / "SHA256SUMS").exists()


@pytest.fixture
def python_release(monkeypatch):
    class Release:
        state = {"draft": False, "prerelease": False}
        sources = ("ethernity-source-v1.2.0.tar.gz", "ethernity_backup-1.2.0-py3-none-any.whl")
        listed = {name: hashlib.sha256(name.encode()).hexdigest() for name in sources}

        def __init__(self, repo):
            self.repo = repo

        def release(self, tag):
            return self.state

        def download(self, tag, name, directory):
            path = directory / name
            path.write_bytes(name.encode())
            if name == "SHA256SUMS":
                path.write_text("".join(f"{sum}  {name}\n" for name, sum in self.listed.items()))
            return path

    monkeypatch.setattr(python_package, "GitHub", Release)
    return Release


def test_pypi_uses_verified_release_bytes_without_rebuilding(tmp_path, monkeypatch, python_release):
    commands = []
    monkeypatch.setattr(checksums, "run", lambda *args: commands.append(args))
    python_package.prepare("MinorGlitch/ethernity", "v1.2.0", tmp_path)
    assert (
        tmp_path / "ethernity_backup-1.2.0.tar.gz"
    ).read_bytes() == b"ethernity-source-v1.2.0.tar.gz"
    assert (tmp_path / "ethernity_backup-1.2.0-py3-none-any.whl").exists()
    (command,) = commands
    assert command[:2] == ("cosign", "verify-blob")
    assert Path(command[-1]).name == "SHA256SUMS"
    assert "--certificate-oidc-issuer" in command
    identity = command[command.index("--certificate-identity-regexp") + 1]
    workflow = "https://github.com/MinorGlitch/ethernity/.github/workflows/pyinstaller.yml"
    for ref in ("tags/v1.2.0", "heads/master"):
        assert re.search(identity, f"{workflow}@refs/{ref}")
    for ref in ("tags/v1.2.01", "tags/v1x2.0", "heads/other"):
        assert not re.search(identity, f"{workflow}@refs/{ref}")
    assert not re.search(identity, f"https://example.org/{workflow}@refs/heads/master")


@pytest.mark.parametrize("listed", [{}, {"ethernity-source-v1.2.0.tar.gz": "0" * 64}])
def test_pypi_stops_when_the_signed_list_does_not_have_the_file(
    tmp_path, monkeypatch, python_release, listed
):
    monkeypatch.setattr(checksums, "run", lambda *args: "")
    python_release.listed = listed
    with pytest.raises(ValueError, match="checksum mismatch"):
        python_package.prepare("MinorGlitch/ethernity", "v1.2.0", tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("state", [None, {"draft": True}, {"draft": False, "prerelease": True}])
def test_pypi_refuses_unpublished_or_prerelease(tmp_path, python_release, state):
    python_release.state = state
    with pytest.raises(ValueError, match="published stable"):
        python_package.prepare("MinorGlitch/ethernity", "v1.2.0", tmp_path)
    assert not list(tmp_path.iterdir())


def test_pypi_stops_on_bad_signature(tmp_path, monkeypatch, python_release):
    def bad_signature(*args):
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(checksums, "run", bad_signature)
    with pytest.raises(subprocess.CalledProcessError):
        python_package.prepare("MinorGlitch/ethernity", "v1.2.0", tmp_path)
    assert not list(tmp_path.iterdir())


INSTALL_SH = PROJECT_ROOT / "install.sh"
unix_only = pytest.mark.skipif(sys.platform == "win32", reason="install.sh is not for Windows")


def _tools(directory: Path, *, without: str = "", **stubs: str) -> Path:
    """A PATH with only what the script needs, where stubs say what computer this is."""
    directory.mkdir()
    real = "awk cat cp grep gzip ln mkdir mktemp mv readlink rm rmdir sed sh sha256sum shasum tar"
    for name in real.split():
        if name != without and (found := shutil.which(name)):
            (directory / name).symlink_to(found)
    for name, body in {"curl": "exit 22", "sysctl": "exit 1", **stubs}.items():
        if name != without:
            (directory / name).write_text(f"#!/bin/sh\n{body}\n")
            (directory / name).chmod(0o755)
    return directory


def _computer(system: str, machine: str, glibc: str = "") -> dict[str, str]:
    return {
        "uname": f'if [ "$1" = -s ]; then echo {system}; else echo {machine}; fi',
        "getconf": f"echo {glibc}" if glibc else "exit 1",
    }


LINUX = _computer("Linux", "x86_64", "glibc 2.35")
INTEL_MAC = _computer("Darwin", "x86_64")


def _pipe(home: Path, tools: Path, *args: str, script: bytes | None = None):
    """What "curl ... | sh" does."""
    return subprocess.run(
        ["/bin/sh", "-s", "--", *args],
        input=INSTALL_SH.read_bytes() if script is None else script,
        env={"HOME": str(home), "PATH": str(tools)},
        capture_output=True,
        check=False,
        timeout=60,
    )


@pytest.fixture
def home(tmp_path) -> Path:
    path = tmp_path / "home of me"
    path.mkdir()
    return path


@pytest.fixture
def offline(tmp_path) -> tuple[str, ...]:
    archive = install_smoke.fixture(tmp_path, "v0.0.1", "linux", "x64")
    checksums = tmp_path / "SHA256SUMS"
    checksums.write_text(f"{digest(archive)}  {archive.name}\n")
    return ("--version", "0.0.1", "--archive", str(archive), "--checksums", str(checksums))


@unix_only
def test_piped_script_installs_and_removes(tmp_path, home, offline):
    tools = _tools(tmp_path / "tools", **LINUX)
    installed = _pipe(home, tools, *offline)
    assert installed.returncode == 0, installed.stderr
    command = home / ".local/bin/ethernity"
    assert install_smoke.run(str(command), "--version") == "ethernity 0.0.1"
    assert b"""echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/""" in installed.stdout

    assert _pipe(home, tools, "--uninstall").returncode == 0
    assert not command.is_symlink()
    assert not (home / ".local/share/ethernity/app").exists()


@unix_only
def test_a_script_that_was_cut_short_does_nothing(tmp_path, home, offline):
    tools = _tools(tmp_path / "tools", **LINUX)
    script = INSTALL_SH.read_bytes().rstrip()
    cuts = [*range(0, len(script), len(script) // 40), *range(len(script) - 14, len(script))]
    for cut in cuts:
        _pipe(home, tools, *offline, script=script[:cut])
        assert not list(home.iterdir()), f"cut after {cut} bytes"


@unix_only
def test_a_failed_first_installation_leaves_nothing_to_clean_up(tmp_path, home):
    result = _pipe(home, _tools(tmp_path / "tools", **LINUX))
    assert result.returncode == 1
    assert b"Could not get the latest release" in result.stderr
    assert not (home / ".local/share/ethernity/app").exists()


@unix_only
def test_the_latest_version_comes_from_the_checksums(tmp_path, home):
    listed = "\\n".join(f"abc  {name}" for name in inventory.release_files("v1.4.2"))
    curl = f"""for word; do last=$word; done
case "$last" in *latest/download/SHA256SUMS) ;; *) echo "asked for $last" >&2; exit 22 ;; esac
while [ "$1" != --output ]; do shift; done
printf '{listed}\\n' > "$2\""""
    result = _pipe(home, _tools(tmp_path / "tools", **LINUX, curl=curl))
    asked = "releases/download/v1.4.2/ethernity-v1.4.2-linux-x64.tar.gz"
    assert asked.encode() in result.stderr


@unix_only
@pytest.mark.parametrize("good", [True, False])
def test_the_signature_is_checked_on_the_list_of_checksums(tmp_path, home, good):
    """The list has the checksum of the archive, so one signature is enough."""
    archive = install_smoke.fixture(tmp_path, "v0.0.1", "linux", "x64")
    served = tmp_path / "served"
    served.mkdir()
    shutil.copy(archive, served)
    (served / "SHA256SUMS").write_text(f"{digest(archive)}  {archive.name}\n")
    (served / "SHA256SUMS.sigstore.json").write_text("signature")
    curl = f"""for word; do last=$word; done
while [ "$1" != --output ]; do shift; done
cp "{served}/${{last##*/}}" "$2\""""
    log = tmp_path / "cosign.log"
    cosign = f"""for word; do last=$word; done
cp "$last" "{log}"
exit {0 if good else 1}"""
    tools = _tools(tmp_path / "tools", **LINUX, curl=curl, cosign=cosign)
    result = _pipe(home, tools, "--verify-signature")
    assert log.read_bytes() == (served / "SHA256SUMS").read_bytes()
    assert (home / ".local/bin/ethernity").is_symlink() == good, result.stderr
    assert (b"The signature is not good" in result.stderr) != good


@unix_only
@pytest.mark.parametrize(
    "computer,reason,tool",
    [
        pytest.param(INTEL_MAC, "Intel Macs", "uv", id="Intel Mac with uv"),
        pytest.param(_computer("Linux", "x86_64"), "glibc 2.35", "uv", id="no glibc with uv"),
        pytest.param(
            _computer("Linux", "x86_64", "glibc 2.31"), "glibc 2.35", "uv", id="old glibc with uv"
        ),
        pytest.param(
            _computer("Linux", "riscv64", "glibc 2.41"), "riscv64", "uv", id="riscv64 with uv"
        ),
        pytest.param(INTEL_MAC, "Intel Macs", "pipx", id="Intel Mac with pipx"),
        pytest.param(INTEL_MAC, "Intel Macs", None, id="Intel Mac with neither"),
    ],
)
def test_python_takes_over_where_the_app_does_not_run(tmp_path, home, computer, reason, tool):
    stubs = {tool: 'echo "ran $*"'} if tool else {}
    result = _pipe(home, _tools(tmp_path / "tools", **computer, **stubs), "--version", "1.2.0")
    if tool:
        command = {
            "uv": "tool install --upgrade --python 3.13 ethernity-backup==1.2.0",
            "pipx": "install --force ethernity-backup==1.2.0",
        }[tool]
        assert result.returncode == 0, result.stderr
        assert reason.encode() in result.stdout
        assert f"ran {command}\n".encode() in result.stdout
    else:
        assert result.returncode == 1
        assert reason.encode() in result.stderr
        assert b"Install uv" in result.stderr


@unix_only
@pytest.mark.parametrize("missing", ["awk", "curl", "tar"])
def test_installer_names_a_missing_tool(tmp_path, home, missing):
    result = _pipe(home, _tools(tmp_path / "tools", without=missing, **LINUX))
    assert result.returncode == 1
    assert result.stderr.decode() == f"Error: Install these tools first, then retry: {missing}\n"
    assert not list(home.iterdir())
