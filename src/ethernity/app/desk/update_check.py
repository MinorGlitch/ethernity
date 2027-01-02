"""Look once a day whether a newer version of Ethernity is out, when the user wants that.

GitHub is asked for the latest release and for nothing else. Of its answer only the version and
the few lines under "Highlights" are used. Addresses and commands are made here, from the version.
"""

from __future__ import annotations

import http.client
import json
import re
import ssl
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Literal, Self

from ethernity.app.desk.shown_text import shown_text
from ethernity.config._toml_support import write_text_atomic
from ethernity.core.app_paths import user_state_dir_path
from ethernity.version import get_ethernity_version

NO_UPDATE_CHECK_ENV = "ETHERNITY_NO_UPDATE_CHECK"
MAX_HIGHLIGHTS = 6
# What fits on one line of the panel.
HIGHLIGHT_NAME_LENGTH = 15
HIGHLIGHT_WORDS_LENGTH = 47

_REPOSITORY = "MinorGlitch/ethernity"
RELEASES_PAGE = f"https://github.com/{_REPOSITORY}/releases"
_LATEST = f"https://api.github.com/repos/{_REPOSITORY}/releases/latest"
_SECONDS = 10
_MOST_BYTES = 4 * 1024 * 1024
# The packaged app brings its own OpenSSL, which may not know where this computer keeps these.
_CERTIFICATES = (
    "/etc/ssl/cert.pem",
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/ca-bundle.pem",
)
_NUMBER = r"(0|[1-9][0-9]{0,4})"
_RELEASED = re.compile(rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}")
_BEFORE_RELEASE = re.compile(r"[-_.]?(a|b|c|rc|alpha|beta|pre|preview|dev)[-_.]?[0-9]*", re.I)
_HIGHLIGHT = re.compile(r"[-*] \*\*(?P<name>[^*]+)\*\*:? *(?P<words>\S.*)")


@dataclass(frozen=True, slots=True)
class Highlight:
    """One main point of a version."""

    name: str
    words: str

    @property
    def fits(self) -> bool:
        return len(self.name) <= HIGHLIGHT_NAME_LENGTH and len(self.words) <= HIGHLIGHT_WORDS_LENGTH


@dataclass(frozen=True, slots=True)
class Release:
    """A version that is out. ``version`` is like "1.3.0"."""

    version: str
    highlights: tuple[Highlight, ...] = ()

    @property
    def page(self) -> str:
        return f"{RELEASES_PAGE}/tag/v{self.version}"

    def is_newer_than(self, installed: str) -> bool:
        """Whether this is newer. Never, when ``installed`` is no version of Ethernity."""

        own = _RELEASED.match(installed)
        new = _RELEASED.fullmatch(self.version)
        if own is None or new is None:
            return False
        numbers, own_numbers = (tuple(map(int, found.groups())) for found in (new, own))
        if numbers == own_numbers:
            return _BEFORE_RELEASE.match(installed, own.end()) is not None
        return numbers > own_numbers


def read_release(answer: bytes) -> Release | None:
    """The release in an answer of GitHub, or None when there is none in it."""

    try:
        fields = json.loads(answer)
    except (ValueError, RecursionError):
        return None
    if not isinstance(fields, dict) or fields.get("draft") or fields.get("prerelease"):
        return None
    tag, notes = fields.get("tag_name"), fields.get("body")
    if not isinstance(tag, str) or not tag.startswith("v") or not _RELEASED.fullmatch(tag[1:]):
        return None
    return Release(tag[1:], read_highlights(notes if isinstance(notes, str) else ""))


def read_highlights(notes: str) -> tuple[Highlight, ...]:
    """The lines like "- **Name**: words" under "## Highlights". The rest is left out."""

    found: list[Highlight] = []
    for line in _highlights_section(notes).splitlines():
        if point := _HIGHLIGHT.fullmatch(line.strip()):
            name = shown_text(point["name"].strip().removesuffix(":"))
            found.append(Highlight(name, shown_text(point["words"])))
    return tuple(point for point in found if point.fits)[:MAX_HIGHLIGHTS]


def _highlights_section(notes: str) -> str:
    """The part of the notes with the main points, with its heading. Empty when it is missing."""

    section: list[str] = []
    for line in notes.splitlines():
        if line.startswith(("# ", "## ")):
            if section:
                break
            if line.strip() == "## Highlights":
                section.append(line.strip())
        elif section:
            section.append(line.rstrip())
    return "\n".join(section).strip()


def ask_github() -> bytes:
    """Ask for the latest release. Raises OSError, HTTPException or ValueError."""

    request = urllib.request.Request(
        _LATEST, headers={"Accept": "application/vnd.github+json", "User-Agent": "ethernity"}
    )
    with urllib.request.urlopen(request, timeout=_SECONDS, context=_tls()) as answer:
        return answer.read(_MOST_BYTES)


def _tls() -> ssl.SSLContext:
    context = ssl.create_default_context()
    if not context.get_ca_certs():
        known = next((path for path in _CERTIFICATES if Path(path).is_file()), None)
        if known is not None:
            context.load_verify_locations(known)
    return context


@dataclass(frozen=True, slots=True)
class _Notes:
    """What is remembered from one start to the next. The days are like "2026-12-25"."""

    answered: bool = False
    looked_on: str = ""
    shown_on: str = ""
    skipped: str = ""
    latest: Release | None = None

    @classmethod
    def read(cls, path: Path) -> Self:
        """A file that is missing or broken counts as empty."""

        try:
            fields = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return cls()
        if not isinstance(fields, dict):
            return cls()

        def text(name: str) -> str:
            value = fields.get(name)
            return value if isinstance(value, str) else ""

        latest = None
        if _RELEASED.fullmatch(text("latest")):
            latest = Release(text("latest"), read_highlights(text("highlights")))
        return cls(
            fields.get("answered") is True,
            text("looked_on"),
            text("shown_on"),
            text("skipped"),
            latest,
        )

    def write(self, path: Path) -> None:
        points = self.latest.highlights if self.latest else ()
        lines = [f"- **{point.name}**: {point.words}" for point in points]
        fields = {
            "answered": self.answered,
            "looked_on": self.looked_on,
            "shown_on": self.shown_on,
            "skipped": self.skipped,
            "latest": self.latest.version if self.latest else "",
            "highlights": "\n".join(["## Highlights", *lines]) if lines else "",
        }
        try:
            write_text_atomic(path, json.dumps(fields, indent=2) + "\n")
        except OSError:
            # Then this is asked or shown once more, which harms nothing.
            return


class UpdateCheck:
    """Decides what to show about new versions, and remembers what the user said.

    ``next_step`` can wait for the network, so the app calls it from a thread. It looks at most
    once a day, and shows the same new version at most once a day.
    """

    def __init__(
        self,
        file: Path | None = None,
        *,
        installed: str | None = None,
        ask: Callable[[], bytes] = ask_github,
        today: Callable[[], date] = date.today,
    ) -> None:
        self.installed = get_ethernity_version() if installed is None else installed
        self._file = user_state_dir_path() / "updates.json" if file is None else file
        self._ask = ask
        self._today = today
        # Without a network this start looks only once a day too.
        self._tried_on = ""

    def next_step(self, *, wanted: bool) -> Literal["question"] | Release | None:
        """What to show now: the question whether to look, a newer release, or nothing.

        ``wanted`` is what the settings say.
        """

        if _RELEASED.match(self.installed) is None:
            return None
        notes = _Notes.read(self._file)
        if not wanted:
            return None if notes.answered else "question"
        today = self._today().isoformat()
        if today not in (notes.looked_on, self._tried_on):
            self._tried_on = today
            notes = self._look(today)
        latest = notes.latest
        if latest is None or not latest.is_newer_than(self.installed):
            return None
        if latest.version == notes.skipped or notes.shown_on == today:
            return None
        return latest

    def _look(self, today: str) -> _Notes:
        try:
            latest = read_release(self._ask())
        except urllib.error.HTTPError as refusal:
            # GitHub was there and did not want to answer. It is asked again tomorrow.
            refusal.close()
            latest = None
        except (OSError, http.client.HTTPException, ValueError):
            return _Notes.read(self._file)
        # The user may have answered something while GitHub was asked.
        notes = _Notes.read(self._file)
        notes = replace(notes, looked_on=today, latest=latest or notes.latest)
        notes.write(self._file)
        return notes

    def note_answered(self) -> None:
        """The user has said whether to look. The question does not come again."""

        notes = _Notes.read(self._file)
        if not notes.answered:
            replace(notes, answered=True).write(self._file)

    def note_shown(self) -> None:
        notes = _Notes.read(self._file)
        replace(notes, shown_on=self._today().isoformat()).write(self._file)

    def skip(self, release: Release) -> None:
        """Say nothing more about this version, only about a later one."""

        replace(_Notes.read(self._file), skipped=release.version).write(self._file)


__all__ = [
    "HIGHLIGHT_NAME_LENGTH",
    "HIGHLIGHT_WORDS_LENGTH",
    "MAX_HIGHLIGHTS",
    "NO_UPDATE_CHECK_ENV",
    "RELEASES_PAGE",
    "Highlight",
    "Release",
    "UpdateCheck",
    "ask_github",
    "read_highlights",
    "read_release",
]
