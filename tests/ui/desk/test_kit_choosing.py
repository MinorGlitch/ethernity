"""Recovery kit: which kit, how it is printed and how many pages that makes."""

from __future__ import annotations

from pathlib import Path

from ethernity.jobs.kit.service import KitCount, KitRequest, KitVariant
from ethernity.jobs.shared.issues import JobIssue
from tests.support.samples import LARGE_WINDOW
from tests.support.screens import HeldKitCount, open_kit


async def test_both_kits_show_their_pages_and_the_other_one_can_be_taken(tmp_path: Path) -> None:
    async with open_kit(tmp_path) as kit:
        await kit.wait_to_see("5 pages", "6 pages", "1 PDF, 5 pages")
        await kit.press("tab", "down")
        await kit.wait_to_see("1 PDF, 6 pages")
        assert kit.state.variant == "scanner"
        await kit.press("up")
        await kit.wait_to_see("1 PDF, 5 pages")
        assert kit.state.variant == "lean"


async def test_a_click_takes_a_kit_and_enter_goes_on_with_it(tmp_path: Path) -> None:
    async with open_kit(tmp_path) as kit:
        await kit.wait_to_see("6 pages")
        await kit.click("Paste text and scan QR codes")
        await kit.wait_to_see("1 PDF, 6 pages")
        assert kit.desk.open_task == "kit"
        await kit.press("enter")
        await kit.wait_to_see("Create this kit?", "Create 6 pages")


async def test_a_kit_taken_in_the_same_instant_is_the_one_that_is_reviewed(tmp_path: Path) -> None:
    async with open_kit(tmp_path) as kit:
        await kit.wait_to_see("6 pages")
        await kit.press("tab")
        await kit.desk.press_at_once("down", "r")
        await kit.wait_to_see("Create 6 pages")


async def test_a_review_waits_for_the_pages(tmp_path: Path) -> None:
    count = HeldKitCount()
    async with open_kit(tmp_path, count=count) as kit:
        await kit.wait_to_see("1 PDF, counting pages", "Counting pages")
        await kit.press("r")
        await kit.desk.settle()
        assert kit.desk.open_task == "kit"
        count.end.set()
        await kit.wait_to_see("Create this kit?", "Create 5 pages")
        assert count.counted[0] == "lean"


async def test_each_kit_is_counted_once_per_design(tmp_path: Path) -> None:
    count = HeldKitCount()
    count.end.set()
    async with open_kit(tmp_path, count=count) as kit:
        await kit.wait_to_see("5 pages", "6 pages")
        await kit.press("tab", "down", "up", "m")
        await kit.wait_to_see("More options")
        await kit.press("escape")
        await kit.wait_until_gone("More options")
        assert sorted(count.counted) == ["lean", "scanner"]

        original = kit.state.design
        await kit.press("shift+tab", "shift+tab", "right")
        await kit.desk.until(lambda: kit.state.design != original, "another design")
        await kit.host.workers.wait_for_complete()
        assert sorted(count.counted[2:]) == ["lean", "scanner"]

        await kit.press("left")
        await kit.wait_to_see(original.title(), "5 pages", "6 pages")
        await kit.host.workers.wait_for_complete()
        assert len(count.counted) == 4


async def test_changing_the_kit_while_the_pages_are_counted_does_not_count_again(
    tmp_path: Path,
) -> None:
    count = HeldKitCount()
    async with open_kit(tmp_path, count=count) as kit:
        await kit.desk.until(lambda: count.counted == ["lean"], "the first count")
        await kit.press("tab")
        for key, variant in (("down", "scanner"), ("up", "lean")) * 2:
            await kit.press(key)
            await kit.desk.until(lambda wanted=variant: kit.state.variant == wanted, variant)
        count.end.set()
        await kit.wait_to_see("5 pages", "6 pages", "1 PDF, 5 pages")
        assert count.counted == ["lean", "scanner"]


async def test_another_design_during_a_count_is_counted_too(tmp_path: Path) -> None:
    count = HeldKitCount()
    async with open_kit(tmp_path, count=count) as kit:
        before = kit.state.design
        await kit.desk.until(lambda: count.counted == ["lean"], "the first count")
        await kit.press("shift+tab", "right")
        await kit.desk.until(lambda: kit.state.design != before, "another design")
        count.end.set()
        await kit.wait_to_see("5 pages", "6 pages", "1 PDF, 5 pages")


async def test_design_and_paper_change_beside_the_document(tmp_path: Path) -> None:
    async with open_kit(tmp_path) as kit:
        before = kit.state.design, kit.state.paper_size
        await kit.wait_to_see(before[0].title(), before[1])
        await kit.press("shift+tab", "right", "s")
        await kit.desk.until(
            lambda: kit.state.design != before[0] and kit.state.paper_size != before[1],
            "another design and paper",
        )
        await kit.wait_to_see(kit.state.design.title(), kit.state.paper_size.title())
        await kit.press("left")
        await kit.wait_to_see(before[0].title())


async def test_an_own_density_is_shown_and_named_in_the_last_look(tmp_path: Path) -> None:
    async with open_kit(tmp_path) as kit:
        await kit.press("m")
        await kit.wait_to_see("QR code density", "automatic")
        await kit.press(*["left"] * 6)
        await kit.wait_to_see("512 bytes", "1 option changed")
        assert kit.state.chunk_size == 512
        await kit.press("escape")
        await kit.wait_until_gone("More options")
        await kit.last_look()
        await kit.wait_to_see("Create this kit?", "harder to scan")


async def test_a_wide_window_names_the_density_beside_the_button(tmp_path: Path) -> None:
    async with open_kit(tmp_path, size=LARGE_WINDOW) as kit:
        await kit.press("m", "left")
        await kit.wait_to_see("QR code density: 1792 bytes")
        assert not kit.sees("1 option changed")


async def test_a_kit_that_can_not_be_printed_says_why_and_goes_no_further(tmp_path: Path) -> None:
    def refuse(state: KitRequest, variant: KitVariant) -> KitCount:
        issue = JobIssue(code="KIT_CODES_TOO_LARGE", message="Change it in More options.")
        return KitCount(key=state.count_key(variant), problem=issue)

    async with open_kit(tmp_path, count=refuse) as kit:
        await kit.wait_to_see("Check your options", "Change it in More options.", "pages not known")
        await kit.press("r")
        await kit.desk.until(
            lambda: kit.desk.text.count("Change it in More options.") == 2, "the reason in a notice"
        )
        assert kit.desk.open_task == "kit"


async def test_a_sample_is_made_and_opened(tmp_path: Path) -> None:
    opened: list[Path] = []
    async with open_kit(tmp_path, open_pdfs=opened.extend) as kit:
        await kit.press("shift+tab", "o")
        await kit.desk.until(lambda: bool(opened), "the sample")
        assert opened[0].read_bytes().startswith(b"%PDF")


async def test_a_sample_that_can_not_be_opened_says_so(tmp_path: Path) -> None:
    def refuse(_paths: tuple[Path, ...]) -> None:
        raise OSError("no viewer")

    async with open_kit(tmp_path, open_pdfs=refuse) as kit:
        await kit.press("shift+tab", "o")
        await kit.wait_to_see("The sample can't be opened.")
