"""Open real backups on the desk: printed pages, files and text, with sheets or a passphrase."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.app.desk.panels.task import TaskPanel
from tests.support.backups import PASSPHRASE, small_backup, write_codes, write_scans
from tests.support.counting import CountedScans, count_scans
from tests.support.desk import on_the_desk
from tests.support.opened_backup import open_backup


@on_the_desk
async def test_a_folder_of_scans_opens_with_the_typed_passphrase(tmp_path: Path) -> None:
    write_scans(tmp_path / "will", page=small_backup(updates=1).signed)
    async with open_backup(tmp_path) as opened:
        await opened.open("will")
        await opened.wait_to_see("will/", "signed, locked", "Unlock it first")
        await opened.type_passphrase()
        await opened.wait_to_see("signed, unlocked", "original", "update 01", "newest you loaded")
        assert opened.tasks.restore.source_paths == [tmp_path / "will"]
        assert opened.tasks.restore.passphrase == PASSPHRASE
        assert opened.sees(small_backup(updates=1).original.fingerprint[:8])


@on_the_desk
async def test_single_files_open_with_two_sheets(tmp_path: Path) -> None:
    backup = small_backup()
    write_scans(tmp_path, page=backup.original.pages, signature=[backup.original.signature])
    write_scans(tmp_path / "sheets", sheet=backup.sheets()[:2])
    names = [file.name for file in sorted(tmp_path.glob("*.png"))]
    async with open_backup(tmp_path) as opened:
        await opened.open(*names)
        await opened.wait_to_see("signed, locked", "any shard")
        await opened.press("a")
        await opened.wait_to_see("Load shards")
        await opened.desk.until(lambda: opened.lit == "sheets", "the folder with shards")
        await opened.press("right")
        await opened.wait_to_see("sheet-1.png")
        await opened.press("down", "space", "down", "space")
        await opened.wait_to_see("2 marked")
        await opened.press("enter")
        await opened.back()
        await opened.wait_to_see("signed, unlocked", "original")


@on_the_desk
async def test_one_sheet_is_enough_when_it_takes_only_one(tmp_path: Path) -> None:
    backup = small_backup()
    write_scans(tmp_path / "will", page=backup.signed)
    write_codes(tmp_path / "first.txt", backup.sheets(needed=1, total=1))
    async with open_backup(tmp_path) as opened:
        await opened.open("will")
        await opened.wait_to_see("signed, locked")
        await opened.press("a")
        await opened.pick("Load shards", "first.txt")
        await opened.wait_to_see("signed, unlocked", "original")


@on_the_desk
async def test_the_text_of_the_guide_can_be_pasted(tmp_path: Path) -> None:
    text = small_backup().original.text
    async with open_backup(tmp_path) as opened:
        await opened.press("t")
        await opened.wait_to_see("Type or paste the text", "ctrl+s open it")
        await opened.paste(text)
        await opened.press("ctrl+s")
        await opened.back()
        await opened.wait_to_see("pasted text", "signed, locked")
        await opened.type_passphrase()
        await opened.wait_to_see("signed, unlocked")
        assert opened.tasks.restore.recovery_text == text


@on_the_desk
async def test_a_text_file_with_codes_opens_too(tmp_path: Path) -> None:
    write_codes(tmp_path / "codes.txt", small_backup().signed)
    async with open_backup(tmp_path) as opened:
        await opened.open("codes.txt")
        await opened.wait_to_see("codes.txt", "signed, locked")
        assert opened.tasks.restore.payloads_file == tmp_path / "codes.txt"


@on_the_desk
async def test_a_wrong_page_says_so_and_another_one_can_be_chosen(tmp_path: Path) -> None:
    write_scans(tmp_path / "will", page=small_backup().signed)
    (tmp_path / "holiday.pdf").write_bytes(b"no pages in here")
    async with open_backup(tmp_path) as opened:
        await opened.open("holiday.pdf")
        await opened.wait_to_see(
            "not readable", "These pages can't be read", "Choose something else"
        )
        # The bad file would stay among the pages, whatever is added.
        assert not opened.sees("Add a better scan")
        await opened.press("o")
        await opened.pick("Open a backup", "will")
        await opened.wait_to_see("signed, locked")


@on_the_desk
async def test_a_sheet_of_another_backup_is_not_used(tmp_path: Path) -> None:
    write_scans(tmp_path / "will", page=small_backup().signed)
    write_codes(tmp_path / "other.txt", small_backup(seed=b"o" * 32).sheets()[:1])
    write_codes(tmp_path / "right.txt", small_backup().sheets()[:1])
    async with open_backup(tmp_path) as opened:
        await opened.open("will")
        await opened.wait_to_see("signed, locked")
        await opened.press("a")
        await opened.pick("Load shards", "other.txt")
        await opened.wait_to_see("Shard 1", "From another backup", "No shards yet", "any shard")
        # The next sheets come in its place.
        await opened.press("a")
        await opened.pick("Load shards", "right.txt")
        await opened.wait_to_see("Shard 1", "1 of 2 shards", "shard 2 or 3")
        assert not opened.sees("From another")


@on_the_desk
async def test_a_missing_page_can_be_added(tmp_path: Path) -> None:
    folder = write_scans(tmp_path / "will", page=small_backup().signed)
    (folder / "page-2.png").rename(tmp_path / "found.png")
    async with open_backup(tmp_path, source=BackupSource("folder", (folder,))) as opened:
        # No printed page holds one code, so which page is missing is not known.
        await opened.wait_to_see("2 of 3 codes", "Some pages are missing", "Add the missing pages")
        assert not opened.sees("page 2")
        await opened.press("a")
        await opened.pick("Load more pages", "found.png")
        await opened.wait_to_see("signed, locked", "✓ Backup", "No shards yet")
        assert not opened.sees("Some pages")


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> CountedScans:
    return count_scans(monkeypatch)


@on_the_desk
async def test_a_page_is_looked_at_and_then_added_with_one_scan_of_each_file(
    tmp_path: Path, scans: CountedScans
) -> None:
    folder = write_scans(tmp_path / "will", page=small_backup().signed)
    (folder / "page-2.png").rename(tmp_path / "found.png")
    async with open_backup(tmp_path, source=BackupSource("folder", (folder,))) as opened:
        await opened.wait_to_see("Some pages are missing", "Add the missing pages")
        await opened.press("a")
        await opened.pick("Load more pages", "found.png")
        await opened.wait_to_see("signed, locked")
    names = ("page-1.png", "page-3.png", "page-4.png", "found.png")
    assert scans.counts == dict.fromkeys(names, 1)


@pytest.mark.parametrize("name", ["page-0.png", "page-2b.png", "zz.png"])
@on_the_desk
async def test_a_damaged_file_among_the_pages_is_named(tmp_path: Path, name: str) -> None:
    folder = write_scans(tmp_path / "will", page=small_backup().signed)
    (folder / name).write_bytes(b"no picture")
    async with open_backup(tmp_path, source=BackupSource("folder", (folder,))) as opened:
        await opened.wait_to_see("These pages can't be read", f"{name} can't be read.")
        await opened.wait_to_see("Choose something else")
        assert opened.panel == "problem"
        assert opened.something_has_the_focus
        assert not opened.sees("Some pages")


@on_the_desk
async def test_a_wrong_passphrase_is_asked_for_again_with_what_was_typed(tmp_path: Path) -> None:
    folder = write_scans(tmp_path / "will", page=small_backup().signed)
    async with open_backup(tmp_path, source=BackupSource("folder", (folder,))) as opened:
        await opened.wait_to_see("signed, locked")
        await opened.type_passphrase(PASSPHRASE[:-1])
        await opened.wait_to_see("This didn't open the backup", "ctrl+r show")
        await opened.type(PASSPHRASE[-1])
        await opened.press("enter")
        await opened.back()
        await opened.wait_to_see("signed, unlocked")


@on_the_desk
async def test_sheets_that_do_not_suffice_leave_an_open_backup_open(tmp_path: Path) -> None:
    sheets = small_backup().sheets(needed=3, total=3)
    folder = write_scans(tmp_path / "will", page=small_backup().signed, sheet=sheets[:1])
    write_codes(tmp_path / "second.txt", sheets[1:2])
    write_codes(tmp_path / "third.txt", sheets[2:])
    source = BackupSource("folder", (folder,))
    async with open_backup(tmp_path, source=source, task="rebuild") as opened:
        await opened.wait_to_see("signed, locked")
        await opened.type_passphrase()
        await opened.wait_to_see("signed, unlocked", "Found 1 of the 3 shards")
        await opened.press("a")
        await opened.pick("Load shards", "second.txt")
        await opened.wait_to_see("The passphrase still opens", "Found 2 of the 3 shards")
        assert opened.tasks.rebuild.passphrase == PASSPHRASE
        await opened.press("a")
        await opened.pick("Load shards", "third.txt")
        # This line is only there when the task can use the backup.
        await opened.wait_to_see("signed, unlocked", "one new combined backup")
        assert opened.tasks.rebuild.passphrase is None


@on_the_desk
async def test_the_scan_of_a_shard_whose_file_is_gone_is_forgotten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shard comes back with the same version when its folder does. Only a new scan shows it."""

    scans, backup = count_scans(monkeypatch), small_backup()
    folder = write_scans(tmp_path / "will", page=backup.signed)
    shards = write_scans(tmp_path / "shards", first=backup.sheets(needed=3, total=3)[:1])
    others = write_scans(tmp_path / "others", second=backup.sheets(needed=3, total=3)[1:2])
    first, second = shards / "first-1.png", others / "second-1.png"
    async with open_backup(tmp_path, source=BackupSource("folder", (folder,))) as opened:

        async def load(shard: Path) -> None:
            opened.host.opened_backup.load_sheets([shard])
            opened.screen.post_message(TaskPanel.BackupChanged())
            await opened.desk.until(
                lambda: opened.host.opened_backup.snapshot is not None, "the reading"
            )

        await opened.wait_to_see("signed, locked")
        await load(first)
        away = shards.rename(tmp_path / "away")
        await load(second)
        away.rename(shards)
        await load(first)
        assert opened.host.opened_backup.sheet_files == (second, first)
    assert scans.counts["first-1.png"] == 2


@on_the_desk
async def test_a_missing_signing_key_sheet_is_loaded_with_the_pages(tmp_path: Path) -> None:
    backup = small_backup()
    signing = backup.signing_sheets()
    folder = write_scans(
        tmp_path / "will", page=backup.signed, sheet=backup.sheets()[:2], sign=signing[:1]
    )
    write_scans(tmp_path, missing=signing[1:])
    source = BackupSource("folder", (folder,))
    async with open_backup(tmp_path, source=source, task="rebuild") as opened:
        await opened.wait_to_see("signed, unlocked", "Found 1 of the 2 signing-key shards")
        await opened.press("a")
        await opened.pick("Load signing-key shards", "missing-1.png")
        await opened.wait_to_see("signed, unlocked", "2 files", "one new combined backup")


@on_the_desk
async def test_a_page_that_can_not_be_read_leaves_the_open_backup_open(tmp_path: Path) -> None:
    backup = small_backup(updates=1)
    folder = write_scans(tmp_path / "will", page=backup.original.signed)
    write_scans(tmp_path / "later", page=backup.updates[0].signed)
    (tmp_path / "bad.pdf").write_bytes(b"no pages in here")
    source = BackupSource("folder", (folder,))
    async with open_backup(tmp_path, source=source, task="add_files") as opened:
        await opened.wait_to_see("signed, locked")
        await opened.type_passphrase()
        await opened.wait_to_see("Did you ever print an update 01?")
        await opened.press("y")
        await opened.pick("Load the newer update", "bad.pdf", "later")
        await opened.wait_to_see("bad.pdf can't be read. It is not added.")
        await opened.wait_to_see("signed, unlocked", "Did you ever print an update 02?")
        assert opened.host.opened_backup.source == source.with_files([tmp_path / "later"])


@on_the_desk
async def test_a_sheet_of_another_backup_among_new_pages_leaves_the_backup_open(
    tmp_path: Path,
) -> None:
    backup = small_backup()
    folder = write_scans(tmp_path / "will", page=backup.signed, sheet=backup.sheets()[:2])
    write_scans(tmp_path / "later", sheet=small_backup(seed=b"o" * 32).sheets()[:1])
    source = BackupSource("folder", (folder,))
    async with open_backup(tmp_path, source=source, task="add_files") as opened:
        await opened.wait_to_see("signed, unlocked", "Did you ever print an update 01?")
        await opened.press("y")
        await opened.pick("Load the newer update", "later")
        await opened.wait_to_see("Shard 1 of another backup. Nothing is added.")
        await opened.wait_to_see("signed, unlocked", "Did you ever print an update 01?")
        assert opened.host.opened_backup.source == source


@on_the_desk
async def test_a_signing_key_sheet_that_can_not_be_read_is_not_added(tmp_path: Path) -> None:
    backup = small_backup()
    sheets = {"sheet": backup.sheets()[:2], "sign": backup.signing_sheets()[:1]}
    folder = write_scans(tmp_path / "will", page=backup.signed, **sheets)
    (tmp_path / "bad.png").write_bytes(b"no picture")
    source = BackupSource("folder", (folder,))
    async with open_backup(tmp_path, source=source, task="rebuild") as opened:
        await opened.wait_to_see("signed, unlocked", "Found 1 of the 2 signing-key shards")
        await opened.press("a")
        await opened.pick("Load signing-key shards", "bad.png")
        await opened.wait_to_see("bad.png can't be read. It is not added.")
        await opened.wait_to_see("signed, unlocked", "Found 1 of the 2 signing-key shards")
        assert opened.host.opened_backup.source == source


@on_the_desk
async def test_a_signing_key_sheet_of_another_backup_is_named(tmp_path: Path) -> None:
    folder = write_scans(tmp_path / "will", page=small_backup(sealed=True).signed)
    write_codes(tmp_path / "other.txt", small_backup(seed=b"o" * 32).signing_sheets()[:1])
    source = BackupSource("folder", (folder,))
    async with open_backup(tmp_path, source=source, task="replace_recovery_docs") as opened:
        await opened.wait_to_see("signed, locked")
        await opened.type_passphrase()
        await opened.wait_to_see("New shards need its signing-key shards")
        await opened.press("a")
        await opened.pick("Load signing-key shards", "other.txt")
        await opened.wait_to_see("of another backup. It is not used.", "signed, unlocked")
