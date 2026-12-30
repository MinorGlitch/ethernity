"""Two looks at the same files at once, in two threads, as the desk starts them."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from ethernity.app.desk.opening.file_looks import FileLook, RunningLooks
from ethernity.core.execution_control import ExecutionControl
from ethernity.jobs.shared.recovery.scanned_files import ScannedFiles
from tests.support.waiting import wait_for_the_test

Codes = list[list[bytes]]


class Scans:
    """What was scanned, and what has to happen before a scan ends."""

    def __init__(self) -> None:
        self.files: list[str] = []
        self.before_the_end: dict[int, Callable[[], object]] = {}

    def of(self, path: Path) -> list[bytes]:
        number = len(self.files)
        self.files.append(path.name)
        self.before_the_end.get(number, lambda: None)()
        return [path.name.encode()]

    @property
    def counts(self) -> Counter[str]:
        return Counter(self.files)


@pytest.fixture
def pages(tmp_path: Path) -> tuple[Path, ...]:
    found = tuple(tmp_path / f"page-{number:02}.png" for number in range(20))
    for path in found:
        path.write_bytes(b"page")
    return found


@pytest.fixture
def scans() -> Scans:
    return Scans()


@pytest.fixture
def looks() -> RunningLooks:
    return RunningLooks(ScannedFiles())


@pytest.fixture
def threads() -> Iterator[ThreadPoolExecutor]:
    with ThreadPoolExecutor(max_workers=2) as pool:
        yield pool


def _look_at(looks: RunningLooks, look: FileLook, pages: Sequence[Path], scans: Scans) -> Codes:
    try:
        return [look.payloads_of(path, lambda path=path: scans.of(path)) for path in pages]
    finally:
        looks.end(look)


def _codes(pages: Sequence[Path]) -> Codes:
    return [[path.name.encode()] for path in pages]


def test_two_looks_at_the_same_pages_scan_only_the_one_twice_where_they_meet(
    pages: tuple[Path, ...], looks: RunningLooks, scans: Scans, threads: ThreadPoolExecutor
) -> None:
    is_scanning, is_met = Event(), Event()
    older, newer = looks.begin(), looks.begin()
    # Both scan the first page at the same time, and then go on beside each other.
    scans.before_the_end = {
        0: lambda: (is_scanning.set(), wait_for_the_test(is_met, "the older look")),
        1: is_met.set,
    }
    first = threads.submit(_look_at, looks, older, pages, scans)
    wait_for_the_test(is_scanning, "the older look")
    second = threads.submit(_look_at, looks, newer, pages, scans)

    assert first.result(20) == second.result(20) == _codes(pages)
    assert scans.counts == Counter({path.name: 1 for path in pages}) + Counter({pages[0].name: 1})


def test_the_newer_look_never_waits_for_the_older_one(
    pages: tuple[Path, ...], looks: RunningLooks, scans: Scans, threads: ThreadPoolExecutor
) -> None:
    is_held, go_on = Event(), Event()
    older, newer = looks.begin(), looks.begin()
    scans.before_the_end = {
        0: lambda: (is_held.set(), wait_for_the_test(go_on, "the newer look")),
    }
    first = threads.submit(_look_at, looks, older, pages, scans)
    try:
        wait_for_the_test(is_held, "the older look")
        found = threads.submit(_look_at, looks, newer, pages, scans).result(20)
    finally:
        go_on.set()

    assert found == first.result(20) == _codes(pages)
    assert scans.counts == Counter({path.name: 1 for path in pages}) + Counter({pages[0].name: 1})


def test_looks_at_other_pages_do_not_wait_for_each_other(
    pages: tuple[Path, ...], looks: RunningLooks, scans: Scans, threads: ThreadPoolExecutor
) -> None:
    is_held, go_on = Event(), Event()
    older, newer = looks.begin(), looks.begin()
    scans.before_the_end = {
        0: lambda: (is_held.set(), wait_for_the_test(go_on, "the older look")),
    }
    second = threads.submit(_look_at, looks, newer, pages[10:], scans)
    try:
        wait_for_the_test(is_held, "the newer look")
        found = threads.submit(_look_at, looks, older, pages[:10], scans).result(20)
    finally:
        go_on.set()

    assert found == _codes(pages[:10])
    assert second.result(20) == _codes(pages[10:])
    assert set(scans.counts.values()) == {1}


def test_a_look_that_waits_can_be_stopped(
    pages: tuple[Path, ...], looks: RunningLooks, scans: Scans
) -> None:
    older, newer = looks.begin(), looks.begin()
    newer.payloads_of(pages[0], lambda: scans.of(pages[0]))
    has_begun = Event()

    def look() -> Codes:
        older.payloads_of(pages[1], lambda: scans.of(pages[1]))
        # The newer one is right behind it now, and stays there.
        newer.payloads_of(pages[1], lambda: scans.of(pages[1]))
        has_begun.set()
        return _look_at(looks, older, pages[2:], scans)

    async def stop() -> None:
        running = asyncio.create_task(ExecutionControl().run_in_thread(look))
        await asyncio.to_thread(wait_for_the_test, has_begun, "the older look")
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(running, 20)

    asyncio.run(stop())

    assert scans.files == [pages[0].name, pages[1].name]
    assert set(looks.files()) == {pages[0], pages[1]}, "Only the newer look still goes on"
