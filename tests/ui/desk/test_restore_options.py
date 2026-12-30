"""The options of Restore: unsigned pages, signatures that were kept apart, and typed text."""

from __future__ import annotations

from pathlib import Path

from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.app.desk.opening.open_backup import OpenBackup
from tests.support.desk import on_the_desk
from tests.support.new_place_tasks import RestoreDesk, open_restore
from tests.support.opened_backup import held_signatures, open_snapshot

UNSIGNED = open_snapshot(signatures="missing", unsigned=True)


async def open_options(desk: RestoreDesk) -> OpenBackup:
    await desk.wait_to_see("Restore files  r")
    await desk.press("m")
    await desk.wait_to_see("More options", "Unsigned pages", "Signatures from", "Read from")
    return desk.host.opened_backup


@on_the_desk
async def test_unsigned_pages_can_be_allowed_and_the_bar_says_so(tmp_path: Path) -> None:
    async with open_restore(tmp_path, UNSIGNED) as desk:
        opened = await open_options(desk)
        await desk.press("right")
        await desk.desk.until(lambda: opened.allow_unsigned, "the option")
        await desk.press("escape")
        await desk.back()
        await desk.wait_to_see("Unsigned pages: allow", "Restore files  r")
        assert desk.state.allow_unsigned


@on_the_desk
async def test_signatures_come_from_a_file_and_leaving_the_question_keeps_it(
    tmp_path: Path,
) -> None:
    kept = tmp_path / "signatures.txt"
    kept.write_text("=== AUTH FRAME ===\n", encoding="utf-8")
    async with open_restore(tmp_path) as desk:
        opened = await open_options(desk)
        await desk.press("down", "enter")
        await desk.wait_to_see("Read the signatures from", "signatures.txt", "The backup")
        await desk.wait_to_light("signatures.txt")
        await desk.press("enter")
        await desk.wait_to_see("More options", "signatures.txt")
        assert opened.source is not None
        assert opened.source.signature_text == kept
        await desk.press("enter")
        await desk.wait_to_see("Read the signatures from")
        await desk.press("escape")
        await desk.wait_to_see("More options", "signatures.txt")
        assert opened.source.signature_text == kept


@on_the_desk
async def test_a_file_that_can_not_hold_signatures_is_refused_and_changes_nothing(
    tmp_path: Path,
) -> None:
    (tmp_path / "scan.pdf").write_bytes(b"%PDF")
    async with open_restore(tmp_path) as desk:
        opened = await open_options(desk)
        before = opened.source
        await desk.press("down", "enter")
        await desk.wait_to_light("scan.pdf")
        await desk.press("enter")
        await desk.wait_to_see("More options", "Signatures come as a text file.")
        assert opened.source == before


@on_the_desk
async def test_signatures_that_were_looked_at_for_one_backup_do_not_go_to_the_next_one(
    tmp_path: Path,
) -> None:
    (tmp_path / "signatures.txt").write_text("=== AUTH FRAME ===\n", encoding="utf-8")
    with held_signatures() as look:
        async with open_restore(tmp_path) as desk:
            opened = await open_options(desk)
            await desk.press("down", "enter")
            await desk.wait_to_light("signatures.txt")
            await desk.press("enter")
            await look.begin()
            await desk.wait_to_see("More options", "Read from")
            await desk.press("down")
            await desk.read_from_text("words")
            look.end.set()
            await desk.nothing_at_work()
            assert opened.source == BackupSource("text", text="words")


@on_the_desk
async def test_the_backup_can_be_read_from_typed_text_instead(tmp_path: Path) -> None:
    async with open_restore(tmp_path) as desk:
        opened = await open_options(desk)
        await desk.press("down", "down", "enter")
        await desk.wait_to_see("Read the backup from", "Type its text")
        await desk.click("Type its text")
        await desk.wait_to_see("Type or paste the text", "ctrl+s open it")
        await desk.type("words")
        await desk.press("ctrl+s")
        await desk.wait_to_see("More options", "typed text")
        assert opened.source is not None
        assert opened.source.text == "words"


@on_the_desk
async def test_two_changed_options_are_counted_in_the_bar(tmp_path: Path) -> None:
    (tmp_path / "signatures.txt").write_text("=== AUTH FRAME ===\n", encoding="utf-8")
    async with open_restore(tmp_path, UNSIGNED) as desk:
        await open_options(desk)
        await desk.press("right", "down", "enter")
        await desk.wait_to_see("Read the signatures from", "signatures.txt")
        await desk.wait_to_light("signatures.txt")
        await desk.press("enter")
        await desk.wait_to_see("More options", "signatures.txt")
        await desk.press("escape")
        await desk.back()
        await desk.wait_to_see("2 options changed")
