"""The review shortcut has nothing to review on Settings, but still leaves the menu closed."""

from __future__ import annotations

import asyncio

import pytest

from ethernity.app.application import EthernityApp
from tests.support.app import run_app_test
from tests.support.pilot import click_when_ready, wait_for_condition, wait_for_focus

pytestmark = pytest.mark.usefixtures("isolated_app_settings")


def test_review_shortcut_on_settings_closes_the_manage_menu() -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40), notifications=True) as pilot:
            await app.action_show_task("settings")
            await click_when_ready(pilot, "#nav-manage")
            menu = app.query_one("#nav-menu")
            await wait_for_condition(pilot, lambda: bool(menu.display), "the menu to open")

            await pilot.press("ctrl+r")
            await wait_for_condition(
                pilot,
                lambda: any("save automatically" in n.message for n in app._notifications),
                "the notice",
            )
            assert not menu.display
            assert app.active_task == "settings"
            await wait_for_focus(pilot, app.query_one("#nav-manage"))

    asyncio.run(run())
