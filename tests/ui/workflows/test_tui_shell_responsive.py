from __future__ import annotations

import asyncio
from pathlib import Path

from textual.widgets import Button, Label, ListView

from ethernity.app.application import EthernityApp
from ethernity.tasks.backup import BackupTaskState
from tests.support.app import run_app_test


def test_shell_breakpoints_drive_navigation_and_header_priority() -> None:
    assert EthernityApp.HORIZONTAL_BREAKPOINTS == [
        (0, "-ethernity-narrow"),
        (110, "-ethernity-standard"),
        (150, "-ethernity-wide"),
    ]
    assert EthernityApp.VERTICAL_BREAKPOINTS == [
        (0, "-ethernity-short"),
        (28, "-ethernity-tall"),
    ]

    async def run() -> None:
        cases = (
            ((160, 48), "-ethernity-wide", "-ethernity-tall"),
            ((120, 32), "-ethernity-standard", "-ethernity-tall"),
            ((80, 24), "-ethernity-narrow", "-ethernity-short"),
            ((160, 24), "-ethernity-wide", "-ethernity-short"),
        )
        for size, width_class, height_class in cases:
            app = EthernityApp()
            async with run_app_test(app, size=size) as pilot:
                await pilot.pause()

                assert app.screen.has_class(width_class)
                assert app.screen.has_class(height_class)
                sidebar = app.query_one("#task-sidebar")
                if width_class == "-ethernity-wide":
                    assert sidebar.display and not app.query_one("#app-header").display
                    assert not app.query_one("#workbench-navigation").display
                    assert app.query_one("#side-backup", Button).has_class("active-task")
                    continue
                assert not sidebar.display
                nav_button = app.query_one("#nav-settings", Button)
                header_brand = app.query_one("#app-header-brand", Label)
                header_status = app.query_one("#app-header-status", Label)

                assert not list(app.query("#nav-drawer, #nav-strip"))
                assert nav_button.display
                assert header_brand.display
                assert header_status.display
                assert app.query_one("#app-header").region.height == 1
                assert nav_button.region.bottom <= app.query_one("#shell").region.y

    asyncio.run(run())


def test_shell_fills_editor_width_and_reserves_the_action_row() -> None:
    async def run() -> None:
        for size in ((240, 48), (160, 48), (120, 32), (80, 24), (60, 20)):
            app = EthernityApp()
            async with run_app_test(app, size=size) as pilot:
                await pilot.pause()

                workspace = app.query_one("#workspace").region
                frame = app.query_one("#workbench-frame").region
                canvas = app.query_one("#task-canvas").region
                scroll_viewport = app.query_one("#canvas-task-workspaces").region
                action_bar = app.query_one("#task-action-bar").region
                primary = app.query_one("#canvas-primary", Button).region

                assert frame.width == size[0]
                wide = size[0] >= 150
                nav = app.query_one("#task-sidebar" if wide else "#workbench-navigation")
                assert nav.display
                for button in nav.query(Button):
                    assert len(str(button.label)) <= button.content_size.width
                if wide:
                    assert nav.region.right == workspace.x
                else:
                    assert nav.region.bottom <= workspace.y
                preview = app.query_one("#workspace-preview")
                assert preview.display == (size[0] >= 110)
                if preview.display:
                    assert preview.region.x >= scroll_viewport.right
                    assert preview.region.right == frame.right
                assert canvas.x == workspace.x
                assert canvas.width == workspace.width
                assert (
                    scroll_viewport.width == app.query_one("#workbench-editor").content_size.width
                )
                assert (action_bar.x, action_bar.width) == (
                    scroll_viewport.x,
                    scroll_viewport.width,
                )
                title = app.query_one("#canvas-title").region
                assert action_bar.x <= title.x < title.right <= action_bar.right
                assert scroll_viewport.bottom <= action_bar.y
                assert action_bar.x <= primary.x
                assert primary.right <= action_bar.right
                assert action_bar.y <= primary.y < action_bar.bottom
                assert action_bar.bottom <= app.query_one("#shell").region.bottom

    asyncio.run(run())


def test_manage_menu_fits_below_navigation_and_closes_on_resize() -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(160, 48)) as pilot:
            for width, rows in ((149, 48), (120, 32), (80, 24), (60, 20)):
                await pilot.resize_terminal(width, rows)
                await pilot.pause()
                assert not app._nav_menu_open
                await pilot.click("#nav-manage")
                await pilot.pause()
                dropdown = app.query_one("#nav-menu").region
                owner = app.query_one("#nav-manage", Button).region
                navigation = list(app.query("#workbench-navigation Button"))
                assert dropdown.width == 34
                assert dropdown.height == 3 * 3 + 2
                assert dropdown.y == max(button.region.bottom for button in navigation)
                assert dropdown.x == min(owner.x, width - dropdown.width)
                assert dropdown.right <= width
                assert dropdown.bottom <= rows
                assert all(not dropdown.overlaps(button.region) for button in navigation)
                choices = [item for item in app.query("#nav-list > ListItem") if item.display]
                for current, following in zip(choices, choices[1:], strict=False):
                    assert following.region.y == current.region.bottom
                for choice in choices:
                    number = choice.query_one(".nav-row-number").region
                    label = choice.query_one(".nav-row-label").region
                    assert number.y == label.y == choice.region.y + 1
                    assert number.height == label.height == 1
                    assert choice.region.height == 3
                for label in app.query_one("#nav-list", ListView).query(".nav-row-label"):
                    if label.region.width:
                        assert len(str(label.content)) <= label.region.width
            await pilot.press("escape")

    asyncio.run(run())


def test_action_bar_keeps_its_label_and_uses_screen_breakpoints() -> None:
    async def run() -> None:
        app = EthernityApp(
            backup_state=BackupTaskState(
                input_paths=[Path("secrets.txt")],
                output_dir=Path("backup-out"),
            )
        )
        async with run_app_test(app, size=(120, 32)) as pilot:
            action_row = app.query_one("#canvas-action-row")
            primary = app.query_one("#canvas-primary", Button)
            full_label = str(primary.label)

            assert full_label == "Review backup"
            assert primary.region.height == 1
            assert not action_row.has_class("narrow-mode")

            await pilot.resize_terminal(80, 24)
            await pilot.pause()

            assert app.screen.has_class("-ethernity-narrow")
            assert app.screen.has_class("-ethernity-short")
            assert str(primary.label) == full_label
            assert primary.region.right == action_row.region.right
            assert primary.region.width >= 18
            assert primary.region.height == 1
            assert action_row.region.bottom <= app.screen.size.height
            assert len(str(primary.label)) <= primary.region.width

            await pilot.resize_terminal(120, 32)
            await pilot.pause()

            assert app.screen.has_class("-ethernity-standard")
            assert str(primary.label) == full_label
            assert primary.region.height == 1

    asyncio.run(run())


def test_ethernity_theme_preserves_light_and_no_color_modes(monkeypatch) -> None:
    async def run() -> None:
        monkeypatch.setenv("NO_COLOR", "1")
        app = EthernityApp()
        async with run_app_test(app, size=(80, 24)) as pilot:
            assert app.theme == "ethernity-dark"
            assert app.current_theme.primary == "#ACD0E6"
            assert app.no_color

            app.theme = "ethernity-light"
            await pilot.pause()

            assert app.current_theme.name == "ethernity-light"
            assert not app.current_theme.dark

            app.theme = "textual-light"
            await pilot.pause()

            assert app.current_theme.name == "textual-light"

    asyncio.run(run())
