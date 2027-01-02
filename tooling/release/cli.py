"""Commands used by the release workflow, with policy outside YAML."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path

from tooling.release import checksums
from tooling.release.github import GitHub
from tooling.release.inventory import matrix, release_files, validate_files
from tooling.release.precheck import check_master
from tooling.release.publish import publish


def verify_published(tag: str) -> None:
    github = GitHub(os.environ["GITHUB_REPOSITORY"])
    sha = os.environ["RELEASE_COMMIT_SHA"]
    check_master(tag, sha)
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        for name in release_files(tag):
            github.download(tag, name, directory)
        files = validate_files(directory, release_files(tag))
        checksums.check(files, checksums.signed(directory, github.repo, tag))
    check_master(tag, sha)


def publish_release(directory: Path, tag: str) -> None:
    files = validate_files(directory, release_files(tag))
    checksums.check(files, checksums.read(directory))
    sha = os.environ["RELEASE_COMMIT_SHA"]
    publish(
        GitHub(os.environ["GITHUB_REPOSITORY"]),
        tag,
        files,
        sha=sha,
        prerelease=os.environ["RELEASE_PRERELEASE"] == "true",
        draft=os.environ["RELEASE_DRAFT"] == "true",
        recheck=lambda: check_master(tag, sha),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("matrix", "sign", "publish", "verify-published"))
    parser.add_argument("--tag", default=os.environ.get("RELEASE_TAG", ""))
    parser.add_argument("--directory", type=Path, default=Path("release-files"))
    args = parser.parse_args()
    if args.command == "matrix":
        print(json.dumps(matrix()))
    elif args.command == "sign":
        checksums.sign(args.directory, f"https://github.com/{os.environ['GITHUB_WORKFLOW_REF']}")
    elif args.command == "verify-published":
        verify_published(args.tag)
    else:
        publish_release(args.directory, args.tag)


if __name__ == "__main__":
    main()
