"""Opening the command palette must not wait for backup documents on a slow disk."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest
from textual.command import CommandPalette

from ethernity.app.application import EthernityApp
from ethernity.tasks import source_assessment
from tests.support.app import run_app_test
from tests.support.pilot import wait_for_condition

pytestmark = pytest.mark.usefixtures("isolated_app_settings")


def test_palette_does_not_read_source_files_on_the_ui_thread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = tmp_path / "backup.pdf"
    source.write_bytes(b"not a real backup")
    read_version = source_assessment.source_files_version
    ui_thread_reads: list[str] = []

    async def run() -> None:
        ui_thread = threading.get_ident()

        def record_read(paths):
            if threading.get_ident() == ui_thread:
                ui_thread_reads.append("read")
            return read_version(paths)

        app = EthernityApp()
        async with run_app_test(app, size=(120, 40)) as pilot:
            await app.action_show_task("restore")
            app.restore_state.source_paths = [source]
            app.refresh_task_view()
            await app.workers.wait_for_complete()
            await pilot.pause()

            monkeypatch.setattr(source_assessment, "source_files_version", record_read)
            app.action_command_palette()
            await wait_for_condition(
                pilot, lambda: isinstance(app.screen, CommandPalette), "command palette to open"
            )
            await pilot.press(*"problem")
            await app.workers.wait_for_complete()
            titles = {command.title for command in app.get_system_commands(app.screen)}

        assert ui_thread_reads == []
        assert "Go to first problem" in titles

    asyncio.run(run())


def test_palette_offers_the_review_that_matches_the_current_form(tmp_path: Path) -> None:
    source = tmp_path / "secret.txt"
    source.write_text("secret", encoding="utf-8")

    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40)) as pilot:
            titles = {command.title for command in app.get_system_commands(app.screen)}
            assert "Go to first problem" in titles
            assert "Review backup" not in titles

            app.backup_state.input_paths = [source]
            app.refresh_task_view()
            await pilot.pause()
            titles = {command.title for command in app.get_system_commands(app.screen)}
            assert "Review backup" in titles
            assert "Go to first problem" not in titles

    asyncio.run(run())
