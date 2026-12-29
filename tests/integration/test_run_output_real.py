"""Commands that write files print exactly what they printed before the new frontend.

``run_output_real.txt`` holds the recorded output of a backup, the preview of an update and a
restore, one command after the other. ``run_output_rebuild_and_kit.txt`` holds the runs of
``rebuild`` and ``print-kit``, each in a folder of its own. ``run_output_more_runs.txt`` holds many
more runs of every command but ``rebuild``, refusals too, with what each did to the files. As with
``tests/unit/test_run_output_is_unchanged.py``, do not refresh them to make these tests pass.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Mapping
from importlib.resources import files
from pathlib import Path
from typing import NamedTuple

import pytest
from click.testing import CliRunner
from rich.console import Console

from ethernity.formats.extension_mode import UpdateMode
from ethernity.run import output
from ethernity.run.cli import cli
from tests.support.backups import FILES, PASSPHRASE, small_backup, write_codes, write_scans

RECORDED_OUTPUT = Path(__file__).with_name("run_output_real.txt")
RECORDED_REBUILDS_AND_KITS = Path(__file__).with_name("run_output_rebuild_and_kit.txt")
RECORDED_MORE_RUNS = Path(__file__).with_name("run_output_more_runs.txt")
TERMINAL_WIDTH = 120
WIDE_TERMINAL = 280  # Nothing is cut or wrapped, not even a path from the root of the disk.
HELP_WIDTH = 78  # What Click uses in a terminal of 80 columns or more.
CONTENT = b"a tiny secret\n"

# Every backup, rebuilt backup and update has a new fingerprint. The fixed words are as long as what
# they replace, because the tables are as wide as their longest value.
BACKUP_ID = "id".ljust(16, ".")
FINGERPRINT = "backup-fingerprint".ljust(64, ".")
UPDATE_FINGERPRINT = "update-fingerprint".ljust(64, ".")
REBUILT_ID = "new-id".ljust(16, ".")
REBUILT_FINGERPRINT = "new-fingerprint".ljust(64, ".")
# The many runs work in a folder whose path from the root of the disk is always this long.
FOLDER = "/the/working/folder".ljust(170, ".")

_OLD = "--backup-folder old --passphrase tiny-test-passphrase --output-dir rebuilt"
_SCAN = "--scan old/qr_document.pdf --passphrase tiny-test-passphrase --output-dir rebuilt"
# These pages have no signature, so only the file of the option can give it.
_UNSIGNED = "--scan pages --passphrase-file passphrase.txt --output-dir rebuilt --allow-stale-head"
_SIGNATURE_TEXT = "--auth-text signature-text.txt"
_SIGNATURE_CODES = "--auth-payloads-file signature-codes.txt"
# The fixed words in a command stand for the fingerprint of the old backup, and for that of an
# update which is not among its documents.
REBUILDS = [
    f"rebuild {_OLD} --allow-stale-head --yes",
    f"--quiet rebuild {_OLD} --allow-stale-head --yes",
    f"rebuild {_OLD} --allow-stale-head --qr-chunk-size 384 --yes",
    f"rebuild {_SCAN} --allow-stale-head --yes",
    f"rebuild {_OLD} --expected-head {FINGERPRINT} --yes",
    f"rebuild {_UNSIGNED} {_SIGNATURE_TEXT} --yes",
    f"rebuild {_UNSIGNED} {_SIGNATURE_CODES} --yes",
]
REFUSED_REBUILDS = [
    f"rebuild {_OLD} --expected-head {UPDATE_FINGERPRINT} --yes",
    f"rebuild {_OLD} --scan old/qr_document.pdf --allow-stale-head --yes",
    f"rebuild {_UNSIGNED} {_SIGNATURE_TEXT} {_SIGNATURE_CODES} --yes",
    f"rebuild {_OLD} --yes",
]
KITS = [
    "print-kit --output kit.pdf --yes",
    "print-kit --output kit.pdf --variant scanner --yes",
    "--quiet print-kit --output kit.pdf --yes",
    "print-kit --output kit.pdf --save-html --qr-chunk-size 1024 --yes",
]


def _fingerprint_words(name: str) -> str:
    return f"{name}-fingerprint".ljust(64, ".")


# What the runs below read is made by ``samples``. Each backup and update in it has words of its
# own, so that a mix-up of two shows. What a run makes is "new".
_NEW = "--input secret.txt --passphrase tiny-test-passphrase --output-dir made"
_NEW_FROM = "--passphrase tiny-test-passphrase --output-dir made"
BACKUPS = [
    f"--quiet backup {_NEW} --yes",
    "backup --input secret.txt --output-dir made --yes",
    "backup --input secret.txt --passphrase-words 12 --recovery-count 0 --output-dir made --yes",
    f"backup --input-dir papers --input secret.txt --base-dir . {_NEW_FROM}"
    " --recovery-threshold 3 --recovery-count 5 --signing-key-mode sharded"
    " --signing-key-threshold 1 --signing-key-count 2 --paper LETTER --design archive"
    " --qr-chunk-size 384 --yes",
    f"backup {_NEW} --qr-chunk-size 5000 --yes",
    # There is a backup in this folder already.
    "backup --input secret.txt --passphrase tiny-test-passphrase --output-dir kept --yes",
    # Refused from here on.
    f"backup {_NEW}",
    f"backup --input missing.txt {_NEW_FROM} --yes",
    f"backup --input - {_NEW_FROM} --yes",
    f"backup --input-dir missing {_NEW_FROM} --yes",
    f"backup --input-dir empty {_NEW_FROM} --yes",
    f"backup --input secret.txt --input secret.txt {_NEW_FROM} --yes",
    f"backup {_NEW} --base-dir missing --yes",
    f"backup {_NEW} --base-dir papers --yes",
    f"backup {_NEW} --signing-key-count 2 --yes",
    f"backup {_NEW} --signing-key-threshold 1 --signing-key-count 2 --yes",
    f"backup {_NEW} --signing-key-mode sharded --recovery-count 0 --yes",
    f"backup {_NEW} --signing-key-mode sharded --signing-key-threshold 3 --signing-key-count 2"
    " --yes",
    f"backup {_NEW} --recovery-threshold 4 --recovery-count 3 --yes",
    f"backup {_NEW} --passphrase-words 12 --yes",
    f"backup {_NEW} --design unknown --yes",
    "backup --input secret.txt --passphrase= --output-dir made --yes",
    "backup --input secret.txt --passphrase-file tab.txt --recovery-count 0 --output-dir made"
    " --yes",
    "backup --input secret.txt --passphrase tiny-test-passphrase --output-dir added.txt --yes",
    "backup --input secret.txt --passphrase tiny-test-passphrase --output-dir added.txt/made --yes",
    # How a passphrase is read is the same for every command.
    f"backup {_NEW} --passphrase-file passphrase.txt --yes",
    "backup --input secret.txt --passphrase-file missing.txt --output-dir made --yes",
    "backup --input secret.txt --passphrase-file empty.txt --output-dir made --yes",
    "backup --input secret.txt --passphrase-file two-lines.txt --output-dir made --yes",
    "backup --input - --passphrase-file - --output-dir made --yes",
    f"--config missing.toml backup {_NEW} --yes",
]

_OLD_SCAN = "--scan old --passphrase tiny-test-passphrase"
_WORDS = "--passphrase-file passphrase.txt"
_SIGNED = f"--scan signed {_WORDS}"
_TWO_SHARDS = "--recovery-document shards/shard-1.png --recovery-document shards/shard-2.png"
_OTHER_SHARDS = _TWO_SHARDS.replace("shards/", "other-shards/")
# What a real run of ``add-files`` made for the old backup.
_OLD_AND_UPDATE = f"{_OLD_SCAN} --scan old-update"
RESTORES = [
    f"--quiet restore {_OLD_SCAN} --output restored --yes",
    f"restore {_OLD_SCAN} --expected-head {FINGERPRINT} --output restored --yes",
    f"restore --scan signed {_TWO_SHARDS} --output restored --yes",
    "restore --scan signed --recovery-payloads-file shard-codes.txt --output restored --yes",
    "restore --scan signed --passphrase-file - --output restored --yes",
    f"restore --scan mixed {_WORDS} --output restored --yes",
    f"restore --recovery-text recovery-text.txt {_WORDS} --output restored --yes",
    f"restore --payloads-file codes.txt {_WORDS} --output empty --yes",
    f"restore --scan updated {_WORDS} --output restored --yes",
    f"restore --scan updated {_WORDS} --extension-index 0 --output restored --yes",
    f"restore --scan updated {_WORDS} --extension-index 1 --output restored --yes",
    f"restore --scan updated {_WORDS} --extension-doc-hash {_fingerprint_words('update-1')}"
    " --output restored --yes",
    f"restore {_OLD_AND_UPDATE} --output restored --yes",
    f"restore --scan pages {_WORDS} --allow-unsigned --output restored --yes",
    f"restore --scan pages {_WORDS} {_SIGNATURE_TEXT} --output restored --yes",
    f"restore --scan pages {_WORDS} {_SIGNATURE_CODES} --output restored --yes",
    # Refused from here on.
    f"restore {_SIGNED} --output restored",
    f"restore --scan pages {_WORDS} --output restored --yes",
    f"restore --scan pages {_WORDS} --auth-text other-signature-text.txt --output restored --yes",
    f"restore --scan pages {_WORDS} {_SIGNATURE_TEXT} {_SIGNATURE_CODES} --output restored --yes",
    f"restore --scan updated-pages {_WORDS} --allow-unsigned --output restored --yes",
    f"restore {_OLD_SCAN} --expected-head {UPDATE_FINGERPRINT} --output restored --yes",
    f"restore {_SIGNED} --expected-head abc --output restored --yes",
    "restore --scan signed --passphrase-file wrong.txt --output restored --yes",
    "restore --scan signed --recovery-document shards/shard-1.png --output restored --yes",
    f"restore --scan signed {_OTHER_SHARDS} --output restored --yes",
    "restore --scan signed --recovery-payloads-file key-codes.txt --output restored --yes",
    f"restore {_SIGNED} {_TWO_SHARDS} --output restored --yes",
    "restore --scan mixed --output restored --yes",
    f"restore --scan updated {_WORDS} --extension-index 9 --output restored --yes",
    f"restore --scan updated {_WORDS} --extension-doc-hash {UPDATE_FINGERPRINT}"
    " --output restored --yes",
    f"restore --scan updated {_WORDS} --extension-index 1 --extension-doc-hash"
    f" {_fingerprint_words('update-1')} --output restored --yes",
    f"restore --scan without-update-1 {_WORDS} --output restored --yes",
    f"restore --scan signed --scan other {_WORDS} --output restored --yes",
    f"restore --scan signed/page-1.png {_WORDS} --output restored --yes",
    f"restore --scan missing {_WORDS} --output restored --yes",
    f"restore --scan papers {_WORDS} --output restored --yes",
    f"restore --recovery-text missing.txt {_WORDS} --output restored --yes",
    f"restore --recovery-text added.txt {_WORDS} --output restored --yes",
    f"restore --payloads-file added.txt {_WORDS} --output restored --yes",
    f"restore {_SIGNED} --output taken --yes",
    f"restore {_SIGNED} --output added.txt --yes",
    f"restore {_SIGNED} --output added.txt/restored --yes",
]

_ADDED = "--input added.txt --output-dir update"
_NEWEST = "--allow-stale-head"
UPDATES = [
    f"add-files {_OLD_SCAN} {_ADDED} {_NEWEST} --yes",
    f"--quiet add-files {_OLD_SCAN} {_ADDED} {_NEWEST} --yes",
    f"add-files {_OLD_SCAN} {_ADDED} --expected-head {FINGERPRINT} --yes",
    f"add-files {_SIGNED} {_ADDED} --new-recovery-sheets --recovery-threshold 2"
    f" --recovery-count 3 {_NEWEST} --yes",
    f"add-files {_SIGNED} {_ADDED} --update-mode incremental {_NEWEST} --yes",
    f"add-files --scan updated {_WORDS} {_ADDED} {_NEWEST} --yes",
    f"add-files {_OLD_AND_UPDATE} --input papers/deed.txt --output-dir update {_NEWEST} --yes",
    f"add-files {_SIGNED} --input changed/notes.txt --base-dir changed --output-dir update"
    f" {_NEWEST} --yes",
    f"add-files {_SIGNED} --input-dir papers --base-dir . --paper LETTER --design archive"
    f" --qr-chunk-size 384 --output-dir update {_NEWEST} --yes",
    f"add-files --scan signed {_TWO_SHARDS} {_ADDED} {_NEWEST} --yes",
    f"add-files --payloads-file codes.txt {_WORDS} {_ADDED} {_NEWEST} --yes",
    f"add-files --recovery-text recovery-text.txt {_WORDS} {_ADDED} {_NEWEST} --yes",
    f"add-files --scan pages {_SIGNATURE_TEXT} {_WORDS} {_ADDED} {_NEWEST} --yes",
    f"add-files {_SIGNED} --input added.txt {_NEWEST} --yes",
    f"add-files {_SIGNED} {_ADDED} --qr-chunk-size 5000 {_NEWEST} --yes",
    # A file is where the folder of the shards would be: the update is made, the shards are not.
    f"add-files {_SIGNED} --input added.txt --output-dir half --new-recovery-sheets {_NEWEST}"
    " --yes",
    # Refused from here on.
    f"add-files {_SIGNED} {_ADDED} {_NEWEST}",
    f"add-files {_SIGNED} {_ADDED} --yes",
    f"add-files {_OLD_SCAN} {_ADDED} --expected-head {UPDATE_FINGERPRINT} --yes",
    f"add-files {_SIGNED} {_ADDED} --expected-head abc --yes",
    f"add-files --scan sealed {_WORDS} {_ADDED} {_NEWEST} --yes",
    f"add-files --scan pages {_WORDS} {_ADDED} {_NEWEST} --yes",
    f"add-files --scan pages {_SIGNATURE_TEXT} {_SIGNATURE_CODES} {_WORDS} {_ADDED} {_NEWEST}"
    " --yes",
    f"add-files --scan signed --passphrase-file wrong.txt {_ADDED} {_NEWEST} --yes",
    f"add-files --scan signed --recovery-document shards/shard-1.png {_ADDED} {_NEWEST} --yes",
    f"add-files --scan missing {_WORDS} {_ADDED} {_NEWEST} --yes",
    f"add-files {_SIGNED} --input missing.txt --output-dir update {_NEWEST} --yes",
    f"add-files {_SIGNED} --input same/notes.txt --base-dir same --output-dir update {_NEWEST}"
    " --yes",
    f"add-files {_OLD_AND_UPDATE} {_ADDED} {_NEWEST} --yes",
    f"add-files {_SIGNED} --input legal/will.txt --output-dir update {_NEWEST} --yes",
    f"add-files {_SIGNED} --input-dir legal --base-dir . --output-dir update {_NEWEST} --yes",
    f"add-files {_SIGNED} --input clash/legal --base-dir clash --output-dir update {_NEWEST} --yes",
    f"add-files --scan updated {_WORDS} {_ADDED} --update-mode incremental {_NEWEST} --yes",
    f"add-files {_SIGNED} --input added.txt --output-dir taken {_NEWEST} --yes",
    f"add-files {_SIGNED} --input added.txt --output-dir added.txt/update {_NEWEST} --yes",
    f"add-files {_SIGNED} {_ADDED} --design unknown {_NEWEST} --yes",
]

_PRINTED = f"--output-dir new-shards {_NEWEST}"
REPLACEMENTS = [
    f"replace-recovery-docs {_OLD_SCAN} {_PRINTED} --yes",
    f"--quiet replace-recovery-docs {_OLD_SCAN} {_PRINTED} --yes",
    f"replace-recovery-docs {_OLD_SCAN} --output-dir new-shards --expected-head {FINGERPRINT}"
    " --yes",
    f"replace-recovery-docs {_SIGNED} --signing-key-threshold 1 --signing-key-count 2"
    f" --recovery-threshold 3 --recovery-count 5 --paper LETTER --design archive {_PRINTED} --yes",
    f"replace-recovery-docs {_SIGNED} --no-passphrase-recovery --signing-key-recovery {_PRINTED}"
    " --yes",
    f"replace-recovery-docs --scan signed {_TWO_SHARDS} --passphrase-replacement-count 1"
    f" {_PRINTED} --yes",
    f"replace-recovery-docs {_SIGNED} --signing-key-replacement-count 1"
    f" --signing-key-payloads-file key-codes.txt {_PRINTED} --yes",
    f"replace-recovery-docs --scan sealed {_WORDS} --signing-key-payloads-file"
    f" sealed-key-codes.txt {_PRINTED} --yes",
    f"replace-recovery-docs --scan updated {_WORDS} {_PRINTED} --yes",
    f"replace-recovery-docs --recovery-text recovery-text.txt {_WORDS} {_PRINTED} --yes",
    "replace-recovery-docs --payloads-file codes.txt --recovery-payloads-file shard-codes.txt"
    f" {_PRINTED} --yes",
    # Refused from here on.
    f"replace-recovery-docs {_SIGNED} {_PRINTED}",
    f"replace-recovery-docs {_SIGNED} --output-dir new-shards --yes",
    f"replace-recovery-docs --payloads-file updated-codes.txt {_WORDS} --output-dir new-shards"
    " --yes",
    f"replace-recovery-docs {_OLD_SCAN} --output-dir new-shards --expected-head"
    f" {UPDATE_FINGERPRINT} --yes",
    f"replace-recovery-docs --scan sealed {_WORDS} {_PRINTED} --yes",
    f"replace-recovery-docs --scan sealed {_WORDS} --signing-key-payloads-file key-codes.txt"
    f" {_PRINTED} --yes",
    f"replace-recovery-docs --scan sealed {_WORDS} --signing-key-payloads-file"
    f" sealed-key-code-1.txt {_PRINTED} --yes",
    f"replace-recovery-docs --scan pages {_WORDS} {_PRINTED} --yes",
    f"replace-recovery-docs --scan signed --passphrase-file wrong.txt {_PRINTED} --yes",
    f"replace-recovery-docs --scan signed --recovery-document shards/shard-1.png {_PRINTED} --yes",
    f"replace-recovery-docs --scan missing {_WORDS} {_PRINTED} --yes",
    f"replace-recovery-docs {_SIGNED} --recovery-document shards/shard-1.png"
    f" --passphrase-replacement-count 1 {_PRINTED} --yes",
    f"replace-recovery-docs --scan signed {_TWO_SHARDS} --passphrase-replacement-count 2"
    f" {_PRINTED} --yes",
    f"replace-recovery-docs {_SIGNED} --passphrase-replacement-count 1 {_PRINTED} --yes",
    f"replace-recovery-docs {_SIGNED} --signing-key-replacement-count 1 {_PRINTED} --yes",
    f"replace-recovery-docs {_SIGNED} --no-passphrase-recovery {_PRINTED} --yes",
    f"replace-recovery-docs --scan signed {_TWO_SHARDS} --no-passphrase-recovery"
    f" --signing-key-recovery --passphrase-replacement-count 1 {_PRINTED} --yes",
    f"replace-recovery-docs {_SIGNED} --signing-key-count 2 {_PRINTED} --yes",
    f"replace-recovery-docs {_SIGNED} --signing-key-threshold 3 --signing-key-count 2"
    f" {_PRINTED} --yes",
    f"replace-recovery-docs {_SIGNED} --recovery-threshold 4 --recovery-count 3 {_PRINTED} --yes",
    f"replace-recovery-docs {_SIGNED} --design unknown {_PRINTED} --yes",
    f"replace-recovery-docs {_SIGNED} {_NEWEST} --yes",
    f"replace-recovery-docs {_SIGNED} --output-dir taken {_NEWEST} --yes",
    f"replace-recovery-docs {_SIGNED} --output-dir added.txt/new-shards {_NEWEST} --yes",
]

MORE_KITS = [
    "print-kit --yes",
    "print-kit --output old-kit.pdf --yes",
    "print-kit --output old-web.pdf --save-html --yes",
    "print-kit --output new/kit.pdf --paper LETTER --design archive --yes",
    # Refused from here on.
    "print-kit --output kit.pdf",
    "print-kit --output kit-folder.pdf --yes",
    "print-kit --output added.txt/kit.pdf --yes",
    "print-kit --output web.pdf --save-html --yes",
    "print-kit --output kit.pdf --qr-chunk-size 5000 --yes",
    "print-kit --output kit.pdf --design unknown --yes",
]
MORE_RUNS = [*BACKUPS, *RESTORES, *UPDATES, *REPLACEMENTS, *MORE_KITS]


class RunSession:
    """Runs commands one after the other and keeps what they print. Stdin holds a passphrase."""

    def __init__(self) -> None:
        self.printed = ""

    def run(self, command: str) -> None:
        result = CliRunner().invoke(
            cli,
            command.split(),
            prog_name="ethernity run",
            input=PASSPHRASE,
            terminal_width=HELP_WIDTH,
        )
        if not isinstance(result.exception, SystemExit | None):
            raise AssertionError(f"{command} crashed") from result.exception
        self.printed += (
            f"$ ethernity run {command}\n{result.stdout}"
            f"--- errors\n{result.stderr}--- exit {result.exit_code}\n"
        )

    def printed_with_fixed_words(self, backup_id: str, rebuilt_id: str | None = None) -> str:
        text = _name_backup(self.printed, backup_id, BACKUP_ID, FINGERPRINT)
        if rebuilt_id is not None:
            text = _name_backup(text, rebuilt_id, REBUILT_ID, REBUILT_FINGERPRINT)
        text = re.sub(r"\b[0-9a-f]{64}\b", UPDATE_FINGERPRINT, text)
        return text.replace("\\", "/")


def _name_backup(text: str, backup_id: str, id_words: str, fingerprint_words: str) -> str:
    """Put fixed words for one backup. Its fingerprint begins with its id."""

    text = re.sub(rf"\b{backup_id}[0-9a-f]{{48}}\b", fingerprint_words, text)
    return text.replace(backup_id, id_words)


def _work_in(folder: Path, monkeypatch: pytest.MonkeyPatch, width: int = TERMINAL_WIDTH) -> None:
    """Run in this folder, with a plain terminal of a fixed width."""

    monkeypatch.chdir(folder)
    terminal = Console(width=width, force_terminal=False, legacy_windows=False)
    monkeypatch.setattr(output, "console", terminal)


@pytest.fixture
def working_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Run in a new folder, with built-in settings and a plain terminal of a fixed width."""

    folder = tmp_path / "work"
    folder.mkdir()
    _work_in(folder, monkeypatch)
    return folder


@pytest.fixture
def folder_with_a_long_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Run in a new folder whose path is as long as ``FOLDER``. It is the home of the user too.

    A path in the home of the user is shown from there, so the place of the home must not change.
    """

    short = tmp_path.resolve()
    folder = short / "w".ljust(len(FOLDER) - len(f"{short}/"), "w")
    assert len(str(folder)) == len(FOLDER), f"The path of {short} is too long"
    folder.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(folder))
    _work_in(folder, monkeypatch, WIDE_TERMINAL)
    return folder


class ToRebuild(NamedTuple):
    """A folder with what the rebuilds read, and the fingerprint of the backup in ``old``."""

    folder: Path
    fingerprint: str


@pytest.fixture(scope="module")
def to_rebuild(tmp_path_factory: pytest.TempPathFactory) -> ToRebuild:
    """Make a real backup with shards, and the pages of a small one apart from their signature."""

    folder = tmp_path_factory.mktemp("to-rebuild")
    (folder / "secret.txt").write_bytes(CONTENT)
    session = RunSession()
    with pytest.MonkeyPatch.context() as patch:
        _work_in(folder, patch)
        session.run("backup --input secret.txt --passphrase tiny-test-passphrase --yes")
    assert session.printed.endswith("--- exit 0\n"), session.printed
    [backup] = folder.glob("backup-*")
    [fingerprint] = re.findall(r"\b[0-9a-f]{64}\b", session.printed)
    assert backup.name == f"backup-{fingerprint[:16]}"
    # Under one name for every run, so that a command is the key of its record.
    backup.rename(folder / "old")

    unsigned = small_backup().original
    write_scans(folder / "pages", page=unsigned.pages)
    write_codes(folder / "signature-codes.txt", [unsigned.signature])
    signature_text = unsigned.text[unsigned.text.index("=== AUTH FRAME") :]
    (folder / "signature-text.txt").write_text(signature_text, encoding="utf-8")
    (folder / "passphrase.txt").write_text(PASSPHRASE, encoding="utf-8")
    return ToRebuild(folder, fingerprint)


class Samples(NamedTuple):
    """A folder with what the many runs read, and the fingerprints of its backups by their name."""

    folder: Path
    fingerprints: Mapping[str, str]


@pytest.fixture(scope="module")
def samples(to_rebuild: ToRebuild, tmp_path_factory: pytest.TempPathFactory) -> Samples:
    """Add small backups to the real one, with their shards and codes, and files to back up."""

    folder = tmp_path_factory.mktemp("samples")
    shutil.copytree(to_rebuild.folder, folder, dirs_exist_ok=True)
    signed, sealed = small_backup(), small_backup(sealed=True)
    updated, other = small_backup(updates=2), small_backup(seed=b"o" * 32)
    with_gap = small_backup(updates=2, mode=UpdateMode.INCREMENTAL)
    write_scans(folder / "signed", page=signed.signed)
    write_scans(folder / "sealed", page=sealed.signed)
    write_scans(folder / "updated", page=updated.signed)
    write_scans(folder / "updated-pages", page=[p for d in updated.documents for p in d.pages])
    write_scans(folder / "other", page=other.signed)
    write_scans(
        folder / "without-update-1",
        page=[*with_gap.original.signed, *with_gap.updates[1].signed],
    )
    write_codes(folder / "codes.txt", signed.signed)
    write_codes(folder / "updated-codes.txt", updated.signed)

    shards, key_shards = signed.sheets(), signed.signing_sheets(total=3)
    sealed_key_shards = sealed.signing_sheets()
    write_scans(folder / "shards", shard=shards)
    write_scans(folder / "other-shards", shard=other.sheets())
    write_scans(folder / "mixed", page=signed.signed, shard=shards)
    write_codes(folder / "shard-codes.txt", shards)
    # One of the three is lost.
    write_codes(folder / "key-codes.txt", key_shards[:2])
    write_codes(folder / "sealed-key-codes.txt", sealed_key_shards)
    write_codes(folder / "sealed-key-code-1.txt", sealed_key_shards[:1])

    other_text = other.original.text
    texts = {
        "recovery-text.txt": signed.original.text,
        "other-signature-text.txt": other_text[other_text.index("=== AUTH FRAME") :],
        "wrong.txt": "not the passphrase",
        "empty.txt": "",
        "two-lines.txt": "one\ntwo\n",
        "tab.txt": "a\ttab",
        "added.txt": "a later secret\n",
        "papers/deed.txt": "A house by the sea",
        "papers/letters/will.txt": "To everyone",
        "same/notes.txt": FILES["notes.txt"].decode(),
        "changed/notes.txt": "Other notes",
        "legal/will.txt": "To my brother",
        "clash/legal": "A file where the backup has a folder",
        "taken/keep.txt": "keep",
        "half-recovery-sheets": "A file where a folder of shards would be",
        "old-kit.pdf": "an old kit",
        "old-web.pdf": "an old kit",
        "old-web.html": "an old kit",
    }
    for name, text in texts.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(text.encode())
    shutil.copytree(folder / "old", folder / "kept" / f"backup-{to_rebuild.fingerprint[:16]}")
    session = RunSession()
    with pytest.MonkeyPatch.context() as patch:
        _work_in(folder, patch)
        session.run(
            f"add-files {_OLD_SCAN} --input added.txt --output-dir old-update {_NEWEST} --yes"
        )
    assert session.printed.endswith("--- exit 0\n"), session.printed
    [old_update] = set(re.findall(r"\b[0-9a-f]{64}\b", session.printed)) - {to_rebuild.fingerprint}

    # A file is only the same as in the backup when it is as old as well.
    os.utime(folder / "same" / "notes.txt", (1, 1))
    for name in ("empty", "kit-folder.pdf", "web.html"):
        (folder / name).mkdir()

    fingerprints = {
        "backup": to_rebuild.fingerprint,
        "old-update": old_update,
        "small": signed.original.fingerprint,
        "update-1": updated.updates[0].fingerprint,
        "update-2": updated.updates[1].fingerprint,
        "sealed": sealed.original.fingerprint,
        "other": other.original.fingerprint,
        "gap": with_gap.updates[1].fingerprint,
        "update": "0" * 64,
    }
    return Samples(folder, fingerprints)


def _recorded(record: Path) -> dict[str, str]:
    """Return the record of each run by its command, which is also its first line."""

    text = record.read_text(encoding="utf-8")
    entries = re.split(r"^(?=\$ ethernity run )", text, flags=re.MULTILINE)[1:]
    return {entry.split("\n", 1)[0].removeprefix("$ ethernity run "): entry for entry in entries}


def _run_rebuild(command: str, source: ToRebuild, folder: Path) -> tuple[str, list[Path]]:
    """Return what a rebuild prints, with fixed words, and the backups that it made."""

    shutil.copytree(source.folder, folder, dirs_exist_ok=True)
    session = RunSession()
    session.run(
        command.replace(UPDATE_FINGERPRINT, "0" * 64).replace(FINGERPRINT, source.fingerprint)
    )
    made = list((folder / "rebuilt").glob("*"))
    rebuilt_id = made[0].name.removeprefix("backup-") if made else None
    return session.printed_with_fixed_words(source.fingerprint[:16], rebuilt_id), made


def _run_kit(command: str) -> str:
    """Return what a kit prints, without the numbers that change with every build of the kit."""

    printed = _run(command)
    kit = "recovery_kit.scanner" if "scanner" in command else "recovery_kit"
    built = files("ethernity.resources").joinpath("kit", f"{kit}.bundle.html").read_bytes()
    numbers = rf"\b\d+ QR codes from {len(built)} bytes"
    return re.sub(numbers, "N QR codes from SIZE bytes", printed)


def _run_one_of_many(command: str, samples: Samples, folder: Path) -> str:
    """Return what a run prints and what it did to the files, with fixed words."""

    shutil.copytree(samples.folder, folder, dirs_exist_ok=True)
    before = _files_in(folder)
    typed = command
    for name, fingerprint in samples.fingerprints.items():
        typed = typed.replace(_fingerprint_words(name), fingerprint)
    printed = _run_kit(typed) if "print-kit" in typed else _run(typed)

    text = f"{printed}--- files\n{_file_changes(before, _files_in(folder))}".replace("\\", "/")
    text = text.replace(folder.as_posix(), FOLDER)
    for name, fingerprint in samples.fingerprints.items():
        text = _name_sample(text, name, fingerprint)
    made = set(re.findall(r"\b[0-9a-f]{64}\b", text))
    assert len(made) <= 1, f"More than one unknown fingerprint in {text}"
    for fingerprint in made:
        text = _name_sample(text, "new", fingerprint)
    assert not re.search(r"\b[0-9a-f]{16}\b", text), f"An unknown id in {text}"
    return text


def _run(command: str) -> str:
    session = RunSession()
    session.run(command)
    return session.printed


def _name_sample(text: str, name: str, fingerprint: str) -> str:
    return _name_backup(
        text, fingerprint[:16], f"{name}-id".ljust(16, "."), _fingerprint_words(name)
    )


def _files_in(folder: Path) -> dict[str, bytes | None]:
    """Return what is in each file, by its path. The folders are there too, with None."""

    return {
        path.relative_to(folder).as_posix(): path.read_bytes() if path.is_file() else None
        for path in folder.rglob("*")
    }


def _file_changes(before: Mapping[str, bytes | None], after: Mapping[str, bytes | None]) -> str:
    """Return a line for each file that a run made, changed or took away.

    A new folder only has a line when there is nothing in it.
    """

    filled = {path.rpartition("/")[0] for path in after}
    made = [f"made {path}" for path in after.keys() - before.keys() - filled]
    changed = [f"changed {path}" for path in before.keys() & after if before[path] != after[path]]
    gone = [f"gone {path}" for path in before.keys() - after.keys()]
    return "".join(f"{line}\n" for line in sorted([*made, *changed, *gone]))


def test_backup_update_preview_and_restore_print_what_was_recorded(working_folder: Path) -> None:
    (working_folder / "secret.txt").write_bytes(CONTENT)
    (working_folder / "added.txt").write_bytes(b"a later secret\n")
    session = RunSession()

    session.run("backup --input secret.txt --passphrase tiny-test-passphrase --yes")
    assert session.printed.endswith("--- exit 0\n"), session.printed
    [backup] = working_folder.glob("backup-*")
    opened = f"--scan {backup.name} --passphrase tiny-test-passphrase"
    # The preview of an update opens the backup, so only here can it show an update that is ready.
    session.run(
        f"add-files {opened} --input added.txt --output-dir update --allow-stale-head --preview"
    )
    session.run(f"restore {opened} --output restored --yes")

    printed = session.printed_with_fixed_words(backup.name.removeprefix("backup-"))
    assert printed == RECORDED_OUTPUT.read_text(encoding="utf-8")
    assert (working_folder / "restored" / "secret.txt").read_bytes() == CONTENT


@pytest.mark.parametrize("command", REBUILDS)
def test_a_rebuild_prints_what_was_recorded(
    command: str, to_rebuild: ToRebuild, working_folder: Path
) -> None:
    printed, made = _run_rebuild(command, to_rebuild, working_folder)

    assert printed == _recorded(RECORDED_REBUILDS_AND_KITS)[command]
    assert len(made) == 1


@pytest.mark.parametrize("command", REFUSED_REBUILDS)
def test_a_refused_rebuild_prints_what_was_recorded_and_makes_nothing(
    command: str, to_rebuild: ToRebuild, working_folder: Path
) -> None:
    printed, made = _run_rebuild(command, to_rebuild, working_folder)

    assert printed == _recorded(RECORDED_REBUILDS_AND_KITS)[command]
    assert made == []


@pytest.mark.parametrize("command", KITS)
def test_a_kit_prints_what_was_recorded(command: str, working_folder: Path) -> None:
    assert _run_kit(command) == _recorded(RECORDED_REBUILDS_AND_KITS)[command]
    assert (working_folder / "kit.pdf").is_file()


def test_every_recorded_rebuild_and_kit_is_run() -> None:
    assert list(_recorded(RECORDED_REBUILDS_AND_KITS)) == [*REBUILDS, *REFUSED_REBUILDS, *KITS]


@pytest.mark.parametrize("command", MORE_RUNS)
def test_a_run_prints_and_writes_what_was_recorded(
    command: str, samples: Samples, folder_with_a_long_path: Path
) -> None:
    printed = _run_one_of_many(command, samples, folder_with_a_long_path)

    assert printed == _recorded(RECORDED_MORE_RUNS)[command]


def test_every_recorded_run_of_the_many_is_run() -> None:
    assert list(_recorded(RECORDED_MORE_RUNS)) == MORE_RUNS
