"""Which parts of the backup diagnostics a screen may show."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ethernity.app.desk import diagnostics
from ethernity.crypto import signing
from ethernity.jobs.backup.request import BackupRequest

PASSPHRASE = "quincemarbleotter"
CONTENTS = "the house goes to Ada"


def test_what_is_shown_has_no_passphrase_no_contents_and_no_private_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    private, public = signing.generate_signing_keypair()
    monkeypatch.setattr(signing, "generate_signing_keypair", lambda: (private, public))
    file = tmp_path / "will.txt"
    file.write_text(CONTENTS, encoding="utf-8")
    request = BackupRequest(input_paths=[file], passphrase=PASSPHRASE)
    shown = diagnostics._look_inside(request)
    assert [block.title for block in shown] == [
        "Input entries",
        "Backup metadata (JSON)",
        "Backup metadata (CBOR)",
        "Signing Public Key (hex)",
    ]
    entries, metadata, encoded, key = shown
    assert entries.content == f"1. will.txt ({len(CONTENTS)} bytes) <- {file}"
    seed = json.loads(metadata.content)["signing_seed"]
    assert seed.startswith("<masked bytes=")
    cbor = json.loads(encoded.content)
    assert cbor["manifest_cbor_bytes"] > 0
    assert cbor["cbor"]["files"]
    assert cbor["cbor"]["seed"] == seed
    text = "\n".join(block.content for block in shown)
    assert public.hex() == "".join(key.content.split())
    for secret in (PASSPHRASE, CONTENTS, CONTENTS.encode().hex(), private.hex()):
        assert secret not in text
        assert secret not in "".join(text.split())
    assert list(tmp_path.iterdir()) == [file]


def test_an_unreadable_metadata_map_has_no_raw_dump(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "will.txt"
    file.write_text(CONTENTS, encoding="utf-8")
    monkeypatch.setattr(diagnostics, "decode_manifest_debug_value", lambda _data: None)
    shown = diagnostics._look_inside(BackupRequest(input_paths=[file]))
    assert json.loads(shown[2].content)["cbor"] == "(unable to decode manifest CBOR map)"


def test_a_file_that_disappeared_has_no_path_in_the_error(tmp_path: Path) -> None:
    (block,) = diagnostics._look_inside(BackupRequest(input_paths=[tmp_path / "gone" / "will.txt"]))
    assert block.title == "The backup can't be prepared"
    assert block.content == "A file you marked is gone."
