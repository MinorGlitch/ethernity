"""The controls side by side, as on New backup."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from ethernity.app.desk.file_rows import PROBLEM_WORDS, FileRow, list_folder
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.page_plan import DocumentRow
from ethernity.app.desk.screens import backup_choices
from ethernity.app.desk.screens.backup import KeyValues
from ethernity.app.desk.widgets.choices import ChoiceRow
from ethernity.app.desk.widgets.controls import (
    DetailedValueList,
    DocumentList,
    FileTree,
    LoudButton,
)
from ethernity.app.desk.widgets.parts import BackupFiles, GoOnButton
from ethernity.jobs.backup.request import BackupRequest
from tests.support.cells import stand
from tests.support.desk import on_the_desk, some_records
from tests.support.samples import LARGE_WINDOW, USUAL_WINDOW, in_windows
from tests.support.screens import open_new_backup

# This one would change the title of the terminal window.
TITLE_CODE = "tax\x1b]0;hi\x1b\\es"


@in_windows(USUAL_WINDOW, LARGE_WINDOW)
@on_the_desk
async def test_tab_goes_through_the_panels_and_the_last_line_names_their_keys(
    size: tuple[int, int], tmp_path: Path
) -> None:
    records = some_records(tmp_path)
    async with open_new_backup(records, marked=[records / "notes.txt"], size=size) as backup:
        await backup.wait_to_see(
            "Files", "notes.txt", "Signing key", "Recovery guide", "Review pages  r"
        )
        for control, keys in (
            (BackupFiles, "space mark"),
            (KeyValues, "←→ change"),
            (DocumentList, "←→ design"),
            (GoOnButton, "enter continue"),
            (BackupFiles, "space mark"),
        ):
            await backup.wait_to_see(keys, "tab next")
            assert isinstance(backup.host.focused, control)
            await backup.press("tab")


def test_no_control_sends_a_code_to_the_terminal_or_breaks_its_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whatever the words are, and wherever they come from."""

    def words(place: str) -> str:
        return f"{place}\x1b[31m\nend"

    monkeypatch.setitem(PROBLEM_WORDS, "unreadable", words("problem"))
    values = DetailedValueList()
    values.rows = (
        words("heading"),
        ChoiceRow(
            key="base",
            label=words("label"),
            value=words("value"),
            hint=words("hint"),
            changed=False,
            can_go_down=True,
            can_go_up=True,
        ),
    )
    documents = DocumentList()
    documents.documents = (DocumentRow(kind="kit", name=words("kit"), pages=1),)
    tree = FileTree()
    tree.listed = {
        "": (
            FileRow(key="1", name=words("file"), folder=False, size=1),
            FileRow(key="2", name="other", folder=True, problem="unreadable"),
        )
    }
    button = LoudButton(words("button"), shortcut=words("key"))

    async def run() -> None:
        async with stand(values, documents, button, tree) as opened:
            text = opened.desk.text
            assert "\x1b" not in text
            places = (
                "heading",
                "label",
                "value",
                "hint",
                "kit",
                "file",
                "problem",
                "button",
                "key",
            )
            missing = [place for place in places if f"{place}\ufffd[31m\ufffdend" not in text]
            assert missing == []

    asyncio.run(run())


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such names")
@pytest.mark.parametrize(
    ("name", "shown"),
    [(TITLE_CODE, "tax\ufffd]0;hi\ufffd\\es"), ("two\nlines", "two\ufffdlines")],
    ids=["a code", "a line break"],
)
def test_a_folder_with_a_strange_name_is_listed_and_chosen_safely(
    tmp_path: Path, name: str, shown: str
) -> None:
    folder = tmp_path / name
    folder.mkdir()
    task = BackupRequest()
    assert task.set_base_dir(folder) is None
    values = DetailedValueList()
    values.rows = backup_choices.option_rows(task, SettingsTaskState())
    tree = FileTree()
    tree.listed = {"": list_folder(tmp_path).rows}

    async def run() -> None:
        async with stand(values, tree) as opened:
            assert "\x1b" not in opened.desk.text
            (chosen,) = [line for line in opened.desk.text.splitlines() if "Keep paths" in line]
            assert shown in chosen
            assert opened.desk.sees(f"{shown}/")

    asyncio.run(run())
