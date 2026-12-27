"""What Home tells about each task: its papers, two lines, and what it still holds."""

from __future__ import annotations

from typing import get_args

import pytest

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.render.designs import list_design_definitions
from ethernity.tasks.add_files import AddFilesTaskState
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.backup_facts import SheetQuorum
from ethernity.tasks.held_work import HeldWork, held_work
from ethernity.tasks.page_sketch import PrintedDocument, page_sketch
from ethernity.tasks.saved_defaults import load_saved_settings
from ethernity.tasks.task_story import TaskStory, short_held_words, task_story
from ethernity.tasks.task_types import TaskKey

USUAL = SheetQuorum(required=2, total=3)
TASKS: list[TaskKey] = [task for task in get_args(TaskKey) if task != "settings"]


def _papers(story: TaskStory) -> list[tuple[str, str, str]]:
    return [(paper.document.made_by, paper.document.kind, paper.name) for paper in story.papers]


@pytest.mark.parametrize(
    ("task", "papers"),
    [
        (
            "backup",
            [
                ("backup", "backup", "MAIN"),
                ("backup", "guide", "RECOVERY"),
                ("backup", "sheet", "SHARD 1"),
                ("backup", "sheet", "SHARD 2"),
            ],
        ),
        (
            "restore",
            [
                ("backup", "backup", "MAIN"),
                ("backup", "sheet", "SHARD"),
                ("backup", "sheet", "SHARD"),
            ],
        ),
        (
            "add_files",
            [
                ("backup", "backup", "MAIN"),
                ("add_files", "backup", "UPDATE"),
                ("add_files", "backup", "UPDATE"),
            ],
        ),
        (
            "replace_recovery_docs",
            [("replace_recovery_docs", "sheet", f"SHARD {number}") for number in (1, 2, 3)],
        ),
        (
            "rebuild",
            [
                ("rebuild", "backup", "MAIN"),
                ("backup", "backup", "MAIN"),
                ("add_files", "backup", "UPDATE"),
                ("add_files", "backup", "UPDATE"),
            ],
        ),
        ("kit", [("kit", "kit", "KIT")] * 2),
    ],
)
def test_each_task_shows_the_documents_it_is_about(
    task: TaskKey, papers: list[tuple[str, str, str]]
) -> None:
    assert _papers(task_story(task, USUAL)) == papers


@pytest.mark.parametrize("design", list_design_definitions())
@pytest.mark.parametrize("task", TASKS)
def test_the_short_name_of_a_paper_is_part_of_what_is_printed_on_it(
    task: TaskKey, design: str
) -> None:
    for paper in task_story(task, USUAL).papers:
        name, *number = paper.name.split()
        assert name in paper.first_page(design, "A4").title.split()
        # The designs print the number of a sheet in different places, but all from its place.
        sheet = paper.document.sheet
        assert not number or (sheet is not None and number == [str(sheet.index)])


@pytest.mark.parametrize(
    ("task", "titles"),
    [
        ("restore", ["MAIN DOCUMENT", "SHARD DOCUMENT", "SHARD DOCUMENT"]),
        (
            "rebuild",
            [
                "REBUILT BACKUP MAIN DOCUMENT",
                "MAIN DOCUMENT",
                "UPDATE DOCUMENT",
                "UPDATE DOCUMENT",
            ],
        ),
    ],
)
def test_the_papers_of_a_task_are_told_apart_by_their_titles(
    task: TaskKey, titles: list[str]
) -> None:
    papers = task_story(task, USUAL).papers
    assert [paper.first_page("sentinel", "A4").title for paper in papers] == titles


def test_a_paper_looks_as_the_design_prints_its_document() -> None:
    main, *_ = task_story("backup", USUAL).papers
    assert main.first_page("forge", "LETTER") == page_sketch(
        "forge", "LETTER", PrintedDocument("backup")
    )


@pytest.mark.parametrize(
    ("recovery", "words", "names"),
    [
        (USUAL, "The pages plus any 2 of 3 shards open it.", ["SHARD 1", "SHARD 2"]),
        (SheetQuorum(3, 5), "The pages plus any 3 of 5 shards open it.", ["SHARD 1", "SHARD 2"]),
        (SheetQuorum(2, 2), "The pages plus all 2 shards open it.", ["SHARD 1", "SHARD 2"]),
        (SheetQuorum(1, 1), "The pages plus the shard open it.", ["SHARD 1"]),
        (None, "The pages and the guide open it.", []),
    ],
)
def test_a_new_backup_says_what_will_open_it(
    recovery: SheetQuorum | None, words: str, names: list[str]
) -> None:
    story = task_story("backup", recovery)
    assert story.lines == ("Your files become pages of codes.", words)
    assert [name for _, kind, name in _papers(story) if kind == "sheet"] == names


def test_the_sheets_of_a_new_backup_know_their_quorum() -> None:
    sheets = [paper.document.sheet for paper in task_story("backup", SheetQuorum(3, 5)).papers[2:]]
    assert [(s.index, s.total, s.threshold) for s in sheets if s] == [(1, 5, 3), (2, 5, 3)]


@pytest.mark.parametrize("recovery", [None, SheetQuorum(1, 1), USUAL, SheetQuorum(3, 5)])
def test_restore_does_not_pretend_to_know_the_sheets_of_a_backup(
    recovery: SheetQuorum | None,
) -> None:
    story = task_story("restore", recovery)
    assert story == task_story("restore", USUAL)
    assert story.lines[0] == "Scan the pages and enough shards."
    # A sheet without a number stands for any sheet.
    assert [name for _, _, name in _papers(story)] == ["MAIN", "SHARD", "SHARD"]


def test_replacing_shows_as_many_sheets_as_there_can_be() -> None:
    assert len(task_story("replace_recovery_docs", SheetQuorum(1, 1)).papers) == 1
    assert len(task_story("replace_recovery_docs", SheetQuorum(3, 9)).papers) == 3
    assert len(task_story("replace_recovery_docs", None).papers) == 3


def test_the_settings_are_no_task_with_papers() -> None:
    with pytest.raises(ValueError, match="settings"):
        task_story("settings", USUAL)


def test_the_short_words_are_the_first_thing_that_a_task_holds(tmp_path) -> None:
    settings = load_saved_settings(DEFAULT_CONFIG_PATH)
    backup = BackupTaskState(input_paths=[tmp_path / f"{n}" for n in range(1234)])
    backup.passphrase = "example words only"
    update = AddFilesTaskState(source_paths=[tmp_path])
    update.passphrase = "example words only"
    held = held_work({"backup": backup, "add_files": update}, settings)
    assert [work.words for work in held] == [
        "1234 marked files, a typed passphrase",
        "an opened backup, a typed passphrase",
    ]
    assert [short_held_words(work) for work in held] == ["1234 marked files", "an opened backup"]


def test_a_thing_with_a_comma_in_its_words_is_still_one_thing() -> None:
    work = HeldWork("kit", ("a kit for A4, folded", "changed choices"))
    assert short_held_words(work) == "a kit for A4, folded"
