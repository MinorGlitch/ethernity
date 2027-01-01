"""Commands that write files print exactly what they printed before the new frontend.

``run_output_real.txt`` holds the recorded output of a backup, the preview of an update and a
restore, one command after the other. ``run_output_rebuild_and_kit.txt`` holds the runs of
``rebuild`` and ``print-kit``, each in a folder of its own. ``run_output_more_runs.txt`` holds many
more runs of every command but ``rebuild``, refusals too, with what each did to the files, and what
is in the files: the words of a restored file, and of a PDF its paper, its design and its codes. As
with the unit command transcript, never refresh them to make a test pass.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import sys
from collections import Counter
from collections.abc import Iterable, Mapping
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import NamedTuple

import pytest
import zxingcpp
from click.testing import CliRunner
from PIL import Image
from pypdf import PageObject, PdfReader
from rich.console import Console

from ethernity.crypto.sharding import ShardPayload, decode_shard_payload, recover_passphrase
from ethernity.encoding.framing import Frame, FrameType, decode_frame
from ethernity.formats.extension_mode import UpdateMode
from ethernity.qr import scan as qr_scan
from ethernity.run import output
from ethernity.run.cli import cli
from tests.support.backups import FILES, PASSPHRASE, small_backup, write_codes, write_scans

RECORDED_OUTPUT = Path(__file__).with_name("run_output_real.txt")
TERMINAL_WIDTH = 120
WIDE_TERMINAL = 280  # Nothing is cut or wrapped, not even a path from the root of the disk.
PAPERS = {(420, 595): "A5", (595, 842): "A4", (612, 792): "LETTER"}  # In points.
PAGES_OF_A_BACKUP = ("qr_document", "recovery_document", "shard-", "signing-key-shard-")
CODES = {FrameType.MAIN_DOCUMENT: "code", FrameType.AUTH: "signature"}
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


def _recorded(filename: str) -> dict[str, str]:
    """The first line of each transcript entry is the command to run."""
    text = Path(__file__).with_name(filename).read_text(encoding="utf-8")
    entries = re.split(r"^(?=\$ ethernity run )", text, flags=re.MULTILINE)[1:]
    records = {
        entry.partition("\n")[0].removeprefix("$ ethernity run "): entry for entry in entries
    }
    assert len(records) == len(entries), f"Duplicate recorded command in {filename}"
    return records


MORE_RUNS = _recorded("run_output_more_runs.txt")
THREE_OF_FIVE = [cmd for cmd in MORE_RUNS if "--recovery-threshold 3 --recovery-count 5" in cmd]
REBUILDS_AND_KITS = _recorded("run_output_rebuild_and_kit.txt")
KITS = [cmd for cmd in REBUILDS_AND_KITS if "print-kit" in cmd.split()]
REBUILDS = [
    cmd
    for cmd, text in REBUILDS_AND_KITS.items()
    if "rebuild" in cmd.split() and text.endswith("--- exit 0\n")
]
REFUSED_REBUILDS = [
    cmd
    for cmd, text in REBUILDS_AND_KITS.items()
    if "rebuild" in cmd.split() and text.endswith("--- exit 1\n")
]


def _fingerprint_words(name: str) -> str:
    return f"{name}-fingerprint".ljust(64, ".")


# The settings that are not the built-in ones, for the runs with ``--config saved.toml``.
SAVED_SETTINGS = """\
[render]
style = "archive"
[page]
size = "LETTER"
[qr]
chunk_size = 300
[defaults.backup]
base_dir = "papers"
output_dir = "saved-backups"
shard_threshold = 3
shard_count = 5
signing_key_mode = "sharded"
signing_key_shard_threshold = 1
signing_key_shard_count = 2
qr_payload_codec = "raw"
[defaults.add_files]
base_dir = "papers"
qr_payload_codec = "raw"
[defaults.recover]
output = "saved-restored"
"""
LINKS = {"link.txt": "secret.txt", "link-text.txt": "recovery-text.txt", "link-folder": "papers"}


def _run(command: str) -> str:
    """Capture a command exactly as in the transcript. Stdin holds a passphrase."""
    args = command.split()
    result = CliRunner(catch_exceptions=False).invoke(
        cli,
        args,
        prog_name="ethernity run",
        input=PASSPHRASE,
        terminal_width=HELP_WIDTH,
    )
    printed = (
        f"$ ethernity run {command}\n{result.stdout}"
        f"--- errors\n{result.stderr}--- exit {result.exit_code}\n"
    )
    if "print-kit" in args and result.exit_code == 0:
        kit = "recovery_kit.scanner" if "scanner" in args else "recovery_kit"
        built = files("ethernity.resources").joinpath("kit", f"{kit}.bundle.html").read_bytes()
        pdf = Path(
            args[args.index("--output") + 1] if "--output" in args else "recovery_kit_qr.pdf"
        )
        if "--save-html" in args:
            assert pdf.with_suffix(".html").read_bytes() == built
        # Counts vary between builds. Check them against the printed codes before normalizing.
        count = sum(1 for _ in _codes_in(PdfReader(pdf).pages))
        assert count > 0
        numbers = f"{count} QR codes from {len(built)} bytes"
        assert numbers in printed
        printed = printed.replace(numbers, "N QR codes from SIZE bytes")
    return printed


def _fixed_words(text: str, backup_id: str, rebuilt_id: str | None = None) -> str:
    text = _name_backup(text, backup_id, BACKUP_ID, FINGERPRINT)
    if rebuilt_id is not None:
        text = _name_backup(text, rebuilt_id, REBUILT_ID, REBUILT_FINGERPRINT)
    return re.sub(r"\b[0-9a-f]{64}\b", UPDATE_FINGERPRINT, text).replace("\\", "/")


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
def transcript_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Run in a new folder whose path is as long as ``FOLDER``. It is the home of the user too.

    A path in the home of the user is shown from there, so the place of the home must not change.
    """

    if sys.platform == "win32":
        # Only the shard round trips run here, without the POSIX transcript comparison.
        _work_in(tmp_path, monkeypatch)
        return tmp_path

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
    printed: str


@pytest.fixture(scope="module")
def to_rebuild(tmp_path_factory: pytest.TempPathFactory) -> ToRebuild:
    """Make a real backup with shards, and the pages of a small one apart from their signature."""

    folder = tmp_path_factory.mktemp("to-rebuild")
    (folder / "secret.txt").write_bytes(CONTENT)
    with pytest.MonkeyPatch.context() as patch:
        _work_in(folder, patch)
        printed = _run("backup --input secret.txt --passphrase tiny-test-passphrase --yes")
    assert printed.endswith("--- exit 0\n"), printed
    [backup] = folder.glob("backup-*")
    [fingerprint] = re.findall(r"\b[0-9a-f]{64}\b", printed)
    assert backup.name == f"backup-{fingerprint[:16]}"
    # Under one name for every run, so that a command is the key of its record.
    backup.rename(folder / "old")

    _unsigned_pages(folder)
    return ToRebuild(folder, fingerprint, printed)


def _unsigned_pages(folder: Path) -> None:
    unsigned = small_backup().original
    write_scans(folder / "pages", page=unsigned.pages)
    write_codes(folder / "signature-codes.txt", [unsigned.signature])
    signature_text = unsigned.text[unsigned.text.index("=== AUTH FRAME") :]
    (folder / "signature-text.txt").write_text(signature_text, encoding="utf-8")
    (folder / "passphrase.txt").write_text(PASSPHRASE, encoding="utf-8")


class Samples(NamedTuple):
    """A folder with what the many runs read, and the fingerprints of its backups by their name."""

    folder: Path
    fingerprints: Mapping[str, str]

    def copy_inputs(self, command: str, folder: Path) -> set[str]:
        """Isolate a run with just its inputs and existing output conflicts."""
        names = {word.partition("/")[0] for word in command.split()}
        # Sidecars can block a write even when only the primary output was named.
        names.update(("half-recovery-sheets", "old-web.html", "web.html"))
        for link, target in LINKS.items():
            if link in names:
                names.add(target)
                (folder / link).symlink_to(target)
        for source in self.folder.iterdir():
            if source.name in names:
                if source.is_dir():
                    shutil.copytree(source, folder / source.name)
                else:
                    shutil.copy2(source, folder)
        return names


@pytest.fixture(scope="module")
def samples(tmp_path_factory: pytest.TempPathFactory) -> Samples:
    """The small scan and text inputs do not need a real backup or an update."""

    folder = tmp_path_factory.mktemp("samples")
    (folder / "secret.txt").write_bytes(CONTENT)
    _unsigned_pages(folder)
    signed, sealed = small_backup(), small_backup(sealed=True)
    updated, other = small_backup(updates=2), small_backup(seed=b"o" * 32)
    with_gap = small_backup(updates=2, mode=UpdateMode.INCREMENTAL)
    write_scans(folder / "signed", page=signed.signed)
    write_scans(folder / "sealed", page=sealed.signed)
    write_scans(folder / "updated", page=updated.signed)
    write_scans(folder / "updated-pages", page=[p for d in updated.documents for p in d.pages])
    write_scans(folder / "other", page=other.signed)
    write_scans(
        folder / "incremental", page=[*with_gap.original.signed, *with_gap.updates[0].signed]
    )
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
    write_codes(folder / "key-code-1.txt", key_shards[:1])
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
        "broken.pdf": "%PDF-1.4 and no more",
        "saved.toml": SAVED_SETTINGS,
        "broken.toml": "[page",
    }
    for name, text in texts.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(text.encode())
    (folder / "not-utf-8.txt").write_bytes(b"\xff\xfe")
    Image.new("RGB", (200, 200), "white").save(folder / "blank.png")
    # A file is only the same as in the backup when it is as old as well.
    os.utime(folder / "same" / "notes.txt", (1, 1))
    for name in ("empty", "kit-folder.pdf", "web.html"):
        (folder / name).mkdir()

    fingerprints = {
        "small": signed.original.fingerprint,
        "update-1": updated.updates[0].fingerprint,
        "update-2": updated.updates[1].fingerprint,
        "sealed": sealed.original.fingerprint,
        "other": other.original.fingerprint,
        "incremental-1": with_gap.updates[0].fingerprint,
        "gap": with_gap.updates[1].fingerprint,
        "update": "0" * 64,
    }
    return Samples(folder, fingerprints)


@pytest.fixture(scope="module")
def printed_update(
    samples: Samples, to_rebuild: ToRebuild, tmp_path_factory: pytest.TempPathFactory
) -> Samples:
    folder = tmp_path_factory.mktemp("printed-update")
    shutil.copytree(to_rebuild.folder / "old", folder / "old")
    # An unchanged file must have the recorded timestamp as well as the same contents.
    shutil.copy2(samples.folder / "added.txt", folder)
    with pytest.MonkeyPatch.context() as patch:
        _work_in(folder, patch)
        printed = _run(
            "add-files --scan old --passphrase tiny-test-passphrase --input added.txt "
            "--output-dir old-update --allow-stale-head --yes"
        )
    assert printed.endswith("--- exit 0\n"), printed
    [old_update] = set(re.findall(r"\b[0-9a-f]{64}\b", printed)) - {to_rebuild.fingerprint}

    return Samples(folder, {"old-update": old_update})


def _run_rebuild(command: str, source: ToRebuild, folder: Path) -> tuple[str, list[Path]]:
    """Return what a rebuild prints, with fixed words, and the backups that it made."""

    shutil.copytree(source.folder, folder, dirs_exist_ok=True)
    printed = _run(
        command.replace(UPDATE_FINGERPRINT, "0" * 64).replace(FINGERPRINT, source.fingerprint)
    )
    made = list((folder / "rebuilt").glob("*"))
    rebuilt_id = made[0].name.removeprefix("backup-") if made else None
    return _fixed_words(printed, source.fingerprint[:16], rebuilt_id), made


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
    """Return a line for each file that a run made, changed or took away, with what is in it now.

    A new folder only has a line when there is nothing in it.
    """

    filled = {path.rpartition("/")[0] for path in after}
    made = after.keys() - before.keys() - filled
    changed = {path for path in before.keys() & after if before[path] != after[path]}
    lines = [f"made {path}{_content(path, after[path])}" for path in made]
    lines += [f"changed {path}{_content(path, after[path])}" for path in changed]
    lines += [f"gone {path}" for path in before.keys() - after.keys()]
    return "".join(f"{line}\n" for line in sorted(lines))


def _content(path: str, data: bytes | None) -> str:
    """Say what is in a file, but for the web page of the kit, which changes with every build."""

    if data is None or path.endswith(".html"):
        return ""
    return f": {_pdf_facts(path, data) if data.startswith(b'%PDF') else ascii(data.decode())}"


def _pdf_facts(path: str, data: bytes) -> str:
    """Return the paper and the design of a PDF, and what the codes of a backup hold.

    How many pages and codes a kit has changes with every build of the kit.
    """

    pages = PdfReader(io.BytesIO(data)).pages
    [size] = {(round(page.mediabox.width), round(page.mediabox.height)) for page in pages}
    facts = [PAPERS[size], _design_of(pages)]
    if Path(path).name.startswith(PAGES_OF_A_BACKUP):
        frames = _frames_in(pages)
        kinds = [frame.frame_type for frame in frames]
        facts += [
            _count(len(pages), "page"),
            *(_count(kinds.count(kind), word) for kind, word in CODES.items() if kind in kinds),
            *(
                f"{shard.key_type} shard {shard.share_index}, needs {shard.threshold} of"
                f" {shard.share_count}"
                for shard in _shards_in(frames)
            ),
        ]
    return ", ".join(facts)


def _count(number: int, word: str) -> str:
    return f"{number} {word}{'' if number == 1 else 's'}"


def _design_of(pages: Iterable[PageObject]) -> str:
    """Name the design of these pages by their colors: no other design has all of them.

    Small paper has some colors that are the same in every design.
    """

    streams = []
    for page in pages:
        content = page.get_contents()
        assert content is not None, "A printed page has no content"
        streams.append(content.get_data().decode("latin-1"))
    drawn = "".join(streams)
    used = {
        "#" + "".join(f"{round(float(part) * 255):02x}" for part in color)
        for color in re.findall(r"([\d.]+) ([\d.]+) ([\d.]+) rg", drawn)
    }
    designs = dict(_colors_of_designs())
    own = used - designs.pop("_shared")
    [design] = [name for name, colors in designs.items() if own <= colors]
    return design


@cache
def _colors_of_designs() -> dict[str, set[str]]:
    """Return the colors that the settings of each design name, and those of ``_shared``."""

    colors: dict[str, set[str]] = {}
    for folder in files("ethernity.resources").joinpath("designs").iterdir():
        if folder.is_dir():
            texts = [
                file.read_text("utf-8") for file in folder.iterdir() if file.name.endswith(".json")
            ]
            colors[folder.name] = set(re.findall(r"#[0-9a-f]{6}\b", "".join(texts).lower()))
    return colors


def _codes_in(pages: Iterable[PageObject]) -> Iterable[bytes]:
    qr = zxingcpp.BarcodeFormats(zxingcpp.BarcodeFormat.QRCode)
    for page in pages:
        for image in page.images:
            for code in zxingcpp.read_barcodes(image.image, qr):
                yield code.bytes


def _frames_in(pages: Iterable[PageObject]) -> list[Frame]:
    return [decode_frame(data) for data in _codes_in(pages)]


def _shards_in(frames: Iterable[Frame]) -> list[ShardPayload]:
    return [
        decode_shard_payload(frame.data)
        for frame in frames
        if frame.frame_type == FrameType.KEY_DOCUMENT
    ]


def _shards_of(pdfs: Iterable[Path]) -> list[ShardPayload]:
    return [shard for pdf in pdfs for shard in _shards_in(_frames_in(PdfReader(pdf).pages))]


def test_backup_update_preview_and_restore_print_what_was_recorded(
    working_folder: Path, to_rebuild: ToRebuild
) -> None:
    # Continue the recorded session with a private copy of the real backup.
    backup_id = to_rebuild.fingerprint[:16]
    backup = working_folder / f"backup-{backup_id}"
    shutil.copytree(to_rebuild.folder / "old", backup)
    (working_folder / "secret.txt").write_bytes(CONTENT)
    (working_folder / "added.txt").write_bytes(b"a later secret\n")
    opened = f"--scan {backup.name} --passphrase tiny-test-passphrase"
    preview = _run(
        f"add-files {opened} --input added.txt --output-dir update --allow-stale-head --preview"
    )
    restore = _run(f"restore {opened} --output restored --yes")
    printed = _fixed_words(to_rebuild.printed + preview + restore, backup_id)
    assert printed == RECORDED_OUTPUT.read_text(encoding="utf-8")
    assert (working_folder / "restored" / "secret.txt").read_bytes() == CONTENT


def test_rebuild_requires_separate_permission_to_print_the_passphrase(
    working_folder: Path,
) -> None:
    class Terminal(io.BytesIO):
        def isatty(self) -> bool:
            return True

    write_scans(working_folder / "pages", page=small_backup(sealed=True).signed)
    command = [
        "rebuild",
        "--scan",
        "pages",
        "--passphrase",
        PASSPHRASE,
        "--output-dir",
        "rebuilt",
        "--allow-stale-head",
        "--yes",
    ]
    runner = CliRunner(catch_exceptions=False)
    piped = runner.invoke(cli, command, input="y\n")
    assert piped.exit_code == 1 and "--allow-printed-passphrase" in piped.stderr
    assert "Print it?" not in piped.stdout
    refused = runner.invoke(cli, command, input=Terminal(b"\n"))
    assert refused.exit_code == 1 and "Print it? [y/N]" in refused.stdout
    assert "Printing the passphrase in the recovery guide requires consent." in refused.stderr
    assert not (working_folder / "rebuilt").exists()

    agreed = runner.invoke(cli, command, input=Terminal(b"y\n"))
    assert agreed.exit_code == 0, agreed.output
    assert "A new signing key was created." in agreed.stdout
    assert "The guide contains the passphrase." in agreed.stdout
    assert PASSPHRASE not in piped.output + refused.output + agreed.output
    assert len(list((working_folder / "rebuilt").glob("backup-*"))) == 1


@pytest.mark.usefixtures("remember_decryption")
@pytest.mark.parametrize("command", REBUILDS)
def test_a_rebuild_prints_what_was_recorded(
    command: str, to_rebuild: ToRebuild, working_folder: Path
) -> None:
    printed, made = _run_rebuild(command, to_rebuild, working_folder)

    assert printed == REBUILDS_AND_KITS[command]
    assert len(made) == 1


@pytest.mark.parametrize("command", REFUSED_REBUILDS)
def test_a_refused_rebuild_prints_what_was_recorded_and_makes_nothing(
    command: str, to_rebuild: ToRebuild, working_folder: Path
) -> None:
    printed, made = _run_rebuild(command, to_rebuild, working_folder)

    assert printed == REBUILDS_AND_KITS[command]
    assert made == []


@pytest.mark.parametrize("command", KITS)
def test_a_kit_prints_what_was_recorded(command: str, working_folder: Path) -> None:
    assert _run(command) == REBUILDS_AND_KITS[command]
    assert (working_folder / "kit.pdf").is_file()


def test_every_recorded_rebuild_and_kit_is_run() -> None:
    assert (len(REBUILDS), len(REFUSED_REBUILDS), len(KITS)) == (7, 4, 4)
    assert list(REBUILDS_AND_KITS) == [*REBUILDS, *REFUSED_REBUILDS, *KITS]
    assert hashlib.sha256("\n".join(REBUILDS_AND_KITS).encode()).hexdigest() == (
        "1e6dce9c5657d8f5d7b180ec677fd01d00889f29e5c186271039ea02196c3f95"
    )


@pytest.fixture
def run_inputs(
    command: str, samples: Samples, transcript_folder: Path, request: pytest.FixtureRequest
) -> dict[str, str]:
    """Only print a real backup or update if this command reads it."""
    folder = transcript_folder
    names = samples.copy_inputs(command, folder)
    fingerprints = dict(samples.fingerprints)
    if names & {"old", "kept", "old-update"}:
        backup: ToRebuild = request.getfixturevalue("to_rebuild")
        fingerprints["backup"] = backup.fingerprint
        if "old" in names:
            shutil.copytree(backup.folder / "old", folder / "old")
        if "kept" in names:
            shutil.copytree(
                backup.folder / "old", folder / "kept" / f"backup-{backup.fingerprint[:16]}"
            )
        if "old-update" in names:
            update: Samples = request.getfixturevalue("printed_update")
            shutil.copytree(update.folder / "old-update", folder / "old-update")
            fingerprints.update(update.fingerprints)
    return fingerprints


def _scan_sample_pages(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Decode generated PNG files here. PDFs and bad inputs still use workers."""
    pages = set(folder.glob("*/page-*.png")) | set(folder.glob("*/shard-*.png"))
    worker = qr_scan._scan_one_path_disposable

    def scan(path: Path, *, wall_seconds: float) -> list[bytes]:
        if path.absolute() in pages:
            return qr_scan._scan_one_path_worker(str(path))
        return worker(path, wall_seconds=wall_seconds)

    monkeypatch.setattr(qr_scan, "_scan_one_path_disposable", scan)


# Reopen the same frozen inputs across CLI variations. Invalid credentials still run
# through the real decryptor, as do the independent end-to-end recovery checks.
@pytest.mark.usefixtures("remember_decryption")
@pytest.mark.parametrize("command", THREE_OF_FIVE if sys.platform == "win32" else tuple(MORE_RUNS))
def test_a_run_prints_and_writes_what_was_recorded(
    command: str,
    run_inputs: dict[str, str],
    transcript_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _scan_sample_pages(transcript_folder, monkeypatch)
    if sys.platform == "win32":
        printed = _run(command)
        assert printed.endswith("--- exit 0\n"), printed
    else:
        _check_transcript(command, run_inputs, transcript_folder)
    if command in THREE_OF_FIVE:
        _check_shards(command, transcript_folder)


def _check_transcript(command: str, run_inputs: dict[str, str], folder: Path) -> None:
    before = _files_in(folder)
    typed = command
    for name, fingerprint in run_inputs.items():
        typed = typed.replace(_fingerprint_words(name), fingerprint)
    printed = _run(typed)

    text = f"{printed}--- files\n{_file_changes(before, _files_in(folder))}"
    text = text.replace(folder.as_posix(), FOLDER)
    for name, fingerprint in run_inputs.items():
        text = _name_sample(text, name, fingerprint)
    made = set(re.findall(r"\b[0-9a-f]{64}\b", text))
    assert len(made) <= 1, f"More than one unknown fingerprint in {text}"
    for fingerprint in made:
        text = _name_sample(text, "new", fingerprint)
    assert not re.search(r"\b[0-9a-f]{16}\b", text), f"An unknown id in {text}"
    assert text == MORE_RUNS[command]


def test_recorded_commands_cover_each_operation() -> None:
    assert [cmd.split()[0] for cmd in THREE_OF_FIVE] == [
        "backup",
        "add-files",
        "replace-recovery-docs",
    ]
    # The counts identify a truncated group. Pin the ordered command lines too so that
    # a different command cannot silently replace a case. Output-only edits leave this intact.
    expected = {
        "backup": 53,
        "restore": 84,
        "add-files": 74,
        "replace-recovery-docs": 69,
        "print-kit": 13,
    }
    assert (
        Counter(next(word for word in cmd.split() if word in expected) for cmd in MORE_RUNS)
        == expected
    )
    assert hashlib.sha256("\n".join(MORE_RUNS).encode()).hexdigest() == (
        "188d5dfad51f9449b6e5abb17cff9d39a368a8bc0b021a7b2a0fc0910e4a58c8"
    )


def _check_shards(command: str, working_folder: Path) -> None:
    """Try the five printed sheets against their original backup, below and at threshold."""
    if command.startswith("backup "):
        [scan] = working_folder.glob("made/*/qr_document.pdf")
        passphrase = "tiny-test-passphrase"
        restored = {
            "secret.txt": CONTENT,
            "papers/deed.txt": b"A house by the sea",
            "papers/letters/will.txt": b"To everyone",
        }
    else:
        scan = working_folder / "signed"
        passphrase, restored = PASSPHRASE, FILES

    shards = sorted(working_folder.rglob("shard-*-of-5.pdf"))
    options = [f"--recovery-document {shard.relative_to(working_folder)}" for shard in shards]
    assert len(options) == 5
    assert recover_passphrase(_shards_of(shards)) == passphrase
    restore = f"restore --scan {scan.relative_to(working_folder)} --output restored --yes"

    with_two = _run(f"{restore} {' '.join(options[:2])}")
    assert with_two.endswith("need at least 3 shard(s) to recover passphrase\n--- exit 1\n")
    assert not (working_folder / "restored").exists()

    with_three = _run(f"{restore} {' '.join(options[2:])}")
    assert with_three.endswith("--- exit 0\n"), with_three
    contents = _files_in(working_folder / "restored")
    assert {path: data for path, data in contents.items() if data is not None} == restored


@pytest.mark.parametrize("words", [12, 21])
def test_a_generated_passphrase_has_the_number_of_words_that_was_asked_for(
    words: int, working_folder: Path
) -> None:
    (working_folder / "secret.txt").write_bytes(CONTENT)
    printed = _run(f"backup --input secret.txt --passphrase-words {words} --output-dir made --yes")
    assert printed.endswith("--- exit 0\n"), printed

    shards = _shards_of(working_folder.rglob("shard-*.pdf"))
    assert len(recover_passphrase(shards).split()) == words
