"""Issue sheets from released backups and use them with the same backup again."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ethernity.encoding.framing import Frame
from ethernity.encoding.qr_payloads import QrPayloadCodec
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.replace.service import replace_recovery_docs
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from tests.e2e import _frozen_files as frozen, _replacement_fixture_support as requests
from tests.e2e._cli import invoke, run_task
from tests.support.backups import write_codes

EXTERNAL = "sharded_signing_sharded"
EMBEDDED = "sharded_embedded"
V1_RAW = frozen.FIXTURES / "v1_0" / "golden" / "raw"
V1_1_RAW = frozen.FIXTURES / "v1_1" / "golden" / "raw"


def _restore(folder: Path, root: Path, config: Path, sheets: list[Frame]) -> None:
    output = folder / "restored"
    inputs = RecoveryInputs(
        payloads_file=root / "main_payloads.txt",
        recovery_payload_files=[write_codes(folder / "recovery.txt", sheets)],
    )
    frozen.restore_files(inputs, output, config)
    snapshot = json.loads((root / "snapshot.json").read_bytes())
    assert frozen.directory_hashes(output) == snapshot["expected_file_sha256"]


def _signing_args(root: Path, signing: Path) -> tuple[object, ...]:
    return (
        "replace-recovery-docs",
        "--payloads-file",
        root / "main_payloads.txt",
        "--recovery-payloads-file",
        root / "shard_payloads_threshold.txt",
        "--signing-key-payloads-file",
        signing,
    )


def _replace_one(folder: Path, root: Path, config: Path, signing: Path) -> Frame:
    output = folder / "rotated"
    run_task(
        folder,
        *_signing_args(root, signing),
        "--signing-key-replacement-count",
        1,
        "--no-passphrase-recovery",
        "--output-dir",
        output,
        config=config,
    )
    [pdf] = output.glob("signing-key-shard-*.pdf")
    return frozen.scan_sheet(pdf, "raw")


def _followup(folder: Path, root: Path, config: Path, signing: list[Frame]) -> None:
    output = folder / "followup"
    codes = write_codes(folder / "followup-signing.txt", signing)
    replace_recovery_docs(
        ReplacementRecoveryRequest(
            inputs=RecoveryInputs(
                payloads_file=root / "main_payloads.txt",
                recovery_payload_files=[root / "shard_payloads_threshold.txt"],
            ),
            signing_key_recovery_payload_files=[codes],
            recovery_threshold=2,
            recovery_document_count=3,
            output_dir=output,
            config_path=config,
        )
    )
    first, second, _ = sorted(output.glob("shard-*.pdf"))
    sheets = [frozen.scan_sheet(path, "raw") for path in (first, second)]
    _restore(folder, root, config, sheets)


def test_legacy_signing_replacement_alone_can_issue_new_recovery_sheets(tmp_path: Path) -> None:
    root = V1_RAW / EXTERNAL
    config = frozen.profile_config_path(tmp_path, "raw")
    signing = root / requests.SIGNING_KEY_PAYLOADS_TEXT
    [original] = frozen.frozen_frames(root / requests.SIGNING_KEY_PAYLOADS_BINARY, signing)
    old = frozen.checked_shard(original)
    assert (old.version, old.shard_set_id, old.key_type) == (1, None, "signing-seed")
    assert (old.threshold, old.share_count, old.share_index) == (1, 2, 1)

    replacement = _replace_one(tmp_path, root, config, signing)
    new = frozen.checked_shard(replacement)
    assert (new.version, new.shard_set_id, new.key_type) == (1, None, "signing-seed")
    assert (new.threshold, new.share_count, new.share_index) == (1, 2, 2)
    assert (new.doc_hash, new.sign_pub) == (old.doc_hash, old.sign_pub)
    _followup(tmp_path, root, config, [replacement])


def _issue(
    folder: Path, root: Path, config: Path, case: requests.ReplacementFrozenCase
) -> dict[str, list[Frame]]:
    """Check all newly issued sheets, retaining the decoded frames for actual recovery."""
    snapshot = json.loads((root / requests.REPLACEMENT_SNAPSHOT_FILENAME).read_bytes())
    expected = snapshot["mint_cases"][case.case_id]
    index = json.loads((root.parent / "index.json").read_bytes())
    output = folder / "replacement"
    profile = index["qr_payload_codec"]
    replace_recovery_docs(
        requests.replacement_request(case, root, index["passphrase"], output, config)
    )

    labels: dict[bytes, str] = {}
    sheets: dict[str, list[Frame]] = {"passphrase": [], "signing-seed": []}
    projections = {}
    for path in sorted(output.glob("*.pdf")):
        frame = frozen.scan_sheet(path, profile)
        shard = frozen.checked_shard(frame)
        sheets[shard.key_type].append(frame)
        projections[path.name] = [frozen.sheet_projection(shard, labels)]
    assert len(labels) == sum(bool(group) for group in sheets.values())
    if root.is_relative_to(frozen.FIXTURES / "v1_0"):
        # Legacy projections predate set IDs, even when today's issuer prints v2.
        for [row] in projections.values():
            del row["version"], row["set_id"]
    assert projections == expected["shard_projections"]
    assert len(sheets["passphrase"]) == expected["expected_shard_pdfs"]
    assert len(sheets["signing-seed"]) == expected["expected_signing_key_shard_pdfs"]
    return sheets


@pytest.mark.parametrize(
    "release,profile,scenario,case",
    [
        *(("v1_0", "raw", "file_no_shard", case) for case in requests.CASES["file_no_shard"]),
        ("v1_0", "base64", EMBEDDED, requests.EMBEDDED),
        ("v1_0", "raw", EMBEDDED, requests.EMBEDDED),
        ("v1_1", "base64", EMBEDDED, requests.EMBEDDED),
        ("v1_0", "raw", EXTERNAL, requests.CASES[EXTERNAL][0]),
        ("v1_1", "raw", EXTERNAL, requests.CASES[EXTERNAL][0]),
    ],
    ids=lambda value: value.case_id if isinstance(value, requests.ReplacementFrozenCase) else value,
)
def test_replacement_snapshots_and_restored_files(
    tmp_path: Path,
    release: str,
    profile: QrPayloadCodec,
    scenario: str,
    case: requests.ReplacementFrozenCase,
) -> None:
    root = frozen.FIXTURES / release / "golden" / profile / scenario
    config = frozen.profile_config_path(tmp_path, profile)
    sheets = _issue(tmp_path, root, config, case)
    if case.recovery:
        _restore(tmp_path, root, config, sheets["passphrase"][: case.recovery[0]])


def test_one_rotated_v2_sheet_works_with_another_from_the_same_set(tmp_path: Path) -> None:
    root = V1_RAW / EXTERNAL
    config = frozen.profile_config_path(tmp_path, "raw")
    first, second, _ = _issue(tmp_path, root, config, requests.EXTERNAL)["signing-seed"]
    original = frozen.checked_shard(first)
    assert (original.version, original.threshold, original.share_count) == (2, 2, 3)
    codes = write_codes(tmp_path / "signing.txt", [first, second])
    replacement = _replace_one(tmp_path, root, config, codes)
    new = frozen.checked_shard(replacement)
    assert (new.version, new.shard_set_id, new.share_index) == (2, original.shard_set_id, 3)
    _followup(tmp_path, root, config, [first, replacement])


@pytest.fixture(scope="module")
def signing(tmp_path_factory: pytest.TempPathFactory) -> list[Frame]:
    folder = tmp_path_factory.mktemp("signing")
    config = frozen.profile_config_path(folder, "raw")
    return _issue(folder, V1_1_RAW / EXTERNAL, config, requests.EXTERNAL)["signing-seed"]


@pytest.fixture(scope="module")
def recovery(tmp_path_factory: pytest.TempPathFactory) -> list[Frame]:
    folder = tmp_path_factory.mktemp("recovery")
    config = frozen.profile_config_path(folder, "raw")
    return _issue(folder, V1_1_RAW / EMBEDDED, config, requests.EMBEDDED)["passphrase"]


@pytest.mark.xdist_group("signing")
def test_new_signing_sheets_can_issue_recovery_sheets(tmp_path: Path, signing: list[Frame]) -> None:
    config = frozen.profile_config_path(tmp_path, "raw")
    _followup(tmp_path, V1_1_RAW / EXTERNAL, config, signing[:2])


@pytest.mark.xdist_group("recovery")
def test_new_passphrase_sheets_restore_original_files(
    tmp_path: Path, recovery: list[Frame]
) -> None:
    config = frozen.profile_config_path(tmp_path, "raw")
    _restore(tmp_path, V1_1_RAW / EMBEDDED, config, recovery[:2])


def _mix(
    folder: Path,
    root: Path,
    config: Path,
    case: requests.ReplacementFrozenCase,
    first: Frame,
    pattern: str,
) -> Path:
    output = folder / "second"
    index = json.loads((root.parent / "index.json").read_bytes())
    replace_recovery_docs(
        requests.replacement_request(case, root, index["passphrase"], output, config)
    )
    second = frozen.scan_sheet(sorted(output.glob(pattern))[1], "raw")
    a, b = frozen.checked_shard(first), frozen.checked_shard(second)
    assert (a.threshold, b.threshold, a.share_index, b.share_index) == (2, 2, 1, 2)
    assert (a.doc_hash, a.sign_pub, a.key_type) == (b.doc_hash, b.sign_pub, b.key_type)
    assert a.shard_set_id and b.shard_set_id
    assert len(a.shard_set_id) == len(b.shard_set_id) == 16
    assert a.shard_set_id != b.shard_set_id
    return write_codes(folder / "mixed.txt", [first, second])


@pytest.mark.xdist_group("signing")
def test_refuse_mixed_signing_sets_at_threshold(tmp_path: Path, signing: list[Frame]) -> None:
    root = V1_1_RAW / EXTERNAL
    config = frozen.profile_config_path(tmp_path, "raw")
    mixed = _mix(tmp_path, root, config, requests.EXTERNAL, signing[0], "signing-key-shard-*.pdf")
    output = tmp_path / "rejected"
    result = invoke(
        tmp_path,
        "run",
        "--config",
        config,
        *_signing_args(root, mixed),
        "--signing-key-replacement-count",
        1,
        "--no-passphrase-recovery",
        "--output-dir",
        output,
        "--yes",
    )
    assert result.returncode == 1 and "not mutually compatible" in result.stderr
    assert not output.exists()


@pytest.mark.xdist_group("recovery")
def test_refuse_mixed_passphrase_sets_at_threshold(tmp_path: Path, recovery: list[Frame]) -> None:
    root = V1_1_RAW / EMBEDDED
    config = frozen.profile_config_path(tmp_path, "raw")
    mixed = _mix(tmp_path, root, config, requests.EMBEDDED, recovery[0], "shard-*.pdf")
    output = tmp_path / "rejected"
    result = invoke(
        tmp_path,
        "run",
        "--config",
        config,
        "restore",
        "--payloads-file",
        root / "main_payloads.txt",
        "--recovery-payloads-file",
        mixed,
        "--output",
        output,
        "--yes",
    )
    assert result.returncode == 1 and "not mutually compatible" in result.stderr
    assert not output.exists()
