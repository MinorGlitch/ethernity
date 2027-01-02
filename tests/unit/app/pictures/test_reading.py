"""When space is scarce the desk still needs to say what is missing or wrong."""

import re
from dataclasses import replace
from pathlib import Path

import pytest
from textual.color import Color

from ethernity.app.desk.look import contrast
from ethernity.app.desk.opening.papers import TO_OPEN, Paper, PapersFacts
from ethernity.app.desk.pictures.papers import Papers, sketch_papers
from ethernity.app.desk.pictures.scan import ScanFacts, ScanPicture, ShownPaper
from ethernity.app.desk.printing.page_sketch import PrintedDocument, page_sketch
from ethernity.app.desk.printing.page_test import TestedPaper as Scanned
from tests.support.cells import LONG, HeldClock, stand

pytestmark = pytest.mark.slow


async def test_an_incomplete_scan_cannot_inherit_success_or_keep_it_after_a_stop() -> None:
    clock = HeldClock()
    scan = ScanPicture(clock)
    page = page_sketch("archive", "A4", PrintedDocument("backup"), 2, 3)
    count = len(page.codes)
    full = Scanned("backup", 2, 3, count, frozenset(range(count)))
    incomplete = replace(full, read=full.read - {3})
    async with stand(scan) as opened:
        opened.desk.app.animation_level = "full"
        scan.facts = ScanFacts(papers=(ShownPaper(full, page),), over=True)
        clock.now += LONG
        await opened.wait_to_see("✓ Page 2 of 3")

        scan.facts = ScanFacts(reading=True)
        await opened.desk.settle()
        assert scan.is_moving()
        assert "✓ Page" not in opened.desk.text
        scan.facts = ScanFacts(papers=(ShownPaper(incomplete, page),), over=True)
        clock.now += LONG
        await opened.wait_to_see(f"× Page 2 of 3, {count - 1} of {count} codes")
        assert "✓ Page" not in opened.desk.text and not scan.is_moving()

        scan.facts = ScanFacts(reading=True)
        scan.facts = ScanFacts(over=True)
        await opened.desk.settle()
        assert not scan.is_moving() and "Page 2" not in opened.desk.text


async def test_a_scan_with_more_codes_than_the_sketch_has_no_reliable_positions() -> None:
    page = page_sketch("archive", "A4", PrintedDocument("backup"))
    count = len(page.codes) + 1
    shown = ShownPaper(Scanned("backup", 1, 1, count, frozenset(range(1, count))), page)
    assert shown.printed_codes is None
    scan = ScanPicture()
    async with stand(scan) as opened:
        opened.desk.app.animation_level = "none"
        scan.facts = ScanFacts(papers=(shown,), over=True)
        await opened.wait_to_see("× Page 1 of 1")
        assert not scan.is_moving()
        scan.facts = ScanFacts(over=True, problem="No codes found")
        await opened.wait_to_see("× No codes found")
        assert "Page 1" not in opened.desk.text


async def test_overflow_prioritises_bad_pages_and_counts_failures_that_do_not_fit() -> None:
    scan = ScanPicture()
    scan.styles.width, scan.styles.height = 61, 29
    async with stand(scan) as opened:
        opened.desk.app.animation_level = "none"
        good = frozenset({0})
        batch = tuple(
            ShownPaper(Scanned("backup", n, 240, 1, good if n < 240 else frozenset()), None)
            for n in range(1, 241)
        )
        scan.facts = ScanFacts(papers=batch, over=True)
        await opened.wait_to_see("240", "more pages")
        match = re.search(r"(\d+) more pages", opened.desk.text)
        assert match
        hidden = int(match[1])
        assert 1 < hidden < len(batch)
        assert "not good yet" not in opened.desk.text

        # The one good page is the first hidden one.
        failed = tuple(ShownPaper(Scanned("backup", n, 240), None) for n in range(2, 241))
        scan.facts = ScanFacts(papers=(batch[0], *failed), over=True)
        await opened.wait_to_see(f"{hidden} more pages, {hidden - 1} not good yet")


async def test_grouped_shards_have_a_shared_warning_and_still_ask_for_a_replacement() -> None:
    pages = tuple(Paper(None, "page", tone="good", number=n) for n in range(1, 9))
    shards = tuple(
        Paper(
            Path(f"shard-{n}.png"),
            "shard",
            tone="wrong",
            number=n,
            words=(f"Shard {n}",),
            fault=("Another backup" if n == 1 else "No shard", "Not used"),
        )
        for n in range(1, 9)
    )
    papers = Papers()
    papers.styles.width, papers.styles.height = 69, 16
    async with stand(papers) as opened:
        opened.desk.app.animation_level = "none"
        papers.facts = PapersFacts(
            (*pages, *shards), gathered=True, pages=8, places=("shard 2 or 3",)
        )
        await opened.wait_to_see("× Shard", "Not used", "2 or 3")
        grouped = re.search(r"× (\d+) more", opened.desk.text)
        assert grouped and int(grouped[1]) + opened.desk.text.count("× Shard") == len(shards)
        assert "✓ Shard" not in opened.desk.text


async def test_the_opening_hint_gives_way_to_real_warnings_without_using_colour() -> None:
    papers = Papers()
    papers.sketches = sketch_papers("sentinel", "A4")
    async with stand(papers) as opened:
        papers.facts = TO_OPEN
        await opened.wait_to_see("Every page", "Shards", "or", "Passphrase")
        papers.facts = PapersFacts(
            (
                Paper(None, "page", tone="good", number=1, words=("9 codes",)),
                Paper(None, "gap", number=2, words=("page 2",)),
                Paper(None, "page", tone="asks", number=3, words=("7 of 9",)),
                Paper(Path("a.png"), "page", "waiting", words=("a\x1b[31m日本",)),
            )
        )
        await opened.wait_to_see("✓ 9 codes", "page 2", "! 7 of 9", "a�[31m日本")
        assert "Passphrase" not in opened.desk.text
        ink, ground = opened.desk.colours_of("7 of 9")
        assert contrast(Color.parse(ink), Color.parse(ground)) >= 4.5
