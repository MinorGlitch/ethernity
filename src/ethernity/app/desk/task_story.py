"""What Home tells about each task: the papers it is about, two lines, and what it still holds."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from ethernity.app.desk.held_work import HeldWork
from ethernity.app.desk.printing.page_sketch import PageSketch, PrintedDocument, page_sketch
from ethernity.app.desk.task_types import TaskKey
from ethernity.jobs.shared.backup_facts import RECOMMENDED_RECOVERY, SheetQuorum
from ethernity.render.types import ShardPosition


@dataclass(frozen=True, slots=True)
class TaskPaper:
    """A document that stands for a task.

    ``name`` is the part of its printed name that a small picture has room for.
    """

    document: PrintedDocument
    name: str

    def first_page(self, design: str, paper_size: str) -> PageSketch:
        """Tell what its first page looks like. This can read the files of the design."""
        return page_sketch(design, paper_size, self.document)


@dataclass(frozen=True, slots=True)
class TaskStory:
    """The papers of a task, the most important or the first one first, and two lines."""

    papers: tuple[TaskPaper, ...]
    lines: tuple[str, str]


MAIN_PAPER = TaskPaper(PrintedDocument("backup"), "MAIN")
_GUIDE = TaskPaper(PrintedDocument("guide"), "RECOVERY")
_UPDATE = TaskPaper(PrintedDocument("backup", "add_files"), "UPDATE")
_REBUILT = TaskPaper(PrintedDocument("backup", "rebuild"), "MAIN")
_KIT = TaskPaper(PrintedDocument("kit", "kit"), "KIT")
_ANY_SHEET = TaskPaper(
    PrintedDocument(
        "sheet",
        sheet=ShardPosition(
            index=1, total=RECOMMENDED_RECOVERY.total, threshold=RECOMMENDED_RECOVERY.required
        ),
    ),
    "SHARD",
)


def task_story(task: TaskKey, recovery: SheetQuorum | None) -> TaskStory:
    """Tell what a task is about.

    ``recovery`` is what the saved settings give a new backup, None without sheets.
    """

    match task:
        case "backup":
            return TaskStory(
                (MAIN_PAPER, _GUIDE, *(sheet_papers(recovery, task, most=2) if recovery else ())),
                ("Your files become pages of codes.", what_opens_it(recovery)),
            )
        case "restore":
            # Nobody knows yet how many sheets that backup has, and how many it takes.
            return TaskStory(
                (MAIN_PAPER, _ANY_SHEET, _ANY_SHEET),
                ("Scan the pages and enough shards.", "The files come out as they went in."),
            )
        case "add_files":
            return TaskStory(
                (MAIN_PAPER, _UPDATE, _UPDATE),
                ("A few new pages join the old ones.", "Keep the original and the newest update."),
            )
        case "replace_recovery_docs":
            return TaskStory(
                tuple(sheet_papers(recovery or RECOMMENDED_RECOVERY, task, most=3)),
                ("New shards for the same backup.", "The old ones still open it."),
            )
        case "rebuild":
            return TaskStory(
                (_REBUILT, MAIN_PAPER, _UPDATE, _UPDATE),
                ("The original and its updates", "become a single new backup."),
            )
        case "kit":
            return TaskStory(
                (_KIT, _KIT),
                ("A web page, printed on paper.", "It works when this app is long gone."),
            )
        case "settings":
            raise ValueError("the settings print nothing")


def sheet_papers(recovery: SheetQuorum, made_by: TaskKey, *, most: int) -> Iterable[TaskPaper]:
    for number in range(1, min(recovery.total, most) + 1):
        place = ShardPosition(index=number, total=recovery.total, threshold=recovery.required)
        yield TaskPaper(PrintedDocument("sheet", made_by, sheet=place), f"SHARD {number}")


def what_opens_it(recovery: SheetQuorum | None) -> str:
    """Say which papers open a backup with these recovery sheets, or with none."""

    if recovery is None:
        return "The pages and the guide open it."
    if recovery.total == 1:
        return "The pages plus the shard open it."
    if recovery.required == recovery.total:
        return f"The pages plus all {recovery.total} shards open it."
    return f"The pages plus any {recovery.required} of {recovery.total} shards open it."


def short_held_words(work: HeldWork) -> str:
    """Name the first thing that a task holds, for a place without room for all of them."""

    return work.things[0]


__all__ = [
    "MAIN_PAPER",
    "TaskPaper",
    "TaskStory",
    "sheet_papers",
    "short_held_words",
    "task_story",
    "what_opens_it",
]
