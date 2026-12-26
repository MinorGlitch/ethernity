"""The first setup: every way through it, what each one saves, and what waits until it is over."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from threading import Event

import pytest
from textual.geometry import Region
from textual.message import Message
from textual.screen import Screen

from ethernity.app.desk import settings as settings_screen
from ethernity.app.desk.app import DeskApp
from ethernity.app.desk.home import Claim, Explanation, Home
from ethernity.app.desk.pictures import Logo, PageFan
from ethernity.app.desk.setup import Choices, GoOnButton, Setup
from ethernity.config import first_run_onboarding_marker_path, mark_first_run_onboarding_complete
from ethernity.config.editing import service
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.first_setup import FirstSetup
from ethernity.tasks.settings import SavedSettings, SettingsTaskState
from ethernity.tasks.update_check import UpdateCheck
from tests.support.desk import Desk, drawing, open_desk, quick_clock, wait_for_the_test
from tests.support.desk_backup import on_the_desk
from tests.support.desk_setup import (
    DESIGN,
    PAGES,
    PAPER,
    SHEETS,
    NewComputer,
    made_up_pages,
    see,
)

HOME = "or open a backup you have"
QUESTION = "Look for new versions once a day?"
ALL = {"page_size", "render_style", "sharding"}
USUAL = {
    "page_size": "A4",
    "render_style": "sentinel",
    "backup_shard_count": None,
    "backup_shard_threshold": None,
}


@pytest.fixture(autouse=True)
def computer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> NewComputer:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    return NewComputer()


@pytest.fixture
def updates(tmp_path: Path) -> UpdateCheck:
    def github() -> bytes:
        return json.dumps({"tag_name": "v1.2.0", "body": ""}).encode()

    return UpdateCheck(tmp_path / "state" / "updates.json", installed="1.2.0", ask=github)


async def saved(opened: Desk) -> None:
    """Wait until the answers are in the file."""
    await opened.until(lambda: not opened.tasks.settings.save_pending, "the save")


async def on_home(opened: Desk) -> None:
    await see(opened, HOME)


# Every way through


@on_the_desk
async def test_three_times_enter_is_a_whole_setup(computer: NewComputer) -> None:
    async with computer.start() as opened:
        await see(opened, PAPER, "1 of 3", "Use A4", "Skip setup", "Restore a backup I have")
        await opened.press("enter")
        await see(opened, DESIGN, "2 of 3", "Use Sentinel", "Skip the rest")
        await opened.press("enter")
        await see(opened, SHEETS, "3 of 3", "Finish", "You can change it all later in Settings.")
        # Nothing is saved before the end.
        assert not computer.settings_file.exists()
        assert computer.answered is None
        await opened.press("enter")
        await on_home(opened)
        await saved(opened)
    assert computer.values == USUAL
    assert computer.answered == ALL


@on_the_desk
async def test_other_answers_are_saved_and_home_has_them(computer: NewComputer) -> None:
    async with computer.start() as opened:
        await see(opened, PAPER)
        await opened.press("down")
        await see(opened, "Use Letter")
        await opened.press("enter")
        await see(opened, DESIGN)
        await opened.press("down", "down")
        await see(opened, "Use Forge")
        await opened.press("enter")
        await see(opened, SHEETS, "The pages plus any 2 of 3 sheets open it.")
        await opened.press("down")
        await see(opened, "The pages plus any 3 of 5 sheets open it.")
        await opened.press("enter")
        await on_home(opened)
        backup = opened.tasks.backup
        assert (backup.paper_size, backup.design) == ("LETTER", "forge")
        assert (backup.shard_threshold, backup.shard_count) == (3, 5)
        await saved(opened)
    assert computer.values == {
        "page_size": "LETTER",
        "render_style": "forge",
        "backup_shard_count": 5,
        "backup_shard_threshold": 3,
    }
    assert computer.answered == ALL


@on_the_desk
async def test_esc_goes_back_and_keeps_the_answers(computer: NewComputer) -> None:
    async with computer.start() as opened:
        await see(opened, PAPER)
        # There is nothing to go back to yet.
        assert not opened.sees("esc back")
        await opened.press("escape", "down", "down", "enter")
        await see(opened, DESIGN, "esc back")
        await opened.press("down", "enter")
        await see(opened, SHEETS)
        await opened.press("escape")
        await see(opened, DESIGN, "Use Archive")
        await opened.press("escape")
        await see(opened, PAPER, "Use A5")
        await opened.press("up", "enter")
        await see(opened, DESIGN, "Use Archive")
        await opened.press("enter", "enter")
        await on_home(opened)
        await saved(opened)
    assert computer.values == {**USUAL, "page_size": "LETTER", "render_style": "archive"}


@pytest.mark.parametrize("size", [(116, 34), (120, 36), (150, 44), (200, 46), (200, 54), (214, 57)])
@on_the_desk
async def test_nothing_moves_from_one_question_to_the_next(
    computer: NewComputer, size: tuple[int, int]
) -> None:
    async with computer.start(size) as opened:
        places = []
        for question in (PAPER, DESIGN, SHEETS):
            if places:
                await opened.press("enter")
            await see(opened, question)
            screen = opened.app.screen
            places.append([screen.query_one(part).region for part in (Logo, Claim, GoOnButton)])
        assert places[0] == places[1] == places[2]


@on_the_desk
async def test_the_logo_of_the_setup_stands_still(computer: NewComputer) -> None:
    async with computer.start() as opened:
        for question in (PAPER, DESIGN, SHEETS):
            await see(opened, question)
            logo = opened.app.screen.query_one(Logo)
            assert not logo.moves
            assert logo.frame is None
            if question != SHEETS:
                await opened.press("enter")


# What has to be in view on each question: the words of each answer, which no paper has on it, the
# keys below them and the words below the papers.
_IN_VIEW = {
    PAPER: (
        *("Letter", "210 x 297 mm", "8.5 x 11 in", "148 x 210 mm"),
        *("Use A4", "Skip setup", "Restore a backup I have"),
        *("Every page is made for this paper.", "Codes that get shrunk may not scan."),
    ),
    DESIGN: (
        *("Sentinel", "Archive", "Forge", "Ledger", "Maritime"),
        *("Use Sentinel", "Skip the rest"),
        *("Every page you print gets this design.", "The page counts are for"),
    ),
    SHEETS: (
        *("you can lose 1", "you can lose 2"),
        *("Finish", "You can change it all later in Settings."),
        *("any 2 of 3 sheets open it.", "Keep them in different places."),
    ),
}
# Around every size at which the column changes, and a window of every shape.
_WIDTHS = (116, 199, 200, 300)
_HEIGHTS = (34, 43, 44, 53, 54, 90)


@pytest.mark.parametrize("size", [(width, height) for width in _WIDTHS for height in _HEIGHTS])
@on_the_desk
async def test_everything_of_the_setup_is_in_view_at_every_size(
    computer: NewComputer, size: tuple[int, int]
) -> None:
    async with computer.start(size) as opened:
        for question, words in _IN_VIEW.items():
            await see(opened, question, *words, "q quit")
            screen = opened.app.screen
            assert isinstance(screen, Setup)
            answers = screen.query_one(f"#{screen.step} Choices", Choices)
            assert answers.max_scroll_y == 0
            assert screen.region.contains_region(screen.query_one(GoOnButton).region)
            if question != SHEETS:
                await opened.press("enter")


@pytest.mark.parametrize(
    ("size", "edition", "heights"),
    [
        ((116, 43), "-narrow -low", (11, 1, 3)),
        ((116, 44), "-narrow -mid", (11, 3, 3)),
        ((199, 54), "-narrow -tall", (11, 3, 3)),
        ((200, 53), "-broad -mid", (11, 3, 3)),
        ((200, 54), "-broad -tall", (22, 3, 5)),
    ],
)
@on_the_desk
async def test_each_edition_of_the_setup_starts_at_its_size(
    computer: NewComputer, size: tuple[int, int], edition: str, heights: tuple[int, int, int]
) -> None:
    """The heights are those of the logo, of the first answer and of the button."""

    async with computer.start(size) as opened:
        await see(opened, PAPER)
        screen = opened.app.screen
        answer = screen.query("#paper ListItem").first()
        parts = screen.query_one(Logo), answer, screen.query_one(GoOnButton)
        # The first layout is that of a small window, so the size and the edition come together.
        await opened.until(
            lambda: (
                screen.has_class(*edition.split())
                and tuple(part.region.height for part in parts) == heights
            ),
            f"the edition {edition}",
        )


@pytest.mark.parametrize("size", [(116, 34), (120, 36), (160, 45), (200, 54)])
@on_the_desk
async def test_the_logo_and_the_claim_stay_where_they_are_when_home_comes(
    computer: NewComputer, size: tuple[int, int]
) -> None:
    def places() -> list[Region]:
        return [opened.app.screen.query_one(part).region for part in (Logo, Claim)]

    async with computer.start(size) as opened:
        await see(opened, PAPER)
        await opened.press("enter")
        await see(opened, DESIGN)
        before = places()
        await opened.press("s")
        await on_home(opened)
        await opened.until(lambda: places() == before, f"the logo and the claim at {before}")


# At most this many lines are free between the papers and the words about them.
_NEAR = 8


def _lines_below_the_papers(screen: Screen[object]) -> int:
    """How many lines are free between the lowest paper, with its shadow, and the words."""
    papers = screen.query_one(PageFan)
    rows = drawing(papers).halves
    lowest = max((y for y, row in enumerate(rows) if set(row) != {rows[0][0]}), default=-1)
    return screen.query_one(Explanation).region.y - papers.region.y - (lowest // 2 + 1)


@pytest.mark.parametrize("size", [(116, 90), (140, 90)])
@on_the_desk
async def test_in_a_high_window_the_words_stay_near_the_papers(
    computer: NewComputer, size: tuple[int, int]
) -> None:
    async with computer.start(size) as opened:
        # Each question has other papers, and those of the one before can still be there.
        for words, on_the_papers in (
            (PAPER, "297 mm "),
            (DESIGN, "RECOVERY"),
            (SHEETS, "SHARD 3"),
            (HOME, "RECOVERY"),
        ):
            await see(opened, words, on_the_papers)
            await opened.until(
                lambda: 0 <= _lines_below_the_papers(opened.app.screen) <= _NEAR,
                "the words to stand near the papers",
            )
            if words != HOME:
                await opened.press("enter")


@pytest.mark.parametrize("way", ["s", "Skip setup"])
@on_the_desk
async def test_skipping_the_setup_keeps_every_usual_setting(
    computer: NewComputer, way: str
) -> None:
    async with computer.start() as opened:
        await see(opened, PAPER)
        # Only looked at. Skipping doesn't take it.
        await opened.press("down")
        await see(opened, "Use Letter")
        await (opened.press("s") if way == "s" else opened.click("Skip setup"))
        await on_home(opened)
        await saved(opened)
    assert computer.values == USUAL
    assert computer.answered == set()


@on_the_desk
async def test_skipping_the_rest_keeps_the_paper(computer: NewComputer) -> None:
    async with computer.start() as opened:
        await see(opened, PAPER)
        await opened.press("down", "down", "enter")
        await see(opened, DESIGN)
        await opened.press("down")
        await see(opened, "Use Archive")
        await opened.press("s")
        await on_home(opened)
        await saved(opened)
    assert computer.values == {**USUAL, "page_size": "A5"}
    assert computer.answered == {"page_size"}


@pytest.mark.parametrize("key", ["s", "r"])
@on_the_desk
async def test_the_last_question_has_no_way_out_but_finish_and_back(
    computer: NewComputer, key: str
) -> None:
    async with computer.start() as opened:
        await see(opened, PAPER)
        await opened.press("enter", "enter")
        await see(opened, SHEETS)
        await opened.press(key)
        await opened.settle()
        assert opened.sees(SHEETS)


@pytest.mark.parametrize("way", ["r", "Restore a backup I have"])
@on_the_desk
async def test_restore_opens_restore_and_the_setup_comes_back(
    computer: NewComputer, way: str
) -> None:
    async with computer.start() as opened:
        await see(opened, PAPER)
        await opened.press("down")
        await (opened.press("r") if way == "r" else opened.click(way))
        await opened.until(lambda: opened.open_task == "restore", "Restore")
        await opened.press("escape")
        await on_home(opened)
    assert not computer.settings_file.exists()
    assert computer.answered is None
    async with computer.start() as opened:
        await see(opened, PAPER, "Use A4")


@pytest.mark.parametrize("key", ["q", "ctrl+c"])
@on_the_desk
async def test_quitting_halfway_saves_nothing_and_the_setup_comes_back(
    computer: NewComputer, key: str
) -> None:
    async with computer.start() as opened:
        await see(opened, PAPER)
        await opened.press("down", "enter")
        await see(opened, DESIGN)
        await opened.press(key)
        await opened.until(lambda: opened.closed, "the desk to close")
    assert not computer.settings_file.exists()
    assert computer.answered is None
    async with computer.start() as opened:
        await see(opened, PAPER, "Use A4")


@on_the_desk
async def test_no_other_key_leaves_the_first_question(computer: NewComputer) -> None:
    async with computer.start() as opened:
        await see(opened, PAPER)
        # Neither the help nor a step back, which Home and the other questions have.
        await opened.press("question_mark", "escape")
        await opened.settle()
        assert opened.sees(PAPER, "1 of 3")
        await opened.press("ctrl+p")
        await see(opened, "Close Ethernity")
        await opened.press("escape")
        await opened.until(lambda: not opened.sees("Close Ethernity"), "the end of the commands")
        assert opened.sees(PAPER, "1 of 3")
        # The keys still are for the answers.
        await opened.press("down")
        await see(opened, "Use Letter")
    assert not computer.settings_file.exists()
    assert computer.answered is None


@on_the_desk
async def test_it_comes_only_once(computer: NewComputer) -> None:
    async with computer.start() as opened:
        await see(opened, PAPER)
        await opened.press("s")
        await on_home(opened)
        await saved(opened)
    async with computer.start() as opened:
        await on_home(opened)
        assert not opened.sees(PAPER)


@on_the_desk
async def test_the_mouse_does_all_of_it(computer: NewComputer) -> None:
    async with computer.start() as opened:
        await see(opened, PAPER)
        await opened.click("A5")
        # A click on an answer looks at it. The button takes it.
        await see(opened, PAPER, "Use A5")
        await opened.click("Use A5")
        await see(opened, DESIGN)
        await opened.click("Maritime")
        await see(opened, "Use Maritime")
        await opened.click("Use Maritime")
        await see(opened, SHEETS)
        await opened.click("5 sheets")
        await see(opened, "any 3 of 5")
        # The button took no keys away from the answers.
        await opened.press("up")
        await see(opened, "any 2 of 3")
        await opened.press("down")
        await see(opened, "any 3 of 5")
        await opened.click("Finish")
        await on_home(opened)
        await saved(opened)
    assert computer.values == {
        "page_size": "A5",
        "render_style": "maritime",
        "backup_shard_count": 5,
        "backup_shard_threshold": 3,
    }


@on_the_desk
async def test_keys_that_come_too_fast_still_answer_the_question_they_are_for(
    computer: NewComputer,
) -> None:
    async with computer.start() as opened:
        await see(opened, PAPER)
        await opened.press_at_once("down", "enter")
        await see(opened, DESIGN)
        await opened.press_at_once("down", "enter", "down", "enter")
        await on_home(opened)
        await saved(opened)
    assert computer.values == {
        "page_size": "LETTER",
        "render_style": "archive",
        "backup_shard_count": 5,
        "backup_shard_threshold": 3,
    }


# The page counts


def _count_row(design: str, paper: str) -> str:
    return f"{PAGES[paper][design]:>2} pages"


@on_the_desk
async def test_the_pages_are_counted_for_the_paper_that_was_chosen(computer: NewComputer) -> None:
    async with computer.start() as opened:
        await see(opened, PAPER)
        await opened.press("down", "down", "enter")
        await see(opened, DESIGN, *(_count_row(design, "A5") for design in PAGES["A5"]))
        await opened.press("escape", "up", "enter")
        await see(opened, DESIGN, *(_count_row(design, "LETTER") for design in PAGES["LETTER"]))


@on_the_desk
async def test_nobody_waits_for_the_counts_and_late_ones_of_another_paper_never_show(
    computer: NewComputer,
) -> None:
    go_on = Event()

    def count(backup: BackupTaskState) -> int | None:
        if backup.paper_size == "A4":
            wait_for_the_test(go_on, "counting")
        return made_up_pages(backup)

    async with computer.start(setup=FirstSetup(count_pages=count)) as opened:
        try:
            await see(opened, PAPER)
            await opened.press("enter")
            await see(opened, DESIGN, "Sentinel", "Maritime")
            assert not re.search(r"\d pages", opened.text)
            await opened.press("escape", "down", "enter")
            await see(opened, *(_count_row(design, "LETTER") for design in PAGES["LETTER"]))
        finally:
            go_on.set()
        await opened.settle()
        assert not any(opened.sees(_count_row(design, "A4")) for design in PAGES["A4"])


@pytest.mark.parametrize("key", ["q", "r"])
@on_the_desk
async def test_real_counting_writes_no_settings(computer: NewComputer, key: str) -> None:
    async with computer.start(setup=FirstSetup()) as opened:
        await see(opened, PAPER)
        await opened.press("enter")
        await opened.until(lambda: re.search(r"\d pages", opened.text) is not None, "a count")
        await opened.press("escape")
        await see(opened, PAPER)
        await opened.press(key)
        await opened.until(lambda: opened.closed or opened.open_task == "restore", "the way out")
    assert not computer.settings_file.parent.exists()


@on_the_desk
async def test_a_design_that_cannot_be_counted_has_no_number(computer: NewComputer) -> None:
    def count(backup: BackupTaskState) -> int | None:
        return None if backup.design == "archive" else made_up_pages(backup)

    async with computer.start(setup=FirstSetup(count_pages=count)) as opened:
        await see(opened, PAPER)
        await opened.press("enter")
        await see(opened, _count_row("maritime", "A4"))
        (row,) = (line for line in opened.text.splitlines() if "Archive" in line)
        assert "pages" not in row


# Saving


@on_the_desk
async def test_a_failed_save_is_told_on_home_and_the_setup_comes_back(
    computer: NewComputer, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as full:
        full.setattr(service, "write_text_atomic", fail)
        async with computer.start() as opened:
            await see(opened, PAPER)
            await opened.press("down", "down", "enter", "enter", "enter")
            await see(opened, "Recovery kit", "The settings could not be saved: No space")
            # The answers hold until the app closes.
            assert opened.tasks.backup.paper_size == "A5"
    assert computer.values == USUAL
    assert computer.answered is None
    async with computer.start() as opened:
        await see(opened, PAPER, "Use A4")


@on_the_desk
async def test_a_change_during_the_save_keeps_the_answers(
    computer: NewComputer, updates: UpdateCheck, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The question about new versions can be answered before the setup is saved."""

    go_on, held = Event(), []
    save = settings_screen.save_settings

    def slow(settings: SettingsTaskState) -> SavedSettings:
        held.append(settings)
        wait_for_the_test(go_on, "saving")
        return save(settings)

    monkeypatch.setattr(settings_screen, "save_settings", slow)
    async with computer.start(updates=updates) as opened:
        await see(opened, PAPER)
        await opened.press("down", "enter")
        await see(opened, DESIGN)
        await opened.press("s")
        await see(opened, QUESTION)
        await opened.until(lambda: bool(held), "the first save")
        assert computer.answered is None
        await opened.press("enter")
        await see(opened, "Ethernity looks once a day.")
        go_on.set()
        await saved(opened)
        assert opened.tasks.settings.setting_value("check_for_updates") is True
    assert computer.values == {**USUAL, "page_size": "LETTER"}
    assert computer.answered == {"page_size"}


# The question about new versions waits for the end


async def _question_waits(opened: Desk, messages: list[Message]) -> None:
    await opened.until(
        lambda: any(isinstance(message, DeskApp.UpdateStep) for message in messages),
        "the app to know that it wants to ask",
    )


async def _finish(opened: Desk) -> None:
    await opened.press("enter", "enter", "enter")


async def _skip(opened: Desk) -> None:
    await opened.press("s")


async def _skip_the_rest(opened: Desk) -> None:
    await opened.press("enter", "s")


@pytest.mark.parametrize("leave", [_finish, _skip, _skip_the_rest])
@on_the_desk
async def test_the_question_about_new_versions_comes_after_the_setup(
    computer: NewComputer, updates: UpdateCheck, leave: Callable[[Desk], Awaitable[None]]
) -> None:
    messages: list[Message] = []
    async with computer.start(updates=updates, watch=messages.append) as opened:
        await see(opened, PAPER)
        await _question_waits(opened, messages)
        await opened.settle()
        assert not opened.sees(QUESTION)
        await leave(opened)
        await see(opened, "Recovery kit", QUESTION)
        await saved(opened)
    assert computer.answered is not None


@on_the_desk
async def test_after_restore_the_question_waits_for_home(
    computer: NewComputer, updates: UpdateCheck
) -> None:
    messages: list[Message] = []
    async with computer.start(updates=updates, watch=messages.append) as opened:
        await see(opened, PAPER)
        await _question_waits(opened, messages)
        await opened.press("r")
        await opened.until(lambda: opened.open_task == "restore", "Restore")
        await opened.settle()
        assert not opened.sees(QUESTION)
        await opened.press("escape")
        await see(opened, "Recovery kit", QUESTION)


# Who gets it


@on_the_desk
async def test_without_the_argument_nobody_gets_it(computer: NewComputer) -> None:
    async with computer.start(setup=None) as opened:
        await on_home(opened)
        await opened.settle()
        assert not opened.sees(PAPER)
        assert isinstance(opened.app.screen, Home)


@on_the_desk
async def test_a_user_who_finished_it_or_changed_a_setting_starts_on_home(
    computer: NewComputer,
) -> None:
    mark_first_run_onboarding_complete()
    async with computer.start() as opened:
        await on_home(opened)
    first_run_onboarding_marker_path().unlink()
    built_in = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    computer.settings_file.write_text(built_in.replace('"A4"', '"A5"'), encoding="utf-8")
    async with computer.start() as opened:
        await on_home(opened)


@on_the_desk
async def test_a_file_that_cannot_be_read_leads_to_home_with_its_notice(
    computer: NewComputer,
) -> None:
    computer.settings_file.parent.mkdir(parents=True)
    computer.settings_file.write_text("this is = = no settings file", encoding="utf-8")
    async with computer.start() as opened:
        await see(opened, "Recovery kit", "Your settings file can't be used.")
        assert not opened.sees(PAPER)


@on_the_desk
async def test_another_settings_file_gets_no_setup(computer: NewComputer, tmp_path: Path) -> None:
    """Its answers would go to a file that the app was not opened with."""

    other = tmp_path / "other.toml"
    other.write_bytes(DEFAULT_CONFIG_PATH.read_bytes())
    app = DeskApp(settings_file=other, clock=quick_clock(), setup=FirstSetup())
    async with open_desk(app) as opened:
        await on_home(opened)


# The window


@on_the_desk
async def test_a_small_window_covers_it_and_the_same_question_comes_back(
    computer: NewComputer,
) -> None:
    async with computer.start() as opened:
        await see(opened, PAPER)
        await opened.press("down", "enter")
        await see(opened, DESIGN)
        await opened.press("down")
        await see(opened, "Use Archive")
        await opened.resize(100, 30)
        assert not opened.sees(DESIGN)
        await opened.press("enter", "s", "down")
        await opened.resize(116, 34)
        await see(opened, DESIGN, "Use Archive")
        await opened.press("down")
        await see(opened, "Use Forge")


@on_the_desk
async def test_it_can_start_in_a_window_that_is_too_small(computer: NewComputer) -> None:
    async with computer.start((100, 30)) as opened:
        await see(opened, "Make the window larger")
        await opened.resize(120, 36)
        await see(opened, PAPER)
        await opened.press("s")
        await on_home(opened)
        await saved(opened)
    assert computer.answered == set()
