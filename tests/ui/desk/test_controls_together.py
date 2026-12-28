"""The controls side by side, as on New backup."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from ethernity.app.desk.controls import DetailedValueList, DocumentList, FileTree, LoudButton
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.choices import ChoiceRow
from ethernity.tasks.file_scan import FileRow, list_folder
from ethernity.tasks.page_plan import DocumentRow
from ethernity.tasks.settings import SettingsTaskState
from tests.support.desk import desk
from tests.support.desk_sampler import Sampler, stand

# This one would change the title of the terminal window.
TITLE_CODE = "tax\x1b]0;hi\x1b\\es"


@pytest.mark.parametrize("size", [(120, 36), (160, 45)])
def test_tab_goes_through_the_panels_and_the_last_line_names_their_keys(
    size: tuple[int, int],
) -> None:
    async def run() -> None:
        async with desk(size=size) as opened:
            await opened.show(Sampler())
            assert opened.sees("Files", "will-2026.pdf", "Signing key", "Recovery guide", "54")
            for keys in ("space mark", "←→ change", "←→ design", "enter continue", "space mark"):
                await opened.until(lambda keys=keys: opened.sees(keys, "tab next"), keys)
                await opened.press("tab")

    asyncio.run(run())


def test_no_control_sends_a_code_to_the_terminal_or_breaks_its_row() -> None:
    """Whatever the words are, and wherever they come from."""

    def words(place: str) -> str:
        return f"{place}\x1b[31m\nend"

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
    tree.rows = (
        FileRow(key="1", name=words("file"), folder=False, size=1),
        FileRow(key="2", name="other", folder=True, problem=words("problem")),
    )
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
    task = BackupTaskState()
    assert task.set_base_dir(folder) is None
    values = DetailedValueList()
    values.rows = task.choice_rows(SettingsTaskState())
    tree = FileTree()
    tree.rows = list_folder(tmp_path).rows

    async def run() -> None:
        async with stand(values, tree) as opened:
            assert "\x1b" not in opened.desk.text
            (chosen,) = [line for line in opened.desk.text.splitlines() if "Keep paths" in line]
            assert shown in chosen
            assert opened.desk.sees(f"{shown}/")

    asyncio.run(run())
