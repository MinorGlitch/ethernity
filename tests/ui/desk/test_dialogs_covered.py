"""What changes on a screen that a dialog covers can be seen beside the dialog."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.reactive import reactive

from ethernity.app.desk.dialogs import DeskScreen, ErrorDetail
from ethernity.app.desk.parts import Words
from tests.support.desk import desk
from tests.support.desk_backup import on_the_desk


class Covered(DeskScreen[None]):
    words: reactive[str] = reactive("the old words")

    def compose(self) -> ComposeResult:
        yield Words().data_bind(words=Covered.words)


@on_the_desk
async def test_a_change_behind_a_dialog_is_drawn_when_the_dialog_was_at_work_meanwhile() -> None:
    async with desk() as opened:
        covered = Covered()
        await opened.show(covered)
        await opened.show(ErrorDetail("an error"))
        await opened.until(lambda: opened.sees("the old words", "esc close"), "both")
        # A dialog that writes some of its lines anew holds all drawing back in this way.
        with opened.app.batch_update():
            covered.words = "words that came later"
            await opened.settle()
        await opened.until(lambda: opened.sees("words that came later", "esc close"), "the change")
