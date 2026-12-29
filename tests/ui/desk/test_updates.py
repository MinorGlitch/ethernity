"""New versions: the question at the first start, the panel, and that nothing gets in the way."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event

import pytest

from ethernity.app.desk import app as desk_app, settings as settings_screen, updates as panels
from ethernity.app.desk.app import DeskApp
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.tasks.models import TaskIssue
from ethernity.tasks.settings import SavedSettings, read_settings_file
from ethernity.tasks.update_check import UpdateCheck
from ethernity.tasks.update_ways import UpdateWay
from tests.support.desk import Desk, on_the_desk, open_desk, quick_clock
from tests.support.samples import LARGE_WINDOW, USUAL_WINDOW
from tests.support.waiting import wait_for_the_test

QUESTION = "Look for new versions once a day?"
NEW = "A new version is out"
PAGE = "https://github.com/MinorGlitch/ethernity/releases/tag/v1.3.0"
NOTES = "## Highlights\n- **Rebuild**: Fold updates into one fresh backup\n"
BREW = UpdateWay("brew upgrade ethernity", needs_download=False)
DEB = UpdateWay("sudo apt install ./ethernity-v1.3.0-linux-x64.deb", needs_download=True)


class Computer:
    """A computer with Ethernity on it, and what GitHub says there."""

    def __init__(self, folder: Path) -> None:
        self.settings = folder / "config.toml"
        self.settings.write_text(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")
        self.state = folder / "state" / "updates.json"
        self.asked = 0
        self.notes = NOTES
        self.wait: Callable[[], None] = lambda: None

    def look(self) -> None:
        """Turn it on, as an earlier start did."""
        text = self.settings.read_text(encoding="utf-8")
        assert "\ncheck = false" in text
        self.settings.write_text(text.replace("\ncheck = false", "\ncheck = true"))

    def github(self) -> bytes:
        self.asked += 1
        self.wait()
        return json.dumps({"tag_name": "v1.3.0", "body": self.notes}).encode()

    @property
    def looks(self) -> bool:
        settings = read_settings_file(self.settings).settings
        return settings.setting_value("check_for_updates") is True

    def remembers(self, name: str) -> object:
        return json.loads(self.state.read_text())[name] if self.state.exists() else None

    @asynccontextmanager
    async def start(self, size: tuple[int, int] = USUAL_WINDOW) -> AsyncIterator[Desk]:
        check = UpdateCheck(self.state, installed="1.2.0", ask=self.github)
        app = DeskApp(settings_file=self.settings, clock=quick_clock(), updates=check)
        async with open_desk(app, size=size) as opened:
            yield opened


@pytest.fixture
def computer(tmp_path: Path) -> Computer:
    return Computer(tmp_path)


@pytest.fixture(autouse=True)
def way(monkeypatch: pytest.MonkeyPatch) -> Callable[[UpdateWay], None]:
    """Say how the app was installed. Homebrew, unless a test says otherwise."""

    def installed_with(way: UpdateWay) -> None:
        monkeypatch.setattr(desk_app.Installed, "way_to", lambda _self, _version: way)

    installed_with(BREW)
    return installed_with


@pytest.fixture(autouse=True)
def pages(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The pages that the app opened in the browser."""
    opened: list[str] = []
    monkeypatch.setattr(panels, "open_page", opened.append)
    return opened


async def see(opened: Desk, *words: str) -> None:
    await opened.until(lambda: opened.sees(*words), " and ".join(words))


async def see_no(opened: Desk, words: str) -> None:
    await opened.until(lambda: not opened.sees(words), f"{words!r} to go")


async def nothing_shows(opened: Desk) -> None:
    """Wait until the app has found out what to show, and that is nothing."""
    await opened.until(lambda: not opened.app._finding_step, "the check to end")
    await opened.settle()
    assert not opened.sees(QUESTION)
    assert not opened.sees(NEW)


@on_the_desk
async def test_without_a_check_nothing_is_asked_or_shown(computer: Computer) -> None:
    computer.look()
    async with open_desk(DeskApp(settings_file=computer.settings)) as opened:
        await see(opened, "New backup")
        await nothing_shows(opened)
    assert computer.asked == 0


@pytest.mark.parametrize("keys", [("left", "enter"), ("escape",)], ids=["no", "esc"])
@on_the_desk
async def test_no_is_remembered_and_github_is_never_asked(
    computer: Computer, keys: tuple[str, ...]
) -> None:
    async with computer.start() as opened:
        await see(opened, QUESTION)
        await opened.press(*keys)
        await see(opened, "Ethernity stays offline.")
        assert not opened.sees(QUESTION)
    async with computer.start() as opened:
        await nothing_shows(opened)
    assert (computer.asked, computer.looks) == (0, False)


@on_the_desk
async def test_yes_is_saved_and_looks_at_once(computer: Computer) -> None:
    async with computer.start() as opened:
        await see(opened, QUESTION)
        await opened.press("enter")
        await see(opened, NEW, "you have 1.2.0", "brew upgrade ethernity")
        await opened.until(lambda: computer.remembers("answered") is True, "the saved answer")
        assert computer.looks
        assert not opened.tasks.settings.save_pending
    async with computer.start() as opened:
        await nothing_shows(opened)
    assert computer.asked == 1


@on_the_desk
async def test_a_yes_that_can_not_be_saved_is_told_and_asked_again(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(settings):
        problem = TaskIssue(code="DISK_FULL", message="The disk is full.")
        return SavedSettings(settings.not_saved_yet(), problem=problem)

    with monkeypatch.context() as patched:
        patched.setattr(settings_screen, "save_settings", refuse)
        async with computer.start() as opened:
            await see(opened, QUESTION)
            await opened.press("enter")
            await see(opened, "The disk is full.")
    async with computer.start() as opened:
        await see(opened, QUESTION)


@on_the_desk
async def test_quitting_over_the_question_leaves_it_open(computer: Computer) -> None:
    async with computer.start() as opened:
        await see(opened, QUESTION)
        await opened.quit()
    async with computer.start() as opened:
        await see(opened, QUESTION)


@on_the_desk
async def test_copying_the_command_closes_the_panel_and_says_it_again(
    computer: Computer,
) -> None:
    computer.look()
    async with computer.start() as opened:
        await see(opened, NEW, "w what's new", "x skip this version")
        await opened.click("Copy the command")
        await see_no(opened, NEW)
        await see(opened, "Sent to the clipboard.", "brew upgrade ethernity")
        assert opened.app.clipboard == "brew upgrade ethernity"


@pytest.mark.parametrize("keys", [("escape",), ("left", "enter")], ids=["esc", "later"])
@on_the_desk
async def test_later_shows_it_no_more_that_day(computer: Computer, keys: tuple[str, ...]) -> None:
    computer.look()
    async with computer.start() as opened:
        await see(opened, NEW)
        await opened.press(*keys)
        await see_no(opened, NEW)
        await opened.press("question_mark")
        await opened.until(lambda: opened.shows_help, "the help")
        await opened.press("escape")
        await opened.until(lambda: not opened.shows_help, "Home")
        await nothing_shows(opened)
    assert computer.remembers("skipped") == ""


@on_the_desk
async def test_whats_new_leads_back_and_skipping_still_works(computer: Computer) -> None:
    computer.look()
    async with computer.start() as opened:
        await see(opened, NEW)
        await opened.press_at_once("w", "w")
        await see(opened, "What's new in", "Rebuild", "Fold updates into one fresh backup")
        assert not opened.sees(NEW)
        await opened.press("escape")
        await see(opened, NEW)
        await opened.press("x")
        await see(opened, "You won't see 1.3.0 again.")
        assert not opened.sees(NEW)
    assert computer.remembers("skipped") == "1.3.0"


@on_the_desk
async def test_all_notes_open_in_the_browser(computer: Computer, pages: list[str]) -> None:
    computer.look()
    async with computer.start() as opened:
        await see(opened, NEW)
        await opened.press("w")
        await see(opened, "What's new in")
        await opened.press("o")
        await opened.until(lambda: pages == [PAGE], "the page")
        assert opened.sees("What's new in")


@on_the_desk
async def test_without_highlights_whats_new_is_the_page(
    computer: Computer, pages: list[str]
) -> None:
    computer.look()
    computer.notes = "* a list of changes that GitHub made"
    async with computer.start() as opened:
        await see(opened, NEW)
        await opened.press("w")
        await opened.until(lambda: pages == [PAGE], "the page")
        assert opened.sees(NEW)


@on_the_desk
async def test_the_command_for_a_download_stays_while_the_page_is_open(
    computer: Computer, pages: list[str], way: Callable[[UpdateWay], None]
) -> None:
    way(DEB)
    computer.look()
    async with computer.start() as opened:
        await see(opened, NEW, "sudo apt install ./ethernity-v1.3.0-linux-x64.deb")
        await opened.press("enter")
        await opened.until(lambda: pages == [PAGE], "the page")
        assert opened.sees("sudo apt install")


@on_the_desk
async def test_the_address_is_told_when_no_browser_opens(
    computer: Computer, way: Callable[[UpdateWay], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_address: str) -> None:
        raise OSError("no browser")

    monkeypatch.setattr(panels, "open_page", fail)
    way(UpdateWay(None, needs_download=True))
    computer.look()
    async with computer.start(size=LARGE_WINDOW) as opened:
        await see(opened, NEW, "Open the download")
        await opened.press("enter")
        await see(opened, "No browser opened.", "github.com/MinorGlitch/ethernity/releases")


@on_the_desk
async def test_it_never_opens_over_a_task(computer: Computer) -> None:
    computer.look()
    go_on = Event()
    computer.wait = lambda: wait_for_the_test(go_on, "GitHub")
    async with computer.start() as opened:
        await opened.until(lambda: computer.asked == 1, "the look")
        await opened.press("comma")
        await opened.until(lambda: opened.open_task == "settings", "Settings")
        go_on.set()
        await nothing_shows(opened)
        await opened.press("escape")
        await see(opened, NEW)


@on_the_desk
async def test_what_was_turned_off_meanwhile_is_not_shown(computer: Computer) -> None:
    computer.look()
    go_on = Event()
    computer.wait = lambda: wait_for_the_test(go_on, "GitHub")
    async with computer.start() as opened:
        await opened.until(lambda: computer.asked == 1, "the look")
        await opened.press("comma")
        await opened.until(lambda: opened.open_task == "settings", "Settings")
        opened.tasks.settings.set_setting_value("check_for_updates", False)
        opened.app.apply_defaults(opened.tasks.settings)
        go_on.set()
        await opened.press("escape")
        await opened.until(lambda: opened.open_task is None, "Home")
        await nothing_shows(opened)


@on_the_desk
async def test_the_app_closes_while_github_does_not_answer(computer: Computer) -> None:
    computer.look()
    go_on = Event()
    computer.wait = lambda: wait_for_the_test(go_on, "GitHub")
    try:
        async with computer.start() as opened:
            await opened.until(lambda: computer.asked == 1, "the look")
            await opened.quit()
    finally:
        go_on.set()


@on_the_desk
async def test_a_settings_file_that_can_not_be_read_means_no_question(computer: Computer) -> None:
    computer.settings.write_text("[render\n")
    async with computer.start() as opened:
        await see(opened, "New backup")
        await nothing_shows(opened)
    assert computer.asked == 0


@on_the_desk
async def test_it_waits_until_the_window_is_large_enough(computer: Computer) -> None:
    async with computer.start(size=(80, 24)) as opened:
        await see(opened, "Make the window larger")
        await opened.resize(*USUAL_WINDOW)
        await see(opened, QUESTION)
