"""More options: values that change at once, and values that are set in a dialog of their own."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path

from ethernity.app.desk.widgets.choices import CANNOT_STEP, ChoiceRow
from ethernity.app.desk.widgets.dialogs import OptionsDialog
from ethernity.app.desk.widgets.picker import Picker
from ethernity.jobs.shared.issues import TaskIssue
from tests.support.desk import OpenDialog, open_dialog

SIZES = (256, 512, 1024)


class SomeTask:
    """A task with a number to step through and a folder to pick."""

    def __init__(self, folder: Path) -> None:
        self.around = folder
        self.folder: Path | None = None
        self.size = 512
        self.refuses = False

    def rows(self) -> tuple[ChoiceRow, ...]:
        return (
            ChoiceRow(
                key="size",
                label="QR code density",
                value=f"{self.size} bytes",
                hint="More: fewer pages",
                changed=self.size != 512,
                can_go_down=self.size > 256,
                can_go_up=self.size < 1024,
            ),
            ChoiceRow(
                key="folder",
                label="Keep paths from",
                value="Automatic" if self.folder is None else f"{self.folder.name}/",
                changed=self.folder is not None,
                can_go_down=False,
                can_go_up=False,
                kind="pick",
            ),
        )

    def step(self, key: str, step: int) -> TaskIssue | None:
        assert key == "size"
        if self.refuses:
            return CANNOT_STEP
        self.size = SIZES[SIZES.index(self.size) + step]
        return None

    def ask(self, key: str) -> Picker:
        assert key == "folder"
        return Picker(
            "Keep paths from",
            takes="folders",
            start=self.around,
            chosen=self.folder,
            nothing="Automatic",
        )

    def store(self, key: str, paths: tuple[Path, ...]) -> TaskIssue | None:
        assert key == "folder"
        if self.refuses:
            return TaskIssue(code="NOT_HERE", message="Not [this] folder.")
        self.folder = paths[0] if paths else None
        return None


def with_options(
    folder: Path, check: Callable[[OpenDialog, SomeTask], Awaitable[None]], refuses: bool = False
) -> None:
    async def run() -> None:
        (folder / "home").mkdir()
        task = SomeTask(folder)
        task.refuses = refuses

        def make() -> OptionsDialog:
            return OptionsDialog(
                "More options",
                "most backups need none of these",
                rows=task.rows,
                step=task.step,
                ask=task.ask,
                store=task.store,
            )

        async with open_dialog(make) as opened:
            await opened.wait_to_see(
                "More options", "most backups need none", "512 bytes", "esc close"
            )
            await check(opened, task)

    asyncio.run(run())


def test_left_and_right_change_the_lit_value_at_once(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, task: SomeTask) -> None:
        assert opened.keys == "↑↓ move ←→ change esc close"
        await opened.press("right")
        await opened.wait_to_see("1024 bytes")
        assert task.size == 1024
        await opened.press("escape")
        assert await opened.answer() is None
        assert task.size == 1024

    with_options(tmp_path, check)


def test_enter_on_a_folder_opens_the_picker_and_its_answer_is_stored(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, task: SomeTask) -> None:
        await opened.press("down")
        assert opened.keys == "↑↓ move enter choose esc close"
        await opened.press("enter")
        await opened.wait_to_light("home")
        await opened.press("enter")
        await opened.wait_to_see("More options", "home/")
        assert task.folder == tmp_path / "home"
        assert opened.answers == []

    with_options(tmp_path, check)


def test_two_quick_enters_open_one_picker(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, task: SomeTask) -> None:
        await opened.press("down")
        await opened.desk.press_at_once("enter", "enter")
        await opened.wait_to_light("home")
        await opened.press("escape")
        await opened.wait_until_gone("Type a path")
        assert opened.sees("More options")
        assert opened.answers == []

    with_options(tmp_path, check)


def test_escape_in_the_picker_leaves_the_choice_as_it_was(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, task: SomeTask) -> None:
        task.folder = tmp_path / "home"
        await opened.press("down", "enter")
        await opened.wait_to_light("home")
        await opened.press("escape")
        await opened.wait_until_gone("Type a path")
        assert task.folder == tmp_path / "home"
        assert opened.answers == []

    with_options(tmp_path, check)


def test_a_choice_can_go_back_to_nothing_chosen(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, task: SomeTask) -> None:
        task.folder = tmp_path / "home"
        await opened.press("down", "enter")
        await opened.wait_to_light("home")
        await opened.press("x")
        await opened.wait_until_gone("Type a path")
        assert task.folder is None

    with_options(tmp_path, check)


def test_what_the_task_refuses_is_said_and_nothing_changes(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, task: SomeTask) -> None:
        await opened.press("right")
        await opened.wait_to_see("This choice can't go any further")
        await opened.press("down", "enter")
        await opened.wait_to_light("home")
        await opened.press("enter")
        await opened.wait_to_see("Not [this] folder.")
        assert opened.sees("512 bytes", "Automatic")

    with_options(tmp_path, check, refuses=True)
