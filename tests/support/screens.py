"""Open a screen or a dialog of the desk, and use it the way a person does.

New backup, Recovery kit and Settings open in a folder or on a file of the test's own. The first
setup opens on a computer that never had the app, and the dialog that tests what a task saved over
an empty Home. What they count is made up, or waits for the test.
"""

from __future__ import annotations

import errno
import os
import threading
from collections.abc import AsyncIterator, Callable, Iterable, Iterator, Mapping
from contextlib import asynccontextmanager, chdir, contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import mock

import pytest
from pypdf import PdfReader, PdfWriter
from textual import on
from textual.app import ComposeResult
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Label

from ethernity.app.desk import setup as setup_screen
from ethernity.app.desk.app import DeskApp
from ethernity.app.desk.execution.progress import KeyTest, TellKeyTest
from ethernity.app.desk.execution.recovery_check import (
    GeneratedRecoveryCheckRequest,
    GeneratedRecoveryCheckResult,
)
from ethernity.app.desk.pictures.page import Document
from ethernity.app.desk.pictures.press import KeyTestPicture, TestFacts
from ethernity.app.desk.pictures.scan import ScanFacts, ScanPicture
from ethernity.app.desk.pictures.wall import Pile
from ethernity.app.desk.preferences import SettingsTaskState, read_settings_file
from ethernity.app.desk.printing import design_preview
from ethernity.app.desk.printing.drawing import DrawPage
from ethernity.app.desk.printing.page_plan import (
    BackupCount,
    DocumentPages,
    backup_count_key,
    documents_to_make,
)
from ethernity.app.desk.printing.page_sketch import PrintedDocument, page_sketch
from ethernity.app.desk.screens import backup, check_dialog
from ethernity.app.desk.screens.check_dialog import CheckDialog, CheckPapers
from ethernity.app.desk.screens.kit import Kit
from ethernity.app.desk.task_types import TaskModels
from ethernity.app.desk.update_check import UpdateCheck
from ethernity.app.desk.widgets.controls import LoudButton
from ethernity.app.desk.widgets.dialogs import DeskScreen, TaskScreen
from ethernity.config import (
    first_run_onboarding_configured_fields,
    first_run_onboarding_marker_path,
)
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.core.app_paths import DEFAULT_CONFIG_FILENAME, user_config_file_path
from ethernity.core.execution_control import cancellation_point
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.kit import service as kit_service
from ethernity.jobs.kit.service import (
    KitCount,
    KitPlace,
    KitRequest,
    KitResult,
    KitVariant,
    look_at_kit_place,
)
from ethernity.jobs.shared.events import Phase, emit_finalizing, report
from ethernity.jobs.shared.file_scan import measure_inputs
from ethernity.jobs.shared.issues import TaskIssue
from ethernity.jobs.shared.output_checks import check_save_folder
from ethernity.jobs.shared.recovery.session import RecoverySession
from ethernity.render.types import ShardPosition
from tests.support.cells import pile
from tests.support.desk import Desk, Host, OpenDialog, open_desk, open_dialog, quick_clock
from tests.support.waiting import wait_for_the_test


def made_up_backup_count(state: BackupRequest, *, pages: int = 14) -> BackupCount:
    """What counting finds, made up at once: ``pages`` for the backup and 1 for all others."""
    key = backup_count_key(state)
    if not state.marked:
        return BackupCount(key=key)
    plan = documents_to_make(state)
    documents = tuple(
        replace(document, pages=pages if document.kind == "backup" else 1)
        for document in plan.documents
    )
    return BackupCount(
        key=key, measure=measure_inputs(state.marked), plan=replace(plan, documents=documents)
    )


class HeldBackupCount:
    """Counts that end only when the test says so. Each says how many files it was for.

    With ``count``, each finds what that does.
    """

    def __init__(self, count: Callable[[BackupRequest], BackupCount] | None = None) -> None:
        self._count = count
        self._counts: list[tuple[BackupRequest, Event]] = []
        self._all = False

    def __call__(self, state: BackupRequest) -> BackupCount:
        end = Event()
        self._counts.append((state, end))
        if not self._all:
            wait_for_the_test(end, "the count of the pages")
        if self._count is not None:
            return self._count(state)
        return made_up_backup_count(state, pages=100 + len(state.marked))

    @property
    def states(self) -> list[BackupRequest]:
        return [state for state, _ in self._counts]

    def finish(self, number: int) -> None:
        self._counts[number][1].set()

    def finish_all(self) -> None:
        """Let all counts end, and later ones at once."""
        self._all = True
        for _, end in self._counts:
            end.set()


class HeldFolderCheck:
    """A look at the save folder that takes until the test lets it end.

    With ``only``, looking at any other folder takes no time.
    """

    def __init__(self, only: Path | None = None) -> None:
        self.end = Event()
        self._only = only

    def __call__(self, folder: Path) -> TaskIssue | None:
        if self._only in (None, folder):
            wait_for_the_test(self.end, "the look at the save folder")
        return check_save_folder(folder)


class BackupHost(Host):
    """The desk. It keeps what New backup asks of the app."""

    def __init__(self) -> None:
        super().__init__()
        self.tasks = TaskModels.fresh(SettingsTaskState.from_current(DEFAULT_CONFIG_PATH))
        self.reviews = 0
        self.asked_for_help = 0

    @on(TaskScreen.RunAsked)
    def note_review(self, message: TaskScreen.RunAsked) -> None:
        # The app would open the last look. These tests stay on New backup.
        message.prevent_default()
        self.reviews += 1

    @on(TaskScreen.HelpAsked)
    def note_help(self, message: TaskScreen.HelpAsked) -> None:
        message.prevent_default()
        self.asked_for_help += 1


class Elsewhere(DeskScreen[None]):
    """Another screen, to go to and come back from."""

    BINDINGS = [("escape", "dismiss", "back")]

    def compose(self) -> ComposeResult:
        yield Label("Another place")


class NewBackup(OpenDialog):
    """New backup on screen."""

    host: BackupHost

    @property
    def state(self) -> BackupRequest:
        """What the app would back up now."""
        return self.host.tasks.backup

    @property
    def marked(self) -> set[str]:
        return {path.name for path in self.state.marked}

    async def light(self, name: str) -> None:
        """Go down the list to a file or folder. It has to be there."""
        await self.press("home")
        for _ in range(50):
            if self.lit == name:
                return
            await self.press("down")
        raise AssertionError(f"{name!r} is not in the list. Screen:\n{self.desk.text}")

    async def mark(self, *names: str) -> None:
        """Mark files and folders, or take their marks away, and wait for it."""
        for name in names:
            before = self.state.marked
            await self.light(name)
            await self.press("space")
            await self.desk.until(
                lambda before=before: self.state.marked != before, f"the mark of {name!r}"
            )

    async def click_again(self, words: str) -> None:
        """Click on the loud button once more. Just after a click it takes no other one."""
        button = self.host.screen.query_one(LoudButton)
        await self.desk.until(lambda: not button.has_class("-active"), "the button to come up")
        await self.click(words)

    async def wait_for_counts_at_work(self, number: int) -> None:
        """Wait until so many counts are not over yet. One for old files is over when its answer
        has come, whatever the desk does with that."""
        await self.desk.until(
            lambda: (
                sum(
                    worker.group == "count" and not worker.is_finished
                    for worker in self.host.workers
                )
                == number
            ),
            f"{number} counts at work",
        )

    async def go_to(self, screen: DeskScreen[None]) -> None:
        self.host.call_later(self.host.push_screen, screen)
        await self.desk.until(lambda: self.host.screen is screen, "the other screen")

    def line_with(self, words: str) -> str:
        """The first line on screen with these words in it."""
        return next((line for line in self.desk.text.splitlines() if words in line), "")


@asynccontextmanager
async def open_new_backup(
    folder: Path,
    *,
    marked: Iterable[Path] = (),
    save_in: Path | None = None,
    keep_paths_from: Path | None = None,
    count: Callable[[BackupRequest], BackupCount] | None = made_up_backup_count,
    check_folder: Callable[[Path], TaskIssue | None] = check_save_folder,
    open_pdfs: Callable[[tuple[Path, ...]], None] | None = None,
    size: tuple[int, int] = (120, 36),
) -> AsyncIterator[NewBackup]:
    """Start the desk in ``folder`` and open New backup.

    Without a ``count`` the screen counts as it does for a user.
    """
    host = BackupHost()
    for path in marked:
        host.tasks.backup.mark(path)
    host.tasks.backup.output_dir = save_in
    host.tasks.backup.set_base_dir(keep_paths_from)
    counting = (
        nullcontext()
        if count is None
        else mock.patch.object(
            backup, "count_backup", lambda state, *, measured, kept: count(state)
        )
    )
    with (
        chdir(folder),
        TemporaryDirectory() as cache,
        # Samples are kept there. Without this it is the cache of whoever runs the tests.
        mock.patch.object(design_preview, "user_cache_dir_path", return_value=Path(cache)),
        counting,
        mock.patch.object(backup, "check_save_folder", check_folder),
        mock.patch.object(design_preview, "open_documents", side_effect=open_pdfs),
    ):
        async with open_desk(host, size=size) as desk:
            try:
                opened = NewBackup(desk, host)
                screen = backup.Backup(host.tasks)
                host.call_later(host.push_screen, screen, opened.answers.append)
                await desk.until(lambda: host.screen is screen, "New backup")
                await desk.until(lambda: opened.lit is not None, "the files")
                yield opened
            finally:
                if isinstance(count, HeldBackupCount):
                    count.finish_all()
                if isinstance(check_folder, HeldFolderCheck):
                    check_folder.end.set()


USUAL_NAME = "recovery_kit_qr.pdf"


def quick_kit_count(state: KitRequest, variant: KitVariant) -> KitCount:
    """What counting finds for the usual design, made up at once."""
    return KitCount(key=state.count_key(variant), pages=5 if variant == "lean" else 6)


class HeldKitCount:
    """Counts that end only when the test says so. ``counted`` has what each was for."""

    def __init__(self) -> None:
        self.end = Event()
        self.counted: list[KitVariant] = []

    def __call__(self, state: KitRequest, variant: KitVariant) -> KitCount:
        self.counted.append(variant)
        wait_for_the_test(self.end, "the count of the pages")
        return quick_kit_count(state, variant)


def kit_saved_at_once(kit: KitRequest) -> KitResult:
    """A run that saves a file in no time. It is no PDF, so nothing may open it."""
    kit.output_path.write_bytes(b"a kit")
    return KitResult(output_path=kit.output_path, chunk_count=10, bytes_total=5, pages=5)


def kit_refused_at_the_end(kit: KitRequest) -> KitResult:
    """A run that gets as far as saving, where the disk refuses the file."""
    for phase in (Phase.PREPARE, Phase.OUTPUT, Phase.RENDER, Phase.VERIFY):
        report(phase)
    emit_finalizing()
    raise PermissionError(errno.EACCES, "Permission denied", str(kit.output_path))


class OpenKit(OpenDialog):
    """Recovery kit on screen."""

    @property
    def state(self) -> KitRequest:
        """The kit that the app would make now."""
        return self.host.tasks.kit

    async def last_look(self) -> None:
        """Go on to the last look, and wait until the run can be started or refused."""
        await self.press("r")
        await self.wait_for_last_look()

    async def wait_for_last_look(self) -> None:
        await self.wait_to_see("Go back", "enter go")

    async def back_on_the_kit(self) -> None:
        await self.desk.until(lambda: self.desk.open_task == "kit", "Recovery kit")

    async def name_the_file(self, name: str) -> None:
        """Save the kit under another name in the folder on show."""
        await self.press("w")
        await self.wait_to_see("Save the kit as")
        await self.press("ctrl+u")
        await self.type(name)
        await self.press("enter")


@asynccontextmanager
async def open_kit(
    folder: Path,
    *,
    count: Callable[[KitRequest, KitVariant], KitCount] = quick_kit_count,
    look_at_place: Callable[[KitRequest], KitPlace] = look_at_kit_place,
    open_pdfs: Callable[[tuple[Path, ...]], None] | None = None,
    prepare: Callable[[KitRequest], None] | None = None,
    shown_folder: Path | None = None,
    size: tuple[int, int] = (120, 36),
) -> AsyncIterator[OpenKit]:
    """Start the desk in ``folder`` and open Recovery kit.

    ``prepare`` chooses something before. ``shown_folder`` is where the screen says that it is.
    """
    host = Host()
    host.tasks = TaskModels.fresh(SettingsTaskState.from_current(DEFAULT_CONFIG_PATH))
    if prepare is not None:
        prepare(host.tasks.kit)
    with (
        chdir(folder),
        TemporaryDirectory() as cache,
        # Samples are kept there. Without this it is the cache of whoever runs the tests.
        mock.patch.object(design_preview, "user_cache_dir_path", return_value=Path(cache)),
        mock.patch.object(kit_service, "count_kit", count),
        mock.patch.object(kit_service, "look_at_kit_place", look_at_place),
        mock.patch.object(design_preview, "open_documents", side_effect=open_pdfs),
    ):
        async with open_desk(host, size=size) as desk:
            try:
                opened = OpenKit(desk, host)
                screen = Kit(host.tasks)
                if shown_folder is not None:
                    screen.folder = shown_folder
                host.call_later(host.push_screen, screen, opened.answers.append)
                await desk.until(lambda: host.screen is screen, "Recovery kit")
                await opened.wait_to_see("esc home")
                yield opened
            finally:
                if isinstance(count, HeldKitCount):
                    count.end.set()


BUILT_IN = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")


class OpenSettings:
    """Settings on screen, and the file that they are saved in."""

    def __init__(self, desk: Desk, file: Path) -> None:
        self.desk = desk
        self.file = file

    async def press(self, *keys: str) -> None:
        await self.desk.press(*keys)

    async def wait_to_see(self, *words: str) -> None:
        await self.desk.until(lambda: self.desk.sees(*words), " and ".join(map(repr, words)))

    async def wait_until_gone(self, words: str) -> None:
        await self.desk.until(lambda: not self.desk.sees(words), f"{words!r} to go")

    def saved(self, key: str) -> object:
        """What the file has for a setting now."""
        return read_settings_file(self.file).settings.setting_value(key)

    async def wait_until_saved(self, key: str, value: object) -> None:
        await self.desk.until(
            lambda: self.saved(key) == value and not self.app_has.save_pending,
            f"{key} to be saved as {value!r}",
        )

    @property
    def app_has(self) -> SettingsTaskState:
        """The settings that the tasks follow."""
        return self.desk.tasks.settings

    async def light(self, name: str) -> None:
        """Go through the list to a setting, with all the keys at once."""
        # It shows the top of the list. Another row is not lit by it.
        await self.press("home")
        names = self.names
        if name not in names or self.lit is None:
            raise AssertionError(f"{name!r} is not in the list. Screen:\n{self.desk.text}")
        rows = names.index(name) - names.index(self.lit)
        await self.desk.press_at_once(*["down" if rows > 0 else "up"] * abs(rows))
        await self.desk.until(lambda: self.lit == name, f"{name!r} to be lit")

    @property
    def lit(self) -> str | None:
        """The name of the setting under the cursor."""
        lit = self.desk.app.screen.query("ValueRow.-highlight .name")
        return str(lit.first().visual) if lit else None

    @property
    def names(self) -> list[str]:
        """The names of all settings, from the top. A heading is none."""
        return [
            str(name.visual) for name in self.desk.app.screen.query("ValueRow .name").results(Label)
        ]

    @property
    def lit_is_whole_in_view(self) -> bool:
        """Whether no line or column of the lit row is cut off by the edge of its list."""
        row = self.desk.app.screen.query_one("ValueRow.-highlight")
        around = row.parent
        assert isinstance(around, Widget)
        return row.region.area > 0 and around.content_region.contains_region(row.region)

    def row(self, name: str) -> str:
        """The line of a setting, with one space between its words."""
        lines = [line for line in self.desk.text.splitlines() if name in line]
        return " ".join(lines[0].split("▎")[1].split()) if lines else ""

    async def command(self, words: str) -> None:
        """Give a command by typing its name."""
        await self.press("ctrl+p")
        await self.desk.until(lambda: self.desk.sees("Search for commands"), "the commands")
        await self.desk.type(words)
        await self.wait_to_see(words)
        # This one is in the list until the search has ended.
        await self.wait_until_gone("Close Ethernity")
        await self.press("down", "enter")


@asynccontextmanager
async def open_settings(
    folder: Path, *, text: str = BUILT_IN, size: tuple[int, int] = (120, 36)
) -> AsyncIterator[OpenSettings]:
    """Start the desk with a settings file that has this text, and open Settings."""
    file = folder / "config.toml"
    file.write_text(text, encoding="utf-8")
    async with open_desk(DeskApp(settings_file=file), size=size) as desk:
        opened = OpenSettings(desk, file)
        await desk.press("comma")
        await desk.until(lambda: opened.lit is not None, "the settings")
        yield opened


# Made up, so that no change of the pages changes a test or a picture. Every number is another one.
PAGES = {
    "A4": {"sentinel": 31, "archive": 7, "forge": 32, "ledger": 8, "maritime": 9},
    "LETTER": {"sentinel": 41, "archive": 17, "forge": 42, "ledger": 18, "maritime": 19},
    "A5": {"sentinel": 51, "archive": 27, "forge": 52, "ledger": 28, "maritime": 29},
}

PAPER = "What paper do you print on?"
DESIGN = "How should the pages look?"
SHEETS = "How many shards hold the key?"


def made_up_pages(backup: BackupRequest) -> int | None:
    return PAGES[backup.paper_size][backup.design]


class NewComputer:
    """The settings folder of the user of this process, which the test must have moved away."""

    @property
    def settings_file(self) -> Path:
        return user_config_file_path(DEFAULT_CONFIG_FILENAME)

    @property
    def values(self) -> Mapping[str, object]:
        """What the settings file says about the three questions."""

        settings = read_settings_file().settings
        names = ("page_size", "render_style", "backup_shard_count", "backup_shard_threshold")
        return {name: settings.setting_value(name) for name in names}

    @property
    def answered(self) -> frozenset[str] | None:
        """What the file for a finished setup names. None while there is no such file."""

        if not first_run_onboarding_marker_path().exists():
            return None
        return first_run_onboarding_configured_fields()

    @asynccontextmanager
    async def start(
        self,
        size: tuple[int, int] = (120, 36),
        *,
        setup: bool = True,
        count_pages: Callable[[BackupRequest], int | None] = made_up_pages,
        updates: UpdateCheck | None = None,
        watch: Callable[[Message], None] = lambda _message: None,
    ) -> AsyncIterator[Desk]:
        app = DeskApp(clock=quick_clock(), setup=setup, updates=updates)
        with mock.patch.object(setup_screen, "count_example_backup", count_pages):
            async with open_desk(app, size=size, watch=watch) as opened:
                yield opened


async def see(opened: Desk, *words: str) -> None:
    await opened.until(lambda: opened.sees(*words), " and ".join(words))


_FIXTURES = Path(__file__).parents[1] / "fixtures"
_SMALL = _FIXTURES / "v1_0/golden/base64/sharded_embedded/backup"
# A backup of ten pages, with three sheets.
_CHAIN = _FIXTURES / "v1_2/extension_golden/raw/large_raw_two_extension_chain/chain"
BACKUP, SHEET = _CHAIN / "qr_document.pdf", sorted(_CHAIN.glob("shard-*.pdf"))[0]
OTHER_BACKUP = _SMALL / "qr_document.pdf"
# What the stand-in below says came out of the backup.
CAME_OUT = (("legal/will.pdf", 900), ("keys.kdbx", 800), ("notes.txt", 700))
SAVED = GeneratedRecoveryCheckRequest(documents=(BACKUP, *sorted(_CHAIN.glob("shard-*.pdf"))))


def saved_pdfs(*, sheets: int) -> GeneratedRecoveryCheckRequest:
    """A small backup with some of its sheets."""

    found = sorted(_SMALL.glob("shard-*.pdf"))[:sheets]
    return GeneratedRecoveryCheckRequest(documents=(_SMALL / "qr_document.pdf", *found))


def scan_of(scan: Path, *pages: tuple[Path, int]) -> None:
    """Write what a scanner makes of these pages: each a PDF, and a number that counts from 1."""

    writer = PdfWriter()
    for document, number in pages:
        writer.add_page(PdfReader(document).pages[number - 1])
    writer.write(scan)


def _drawn(document: DocumentPages, /, page: int = 1) -> Document:
    """In the design with which the backup above was made."""

    place = None
    if document.kind == "sheet":
        place = ShardPosition(index=document.number or 1, total=3, threshold=2)
    printed = PrintedDocument(document.kind, "backup", sheet=place, codes=document.codes)
    look = page_sketch("forge", "A4", printed, page, document.pages)
    name = "BACKUP" if place is None else f"SHARD {place.index}"
    return Document(kind=document.kind, name=name, page=look, pages=document.pages)


def _pile_of(document: DocumentPages) -> Pile:
    stand_in = pile(document.kind, document.pages or 1, number=document.number)
    return replace(stand_in, document=_drawn(document))


def papers_of(*sheets: int, draw: DrawPage = _drawn) -> CheckPapers:
    """The papers of the backup above. ``sheets`` are the numbers of those that open it."""

    return CheckPapers(
        draw,
        _pile_of,
        DocumentPages(kind="backup", pages=10),
        tuple(DocumentPages(kind="sheet", pages=1, number=number, total=3) for number in sheets),
        needed=2 if sheets else 0,
    )


@contextmanager
def closed(folder: Path) -> Iterator[None]:
    """Nobody can look into the folder, as when the access to a drive is lost."""

    folder.chmod(0)
    try:
        if os.access(folder, os.R_OK):
            pytest.skip("nothing is closed to this user")
        yield
    finally:
        folder.chmod(0o700)


class Check:
    """Stands in for the test of all PDFs. It waits for the test case, then passes or fails.

    It tells each of ``sheets`` before it waits, and the rest of the steps when it passes.
    """

    def __init__(self) -> None:
        self.requests: list[GeneratedRecoveryCheckRequest] = []
        self.error: Exception | None = None
        self.sheets: tuple[int, ...] = (1, 2)
        self.answer = threading.Event()
        self.answer.set()
        self.ended = threading.Event()

    @contextmanager
    def held(self) -> Iterator[None]:
        self.answer.clear()
        try:
            yield
        finally:
            self.answer.set()

    @classmethod
    @contextmanager
    def in_place_of_the_real_one(cls) -> Iterator[Check]:
        stand_in = cls()
        with mock.patch.object(check_dialog, "check_generated_recovery", stand_in):
            yield stand_in

    def __call__(
        self,
        request: GeneratedRecoveryCheckRequest,
        *,
        session: RecoverySession | None = None,
        tell: TellKeyTest = lambda _: None,
    ) -> GeneratedRecoveryCheckResult:
        self.requests.append(request)
        for read in range(1, len(self.sheets) + 1):
            tell(KeyTest(self.sheets[:read]))
        try:
            wait_for_the_test(self.answer, "the check of the PDFs")
            cancellation_point()
            if self.error is not None:
                raise self.error
            tell(KeyTest(self.sheets, key_is_back=bool(self.sheets)))
            tell(KeyTest(self.sheets, key_is_back=bool(self.sheets), backup_is_open=True))
            return GeneratedRecoveryCheckResult(3, 2400, len(self.sheets), files=CAME_OUT)
        finally:
            self.ended.set()


class OpenCheck(OpenDialog):
    """The dialog on screen."""

    def sees(self, *words: str) -> bool:
        """Its sentences can take more than one line of the panel."""
        return self.says(*words)

    @property
    def scan_facts(self) -> ScanFacts:
        """What the picture of a scan is made from."""
        return self.host.screen.query_one(ScanPicture).facts

    @property
    def key_facts(self) -> TestFacts:
        """What the picture of the test of all PDFs is made from."""
        return self.host.screen.query_one(KeyTestPicture).facts

    async def test_the_pdfs(self) -> None:
        await self.wait_to_see("All the new PDFs")
        await self.press("down", "enter")

    async def test_a_page(self, scan: str) -> None:
        """Choose the first of the two tests, and type the name of a scan in the folder."""
        await self.wait_to_see("A printed page or a shard")
        await self.press("up", "enter")
        await self.pick(scan)

    async def pick(self, scan: str) -> None:
        await self.wait_for_picker("Which scan?")
        await self.press("slash")
        await self.type(scan)
        await self.press("enter")
        await self.wait_until_gone("Which scan?")

    async def type_passphrase(self, words: str) -> None:
        await self.press("enter")
        await self.wait_to_see("The passphrase of this backup")
        await self.type(words)
        await self.press("enter")


@asynccontextmanager
async def open_check(
    make_request: Callable[[], GeneratedRecoveryCheckRequest] = lambda: SAVED,
    papers: CheckPapers | None = None,
    *,
    size: tuple[int, int] = (120, 36),
) -> AsyncIterator[OpenCheck]:
    """Open the dialog over an empty Home, for the PDFs that ``make_request`` gives.

    ``papers`` are for its pictures.
    """

    async with open_dialog(lambda: CheckDialog(make_request, papers), size=size) as opened:
        dialog = OpenCheck(opened.desk, opened.host)
        dialog.answers = opened.answers
        yield dialog


__all__ = [
    "BACKUP",
    "BUILT_IN",
    "BackupHost",
    "CAME_OUT",
    "Check",
    "DESIGN",
    "Elsewhere",
    "HeldBackupCount",
    "HeldFolderCheck",
    "HeldKitCount",
    "NewBackup",
    "NewComputer",
    "OTHER_BACKUP",
    "OpenCheck",
    "OpenKit",
    "OpenSettings",
    "PAGES",
    "PAPER",
    "SAVED",
    "SHEET",
    "SHEETS",
    "USUAL_NAME",
    "closed",
    "kit_refused_at_the_end",
    "kit_saved_at_once",
    "made_up_backup_count",
    "made_up_pages",
    "open_check",
    "open_kit",
    "open_new_backup",
    "open_settings",
    "papers_of",
    "quick_kit_count",
    "saved_pdfs",
    "scan_of",
    "see",
]
