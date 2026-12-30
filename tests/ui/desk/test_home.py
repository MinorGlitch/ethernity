"""Home: opening a task, what it says about the saved settings, and what the tasks still hold."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest
from textual import events
from textual.color import Color

from ethernity.app.desk import home
from ethernity.app.desk.app import DeskApp
from ethernity.app.desk.defaults import load_saved_settings
from ethernity.app.desk.pictures.logo import Logo
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.page_sketch import PageSketch, PrintedDocument, page_sketch
from ethernity.app.desk.task_types import TaskModels
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.kit import service as kit_service
from ethernity.render.types import ShardPosition
from tests.support.desk import Desk, desk, open_desk
from tests.support.samples import (
    DESIGNS,
    LARGE_WINDOW,
    PAPER_NAMES,
    SMALLEST_WINDOW,
    USUAL_WINDOW,
    in_windows,
)
from tests.support.screens import quick_kit_count

SECRET = "correct horse battery staple"

ROWS = ["New backup", "Restore", "Add files", "Replace shards", "Rebuild", "Recovery kit"]
KEYS = {
    "n": "New backup",
    "r": "Restore",
    "a": "Add files",
    "s": "Replace shards",
    "b": "Rebuild",
    "k": "Recovery kit",
    "comma": "Settings",
    "question_mark": "Help",
}


def _settings(**changes: object) -> SettingsTaskState:
    settings = load_saved_settings(DEFAULT_CONFIG_PATH)
    for key, value in changes.items():
        settings.set_setting_value(key, value)
    settings.save_pending = False
    return settings


async def _is_open(opened: Desk, name: str) -> None:
    def is_open() -> bool:
        task = opened.open_task
        on_top = "Help" if opened.shows_help else home.TASK_NAMES.get(task) if task else None
        return on_top == name and opened.sees("esc home")

    await opened.until(is_open, f"{name} to open")


async def _is_home(opened: Desk) -> None:
    await opened.until(lambda: opened.sees("backups that live on paper", "pages of codes"), "Home")


async def _pages(opened: Desk) -> list[PageSketch]:
    """The pages on Home, once they are drawn."""
    await opened.until(lambda: opened.fan is not None, "the papers")
    assert opened.fan is not None
    return [paper.page for paper in opened.fan.papers]


@pytest.fixture
def quick_kit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make up the pages of a kit. To count them it is laid out, which takes a while."""
    monkeypatch.setattr(kit_service, "count_kit", quick_kit_count)


# Opening a task


def test_home_is_the_first_screen_and_names_its_keys_in_order() -> None:
    async def run() -> None:
        async with desk() as opened:
            await _is_home(opened)
            assert opened.sees(*ROWS)
            last = opened.text.splitlines()[-1]
            assert re.split(r"\s{2,}", last.strip()) == [
                "↑↓ choose",
                "enter open",
                ", settings",
                "? help",
                "q quit",
            ]

    asyncio.run(run())


@pytest.mark.usefixtures("quick_kit")
@pytest.mark.parametrize(("key", "name"), KEYS.items())
def test_a_letter_opens_its_task_and_esc_comes_back(key: str, name: str) -> None:
    async def run() -> None:
        async with desk() as opened:
            await opened.press(key)
            await _is_open(opened, name)
            await opened.press("escape")
            await _is_home(opened)

    asyncio.run(run())


@pytest.mark.usefixtures("quick_kit")
@pytest.mark.parametrize(("steps", "name"), list(enumerate(ROWS)))
def test_arrows_and_enter_open_a_task(steps: int, name: str) -> None:
    async def run() -> None:
        async with desk() as opened:
            await opened.press(*["down"] * steps, "enter")
            await _is_open(opened, name)

    asyncio.run(run())


@pytest.mark.usefixtures("quick_kit")
def test_the_arrows_stop_at_both_ends() -> None:
    async def run() -> None:
        for keys, name in ((["up"], "New backup"), (["down"] * 9, "Recovery kit")):
            async with desk() as opened:
                await opened.press(*keys, "enter")
                await _is_open(opened, name)

    asyncio.run(run())


@pytest.mark.parametrize(
    ("words", "name"),
    [("New backup", "New backup"), ("When one is lost", "Replace shards"), ("Rebuild", "Rebuild")],
)
def test_one_click_opens_a_task(words: str, name: str) -> None:
    async def run() -> None:
        async with desk() as opened:
            await _is_home(opened)
            await opened.click(words)
            await _is_open(opened, name)

    asyncio.run(run())


def test_the_line_between_the_tasks_opens_nothing() -> None:
    async def run() -> None:
        async with desk() as opened:
            await _is_home(opened)
            await opened.click("or open a backup you have")
            await opened.press("enter")
            await _is_open(opened, "New backup")

    asyncio.run(run())


@pytest.mark.parametrize("keys", [("enter", "enter"), ("n", "r")])
def test_keys_in_quick_succession_open_one_screen(keys: tuple[str, str]) -> None:
    async def run() -> None:
        async with desk() as opened:
            await opened.press_at_once(*keys)
            await _is_open(opened, "New backup")
            await opened.press("escape")
            await _is_home(opened)

    asyncio.run(run())


# The papers and the words beside them


@pytest.mark.parametrize(
    ("steps", "words"),
    [
        (0, ("Your files become pages of codes.", "MAIN DOCUMENT", "RECOVERY", "SHARD 1")),
        (1, ("Scan the pages and enough shards.", "MAIN DOCUMENT", "SHARD")),
        (2, ("A few new pages join the old ones.", "MAIN", "UPDATE", "UPDATE DOCUMENT")),
        (3, ("New shards for the same backup.", "SHARD 1", "SHARD 2", "SHARD 3")),
        (4, ("The original and its updates", "REBUILT BACKUP MAIN", "UPDATE")),
        (5, ("A web page, printed on paper.", "RECOVERY KIT")),
    ],
)
def test_the_papers_follow_the_chosen_task(steps: int, words: tuple[str, ...]) -> None:
    async def run() -> None:
        async with desk() as opened:
            await opened.press(*["down"] * steps)
            await opened.until(lambda: opened.sees(*words), "the papers of the task")
            assert not re.search(r"\d\s*/\s*\d|\bPAGE\b", opened.text)

    asyncio.run(run())


@pytest.mark.parametrize(
    ("needed", "sheets", "words", "shown"),
    [
        (2, 3, "The pages plus any 2 of 3 shards open it.", 2),
        (3, 5, "The pages plus any 3 of 5 shards open it.", 2),
        (2, 2, "The pages plus all 2 shards open it.", 2),
        (1, 1, "The pages plus the shard open it.", 1),
    ],
)
def test_the_sentence_and_the_sheets_follow_the_saved_settings(
    needed: int, sheets: int, words: str, shown: int
) -> None:
    saved = _settings(backup_shard_threshold=needed, backup_shard_count=sheets)

    async def run() -> None:
        async with desk(tasks=TaskModels.fresh(saved)) as opened:
            await opened.until(lambda: opened.sees(words, "SHARD 1"), "the sentence and a shard")
            assert opened.fan is not None
            # The second one looks out behind the first, too little of it to read its name.
            names = [paper.name for paper in opened.fan.papers if "SHARD" in paper.name]
            assert names == [f"SHARD {number}" for number in range(1, shown + 1)]

    asyncio.run(run())


def test_a_backup_without_sheets_shows_none(monkeypatch: pytest.MonkeyPatch) -> None:
    # The settings can't say this today, but a backup can.
    alone = BackupRequest(recovery_method="single_phrase")
    monkeypatch.setattr(home, "state_from_saved_defaults", lambda *_: alone)

    async def run() -> None:
        async with desk() as opened:
            await opened.until(
                lambda: opened.sees("The pages and the guide open it.", "RECOVERY"), "the sentence"
            )
            assert not opened.sees("SHARD")

    asyncio.run(run())


@in_windows(USUAL_WINDOW, LARGE_WINDOW)
@pytest.mark.parametrize(
    "saved", [(2, 3), (3, 5), (1, 1), (5, 5)], ids=["2 of 3", "3 of 5", "1 of 1", "5 of 5"]
)
def test_restore_does_not_say_which_sheets_or_how_many(
    saved: tuple[int, int], size: tuple[int, int]
) -> None:
    needed, sheets = saved
    settings = _settings(backup_shard_threshold=needed, backup_shard_count=sheets)

    async def run() -> None:
        async with desk(tasks=TaskModels.fresh(settings), size=size) as opened:
            await opened.press("down")
            await opened.until(lambda: opened.sees("enough shards.", "SHARD"), "the papers")
            # The pages and two sheets, however many there are of the next backup.
            assert len(await _pages(opened)) == 3
            assert not re.search(r"SHARD \d", opened.text)

    asyncio.run(run())


@pytest.mark.parametrize("paper_size", PAPER_NAMES)
@pytest.mark.parametrize("design", DESIGNS)
def test_the_papers_are_those_of_the_saved_design_and_paper_size(
    design: str, paper_size: str
) -> None:
    saved = _settings(render_style=design, page_size=paper_size)
    first, second = (ShardPosition(index=index, total=3, threshold=2) for index in (1, 2))
    printed = [
        PrintedDocument("backup"),
        PrintedDocument("guide"),
        PrintedDocument("sheet", sheet=first),
        PrintedDocument("sheet", sheet=second),
    ]

    async def run() -> None:
        async with desk(tasks=TaskModels.fresh(saved)) as opened:
            pages = await _pages(opened)
            assert pages == [page_sketch(design, paper_size, document) for document in printed]
            # Nothing lies on the main page, so its colours are on screen as they are.
            main = page_sketch(design, paper_size, PrintedDocument("backup"))
            assert main.paper is not None and main.ink is not None
            paper, ink = Color.parse(main.paper), Color.parse(main.ink)
            # The ink is in the title. The codes are a light tile with darker corners.
            codes = {paper.blend(ink, part).hex.lower() for part in (0.1, 0.62)}
            colours = {main.paper, main.ink, main.band, *codes}
            await opened.until(lambda: colours - {None} <= opened.colours, "the colours")

    asyncio.run(run())


def test_another_saved_design_changes_the_papers() -> None:
    async def run() -> None:
        async with desk(tasks=TaskModels.fresh(_settings(render_style="sentinel"))) as opened:
            before = await _pages(opened)
            await opened.until(lambda: "#f2a20d" in opened.colours, "the band of Sentinel")
            await opened.press("comma")
            await _is_open(opened, "Settings")
            opened.app.apply_defaults(_settings(render_style="ledger"))
            await opened.press("escape")
            await opened.until(lambda: "#fbf6ef" in opened.colours, "the paper of Ledger")
            assert "#f2a20d" not in opened.colours
            assert not set(before) & set(await _pages(opened))

    asyncio.run(run())


def test_home_follows_settings_that_change_while_another_screen_is_open() -> None:
    async def run() -> None:
        async with desk() as opened:
            await opened.press("comma")
            await _is_open(opened, "Settings")
            opened.app.apply_defaults(_settings(backup_shard_threshold=3, backup_shard_count=5))
            await opened.press("escape")
            await opened.until(lambda: opened.sees("any 3 of 5 shards"), "the new settings")

    asyncio.run(run())


# What the tasks hold


def test_a_task_that_holds_something_says_so_and_nothing_secret() -> None:
    async def run() -> None:
        async with desk() as opened:
            await opened.press("n")
            await _is_open(opened, "New backup")
            opened.tasks.backup.input_paths = [Path(f"/records/{n}.pdf") for n in range(8)]
            opened.tasks.add_files.passphrase = SECRET
            await opened.press("escape")
            await opened.until(
                lambda: opened.sees("8 marked files", "a typed passphrase"), "what the tasks hold"
            )
            assert not opened.sees("Turn files into pages")
            assert not opened.sees("Print an update")
            assert opened.sees("Get the files back", "Fold updates into one")
            assert not opened.sees("correct")
            assert "28" not in opened.text

    asyncio.run(run())


def test_what_a_task_holds_is_never_cut() -> None:
    """The room for it is the same in every window, so the smallest one shows it."""
    tasks = TaskModels.fresh(_settings())
    for state in (tasks.add_files, tasks.replace_recovery_docs, tasks.rebuild, tasks.restore):
        state.passphrase = SECRET
    tasks.backup.input_dirs = [Path(f"/records/{n}") for n in range(1000)]
    tasks.backup.input_paths = [Path(f"/records/{n}.pdf") for n in range(1000)]
    tasks.backup.passphrase = SECRET
    tasks.add_files.source_paths = [Path("/backup")]
    tasks.add_files.input_paths = [Path("/records/will.pdf")]
    tasks.replace_recovery_docs.recovery_documents = [Path("/sheet.pdf")]
    tasks.rebuild.source_paths = [Path("/backup")]
    tasks.kit.paper_size = "LETTER"

    async def run() -> None:
        async with desk(tasks=tasks, size=SMALLEST_WINDOW) as opened:
            await _is_home(opened)
            assert opened.sees(
                "1000 marked folders",
                "a typed passphrase",
                "an opened backup",
                "loaded shards",
                "changed choices",
            )
            assert "\N{HORIZONTAL ELLIPSIS}" not in opened.text
            await opened.press("q")
            await opened.until(
                lambda: opened.sees(
                    "1000 marked folders, 1000 marked files, a typed",
                    "an opened backup, 1 new file, a typed passphrase",
                ),
                "everything in the question",
            )

    asyncio.run(run())


def test_a_task_that_was_emptied_says_again_what_it_is_for() -> None:
    async def run() -> None:
        tasks = TaskModels.fresh(_settings())
        tasks.backup.input_paths = [Path("/records/will.pdf")]
        async with desk(tasks=tasks) as opened:
            await opened.until(lambda: opened.sees("1 marked file"), "the marked file")
            await opened.press("r")
            await _is_open(opened, "Restore")
            opened.tasks.backup.input_paths = []
            await opened.press("escape")
            await opened.until(lambda: opened.sees("Turn files into pages"), "the usual words")

    asyncio.run(run())


# A bad start


@pytest.mark.parametrize("content", ["this is [not toml", "[defaults.backup]\nshard_count = 'x'\n"])
def test_home_starts_with_a_broken_settings_file_and_says_so(tmp_path: Path, content: str) -> None:
    broken = tmp_path / "config.toml"
    broken.write_text(content, encoding="utf-8")

    async def run() -> None:
        async with desk(settings_file=broken) as opened:
            await _is_home(opened)
            await opened.until(
                lambda: opened.sees("settings file can't be used"), "word of the broken file"
            )
            await opened.press("n")
            await _is_open(opened, "New backup")

    asyncio.run(run())


# Around every size at which the column changes, and a window of every shape.
_WIDTHS = (116, 140, 199, 200, 205, 300)
_HEIGHTS = (34, 43, 44, 53, 54, 90)


@pytest.mark.parametrize("width", _WIDTHS)
def test_everything_on_home_is_in_view_at_every_size(width: int) -> None:
    """In one window for each width, which gets higher."""

    words = ("MAIN DOCUMENT", "RECOVERY", "SHARD", *ROWS, "shards open it.", "q quit")

    def is_laid_out(opened: Desk, height: int) -> bool:
        """Whether Home has the look for this size, and not still the one for the size before."""
        broad = "-broad" if width >= 200 else "-narrow"
        high = "-tall" if height >= 54 else "-mid" if height >= 44 else "-low"
        screen = opened.app.screen
        return screen.size == (width, height) and screen.has_class(broad, high)

    async def run() -> None:
        async with desk(size=(width, _HEIGHTS[0])) as opened:
            for height in _HEIGHTS:
                await opened.resize(width, height)
                await _is_home(opened)
                # The papers and the words below them come one after the other.
                await opened.until(
                    lambda height=height: is_laid_out(opened, height) and opened.sees(*words),
                    f"all of Home at {width}x{height}",
                )
                assert len(await _pages(opened)) == 4

    asyncio.run(run())


@pytest.mark.parametrize(
    ("size", "edition", "heights"),
    [
        ((116, 43), "-narrow -low", (11, 3)),
        ((116, 44), "-narrow -mid", (11, 5)),
        ((199, 54), "-narrow -tall", (11, 5)),
        ((200, 53), "-broad -mid", (11, 5)),
        ((200, 54), "-broad -tall", (22, 5)),
    ],
    ids=["116x43", "116x44", "199x54", "200x53", "200x54"],
)
def test_each_edition_of_home_starts_at_its_size(
    size: tuple[int, int], edition: str, heights: tuple[int, int]
) -> None:
    """The heights are those of the logo and of the first task."""

    async def run() -> None:
        async with desk(size=size) as opened:
            screen = opened.app.screen
            parts = screen.query_one(Logo), screen.query("TaskMenu > ListItem").first()
            # The first layout is that of a small window, so the size and the edition come together.
            await opened.until(
                lambda: (
                    screen.has_class(*edition.split())
                    and tuple(part.region.height for part in parts) == heights
                ),
                f"the edition {edition}",
            )

    asyncio.run(run())


def test_home_opens_with_a_built_in_theme() -> None:
    async def run() -> None:
        app = DeskApp(settings_file=DEFAULT_CONFIG_PATH)
        app.theme = "textual-light"
        async with open_desk(app) as opened:
            await _is_home(opened)

    asyncio.run(run())


def test_the_logo_moves_on_home_and_stands_still_under_another_screen() -> None:
    async def run() -> None:
        async with desk() as opened:
            logo = opened.app.screen.query_one(Logo)
            await opened.until(lambda: logo.frame is not None, "the logo to move")
            await opened.press("comma")
            await _is_open(opened, "Settings")
            assert not logo.moves
            assert logo.frame is None
            await opened.press("escape")
            await _is_home(opened)
            await opened.until(lambda: logo.frame is not None, "the logo to move again")

    asyncio.run(run())


def test_the_logo_stands_still_while_the_terminal_has_no_focus() -> None:
    async def run() -> None:
        async with desk() as opened:
            app = opened.app
            logo = app.screen.query_one(Logo)
            await opened.until(lambda: logo.frame is not None, "the logo to move")
            app.post_message(events.AppBlur())
            await opened.until(
                lambda: not app.app_focus and logo.frame is None, "the logo to stand still"
            )
            app.post_message(events.AppFocus())
            await opened.until(lambda: logo.frame is not None, "the logo to move again")

    asyncio.run(run())
