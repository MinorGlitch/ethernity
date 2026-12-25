from __future__ import annotations

from pathlib import Path

from rich.cells import cell_len
from textual.content import Content
from textual.widgets import Static

from ethernity.tasks.file_summary import display_path

__all__ = ["PathLabel", "update_static_text"]


def update_static_text(static: Static, content: str) -> None:
    """Update a Static widget only when its rendered text changed."""

    if str(static.content) != content:
        static.update(content)


class PathLabel(Static):
    """Keep the filename visible as the field changes width; expose the full path on hover."""

    def __init__(
        self,
        content: str = "",
        *,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(content, id=id, classes=classes, markup=False)
        self._path = ""

    def set_path(self, path: str, summary: str) -> None:
        self._path = path
        self.tooltip = Content.from_text(path, markup=False) if path else None
        update_static_text(self, summary)

    def render(self) -> Content:
        text = str(self.content)
        width = self.content_size.width
        if 0 < width < cell_len(text):
            path = self._path or text
            text = display_path(path, max_chars=width)
            filename = Path(path).name
            filename_width = cell_len(filename)
            filename_hidden = not text.endswith(filename) or cell_len(text) > width
            if filename and filename_width <= width and filename_hidden:
                text = f".../{filename}" if filename_width + 4 <= width else filename
        return Content.from_text(text, markup=False)
