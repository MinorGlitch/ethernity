# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.


import pytest

from ethernity.crypto.sharding import KEY_TYPE_PASSPHRASE, KEY_TYPE_SIGNING_SEED, ShardPayload
from ethernity.render.copy_catalog import build_copy_bundle, build_instruction_copy
from ethernity.render.recovery_kit_index import build_recovery_kit_index_inventory_rows
from ethernity.render.recovery_meta import RecoveryMeta, build_recovery_meta
from ethernity.render.types import ShardPosition
from tests.support.samples import SHARD_KINDS

UPDATE = {"origin": {"kind": "extension", "extension_index": 2}}
REBUILT = {"origin": {"kind": "rebuilt_backup", "extension_index": None}}


def test_instruction_copy_preserves_document_specific_instructions(subtests) -> None:
    expected_lines = {
        "main": (
            "Scan every QR code, in any order.",
            "Check that no segment number is missing.",
            "If a code will not scan, start again and type every line of the recovery document.",
            "Then enter the passphrase. The recovery document says how to get it.",
        ),
        "recovery": (
            "Type this text if the QR codes in the main document will not scan.",
            "Copy every line exactly, with the headings AUTH FRAME and MAIN FRAME.",
            "To restore, you also need the passphrase or enough shards. Keep them elsewhere.",
        ),
        "kit": (
            "Copy START 01, then START 02 into one plain-text file.",
            "Save as start.html and open it in a browser.",
            "Paste the other codes into the page in any order. Any two can be missing.",
            "Choose Save recovery kit, then open the downloaded HTML.",
        ),
    }

    for doc_type, lines in expected_lines.items():
        with subtests.test(doc_type=doc_type):
            instructions = build_instruction_copy(doc_type=doc_type, context={})
            assert instructions.label == "Instructions"
            assert instructions.lines == lines

    # The index also counts the codes of the main document, so it names the kit.
    index = build_instruction_copy(doc_type="kit_index", context={})
    assert index.label == "How to rebuild the recovery kit"
    assert index.lines == (
        "Copy START 01, then START 02 of the recovery kit into one plain-text file.",
        "Save as start.html and open it in a browser.",
        "Paste the other codes into the page in any order.",
        "Choose Save recovery kit, then open the downloaded HTML.",
    )


def test_shard_instruction_copy_formats_context_for_both_shard_types() -> None:
    shard = ShardPosition(index=2, total=5, threshold=3)
    assert build_instruction_copy(doc_type="shard", context={}, shard=shard).lines == (
        "This shard alone cannot recover the passphrase.",
        "To restore without the passphrase, you need any 3 of the 5 shards and the backup pages.",
        "Keep it apart from the recovery document and the other shards.",
    )
    assert build_instruction_copy(doc_type="signing_key_shard", context={}, shard=shard).lines == (
        "This shard alone cannot recover the signing key.",
        "You can recover it with any 3 of the 5 shards. Keep them apart.",
        "The signing key signs new shards and updates. It cannot open your files.",
    )


def test_shard_copy_counts_the_shards_that_are_needed(subtests) -> None:
    for threshold, total, needed in (
        (1, 1, "only this shard"),
        (1, 3, "any one of the 3 shards"),
        (2, 3, "any 2 of the 3 shards"),
        (3, 3, "all 3 shards"),
    ):
        with subtests.test(threshold=threshold, total=total):
            shard = ShardPosition(index=1, total=total, threshold=threshold)
            lines = build_instruction_copy(doc_type="shard", context={}, shard=shard).lines
            alone = "can recover" if threshold == 1 else "cannot recover"
            assert f"This shard alone {alone}" in lines[0]
            assert f"you need {needed} and the backup pages" in lines[1]
            assert ("the other shards" in lines[2]) == (total > 1)


def test_single_shard_is_named_in_words(subtests) -> None:
    replacement = {"origin": {"kind": "replacement_recovery"}}
    shard = ShardPosition(index=1, total=1, threshold=1)
    for origin, name, of_set in (
        ({}, "The only", ""),
        (REBUILT, "The only", " of the rebuilt backup"),
        # Older shards can still work, so only the subtitle, which names the set, says "only".
        (replacement, "Replacement", " of the replacement set"),
    ):
        for doc_type, secret in (("shard", "passphrase"), ("signing_key_shard", "signing key")):
            with subtests.test(doc_type=doc_type, origin=origin):
                copy = build_copy_bundle(doc_type=doc_type, context=origin, shard=shard)
                lines = build_instruction_copy(doc_type=doc_type, context=origin, shard=shard).lines
                assert copy["subtitle"] == f"The only {secret} shard{of_set}"
                assert (
                    copy["strip_notice"]
                    == f"{name} {secret} shard: it recovers the {secret} by itself"
                )
                assert copy["qr_caption"] == f"{name} {secret} shard"
                assert copy["shard_heading"] == f"{secret.capitalize()} shard"
                assert copy["shards_needed"] == "Needed: only this shard"
                assert "1 of 1" not in " ".join(map(str, (*copy.values(), *lines)))
    copy = build_copy_bundle(doc_type="shard", context={}, shard=shard)
    assert "This is the only passphrase shard. " in str(copy["warning_body"])

    meta = _recovery_meta(threshold=1, shares=1)
    recovery = build_copy_bundle(doc_type="recovery", context={}, recovery_meta=meta)
    lines = build_instruction_copy(doc_type="recovery", context={}, recovery_meta=meta).lines
    assert "the passphrase or its only shard" in lines[-1]
    assert "1 of 1" not in " ".join(map(str, (*recovery.values(), *lines)))


def test_shard_sheet_counts_the_shards_of_a_larger_set(subtests) -> None:
    for index, total, threshold in ((1, 3, 1), (2, 3, 2), (255, 255, 255)):
        with subtests.test(index=index, total=total):
            shard = ShardPosition(index=index, total=total, threshold=threshold)
            copy = build_copy_bundle(doc_type="signing_key_shard", context={}, shard=shard)
            assert copy["qr_caption"] == f"Shard {index} of {total}"
            assert copy["shard_heading"] == f"Shard {index:02d}"
            assert copy["shards_needed"] == f"Needed: {threshold} of {total} shards"


def test_recovery_copy_says_what_else_the_holder_needs(subtests) -> None:
    printed = _recovery_meta(passphrase="one two three")
    split = _recovery_meta(threshold=2, shares=3)
    neither = _recovery_meta()

    for context, meta, expected in (
        ({}, printed, "it holds the passphrase, so it can restore the backup by itself"),
        ({}, split, "you also need the passphrase, or 2 of 3 shards"),
        ({}, neither, "you also need the passphrase or enough shards"),
        (
            UPDATE,
            neither,
            "you also need the passphrase. The original backup says how to get it.",
        ),
    ):
        with subtests.test(expected=expected):
            instructions = build_instruction_copy(
                doc_type="recovery", context=context, recovery_meta=meta
            )
            assert expected in instructions.lines[-1]

    printed_copy = build_copy_bundle(doc_type="recovery", context={}, recovery_meta=printed)
    assert "The passphrase is printed in it." in str(printed_copy["warning_body"])
    split_copy = build_copy_bundle(doc_type="recovery", context={}, recovery_meta=split)
    assert "the passphrase, or 2 of 3 shards" in str(split_copy["warning_body"])
    assert "printed" not in str(split_copy["warning_body"])
    assert printed_copy["strip_notice"] == "The passphrase is printed in this document"
    assert (
        split_copy["strip_notice"] == "To restore, you also need the passphrase, or 2 of 3 shards"
    )
    assert split_copy["header_guidance"] == "Keep apart from main document and shards"


def test_recovery_checklist_names_everything_the_holder_needs(subtests) -> None:
    for context, meta, expected in (
        ({}, _recovery_meta(threshold=2, shares=3), "[ ] The passphrase, or 2 of 3 shards."),
        ({}, _recovery_meta(), "[ ] The passphrase or enough shards."),
        (
            _update("cumulative"),
            None,
            "[ ] The original backup and the passphrase. The original backup says how to get it.",
        ),
        (
            _update("incremental"),
            None,
            "[ ] The original backup, every earlier update, and the passphrase. "
            "The original backup says how to get it.",
        ),
    ):
        with subtests.test(expected=expected):
            copy = build_copy_bundle(doc_type="recovery", context=context, recovery_meta=meta)
            checklist = copy["workspace_checklist"]
            assert isinstance(checklist, tuple)
            assert checklist[-1] == expected
            # Scanned codes and typed text of one document cannot be combined.
            assert "main document" not in " ".join(checklist)


def test_no_sheet_names_shards_that_do_not_exist(subtests) -> None:
    printed = _recovery_meta(passphrase="one two three")
    for doc_type, context, meta in (
        # A main document and an update do not know whether the backup has shards.
        ("main", {}, None),
        ("main", REBUILT, None),
        ("main", UPDATE, None),
        ("recovery", UPDATE, None),
        ("recovery", {}, printed),
        ("recovery", REBUILT, printed),
        ("kit_index", _inventory(), None),
        ("kit_index", {**_inventory(), **REBUILT}, None),
    ):
        with subtests.test(doc_type=doc_type, context=context):
            copy = build_copy_bundle(doc_type=doc_type, context=context, recovery_meta=meta)
            lines = build_instruction_copy(
                doc_type=doc_type, context=context, recovery_meta=meta
            ).lines
            assert "shard" not in " ".join(map(str, (*copy.values(), *lines))).lower()


def test_backup_with_shards_keeps_them_apart(subtests) -> None:
    for prefix, signing_keys in (("", 0), ("", 2), ("RB-", 1)):
        with subtests.test(prefix=prefix, signing_keys=signing_keys):
            index = build_copy_bundle(
                doc_type="kit_index",
                context=_inventory(passphrases=2, signing_keys=signing_keys, prefix=prefix),
            )
            assert index["footer_guidance"] == "Keep apart from recovery document and shards"
            assert "Keep the list apart from the shards and the recovery document." in str(
                index["warning_body"]
            )


def test_id_check_names_the_document_with_the_same_id(subtests) -> None:
    for context, document in (
        ({}, "main"),
        (REBUILT, "main"),
        (_update("cumulative"), "update"),
    ):
        with subtests.test(context=context):
            copy = build_copy_bundle(doc_type="recovery", context=context)
            assert (
                copy["document_id_check"] == f"Check that this ID matches your {document} document."
            )


def test_replacement_shards_warn_against_destroying_older_ones(subtests) -> None:
    for doc_type, tested in (
        ("shard", "restored once"),
        ("signing_key_shard", "recovered the signing key once"),
    ):
        with subtests.test(doc_type=doc_type):
            copy = build_copy_bundle(
                doc_type=doc_type,
                context={"origin": {"kind": "replacement_recovery"}},
                shard=ShardPosition(index=3, total=3, threshold=2),
            )
            assert (
                copy["replacement_warning"]
                == f"Do not destroy any older shard until you have {tested} with the shards you "
                "will keep."
            )
            assert str(copy["replacement_warning"]) in str(copy["warning_body"])


def test_main_and_index_identify_what_was_printed():
    main = build_copy_bundle(doc_type="main", context={})
    assert main["title"] == "Main Document"
    assert main["subtitle"] == "Your encrypted files as QR codes"
    assert main["header_guidance"] == "Keep apart from the other backup documents"
    assert main["segment_prefix"] == "Segment"
    assert (
        main["strip_notice"]
        == "To restore, you also need the passphrase: see the recovery document"
    )
    index = build_copy_bundle(doc_type="kit_index", context={})
    assert index["title"] == "Recovery Kit Index"
    assert index["subtitle"] == "What was printed and where it is kept"
    assert index["handling_log_label"] == "Handling Log"


def test_update_documents_explain_what_is_encrypted_and_which_updates_to_keep():
    main = build_copy_bundle(doc_type="main", context=UPDATE)
    assert main["title"] == "Update Document"
    assert main["subtitle"] == "Update 02 - Added and replaced files"
    assert main["header_guidance"] == "Keep original + all updates through this one"
    assert main["security_notice_body"] == (
        "It holds changes to your backup, encrypted. It cannot restore your files by itself."
    )
    recovery = build_copy_bundle(doc_type="recovery", context=UPDATE)
    assert main["origin_badge"] == recovery["origin_badge"] == "Update 02"
    assert recovery["subtitle"] == "Update 02 - Encrypted files as text"
    assert "decrypted" not in " ".join(map(str, recovery.values())).lower()
    original = "To restore, you also need the original backup and the passphrase"
    for context in (_update("cumulative"), _update("incremental", index=1)):
        assert build_copy_bundle(doc_type="main", context=context)["strip_notice"] == original
    assert build_copy_bundle(doc_type="main", context=_update("incremental"))["strip_notice"] == (
        "To restore, you also need the original backup, every earlier update, and the passphrase"
    )


def test_shards_identify_their_position_and_what_they_recover():
    shard = build_copy_bundle(doc_type="shard", context={}, shard=ShardPosition(2, 5, 3))
    assert shard["title"] == "Shard Document"
    assert shard["subtitle"] == "Shard 2 of 5"
    assert "shard 2 of 5" in shard["warning_body"]
    assert "you need any 3 of the 5 shards" in shard["warning_body"]
    signing = build_copy_bundle(
        doc_type="signing_key_shard", context={}, shard=ShardPosition(4, 7, 7)
    )
    assert signing["title"] == "Signing Key Shard"
    assert signing["subtitle"] == "Signing key shard 4 of 7"
    assert signing["key_share_label"] == "Shard"
    for kind, threshold, notice in (
        ("shard", 2, "Passphrase shard 1 of 3: keep it apart from the other shards"),
        ("signing_key_shard", 1, "Signing key shard 1 of 3: it recovers the signing key by itself"),
    ):
        copy = build_copy_bundle(doc_type=kind, context={}, shard=ShardPosition(1, 3, threshold))
        assert copy["strip_notice"] == notice


def test_rebuilt_documents_identify_the_backup(subtests):
    for kind, shard, title, field, words in (
        ("main", None, "Rebuilt Backup Main Document", "subtitle", "backup"),
        ("recovery", None, "Recovery Document", "warning_body", "rebuilt backup"),
        ("kit_index", None, "Rebuilt Backup Recovery Kit Index", "warning_body", "rebuilt backup"),
        (
            "shard",
            ShardPosition(1, 3, 2),
            "Rebuilt Backup Shard Document",
            "warning_body",
            "backup shard",
        ),
    ):
        with subtests.test(kind=kind):
            copy = build_copy_bundle(doc_type=kind, context=REBUILT, shard=shard)
            assert copy["title"] == title
            assert copy["origin_badge"] == "Rebuilt Backup"
            assert words in copy[field]
    signing = build_copy_bundle(
        doc_type="signing_key_shard", context=REBUILT, shard=ShardPosition(4, 7, 7)
    )
    assert signing["title"] == "Rebuilt Backup Signing Key Shard"
    assert signing["subtitle"] == "Rebuilt Backup - Signing key shard 4 of 7"
    assert signing["origin_badge"] == "Rebuilt Backup"


@pytest.mark.parametrize("build", [build_copy_bundle, build_instruction_copy])
def test_copy_refuses_unknown_documents_and_partial_shard_positions(build):
    with pytest.raises(ValueError, match="unsupported render doc_type"):
        build(doc_type="unknown", context={})
    for kind in SHARD_KINDS:
        with pytest.raises(ValueError, match="shard position is required"):
            build(doc_type=kind, context={"shard_index": 2, "shard_total": 5})


def _update(mode: str, *, index: int = 2) -> dict[str, object]:
    return {"origin": {"kind": "extension", "extension_index": index, "update_mode": mode}}


def _shards(key_type: str, count: int) -> list[ShardPayload]:
    return [
        ShardPayload(
            share_index=index,
            threshold=1,
            share_count=count,
            key_type=key_type,
            share=b"s" * 16,
            secret_len=16,
            doc_hash=b"d" * 32,
            sign_pub=b"p" * 32,
            signature=b"g" * 64,
        )
        for index in range(1, count + 1)
    ]


def _inventory(
    *, passphrases: int = 0, signing_keys: int = 0, prefix: str = ""
) -> dict[str, object]:
    """List the printed documents as the backup run does."""

    return {
        "inventory_rows": build_recovery_kit_index_inventory_rows(
            shard_payloads=_shards(KEY_TYPE_PASSPHRASE, passphrases),
            signing_key_shard_payloads=_shards(KEY_TYPE_SIGNING_SEED, signing_keys),
            recovery_document_has_passphrase=not passphrases,
            component_id_prefix=prefix,
        )
    }


def _recovery_meta(
    *, passphrase: str | None = None, threshold: int | None = None, shares: int | None = None
) -> RecoveryMeta:
    return build_recovery_meta(
        passphrase=passphrase,
        quorum_threshold=threshold,
        quorum_shares=shares,
        signing_pub=None,
    )
