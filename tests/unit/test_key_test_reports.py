"""The test of the key tells each part of it that passed, and nothing that did not."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from ethernity.config import AppConfig
from ethernity.core.execution_control import (
    ExecutionControl,
    OperationCancelled,
    execution_session,
)
from ethernity.core.models import DocumentPlan, ShardingConfig, SigningSeedMode
from ethernity.crypto import sharding, signing
from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext
from ethernity.crypto.sharding import ShardPayload
from ethernity.encoding.framing import VERSION, Frame, FrameType, encode_frame
from ethernity.qr.codec import QrConfig
from ethernity.render.service import RenderService
from ethernity.render.types import DocumentOrigin
from ethernity.workflows.backup import execution
from ethernity.workflows.shared import events
from ethernity.workflows.shared.operation_types import BackupResult, InputFile

PASSPHRASE = "test passphrase"
DOCUMENT = b"the files of the backup"
SEED, SIGN_PUB = b"s" * 32, signing.derive_public_key(b"s" * 32)
OTHER_SEED = b"x" * 32

Report = tuple[object, ...]


class Heard:
    """Keeps what is told while the key is tested: unit, current, total and details."""

    def __init__(self) -> None:
        self.reports: list[Report] = []
        self.phases: list[object] = []

    def emit(self, event_type: str, **payload: object) -> None:
        if event_type == "phase":
            self.phases.append(payload["id"])
        if event_type == "progress" and payload["phase"] == "verify":
            self.reports.append(
                (payload["unit"], payload["current"], payload["total"], payload["details"])
            )


def sheet_read(count: int, needed: int, shard: int) -> Report:
    return "sheets", count, needed, {"shard": shard}


KEY_IS_BACK: Report = ("keys", 1, 1, {})
BACKUP_IS_OPEN: Report = ("backups", 1, 1, {})


@pytest.fixture
def heard() -> Heard:
    return Heard()


@pytest.fixture(autouse=True)
def read_sheets_from_plain_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """A sheet is a file with the bytes of its code, so that no PDF has to be drawn and read."""

    monkeypatch.setattr(
        execution, "scan_qr_payloads", lambda paths: [Path(path).read_bytes() for path in paths]
    )


def lock(data: bytes, passphrase: str) -> bytes:
    return passphrase.encode() + b"|" + data


def unlock(data: bytes, passphrase: str) -> bytes:
    used, _, content = data.partition(b"|")
    if used != passphrase.encode():
        raise ValueError("wrong passphrase")
    return content


@pytest.fixture(autouse=True)
def lock_without_the_slow_part(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real lock takes seconds on purpose. What is reported around it doesn't depend on it."""

    monkeypatch.setattr(
        execution,
        "encrypt_bytes_with_passphrase",
        lambda data, *, passphrase, passphrase_words: (lock(data, passphrase), passphrase),
    )
    monkeypatch.setattr(execution, "decrypt_bytes", unlock)


def write_sheets(folder: Path, shards: Sequence[ShardPayload], doc_id: bytes) -> list[str]:
    paths = []
    for shard in shards:
        frame = Frame(
            VERSION, FrameType.KEY_DOCUMENT, doc_id, 0, 1, sharding.encode_shard_payload(shard)
        )
        path = folder / f"{shard.key_type}-{shard.share_index}.pdf"
        path.write_bytes(encode_frame(frame))
        paths.append(str(path))
    return paths


@dataclass(frozen=True)
class Staged:
    """A backup before it is saved, and the test of its key."""

    folder: Path
    ciphertext: bytes
    doc_id: bytes
    doc_hash: bytes
    auth_frame: Frame
    shard_paths: tuple[str, ...] = ()
    signing_key_shard_paths: tuple[str, ...] = ()

    def split(self, *, needed: int, sheets: int, seed: bytes = SEED) -> list[ShardPayload]:
        return sharding.split_passphrase(
            PASSPHRASE,
            threshold=needed,
            shares=sheets,
            doc_hash=self.doc_hash,
            sign_priv=seed,
            sign_pub=signing.derive_public_key(seed),
        )

    def with_sheets(self, shards: Sequence[ShardPayload]) -> Staged:
        return replace(self, shard_paths=tuple(write_sheets(self.folder, shards, self.doc_id)))

    def test(self, heard: Heard) -> None:
        with events.event_session(heard):
            execution._validate_staged_credentials(
                ciphertext=self.ciphertext,
                backup_document=DOCUMENT,
                passphrase=PASSPHRASE,
                signing_seed=SEED,
                doc_id=self.doc_id,
                doc_hash=self.doc_hash,
                auth_frame=self.auth_frame,
                shard_paths=list(self.shard_paths),
                signing_key_shard_paths=list(self.signing_key_shard_paths),
                qr_payload_codec="raw",
            )


@pytest.fixture
def staged(tmp_path: Path) -> Staged:
    ciphertext = lock(DOCUMENT, PASSPHRASE)
    doc_id, doc_hash = doc_id_and_hash_from_ciphertext(ciphertext)
    auth_frame = execution._create_auth_frame(doc_id, doc_hash, SEED, SIGN_PUB)
    return Staged(tmp_path, ciphertext, doc_id, doc_hash, auth_frame)


def test_each_sheet_that_was_needed_is_told_then_the_key_then_the_backup(
    staged: Staged, heard: Heard
) -> None:
    staged.with_sheets(staged.split(needed=2, sheets=3)).test(heard)

    assert heard.reports == [
        sheet_read(1, 2, shard=1),
        sheet_read(2, 2, shard=2),
        KEY_IS_BACK,
        BACKUP_IS_OPEN,
    ]


def test_a_sheet_is_told_by_its_own_number(staged: Staged, heard: Heard) -> None:
    first, _, third = staged.split(needed=2, sheets=3)

    staged.with_sheets([third, first]).test(heard)

    assert heard.reports[:2] == [sheet_read(1, 2, shard=3), sheet_read(2, 2, shard=1)]


def test_a_backup_without_sheets_tells_only_that_it_is_open(staged: Staged, heard: Heard) -> None:
    staged.test(heard)

    assert heard.reports == [BACKUP_IS_OPEN]


def test_signing_key_sheets_are_read_but_not_told(staged: Staged, heard: Heard) -> None:
    with_sheets = staged.with_sheets(staged.split(needed=1, sheets=1))
    signing_shards = sharding.split_signing_seed(
        SEED,
        threshold=2,
        shares=2,
        doc_hash=staged.doc_hash,
        sign_priv=SEED,
        sign_pub=SIGN_PUB,
    )
    paths = tuple(write_sheets(staged.folder, signing_shards, staged.doc_id))

    replace(with_sheets, signing_key_shard_paths=paths).test(heard)
    assert heard.reports == [sheet_read(1, 1, shard=1), KEY_IS_BACK, BACKUP_IS_OPEN]

    heard.reports.clear()
    with pytest.raises(ValueError, match="complete quorum"):
        replace(with_sheets, signing_key_shard_paths=paths[:1]).test(heard)
    assert heard.reports == [sheet_read(1, 1, shard=1), KEY_IS_BACK]


def _of_another_signer(staged: Staged, sheet: Path) -> None:
    shard = staged.split(needed=2, sheets=3, seed=OTHER_SEED)[1]
    write_sheets(sheet.parent, [shard], staged.doc_id)


def _of_another_backup(staged: Staged, sheet: Path) -> None:
    shard = replace(staged, doc_hash=b"h" * 32).split(needed=2, sheets=3)[1]
    write_sheets(sheet.parent, [shard], staged.doc_id)


def _with_another_name(staged: Staged, sheet: Path) -> None:
    write_sheets(sheet.parent, [staged.split(needed=2, sheets=3)[1]], b"another!")


def _damaged(_staged: Staged, sheet: Path) -> None:
    sheet.write_bytes(sheet.read_bytes()[:-3])


@pytest.mark.parametrize(
    "spoil", (_of_another_signer, _of_another_backup, _with_another_name, _damaged)
)
def test_a_sheet_that_is_refused_is_not_told(
    staged: Staged, heard: Heard, spoil: Callable[[Staged, Path], None]
) -> None:
    with_sheets = staged.with_sheets(staged.split(needed=2, sheets=3))
    spoil(staged, Path(with_sheets.shard_paths[1]))

    with pytest.raises(ValueError):
        with_sheets.test(heard)

    assert heard.reports == [sheet_read(1, 2, shard=1)]


@pytest.mark.parametrize("codes", (0, 2))
def test_a_sheet_without_exactly_one_code_is_not_told(
    staged: Staged, heard: Heard, monkeypatch: pytest.MonkeyPatch, codes: int
) -> None:
    with_sheets = staged.with_sheets(staged.split(needed=1, sheets=1))
    code = Path(with_sheets.shard_paths[0]).read_bytes()
    monkeypatch.setattr(execution, "scan_qr_payloads", lambda _paths: [code] * codes)

    with pytest.raises(ValueError, match="exactly one shard QR"):
        with_sheets.test(heard)

    assert heard.reports == []


def test_too_few_sheets_give_no_key(staged: Staged, heard: Heard) -> None:
    with pytest.raises(ValueError, match="complete quorum"):
        staged.with_sheets(staged.split(needed=2, sheets=3)[:1]).test(heard)

    assert heard.reports == [sheet_read(1, 2, shard=1)]


def test_the_same_sheet_twice_gives_no_key(staged: Staged, heard: Heard) -> None:
    first = staged.split(needed=2, sheets=3)[0]

    with pytest.raises(ValueError):
        staged.with_sheets([first, first]).test(heard)

    assert KEY_IS_BACK not in heard.reports
    assert BACKUP_IS_OPEN not in heard.reports


def test_the_same_sheet_twice_is_told_once(staged: Staged, heard: Heard) -> None:
    first = staged.split(needed=2, sheets=3)[0]

    with pytest.raises(ValueError, match="duplicate shard index"):
        staged.with_sheets([first, first]).test(heard)

    assert heard.reports == [sheet_read(1, 2, shard=1)]


def test_a_sheet_with_a_bad_signature_is_not_told(staged: Staged, heard: Heard) -> None:
    first, second, _ = staged.split(needed=2, sheets=3)

    with pytest.raises(ValueError, match="invalid shard signature"):
        staged.with_sheets([replace(first, signature=bytes(64)), second]).test(heard)

    # The other sheet is as good as it was.
    assert heard.reports == [sheet_read(1, 2, shard=2)]


def test_sheets_of_the_signing_key_are_not_told_as_recovery_sheets(
    staged: Staged, heard: Heard
) -> None:
    signing_shards = sharding.split_signing_seed(
        SEED,
        threshold=2,
        shares=2,
        doc_hash=staged.doc_hash,
        sign_priv=SEED,
        sign_pub=SIGN_PUB,
    )

    with pytest.raises(ValueError, match="shard key types do not match"):
        staged.with_sheets(signing_shards).test(heard)

    assert heard.reports == []


def test_a_sheet_of_another_set_is_not_told(staged: Staged, heard: Heard) -> None:
    first = staged.split(needed=2, sheets=3)[0]
    other = staged.split(needed=2, sheets=4)[1]

    with pytest.raises(ValueError, match="shard share counts do not match"):
        staged.with_sheets([first, other]).test(heard)

    assert heard.reports == [sheet_read(1, 2, shard=1)]


def test_sheets_that_give_another_passphrase_give_no_key(
    staged: Staged, heard: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sharding, "recover_passphrase", lambda _shares: "another passphrase")

    with pytest.raises(ValueError, match="does not recover the backup passphrase"):
        staged.with_sheets(staged.split(needed=2, sheets=2)).test(heard)

    assert heard.reports == [sheet_read(1, 2, shard=1), sheet_read(2, 2, shard=2)]


def _locked_with_another_passphrase(staged: Staged) -> Staged:
    return replace(staged, ciphertext=lock(DOCUMENT, "another passphrase"))


def _holding_something_else(staged: Staged) -> Staged:
    return replace(staged, ciphertext=lock(b"other files", PASSPHRASE))


def _signed_by(seed: bytes, doc_hash: bytes, staged: Staged) -> Staged:
    frame = execution._create_auth_frame(
        staged.doc_id, doc_hash, seed, signing.derive_public_key(seed)
    )
    return replace(staged, auth_frame=frame)


def _signed_by_another_key(staged: Staged) -> Staged:
    return _signed_by(OTHER_SEED, staged.doc_hash, staged)


def _signed_for_another_backup(staged: Staged) -> Staged:
    return _signed_by(SEED, b"h" * 32, staged)


def _with_a_bad_signature(staged: Staged) -> Staged:
    payload = signing.encode_auth_payload(
        staged.doc_hash, sign_pub=SIGN_PUB, signature=b"\x01" * 64
    )
    return replace(staged, auth_frame=replace(staged.auth_frame, data=payload))


@pytest.mark.parametrize("with_sheets", (False, True), ids=("no shards", "sheets"))
@pytest.mark.parametrize(
    "spoil",
    (
        _locked_with_another_passphrase,
        _holding_something_else,
        _signed_by_another_key,
        _signed_for_another_backup,
        _with_a_bad_signature,
    ),
)
def test_a_backup_that_does_not_open_or_is_not_signed_is_not_told(
    staged: Staged, heard: Heard, spoil: Callable[[Staged], Staged], with_sheets: bool
) -> None:
    spoiled = spoil(staged)
    if with_sheets:
        spoiled = spoiled.with_sheets(staged.split(needed=1, sheets=1))

    with pytest.raises(ValueError):
        spoiled.test(heard)

    assert heard.reports == ([sheet_read(1, 1, shard=1), KEY_IS_BACK] if with_sheets else [])


def test_a_quorum_that_nobody_asked_to_hear_of_is_silent(staged: Staged, heard: Heard) -> None:
    paths = staged.with_sheets(staged.split(needed=2, sheets=3)).shard_paths

    with events.event_session(heard):
        shares = execution._read_staged_shard_quorum(
            list(paths),
            doc_id=staged.doc_id,
            doc_hash=staged.doc_hash,
            sign_pub=SIGN_PUB,
            qr_payload_codec="raw",
        )

    assert [share.share_index for share in shares] == [1, 2]
    assert heard.reports == []


# The whole backup, without its drawing


@dataclass
class Backup:
    """Runs a whole backup, with files that hold only the codes in place of its PDFs."""

    folder: Path
    heard: Heard
    control: ExecutionControl
    sheets: ShardingConfig | None = ShardingConfig(2, 3)
    service: object = None

    def render(self, **arguments: object) -> tuple[list[str], list[str]]:
        self.service = arguments["render_service"]
        folder = Path(str(arguments["output_dir"]))
        (folder / "qr_document.pdf").write_bytes(b"pdf")
        shards = arguments["shard_payloads"]
        doc_id = arguments["doc_id"]
        assert isinstance(shards, list) and isinstance(doc_id, bytes)
        return write_sheets(folder, shards, doc_id), []

    def run(self) -> BackupResult:
        with execution_session(self.control), events.event_session(self.heard):
            return execution.run_backup(
                input_files=[InputFile(None, "hello.txt", b"hello", 0)],
                base_dir=None,
                output_dir=str(self.folder),
                plan=DocumentPlan(
                    sealed=False,
                    sharding=self.sheets,
                    signing_seed_mode=SigningSeedMode.EMBEDDED,
                ),
                passphrase=PASSPHRASE,
                config=AppConfig(
                    design_name="sentinel",
                    paper_size="A4",
                    qr_config=QrConfig(),
                    qr_chunk_size=1024,
                ),
                render_origin=DocumentOrigin(kind="root_backup"),
            )


@pytest.fixture
def backup(tmp_path: Path, heard: Heard, monkeypatch: pytest.MonkeyPatch) -> Backup:
    backup = Backup(tmp_path / "saved", heard, ExecutionControl())
    monkeypatch.setattr(execution, "_render_all_documents", backup.render)
    return backup


def stop_at(backup: Backup, monkeypatch: pytest.MonkeyPatch, report: int) -> None:
    """Press stop after everything before this report, and before the report itself."""

    tell = execution._report_test
    told: list[str] = []

    def stop_then_tell(unit: str, current: int, total: int, **details: object) -> None:
        if len(told) == report:
            backup.control.request_cancel()
        told.append(unit)
        tell(unit, current, total, **details)

    monkeypatch.setattr(execution, "_report_test", stop_then_tell)


ALL_REPORTS = [
    sheet_read(1, 2, shard=1),
    sheet_read(2, 2, shard=2),
    KEY_IS_BACK,
    BACKUP_IS_OPEN,
]


def test_a_backup_that_nobody_stops_is_saved_after_its_test(backup: Backup) -> None:
    result = backup.run()

    assert backup.heard.reports == ALL_REPORTS
    assert backup.heard.phases[-2:] == ["verify", "save"]
    assert [folder.name for folder in backup.folder.iterdir()] == [f"backup-{result.doc_id.hex()}"]


@pytest.mark.parametrize("report", range(4), ids=("shard 1", "shard 2", "key", "backup"))
def test_a_stop_at_any_report_of_the_test_saves_nothing(
    backup: Backup, monkeypatch: pytest.MonkeyPatch, report: int
) -> None:
    stop_at(backup, monkeypatch, report)

    with pytest.raises(OperationCancelled):
        backup.run()

    assert backup.heard.reports == ALL_REPORTS[:report]
    assert "save" not in backup.heard.phases
    assert list(backup.folder.iterdir()) == []


def test_a_stop_at_the_only_report_of_a_backup_without_sheets_saves_nothing(
    backup: Backup, monkeypatch: pytest.MonkeyPatch
) -> None:
    backup.sheets = None
    stop_at(backup, monkeypatch, 0)

    with pytest.raises(OperationCancelled):
        backup.run()

    assert backup.heard.reports == []
    assert list(backup.folder.iterdir()) == []


def test_a_stop_after_the_backup_was_opened_still_saves_nothing(
    backup: Backup, monkeypatch: pytest.MonkeyPatch
) -> None:
    tell = execution._report_test

    def tell_then_stop(unit: str, *numbers: int, **details: object) -> None:
        tell(unit, *numbers, **details)
        if unit == "backups":
            backup.control.request_cancel()

    monkeypatch.setattr(execution, "_report_test", tell_then_stop)

    with pytest.raises(OperationCancelled):
        backup.run()

    assert backup.heard.reports == ALL_REPORTS
    assert "save" not in backup.heard.phases
    assert list(backup.folder.iterdir()) == []


def test_a_failed_test_saves_nothing(backup: Backup, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sharding, "recover_passphrase", lambda _shares: "another passphrase")

    with pytest.raises(ValueError, match="does not recover the backup passphrase"):
        backup.run()

    assert backup.heard.reports == ALL_REPORTS[:2]
    assert list(backup.folder.iterdir()) == []


def test_the_pages_of_a_backup_are_reported_when_drawn_and_when_checked(backup: Backup) -> None:
    backup.run()

    assert isinstance(backup.service, RenderService)
    assert backup.service.on_page is events.report_render_page
    assert backup.service.on_checked_page is events.report_checked_page
