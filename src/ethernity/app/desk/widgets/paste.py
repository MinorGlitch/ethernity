"""The dialog for the text of a recovery guide, typed or pasted."""

from __future__ import annotations

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.reactive import reactive
from textual.widgets import Label, TextArea

from ethernity.app.desk.widgets.dialogs import DeskDialog, RefusalLine
from ethernity.app.desk.widgets.key_row import KeyRow


class GuideText(TextArea):
    """The text. Enter makes a new line, as it is one of many lines."""

    BINDINGS = [
        Binding("ctrl+s", "screen.take_text", "open it", key_display="ctrl+s"),
        Binding("ctrl+z", "undo", "undo", key_display="ctrl+z"),
    ]


class PasteDialog(DeskDialog[str]):
    """Ask for the text of the guide, and close with it, or with None.

    ``text`` is what was typed before. The text is nowhere but in the field and in the answer.
    """

    AUTO_FOCUS = "GuideText"
    CSS_PATH = "../styles/paste.tcss"
    BINDINGS = [Binding("escape", "dismiss(None)", "close", key_display="esc")]

    refusal: reactive[str] = reactive("")

    def __init__(self, text: str = "") -> None:
        super().__init__()
        self._before = text
        self._field = GuideText(text, tab_behavior="focus")

    @property
    def just_typed(self) -> str:
        return "" if self._field.text in ("", self._before) else "the text of a guide"

    def compose(self) -> ComposeResult:
        with Vertical(classes="box"):
            yield Label("Type or paste the text of the recovery guide", classes="ask")
            yield Label(
                "All of it, with the lines that start with ===. Spaces make no difference.",
                classes="reason",
            )
            yield self._field
            yield RefusalLine().data_bind(words=PasteDialog.refusal)
            yield KeyRow()

    def on_mount(self) -> None:
        self._field.move_cursor(self._field.document.end)

    @on(TextArea.Changed)
    def forget_refusal(self, event: TextArea.Changed) -> None:
        event.stop()
        self.refusal = ""

    def action_take_text(self) -> None:
        if self._field.text.strip():
            self.dismiss(self._field.text)
        else:
            self.refusal = "There is no text yet."


__all__ = ["PasteDialog"]
