"""Capture the terminal after it settles and compare normalized SVGs."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

from textual.widgets import Input

from tests.support.desk import Desk
from tests.support.samples import SECRET, Size
from tests.support.waiting import PATIENCE


def assert_svg_snapshot(
    actual_svg: str,
    baseline_path: Path,
    *,
    update: bool,
) -> None:
    """Compare an SVG exactly, leaving a viewable received file when it differs."""

    actual_svg = _normalize_svg(actual_svg)
    received_path = baseline_path.with_name(f"{baseline_path.stem}.received.svg")

    if update:
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(actual_svg, encoding="utf-8")
        received_path.unlink(missing_ok=True)
        return

    if not baseline_path.exists():
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        received_path.write_text(actual_svg, encoding="utf-8")
        raise AssertionError(
            f"Missing TUI SVG baseline: {baseline_path}\n"
            f"Review the received render at {received_path}, then run this test with "
            "--update-tui-snapshots."
        )

    expected_svg = _normalize_svg(baseline_path.read_text(encoding="utf-8"))
    if actual_svg == expected_svg:
        received_path.unlink(missing_ok=True)
        return

    received_path.write_text(actual_svg, encoding="utf-8")
    expected_digest = hashlib.sha256(expected_svg.encode()).hexdigest()[:12]
    actual_digest = hashlib.sha256(actual_svg.encode()).hexdigest()[:12]
    mismatch = _first_mismatch(expected_svg, actual_svg)
    raise AssertionError(
        f"TUI SVG changed at {mismatch}.\n"
        f"Expected {expected_digest}; received {actual_digest}.\n"
        f"Compare {received_path} with {baseline_path}. If the render is intentional and has "
        "been reviewed, rerun with --update-tui-snapshots."
    )


def _normalize_svg(svg: str) -> str:
    svg = svg.replace("\r\n", "\n")
    svg = re.sub(r"\bterminal-\d+-([\w-]+)", r"terminal-\1", svg)
    svg = re.sub(r"[ \t]+$", "", svg, flags=re.MULTILINE)
    return svg.rstrip() + "\n"


def _first_mismatch(expected: str, actual: str) -> str:
    for index, (expected_character, actual_character) in enumerate(
        zip(expected, actual, strict=False)
    ):
        if expected_character != actual_character:
            line = expected.count("\n", 0, index) + 1
            line_start = expected.rfind("\n", 0, index) + 1
            return f"line {line}, column {index - line_start + 1}"
    return f"byte {min(len(expected), len(actual)) + 1}"


SNAPSHOTS = Path(__file__).parents[1] / "visual" / "snapshots"

# One picture


@dataclass(frozen=True)
class Picture:
    """A state of the desk at one size. ``take`` opens it, uses it and gives it as SVG."""

    name: str
    size: Size
    take: Callable[[Size], Awaitable[str]]

    @property
    def file(self) -> str:
        return f"{self}.svg"

    def __str__(self) -> str:
        width, height = self.size
        return f"desk-{self.name}-{width}x{height}"


async def check_picture(picture: Picture, *, update: bool) -> None:
    """Compare a picture with the one that somebody looked at and accepted."""

    with mock.patch.dict(os.environ, {"COLORTERM": "truecolor", "TERM": "xterm-256color"}):
        os.environ.pop("NO_COLOR", None)
        svg = await picture.take(picture.size)
    assert SECRET not in svg, "The picture shows a passphrase"
    assert_svg_snapshot(svg, SNAPSHOTS / picture.file, update=update)


async def photograph(desk: Desk, *, at_work: Sequence[str] = ()) -> str:
    """Wait until everything is drawn, and take the picture.

    ``at_work`` names the groups of workers that the test itself holds back.
    """

    app = desk.app
    app.animation_level = "none"
    for field in app.screen.query(Input):
        field.cursor_blink = False

    before = ""
    now = ""
    try:
        async with asyncio.timeout(PATIENCE):
            while True:
                await desk.pilot.pause()
                await desk.until(
                    lambda: all(work.is_finished or work.group in at_work for work in app.workers),
                    "the desk to finish its work",
                )
                before, now = now, app.export_screenshot(title="ethernity", simplify=True)
                if now == before:
                    return now
    except TimeoutError:
        busy = [w.group for w in app.workers if not w.is_finished]
        at = next(
            (i for i, (a, b) in enumerate(zip(before, now, strict=False)) if a != b),
            min(len(before), len(now)),
        )
        raise AssertionError(
            f"Unstable screenshot after {PATIENCE}s, workers {busy}, first SVG difference at {at}"
        ) from None


# New backup, with real files in a home folder that has no other name than "~"
