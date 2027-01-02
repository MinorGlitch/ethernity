"""Invoke the installed module with isolated settings and the suite's process timeout."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from tests import PROJECT_ROOT
from tests.support.commands import cli_subprocess_timeout_seconds


def invoke(workspace: Path, *args: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "ethernity", *map(str, args)],
        cwd=PROJECT_ROOT,
        env={**os.environ, "XDG_CONFIG_HOME": str(workspace / "xdg")},
        capture_output=True,
        text=True,
        check=False,
        timeout=cli_subprocess_timeout_seconds(),
    )


def run_task(workspace: Path, *args: object, config: Path | None = None) -> None:
    options = ("--config", config) if config is not None else ()
    result = invoke(workspace, "run", *options, *args, "--yes")
    assert result.returncode == 0, result.stderr.strip() or result.stdout.strip()
