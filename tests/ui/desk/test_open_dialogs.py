"""The dialogs of an opened backup: the text of a guide, a fingerprint, and a wrong passphrase."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest

from ethernity.app.desk.fingerprint import FingerprintDialog
from ethernity.app.desk.paste import PasteDialog
from ethernity.app.desk.unlock_panel import WrongPassphrase
from tests.support.desk_backup import on_the_desk
from tests.support.desk_dialogs import open_dialog
from tests.support.desk_open import (
    WRONG_PASSPHRASE,
    MadeUp,
    fingerprint_of,
    locked_snapshot,
    open_backup,
    open_snapshot,
)

VERSIONS = open_snapshot().versions
EMPTY = "Type a passphrase first."


@on_the_desk
async def test_the_text_keeps_its_lines_and_what_was_typed_before() -> None:
    async with open_dialog(lambda: PasteDialog("first line")) as opened:
        await opened.wait_to_see("first line", "ctrl+s open it", "esc close")
        assert opened.host.screen.just_typed == ""  # type: ignore[attr-defined]
        await opened.press("enter")
        await opened.type("second")
        await opened.press("ctrl+s")
        assert await opened.answer() == "first line\nsecond"


@on_the_desk
async def test_without_text_the_dialog_stays() -> None:
    async with open_dialog(PasteDialog) as opened:
        await opened.press("ctrl+s")
        await opened.wait_to_see("There is no text yet.")
        await opened.type("y")
        await opened.wait_until_gone("There is no text yet.")
        await opened.press("escape")
        assert await opened.answer() is None


@pytest.mark.parametrize(
    "typed, words",
    [
        (fingerprint_of(2)[:4], "4 of 64"),
        (fingerprint_of(1), "update 01"),
        ("hello", "fingerprint"),
    ],
)
@on_the_desk
async def test_a_fingerprint_that_does_not_answer_keeps_the_dialog_open(
    typed: str, words: str
) -> None:
    async with open_dialog(lambda: FingerprintDialog("update 02", VERSIONS)) as opened:
        await opened.type(typed)
        await opened.wait_to_see(words)
        await opened.press("enter")
        await opened.desk.settle()
        assert opened.answers == []
        assert opened.host.overheard == []


@on_the_desk
async def test_a_wrong_passphrase_is_hidden_until_it_is_asked_for() -> None:
    async with open_dialog(lambda: WrongPassphrase(WRONG_PASSPHRASE, "zulu marmalade")) as opened:
        await opened.wait_to_see("This didn't open the backup", "ctrl+r show")
        assert not opened.sees("marmalade")
        # The backup has it already, so quitting does not lose it.
        assert opened.host.screen.just_typed == ""  # type: ignore[attr-defined]
        await opened.press("ctrl+r")
        await opened.wait_to_see("zulu marmalade")


@pytest.mark.parametrize("fast", [False, True], ids=["later", "at once"])
@on_the_desk
async def test_what_is_typed_while_a_wrong_passphrase_opens_is_kept(fast: bool) -> None:
    async with open_dialog(lambda: WrongPassphrase(WRONG_PASSPHRASE, "zulu marmalade")) as opened:
        if fast:
            await opened.desk.press_at_once("x", "ctrl+r")
        else:
            await opened.wait_to_see("ctrl+r show")
            await opened.press("x", "ctrl+r")
        await opened.wait_to_see("zulu marmaladex")
        await opened.press("enter")
        assert await opened.answer() == "zulu marmaladex"


@on_the_desk
async def test_a_wrong_passphrase_that_is_emptied_is_refused_until_something_is_typed() -> None:
    async with open_dialog(lambda: WrongPassphrase(WRONG_PASSPHRASE, "zulu marmalade")) as opened:
        await opened.wait_to_see("ctrl+r show")
        await opened.press("ctrl+u", "enter")
        await opened.wait_to_see(EMPTY)
        await opened.press("z")
        await opened.wait_until_gone(EMPTY)
        assert not opened.answers


@on_the_desk
async def test_nothing_that_was_typed_gets_into_the_log(tmp_path: Path) -> None:
    log = tmp_path / "textual.log"
    wrong = locked_snapshot(problem=WRONG_PASSPHRASE)
    read = MadeUp(locked_snapshot(), wrong, open_snapshot())
    passphrase, better, text, fingerprint = "quokka77", "quokka78", "ybndrfg8", fingerprint_of(2)
    with mock.patch("textual.constants.LOG_FILE", str(log)):
        async with open_backup(tmp_path, task="add_files", read=read) as opened:
            await opened.press("t")
            await opened.wait_to_see("Type or paste the text")
            await opened.type(text)
            await opened.press("ctrl+s")
            await opened.back()
            await opened.wait_to_see("signed, locked")
            await opened.type_passphrase(passphrase)
            await opened.wait_to_see("This didn't open the backup", "esc close")
            await opened.press("ctrl+u")
            await opened.type(better)
            await opened.press("enter")
            await opened.wait_to_see("Did you ever print an update 03?")
            await opened.press("f")
            await opened.wait_to_see("Not checked yet.")
            await opened.type(fingerprint)
            await opened.press("enter")
            await opened.wait_to_see("The fingerprint matches 02.")
    said = log.read_text(encoding="utf-8")
    # The log is on, and has what the desk's own widgets say.
    assert "Shown" in said
    for secret in (passphrase, better, text, fingerprint, fingerprint[:12]):
        assert secret not in said
