"""What the user can do with a result, and how it is left."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from ethernity.app.desk import run_screen
from ethernity.app.output_paths import ViewerLaunchError
from tests.support.desk_backup import on_the_desk
from tests.support.desk_dialogs import some_records
from tests.support.desk_run import FINGERPRINT, held_backup, open_run


class Viewer:
    """Stands in for the system's viewer. It can wait for the test, and can fail."""

    def __init__(self) -> None:
        self.opened: list[tuple[Path, ...]] = []
        self.error: OSError | None = None
        self.answer = threading.Event()
        self.answer.set()

    def __call__(self, paths: tuple[Path, ...]) -> None:
        self.opened.append(paths)
        if not self.answer.wait(10):
            raise TimeoutError("The test never let the viewer answer")
        if self.error is not None:
            raise self.error


@pytest.fixture
def viewer(monkeypatch: pytest.MonkeyPatch) -> Viewer:
    stand_in = Viewer()
    monkeypatch.setattr(run_screen, "open_documents", stand_in)
    monkeypatch.setattr(run_screen, "open_folder", lambda folder: stand_in((folder,)))
    return stand_in


@pytest.mark.parametrize("way", ["enter", "o", "a click"])
@on_the_desk
async def test_the_pdfs_open_and_get_a_tick(tmp_path: Path, viewer: Viewer, way: str) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.finish("Your backup is ready")
        assert run.ticks == []
        viewer.answer.clear()
        await (run.click("Open and print at 100% size") if way == "a click" else run.press(way))
        await run.desk.until(lambda: bool(viewer.opened), "the viewer")
        assert run.ticks == []
        viewer.answer.set()
        await run.desk.until(lambda: run.ticks == ["Open and print at 100% size"], "the tick")
        assert run.host.result is not None
        assert viewer.opened == [run.host.result.output_paths]


@on_the_desk
async def test_f_opens_the_new_folder(tmp_path: Path, viewer: Viewer) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.finish("Your backup is ready")
        await run.press("f")
        await run.desk.until(lambda: bool(viewer.opened), "the viewer")
        assert viewer.opened == [(tmp_path / "paper" / "backup-0123456789abcdef",)]


@pytest.mark.parametrize("closed", [False, True])
@on_the_desk
async def test_a_viewer_that_fails_is_told_also_after_the_result_was_closed(
    tmp_path: Path, viewer: Viewer, closed: bool
) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.finish("Your backup is ready")
        viewer.answer.clear()
        viewer.error = ViewerLaunchError("open [it] is not available on this computer.")
        await run.press("enter")
        await run.desk.until(lambda: bool(viewer.opened), "the viewer")
        if closed:
            await run.press("escape")
            await run.answer()
        viewer.answer.set()
        await run.wait_to_see("The PDFs can't be opened", "open [it] is not")
        assert closed or run.ticks == []


@on_the_desk
async def test_y_sends_the_whole_fingerprint_to_the_clipboard(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.finish("Your backup is ready")
        await run.press("y")
        await run.wait_to_see("Sent to the clipboard")
        assert run.host.clipboard == FINGERPRINT
        await run.desk.until(lambda: run.ticks == ["Copy the fingerprint"], "the tick")


@on_the_desk
async def test_leaving_a_good_result_says_that_the_task_is_over(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.finish("Your backup is ready")
        await run.press("escape")
        ending = await run.answer()
        await run.desk.until(lambda: bool(run.host.left), "the message to the app")
        (left,) = run.host.left
        assert (left.task, left.ending, left.act) == ("backup", ending, None)


@pytest.mark.parametrize(
    ("keys", "act"),
    [(("enter",), "try_again"), (("down", "enter"), "go_back"), (("escape",), "go_back")],
)
@on_the_desk
async def test_a_failed_run_leads_back_to_the_choices(
    tmp_path: Path, keys: tuple[str, ...], act: str
) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await run.go_before("begin 1")
        run.run.error = LookupError("something")
        await run.go_to_the_end()
        await run.press(*keys)
        if act == "try_again":
            await run.desk.until(lambda: len(run.host.controls) == 2, "another run")
            assert not run.host.left
        else:
            await run.answer()
            await run.desk.until(lambda: bool(run.host.left), "the message to the app")
            assert [left.act for left in run.host.left] == [act]


@on_the_desk
async def test_a_result_stays_when_another_run_can_not_begin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await run.go_before("begin 1")
        run.run.error = LookupError("something")
        await run.go_to_the_end()
        ending = run.ending
        monkeypatch.setattr(run.host, "begin_run", lambda: None)
        await run.press("enter")
        assert run.ending is ending
        await run.press("escape")
        assert await run.answer() is ending
