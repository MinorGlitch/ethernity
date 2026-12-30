"""The controls side by side, as on New backup."""

from __future__ import annotations

import asyncio
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Label, Static

from ethernity.app.desk.file_rows import PROBLEM_WORDS, FileRow, list_folder, with_shares
from ethernity.app.desk.pictures.page import Document, PageView
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.page_plan import DocumentRow
from ethernity.app.desk.printing.page_sketch import PrintedDocument, page_sketch
from ethernity.app.desk.screens import backup_choices
from ethernity.app.desk.widgets.choices import ChoiceRow
from ethernity.app.desk.widgets.controls import (
    DetailedValueList,
    DocumentList,
    FileTree,
    LoudButton,
    ValueList,
)
from ethernity.app.desk.widgets.dialogs import DeskScreen
from ethernity.app.desk.widgets.key_row import KeyRow
from ethernity.jobs.backup.request import BackupRequest
from tests.support.cells import stand
from tests.support.desk import desk
from tests.support.samples import LARGE_WINDOW, USUAL_WINDOW, in_windows


def _file(name: str, size: int, folder: str = "", *, marked: bool = True) -> FileRow:
    return FileRow(
        key=f"/records/{folder}{name}",
        name=name,
        folder=False,
        size=size,
        marked="yes" if marked else "no",
    )


_LEGAL = "/records/legal"
_ALL_FILES = with_shares(
    (
        FileRow(
            key="/records/letters-to-the-kids",
            name="letters-to-the-kids",
            folder=True,
            size=31_400,
            count=9,
        ),
        FileRow(key=_LEGAL, name="legal", folder=True, size=38_900, count=5, marked="yes"),
        FileRow(
            key="/records/photos",
            name="photos",
            folder=True,
            size=4_400_000_000,
            count=812,
            problem="too_large",
        ),
        _file("accounts.kdbx", 11_300),
        _file("gpg-secret-key.asc", 5_200),
        _file("house-inventory.csv", 7_700, marked=False),
        _file("recovery-codes.txt", 1_400),
        FileRow(
            key="/records/scan-of-passport.tiff",
            name="scan-of-passport.tiff",
            folder=False,
            size=48_200_000,
            problem="too_large",
        ),
        _file("deed-14-elm-street.pdf", 14_200, "legal/"),
        _file("life-insurance.pdf", 9_800, "legal/"),
        _file("power-of-attorney.pdf", 5_900, "legal/"),
        _file("trust.pdf", 4_100, "legal/"),
        _file("will-2026.pdf", 4_900, "legal/"),
    ),
    opened={_LEGAL},
)
FILES = _ALL_FILES[:8]
FILES_INSIDE = {_LEGAL: _ALL_FILES[8:]}


def _choice(key: str, label: str, value: str) -> ChoiceRow:
    return ChoiceRow(
        key=key, label=label, value=value, changed=False, can_go_down=True, can_go_up=True
    )


KEY_CHOICES = (
    _choice("sheets", "Shards", "3"),
    _choice("needed", "Needed", "2"),
    "",
    _choice("passphrase", "Passphrase", "24 words"),
    _choice("signing_key", "Signing key", "in the backup"),
)
OPTIONS = (
    "Paper",
    replace(_choice("base_dir", "Keep paths from", "[2026] taxes"), kind="pick", changed=True),
    ChoiceRow(
        key="qr_density",
        label="QR code density",
        value="512 bytes",
        hint="More: fewer pages, finer codes",
        changed=False,
        can_go_down=True,
        can_go_up=False,
    ),
    replace(_choice("sheets", "Shards", "5"), changed=True, hint="Any 3 open it"),
)
DOCUMENTS = (
    DocumentRow(kind="backup", name="Backup", pages=14),
    DocumentRow(kind="guide", name="Recovery guide", pages=54),
    DocumentRow(kind="inventory", name="Inventory", pages=2),
    DocumentRow(kind="sheet", name="Shards", pages=3),
)


MAIN_DOCUMENT = Document(
    kind="backup",
    page=page_sketch("sentinel", "A4", PrintedDocument("backup"), 1, 14),
    name="MAIN",
    pages=14,
)


class Sampler(DeskScreen[None]):
    """New backup, as in the approved picture, without anything behind it."""

    BINDINGS = [
        Binding("tab", "app.focus_next", "next"),
        Binding("m", "more_options", "more options"),
        Binding("escape", "home", "home"),
        Binding("question_mark", "help", "help"),
    ]
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (150, "-wide")]
    CSS = """
    Sampler {
        &.-wide .prints {
            width: 56;
        }
        .masthead {
            height: 1;
            padding: 0 0 0 1;
        }
        .masthead Label {
            width: auto;
        }
        .mark {
            padding: 0 1 0 0;
            color: $accent;
            text-style: bold;
        }
        .app {
            text-style: bold;
        }
        .divider {
            padding: 0 2;
            color: $dim;
        }
        .where {
            width: 1fr;
            margin: 0 1 1 1;
            padding: 0 0 0 2;
            color: $dim;
        }
        .panels {
            height: 1fr;
            margin: 0 1;
        }
        .left {
            width: 1fr;
            padding: 0 1 0 0;
        }
        .slab {
            padding: 1 0;
        }
        .slab-head {
            padding: 0 2 0 1;
        }
        .prints .slab-head {
            padding: 0 2 0 1;
        }
        .key {
            height: 10;
            margin: 1 0 0 0;
        }
        .prints {
            width: 42;
        }
        FileTree {
            height: 1fr;
        }
        .facts {
            width: 39;
            padding: 0 0 0 2;
        }
        .cards {
            height: 5;
        }
        .card {
            width: 6;
            height: 4;
            margin: 0 2 0 0;
            color: $ink;
            background: $paper;
            border-top: outer $doc-sheet;
            text-align: center;
            text-style: bold;
        }
        .card.spare {
            opacity: 40%;
        }
        .quiet {
            width: 1fr;
            color: $muted;
        }
        .key ValueList {
            width: 35;
        }
        PageView {
            margin: 0 0 1 0;
        }
        .prints DocumentList {
            margin: 0 1 0 0;
        }
        .bar {
            height: 3;
            margin: 1 1;
            background: $raised;
            border-left: wide $raised;
        }
        .bar:focus-within {
            border-left: wide $accent;
        }
        .bar Label {
            width: auto;
            margin: 1 0;
            padding: 0 0 0 1;
        }
        .ready {
            color: $success;
            text-style: bold;
        }
        .loud-words {
            text-style: bold;
        }
        .bar .arrow {
            margin: 1 0 1 3;
            color: $accent;
            text-style: bold;
        }
        .bar .aside-words {
            width: 1fr;
            padding: 0 0 0 2;
            color: $muted;
        }
    }
    """

    def compose(self) -> ComposeResult:
        with Horizontal(classes="masthead"):
            yield Label("∞", classes="mark")
            yield Label("ethernity", classes="app")
            yield Label("›", classes="divider")
            yield Label("New backup")
        yield Label(
            "/visual-fixtures/family-records/long-archive-name-for-responsive-layout-testing/",
            classes="where",
        )
        with Horizontal(classes="panels"):
            with Vertical(classes="left"):
                yield from self._files()
                yield from self._key()
            with Vertical(classes="slab prints"):
                yield from self._head("Prints", "Sentinel A4")
                page = PageView()
                page.document, page.planned = MAIN_DOCUMENT, True
                yield page
                documents = DocumentList()
                documents.documents = DOCUMENTS
                yield documents
        with Horizontal(classes="bar"):
            yield Label("✓", classes="ready")
            yield Label("6 PDFs, about 73 pages", classes="loud-words")
            yield Label("→", classes="arrow")
            yield Label("backup-‹id›/", classes="loud-words")
            yield Label("new folder here", classes="aside-words")
            yield LoudButton("Review pages", shortcut="r")
        yield KeyRow()

    def _head(self, title: str, fact: str) -> ComposeResult:
        with Horizontal(classes="slab-head"):
            yield Label(title, classes="slab-title")
            yield Label(fact, classes="slab-fact")

    def _files(self) -> ComposeResult:
        with Vertical(classes="slab"):
            yield from self._head("Files", "8 files, [bold $foreground]56.8 KB[/]")
            tree = FileTree()
            tree.listed = {"": FILES, **FILES_INSIDE}
            yield tree

    def _key(self) -> ComposeResult:
        with Vertical(classes="slab key"):
            yield from self._head("Key", "")
            with Horizontal():
                with Vertical(classes="facts"):
                    with Horizontal(classes="cards"):
                        yield Static("1", classes="card")
                        yield Static("2", classes="card")
                        yield Static("3", classes="card spare")
                    yield Label(
                        "pages + [bold $foreground]any 2 shards[/] open it", classes="quiet"
                    )
                values = ValueList()
                values.rows = KEY_CHOICES
                yield values

    # These keys are only here for the line at the bottom.

    def action_more_options(self) -> None: ...

    def action_home(self) -> None: ...

    def action_help(self) -> None: ...


# This one would change the title of the terminal window.
TITLE_CODE = "tax\x1b]0;hi\x1b\\es"


@in_windows(USUAL_WINDOW, LARGE_WINDOW)
def test_tab_goes_through_the_panels_and_the_last_line_names_their_keys(
    size: tuple[int, int],
) -> None:
    async def run() -> None:
        async with desk(size=size) as opened:
            await opened.show(Sampler())
            assert opened.sees("Files", "will-2026.pdf", "Signing key", "Recovery guide", "54")
            for keys in ("space mark", "←→ change", "←→ design", "enter continue", "space mark"):
                await opened.until(lambda keys=keys: opened.sees(keys, "tab next"), keys)
                await opened.press("tab")

    asyncio.run(run())


def test_no_control_sends_a_code_to_the_terminal_or_breaks_its_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whatever the words are, and wherever they come from."""

    def words(place: str) -> str:
        return f"{place}\x1b[31m\nend"

    monkeypatch.setitem(PROBLEM_WORDS, "unreadable", words("problem"))
    values = DetailedValueList()
    values.rows = (
        words("heading"),
        ChoiceRow(
            key="base",
            label=words("label"),
            value=words("value"),
            hint=words("hint"),
            changed=False,
            can_go_down=True,
            can_go_up=True,
        ),
    )
    documents = DocumentList()
    documents.documents = (DocumentRow(kind="kit", name=words("kit"), pages=1),)
    tree = FileTree()
    tree.listed = {
        "": (
            FileRow(key="1", name=words("file"), folder=False, size=1),
            FileRow(key="2", name="other", folder=True, problem="unreadable"),
        )
    }
    button = LoudButton(words("button"), shortcut=words("key"))

    async def run() -> None:
        async with stand(values, documents, button, tree) as opened:
            text = opened.desk.text
            assert "\x1b" not in text
            places = (
                "heading",
                "label",
                "value",
                "hint",
                "kit",
                "file",
                "problem",
                "button",
                "key",
            )
            missing = [place for place in places if f"{place}\ufffd[31m\ufffdend" not in text]
            assert missing == []

    asyncio.run(run())


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such names")
@pytest.mark.parametrize(
    ("name", "shown"),
    [(TITLE_CODE, "tax\ufffd]0;hi\ufffd\\es"), ("two\nlines", "two\ufffdlines")],
    ids=["a code", "a line break"],
)
def test_a_folder_with_a_strange_name_is_listed_and_chosen_safely(
    tmp_path: Path, name: str, shown: str
) -> None:
    folder = tmp_path / name
    folder.mkdir()
    task = BackupRequest()
    assert task.set_base_dir(folder) is None
    values = DetailedValueList()
    values.rows = backup_choices.option_rows(task, SettingsTaskState())
    tree = FileTree()
    tree.listed = {"": list_folder(tmp_path).rows}

    async def run() -> None:
        async with stand(values, tree) as opened:
            assert "\x1b" not in opened.desk.text
            (chosen,) = [line for line in opened.desk.text.splitlines() if "Keep paths" in line]
            assert shown in chosen
            assert opened.desk.sees(f"{shown}/")

    asyncio.run(run())
