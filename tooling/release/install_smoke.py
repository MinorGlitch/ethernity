"""Exercise the install script against the real platform archive in disposable paths."""

from __future__ import annotations

import io
import os
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import IO

from tooling.release import smoke
from tooling.release.publish import digest

ROOT = Path(__file__).resolve().parents[2]


def run(*args: str, success: bool = True, stdin: IO[bytes] | None = None) -> str:
    result = subprocess.run(
        args,
        stdin=stdin,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
        timeout=180,
    )
    if (result.returncode == 0) != success:
        raise AssertionError(f"Unexpected result for {args}:\n{result.stdout}\n{result.stderr}")
    return result.stdout.strip()


def fixture(directory: Path, tag: str, target: str, arch: str, *, broken: bool = False) -> Path:
    """A runnable previous version proves stale files are removed on upgrade."""
    stem = f"ethernity-{tag}-{target}-{arch}"
    tree = directory / stem
    tree.mkdir()
    (tree / "obsolete.txt").write_text("old version only", encoding="ascii")
    version = tag.removeprefix("v")
    if target == "windows":
        source = directory / f"{tag}.cs"
        source.write_text(
            'class Program { static int Main() { System.Console.WriteLine("ethernity '
            + version
            + '"); return '
            + ("1" if broken else "0")
            + "; } }",
            encoding="ascii",
        )
        compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        run(str(compiler), "/nologo", f"/out:{tree / 'ethernity.exe'}", str(source))
        archive = directory / f"{stem}.zip"
        with zipfile.ZipFile(archive, "w") as stream:
            for path in tree.iterdir():
                stream.write(path, f"{stem}/{path.name}")
    else:
        executable = tree / "ethernity"
        executable.write_text(
            f"#!/bin/sh\nprintf 'ethernity {version}\\n'\nexit {int(broken)}\n", encoding="ascii"
        )
        executable.chmod(0o755)
        archive = directory / f"{stem}.tar.gz"
        with tarfile.open(archive, "w:gz") as stream:
            stream.add(tree, arcname=stem)
    return archive


def invalid_archive(directory: Path, tag: str, target: str, arch: str, member: str) -> Path:
    """Archives with a valid checksum must still pass layout and executable checks."""
    stem = f"ethernity-{tag}-{target}-{arch}"
    archive = directory / f"{stem}.tar.gz"
    with tarfile.open(archive, "w:gz") as stream:
        entry = tarfile.TarInfo(f"{stem}/{member}")
        entry.size = 7
        stream.addfile(entry, io.BytesIO(b"invalid"))
    return archive


def pipe(*args: str, success: bool = True) -> str:
    """Run the script as the one-line command does: its text goes straight into the shell."""
    with (ROOT / "install.sh").open("rb") as script:
        return run("sh", "-s", "--", *args, success=success, stdin=script)


def reject_foreign_uninstall(root: Path, options: tuple[str, ...]) -> None:
    root.mkdir()
    (root / "my-files.txt").write_text("keep", encoding="ascii")
    pipe(*options, "--uninstall", success=False)
    assert (root / "my-files.txt").read_text(encoding="ascii") == "keep"
    (root / "my-files.txt").unlink()
    root.rmdir()


def exercise(archive: Path, tag: str, target: str, arch: str, directory: Path) -> None:
    root = directory / "installation with spaces"
    bin_dir = directory / "commands with spaces"
    sentinel = directory / "keep-my-backup.txt"
    sentinel.write_text("keep", encoding="ascii")
    checksums = directory / "SHA256SUMS"
    executable = str(bin_dir / "ethernity")
    options = ("--install-root", str(root), "--bin-dir", str(bin_dir))

    def install(path: Path, version: str, *, success: bool = True, corrupt: bool = False) -> None:
        checksum = "0" * 64 if corrupt else digest(path)
        checksums.write_text(f"{checksum}  {path.name}\n", encoding="ascii")
        files = ("--archive", str(path), "--checksums", str(checksums))
        pipe(*options, "--version", version, *files, success=success)

    try:
        old = fixture(directory, "v0.0.1", target, arch)
        install(old, "0.0.1")
        assert run(executable, "--version") == "ethernity 0.0.1"
        # Mandatory checksum failure must leave the old application intact.
        install(archive, tag, success=False, corrupt=True)
        assert run(executable, "--version") == "ethernity 0.0.1"
        broken = fixture(directory, "v0.0.2", target, arch, broken=True)
        install(broken, "0.0.2", success=False)
        assert run(executable, "--version") == "ethernity 0.0.1"
        for member in ("missing-executable.txt", "../../outside.txt"):
            invalid = invalid_archive(directory, "v0.0.3", target, arch, member)
            install(invalid, "0.0.3", success=False)
            assert not (directory / "outside.txt").exists()
            assert run(executable, "--version") == "ethernity 0.0.1"
        # Upgrade to the real release, then reinstall it. Exercise the installed copy.
        install(archive, tag)
        assert not (root / "current/obsolete.txt").exists()
        assert run(executable, "--version") == f"ethernity {tag.removeprefix('v')}"
        smoke.smoke(executable)
        install(archive, tag)
        assert run(executable, "--version") == f"ethernity {tag.removeprefix('v')}"
        pipe(*options, "--uninstall")
        assert not Path(executable).is_symlink()
        assert not root.exists()
        pipe(*options, "--uninstall")  # Repeated uninstall is harmless.
        assert sentinel.read_text(encoding="ascii") == "keep"
        # An arbitrary directory must never become an uninstall target.
        reject_foreign_uninstall(root, options)
        print(f"{target}/{arch}: install, failed upgrade, upgrade, reinstall and uninstall passed")
    finally:
        if (root / ".ethernity-install").exists():
            pipe(*options, "--uninstall")


def main() -> None:
    tag = os.environ["RELEASE_TAG"]
    target = os.environ["TARGET_OS"]
    arch = os.environ["TARGET_ARCH"]
    archive = Path(f"ethernity-{tag}-{target}-{arch}.tar.gz").resolve()
    with tempfile.TemporaryDirectory(prefix="ethernity-install-check-") as temp:
        exercise(archive, tag, target, arch, Path(temp))


if __name__ == "__main__":
    main()
