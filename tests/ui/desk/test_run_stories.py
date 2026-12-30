"""The run screen for every task: it does what the story says, also what New backup never says."""

from __future__ import annotations

import os
from pathlib import Path

from ethernity.app.desk.execution.endings import StoryButton, StoryText
from ethernity.app.desk.execution.job import RunJob
from ethernity.app.desk.pictures.files import FilesPicture
from ethernity.app.desk.pictures.press import Press
from ethernity.app.desk.pictures.wall import PageWall
from ethernity.app.desk.printing.page_plan import PagePlan
from tests.support.desk import on_the_desk, some_records
from tests.support.runs import HeldBackup, backup_job, held_backup, open_run
from tests.support.samples import LARGE_WINDOW

ONLY_CREATE = (StoryButton("create", "Create anyway"), StoryButton("go_back", "Go back"))
TWO = (StoryText("1", "of 3 PDFs"), StoryText("0", "of 2 new shards"))


def test_the_papers_stay_as_they_were_approved(tmp_path: Path) -> None:
    job = backup_job(held_backup(some_records(tmp_path), design="forge"))
    assert job.draw is not None
    document = job.plan.documents[0]
    before = job.draw(document)
    job.state.design = "ledger"
    assert job.draw(document) == before


@on_the_desk
async def test_enter_goes_back_when_the_story_puts_that_first(tmp_path: Path) -> None:
    look = {"buttons": ONLY_CREATE, "focus": "go_back"}
    state = held_backup(some_records(tmp_path))
    async with open_run(state, job=lambda state: backup_job(state, look=look)) as last_look:
        await last_look.wait_for_look()
        await last_look.press("enter")
        assert await last_look.answer() is None
        assert not last_look.host.controls


@on_the_desk
async def test_a_risky_start_is_red_and_can_still_be_chosen(tmp_path: Path) -> None:
    look = {"buttons": ONLY_CREATE, "focus": "go_back", "risky": True}
    state = held_backup(some_records(tmp_path))
    async with open_run(state, job=lambda state: backup_job(state, look=look)) as last_look:
        await last_look.wait_for_look()
        await last_look.press("up")
        error = last_look.host.get_css_variables()["error"].lower()
        focused = last_look.host.screen.focused
        assert focused is not None
        assert focused.styles.background.hex.lower() == error
        await last_look.press("enter")
        await last_look.wait_to_see("Making your backup")


@on_the_desk
async def test_two_outcomes_are_both_shown(tmp_path: Path) -> None:
    look = {"outcomes": (StoryText("3 PDFs", "20 pages"), StoryText("2 new shards", "2 pages"))}
    state = held_backup(some_records(tmp_path))
    async with open_run(
        state, job=lambda state: backup_job(state, look=look, runs={"outcomes": TWO})
    ) as run:
        await run.wait_to_see("3 PDFs", "20 pages", "2 new shards", "2 pages")
        await run.start()
        await run.wait_to_see("of 3 PDFs", "of 2 new shards")
        assert run.number == ["1", "0"]


@on_the_desk
async def test_a_note_shows_its_detail(tmp_path: Path) -> None:
    look = {"notes": (StoryText("A newer version may exist.", "Look for its pages."),)}
    state = held_backup(some_records(tmp_path))
    async with open_run(state, job=lambda state: backup_job(state, look=look)) as last_look:
        await last_look.wait_to_see("A newer version may exist.", "Look for its pages.")
        assert not last_look.host.screen.query(FilesPicture)


@on_the_desk
async def test_a_restore_shows_files_without_a_pdf_preview(tmp_path: Path) -> None:
    files = (("will.pdf", 900),)
    look = {"outcomes": (StoryText("1 file", "900 bytes"),)}
    state = held_backup(some_records(tmp_path))

    def restore(state: HeldBackup) -> RunJob:
        nothing = PagePlan(documents=(), exact=True)
        return backup_job(state, look=look, restored=files, plan=nothing, draw=None)

    async with open_run(state, job=restore) as run:
        await run.wait_to_see("will.pdf", "1 file")
        assert run.host.screen.query_one(FilesPicture).facts.files == files
        assert not run.host.screen.query(Press)
        assert not run.host.screen.query(PageWall)
        await run.start()
        await run.wait_to_see("Making your backup", "will.pdf")


@on_the_desk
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
