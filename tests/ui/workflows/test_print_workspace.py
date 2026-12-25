"""Behavior of the wide workspace and its narrow preview switch."""

from __future__ import annotations

import asyncio
from pathlib import Path
from threading import Event

import pytest
from textual.widgets import Button, Select, Static

from ethernity.app.application import EthernityApp
from ethernity.app.widgets.workflow.steps import WorkflowSection
from ethernity.tasks import source_assessment
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.restore import RestoreTaskState
from ethernity.workflows.recovery.service import RestoreInventory
from tests.support.app import run_app_test
from tests.support.pilot import wait_for_condition, wait_for_focus


def test_sidebar_navigation_document_choices_and_preview_toggle() -> None:
    async def run() -> None:
        app = EthernityApp(backup_state=BackupTaskState(passphrase="secret-in-backup"))
        async with run_app_test(app, size=(160, 48)) as pilot:
            assert str(app.query_one("#canvas-primary", Button).label) == "Review backup"
            assert "3 recovery sheets" in str(app.query_one("#proof-details", Static).content)
            paper = app.query_one("#workspace-backup-paper-size")
            paper.focus()
            await wait_for_focus(pilot, paper)
            await pilot.press("f4")
            await wait_for_focus(pilot, app.query_one("#backup-design-preview"))
            await pilot.press("f4")
            await wait_for_focus(pilot, paper)
            assert "secret-in-backup" not in app.export_screenshot()
            await pilot.press("ctrl+b")
            await wait_for_focus(pilot, app.query_one("#side-backup"))
            await pilot.press("down", "enter")
            await wait_for_focus(pilot, app.query_one("#workflow-restore-source-body-load"))
            assert app.active_task == "restore"
            assert len(app.query_one("#restore-workspace").query(WorkflowSection)) == 4
            assert app.query_one("#side-restore").has_class("active-task")
            assert await pilot.click("#side-backup")
            assert "3 recovery sheets" in str(app.query_one("#proof-details", Static).content)
            await pilot.resize_terminal(80, 24)
            await pilot.press("f4")
            assert app.query_one("#workspace-preview").region.width == 80
            assert not app.query_one("#workbench-body").display
            await pilot.press("escape")
            assert app.query_one("#workbench-body").display
            assert not app.query_one("#workspace-preview").display
            assert app.backup_state.passphrase == "secret-in-backup"

    asyncio.run(run())


def test_inventory_is_explicit_and_discarded_on_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = []

    def inspect(state: RestoreTaskState) -> RestoreInventory:
        requests.append(state.target)
        return RestoreInventory((("docs/[red]record.txt", 123),), 2, True, False)

    monkeypatch.setattr(RestoreTaskState, "inspect_files", inspect)

    async def run() -> None:
        state = RestoreTaskState(source_paths=[Path("source.pdf")], passphrase="secret-in-restore")
        app = EthernityApp(restore_state=state)
        async with run_app_test(app, size=(160, 48)) as pilot:
            await pilot.press("2")
            assert not requests
            assert await pilot.click("#inspect-files")
            listing = app.query_one("#restore-inventory", Static)
            await wait_for_condition(
                pilot, lambda: "record.txt" in str(listing.content), "file list"
            )
            assert requests == ["latest"]
            assert "123 bytes" in str(listing.content)
            assert "secret-in-restore" not in app.export_screenshot()
            app.restore_state.output_path = Path("different")
            app.refresh_task_view()
            assert "record.txt" in str(listing.content)
            assert requests == ["latest"]
            app.restore_state.passphrase = "another-secret"
            app.refresh_task_view()
            assert "record.txt" not in str(listing.content)
            await pilot.pause()
            assert await pilot.click("#inspect-files")
            await wait_for_condition(
                pilot, lambda: "record.txt" in str(listing.content), "new list"
            )
            app._apply_restore_target("original")
            app.refresh_task_view()
            assert "record.txt" not in str(listing.content)

    asyncio.run(run())


def test_leaving_restore_discards_in_flight_inventory(monkeypatch: pytest.MonkeyPatch) -> None:
    started = Event()
    release = Event()

    def inspect(state: RestoreTaskState) -> RestoreInventory:
        started.set()
        release.wait(timeout=10)
        return RestoreInventory((("private.txt", 11),), None, True, False)

    monkeypatch.setattr(RestoreTaskState, "inspect_files", inspect)

    async def run() -> None:
        state = RestoreTaskState(source_paths=[Path("source.pdf")], passphrase="secret")
        app = EthernityApp(restore_state=state)
        async with run_app_test(app, size=(160, 48)) as pilot:
            await pilot.press("2")
            assert await pilot.click("#inspect-files")
            try:
                await wait_for_condition(pilot, started.is_set, "inventory worker")
                app.restore_state.output_path = Path("changed-during-inspection")
                app.refresh_task_view()
                assert app.query_one("#inspect-files").disabled
                assert "Reading" in str(app.query_one("#restore-inventory", Static).content)
                await pilot.press("1")
            finally:
                release.set()
            await app.workers.wait_for_complete()
            assert app.active_task == "backup"
            assert "private.txt" not in str(app.query_one("#restore-inventory", Static).content)

    asyncio.run(run())


def test_inspection_failure_is_redacted_and_can_be_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_inspection(state: RestoreTaskState) -> RestoreInventory:
        raise ValueError(f"untrusted input {state.passphrase}")

    monkeypatch.setattr(RestoreTaskState, "inspect_files", fail_inspection)

    async def run() -> None:
        state = RestoreTaskState(source_paths=[Path("source.pdf")], passphrase="never-echo-me")
        app = EthernityApp(restore_state=state)
        async with run_app_test(app, size=(80, 24)) as pilot:
            await pilot.press("2", "f4")
            button = app.query_one("#inspect-files", Button)
            button.focus()
            await wait_for_focus(pilot, button)
            await pilot.press("enter")
            listing = app.query_one("#restore-inventory", Static)
            await wait_for_condition(
                pilot, lambda: "Could not read" in str(listing.content), "safe error"
            )
            assert not button.disabled
            assert "never-echo-me" not in app.export_screenshot()
            await pilot.press("escape")
            assert app.query_one("#workbench-body").display

    asyncio.run(run())


def test_focus_and_field_spacing_survive_resizing_and_selecting_paper() -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(213, 53)) as pilot:
            paper = app.query_one("#workspace-backup-paper-size", Select)
            design = app.query_one("#workspace-backup-design", Select)
            destination = app.query_one("#backup-destination-value")
            for width, height in ((213, 53), (160, 48)):
                await pilot.resize_terminal(width, height)
                await pilot.pause()
                before = paper.region
                paper.focus()
                await wait_for_focus(pilot, paper)
                assert paper.region == before
                assert paper.region.x == design.region.x == destination.region.x
                assert paper.region.right == design.region.right
                assert paper.region.bottom < design.region.y
                assert design.region.bottom < destination.region.y
                assert not paper.query_one("SelectCurrent").styles.outline_left[0]
            paper.value = "A5"
            await pilot.pause()
            assert "A5" in str(app.query_one("#backup-design-preview").tooltip)
            await pilot.press("ctrl+b")
            await wait_for_focus(pilot, app.query_one("#side-backup"))
            await pilot.resize_terminal(120, 32)
            await wait_for_focus(pilot, app.query_one("#nav-create"))
            await pilot.resize_terminal(160, 48)
            await wait_for_focus(pilot, app.query_one("#side-backup"))
            await pilot.press("enter")
            assert app.active_task == "backup"
            assert app.screen.focused is not None
            assert app.screen.focused.region.width > 0

    asyncio.run(run())


def test_idle_refresh_skips_inactive_sources_and_unchanged_editors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("idle refresh performed work on unchanged inputs")

    async def run() -> None:
        state = RestoreTaskState(source_paths=[Path("inactive")])
        app = EthernityApp(restore_state=state)
        async with run_app_test(app, size=(160, 48)) as pilot:
            await pilot.pause()
            with monkeypatch.context() as patch:
                patch.setattr(source_assessment, "source_files_version", unexpected)
                patch.setattr(app.query_one("#backup-workspace"), "update_presentation", unexpected)
                patch.setattr(app.query_one("#proof-details"), "update", unexpected)
                app.refresh_task_view()
                app.refresh_task_view()

    asyncio.run(run())


def test_focus_changes_do_not_repaint_the_entire_workspace(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(213, 53)) as pilot:
            await pilot.pause()
            screen = app.screen
            refresh = screen.refresh
            full_repaints = []

            def track_refresh(*regions, **kwargs):
                if not regions and kwargs.get("repaint", True):
                    full_repaints.append(screen.focused)
                return refresh(*regions, **kwargs)

            with monkeypatch.context() as patch:
                patch.setattr(screen, "refresh", track_refresh)
                await pilot.press("tab", "tab")
                origin = screen.focused
                assert origin is not None
                await pilot.press("f4")
                await wait_for_focus(pilot, app.query_one("#backup-design-preview"))
                await pilot.press("f4")
                await wait_for_focus(pilot, origin)
                assert not full_repaints

    asyncio.run(run())


def test_selecting_current_task_from_narrow_preview_restores_visible_focus() -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(98, 30)) as pilot:
            for task, selector in (
                ("1", "#workspace-backup-files"),
                ("2", "#workflow-restore-source-body-load"),
            ):
                await pilot.press(task)
                field = app.query_one(selector)
                await wait_for_focus(pilot, field)
                await pilot.press("f4", "ctrl+b", "enter")
                await wait_for_focus(pilot, field)
                assert field.region.width > 0
                assert app.query_one("#workbench-body").display
                assert not app.query_one("#workspace-preview").display

    asyncio.run(run())


@pytest.mark.parametrize(
    ("key", "task", "target"),
    [
        ("3", "add_files", "#workflow-add_files-output-body-value"),
        ("4", "rebuild", "#workflow-rebuild-output-body-layout"),
        ("5", "replace_recovery_docs", "#workflow-replace_recovery_docs-output-body-layout"),
        ("6", "kit", "#workspace-kit-variant-select"),
    ],
)
def test_forms_without_a_result_pane_use_the_full_width_and_ignore_f4(
    key: str, task: str, target: str
) -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(160, 48)) as pilot:
            await pilot.press(key)
            assert app.active_task == task
            preview = app.query_one("#workspace-preview")
            assert not preview.display
            assert app.query_one("#workbench-body").region.right == app.size.width
            assert "F4" not in str(app.query_one("#workspace-keys", Static).content)
            primary = app.query_one("#canvas-primary", Button)
            assert str(primary.label).startswith("Review ")
            assert str(primary.label) in primary.render_line(0).text
            field = app.query_one(target)
            if task in {"rebuild", "replace_recovery_docs"}:
                field = field.query_one(Select)
            field.focus()
            await wait_for_focus(pilot, field)
            if task != "kit":
                assert app.query_one(f"#workflow-{task}-source").display
                assert app.query_one(f"#workflow-{task}-output").display
            for width in (160, 98):
                await pilot.resize_terminal(width, 36)
                if width < 150:
                    for link in app.query("#workbench-steps Button").results(Button):
                        if link.display:
                            assert str(link.label) in link.render_line(0).text
                await pilot.press("f4")
                await pilot.pause()
                assert app.screen.focused is field
                assert app.query_one("#workbench-body").display
                assert not preview.display
                assert not app.query_one("#toggle-preview").display
            await app._show_task("backup")
            await pilot.pause()
            assert app.query_one("#toggle-preview").display
            await pilot.press("f4")
            assert preview.display

    asyncio.run(run())


def test_switches_do_not_restyle_cached_editors(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(98, 32)) as pilot:
            for task in ("restore", "add_files", "rebuild", "replace_recovery_docs", "kit"):
                await app._show_task(task)
            await pilot.pause()
            canvas = app.query_one("#task-canvas")
            original = app.update_styles
            restyled = []

            def record_update(node, *args, **kwargs):
                if node is canvas:
                    restyled.append(node)
                return original(node, *args, **kwargs)

            with monkeypatch.context() as patch:
                patch.setattr(app, "update_styles", record_update)
                await app._show_task("settings")
                await pilot.pause()
                assert not app.query_one("#workspace-preview").display
                await app._show_task("backup")
                await pilot.press("f4")
                assert app.query_one("#workspace-preview").display
                await pilot.press("escape")
                assert app.query_one("#workbench-body").display
                assert not restyled

    asyncio.run(run())
