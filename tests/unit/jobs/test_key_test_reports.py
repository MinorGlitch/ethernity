"""The test of the key tells each part of it that passed, and nothing that did not."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from ethernity.core.execution_control import (
    ExecutionControl,
    OperationCancelled,
    execution_session,
)
from ethernity.crypto import sharding, signing
from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext
from ethernity.crypto.sharding import ShardPayload
from ethernity.encoding.framing import Frame, encode_frame
from ethernity.encoding.qr_payloads import encode_qr_payload
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.backup.service import create_backup
from ethernity.jobs.shared import backup as execution, events
from ethernity.jobs.shared.events import KeyCheck, Phase, SheetRead
from tests.support.backups import SETTINGS, shard_frame

PASSPHRASE = "test passphrase"
DOCUMENT = b"the files of the backup"
SEED, SIGN_PUB = b"s" * 32, signing.derive_public_key(b"s" * 32)
OTHER_SEED = b"x" * 32


class Heard:
    """The phases and verified parts of the key test, in order."""

    def __init__(self) -> None:
        self.reports: list[SheetRead | KeyCheck] = []
        self.phases: list[Phase] = []

    def __call__(self, event: events.Event) -> None:
        if isinstance(event, Phase):
            self.phases.append(event)
        elif isinstance(event, SheetRead | KeyCheck):
            self.reports.append(event)


@pytest.fixture
def heard() -> Heard:
    return Heard()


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
        path = folder / f"{shard.key_type}-{shard.share_index}.pdf"
        path.write_bytes(encode_frame(shard_frame(shard, doc_id=doc_id)))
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
                qr_payload_codec="base64",
            )


@pytest.fixture
def staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Staged:
    """Scan the frame files as Base64 QR codes. The backup job below uses raw codes."""
    monkeypatch.setattr(
        execution,
        "scan_qr_payloads",
        lambda paths: [
            encode_qr_payload(Path(path).read_bytes(), codec="base64") for path in paths
        ],
    )
    ciphertext = lock(DOCUMENT, PASSPHRASE)
    doc_id, doc_hash = doc_id_and_hash_from_ciphertext(ciphertext)
    auth_frame = execution._create_auth_frame(doc_id, doc_hash, SEED, SIGN_PUB)
    return Staged(tmp_path, ciphertext, doc_id, doc_hash, auth_frame)


def test_a_sheet_is_told_by_its_own_number(staged: Staged, heard: Heard) -> None:
    first, second, third = staged.split(needed=2, sheets=3)

    staged.with_sheets([third, first, second]).test(heard)

    assert heard.reports == [
        SheetRead(1, 2, number=3),
        SheetRead(2, 2, number=1),
        KeyCheck.KEY,
        KeyCheck.OPEN,
    ]


def test_a_backup_without_sheets_tells_only_that_it_is_open(staged: Staged, heard: Heard) -> None:
    staged.test(heard)

    assert heard.reports == [KeyCheck.OPEN]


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
    assert heard.reports == [SheetRead(1, 1, number=1), KeyCheck.KEY, KeyCheck.OPEN]

    heard.reports.clear()
    with pytest.raises(ValueError, match="complete quorum"):
        replace(with_sheets, signing_key_shard_paths=paths[:1]).test(heard)
    assert heard.reports == [SheetRead(1, 1, number=1), KeyCheck.KEY]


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
    "spoil,reason",
    [
        (_of_another_signer, "does not bind to the new root ciphertext"),
        (_of_another_backup, "does not bind to the new root ciphertext"),
        (_with_another_name, "does not match the new root identity"),
        (_damaged, "frame length mismatch"),
    ],
)
def test_a_sheet_that_is_refused_is_not_told(
    staged: Staged, heard: Heard, spoil: Callable[[Staged, Path], None], reason: str
) -> None:
    with_sheets = staged.with_sheets(staged.split(needed=2, sheets=3))
    spoil(staged, Path(with_sheets.shard_paths[1]))

    with pytest.raises(ValueError, match=reason):
        with_sheets.test(heard)

    assert heard.reports == [SheetRead(1, 2, number=1)]


def test_too_few_sheets_give_no_key(staged: Staged, heard: Heard) -> None:
    with pytest.raises(ValueError, match="complete quorum"):
        staged.with_sheets(staged.split(needed=2, sheets=3)[:1]).test(heard)

    assert heard.reports == [SheetRead(1, 2, number=1)]


def test_the_same_sheet_twice_is_told_once(staged: Staged, heard: Heard) -> None:
    first = staged.split(needed=2, sheets=3)[0]

    with pytest.raises(ValueError, match="duplicate shard index"):
        staged.with_sheets([first, first]).test(heard)

    assert heard.reports == [SheetRead(1, 2, number=1)]


def test_a_sheet_with_a_bad_signature_is_not_told(staged: Staged, heard: Heard) -> None:
    first, second, _ = staged.split(needed=2, sheets=3)

    with pytest.raises(ValueError, match="invalid shard signature"):
        staged.with_sheets([replace(first, signature=bytes(64)), second]).test(heard)

    # The other sheet is as good as it was.
    assert heard.reports == [SheetRead(1, 2, number=2)]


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

    assert heard.reports == [SheetRead(1, 2, number=1)]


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


@pytest.mark.parametrize(
    ("spoil", "with_sheets"),
    (
        pytest.param(_locked_with_another_passphrase, False, id="another passphrase, no shards"),
        pytest.param(_locked_with_another_passphrase, True, id="another passphrase"),
        pytest.param(_holding_something_else, True, id="other files"),
        pytest.param(_signed_by_another_key, True, id="another key"),
        pytest.param(_signed_for_another_backup, True, id="signed for another backup"),
        pytest.param(_with_a_bad_signature, True, id="bad signature"),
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

    assert heard.reports == ([SheetRead(1, 1, number=1), KeyCheck.KEY] if with_sheets else [])


ALL_REPORTS = [
    SheetRead(1, 2, number=1),
    SheetRead(2, 2, number=2),
    KeyCheck.KEY,
    KeyCheck.OPEN,
]


@pytest.fixture
def backup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> BackupRequest:
    """Keep the staged carriers and credential checks, omitting only the PDF drawing."""

    def render(*, output_dir, shard_payloads, signing_key_shard_payloads, doc_id, **_kwargs):
        folder = Path(output_dir)
        # Even a single-phrase backup must have a staged file to clean up.
        (folder / "qr_document.pdf").write_bytes(b"staged")
        return (
            write_sheets(folder, shard_payloads, doc_id),
            write_sheets(folder, signing_key_shard_payloads, doc_id),
        )

    monkeypatch.setattr(execution, "_render_all_documents", render)
    monkeypatch.setattr(
        execution, "scan_qr_payloads", lambda paths: [Path(path).read_bytes() for path in paths]
    )
    note = tmp_path / "note.txt"
    note.write_text("hello", encoding="utf-8")
    return BackupRequest(
        input_paths=[note],
        output_dir=tmp_path / "saved",
        config_path=SETTINGS,
        passphrase=PASSPHRASE,
    )


@pytest.mark.parametrize(
    "stop, single_phrase",
    [
        pytest.param(Phase.VERIFY, True, id="verify-without-sheets"),
        pytest.param(Phase.VERIFY, False, id="verify-with-sheets"),
        (ALL_REPORTS[0], False),
        (KeyCheck.KEY, False),
        (KeyCheck.OPEN, False),
    ],
)
def test_stop_during_key_check_saves_nothing(
    backup: BackupRequest, heard: Heard, stop: events.Event, single_phrase: bool
) -> None:
    if single_phrase:
        backup.recovery_method = "single_phrase"
    control = ExecutionControl()

    def cancel(event: events.Event) -> None:
        heard(event)
        if event == stop:
            assert control.request_cancel()

    with (
        execution_session(control),
        events.event_session(cancel),
        pytest.raises(OperationCancelled),
    ):
        create_backup(backup)

    count = 0 if stop == Phase.VERIFY else ALL_REPORTS.index(stop) + 1
    assert heard.reports == ALL_REPORTS[:count]
    assert Phase.SAVE not in heard.phases
    assert backup.output_dir is not None and not list(backup.output_dir.iterdir())


@pytest.mark.parametrize("codes", (0, 2))
def test_a_sheet_without_exactly_one_code_is_not_told_or_published(
    backup: BackupRequest, heard: Heard, monkeypatch: pytest.MonkeyPatch, codes: int
) -> None:
    monkeypatch.setattr(
        execution, "scan_qr_payloads", lambda paths: [Path(paths[0]).read_bytes()] * codes
    )
    with events.event_session(heard), pytest.raises(ValueError, match="exactly one shard QR"):
        create_backup(backup)

    assert heard.reports == []
    assert Phase.SAVE not in heard.phases
    assert backup.output_dir is not None and not list(backup.output_dir.iterdir())


def test_wrong_signing_seed_prevents_publication(
    backup: BackupRequest, heard: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    backup.signing_key_mode = "sharded"
    monkeypatch.setattr(sharding, "recover_signing_seed", lambda _shares: bytes(32))
    with (
        events.event_session(heard),
        pytest.raises(ValueError, match="does not recover the backup signing seed"),
    ):
        create_backup(backup)
    assert Phase.SAVE not in heard.phases
    assert backup.output_dir is not None and not list(backup.output_dir.iterdir())


def test_wrong_passphrase_prevents_publication(
    backup: BackupRequest, heard: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sharding, "recover_passphrase", lambda _shares: "another passphrase")

    with (
        events.event_session(heard),
        pytest.raises(ValueError, match="does not recover the backup passphrase"),
    ):
        create_backup(backup)

    assert heard.reports == ALL_REPORTS[:2]
    assert Phase.SAVE not in heard.phases
    assert backup.output_dir is not None and not list(backup.output_dir.iterdir())
