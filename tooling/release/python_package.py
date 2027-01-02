"""Recover verified PyPI files from a published release, without rebuilding."""

from __future__ import annotations

import argparse
import shutil
import tempfile
from pathlib import Path

from tooling.release import checksums
from tooling.release.github import GitHub
from tooling.release.inventory import CHECKSUMS, SIGNATURE, validate_tag


def prepare(repo: str, tag: str, destination: Path) -> None:
    version = validate_tag(tag, tag.removeprefix("v"))
    github = GitHub(repo)
    release = github.release(tag)
    if release is None or release["draft"] or release["prerelease"]:
        raise ValueError("PyPI publication requires a published stable GitHub release")
    destination.mkdir(parents=True, exist_ok=True)
    if any(destination.iterdir()):
        raise ValueError("Python distribution directory must be empty")
    names = (
        (f"ethernity-source-{tag}.tar.gz", f"ethernity_backup-{version}.tar.gz"),
        (
            f"ethernity_backup-{version}-py3-none-any.whl",
            f"ethernity_backup-{version}-py3-none-any.whl",
        ),
    )
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        for name in (CHECKSUMS, SIGNATURE):
            github.download(tag, name, directory)
        sums = checksums.signed(directory, repo, tag)
        archives = [github.download(tag, source, directory) for source, _ in names]
        checksums.check(archives, sums)
        for archive, (_, target) in zip(archives, names, strict=True):
            shutil.copyfile(archive, destination / target)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--directory", type=Path, default=Path("python-dist"))
    args = parser.parse_args()
    prepare(args.repo, args.tag, args.directory)


if __name__ == "__main__":
    main()
