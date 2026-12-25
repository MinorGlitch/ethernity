"""Build the .deb and .rpm from the same verified PyInstaller output as the Linux archive."""

from __future__ import annotations

import argparse
import os
import subprocess
from pathlib import Path

from packaging.version import Version

from tooling.release.inventory import LINUX_PACKAGES, TARGETS, validate_tag

ROOT = Path(__file__).resolve().parents[2]
ARCHITECTURES = {"x64": "amd64", "arm64": "arm64"}


def package_version(version: Version) -> str:
    """Mark pre-releases with a tilde, which apt and rpm sort before the final release."""
    text = ".".join(map(str, version.release))
    if version.pre:
        text += "~" + "".join(map(str, version.pre))
    if version.post is not None:
        text += f".post{version.post}"
    if version.dev is not None:
        text += f"~~dev{version.dev}"
    return text


def build(source: Path, output: Path, tag: str, arch: str, nfpm: Path) -> list[Path]:
    version = package_version(validate_tag(tag, tag.removeprefix("v")))
    if not (source / "ethernity").is_file():
        raise ValueError(f"Missing PyInstaller executable: {source / 'ethernity'}")
    target = next(
        target for target in TARGETS if (target.target_os, target.target_arch) == ("linux", arch)
    )
    output.mkdir(parents=True, exist_ok=True)
    environment = dict(
        os.environ,
        PACKAGE_ARCH=ARCHITECTURES[arch],
        PACKAGE_SOURCE=str(source.resolve()),
        PACKAGE_VERSION=version,
    )
    results = []
    for packager in LINUX_PACKAGES:
        result = output.resolve() / f"{target.stem(tag)}.{packager}"
        subprocess.run(
            [
                str(nfpm),
                "package",
                "--config",
                "packaging/linux/nfpm.yaml",
                "--packager",
                packager,
                "--target",
                str(result),
            ],
            cwd=ROOT,
            env=environment,
            check=True,
        )
        results.append(result)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--arch", required=True, choices=ARCHITECTURES)
    parser.add_argument("--nfpm", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path.cwd())
    parser.add_argument("--dist", type=Path, default=Path("dist/ethernity"))
    args = parser.parse_args()
    nfpm = args.nfpm.resolve()
    for result in build(args.dist, args.output, args.tag, args.arch, nfpm):
        print(f"Created {result}")


if __name__ == "__main__":
    main()
