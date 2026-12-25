"""A backup made on the screens of the desk brings the files back, byte for byte."""

from __future__ import annotations

import os
from contextlib import chdir
from pathlib import Path

import pytest
from click.testing import CliRunner
from textual import constants
from textual.message import Message
from textual.notifications import Notify

from ethernity.app.desk.app import DeskApp
from ethernity.app.desk.run_screen import RunScreen
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.run.cli import cli
from tests.support.desk import desk, open_desk, quick_clock
from tests.support.desk_backup import on_the_desk
from tests.support.desk_dialogs import some_records

pytestmark = pytest.mark.portability

PASSPHRASE = "Violet7 orchard Lantern42"


def contents(folder: Path) -> dict[str, bytes]:
    files = (path for path in folder.rglob("*") if path.is_file())
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in files}


@on_the_desk
async def make_backup(records: Path) -> None:
    """Mark a folder and a file, look once more, and make the backup, with nothing but keys."""
    with chdir(records):
        async with desk() as opened:
            await opened.open_new_backup()
            await opened.mark("legal")
            await opened.mark("notes.txt")
            await opened.review()
            assert not list(records.glob("backup-*"))
            await opened.create()
            await opened.until(
                lambda: opened.sees("Your backup is ready", "enter go"), "the result", timeout=120
            )
            assert opened.result is not None
            assert opened.result.status == "succeeded"
            # The result names the whole folder, not "./" as the run does.
            assert f".{os.sep}" not in opened.text.split()


def test_a_backup_made_on_the_desk_is_restored_from_its_pages_and_two_sheets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))
    records, restored = some_records(tmp_path), tmp_path / "restored"
    before = contents(records)

    make_backup(records)

    [backup] = records.glob("backup-*")
    first, _, third = sorted(backup.glob("shard-*.pdf"))
    command = ["restore", "--scan", str(backup / "qr_document.pdf")]
    command += ["--recovery-document", str(first), "--recovery-document", str(third)]
    result = CliRunner().invoke(cli, [*command, "--output", str(restored), "--yes"])
    assert result.exit_code == 0, result.output
    del before["keys.kdbx"]
    assert contents(restored) == before


class Told:
    """What an app tells while it runs, besides what is on screen."""

    def __init__(self, app: DeskApp) -> None:
        self.app = app
        self.notices: set[str] = set()
        self.workers: set[str] = set()

    def note(self, message: Message) -> None:
        if isinstance(message, Notify):
            self.notices.add(f"{message.notification.title} {message.notification.message}")
        self.workers |= {f"{worker!r} {worker.description}" for worker in self.app.workers}


@on_the_desk
async def make_backup_with_own_passphrase(records: Path, said: dict[str, str]) -> None:
    """Without sheets, and with a first try that fails. ``said`` gets all that the app told."""
    notes = records / "notes.txt"
    app = DeskApp(settings_file=DEFAULT_CONFIG_PATH, clock=quick_clock())
    told = Told(app)
    with chdir(records):
        async with open_desk(app, watch=told.note) as opened:

            def note(when: str) -> None:
                said[f"screen, {when}"] = opened.text
                said[f"tasks, {when}"] = repr(opened.tasks)
                screen = app.screen
                if isinstance(screen, RunScreen):
                    said[f"run, {when}"] = f"{screen.job!r} {screen.ending!r} {opened.result!r}"

            await opened.open_new_backup()
            await opened.mark("notes.txt")
            await opened.press("tab", "left", "left", "left", "p")
            await opened.until(lambda: opened.sees("Your own passphrase"), "the question")
            for _ in range(2):
                await opened.press(*("space" if key == " " else key for key in PASSPHRASE), "enter")
            await opened.until(lambda: opened.sees("your own"), "the passphrase to be taken")
            assert opened.tasks.backup.passphrase == PASSPHRASE
            note("choices")
            await opened.review()
            note("last look")

            content = notes.read_bytes()
            notes.unlink()
            await opened.press("enter")
            await opened.until(lambda: opened.sees("e show the error"), "the failure", timeout=60)
            note("failure")
            await opened.press("e")
            await opened.until(lambda: opened.sees("What the error says"), "the error")
            note("error")
            await opened.press("escape")
            notes.write_bytes(content)
            await opened.until(lambda: opened.sees("Try again", "enter go"), "the second try")

            await opened.click("Try again")
            await opened.until(
                lambda: opened.sees("Your backup is ready", "enter go"), "the result", timeout=120
            )
            note("result")
    said["notices"], said["workers"] = "\n".join(told.notices), "\n".join(told.workers)


def test_a_backup_with_your_own_passphrase_is_restored_and_nothing_tells_the_passphrase(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))
    log = tmp_path / "textual.log"
    monkeypatch.setattr(constants, "LOG_FILE", str(log))
    records, restored = some_records(tmp_path), tmp_path / "restored"
    before = (records / "notes.txt").read_bytes()
    said: dict[str, str] = {}

    make_backup_with_own_passphrase(records, said)

    [backup] = records.glob("backup-*")
    assert not list(backup.glob("shard-*"))
    # Only the recovery guide has the passphrase. That is what it is for.
    others = (path for path in tmp_path.rglob("*") if path.is_file() and path.parent != backup)
    said |= {str(path): path.read_bytes().decode(errors="replace") for path in others}
    assert "RunScreen" in said[str(log)]
    assert "Make the files of the task" in said["workers"]
    assert [where for where, words in said.items() if PASSPHRASE in words] == []

    secret = tmp_path / "secret.txt"
    secret.write_text(PASSPHRASE, encoding="utf-8")
    command = ["restore", "--scan", str(backup / "qr_document.pdf")]
    command += ["--passphrase-file", str(secret), "--output", str(restored), "--yes"]
    result = CliRunner().invoke(cli, command)
    assert result.exit_code == 0, result.output
    assert [path.read_bytes() for path in restored.rglob("*") if path.is_file()] == [before]
