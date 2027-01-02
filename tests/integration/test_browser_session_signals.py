"""A shutdown signal sent to browser sessions never stops a save halfway through."""

from __future__ import annotations

import asyncio
import os
import signal

import psutil
import pytest

from tests.support.terminal_session import browser_tab, wait_until, write_process


@pytest.mark.parametrize("target", ["every-process", "sessions-only"])
@pytest.mark.parametrize("phase", ["rendering", "saving"])
async def test_sigterm_respects_the_final_save_boundary(tmp_path, target, phase) -> None:
    out = tmp_path / "out"
    async with write_process(
        tmp_path,
        "desk_browser_write_server.py",
        phase,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
    ) as server:
        assert server.stdout is not None
        link = await asyncio.wait_for(server.stdout.readline(), 30)
        async with browser_tab(tmp_path, link):
            sessions = psutil.Process(server.pid).children(recursive=True)
            assert sessions
            assert list(out.iterdir())
            if target == "every-process":
                os.killpg(server.pid, signal.SIGTERM)
            else:
                for session in sessions:
                    session.terminate()

            # Earlier writes have no release. Only cancellation lets the session end.
            if phase == "saving":
                await wait_until((tmp_path / "told-by-signal").exists)
                if target == "every-process":
                    await wait_until((tmp_path / "told-by-server").exists)
                ended, _ = await asyncio.to_thread(psutil.wait_procs, sessions, 0.2)
                assert not ended
                (tmp_path / "release").touch()

            _, alive = await asyncio.to_thread(psutil.wait_procs, sessions, 15)
            assert not alive
            if target == "every-process":
                assert await asyncio.wait_for(server.wait(), 15) == 0
            else:
                assert server.returncode is None

    if phase == "saving":
        assert list(out.iterdir()) == [out / "backup-test"]
        assert (out / "backup-test" / "sheet.pdf").read_text() == "shard"
    else:
        assert not list(out.iterdir())
