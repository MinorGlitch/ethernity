"""Prepare the install script, checksums and WinGet manifests from the files being published."""

from __future__ import annotations

import argparse
import zipfile
from pathlib import Path

from tooling.release import checksums, inventory, winget


def prepare(directory: Path, tag: str, repo: str, *, sboms: Path, manifests: Path) -> None:
    """Complete ``directory`` except for the signature. WinGet manifests go to their own folder."""
    source = Path("install.sh").read_text(encoding="utf-8")
    if source.count("version=''") != 1:
        raise ValueError("install.sh must have one default version")
    source = source.replace("version=''", f"version='{tag.removeprefix('v')}'")
    (directory / "install.sh").write_text(source, encoding="utf-8")
    pack(inventory.validate_files(sboms, inventory.sbom_files(tag)), directory, tag)
    written = {inventory.CHECKSUMS, inventory.SIGNATURE}
    names = tuple(name for name in inventory.release_files(tag) if name not in written)
    checksums.write(directory, inventory.validate_files(directory, names))
    if inventory.is_stable(tag):
        archive = directory / f"ethernity-{tag}-windows-x64.zip"
        url = f"https://github.com/{repo}/releases/download/{tag}/{archive.name}"
        manifests.mkdir(parents=True, exist_ok=True)
        for name, text in winget.manifests(archive, tag, url).items():
            (manifests / name).write_text(text, encoding="utf-8")


def pack(sboms: list[Path], directory: Path, tag: str) -> None:
    with zipfile.ZipFile(directory / inventory.sboms_archive(tag), "w") as archive:
        for path in sboms:
            # Without the time of the file, a job that runs again makes the same ZIP.
            entry = zipfile.ZipInfo(path.name)
            entry.external_attr = 0o644 << 16
            archive.writestr(entry, path.read_bytes(), zipfile.ZIP_DEFLATED)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path("release-files"))
    parser.add_argument("--sboms", type=Path, default=Path("release-sboms"))
    parser.add_argument("--manifests", type=Path, default=Path("winget-manifests"))
    parser.add_argument("--tag", required=True)
    parser.add_argument("--repo", default="MinorGlitch/ethernity")
    args = parser.parse_args()
    prepare(args.directory, args.tag, args.repo, sboms=args.sboms, manifests=args.manifests)


if __name__ == "__main__":
    main()
