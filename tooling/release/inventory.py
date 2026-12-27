"""The native build matrix and release filenames share one source of truth."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path

from packaging.version import Version


@dataclass(frozen=True)
class Target:
    runner: str
    target_os: str
    target_arch: str
    archive_ext: str = "tar.gz"

    def stem(self, tag: str) -> str:
        return f"ethernity-{tag}-{self.target_os}-{self.target_arch}"


# Linux binaries are built and exercised on our oldest supported distribution.
TARGETS = (
    Target("ubuntu-22.04", "linux", "x64"),
    Target("ubuntu-22.04-arm", "linux", "arm64"),
    Target("macos-15", "macos", "arm64"),
    Target("windows-2022", "windows", "x64", "zip"),
)
LINUX_PACKAGES = ("deb", "rpm")
CHECKSUMS = "SHA256SUMS"
SIGNATURE = f"{CHECKSUMS}.sigstore.json"
WINGET_PACKAGE = "MinorGlitch.Ethernity"
# The version, the installer and the description, under the names that WinGet asks for.
WINGET_MANIFESTS = tuple(
    f"{WINGET_PACKAGE}{part}.yaml" for part in ("", ".installer", ".locale.en-US")
)


def matrix() -> dict[str, list[dict[str, str]]]:
    return {"include": [asdict(target) for target in TARGETS]}


def validate_tag(tag: str, version: str) -> Version:
    if not re.fullmatch(r"v[0-9][0-9A-Za-z._-]*", tag) or tag != f"v{version}":
        raise ValueError(f"release tag {tag!r} does not match project version {version!r}")
    return Version(version)


def is_stable(tag: str) -> bool:
    """Whether Homebrew, PyPI and WinGet get this version."""
    return re.fullmatch(r"v\d+\.\d+\.\d+", tag) is not None


def archive_files(tag: str) -> tuple[str, ...]:
    archives = tuple(f"{target.stem(tag)}.{target.archive_ext}" for target in TARGETS)
    return (*archives, f"ethernity-source-{tag}.tar.gz")


def sbom_files(tag: str) -> tuple[str, ...]:
    """The list of components in each archive. A release has them in one ZIP."""
    stems = (*(target.stem(tag) for target in TARGETS), f"ethernity-source-{tag}")
    return tuple(f"{stem}.sbom.cdx.json" for stem in stems)


def sboms_archive(tag: str) -> str:
    return f"ethernity-{tag}-sboms.zip"


def release_files(tag: str) -> tuple[str, ...]:
    """Every file on the page of a release."""
    linux_packages = tuple(
        f"{target.stem(tag)}.{packager}"
        for target in TARGETS
        if target.target_os == "linux"
        for packager in LINUX_PACKAGES
    )
    return (
        *archive_files(tag),
        *linux_packages,
        f"ethernity-{tag}-windows-x64-setup.exe",
        f"ethernity-{tag}-macos-arm64.dmg",
        f"ethernity_backup-{tag.removeprefix('v')}-py3-none-any.whl",
        "install.sh",
        sboms_archive(tag),
        CHECKSUMS,
        SIGNATURE,
    )


def validate_files(directory: Path, names: tuple[str, ...]) -> list[Path]:
    actual = {path.name for path in directory.iterdir()}
    if actual != set(names):
        raise ValueError(
            f"release file set mismatch: missing={set(names) - actual}, extra={actual - set(names)}"
        )
    files = [directory / name for name in names]
    if any(not path.is_file() or not path.stat().st_size for path in files):
        raise ValueError("release files must not be empty")
    return files
