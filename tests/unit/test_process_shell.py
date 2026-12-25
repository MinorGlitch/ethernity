"""The code that starts and stops the app works with any app, and with the desk."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading

import pytest
from textual.app import App
from textual.drivers.headless_driver import HeadlessDriver

from ethernity.app import desktop_tray
from ethernity.app.bootstrap import run_app
from ethernity.app.desk.app import DeskApp
from ethernity.app.desktop_session import (
    DesktopShutdownRequested,
    publish_activity,
    request_desktop_quit,
    stop_app,
)
from ethernity.config.paths import DEFAULT_CONFIG_PATH

pytestmark = pytest.mark.portability


class StoppableApp(App[None]):
    """What an app offers the process shell: it hears about the stop and ends itself."""

    def __init__(self) -> None:
        super().__init__(driver_class=HeadlessDriver)
        self.requests: list[DesktopShutdownRequested] = []

    def on_desktop_shutdown_requested(self, event: DesktopShutdownRequested) -> None:
        self.requests.append(event)
        self.exit()


class StopsItselfApp(StoppableApp):
    def on_ready(self) -> None:
        stop_app(self)


def test_process_shell_does_not_load_the_app_it_runs() -> None:
    # Other tests load the app, so only a fresh process can tell.
    script = (
        "import sys\n"
        "import ethernity.app.bootstrap, ethernity.app.browser, ethernity.app.desktop_session\n"
        "print(*sorted(name for name in sys.modules if name.startswith('ethernity.app.')))\n"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", script], check=True, capture_output=True, text=True
    ).stdout.split()
    assert loaded == [
        "ethernity.app.bootstrap",
        "ethernity.app.browser",
        "ethernity.app.desktop_session",
    ]


def test_run_app_runs_the_given_app_until_it_is_stopped() -> None:
    app = StopsItselfApp()
    run_app(app)
    assert [event.cancel_write for event in app.requests] == [True]


class CrashingApp(StoppableApp):
    def on_ready(self) -> None:
        raise RuntimeError("a bug")


def test_a_crash_is_reported_and_ends_with_an_error_code(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as ended:
        run_app(CrashingApp())
    assert ended.value.code == 1
    assert "RuntimeError: a bug" in capsys.readouterr().err


@pytest.mark.parametrize(("body", "code"), [("self.exit()", 0), ("raise RuntimeError('a bug')", 1)])
def test_whoever_started_the_app_learns_whether_it_crashed(body: str, code: int) -> None:
    script = (
        "from textual.app import App\n"
        "from ethernity.app.bootstrap import run_app\n"
        "class Ends(App):\n"
        "    def on_ready(self):\n"
        f"        {body}\n"
        "run_app(Ends())\n"
    )
    finished = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "TEXTUAL_DRIVER": "textual.drivers.headless_driver:HeadlessDriver"},
        check=False,
        capture_output=True,
        text=True,
    )
    assert finished.returncode == code, finished.stderr
    assert ("a bug" in finished.stderr) == bool(code)


def test_a_shutdown_request_leaves_the_write_alone_unless_it_says_so() -> None:
    assert not DesktopShutdownRequested().cancel_write


def test_stopping_the_app_cancels_a_write_that_a_closed_tab_left_running() -> None:
    """Ctrl+C in the server's terminal can arrive after the server's own request to finish."""

    async def check() -> None:
        app = DeskApp(settings_file=DEFAULT_CONFIG_PATH)
        async with app.run_test(size=(120, 36)) as pilot:
            write = app.begin_run()
            assert write is not None
            app.post_message(DesktopShutdownRequested())
            await pilot.pause()
            assert not write.cancel_requested
            stop_app(app)
            await pilot.pause()
            assert write.cancel_requested
            # It goes on until the write has cleaned up.
            assert app.is_running
            app.end_run(None)
            async with asyncio.timeout(5):
                while app.is_running:
                    await asyncio.sleep(0.01)

    asyncio.run(check())


def test_activity_and_quitting_need_the_desktop_app() -> None:
    async def check() -> None:
        app = StoppableApp()
        async with app.run_test():
            publish_activity(app, running=True)
            publish_activity(app, running=False)
            assert not request_desktop_quit(app)

    asyncio.run(check())


class IconStandIn:
    """Run the setup callback in a thread and block until stopped, as the native icon does."""

    def __init__(self, *_args, **_kwargs) -> None:
        self.visible = False
        self.stopped = threading.Event()

    def run(self, setup) -> None:
        thread = threading.Thread(target=setup, args=(self,))
        thread.start()
        assert self.stopped.wait(5), "The tray icon was never removed"
        thread.join()

    def stop(self) -> None:
        self.stopped.set()


@pytest.mark.skipif(sys.platform not in {"darwin", "win32"}, reason="Native desktop platforms")
@pytest.mark.parametrize("error", [OSError("no address"), AssertionError("a bug"), None])
def test_desktop_reports_any_failure_and_removes_its_icon(monkeypatch, error) -> None:
    monkeypatch.setattr(desktop_tray.pystray, "Icon", IconStandIn)
    # There is no native event loop here to run the callback later.
    monkeypatch.setattr(desktop_tray, "callAfter", lambda callback: callback(), raising=False)

    class Tray(desktop_tray.DesktopTray):
        async def serve(self) -> None:
            if error is not None:
                raise error

    if error is None:
        Tray().run()
    else:
        with pytest.raises(RuntimeError, match=f"Ethernity could not run: {error}") as raised:
            Tray().run()
        assert raised.value.__cause__ is error
