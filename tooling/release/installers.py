"""Prepare installer metadata from the exact archives being published."""

from __future__ import annotations

import argparse
from pathlib import Path

from tooling.release import winget
from tooling.release.inventory import WINGET_MANIFESTS, release_files, validate_files
from tooling.release.publish import digest


def prepare(directory: Path, tag: str, repo: str) -> None:
    """Add version-bound scripts, WinGet metadata, and mandatory archive checksums."""
    for name in ("install.sh", "install.ps1"):
        source = Path(name).read_text(encoding="utf-8")
        default = "version=''" if name.endswith(".sh") else "[string]$Version = ''"
        if source.count(default) != 1:
            raise ValueError(f"missing installer version default: {name}")
        source = source.replace(default, default[:-1] + tag.removeprefix("v") + "'", 1)
        (directory / name).write_text(source, encoding="utf-8")
    if set(WINGET_MANIFESTS) <= set(release_files(tag, signed=False)):
        archive = directory / f"ethernity-{tag}-windows-x64.zip"
        url = f"https://github.com/{repo}/releases/download/{tag}/{archive.name}"
        for name, text in winget.manifests(archive, tag, url).items():
            (directory / name).write_text(text, encoding="utf-8")
    names = tuple(name for name in release_files(tag, signed=False) if name != "SHA256SUMS")
    files = validate_files(directory, names)
    (directory / "SHA256SUMS").write_text(
        "".join(f"{digest(path)}  {path.name}\n" for path in sorted(files)), encoding="ascii"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path("release-files"))
    parser.add_argument("--tag", required=True)
    parser.add_argument("--repo", default="MinorGlitch/ethernity")
    args = parser.parse_args()
    prepare(args.directory, args.tag, args.repo)


if __name__ == "__main__":
    main()
