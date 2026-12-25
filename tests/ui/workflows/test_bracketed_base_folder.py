"""A base folder reaches its section heading as literal text, never as markup."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.widgets import Static

from ethernity.app.application import EthernityApp
from ethernity.app.widgets.collapsible import AppCollapsible
from ethernity.tasks.add_files import AddFilesTaskState
from ethernity.tasks.backup import BackupTaskState
from tests.support.app import run_app_test

pytestmark = pytest.mark.usefixtures("isolated_app_settings")

BRACKETED_FOLDERS = ("/tmp/a[/x]b", "/tmp/a[red]b[/red]")


def _heading_text(options: AppCollapsible) -> str:
    return options.query_one("CollapsibleTitle", Static).render_line(0).text.strip()


@pytest.mark.parametrize("folder", BRACKETED_FOLDERS)
@pytest.mark.parametrize("task", ("backup", "add-files"))
def test_file_paths_heading_shows_a_bracketed_base_folder(
    tmp_path: Path, task: str, folder: str
) -> None:
    source = tmp_path / "notes.txt"
    source.write_text("notes", encoding="utf-8")
    base = Path(folder)

    async def run() -> None:
        if task == "backup":
            app = EthernityApp(backup_state=BackupTaskState(input_paths=[source], base_dir=base))
        else:
            app = EthernityApp(
                add_files_state=AddFilesTaskState(input_paths=[source], base_dir=base)
            )
        async with run_app_test(app, size=(150, 60)) as pilot:
            if task == "add-files":
                await pilot.press("3")
            options = app.query_one(f"#{task}-paths-options", AppCollapsible)
            assert _heading_text(options) == f"+ File paths - {base}"

            options.collapsed = False
            await pilot.pause()
            assert _heading_text(options) == "- File paths"

            options.collapsed = True
            await pilot.pause()
            assert _heading_text(options) == f"+ File paths - {base}"

    asyncio.run(run())
