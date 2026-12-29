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

import unittest

from ethernity.crypto.sharding import KEY_TYPE_PASSPHRASE, KEY_TYPE_SIGNING_SEED, ShardPayload
from ethernity.render.copy_catalog import build_copy_bundle, build_instruction_copy
from ethernity.render.recovery_kit_index import build_recovery_kit_index_inventory_rows
from ethernity.render.recovery_meta import RecoveryMeta, build_recovery_meta
from ethernity.render.types import ShardPosition
from tests.support.samples import SHARD_KINDS


class TestCopyCatalog(unittest.TestCase):
    def test_instruction_copy_preserves_document_specific_instructions(self) -> None:
        expected_lines = {
            "main": (
                "Scan every QR code, in any order.",
                "Check that no segment number is missing.",
                "If a code will not scan, start again and type every line of the recovery "
                "document.",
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
            with self.subTest(doc_type=doc_type):
                instructions = build_instruction_copy(doc_type=doc_type, context={})
                self.assertEqual(instructions.label, "Instructions")
                self.assertEqual(instructions.lines, lines)

        # The index also counts the codes of the main document, so it names the kit.
        index = build_instruction_copy(doc_type="kit_index", context={})
        self.assertEqual(index.label, "How to rebuild the recovery kit")
        self.assertEqual(
            index.lines,
            (
                "Copy START 01, then START 02 of the recovery kit into one plain-text file.",
                "Save as start.html and open it in a browser.",
                "Paste the other codes into the page in any order.",
                "Choose Save recovery kit, then open the downloaded HTML.",
            ),
        )

    def test_shard_instruction_copy_formats_context_for_both_shard_types(self) -> None:
        shard = ShardPosition(index=2, total=5, threshold=3)
        self.assertEqual(
            build_instruction_copy(doc_type="shard", context={}, shard=shard).lines,
            (
                "This shard alone cannot recover the passphrase.",
                "To restore without the passphrase, you need any 3 of the 5 shards and the "
                "backup pages.",
                "Keep it apart from the recovery document and the other shards.",
            ),
        )
        self.assertEqual(
            build_instruction_copy(doc_type="signing_key_shard", context={}, shard=shard).lines,
            (
                "This shard alone cannot recover the signing key.",
                "You can recover it with any 3 of the 5 shards. Keep them apart.",
                "The signing key signs new shards and updates. It cannot open your files.",
            ),
        )

    def test_shard_copy_counts_the_shards_that_are_needed(self) -> None:
        for threshold, total, needed in (
            (1, 1, "only this shard"),
            (1, 3, "any one of the 3 shards"),
            (2, 3, "any 2 of the 3 shards"),
            (3, 3, "all 3 shards"),
        ):
            with self.subTest(threshold=threshold, total=total):
                shard = ShardPosition(index=1, total=total, threshold=threshold)
                lines = build_instruction_copy(doc_type="shard", context={}, shard=shard).lines
                alone = "can recover" if threshold == 1 else "cannot recover"
                self.assertIn(f"This shard alone {alone}", lines[0])
                self.assertIn(f"you need {needed} and the backup pages", lines[1])
                self.assertEqual("the other shards" in lines[2], total > 1)

    def test_single_shard_is_named_in_words(self) -> None:
        rebuilt = {"origin": {"kind": "rebuilt_backup"}}
        replacement = {"origin": {"kind": "replacement_recovery"}}
        shard = ShardPosition(index=1, total=1, threshold=1)
        for origin, name, of_set in (
            ({}, "The only", ""),
            (rebuilt, "The only", " of the rebuilt backup"),
            # Older shards can still work, so only the subtitle, which names the set, says "only".
            (replacement, "Replacement", " of the replacement set"),
        ):
            for doc_type, secret in (("shard", "passphrase"), ("signing_key_shard", "signing key")):
                with self.subTest(doc_type=doc_type, origin=origin):
                    copy = build_copy_bundle(doc_type=doc_type, context=origin, shard=shard)
                    lines = build_instruction_copy(
                        doc_type=doc_type, context=origin, shard=shard
                    ).lines
                    self.assertEqual(copy["subtitle"], f"The only {secret} shard{of_set}")
                    self.assertEqual(
                        copy["strip_notice"],
                        f"{name} {secret} shard: it recovers the {secret} by itself",
                    )
                    self.assertEqual(copy["qr_caption"], f"{name} {secret} shard")
                    self.assertEqual(copy["shard_heading"], f"{secret.capitalize()} shard")
                    self.assertEqual(copy["shards_needed"], "Needed: only this shard")
                    self.assertNotIn("1 of 1", " ".join(map(str, (*copy.values(), *lines))))
        copy = build_copy_bundle(doc_type="shard", context={}, shard=shard)
        self.assertIn("This is the only passphrase shard. ", str(copy["warning_body"]))

        meta = _recovery_meta(threshold=1, shares=1)
        recovery = build_copy_bundle(doc_type="recovery", context={}, recovery_meta=meta)
        lines = build_instruction_copy(doc_type="recovery", context={}, recovery_meta=meta).lines
        self.assertIn("the passphrase or its only shard", lines[-1])
        self.assertNotIn("1 of 1", " ".join(map(str, (*recovery.values(), *lines))))

    def test_shard_sheet_counts_the_shards_of_a_larger_set(self) -> None:
        for index, total, threshold in ((1, 3, 1), (2, 3, 2), (255, 255, 255)):
            with self.subTest(index=index, total=total):
                shard = ShardPosition(index=index, total=total, threshold=threshold)
                copy = build_copy_bundle(doc_type="signing_key_shard", context={}, shard=shard)
                self.assertEqual(copy["qr_caption"], f"Shard {index} of {total}")
                self.assertEqual(copy["shard_heading"], f"Shard {index:02d}")
                self.assertEqual(copy["shards_needed"], f"Needed: {threshold} of {total} shards")

    def test_recovery_copy_says_what_else_the_holder_needs(self) -> None:
        extension = {"origin": {"kind": "extension", "extension_index": 2}}
        printed = _recovery_meta(passphrase="one two three")
        split = _recovery_meta(threshold=2, shares=3)
        neither = _recovery_meta()

        for context, meta, expected in (
            ({}, printed, "it holds the passphrase, so it can restore the backup by itself"),
            ({}, split, "you also need the passphrase, or 2 of 3 shards"),
            ({}, neither, "you also need the passphrase or enough shards"),
            (
                extension,
                neither,
                "you also need the passphrase. The original backup says how to get it.",
            ),
        ):
            with self.subTest(expected=expected):
                instructions = build_instruction_copy(
                    doc_type="recovery", context=context, recovery_meta=meta
                )
                self.assertIn(expected, instructions.lines[-1])

        printed_copy = build_copy_bundle(doc_type="recovery", context={}, recovery_meta=printed)
        self.assertIn("The passphrase is printed in it.", str(printed_copy["warning_body"]))
        split_copy = build_copy_bundle(doc_type="recovery", context={}, recovery_meta=split)
        self.assertIn("the passphrase, or 2 of 3 shards", str(split_copy["warning_body"]))
        self.assertNotIn("printed", str(split_copy["warning_body"]))

    def test_recovery_checklist_names_everything_the_holder_needs(self) -> None:
        for context, meta, expected in (
            ({}, _recovery_meta(threshold=2, shares=3), "[ ] The passphrase, or 2 of 3 shards."),
            ({}, _recovery_meta(), "[ ] The passphrase or enough shards."),
            (
                _update("cumulative"),
                None,
                "[ ] The original backup and the passphrase. "
                "The original backup says how to get it.",
            ),
            (
                _update("incremental"),
                None,
                "[ ] The original backup, every earlier update, and the passphrase. "
                "The original backup says how to get it.",
            ),
        ):
            with self.subTest(expected=expected):
                copy = build_copy_bundle(doc_type="recovery", context=context, recovery_meta=meta)
                checklist = copy["workspace_checklist"]
                assert isinstance(checklist, tuple)
                self.assertEqual(checklist[-1], expected)
                # Scanned codes and typed text of one document cannot be combined.
                self.assertNotIn("main document", " ".join(checklist))

    def test_no_sheet_names_shards_that_do_not_exist(self) -> None:
        printed = _recovery_meta(passphrase="one two three")
        update = {"origin": {"kind": "extension", "extension_index": 2}}
        rebuilt = {"origin": {"kind": "rebuilt_backup"}}
        for doc_type, context, meta in (
            # A main document and an update do not know whether the backup has shards.
            ("main", {}, None),
            ("main", rebuilt, None),
            ("main", update, None),
            ("recovery", update, None),
            ("recovery", {}, printed),
            ("recovery", rebuilt, printed),
            ("kit_index", _inventory(), None),
            ("kit_index", {**_inventory(), **rebuilt}, None),
        ):
            with self.subTest(doc_type=doc_type, context=context):
                copy = build_copy_bundle(doc_type=doc_type, context=context, recovery_meta=meta)
                lines = build_instruction_copy(
                    doc_type=doc_type, context=context, recovery_meta=meta
                ).lines
                self.assertNotIn("shard", " ".join(map(str, (*copy.values(), *lines))).lower())

    def test_backup_with_shards_keeps_them_apart(self) -> None:
        split = build_copy_bundle(
            doc_type="recovery", context={}, recovery_meta=_recovery_meta(threshold=2, shares=3)
        )
        self.assertEqual(split["header_guidance"], "Keep apart from main document and shards")
        for prefix, signing_keys in (("", 0), ("", 2), ("RB-", 1)):
            with self.subTest(prefix=prefix, signing_keys=signing_keys):
                index = build_copy_bundle(
                    doc_type="kit_index",
                    context=_inventory(passphrases=2, signing_keys=signing_keys, prefix=prefix),
                )
                self.assertEqual(
                    index["footer_guidance"], "Keep apart from recovery document and shards"
                )
                self.assertIn(
                    "Keep the list apart from the shards and the recovery document.",
                    str(index["warning_body"]),
                )

    def test_id_check_names_the_document_with_the_same_id(self) -> None:
        for context, document in (
            ({}, "main"),
            ({"origin": {"kind": "rebuilt_backup"}}, "main"),
            (_update("cumulative"), "update"),
        ):
            with self.subTest(context=context):
                copy = build_copy_bundle(doc_type="recovery", context=context)
                self.assertEqual(
                    copy["document_id_check"],
                    f"Check that this ID matches your {document} document.",
                )

    def test_replacement_shards_warn_against_destroying_older_ones(self) -> None:
        for doc_type, tested in (
            ("shard", "restored once"),
            ("signing_key_shard", "recovered the signing key once"),
        ):
            with self.subTest(doc_type=doc_type):
                copy = build_copy_bundle(
                    doc_type=doc_type,
                    context={"origin": {"kind": "replacement_recovery"}},
                    shard=ShardPosition(index=3, total=3, threshold=2),
                )
                self.assertEqual(
                    copy["replacement_warning"],
                    f"Do not destroy any older shard until you have {tested} with the shards you "
                    "will keep.",
                )
                self.assertIn(str(copy["replacement_warning"]), str(copy["warning_body"]))

    def test_main_bundle_contains_document_specific_copy(self) -> None:
        copy = build_copy_bundle(doc_type="main", context={})
        self.assertEqual(copy["title"], "Main Document")
        self.assertEqual(copy["subtitle"], "Your encrypted files as QR codes")
        self.assertEqual(copy["header_guidance"], "Keep apart from the other backup documents")
        self.assertEqual(copy["segment_prefix"], "Segment")

    def test_extension_main_bundle_is_origin_aware(self) -> None:
        copy = build_copy_bundle(
            doc_type="main",
            context={"origin": {"kind": "extension", "extension_index": 2}},
        )
        self.assertEqual(copy["title"], "Update Document")
        self.assertEqual(copy["subtitle"], "Update 02 - Added and replaced files")
        self.assertEqual(copy["origin_badge"], "Update 02")
        self.assertEqual(copy["header_guidance"], "Keep original + all updates through this one")
        self.assertEqual(
            copy["security_notice_body"],
            "It holds changes to your backup, encrypted. It cannot restore your files by itself.",
        )

    def test_extension_recovery_bundle_describes_the_encrypted_text(self) -> None:
        copy = build_copy_bundle(
            doc_type="recovery",
            context={"origin": {"kind": "extension", "extension_index": 2}},
        )
        self.assertEqual(copy["origin_badge"], "Update 02")
        self.assertEqual(copy["subtitle"], "Update 02 - Encrypted files as text")
        self.assertNotIn("decrypted", " ".join(map(str, copy.values())).lower())

    def test_rebuild_recovery_bundle_is_origin_aware(self) -> None:
        copy = build_copy_bundle(
            doc_type="recovery",
            context={"origin": {"kind": "rebuilt_backup", "extension_index": None}},
        )
        self.assertEqual(copy["title"], "Recovery Document")
        self.assertEqual(copy["origin_badge"], "Rebuilt Backup")
        self.assertIn("rebuilt backup", copy["warning_body"].lower())

    def test_rebuild_main_bundle_is_origin_aware(self) -> None:
        copy = build_copy_bundle(
            doc_type="main",
            context={"origin": {"kind": "rebuilt_backup", "extension_index": None}},
        )
        self.assertEqual(copy["title"], "Rebuilt Backup Main Document")
        self.assertEqual(copy["origin_badge"], "Rebuilt Backup")
        self.assertIn("backup", copy["subtitle"].lower())

    def test_shard_copy_refuses_to_guess_a_missing_position(self) -> None:
        for doc_type in SHARD_KINDS:
            with self.subTest(doc_type=doc_type):
                with self.assertRaisesRegex(ValueError, "shard position is required"):
                    build_copy_bundle(doc_type=doc_type, context={"shard_index": 2})
                with self.assertRaisesRegex(ValueError, "shard position is required"):
                    build_instruction_copy(doc_type=doc_type, context={"shard_total": 5})

    def test_shard_bundle_formats_dynamic_warning(self) -> None:
        copy = build_copy_bundle(
            doc_type="shard",
            context={},
            shard=ShardPosition(index=2, total=5, threshold=3),
        )
        self.assertEqual(copy["title"], "Shard Document")
        self.assertEqual(copy["subtitle"], "Shard 2 of 5")
        self.assertIn("shard 2 of 5", copy["warning_body"])
        self.assertIn("you need any 3 of the 5 shards", copy["warning_body"])

    def test_signing_key_shard_bundle_formats_dynamic_subtitle(self) -> None:
        copy = build_copy_bundle(
            doc_type="signing_key_shard",
            context={},
            shard=ShardPosition(index=4, total=7, threshold=7),
        )
        self.assertEqual(copy["title"], "Signing Key Shard")
        self.assertEqual(copy["subtitle"], "Signing key shard 4 of 7")
        self.assertEqual(copy["key_share_label"], "Shard")

    def test_rebuild_signing_key_shard_bundle_mentions_backup(self) -> None:
        copy = build_copy_bundle(
            doc_type="signing_key_shard",
            context={"origin": {"kind": "rebuilt_backup", "extension_index": None}},
            shard=ShardPosition(index=4, total=7, threshold=7),
        )
        self.assertEqual(copy["title"], "Rebuilt Backup Signing Key Shard")
        self.assertEqual(
            copy["subtitle"],
            "Rebuilt Backup - Signing key shard 4 of 7",
        )
        self.assertEqual(copy["origin_badge"], "Rebuilt Backup")

    def test_rebuild_shard_bundle_mentions_backup(self) -> None:
        copy = build_copy_bundle(
            doc_type="shard",
            context={"origin": {"kind": "rebuilt_backup", "extension_index": None}},
            shard=ShardPosition(index=1, total=3, threshold=2),
        )
        self.assertEqual(copy["title"], "Rebuilt Backup Shard Document")
        self.assertEqual(copy["origin_badge"], "Rebuilt Backup")
        self.assertIn("backup shard", copy["warning_body"].lower())

    def test_kit_index_bundle_contains_expected_copy(self) -> None:
        copy = build_copy_bundle(doc_type="kit_index", context={})
        self.assertEqual(copy["title"], "Recovery Kit Index")
        self.assertEqual(copy["subtitle"], "What was printed and where it is kept")
        self.assertEqual(copy["handling_log_label"], "Handling Log")

    def test_rebuild_kit_index_bundle_mentions_backup(self) -> None:
        copy = build_copy_bundle(
            doc_type="kit_index",
            context={"origin": {"kind": "rebuilt_backup", "extension_index": None}},
        )
        self.assertEqual(copy["title"], "Rebuilt Backup Recovery Kit Index")
        self.assertEqual(copy["origin_badge"], "Rebuilt Backup")
        self.assertIn("rebuilt backup", copy["warning_body"].lower())

    def test_strip_notice_names_what_the_holder_needs(self) -> None:
        alone, one_of_three = (
            ShardPosition(index=1, total=3, threshold=threshold) for threshold in (1, 2)
        )
        for doc_type, context, shard, meta, expected in (
            (
                "main",
                {},
                None,
                None,
                "To restore, you also need the passphrase: see the recovery document",
            ),
            (
                "main",
                _update("cumulative"),
                None,
                None,
                "To restore, you also need the original backup and the passphrase",
            ),
            (
                "main",
                _update("incremental", index=1),
                None,
                None,
                "To restore, you also need the original backup and the passphrase",
            ),
            (
                "main",
                _update("incremental"),
                None,
                None,
                "To restore, you also need the original backup, every earlier update, "
                "and the passphrase",
            ),
            (
                "recovery",
                {},
                None,
                _recovery_meta(passphrase="one two three"),
                "The passphrase is printed in this document",
            ),
            (
                "recovery",
                {},
                None,
                _recovery_meta(threshold=2, shares=3),
                "To restore, you also need the passphrase, or 2 of 3 shards",
            ),
            (
                "shard",
                {},
                one_of_three,
                None,
                "Passphrase shard 1 of 3: keep it apart from the other shards",
            ),
            (
                "signing_key_shard",
                {},
                alone,
                None,
                "Signing key shard 1 of 3: it recovers the signing key by itself",
            ),
        ):
            with self.subTest(doc_type=doc_type, expected=expected):
                copy = build_copy_bundle(
                    doc_type=doc_type, context=context, shard=shard, recovery_meta=meta
                )
                self.assertEqual(copy["strip_notice"], expected)
                self.assertNotRegex(str(copy["strip_notice"]), r"\d\.")

    def test_unknown_doc_type_raises(self) -> None:
        with self.assertRaisesRegex(ValueError, "unsupported render doc_type"):
            build_copy_bundle(doc_type="unknown", context={})
        with self.assertRaisesRegex(ValueError, "unsupported render doc_type"):
            build_instruction_copy(doc_type="unknown", context={})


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


if __name__ == "__main__":
    unittest.main()
