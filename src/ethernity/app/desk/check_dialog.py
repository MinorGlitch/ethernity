"""Test what a task saved: one page after it was printed, or all the PDFs together."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Literal

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.widgets import Footer, Label, ListItem, ListView

from ethernity.app.desk.attempt import Attempt
from ethernity.app.desk.controls import PageProgress
from ethernity.app.desk.dialogs import DeskDialog, ErrorDetail, PassphraseDialog
from ethernity.app.desk.picker import Picker
from ethernity.core.execution_control import ExecutionControl, OperationCancelled
from ethernity.tasks.endings import StoryText
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.page_test import PAGE_NOT_TESTED, check_page
from ethernity.tasks.recovery_check import (
    GeneratedRecoveryCheckRequest,
    GeneratedRecoveryCheckResult,
    GeneratedRecoveryPassphraseRefused,
    GeneratedRecoveryPassphraseRequired,
    check_generated_recovery,
    explain_failed_check,
)
from ethernity.tasks.shown_text import shown_text

CheckState = Literal["asking", "testing", "stopping", "locked", "passed", "failed"]
Test = Literal["page", "pdfs"]

_SIGNS: dict[CheckState, str] = {"passed": "✓", "failed": "×"}
_CHOOSE = Binding.Group("choose", compact=True)


@dataclass(frozen=True, slots=True)
class CheckNews:
    """Where the test is, in words. ``pages`` are those of a scan, ``error`` what an error says."""

    state: CheckState
    title: str
    detail: str
    pages: tuple[StoryText, ...] = ()
    error: str | None = None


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
    "There are no recovery sheets among the PDFs. The passphrase is in the recovery guide.",
)
_REFUSED = CheckNews(
    "locked",
    "This passphrase doesn't open the backup",
    "Type it once more. It is in the recovery guide.",
)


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

    ``make_request`` is called in the thread of a test, because it can read files.

    A typed passphrase is kept for the next test as long as the dialog is open, but only when a
    test failed for another reason. One that doesn't open the backup is forgotten at once.
    """

    CSS_PATH = "check_dialog.tcss"
    AUTO_FOCUS = "TestList"
    BINDINGS = [
        Binding("enter", "type_passphrase", "type the passphrase", key_display="enter"),
        Binding("e", "show_error", "show the error"),
        Binding("escape", "stop", "stop", key_display="esc"),
        Binding("escape", "go_back", "back", key_display="esc"),
        Binding("escape", "close", "close", key_display="esc"),
    ]

    news: reactive[CheckNews] = reactive(_ASKING, bindings=True)

    def __init__(self, make_request: Callable[[], GeneratedRecoveryCheckRequest]) -> None:
        super().__init__()
        self._make_request = make_request
        self._control = ExecutionControl()
        self._typed: str | None = None
        self._scan: Path | None = None
        self._passed = False

    @property
    def just_typed(self) -> str:
        return "" if self._typed is None else "a passphrase"

    def compose(self) -> ComposeResult:
        with Vertical(classes="box"):
            yield CheckWords().data_bind(CheckDialog.news)
            yield PageLines().data_bind(CheckDialog.news)
            yield PageProgress()
            yield TestList(
                TestItem(
                    "page",
                    "A printed page or a sheet",
                    "Scan it, then pick the scan",
                ),
                TestItem("pdfs", "All the new PDFs", "See that they open the backup"),
            )
            yield Footer(show_command_palette=False)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        state = self.news.state
        allowed = {
            "type_passphrase": state == "locked",
            "show_error": self.news.error is not None,
            "stop": state == "testing",
            "go_back": state == "locked",
            "close": self._can_choose(),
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
        self.news = _ASKING

    def action_stop(self) -> None:
        self._control.request_cancel()
        self.news = _STOPPING

    def action_close(self) -> None:
        self.dismiss(self._passed)

    # The tests

    def _test_pdfs(self) -> None:
        self._start(_TESTING, partial(self._news_of_pdfs, self._typed))

    def _test_page(self, answer: tuple[Path, ...] | None) -> None:
        if answer:
            (self._scan,) = answer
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
            result = check_generated_recovery(request)
        if result is not None:
            return _passed(result)
        if isinstance(attempt.error, GeneratedRecoveryPassphraseRequired):
            return _LOCKED
        if typed is not None and isinstance(attempt.error, GeneratedRecoveryPassphraseRefused):
            return _REFUSED
        failed = explain_failed_check(attempt.error, request, typed=typed)
        return CheckNews("failed", "The test failed", failed.words, error=failed.detail)

    def _news_of_page(self, scan: Path) -> CheckNews:
        request, answer = None, PAGE_NOT_TESTED
        attempt = Attempt()
        with attempt:
            request = self._make_request()
            answer = check_page(scan, request)
        state: CheckState = "passed" if answer.passed else "failed"
        error = explain_failed_check(attempt.error, request).detail
        return CheckNews(state, answer.title, answer.detail, answer.pages, error)


def _passed(result: GeneratedRecoveryCheckResult) -> CheckNews:
    key = "the passphrase"
    if result.recovery_sheet_count:
        key = format_count(result.recovery_sheet_count, "recovery sheet")
    files = format_count(result.file_count, "file")
    return CheckNews("passed", "The PDFs open the backup", f"{files} came out, with {key}.")


__all__ = ["CheckDialog"]
