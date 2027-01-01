"""What progress pictures promise before a task has actually succeeded."""

import re
from dataclasses import replace

import pytest
from textual import on

from ethernity.app.desk.pictures.files import FilesFacts, FilesPicture
from ethernity.app.desk.pictures.press import KeyTestPicture, PageGrid, PdfPlaces, Press
from tests.support.cells import LONG, HeldClock, Stand, key_test, passphrase_test, pile, stand
from tests.support.desk import ScreenHost, open_desk

pytestmark = pytest.mark.slow


class _PressScreen(Stand):
    finished = 0

    @on(Press.Through)
    def on_finish(self) -> None:
        self.finished += 1


@pytest.mark.parametrize("animations", ["full", "none"])
async def test_only_a_visible_open_backup_completes_the_press_once_per_run(animations: str) -> None:
    clock = HeldClock()
    press = Press(clock)
    screen = _PressScreen(press)
    async with open_desk(ScreenHost()) as desk:
        desk.app.animation_level = animations
        await desk.show(screen)
        press.pdfs = (PdfPlaces(pile("backup", 9), 9, 9),)
        await desk.until(lambda: desk.sees("✓ Backup"), "the checked PDF")
        press.test = key_test(1, failed=True)
        press.testing = True
        await desk.settle()
        if animations == "full":
            assert desk.sees("✓ Backup")
        else:
            assert desk.sees("✓ Shard 1")
        clock.now += LONG
        await desk.until(lambda: desk.sees("✓ Shard 1"), "the failed test")
        assert "deed.pdf" not in desk.text
        assert screen.finished == 0

        for run in (1, 2):
            press.testing = False
            press.test = passphrase_test(is_open=True)
            await desk.settle()
            clock.now += LONG
            press.step_on()
            await desk.settle()
            assert screen.finished == run - 1
            press.test = passphrase_test()
            press.testing = True
            await desk.settle()
            clock.now += LONG
            await desk.until(lambda: desk.sees("Passphrase"), "the passphrase test")
            assert "deed.pdf" not in desk.text

            press.test = passphrase_test(is_open=True)
            await desk.settle()
            assert screen.finished == run - 1
            clock.now += 2
            await desk.until(lambda: desk.sees("✓ 2 files", "deed.pdf"), "the opened backup")
            assert screen.finished == run - 1
            clock.now += LONG
            await desk.until(lambda n=run: screen.finished == n, "completion after reading")
            press.step_on()
            await desk.settle()
            assert screen.finished == run


async def test_an_unlisted_failed_shard_still_signals_failure_and_hides_files() -> None:
    picture = KeyTestPicture()
    picture.styles.width, picture.styles.height = 61, 29
    async with stand(picture) as opened:
        opened.desk.app.animation_level = "none"
        picture.facts = key_test(10, sheets=16, needed=12, failed=True)
        await opened.wait_to_see("+", "Key")
        hidden = re.search(r"\+(\d+)", opened.desk.text)
        assert hidden and len(picture.facts.sheets) - int(hidden[1]) <= 10
        # Inspect the widget's styled output before a monochrome terminal strips colours.
        failed = picture.wall_look().failed.rich_color
        assert any(
            style and style.color == failed and text.strip()
            for y in range(picture.size.height)
            for text, style, _ in picture.render_line(y)
        )
        assert "✓ Key" not in opened.desk.text and "deed.pdf" not in opened.desk.text
        assert picture.open_since is None and not picture.is_moving()


async def test_a_group_of_shards_cannot_skip_a_gap_or_claim_cancelled_checks() -> None:
    grid = PageGrid()
    grid.styles.width, grid.styles.height = 61, 29
    async with stand(grid) as opened:
        opened.desk.app.animation_level = "none"
        sheets = [PdfPlaces(pile("sheet", 1, "empty", n)) for n in range(1, 201)]
        for index in (0, 1, 4):
            sheets[index] = PdfPlaces(pile("sheet", 1, "checked", index + 1), 1, 1)
        grid.pdfs = tuple(sheets)
        await opened.wait_to_see("■ Shards", "2 of 200")
        assert grid.all_checked_since is None
        grid.pdfs = tuple(replace(pdf, pile=replace(pdf.pile, state="given up")) for pdf in sheets)
        await opened.wait_to_see("■ Shards", "200 pages")
        assert "✓ Shards" not in opened.desk.text


async def test_only_saved_files_earn_ticks_even_after_a_late_progress_report() -> None:
    clock = HeldClock()
    picture = FilesPicture(clock)
    files = (("tax/café.pdf", 120), ("tax/日本.txt", 5))
    async with stand(picture) as opened:
        opened.desk.app.animation_level = "full"
        picture.facts = FilesFacts(files, 1, "running")
        await opened.wait_to_see("café.pdf")
        assert picture.is_moving()
        clock.now += LONG
        await opened.wait_to_see("1 of 2")
        picture.facts = FilesFacts(files, 1, "given up")
        picture.facts = FilesFacts(files, 2, "given up")
        clock.now += LONG
        await opened.desk.settle()
        assert "✓" not in opened.desk.text
        assert not picture.is_moving()

        opened.desk.app.animation_level = "none"
        picture.facts = FilesFacts(files, 2, "ready")
        await opened.desk.settle()
        assert "✓" not in opened.desk.text
        picture.facts = FilesFacts(files, 2, "saved")
        await opened.wait_to_see("✓ café.pdf", "✓ 日本.txt")
        assert not picture.is_moving()


async def test_opened_names_cannot_move_the_cursor_or_hide_other_names() -> None:
    picture = KeyTestPicture()
    files = (("a\x1b[2Jb\u202e", 1), ("[red]x[/]", 2), ("한" * 90, 3), ("cafe\u0301.txt", 4))
    async with stand(picture) as opened:
        opened.desk.app.animation_level = "none"
        picture.facts = key_test(2, key=True, is_open=True, files=files)
        await opened.wait_to_see("✓ 4 files", "a�[2Jb�", "[red]x[/]", "한한한", "…", "café.txt")
        assert "\x1b" not in opened.desk.text and "\u202e" not in opened.desk.text


async def test_large_restores_count_files_instead_of_dots() -> None:
    picture = FilesPicture()
    picture.styles.width, picture.styles.height = 61, 29
    files = tuple((f"album-{n // 25}/photo-{n}.jpg", 1) for n in range(3000))
    async with stand(picture) as opened:
        opened.desk.app.animation_level = "none"
        picture.facts = FilesFacts(files, 143, "running")
        await opened.desk.settle()
        assert opened.desk.sees("143 of 3000 files in 120 folders", "to a dot")
        assert "✓" not in opened.desk.text
