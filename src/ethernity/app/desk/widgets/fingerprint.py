"""The dialog that compares a fingerprint the user kept with the newest version that is loaded."""

from __future__ import annotations

from collections.abc import Sequence

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.content import Content
from textual.reactive import reactive
from textual.widgets import Input, Label, Static

from ethernity.app.desk.fingerprint_words import (
    FingerprintGroup,
    FingerprintMatch,
    KnownVersion,
    compare_fingerprint,
)
from ethernity.app.desk.shown_text import shown_text
from ethernity.app.desk.widgets.dialogs import NO_CODES, DeskDialog, PassphraseInput
from ethernity.app.desk.widgets.key_row import KeyRow
from ethernity.app.desk.widgets.parts import Words

_IN_A_LINE = 8


class FingerprintInput(Input):
    """The field. Its messages do not say what was typed, like those of a passphrase."""

    Changed = PassphraseInput.Changed
    Submitted = PassphraseInput.Submitted
    Blurred = PassphraseInput.Blurred

    BINDINGS = [Binding("enter", "submit", "compare", key_display="enter")]


class TypedGroups(Static):
    """What was typed, in groups of four as on paper, each in the colour of its answer."""

    COMPONENT_CLASSES = {"typed-groups--match", "typed-groups--differs", "typed-groups--open"}

    groups: reactive[tuple[FingerprintGroup, ...]] = reactive(())

    def render(self) -> Content:
        words: list[Content] = []
        for place, group in enumerate(self.groups):
            if place:
                words.append(Content("  " if place % _IN_A_LINE else "\n"))
            words.append(Content.styled(shown_text(group.text), f".typed-groups--{group.state}"))
        return Content("").join(words)


class FingerprintDialog(DeskDialog[FingerprintMatch]):
    """Compare while the user types.

    It closes with a match, or with a whole fingerprint that is of no loaded version: then a newer
    one may exist. Or with None. The fingerprint of the backup is never shown, so that nobody
    copies it here instead of the one on paper.
    """

    AUTO_FOCUS = "FingerprintInput"
    CSS_PATH = "../styles/fingerprint.tcss"
    BINDINGS = [Binding("escape", "dismiss(None)", "close", key_display="esc")]

    groups: reactive[tuple[FingerprintGroup, ...]] = reactive(())
    outcome: reactive[str] = reactive("Not checked yet.")
    advice: reactive[str] = reactive("")

    def __init__(self, name: str, versions: Sequence[KnownVersion]) -> None:
        super().__init__()
        self.version_name = name
        self._versions = versions
        self._typed = FingerprintInput(placeholder="Type or paste it", restrict=NO_CODES)

    @property
    def just_typed(self) -> str:
        return "a fingerprint" if self._typed.value else ""

    def compose(self) -> ComposeResult:
        with Vertical(classes="box"):
            yield Label(
                f"Is {shown_text(self.version_name)} the last one you printed?",
                classes="ask",
                markup=False,
            )
            yield Label(
                "You were asked to save a fingerprint when it was made. Compare it here.",
                classes="reason",
            )
            yield Label("Your fingerprint", classes="reason")
            yield self._typed
            yield TypedGroups().data_bind(FingerprintDialog.groups)
            yield Words(classes="outcome").data_bind(words=FingerprintDialog.outcome)
            yield Words(classes="advice").data_bind(words=FingerprintDialog.advice)
            yield KeyRow()

    def _compare(self) -> FingerprintMatch:
        return compare_fingerprint(self._typed.value, self._versions)

    @on(Input.Changed)
    def show_match(self, event: Input.Changed) -> None:
        event.stop()
        match = self._compare()
        self.groups = match.groups
        self.outcome = match.words
        wrong = match.verdict in ("different", "older_version", "not_a_fingerprint")
        newer = " Enter lets you load it." if match.may_be_newer else ""
        self.advice = f"{match.detail}{newer}"
        self.set_class(wrong, "-wrong")
        self.set_class(match.verdict == "match", "-match")

    @on(Input.Blurred)
    def keep_to_itself(self, event: Input.Blurred) -> None:
        event.stop()

    @on(Input.Submitted)
    def go_on(self, event: Input.Submitted) -> None:
        event.stop()
        match = self._compare()
        if match.verdict == "match" or match.may_be_newer:
            self.dismiss(match)


__all__ = ["FingerprintDialog"]
