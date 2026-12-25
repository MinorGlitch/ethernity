"""Install, upgrade and remove the .deb and .rpm in clean distribution containers."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from tooling.release import linux_packages, smoke
from tooling.release.install_smoke import run

PREVIOUS = "0.0.1"
INSTALLED = ("/usr/bin/ethernity", "/usr/lib/ethernity")


@dataclass(frozen=True)
class Distribution:
    packager: str
    image: str
    install: tuple[str, ...]
    remove: tuple[str, ...]


# The containers have no network, so a missing dependency fails the installation.
DISTRIBUTIONS = (
    Distribution(
        "deb",
        "ubuntu:22.04@sha256:f8094bc50f643efc04935a4bc01e4050c7e117cfaefc6653c8215aa876f7762f",
        ("apt-get", "install", "--yes", "--no-install-recommends"),
        ("apt-get", "remove", "--yes"),
    ),
    Distribution(
        "rpm",
        "fedora:44@sha256:15da97ed9aa94dd3d92c3925eb89520f6c80e07ea7ee24cba848d1f8b6912b3e",
        ("dnf", "install", "--assumeyes", "--disablerepo=*", "--setopt=install_weak_deps=False"),
        ("dnf", "remove", "--assumeyes"),
    ),
)


def previous_packages(directory: Path, arch: str, nfpm: Path) -> Path:
    """A small older version proves that an upgrade removes files we no longer ship."""
    source = directory / "previous"
    source.mkdir()
    executable = source / "ethernity"
    executable.write_text(f"#!/bin/sh\necho 'ethernity {PREVIOUS}'\n", encoding="ascii")
    executable.chmod(0o755)
    (source / "obsolete.txt").write_text("old version only", encoding="ascii")
    output = directory / "packages"
    linux_packages.build(source, output, f"v{PREVIOUS}", arch, nfpm)
    return output


@contextmanager
def container(image: str, *mounts: str) -> Iterator[tuple[str, ...]]:
    volumes = [argument for mount in mounts for argument in ("--volume", mount)]
    identifier = run(
        "docker", "run", "--detach", "--rm", "--network", "none", *volumes, image, "sleep", "600"
    ).splitlines()[-1]
    try:
        yield ("docker", "exec", identifier)
    finally:
        subprocess.run(["docker", "rm", "--force", identifier], check=True, capture_output=True)


def check_package(distribution: Distribution, packages: Path, tag: str, arch: str) -> None:
    version = tag.removeprefix("v")
    fixture = smoke.FIXTURE.resolve()
    with container(
        distribution.image, f"{packages}:/packages:ro", f"{fixture}:/fixture:ro"
    ) as execute:
        for release in (PREVIOUS, version):
            package = f"/packages/ethernity-v{release}-linux-{arch}.{distribution.packager}"
            run(*execute, *distribution.install, package)
            assert run(*execute, "ethernity", "--version") == f"ethernity {release}"
        run(*execute, "test", "!", "-e", "/usr/lib/ethernity/obsolete.txt")
        run(*execute, *smoke.restore_command("ethernity", Path("/fixture"), Path("/tmp/restored")))
        checksums = run(
            *execute, "sh", "-c", "cd /tmp/restored && find . -type f -exec sha256sum {} +"
        )
        restored = {
            path.removeprefix("./"): digest
            for digest, path in (line.split(maxsplit=1) for line in checksums.splitlines())
        }
        if restored != smoke.expected_files():
            raise ValueError("installed package did not recover the exact frozen file contents")
        run(*execute, *distribution.remove, "ethernity")
        for path in INSTALLED:
            run(*execute, "test", "!", "-e", path)
    print(f"{distribution.packager}/{arch}: install, upgrade, restore and remove passed")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--arch", required=True, choices=linux_packages.ARCHITECTURES)
    parser.add_argument("--nfpm", type=Path, required=True)
    parser.add_argument("--packages", type=Path, default=Path.cwd())
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="ethernity-packages-") as temporary:
        packages = previous_packages(Path(temporary).resolve(), args.arch, args.nfpm.resolve())
        for distribution in DISTRIBUTIONS:
            name = f"ethernity-{args.tag}-linux-{args.arch}.{distribution.packager}"
            shutil.copy(args.packages / name, packages)
        with ThreadPoolExecutor() as pool:
            checks = [
                pool.submit(check_package, distribution, packages, args.tag, args.arch)
                for distribution in DISTRIBUTIONS
            ]
            for check in checks:
                check.result()


if __name__ == "__main__":
    main()
