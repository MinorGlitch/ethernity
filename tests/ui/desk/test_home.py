"""Home: opening a task, what it says about the saved settings, and what the tasks still hold."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from textual import events

from ethernity.app.desk import home
from ethernity.app.desk.defaults import load_saved_settings
from ethernity.app.desk.pictures.logo import Logo
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.page_sketch import PageSketch, PrintedDocument, page_sketch
from ethernity.app.desk.task_types import TaskModels
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.kit import service as kit_service
from ethernity.render.types import ShardPosition
from tests.support.desk import Desk, desk
from tests.support.samples import LARGE_WINDOW, SMALLEST_WINDOW, USUAL_WINDOW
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


@pytest.mark.usefixtures("quick_kit")
@pytest.mark.parametrize(("key", "name"), KEYS.items())
async def test_a_letter_opens_its_task_and_esc_comes_back(key: str, name: str) -> None:
    async with desk() as opened:
        await opened.press(key)
        await _is_open(opened, name)
        await opened.press("escape")
        await _is_home(opened)


async def test_the_separator_ignores_clicks_but_the_task_description_opens_its_task() -> None:
    async with desk() as opened:
        await _is_home(opened)
        await opened.click("or open a backup you have")
        assert opened.open_task is None
        await opened.click("When one is lost")
        await _is_open(opened, "Replace shards")


@pytest.mark.parametrize("keys", [("enter", "enter"), ("n", "r")])
async def test_keys_in_quick_succession_open_one_screen(keys: tuple[str, str]) -> None:
    async with desk() as opened:
        await opened.press_at_once(*keys)
        await _is_open(opened, "New backup")
        await opened.press("escape")
        await _is_home(opened)


# The papers and the words beside them


@pytest.mark.usefixtures("quick_kit")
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
async def test_the_papers_follow_the_task_that_enter_opens(
    steps: int, words: tuple[str, ...]
) -> None:
    async with desk() as opened:
        # Move past the ends of the list. The selection must stay on the final row.
        if steps == 0:
            await opened.press("up")
        else:
            await opened.press(*["down"] * (9 if steps == 5 else steps))
        await opened.until(lambda: opened.sees(*words), "the papers of the task")
        assert not re.search(r"\d\s*/\s*\d|\bPAGE\b", opened.text)
        await opened.press("enter")
        await _is_open(opened, ROWS[steps])


@pytest.mark.parametrize(
    ("size", "needed", "sheets", "words", "shown"),
    [
        (LARGE_WINDOW, 3, 5, "The pages plus any 3 of 5 shards open it.", 2),
        (LARGE_WINDOW, 5, 5, "The pages plus all 5 shards open it.", 2),
        (USUAL_WINDOW, 1, 1, "The pages plus the shard open it.", 1),
    ],
)
async def test_the_sentence_and_the_sheets_follow_the_saved_settings(
    size: tuple[int, int], needed: int, sheets: int, words: str, shown: int
) -> None:
    saved = _settings(backup_shard_threshold=needed, backup_shard_count=sheets)

    async with desk(tasks=TaskModels.fresh(saved), size=size) as opened:
        await opened.until(lambda: opened.sees(words, "SHARD 1"), "the sentence and a shard")
        assert opened.fan is not None
        # The second one looks out behind the first, too little of it to read its name.
        names = [paper.name for paper in opened.fan.papers if "SHARD" in paper.name]
        assert names == [f"SHARD {number}" for number in range(1, shown + 1)]

        # Restore cannot assume that the backup being opened uses today's settings.
        await opened.press("down")
        await opened.until(lambda: opened.sees("enough shards.", "SHARD"), "the papers")
        assert len(await _pages(opened)) == 3
        assert not re.search(r"SHARD \d", opened.text)


async def test_a_backup_without_sheets_shows_none(monkeypatch: pytest.MonkeyPatch) -> None:
    # The settings can't say this today, but a backup can.
    alone = BackupRequest(recovery_method="single_phrase")
    monkeypatch.setattr(home, "request_from_saved_defaults", lambda *_: alone)

    async with desk() as opened:
        await opened.until(
            lambda: opened.sees("The pages and the guide open it.", "RECOVERY"), "the sentence"
        )
        assert not opened.sees("SHARD")


async def test_home_uses_the_saved_paper_and_updates_the_design_and_quorum() -> None:
    initial = _settings(render_style="sentinel", page_size="A5")
    async with desk(tasks=TaskModels.fresh(initial)) as opened:
        before = await _pages(opened)
        assert before[0] == page_sketch("sentinel", "A5", PrintedDocument("backup"))
        await opened.until(
            lambda: "#f2a20d" in opened.colours and opened.sees("any 2 of 3 shards"), "Sentinel"
        )
        await opened.press("comma")
        await _is_open(opened, "Settings")
        opened.app.apply_defaults(
            _settings(render_style="ledger", backup_shard_threshold=3, backup_shard_count=5)
        )
        await opened.press("escape")
        await opened.until(
            lambda: "#fbf6ef" in opened.colours and opened.sees("any 3 of 5 shards"), "Ledger"
        )
        assert "#f2a20d" not in opened.colours
        after = await _pages(opened)
        assert not set(before) & set(after)
        assert after[1] == page_sketch("ledger", "A4", PrintedDocument("guide"))
        assert after[2:] == [
            page_sketch(
                "ledger",
                "A4",
                PrintedDocument("sheet", sheet=ShardPosition(index=i, total=5, threshold=3)),
            )
            for i in (1, 2)
        ]


async def test_a_task_that_holds_something_says_so_and_nothing_secret() -> None:
    async with desk() as opened:
        await opened.press("n")
        await _is_open(opened, "New backup")
        opened.tasks.backup.input_paths = [Path(f"/records/{n}.pdf") for n in range(8)]
        opened.tasks.add_files.inputs.passphrase = SECRET
        await opened.press("escape")
        await opened.until(
            lambda: opened.sees("8 marked files", "a typed passphrase"), "what the tasks hold"
        )
        assert not opened.sees("Turn files into pages")
        assert not opened.sees("Print an update")
        assert opened.sees("Get the files back", "Fold updates into one")
        assert not opened.sees("correct")
        assert "28" not in opened.text
        await opened.press("r")
        await _is_open(opened, "Restore")
        opened.tasks.backup.input_paths = []
        await opened.press("escape")
        await opened.until(lambda: opened.sees("Turn files into pages"), "the usual words")


async def test_what_a_task_holds_is_never_cut() -> None:
    """The room for it is the same in every window, so the smallest one shows it."""
    tasks = TaskModels.fresh(_settings())
    for state in (tasks.add_files, tasks.replace_recovery_docs, tasks.rebuild, tasks.restore):
        state.inputs.passphrase = SECRET
    tasks.backup.input_dirs = [Path(f"/records/{n}") for n in range(1000)]
    tasks.backup.input_paths = [Path(f"/records/{n}.pdf") for n in range(1000)]
    tasks.backup.passphrase = SECRET
    tasks.add_files.inputs.source_paths = [Path("/backup")]
    tasks.add_files.input_paths = [Path("/records/will.pdf")]
    tasks.replace_recovery_docs.inputs.recovery_documents = [Path("/sheet.pdf")]
    tasks.rebuild.inputs.source_paths = [Path("/backup")]
    tasks.kit.paper_size = "LETTER"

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


# A bad start


@pytest.mark.parametrize("content", ["this is [not toml", "[defaults.backup]\nshard_count = 'x'\n"])
async def test_home_starts_with_a_broken_settings_file_and_says_so(
    tmp_path: Path, content: str
) -> None:
    broken = tmp_path / "config.toml"
    broken.write_text(content, encoding="utf-8")

    async with desk(settings_file=broken) as opened:
        await _is_home(opened)
        assert opened.tasks.settings.config_path == broken
        await opened.until(
            lambda: opened.sees("settings file can't be used"), "word of the broken file"
        )
        await opened.press("n")
        await _is_open(opened, "New backup")


@pytest.mark.parametrize(
    ("width", "height", "logo_height", "row_height"),
    [
        (116, 43, 11, 3),
        (116, 44, 11, 5),
        (199, 54, 11, 5),
        (300, 34, 11, 3),
        (200, 53, 11, 5),
        (200, 54, 22, 5),
    ],
)
async def test_home_fits_at_layout_boundaries_and_when_shrunk(
    width: int, height: int, logo_height: int, row_height: int
) -> None:
    async with desk(size=(width, height)) as opened:
        screen = opened.app.screen
        logo = screen.query_one(Logo)
        first = screen.query("TaskMenu > ListItem").first()
        await opened.until(
            lambda: (
                (logo.region.height, first.region.height) == (logo_height, row_height)
                and opened.sees(
                    *ROWS, "MAIN DOCUMENT", "RECOVERY", "SHARD", "shards open it.", "q quit"
                )
            ),
            f"Home at {width}x{height}",
        )
        if width == 200 and height == 54:
            await opened.resize(*SMALLEST_WINDOW)
            await opened.until(
                lambda: (
                    (logo.region.height, first.region.height) == (11, 3)
                    and opened.sees(
                        *ROWS, "MAIN DOCUMENT", "RECOVERY", "SHARD", "shards open it.", "q quit"
                    )
                ),
                "the smallest Home",
            )


async def test_the_logo_moves_on_home_and_stands_still_under_another_screen() -> None:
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


async def test_the_logo_stands_still_while_the_terminal_has_no_focus() -> None:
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
