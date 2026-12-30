"""Names and messages of others can't steer the terminal, and stay readable in any language."""

from __future__ import annotations

from ethernity.app.desk.shown_text import shown_lines, shown_text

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

ORDINARY = {
    "nothing": "",
    "square brackets": "[red]tax[/red] [2026].pdf",
    "space before PM on a Mac": "Screenshot at 5.33.00\u202fPM.png",
    "no-break space": "Facture\u00a0n\u00b0 12.pdf",
    "wide space": "\u8cc7\u6599\u3000\u4e00.pdf",
    "joined emoji": "family \U0001f468\u200d\U0001f469\u200d\U0001f467.jpg",
    "Persian non-joiner": "\u0646\u0627\u0645\u0647\u200c\u0647\u0627.txt",
    "soft hyphen": "co\u00adoperative.txt",
    "separate accents": "e\u0301te\u0301.txt",
    "private character": "icon \ue000.txt",
}


def both(text: str) -> tuple[str, str]:
    return shown_text(text), shown_lines(text)


def test_a_code_that_a_terminal_would_follow_is_replaced() -> None:
    shown = {code: both(f"photo{code}gpj.exe") for code in CODES}

    assert shown == dict.fromkeys(CODES, ("photo\ufffdgpj.exe", "photo\ufffdgpj.exe"))


def test_a_whole_command_to_the_terminal_loses_its_start_and_end() -> None:
    assert shown_text("tax\x1b]0;hi\x1b\\es") == "tax\ufffd]0;hi\ufffd\\es"


def test_ordinary_text_in_any_language_stays_as_it_is() -> None:
    shown = {kind: both(name) for kind, name in ORDINARY.items()}

    assert shown == {kind: (name, name) for kind, name in ORDINARY.items()}


def test_only_the_text_with_lines_keeps_its_line_breaks() -> None:
    assert shown_text("two\nlines") == "two\ufffdlines"
    assert shown_lines("two\nlines\r\n") == "two\nlines\ufffd\n"
