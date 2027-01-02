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
from tests.support.samples import SECRET, USUAL_WINDOW, Size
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

Take = Callable[["Scene"], Awaitable[list[str]]]


@dataclass(frozen=True)
class Scene:
    """Open at the first size, then check the same screen at each additional size."""

    name: str
    take: Take
    sizes: tuple[Size, ...] = (USUAL_WINDOW,)
    then: tuple[str, ...] = ()

    @property
    def size(self) -> Size:
        return self.sizes[0]

    @property
    def files(self) -> list[str]:
        return [
            f"desk-{name}-{w}x{h}.svg" for name in (self.name, *self.then) for w, h in self.sizes
        ]

    async def capture(self, desk: Desk, *, at_work: Sequence[str] = ()) -> list[str]:
        images = [await photograph(desk, at_work=at_work)]
        for size in self.sizes[1:]:
            await desk.resize(*size)
            images.append(await photograph(desk, at_work=at_work))
        return images


async def check_scene(scene: Scene, *, update: bool) -> None:
    with mock.patch.dict(os.environ, {"COLORTERM": "truecolor", "TERM": "xterm-256color"}):
        os.environ.pop("NO_COLOR", None)
        images = await scene.take(scene)
    for name, svg in zip(scene.files, images, strict=True):
        assert SECRET not in svg, f"{name} shows a passphrase"
        assert_svg_snapshot(svg, SNAPSHOTS / name, update=update)


async def photograph(desk: Desk, *, at_work: Sequence[str] = ()) -> str:
    """Wait until everything is drawn, and take the picture.

    ``at_work`` names the groups of workers that the test itself holds back.
    """

    app = desk.app
    app.animation_level = "none"
    for field in app.screen.query(Input):
        field.cursor_blink = False

    before = now = []
    try:
        async with asyncio.timeout(PATIENCE):
            while True:
                await desk.pilot.pause()
                await desk.until(
                    lambda: all(work.is_finished or work.group in at_work for work in app.workers),
                    "the desk to finish its work",
                )
                # Textual strips compare all segments, including styles. Export only once.
                before, now = now, desk.rows()
                if now == before:
                    return app.export_screenshot(title="ethernity", simplify=True)
    except TimeoutError:
        busy = [w.group for w in app.workers if not w.is_finished]
        at = next(
            (i for i, (a, b) in enumerate(zip(before, now, strict=False)) if a != b),
            min(len(before), len(now)),
        )
        raise AssertionError(
            f"Unstable screenshot after {PATIENCE}s, workers {busy}, first differing row {at + 1}"
        ) from None
