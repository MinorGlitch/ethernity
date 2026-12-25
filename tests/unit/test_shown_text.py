"""Names and messages of others can't steer the terminal, and stay readable in any language."""

from __future__ import annotations

import pytest

from ethernity.tasks.shown_text import shown_lines, shown_text

CODES = [
    "\0",
    "\t",
    "\r",
    "\x07",
    "\x1b",
    "\x7f",
    "\x85",
    "\x9b",
    "\u2028",
    "\u2029",
    *"\u202a\u202b\u202c\u202d\u202e",
    *"\u2066\u2067\u2068\u2069",
    "\udcff",
]


@pytest.mark.parametrize("code", CODES, ids=ascii)
def test_a_code_that_a_terminal_would_follow_is_replaced(code: str) -> None:
    assert shown_text(f"photo{code}gpj.exe") == "photo\ufffdgpj.exe"
    assert shown_lines(f"photo{code}gpj.exe") == "photo\ufffdgpj.exe"


def test_a_whole_command_to_the_terminal_loses_its_start_and_end() -> None:
    assert shown_text("tax\x1b]0;hi\x1b\\es") == "tax\ufffd]0;hi\ufffd\\es"


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("", id="nothing"),
        pytest.param("[red]tax[/red] [2026].pdf", id="square brackets"),
        pytest.param("Screenshot at 5.33.00\u202fPM.png", id="space before PM on a Mac"),
        pytest.param("Facture\u00a0n\u00b0 12.pdf", id="no-break space"),
        pytest.param("\u8cc7\u6599\u3000\u4e00.pdf", id="wide space"),
        pytest.param("family \U0001f468\u200d\U0001f469\u200d\U0001f467.jpg", id="joined emoji"),
        pytest.param("\u0646\u0627\u0645\u0647\u200c\u0647\u0627.txt", id="Persian non-joiner"),
        pytest.param("co\u00adoperative.txt", id="soft hyphen"),
        pytest.param("e\u0301te\u0301.txt", id="separate accents"),
        pytest.param("icon \ue000.txt", id="private character"),
    ],
)
def test_ordinary_text_in_any_language_stays_as_it_is(name: str) -> None:
    assert shown_text(name) == name
    assert shown_lines(name) == name


def test_only_the_text_with_lines_keeps_its_line_breaks() -> None:
    assert shown_text("two\nlines") == "two\ufffdlines"
    assert shown_lines("two\nlines\r\n") == "two\nlines\ufffd\n"
