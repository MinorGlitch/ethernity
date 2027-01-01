"""The last look before a run: what it shows, what it keeps, and what starts the run."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Static

from ethernity.app.desk.backup_edits import BackupEdits
from ethernity.app.desk.execution.job import RunJob
from ethernity.app.desk.screens.run import RunScreen
from ethernity.app.desk.widgets.controls import Scroller
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from tests.support.desk import some_records
from tests.support.runs import PASSPHRASE, HeldBackup, backup_job, held_backup, open_run
from tests.support.samples import LARGE_WINDOW, SMALLEST_WINDOW


async def test_it_shows_documents_destination_and_warnings_with_nothing_on_disk(
    tmp_path: Path,
) -> None:
    state = held_backup(some_records(tmp_path), qr_chunk_size=300)
    async with open_run(state, size=LARGE_WINDOW) as last_look:
        await last_look.wait_for_look()
        assert not last_look.sees("read on")
        assert last_look.sees("Create this backup?", "Recovery guide", "Shards")
        assert last_look.sees("6 PDFs", "about 19 pages", f"paper{os.sep}", "backup-‹id›")
        assert last_look.sees("Lose 2 of the 3 shards", "Custom QR density")
        await last_look.desk.until(lambda: last_look.papers == ["inked"] * 6, "the papers")
        assert list((tmp_path / "paper").iterdir()) == []


_LONG_PATHS = {
    "/a/very-very-long-folder-name-of-forty-one-x/new": [
        "/a/",
        "very-very-long-folder-name-of-forty-one-",
        "x/",
        "new/",
    ],
    "/Users/ada/Documents/Papers/the_house_on_the_hill/new": [
        "/Users/ada/Documents/Papers/",
        "the_house_on_the_hill/",
        "new/",
    ],
    "/" + "x" * 50 + "/new": ["/" + "x" * 40, "x" * 10 + "/", "new/"],
    "/home/" + "\u5bb6" * 21 + "/new": ["/home/", "\u5bb6" * 20, "\u5bb6/", "new/"],
}


async def test_a_long_path_is_broken_between_names_where_that_is_possible(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as last_look:
        await last_look.wait_for_look()
        screen = last_look.host.screen
        assert isinstance(screen, RunScreen)
        for place, broken in _LONG_PATHS.items():
            screen.story = replace(screen.story, folder=Path(place))
            # Each system writes the path with its own sign between the names.
            lines = [line.replace("/", os.sep) for line in broken]
            await last_look.wait_to_see(*lines[:2])
            assert last_look.place_lines(str(Path(place))[:3]) == lines


async def test_a_file_is_shown_without_a_slash(tmp_path: Path) -> None:
    look = {"folder": Path("/home/ada/kit.pdf"), "place": "file"}
    state = held_backup(some_records(tmp_path))
    async with open_run(state, job=lambda state: backup_job(state, look=look)) as last_look:
        await last_look.wait_for_look()
        around = os.path.join(os.sep, "home", "ada", "")
        assert last_look.place_lines(f"{os.sep}home") == [around, "kit.pdf"]


class GrowingText(App[None]):
    CSS = "Scroller { height: 5; }"

    def compose(self) -> ComposeResult:
        with Scroller():
            yield Static("one line")


async def test_text_that_grows_out_of_sight_can_be_read_on() -> None:
    app = GrowingText()
    async with app.run_test(size=(40, 10)) as pilot:
        assert not app.query_one(Scroller).below
        app.query_one(Static).update("\n".join("ten lines."))
        await pilot.pause()
        assert app.query_one(Scroller).below
        app.query_one(Static).update("one line")
        await pilot.pause()
        assert not app.query_one(Scroller).below


async def test_every_warning_can_be_read_in_the_smallest_window(tmp_path: Path) -> None:
    edits = BackupEdits()
    state = held_backup(some_records(tmp_path), qr_chunk_size=384)
    edits.set_sheet_count(state, 5)
    folder = Path("/home/ada", *(f"a-very-long-name-for-folder-{number}" for number in range(6)))
    look = {"folder": folder}
    async with open_run(
        state, size=SMALLEST_WINDOW, job=lambda state: backup_job(state, look=look)
    ) as last_look:
        await last_look.wait_to_see("Lose 4 of the 5 shards", "pgdn read on")
        assert not last_look.sees("codes harder to scan.")
        await last_look.press("pagedown")
        await last_look.wait_to_see("Custom QR density", "codes harder to scan.")
        assert last_look.sees("enter go")
        await last_look.press("pageup")
        await last_look.wait_to_see("8 PDFs")


@pytest.mark.parametrize(
    ("size", "free"),
    [(SMALLEST_WINDOW, (2, 2)), (LARGE_WINDOW, (3, 4))],
    ids=["116x34", "160x45"],
)
async def test_the_papers_keep_away_from_both_edges(
    tmp_path: Path, size: tuple[int, int], free: tuple[int, int]
) -> None:
    def thick(state: HeldBackup) -> RunJob:
        job = backup_job(state)
        backup, guide, *others = job.plan.documents
        documents = (backup, replace(guide, pages=54), *others)
        return replace(job, plan=replace(job.plan, documents=documents))

    async with open_run(held_backup(some_records(tmp_path)), size=size, job=thick) as last_look:
        await last_look.desk.until(lambda: len(last_look.papers) == 6, "the papers")
        await last_look.desk.settle()
        # One more at the right can be left over, because the gaps are all of one width.
        left, right = last_look.free_beside_the_papers
        assert left == free[0]
        assert free[1] <= right <= free[1] + 1


@pytest.mark.parametrize("way", ["enter", "click"])
async def test_the_first_press_after_the_button_is_visible_starts_exactly_one_run(
    tmp_path: Path, way: str
) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as last_look:

        async def press() -> None:
            await (last_look.press(way) if way == "enter" else last_look.click("Create 6 PDFs"))

        await last_look.wait_for_button()
        await press()
        last_look.clock.now += 0.24
        await press()
        await last_look.desk.settle()
        assert not last_look.host.controls
        assert last_look.sees("Create this backup?")
        last_look.clock.now += 0.01
        if way == "enter":
            await last_look.desk.press_at_once("enter", "enter")
        else:
            await last_look.click("Create 6 PDFs")
            await last_look.desk.press_at_once("enter")
        await last_look.wait_to_see("Making your backup")
        last_look.run.release()
        await last_look.wait_to_see("Your backup is ready")
        assert len(last_look.run.states) == len(last_look.host.controls) == 1


async def test_enter_at_the_moment_the_button_gets_the_focus_starts_nothing(tmp_path: Path) -> None:
    state = held_backup(some_records(tmp_path))
    state.run.look.clear()
    async with open_run(state) as last_look:
        await last_look.wait_to_see("Create 6 PDFs")
        await last_look.press("enter")
        await last_look.click("Create 6 PDFs")
        assert not last_look.host.controls
        last_look.press_enter_with_the_focus()
        state.run.look.set()
        await last_look.desk.until(lambda: last_look.enters == 1, "the enter")
        await last_look.desk.settle()
        assert not last_look.host.controls
        last_look.clock.now += 0.25
        await last_look.press("enter")
        await last_look.wait_to_see("Making your backup")


@pytest.mark.parametrize("way", ["go back", "escape", "before the snapshot"])
async def test_going_back_keeps_every_choice(tmp_path: Path, way: str) -> None:
    state = held_backup(some_records(tmp_path), passphrase=PASSPHRASE)
    BackupEdits().set_sheet_count(state, 5)
    before = state.model_copy(deep=True)
    if way == "before the snapshot":
        state.run.look.clear()
    async with open_run(state) as last_look:
        if way == "go back":
            await last_look.wait_for_look()
            await last_look.press("down", "enter")
        else:
            await last_look.press("escape")
        assert await last_look.answer() is None
        assert last_look.host.tasks.backup == before
        assert not last_look.host.controls


async def test_what_changes_after_the_look_does_not_change_the_run(tmp_path: Path) -> None:
    settings = tmp_path / "config.toml"
    reviewed = DEFAULT_CONFIG_PATH.read_bytes().replace(b'size = "A4"', b'size = "A5"')
    assert b'size = "A5"' in reviewed
    settings.write_bytes(reviewed)
    state = held_backup(some_records(tmp_path), config_path=settings, design="forge")
    async with open_run(state) as last_look:
        await last_look.wait_for_look()
        job = last_look.host.screen.job
        assert job.draw is not None
        document = job.plan.documents[0]
        before = job.draw(document)
        settings.write_text("not settings at all", encoding="utf-8")
        state.design = "ledger"
        assert job.state.design == "forge"
        job.state.design = "ledger"
        assert job.draw(document) == before
        await last_look.start()
        (ran,) = last_look.run.states
        assert ran.design == "forge"
        # The worker is held inside execute(), while its temporary file still exists.
        assert ran.config_path is not None and ran.config_path != settings
        assert ran.config_path.read_bytes() == reviewed


async def test_going_back_right_after_enter_starts_no_run_out_of_sight(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as last_look:
        await last_look.wait_for_look()
        await last_look.go_back_while_the_button_acts()
        assert await last_look.answer() is None
        assert not last_look.host.controls
        assert not last_look.host.busy
        assert list((tmp_path / "paper").iterdir()) == []


async def test_a_run_that_the_app_refuses_leaves_the_look_open(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as last_look:
        await last_look.wait_for_look()
        assert last_look.host.begin_run() is not None
        await last_look.press("enter")
        await last_look.desk.settle()
        assert last_look.sees("Create this backup?")
        assert not last_look.run.states


async def test_a_task_that_is_not_ready_says_why_and_cannot_start(tmp_path: Path) -> None:
    state = held_backup(some_records(tmp_path), signing_key_shard_count=3)
    async with open_run(state) as last_look:
        # The parts of the panel come one by one, and "Go back" has the focus last.
        await last_look.desk.until(
            lambda: (
                last_look.sees(
                    "Create this backup?", "Set both required and total", "Create 6 PDFs", "Go back"
                )
                and "go" in last_look.footer
            ),
            "the reason and the buttons",
        )
        await last_look.click("Create 6 PDFs")
        await last_look.desk.settle()
        assert last_look.sees("Create this backup?")
        await last_look.press("enter")
        assert await last_look.answer() is None
        assert not last_look.host.controls


async def test_an_unreadable_snapshot_does_not_show_the_error(tmp_path: Path) -> None:
    settings = tmp_path / f"{PASSPHRASE}.toml"
    state = held_backup(some_records(tmp_path), config_path=settings, passphrase=PASSPHRASE)
    async with open_run(state) as last_look:
        await last_look.wait_to_see("can't be read")
        assert not last_look.sees(PASSPHRASE)
        assert "go" in last_look.footer
        await last_look.press("enter")
        assert await last_look.answer() is None


async def test_a_folder_with_brackets_in_its_name_is_shown_as_it_is(tmp_path: Path) -> None:
    folder = tmp_path / "a [red]b [c"
    folder.mkdir()
    state = held_backup(some_records(tmp_path), output_dir=folder)
    async with open_run(state, size=LARGE_WINDOW) as run:
        await run.wait_for_look()
        shown = f"a [red]b [c{os.sep}"
        assert shown in "".join(run.place_lines(folder.anchor))
        saved = f"backup-0123456789abcdef{os.sep}"
        await run.finish("Your backup is ready", saved)
        assert f"{shown}{saved}" in "".join(run.place_lines(folder.anchor))
