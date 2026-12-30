"""In place of a task while the pages of the backup have a problem, and a wrong passphrase."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.widgets import Label

from ethernity.app.desk.opening.backup_snapshot import OpenProblem, Way
from ethernity.app.desk.widgets.dialogs import PassphraseDialog
from ethernity.app.desk.widgets.parts import Words
from ethernity.app.desk.widgets.ways import WayList


class ProblemPanel(Vertical):
    """Why the backup can't be opened, and what helps."""

    problem: reactive[OpenProblem | None] = reactive(None)
    ways: reactive[tuple[Way, ...]] = reactive(())

    def __init__(self) -> None:
        super().__init__(id="problem")
        self._what = Words(classes="what")
        self._why = Words(classes="why")

    def compose(self) -> ComposeResult:
        with Vertical(classes="slab"):
            with Horizontal(classes="slab-head"):
                yield Label("Pages", classes="slab-title")
            with Vertical(classes="middle"):
                yield self._what
                yield self._why
                yield WayList().data_bind(ProblemPanel.ways)

    def watch_problem(self, problem: OpenProblem | None) -> None:
        self._what.words = problem.words if problem is not None else ""
        self._why.words = problem.detail if problem is not None else ""


class WrongPassphrase(PassphraseDialog):
    """The passphrase did not open the backup. It is still in the field, to look for a typo."""

    def __init__(self, problem: OpenProblem, typed: str) -> None:
        super().__init__(problem.words, problem.detail, twice=False)
        self.add_class("-wrong")
        self._typed = typed
        # Before the field is on screen, as ``Input(value=...)`` does it. Later it would take the
        # place of what the user types while the dialog opens. The field would mark all of it when
        # it gets the focus, and the first key would then delete it.
        self._first.value = typed
        self._first.select_on_focus = False

    @property
    def just_typed(self) -> str:
        """Nothing new, as long as it is what the backup already has."""

        return "" if self._first.value == self._typed else super().just_typed


__all__ = ["ProblemPanel", "WrongPassphrase"]
