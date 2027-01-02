from __future__ import annotations

import asyncio
import contextlib
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import aiohttp
import psutil
import pytest
from aiohttp.test_utils import TestClient, TestServer
from tooling.release.browser_smoke import check_browser, expect_screen
from tooling.release.desktop_smoke import check_desktop

from ethernity.app import browser
from ethernity.app.desktop_session import DesktopStatus

pytestmark = pytest.mark.portability

APPS = Path(__file__).parents[1] / "support" / "apps"


@pytest.fixture(params=["direct", "launcher"])
def interpreter(tmp_path, request) -> list[str]:
    if request.param == "direct":
        return [sys.executable]
    # Model the persistent interpreter child of Windows virtualenv launchers.
    wrapper = tmp_path / "launcher.py"
    wrapper.write_text(
        "import subprocess, sys\nsys.exit(subprocess.call([sys.executable, *sys.argv[1:]]))\n"
    )

    return [sys.executable, str(wrapper)]


@contextlib.asynccontextmanager
async def local_client(
    server: browser.LocalServer, *, authenticate: bool = True
) -> AsyncIterator[TestClient]:
    async with TestClient(TestServer(await server._make_app())) as client:
        assert client.server.port is not None
        server.port = client.server.port
        server.public_url = str(client.make_url("/")).rstrip("/")
        if authenticate:
            response = await client.get(f"/?token={server.token}")
            assert response.status == 200
        yield client


async def test_browser_launches_app_and_cleans_up_disconnected_tabs(interpreter) -> None:
    await check_browser([*interpreter, "-m", "ethernity"])


@pytest.mark.skipif(sys.platform not in {"darwin", "win32"}, reason="Native desktop platforms")
async def test_desktop_launch_opens_browser_and_quits_explicitly() -> None:
    await check_desktop([sys.executable, "-m", "ethernity.desktop"])


@pytest.mark.parametrize("input_reader", ["native", "windows-pipe"])
async def test_desktop_stays_open_for_other_tabs_and_refreshes(input_reader) -> None:
    command = (
        [sys.executable, str(APPS / "desktop_pipe_app.py")]
        if input_reader == "windows-pipe"
        else None
    )
    statuses = []
    server = browser.LocalServer(0, on_status=statuses.append, command=command)
    async with local_client(server) as client:
        first = await client.ws_connect("/ws", origin=server.public_url)
        second = await client.ws_connect("/ws", origin=server.public_url)
        await expect_screen(first, "Turn files into pages")
        await expect_screen(second, "Turn files into pages")
        services = tuple(server.services)
        assert len(services) == 2
        await first.close()
        async with asyncio.timeout(10):
            while len(server.services) == 2:
                await asyncio.sleep(0.02)
        assert len(server.services) == 1
        await second.send_json(["stdin", "\r"])
        await expect_screen(second, "more options")
        await second.close()
        try:
            await asyncio.wait_for(asyncio.gather(*(s.closed.wait() for s in services)), 10)
        finally:
            # Reap a broken implementation too, without hiding the failed exit assertion.
            await asyncio.gather(*(s.stop() for s in services if not s.closed.is_set()))
        assert not server.quit_requested.is_set()
        assert not server.services
        assert not server.websockets
        async with client.ws_connect("/ws", origin=server.public_url) as refreshed:
            await expect_screen(refreshed, "Turn files into pages")
            await refreshed.send_json(["stdin", "q"])
            await asyncio.wait_for(server.quit_requested.wait(), 10)
            await asyncio.wait_for(server.shutdown_desktop(), 10)
        assert server.quitting
        assert statuses[-1].text == "Quitting"
        response = await client.get("/ws", headers={"Origin": server.public_url})
        assert response.status == 503


async def test_browser_scroll_reports_move_one_cell_each() -> None:
    server = browser.LocalServer(0, command=[sys.executable, str(APPS / "browser_scroll_app.py")])
    async with (
        local_client(server) as client,
        client.ws_connect("/ws?width=120&height=36", origin=server.public_url) as ws,
    ):
        await expect_screen(ws, "SCROLL=0")
        await ws.send_json(["stdin", "\x1b[<65;40;15M" * 20])
        await expect_screen(ws, "SCROLL=20")
        await ws.send_json(["stdin", "\x1b[<64;40;15M" * 5])
        await expect_screen(ws, "SCROLL=15")


async def test_server_starts_the_given_command_and_reports_its_activity() -> None:
    statuses: list[DesktopStatus] = []
    server = browser.LocalServer(
        0, on_status=statuses.append, command=[sys.executable, str(APPS / "shell_app.py")]
    )
    async with local_client(server) as client:
        async with client.ws_connect("/ws", origin=server.public_url) as tab:
            await expect_screen(tab, "The app that was asked for")
            async with asyncio.timeout(10):
                while DesktopStatus("Running", True) not in statuses:
                    await asyncio.sleep(0.02)
        async with asyncio.timeout(10):
            while server.services:
                await asyncio.sleep(0.02)
        assert statuses[-1] == DesktopStatus("Ready", False)


@pytest.fixture
async def unrelated_child():
    # This existing process launches another interpreter only after the snapshot.
    # Windows virtualenv launchers can do the same while Popen is returning.
    unrelated = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import subprocess, sys\n"
        "print('ready', flush=True)\n"
        "sys.stdin.readline()\n"
        "with subprocess.Popen([sys.executable, '-c', "
        "'import os, sys; print(os.getpid(), flush=True); sys.stdin.read()'], "
        "stdin=subprocess.PIPE) as child:\n"
        "    sys.stdin.read()\n"
        "    child.communicate(timeout=5)\n",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    assert unrelated.stdin is not None
    assert unrelated.stdout is not None
    try:
        greeting = await asyncio.wait_for(unrelated.stdout.readline(), 10)
        assert greeting in (b"ready\n", b"ready\r\n")

        roots = set(psutil.Process().children())
        assert psutil.Process(unrelated.pid) in roots
        unrelated.stdin.write(b"launch\n")
        await unrelated.stdin.drain()
        interpreter = psutil.Process(int(await asyncio.wait_for(unrelated.stdout.readline(), 10)))

        yield roots, interpreter
        assert unrelated.returncode is None
    finally:
        unrelated.stdin.close()
        await asyncio.wait_for(unrelated.communicate(), 10)
    assert unrelated.returncode == 0


async def test_stopping_server_closes_active_app(interpreter, unrelated_child) -> None:
    existing_roots, other_child = unrelated_child
    server = browser.LocalServer(0, command=[*interpreter, "-m", "ethernity"])
    async with (
        local_client(server) as client,
        client.ws_connect("/ws", origin=server.public_url) as ws,
    ):
        await expect_screen(ws, "Turn files into pages")
        (root,) = set(psutil.Process().children()) - existing_roots
        session_processes = [root, *root.children(recursive=True)]
        await asyncio.wait_for(asyncio.gather(client.server.close(), ws.receive()), 15)
        _, alive = await asyncio.to_thread(psutil.wait_procs, session_processes, timeout=5)
        assert not alive
        assert other_child.is_running()


async def test_unresponsive_child_is_stopped_without_shell_quoting(
    monkeypatch, tmp_path, interpreter
) -> None:
    script = tmp_path / "child & data.py"
    script.write_text(
        "import signal, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "sys.stdout.buffer.write(b'__GANGLION__\\nD\\x00\\x00\\x00\\x05ready')\n"
        "sys.stdout.buffer.flush()\n"
        "time.sleep(60)\n"
    )
    monkeypatch.setattr(browser, "STOP_TIMEOUT", 0.1)

    async def ignore(*args) -> None:
        pass

    ready = asyncio.Event()

    async def receive(data: bytes) -> None:
        assert data == b"ready"
        ready.set()

    server = browser.LocalServer(0)
    service = browser.LocalAppService(
        "ethernity",
        app_arguments=[*interpreter, str(script)],
        write_bytes=receive,
        write_str=ignore,
        close=ignore,
        download_manager=server.download_manager,
    )
    await service.start(80, 24)
    process = service._process
    assert process is not None
    descendants = []
    try:
        await asyncio.wait_for(ready.wait(), 10)
        descendants = psutil.Process(process.pid).children(recursive=True)
        if len(interpreter) > 1:
            assert descendants
        await asyncio.wait_for(service.stop(), 5)
        assert process.returncode is not None
        _, alive = await asyncio.to_thread(psutil.wait_procs, descendants, timeout=5)
        assert not alive
    finally:
        for descendant in descendants:
            with contextlib.suppress(psutil.NoSuchProcess):
                descendant.kill()
        if process.returncode is None:
            process.kill()
        await process.wait()


async def test_browser_access_and_offline_assets() -> None:
    server = browser.LocalServer(0)
    async with local_client(server, authenticate=False) as client:
        for path in ("/", "/ws", "/static/app.js", "/download/missing", "/?token=wrong"):
            assert (await client.get(path)).status == 403
        response = await client.get(f"/?token={server.token}", allow_redirects=False)
        assert response.status == 302
        assert response.headers["Location"] == "/"
        assert response.cookies[server.cookie_name]["httponly"]
        assert response.cookies[server.cookie_name]["samesite"] == "Strict"
        response = await client.get("/")
        assert response.status == 200
        html = await response.text()
        assert "<title>Ethernity</title>" in html
        assert "https://" not in html
        assert "no-store" in response.headers["Cache-Control"]
        assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
        for asset in ("/static/app.js", "/static/app.css"):
            response = await client.get(asset)
            assert response.status == 200
            assert len(await response.read()) > 100
        assert (await client.get("/", headers={"Host": "attacker.example"})).status == 403
        assert (await client.get("/", headers={"Origin": "https://attacker.example"})).status == 403
        for origin in (None, "null", "https://attacker.example"):
            headers = {} if origin is None else {"Origin": origin}
            with pytest.raises(aiohttp.WSServerHandshakeError) as error:
                await client.ws_connect("/ws", headers=headers)
            assert error.value.status == 403
        with pytest.raises(aiohttp.WSServerHandshakeError) as error:
            await client.ws_connect("/ws?width=bad", origin=server.public_url)
        assert error.value.status == 400


@pytest.mark.parametrize("frozen", [False, True])
def test_browser_relaunches_current_installation(monkeypatch, frozen) -> None:
    executable = "C:/Program Files/Ethernity & notes/ethernity.exe"
    monkeypatch.setattr(sys, "executable", executable)
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    assert browser.app_command() == [executable, *([] if frozen else ["-m", "ethernity"])]


@pytest.mark.parametrize("suffix", ["", ".exe"])
def test_desktop_relaunches_sibling_console_executable(monkeypatch, tmp_path, suffix) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / f"ethernity-desktop{suffix}"))
    assert browser.app_command() == [str(tmp_path / f"ethernity{suffix}")]


@pytest.mark.parametrize("quit_app", [False, True], ids=["close-tab", "quit-app"])
@pytest.mark.parametrize("input_reader", ["native", "windows-pipe"])
async def test_desktop_shutdown_finishes_file_commit_and_reports_status(
    tmp_path, quit_app, input_reader
) -> None:
    (tmp_path / "input.txt").write_text("test input")
    (tmp_path / "out").mkdir()
    saved = tmp_path / "out" / "backup-test" / "sheet.pdf"
    name = (
        "desktop_write_app.py" if input_reader == "windows-pipe" else "desk_terminal_write_app.py"
    )

    statuses = []
    server = browser.LocalServer(
        0,
        on_status=statuses.append,
        command=[sys.executable, str(APPS / name), str(tmp_path), "saving"],
    )
    async with (
        local_client(server) as client,
        client.ws_connect("/ws", origin=server.public_url) as ws,
        asyncio.TaskGroup() as tasks,
    ):
        try:
            async with asyncio.timeout(15):
                while not (tmp_path / "started").exists() or not any(s.busy for s in statuses):
                    await asyncio.sleep(0.02)
            (service,) = server.services
            process = service._process
            assert process is not None
            if quit_app:
                server.quit_requested.set()
                shutdown = tasks.create_task(server.shutdown_desktop())
            else:
                await ws.close()
                shutdown = tasks.create_task(service.closed.wait())
            async with asyncio.timeout(10):
                while not (tmp_path / "told-by-server").exists():
                    await asyncio.sleep(0.02)
            # The desk has heard the shutdown request and still owns the commit.
            assert not shutdown.done()
            assert not saved.parent.exists()
            assert not service.closed.is_set()
            (tmp_path / "release").touch()
            await asyncio.wait_for(shutdown, 10)
            assert process.returncode == 0
            assert saved.read_text() == "shard"
            assert not server.services
            running = statuses.index(DesktopStatus("Running", busy=True))
            after = DesktopStatus("Quitting", busy=True) if quit_app else DesktopStatus("Ready")
            assert after in statuses[running:], statuses
            assert all(str(tmp_path) not in s.text for s in statuses)
        finally:
            (tmp_path / "release").touch()


@pytest.mark.skipif(sys.platform not in {"darwin", "win32"}, reason="Native desktop platforms")
async def test_native_status_icon_animates_during_work_and_stops_when_idle() -> None:
    script = APPS / "desktop_animation.py"
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(script),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), 15)
        assert process.returncode == 0, output.decode(errors="replace")
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
