"""In place of a task while the backup is locked, or while its pages have a problem."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.widgets import Label

from ethernity.app.desk.dialogs import PassphraseDialog
from ethernity.app.desk.parts import Words
from ethernity.app.desk.ways import Way, WayList
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.open_backup import OpenBackupSnapshot, OpenProblem
from ethernity.tasks.recovery_inputs import CheckedSheet, SheetCount
from ethernity.tasks.shown_text import shown_text

# How many places for sheets there is room for. With more, the last one says how many.
_PLACES = 3


class SheetRow(Horizontal):
    """The sheets that are loaded, the wrong ones too, and a place for those still needed."""

    snapshot: reactive[OpenBackupSnapshot | None] = reactive(None, recompose=True)

    def compose(self) -> ComposeResult:
        if (snapshot := self.snapshot) is None:
            return
        count = snapshot.sheet_count("passphrase")
        # A wrong sheet is what the user has to see, so it is never among those left out.
        sheets = sorted(snapshot.sheets, key=lambda sheet: sheet.fits)
        missing = count is None or not count.complete
        room = _PLACES - missing
        shown = sheets if len(sheets) <= room else sheets[: room - 1]
        for sheet in reversed(shown):
            yield from self.sheet(sheet)
        if len(shown) < len(sheets):
            yield Label(f"and {len(sheets) - len(shown)} more", classes="more")
        if missing:
            with Vertical(classes="place"):
                yield Label(_missing_words(count), classes="slot")

    def sheet(self, sheet: CheckedSheet) -> ComposeResult:
        with Vertical(classes="place" if sheet.fits else "place -wrong"):
            number = f"SHARD {sheet.number}/{sheet.total}" if sheet.number is not None else "?"
            yield Label(number, classes="paper")
            with Horizontal(classes="caption"):
                yield Label("■" if sheet.fits else "×", classes="dot")
                yield Label(shown_text(sheet.words), classes="sheet-words", markup=False)
                yield Label("✓" if sheet.fits else "", classes="tick")
            yield Label("" if sheet.fits else "Not used", classes="unused")


class UnlockPanel(Vertical):
    """What is needed to unlock the backup, and what there is of it."""

    snapshot: reactive[OpenBackupSnapshot | None] = reactive(None)
    ways: reactive[tuple[Way, ...]] = reactive(())

    needed: reactive[str] = reactive("")

    def compose(self) -> ComposeResult:
        with Vertical(classes="slab"):
            with Horizontal(classes="slab-head"):
                yield Label("Unlock", classes="slab-title")
                with Horizontal(classes="fact"):
                    yield Words().data_bind(words=UnlockPanel.needed)
            with Vertical(classes="middle"):
                yield SheetRow().data_bind(UnlockPanel.snapshot)
                yield WayList().data_bind(UnlockPanel.ways)

    def watch_snapshot(self, snapshot: OpenBackupSnapshot | None) -> None:
        count = snapshot.sheet_count("passphrase") if snapshot is not None else None
        self.needed = (
            "recovery sheets or the passphrase"
            if count is None
            else f"{format_count(count.needed, 'sheet')} needed"
        )


class ProblemPanel(Vertical):
    """Why the backup can't be opened, and what helps."""

    problem: reactive[OpenProblem | None] = reactive(None)
    ways: reactive[tuple[Way, ...]] = reactive(())

    what: reactive[str] = reactive("")
    why: reactive[str] = reactive("")

    def compose(self) -> ComposeResult:
        with Vertical(classes="slab"):
            with Horizontal(classes="slab-head"):
                yield Label("Pages", classes="slab-title")
            with Vertical(classes="middle"):
                yield Words(classes="what").data_bind(words=ProblemPanel.what)
                yield Words(classes="why").data_bind(words=ProblemPanel.why)
                yield WayList().data_bind(ProblemPanel.ways)

    def watch_problem(self, problem: OpenProblem | None) -> None:
        self.what = problem.words if problem is not None else ""
        self.why = problem.detail if problem is not None else ""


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


def _missing_words(count: SheetCount | None) -> str:
    if count is None:
        return "any sheet"
    *first, last = map(str, count.others)
    joined = "and" if count.missing == len(count.others) else "or"
    return f"sheet {', '.join(first)} {joined} {last}" if first else f"sheet {last}"


__all__ = ["ProblemPanel", "SheetRow", "UnlockPanel", "WrongPassphrase"]
