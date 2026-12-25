"""The desk in a Python process of its own, as a user starts it."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from tests.support.environment import home_environment

ROOT = Path(__file__).parents[3]


def _start(home: Path, *command: str, **environment: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *command],
        cwd=ROOT,
        env={
            **os.environ,
            **home_environment(home),
            "XDG_CONFIG_HOME": str(home / "settings"),
            **environment,
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.portability
def test_a_worker_of_the_desk_can_run_a_disposable_process(tmp_path: Path) -> None:
    """Only a fresh process shows this: here other tests have prepared the runtime already."""

    reply = tmp_path / "reply.txt"
    finished = _start(
        tmp_path, "-m", "tests.ui.desk.worker_app", str(reply), str(DEFAULT_CONFIG_PATH)
    )
    assert finished.returncode == 0, finished.stderr
    assert reply.read_text(encoding="utf-8") == "42"


@pytest.mark.portability
@pytest.mark.parametrize(
    ("columns", "lines", "key"), [(120, 36, "q"), (120, 36, "ctrl+c"), (80, 24, "ctrl+c")]
)
def test_python_dash_m_starts_the_desk_and_a_key_quits_it(
    tmp_path: Path, columns: int, lines: int, key: str
) -> None:
    finished = _start(
        tmp_path,
        "-m",
        "ethernity",
        TEXTUAL_DRIVER="textual.drivers.headless_driver:HeadlessDriver",
        TEXTUAL_PRESS=key,
        COLUMNS=str(columns),
        LINES=str(lines),
    )
    assert finished.returncode == 0, finished.stderr
    # A crash report would be here. The desk itself writes nothing outside its screen.
    assert finished.stderr == ""
