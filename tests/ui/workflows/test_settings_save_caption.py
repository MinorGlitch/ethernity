"""The settings caption only ever holds a state the user can see."""

from __future__ import annotations

import asyncio

import pytest
from textual.widgets import Button, Select, Static

from ethernity.app.application import EthernityApp
from ethernity.tasks.models import TaskExecutionResult
from ethernity.tasks.settings import SettingsTaskState
from tests.support.app import run_app_test
from tests.support.pilot import wait_for_condition, wait_for_widget

pytestmark = pytest.mark.usefixtures("isolated_app_settings")


@pytest.mark.parametrize("fails", [False, True])
def test_saving_reports_only_captions_that_are_drawn(
    monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    write = SettingsTaskState.execute
    during_write: list[str] = []

    def execute(settings: SettingsTaskState) -> TaskExecutionResult:
        during_write.append(settings.save_status)
        if fails:
            raise OSError("disk is read-only")
        return write(settings)

    monkeypatch.setattr(SettingsTaskState, "execute", execute)

    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40), notifications=True) as pilot:
            await app.action_show_task("settings")
            await wait_for_widget(pilot, "#setting-control-page_size")
            caption = app.query_one("#settings-save-status", Static)
            drawn = {str(caption.content)}

            page_size = "LETTER" if app.settings_state.paper_size == "A4" else "A4"
            app.query_one("#setting-control-page_size", Select).value = page_size
            await wait_for_condition(pilot, lambda: bool(during_write), "settings to be written")
            drawn.add(str(caption.content))

            # The write holds the UI thread, so a caption set just before it cannot appear.
            assert set(during_write) <= drawn
            assert str(caption.content) == ("Save failed" if fails else "Saved")
            assert app.query_one("#settings-retry-save", Button).display is fails
            assert any("disk is read-only" in n.message for n in app._notifications) is fails

    asyncio.run(run())
