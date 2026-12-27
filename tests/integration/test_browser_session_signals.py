"""A shutdown signal sent to browser sessions never stops a save halfway through."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import signal
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import aiohttp
import psutil
import pytest

from tests.support.environment import home_environment

if sys.platform == "win32":
    pytest.skip("Windows does not send these signals", allow_module_level=True)

SERVER = Path(__file__).parents[1] / "support" / "desk_browser_write_server.py"

# A system shutdown or a service manager signals every process, not only the server.
TARGETS = pytest.mark.parametrize("target", ["every-process", "sessions-only"])


async def wait_for_file(path: Path) -> None:
    async with asyncio.timeout(30):
        while not path.exists():
            await asyncio.sleep(0.02)


@contextlib.asynccontextmanager
async def writing_session(
    directory: Path, phase: str
) -> AsyncIterator[tuple[asyncio.subprocess.Process, list[psutil.Process]]]:
    """Run ``--web`` as its own process group, with one browser tab in the middle of a write."""
    (directory / "input.txt").write_text("test input")
    (directory / "out").mkdir()
    python_path = filter(None, (os.environ.get("PYTHONPATH"), str(SERVER.parents[2])))
    server = await asyncio.create_subprocess_exec(
        sys.executable,
        str(SERVER),
        str(directory),
        phase,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        env={
            **os.environ,
            **home_environment(directory / "home"),
            "XDG_CONFIG_HOME": str(directory / "config"),
            "PYTHONPATH": os.pathsep.join(python_path),
        },
        start_new_session=True,
    )
    try:
        assert server.stdout is not None
        line = await asyncio.wait_for(server.stdout.readline(), 30)
        link = re.search(r"(http://127\.0\.0\.1:\d+)/\?token=\S+", line.decode())
        assert link is not None
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
            await client.get(link[0])
            async with client.ws_connect(f"{link[1]}/ws", origin=link[1]):
                await wait_for_file(directory / "started")
                yield server, psutil.Process(server.pid).children(recursive=True)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(server.pid, signal.SIGKILL)
        await server.wait()


def terminate(
    target: str, server: asyncio.subprocess.Process, sessions: list[psutil.Process]
) -> None:
    if target == "every-process":
        os.killpg(server.pid, signal.SIGTERM)
    else:
        for session in sessions:
            session.terminate()


async def check_ended(
    target: str, server: asyncio.subprocess.Process, sessions: list[psutil.Process]
) -> None:
    _, alive = await asyncio.to_thread(psutil.wait_procs, sessions, 15)
    assert not alive
    if target == "every-process":
        assert await asyncio.wait_for(server.wait(), 15) == 0
    else:
        assert server.returncode is None


@TARGETS
def test_sigterm_during_the_final_save_finishes_it(tmp_path, target) -> None:
    async def check() -> None:
        async with writing_session(tmp_path, "saving") as (server, sessions):
            assert sessions
            terminate(target, server, sessions)
            await wait_for_file(tmp_path / "told-by-signal")
            if target == "every-process":
                await wait_for_file(tmp_path / "told-by-server")
            ended, _ = await asyncio.to_thread(psutil.wait_procs, sessions, 0.2)
            assert not ended
            (tmp_path / "release").touch()
            await check_ended(target, server, sessions)
        assert [path.name for path in (tmp_path / "out").iterdir()] == ["backup-test"]
        assert (tmp_path / "out" / "backup-test" / "sheet.pdf").read_text() == "recovery sheet"

    asyncio.run(check())


@TARGETS
def test_sigterm_before_the_final_save_cancels_the_write(tmp_path, target) -> None:
    async def check() -> None:
        async with writing_session(tmp_path, "rendering") as (server, sessions):
            assert list((tmp_path / "out").iterdir()) != []
            terminate(target, server, sessions)
            # Nothing releases the write: only cancelling it lets the session end.
            await check_ended(target, server, sessions)
        assert list((tmp_path / "out").iterdir()) == []

    asyncio.run(check())
