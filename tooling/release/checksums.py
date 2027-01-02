"""One signed list of checksums covers every file of a release."""

from __future__ import annotations

import re
from pathlib import Path

from tooling.release.github import run
from tooling.release.inventory import CHECKSUMS, SIGNATURE
from tooling.release.publish import digest

OIDC_ISSUER = "https://token.actions.githubusercontent.com"


def write(directory: Path, files: list[Path]) -> None:
    lines = [f"{digest(path)}  {path.name}\n" for path in sorted(files)]
    (directory / CHECKSUMS).write_text("".join(lines), encoding="ascii")


def sign(directory: Path, identity: str) -> None:
    """Sign the list as this workflow, and check the new signature right away."""
    bundle, sums = str(directory / SIGNATURE), str(directory / CHECKSUMS)
    run("cosign", "sign-blob", "--yes", "--bundle", bundle, sums)
    _verify_signature(directory, "--certificate-identity", identity)


def signed(directory: Path, repo: str, tag: str) -> dict[str, str]:
    """The checksum of each file by its name, when our release workflow signed the list."""
    workflow = re.escape(f"https://github.com/{repo}/.github/workflows/pyinstaller.yml")
    identity = f"^{workflow}@refs/(tags/{re.escape(tag)}|heads/master)$"
    _verify_signature(directory, "--certificate-identity-regexp", identity)
    return read(directory)


def read(directory: Path) -> dict[str, str]:
    lines = (directory / CHECKSUMS).read_text(encoding="ascii").splitlines()
    sums = {name: checksum for checksum, name in (line.split("  ", 1) for line in lines)}
    if len(sums) != len(lines):
        raise ValueError(f"{CHECKSUMS} lists a file twice")
    return sums


def check(files: list[Path], sums: dict[str, str]) -> None:
    """Stop unless the list has every file as it is. It cannot have itself or its signature."""
    for path in files:
        if path.name not in (CHECKSUMS, SIGNATURE) and sums.get(path.name) != digest(path):
            raise ValueError(f"checksum mismatch: {path.name}")


def _verify_signature(directory: Path, option: str, identity: str) -> None:
    run(
        "cosign",
        "verify-blob",
        "--bundle",
        str(directory / SIGNATURE),
        option,
        identity,
        "--certificate-oidc-issuer",
        OIDC_ISSUER,
        str(directory / CHECKSUMS),
    )
