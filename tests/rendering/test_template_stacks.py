"""Rows cut into pages by the layout that measures before it places."""

from __future__ import annotations

from dataclasses import dataclass

from ethernity.render.direct_pdf import flow


@dataclass
class _Letters:
    """Rows cut from one text, as many letters to a row as the width of its page holds."""

    text: str
    position: int = 0
    taken: int = 0

    def peek(self, page, width_mm):
        self.taken = int(width_mm)
        letters = self.text[self.position : self.position + self.taken]
        if not letters:
            return None
        sizing = flow.Sizing(height=10)
        return flow.Leaf(letters, sizing, lambda width: flow.Size(0, 0), lambda rect: None)

    def advance(self):
        self.position += self.taken

    def mark(self):
        return self.position

    def rewind(self, mark):
        self.position = mark


def test_rows_are_made_again_for_the_width_of_the_page_they_move_to():
    def room(page):
        return flow.Size(3, 30) if page == 0 else flow.Size(5, 30)

    pages = flow.break_rows(_Letters("abcdefghijklmn"), room, flow.BreakRules("text", min_rows=2))

    assert [[row.key for row in page] for page in pages] == [["abc", "def"], ["ghijk", "lmn"]]
