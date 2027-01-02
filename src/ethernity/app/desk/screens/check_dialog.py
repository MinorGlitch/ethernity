"""Test what a task saved: one page after it was printed, or all the PDFs together."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from time import monotonic
from typing import Literal

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import Label, ListItem, ListView

from ethernity.app.desk.execution.attempt import Attempt
from ethernity.app.desk.execution.endings import StoryText
from ethernity.app.desk.execution.progress import KeyTest
from ethernity.app.desk.execution.recovery_check import (
    GeneratedRecoveryCheckRequest,
    GeneratedRecoveryCheckResult,
    GeneratedRecoveryPassphraseRefused,
    GeneratedRecoveryPassphraseRequired,
    check_generated_recovery,
    explain_failed_check,
)
from ethernity.app.desk.pictures.press import KeyTestPicture, TestFacts
from ethernity.app.desk.pictures.scan import ScanFacts, ScanPicture, ShownPaper
from ethernity.app.desk.pictures.wall import Pile
from ethernity.app.desk.printing.drawing import DrawPage
from ethernity.app.desk.printing.page_plan import DocumentPages
from ethernity.app.desk.printing.page_sketch import PageSketch
from ethernity.app.desk.printing.page_test import PAGE_NOT_TESTED, TestedPaper, check_page
from ethernity.app.desk.shown_text import shown_text
from ethernity.app.desk.widgets.controls import Overflow
from ethernity.app.desk.widgets.dialogs import DeskDialog, ErrorDetail, PassphraseDialog
from ethernity.app.desk.widgets.key_row import KeyRow
from ethernity.app.desk.widgets.picker import Picker
from ethernity.core.execution_control import ExecutionControl, OperationCancelled
from ethernity.jobs.shared.file_summary import format_count

CheckState = Literal["asking", "testing", "stopping", "locked", "passed", "failed"]
Test = Literal["page", "pdfs"]

_SIGNS: dict[CheckState, str] = {"passed": "✓", "failed": "×"}
_CHOOSE = Binding.Group("choose", compact=True)


@dataclass(frozen=True, slots=True)
class CheckNews:
    """Where the test is, in words. ``pages`` are those of a scan, ``error`` what an error says.

    ``not_tested`` is True when the test could not do its work, so that it says nothing.
    """

    state: CheckState
    title: str
    detail: str
    pages: tuple[StoryText, ...] = ()
    error: str | None = None
    papers: tuple[ShownPaper, ...] = ()
    files: tuple[tuple[str, int], ...] = ()
    not_tested: bool = False


@dataclass(frozen=True, slots=True)
class CheckPapers:
    """The papers of a test, for its pictures.

    ``draw`` tells how a page looks, and ``pile_of`` makes a pile of a whole PDF. Both read files,
    so what uses them here is called in a thread. ``needed`` of the ``sheets`` open the backup.
    Without sheets the passphrase does.
    """

    draw: DrawPage
    pile_of: Callable[[DocumentPages], Pile]
    backup: DocumentPages
    sheets: tuple[DocumentPages, ...] = ()
    needed: int = 0

    def for_the_key(self) -> TestFacts:
        """What the picture of the test of all PDFs is made with."""

        return TestFacts(
            backup=self.pile_of(self.backup),
            sheets=tuple(map(self.pile_of, self.sheets)),
            numbers=self.numbers,
        )

    @property
    def numbers(self) -> tuple[int, ...]:
        return tuple(sheet.number or 1 for sheet in self.sheets)

    def shown(self, paper: TestedPaper) -> ShownPaper:
        """What a paper of a scan looks like. One of another backup can look like anything."""

        if paper.fault == "another":
            return ShownPaper(paper, None)
        document, page = replace(self.backup, codes=paper.codes_in_all), paper.number or 1
        if paper.kind != "backup":
            document = DocumentPages(
                kind=paper.kind, pages=1, number=paper.number or 1, total=paper.total
            )
            page = 1
        try:
            shown = ShownPaper(paper, self.draw(document, page=page).page)
            if paper.kind != "backup" or page != paper.total:
                return shown
            # The last page can have fewer codes than there is room for.
            full = self.draw(replace(document, codes=None), page=page).page
            return replace(shown, full=full)
        except (OSError, ValueError):
            # The design can't be read. What the scan holds is known all the same.
            return ShownPaper(paper, None)


_ASKING = CheckNews(
    "asking", "What do you want to test?", "Nothing is changed, and nothing is kept."
)
_TESTING = CheckNews(
    "testing",
    "Testing the PDFs",
    "They are read and the backup is opened with them. What comes out is deleted again.",
)
_STOPPING = CheckNews("stopping", "Stopping", "The step that is running has to end first.")
_LOCKED = CheckNews(
    "locked",
    "The test needs the passphrase",
    "There are no shards among the PDFs. The passphrase is in the recovery guide.",
)
_REFUSED = CheckNews(
    "locked",
    "This passphrase doesn't open the backup",
    "Type it once more. It is in the recovery guide.",
)


_IS_OVER: frozenset[CheckState] = frozenset(("stopping", "passed", "failed"))


class CheckWords(Vertical):
    news: reactive[CheckNews] = reactive(_ASKING, recompose=True)

    def compose(self) -> ComposeResult:
        sign = _SIGNS.get(self.news.state)
        title = self.news.title if sign is None else f"{sign} {self.news.title}"
        yield Label(title, classes="ask", markup=False)
        yield Label(self.news.detail, classes="reason", markup=False)


class PageLines(Vertical):
    """What was found on each page of a scan."""

    news: reactive[CheckNews] = reactive(_ASKING, recompose=True)

    def compose(self) -> ComposeResult:
        for page in self.news.pages:
            good = page.state == "done"
            with Horizontal(classes="-good" if good else "-bad"):
                yield Label("✓" if good else "×", classes="sign")
                with Vertical():
                    yield Label(page.text, classes="name", markup=False)
                    yield Label(page.detail, classes="about", markup=False)

    def watch_news(self, news: CheckNews) -> None:
        self.set_class(bool(news.pages), "-some")


class TestItem(ListItem):
    def __init__(self, test: Test, name: str, about: str) -> None:
        super().__init__()
        self.test: Test = test
        self._words = name, about

    def compose(self) -> ComposeResult:
        name, about = self._words
        yield Label(name, classes="name")
        yield Label(about, classes="about")


class TestList(ListView, inherit_bindings=False):
    BINDINGS = [
        Binding("up", "cursor_up", "up", group=_CHOOSE),
        Binding("down", "cursor_down", "down", group=_CHOOSE),
        Binding("enter", "select_cursor", "test", key_display="enter"),
    ]


class CheckDialog(DeskDialog[bool]):
    """Ask what to test, test it, and say how that went. Then another test can follow.

    One test runs at a time, and the dialog stays until it has ended. It closes with True when the
    last test passed.

    ``make_request`` is called in the thread of a test, because it can read files. ``papers`` are
    for the pictures. Without them every paper is plain. ``clock`` tells the seconds for what moves
    in the pictures.

    A typed passphrase is kept for the next test as long as the dialog is open, but only when a
    test failed for another reason. One that doesn't open the backup is forgotten at once.
    """

    CSS_PATH = "../styles/check_dialog.tcss"
    AUTO_FOCUS = "TestList"
    VERTICAL_BREAKPOINTS = [(0, "-low"), (36, "-high")]
    BINDINGS = [
        Binding("enter", "type_passphrase", "type the passphrase", key_display="enter"),
        Binding("e", "show_error", "show the error"),
        Binding("pagedown", "read_on(1)", "read on", key_display="pgdn"),
        Binding("pageup", "read_on(-1)", "read back", key_display="pgup"),
        Binding("escape", "stop", "stop", key_display="esc"),
        Binding("escape", "go_back", "back", key_display="esc"),
        Binding("escape", "close", "close", key_display="esc"),
    ]

    news: reactive[CheckNews] = reactive(_ASKING, bindings=True)
    # Which of the two tests is shown, and how far the one of all PDFs is.
    test: reactive[Test] = reactive[Test]("page")
    steps: reactive[KeyTest] = reactive(KeyTest())
    # What was drawn for the pictures: a page of the backup, and the papers that open it.
    example: reactive[PageSketch | None] = reactive[PageSketch | None](None)
    key_papers: reactive[TestFacts] = reactive(TestFacts())
    scan_facts: reactive[ScanFacts] = reactive(ScanFacts())
    key_facts: reactive[TestFacts] = reactive(TestFacts())

    class Further(Message):
        """The test of all PDFs is further. It comes from the thread of the test."""

        def __init__(self, test: KeyTest) -> None:
            super().__init__()
            self.test = test

    def __init__(
        self,
        make_request: Callable[[], GeneratedRecoveryCheckRequest],
        papers: CheckPapers | None = None,
        *,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        super().__init__()
        self._make_request = make_request
        self._papers = papers
        self._clock = clock
        self._words = Overflow(classes="words")
        self._control = ExecutionControl()
        self._typed: str | None = None
        self._scan: Path | None = None
        self._passed = False

    @property
    def just_typed(self) -> str:
        return "" if self._typed is None else "a passphrase"

    def compose(self) -> ComposeResult:
        with Horizontal(classes="panels"):
            with Vertical(classes="left"):
                yield ScanPicture(self._clock).data_bind(facts=CheckDialog.scan_facts)
                yield KeyTestPicture(self._clock).data_bind(facts=CheckDialog.key_facts)
            with Vertical(classes="panel"):
                with self._words:
                    yield CheckWords().data_bind(CheckDialog.news)
                    yield PageLines().data_bind(CheckDialog.news)
                yield TestList(
                    TestItem(
                        "page",
                        "A printed page or a shard",
                        "Scan it, then pick the scan",
                    ),
                    TestItem("pdfs", "All the new PDFs", "See that they open the backup"),
                )
        yield KeyRow()

    # The pictures

    def on_mount(self) -> None:
        if self._papers is not None:
            self.draw_papers(self._papers)

    @work(group="papers", description="Read how the papers look")
    async def draw_papers(self, papers: CheckPapers) -> None:
        try:
            drawn = await asyncio.to_thread(papers.for_the_key)
        except (OSError, ValueError):
            # The design can't be read. The test does not need it, so the papers stay plain.
            return
        self.key_papers = drawn
        if drawn.backup is not None:
            self.example = drawn.backup.document.page

    @on(ListView.Highlighted)
    def look_at(self, event: ListView.Highlighted) -> None:
        # What a test has shown stays until the next one starts.
        if self.news.state == "asking" and isinstance(event.item, TestItem):
            self.test = event.item.test

    @on(Further)
    def show_step(self, message: Further) -> None:
        self.steps = message.test

    def compute_scan_facts(self) -> ScanFacts:
        news = self.news
        if self.test != "page":
            return ScanFacts(example=self.example)
        found_none = news.state == "failed" and not news.papers
        return ScanFacts(
            example=self.example,
            reading=news.state == "testing",
            papers=news.papers,
            over=news.state in _IS_OVER,
            problem=news.title if found_none else "",
        )

    def compute_key_facts(self) -> TestFacts:
        news, steps, papers = self.news, self.steps, self._papers
        if papers is None:
            return replace(self.key_papers, resting=True)
        facts = replace(self.key_papers, parts=steps.parts_of(papers.numbers, papers.needed))
        if self.test != "pdfs":
            return replace(facts, resting=True)
        # The picture is red only when the PDFs are what failed.
        failed = (news.state == "failed" and not news.not_tested) or news is _REFUSED
        return replace(
            facts,
            key_is_back=steps.key_is_back,
            # The names of the files come with the end of the test.
            backup_is_open=steps.backup_is_open and news.state == "passed",
            failed=failed,
            files=news.files,
            resting=news.state != "testing" and not failed,
        )

    def watch_test(self, test: Test) -> None:
        self.set_class(test == "pdfs", "-pdfs")

    def action_read_on(self, step: int) -> None:
        if step < 0:
            self._words.scroll_page_up()
        else:
            self._words.scroll_page_down()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        state = self.news.state
        allowed = {
            "type_passphrase": state == "locked",
            "show_error": self.news.error is not None,
            "stop": state == "testing",
            "go_back": state == "locked",
            "close": self._can_choose(),
            "read_on": self._words.above if parameters == (-1,) else self._words.below,
        }
        return allowed.get(action, True) and super().check_action(action, parameters)

    def _can_choose(self) -> bool:
        return self.news.state in ("asking", "passed", "failed")

    def watch_news(self, before: CheckNews, news: CheckNews) -> None:
        self.remove_class(f"-{before.state}")
        self.add_class(f"-{news.state}")
        # Disabled, it doesn't get the focus back when a dialog over this one closes.
        self.query_one(TestList).disabled = not self._can_choose()
        if self._can_choose():
            self.set_focus(self.query_one(TestList))

    @on(ListView.Selected)
    def choose(self, event: ListView.Selected) -> None:
        # A second key can arrive when the first one has started a test.
        if not self._can_choose() or not self.is_active or not isinstance(event.item, TestItem):
            return
        if event.item.test == "pdfs":
            self._test_pdfs()
        else:
            picker = Picker("Which scan?", takes="files", chosen=self._scan)
            self.app.push_screen(picker, self._test_page)

    def action_show_error(self) -> None:
        if self.news.error is not None:
            self.app.push_screen(ErrorDetail(self.news.error))

    def action_type_passphrase(self) -> None:
        self.app.push_screen(
            PassphraseDialog(
                "The passphrase of this backup", "It is in the recovery guide.", twice=False
            ),
            self._go_on_with,
        )

    def _go_on_with(self, passphrase: str | None) -> None:
        if passphrase is not None:
            self._typed = passphrase
            self._test_pdfs()

    def action_go_back(self) -> None:
        self.steps = KeyTest()
        self.news = _ASKING

    def action_stop(self) -> None:
        self._control.request_cancel()
        self.news = _STOPPING

    def action_close(self) -> None:
        self.dismiss(self._passed)

    # The tests

    def _test_pdfs(self) -> None:
        self.test, self.steps = "pdfs", KeyTest()
        self._start(_TESTING, partial(self._news_of_pdfs, self._typed))

    def _test_page(self, answer: tuple[Path, ...] | None) -> None:
        if answer:
            (self._scan,) = answer
            self.test = "page"
            words = f"The codes in {shown_text(self._scan.name)} are compared with the new PDFs."
            news = CheckNews("testing", "Testing the page", words)
            self._start(news, partial(self._news_of_page, self._scan))

    def _start(self, news: CheckNews, test: Callable[[], CheckNews]) -> None:
        # At once, so that a second key finds the test running.
        self.news = news
        self._passed = False
        self._control = ExecutionControl()
        self._run_test(self._control, test)

    @work(group="check", description="Test what was saved")
    async def _run_test(self, control: ExecutionControl, test: Callable[[], CheckNews]) -> None:
        try:
            # When the app closes, this waits until the thread has cleaned up.
            news = await control.run_in_thread(test)
        except OperationCancelled:
            self.dismiss(False)
            return
        if news.state == "passed" or news is _REFUSED:
            self._typed = None
        self._passed = news.state == "passed"
        self.news = news

    # In the thread of a test. One that was stopped is noticed by the control.

    def _news_of_pdfs(self, typed: str | None) -> CheckNews:
        request = result = None
        attempt = Attempt()
        with attempt:
            request = self._make_request()
            if typed is not None:
                request = replace(request, passphrase=typed)
            result = check_generated_recovery(request, tell=self._tell)
        if result is not None:
            return _passed(result)
        if isinstance(attempt.error, GeneratedRecoveryPassphraseRequired):
            return _LOCKED
        if typed is not None and isinstance(attempt.error, GeneratedRecoveryPassphraseRefused):
            return _REFUSED
        failed = explain_failed_check(attempt.error, request, typed=typed)
        return CheckNews(
            "failed",
            "The test failed",
            failed.words,
            error=failed.detail,
            not_tested=failed.not_tested,
        )

    def _tell(self, test: KeyTest) -> None:
        self.post_message(self.Further(test))

    def _news_of_page(self, scan: Path) -> CheckNews:
        request, answer = None, PAGE_NOT_TESTED
        attempt = Attempt()
        with attempt:
            request = self._make_request()
            answer = check_page(scan, request)
        papers = tuple(map(self._shown, answer.papers))
        state: CheckState = "passed" if answer.passed else "failed"
        error = explain_failed_check(attempt.error, request).detail
        return CheckNews(state, answer.title, answer.detail, answer.pages, error, papers)

    def _shown(self, paper: TestedPaper) -> ShownPaper:
        return ShownPaper(paper, None) if self._papers is None else self._papers.shown(paper)


def _passed(result: GeneratedRecoveryCheckResult) -> CheckNews:
    key = "the passphrase"
    if result.recovery_sheet_count:
        key = format_count(result.recovery_sheet_count, "shard")
    files = format_count(result.file_count, "file")
    return CheckNews(
        "passed",
        "The PDFs open the backup",
        f"{files} came out, with {key}.",
        files=result.files,
    )


__all__ = ["CheckDialog", "CheckPapers"]
