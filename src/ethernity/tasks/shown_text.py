"""Text that came from somewhere else, such as a file name, made safe to show in a terminal."""

from __future__ import annotations

import unicodedata

# Control codes, line breaks, and halves of characters, which can't be sent to a terminal.
_CODES = frozenset({"Cc", "Zl", "Zp", "Cs"})
# These turn the direction of the letters after them, so "exe" can look like the start of a name.
_TURNS = frozenset({"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"})


def shown_text(text: str) -> str:
    """The text as one line, with a replacement character for each code a terminal would follow.

    Everything else stays as it is, also the special spaces and joiners that many names have.
    """

    return "".join("\N{REPLACEMENT CHARACTER}" if _is_code(char) else char for char in text)


def shown_lines(text: str) -> str:
    """The same for a text of several lines, which keeps its line breaks."""

    return "\n".join(map(shown_text, text.split("\n")))


def _is_code(char: str) -> bool:
    return unicodedata.category(char) in _CODES or unicodedata.bidirectional(char) in _TURNS


__all__ = ["shown_lines", "shown_text"]
