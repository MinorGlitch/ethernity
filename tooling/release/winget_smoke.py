"""Verify WinGet's ZIP install, upgrade, command alias, and uninstall on Windows."""

from __future__ import annotations

import functools
import http.server
import os
import re
import subprocess
import tempfile
import threading
from pathlib import Path

from tooling.release import smoke, winget
from tooling.release.install_smoke import fixture, run


def uninstall(manifests: Path) -> None:
    run(
        "winget",
        "uninstall",
        "--manifest",
        str(manifests),
        "--scope",
        "user",
        "--purge",
        "--disable-interactivity",
    )


def main() -> None:
    tag = os.environ["RELEASE_TAG"]
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        print(
            "WinGet is published only for stable three-part versions. "
            "Direct installers are tested separately."
        )
        return
    archive = Path(f"ethernity-{tag}-windows-x64.zip").resolve()
    run("winget", "settings", "--enable", "LocalManifestFiles")
    with tempfile.TemporaryDirectory(prefix="ethernity-winget-") as temp:
        directory = Path(temp)
        old = fixture(directory, "v0.0.1", "windows", "x64")
        # Serve only these test archives. Never expose the checkout or user files.
        (directory / archive.name).write_bytes(archive.read_bytes())
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(directory))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        alias = Path(os.environ["LOCALAPPDATA"]) / "Microsoft/WinGet/Links/ethernity.exe"
        if alias.exists() or alias.is_symlink():
            raise AssertionError("WinGet test requires a clean runner without Ethernity")
        # WinGet reads every file in this folder, so the archives are not in it.
        manifests = directory / "manifests"
        manifests.mkdir()
        try:
            for action, path, version in (("install", old, "v0.0.1"), ("upgrade", archive, tag)):
                url = f"http://127.0.0.1:{server.server_port}/{path.name}"
                for name, text in winget.manifests(path, version, url).items():
                    (manifests / name).write_text(text, encoding="utf-8")
                run("winget", "validate", "--manifest", str(manifests))
                run(
                    "winget",
                    action,
                    "--manifest",
                    str(manifests),
                    "--scope",
                    "user",
                    "--accept-package-agreements",
                    "--accept-source-agreements",
                    "--disable-interactivity",
                )
                assert run(str(alias), "--version") == f"ethernity {version.removeprefix('v')}"
            assert not (alias.resolve().parent / "obsolete.txt").exists()
            smoke.smoke(str(alias))
            uninstall(manifests)
            assert not alias.exists() and not alias.is_symlink()
            print("WinGet: install, upgrade, command alias and uninstall passed")
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
            if alias.exists() or alias.is_symlink():
                try:
                    uninstall(manifests)
                except (AssertionError, subprocess.SubprocessError) as error:
                    print(f"WinGet cleanup failed after the test failure: {error}")


if __name__ == "__main__":
    main()
