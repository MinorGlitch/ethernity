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

from __future__ import annotations

from tests.e2e._frozen_profile_test import FrozenProfileTestCase, FrozenSheets


class TestStableV1FrozenBase64(FrozenProfileTestCase):
    __test__ = True
    PROFILE_NAME = "base64"
    FROZEN_SHEETS = {
        "sharded_embedded": FrozenSheets(
            doc_hash="0522006797413275e7c272fdee459c211fc9dcf3468b7485ff2679c4c4c2d1aa",
            sign_pub="5e2efad0ac28da975da502d1329b1a12998385d61593f372dae4c45622644669",
            passphrase=(2, 3, 29),
        ),
        "sharded_signing_sharded": FrozenSheets(
            doc_hash="d7f460c1b2974b4e197c994e6545e4bde6a8148b0092d0910bc1cacf92b426f5",
            sign_pub="7eb59879df54f2cea369dbe0444eb22fdb79e08f2022209016952d7f10c26aca",
            passphrase=(2, 3, 29),
            signing_key=(1, 2, 32),
        ),
    }

    def test_representative_frozen_pdf_backup_recovers(self) -> None:
        self._verify_representative_frozen_pdf_backup_recovers()


class TestStableV1FrozenRaw(FrozenProfileTestCase):
    __test__ = True
    PROFILE_NAME = "raw"
    FROZEN_SHEETS = {
        "sharded_embedded": FrozenSheets(
            doc_hash="4c285a1cd9ca7aec3fc0c55c7e0856772bd1d6145e4f822fd82a276e75ed928c",
            sign_pub="14f8c345300fffb58c1a2b753b6d26915da05feea5dedd40cf9e6d5714d98f49",
            passphrase=(2, 3, 29),
        ),
        "sharded_signing_sharded": FrozenSheets(
            doc_hash="07b35e02100afefcf40e2bab474a254ca7e8ebb08ce5348152a57ebc7b3545f3",
            sign_pub="3e5ad6341b7e868b9da75ea3d4ae211244b9c950443e07e9a552290423582716",
            passphrase=(2, 3, 29),
            signing_key=(1, 2, 32),
        ),
    }

    def test_legacy_signing_key_replacement_shard_supports_followup_replacement(self) -> None:
        self._verify_followup_replacement(replace_one=True)


class TestStableV1_1FrozenBase64(FrozenProfileTestCase):
    __test__ = True
    FIXTURE_VERSION = "v1_1"
    PROFILE_NAME = "base64"


class TestStableV1_1FrozenRaw(FrozenProfileTestCase):
    __test__ = True
    FIXTURE_VERSION = "v1_1"
    PROFILE_NAME = "raw"

    def test_representative_frozen_pdf_backup_recovers(self) -> None:
        self._verify_representative_frozen_pdf_backup_recovers()

    def test_replacement_signing_key_shards_support_followup_replacement(self) -> None:
        self._verify_followup_replacement(replace_one=False)

    def test_replacement_signing_key_shards_reject_mixed_sets_at_threshold(self) -> None:
        self._reject_mixed_signing_shards()

    def test_replacement_passphrase_shards_reject_mixed_sets_at_threshold(self) -> None:
        self._reject_mixed_passphrase_shards()
