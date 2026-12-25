"""When the app looks for a new version, what it believes of the answer, and what it remembers."""

from __future__ import annotations

import http.client
import json
import urllib.error
from collections.abc import Callable
from datetime import date
from email.message import Message
from pathlib import Path

import pytest

from ethernity.tasks import update_check
from ethernity.tasks.update_check import (
    MAX_HIGHLIGHTS,
    Highlight,
    Release,
    UpdateCheck,
    ask_github,
    read_highlights,
    read_release,
)

NOTES = Path(__file__).parents[2] / "docs" / "releases"
TODAY, TOMORROW = date(2026, 12, 25), date(2026, 12, 26)


def answer(tag: object = "v1.3.0", body: object = "", **more: object) -> bytes:
    return json.dumps({"tag_name": tag, "body": body, **more}).encode()


RELEASED = answer()


class GitHub:
    """Stands in for the network. It counts how often it was asked."""

    def __init__(self, reply: bytes | Exception = RELEASED) -> None:
        self.reply = reply
        self.asked = 0

    def __call__(self) -> bytes:
        self.asked += 1
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture
def check(tmp_path: Path) -> Callable[..., UpdateCheck]:
    """Start the app anew, on the same computer."""

    def start(github: GitHub, today: date = TODAY, installed: str = "1.2.0") -> UpdateCheck:
        file = tmp_path / "state" / "updates.json"
        return UpdateCheck(file, installed=installed, ask=github, today=lambda: today)

    return start


@pytest.mark.parametrize(
    "installed,newer",
    [
        ("1.2.0", True),
        ("1.2.9", True),
        ("0.9.10", True),
        ("1.3.0rc1", True),
        ("1.3.0.dev4", True),
        ("1.3.0", False),
        ("1.3.0.post1", False),
        ("1.3.0+local", False),
        ("1.10.0", False),
        ("2.0.0a1", False),
        ("", False),
        ("unknown", False),
    ],
)
def test_only_a_later_version_is_newer(installed: str, newer: bool) -> None:
    assert Release("1.3.0").is_newer_than(installed) is newer


@pytest.mark.parametrize(
    "reply",
    [
        b"",
        b"<html>",
        b"[]",
        b"\xff",
        answer(None),
        answer("1.3.0"),
        answer("v1.3"),
        answer("v1.3.0rc1"),
        answer("v1.3.0; rm -rf ~"),
        answer("v1.3.0\n"),
        answer(prerelease=True),
        answer(draft=True),
    ],
)
def test_an_answer_that_is_no_stable_release_is_none(reply: bytes) -> None:
    assert read_release(reply) is None


def test_the_page_is_made_from_the_version_and_not_taken_from_the_answer() -> None:
    release = read_release(answer(html_url="https://example.org/", body=None))
    assert release == Release("1.3.0")
    assert release.page == "https://github.com/MinorGlitch/ethernity/releases/tag/v1.3.0"


def test_only_the_highlights_are_read_from_the_notes() -> None:
    notes = (
        "- **Before**: not one\r\n\r\n## Highlights\r\n\r\n- **Add files**: Without \x1b[31mink\r\n"
        "* **Colon inside:** also fine\r\nplain words\r\n- **Long**: "
        + "x" * 48
        + "\r\n\r\n## What's Changed\r\n- **After**: not one\r\n"
    )
    assert read_highlights(notes) == (
        Highlight("Add files", "Without \N{REPLACEMENT CHARACTER}[31mink"),
        Highlight("Colon inside", "also fine"),
    )


def test_there_are_never_more_highlights_than_fit() -> None:
    lines = "\n".join(f"- **Point {number}**: words" for number in range(20))
    assert len(read_highlights(f"## Highlights\n{lines}")) == MAX_HIGHLIGHTS


@pytest.mark.parametrize("notes", sorted(NOTES.glob("*.md")), ids=lambda path: path.stem)
def test_the_highlights_of_our_own_notes_all_fit_the_panel(notes: Path) -> None:
    text = notes.read_text(encoding="utf-8")
    written = text.partition("## Highlights\n")[2].partition("\n## ")[0].count("\n- ")
    assert 1 <= written == len(read_highlights(text))


def test_it_asks_first_and_never_looks_without_a_yes(check) -> None:
    github = GitHub()
    assert check(github).next_step(wanted=False) == "question"
    check(github).note_answered()
    assert check(github).next_step(wanted=False) is None
    assert github.asked == 0


def test_it_looks_once_a_day_and_shows_a_version_once_a_day(check) -> None:
    github = GitHub(answer(body="## Highlights\n- **Rebuild**: One fresh backup"))
    first = check(github)
    release = first.next_step(wanted=True)
    assert release == Release("1.3.0", (Highlight("Rebuild", "One fresh backup"),))
    # Found, but the app closed before it was shown.
    assert check(github).next_step(wanted=True) == release
    first.note_shown()
    assert check(github).next_step(wanted=True) is None
    assert github.asked == 1

    assert check(github, TOMORROW).next_step(wanted=True) == release
    assert github.asked == 2


def test_a_skipped_version_stays_away_until_the_next_one(check) -> None:
    github = GitHub()
    check(github).skip(Release("1.3.0"))
    assert check(github).next_step(wanted=True) is None
    github.reply = answer("v1.3.1")
    assert check(github, TOMORROW).next_step(wanted=True) == Release("1.3.1")


def test_after_the_update_there_is_nothing_to_show(check) -> None:
    github = GitHub()
    assert check(github).next_step(wanted=True) is not None
    assert check(github, installed="1.3.0").next_step(wanted=True) is None


@pytest.mark.parametrize(
    "error", [OSError("offline"), http.client.IncompleteRead(b""), ValueError("odd answer")]
)
def test_without_a_network_only_the_next_start_looks_again(check, error: Exception) -> None:
    github = GitHub(error)
    offline = check(github)
    assert offline.next_step(wanted=True) is None
    assert offline.next_step(wanted=True) is None
    assert github.asked == 1
    github.reply = answer()
    assert check(github).next_step(wanted=True) == Release("1.3.0")


@pytest.mark.parametrize(
    "reply",
    [b"{}", urllib.error.HTTPError("https://api.github.com", 403, "limit", Message(), None)],
)
def test_when_github_has_no_answer_the_day_is_over(check, reply: bytes | Exception) -> None:
    github = GitHub(reply)
    assert check(github).next_step(wanted=True) is None
    assert check(github).next_step(wanted=True) is None
    assert github.asked == 1


def test_a_copy_without_a_version_never_asks_or_looks(check) -> None:
    github = GitHub()
    for wanted in (True, False):
        assert check(github, installed="").next_step(wanted=wanted) is None
    assert github.asked == 0


@pytest.mark.parametrize("content", ["", "[1]", "{", '{"answered": "yes", "latest": 3}'])
def test_a_broken_file_counts_as_nothing_known(tmp_path: Path, content: str) -> None:
    file = tmp_path / "updates.json"
    file.write_text(content)
    check = UpdateCheck(file, installed="1.2.0", ask=GitHub(), today=lambda: TODAY)
    assert check.next_step(wanted=False) == "question"
    assert check.next_step(wanted=True) == Release("1.3.0")


def test_it_goes_on_when_nothing_can_be_remembered(tmp_path: Path) -> None:
    in_the_way = tmp_path / "state"
    in_the_way.write_text("a file, not a folder")
    check = UpdateCheck(in_the_way / "updates.json", installed="1.2.0", ask=GitHub())
    check.note_answered()
    assert check.next_step(wanted=True) == Release("1.3.0")


def test_what_goes_to_github_says_nothing_about_the_user(monkeypatch) -> None:
    sent = []

    def refuse(request, **options):
        sent.append((request, options))
        raise urllib.error.URLError("no network in tests")

    monkeypatch.setattr(update_check.urllib.request, "urlopen", refuse)
    with pytest.raises(OSError):
        ask_github()
    ((request, options),) = sent
    assert request.full_url == (
        "https://api.github.com/repos/MinorGlitch/ethernity/releases/latest"
    )
    assert request.get_method() == "GET"
    assert dict(request.header_items()) == {
        "Accept": "application/vnd.github+json",
        "User-agent": "ethernity",
    }
    assert options["context"].check_hostname
    assert options["timeout"] <= 10


def test_the_packaged_app_finds_the_certificates_of_the_system(monkeypatch, tmp_path) -> None:
    known = tmp_path / "ca.crt"
    known.write_text("certificates")
    loaded = []

    class Bare:
        def get_ca_certs(self) -> list[object]:
            return []

        def load_verify_locations(self, path: str) -> None:
            loaded.append(path)

    monkeypatch.setattr(update_check.ssl, "create_default_context", Bare)
    monkeypatch.setattr(
        update_check, "_CERTIFICATES", (str(tmp_path / "missing"), str(known), "/etc/later")
    )
    update_check._tls()
    assert loaded == [str(known)]
