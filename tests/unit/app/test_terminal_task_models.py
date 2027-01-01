from __future__ import annotations

import copy
from pathlib import Path

import pytest
from hypothesis import example, given, settings, strategies as st
from pydantic import ValidationError

from ethernity.app.desk import file_scan
from ethernity.app.desk.backup_edits import (
    BackupEdits,
    edit_files,
    set_own_passphrase,
    set_passphrase_words,
)
from ethernity.app.desk.defaults import follow_saved_settings
from ethernity.app.desk.held_work import held_work
from ethernity.app.desk.preferences import SETTINGS, SettingsTaskState, save_settings
from ethernity.app.desk.screens.backup_choices import key_rows, step_choice
from ethernity.app.desk.task_types import TaskModels
from ethernity.config import get_config_snapshot
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.encoding.framing import DOC_ID_LEN, FrameType, encode_frame
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.backup.request import BackupDestination, BackupRequest
from ethernity.jobs.backup.service import prepare_backup_run
from ethernity.jobs.kit.service import KitRequest, check_kit
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.restore.service import RestoreRequest, restore
from ethernity.jobs.shared.backup_facts import SheetQuorum
from ethernity.jobs.shared.issues import JobValidationError
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from tests.support.backups import frame


def _fallback_text_frame() -> str:
    return encode_zbase32(encode_frame(frame(doc_id=b"\x11" * DOC_ID_LEN)))


def test_settings_task_rejects_an_unknown_field() -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        SettingsTaskState(made_up_feature=True)


def test_backup_requires_files() -> None:
    assert [issue.code for issue in BackupRequest().issues()] == ["BACKUP_FILES_REQUIRED"]


def test_a_default_backup_with_files_needs_no_warnings() -> None:
    state = BackupRequest(input_paths=[Path("secrets.txt")], output_dir=Path("backup-out"))
    assert state.issues() == ()
    assert state.warnings() == ()


def test_a_count_below_the_threshold_is_accepted_only_for_passphrase_recovery() -> None:
    state = BackupRequest(recovery_method="single_phrase", shard_count=0)

    assert state.facts().recovery is None
    with pytest.raises(ValidationError, match="count must be at least the threshold"):
        BackupRequest(recovery_method="custom_shards", shard_count=0)
    with pytest.raises(ValidationError, match="count must be at least the threshold"):
        BackupRequest(recovery_method="custom_shards", shard_threshold=3, shard_count=2)
    with pytest.raises(ValidationError, match="count must be at least 1"):
        BackupRequest(recovery_method="single_phrase", shard_count=-1)


def test_backup_task_exposes_and_validates_advanced_signing_key_options() -> None:
    state = BackupRequest(
        input_paths=[Path("secrets.txt")],
        output_dir=Path("backup-out"),
        signing_key_mode="sharded",
        signing_key_shard_threshold=3,
        signing_key_shard_count=5,
        passphrase_words=18,
        base_dir=Path("."),
        qr_chunk_size=384,
    )

    assert state.issues() == ()
    assert [warning.code for warning in state.warnings()] == ["BACKUP_CUSTOM_QR_DENSITY"]
    assert state.facts().signing_recovery == SheetQuorum(3, 5)


def test_backup_task_rejects_nonprintable_direct_passphrase_but_allows_sharding() -> None:
    with pytest.raises(ValueError, match="manually enterable printable text"):
        BackupRequest(recovery_method="single_phrase", passphrase="alpha\nbeta")

    state = BackupRequest(recovery_method="recommended_shards", passphrase="alpha\nbeta")

    assert state.passphrase == "alpha\nbeta"


def test_task_models_reject_quorum_counts_above_shamir_limit() -> None:
    with pytest.raises(ValidationError):
        BackupRequest(shard_count=256)
    with pytest.raises(ValidationError):
        BackupRequest(signing_key_shard_threshold=2, signing_key_shard_count=256)


def test_backup_task_blocks_incompatible_signing_key_options() -> None:
    state = BackupRequest(
        input_paths=[Path("secrets.txt")],
        output_dir=Path("backup-out"),
        recovery_method="single_phrase",
        signing_key_mode="sharded",
    )

    assert [issue.code for issue in state.issues()] == [
        "BACKUP_SIGNING_KEY_SHARDS_REQUIRE_RECOVERY_DOCS"
    ]


def test_restore_needs_a_source_unlock_inputs_and_a_destination() -> None:
    assert [issue.code for issue in RestoreRequest().issues()] == [
        "RESTORE_SOURCE_REQUIRED",
        "RESTORE_UNLOCK_REQUIRED",
        "RESTORE_OUTPUT_REQUIRED",
    ]


def test_restore_task_accepts_pasted_recovery_text() -> None:
    state = RestoreRequest(
        inputs=RecoveryInputs(recovery_text=_fallback_text_frame(), passphrase="secret"),
        output_path=Path("recovered"),
    )

    assert state.issues() == ()
    args = state.inputs
    assert args.recovery_text_file is None
    assert len(args.parsed_recovery_text().require_frames()) == 1


def test_restore_checks_scans_and_conflicting_signatures(tmp_path: Path) -> None:
    destination = tmp_path / "recovered"
    state = RestoreRequest(
        inputs=RecoveryInputs(source_paths=[Path("scans")], passphrase="secret"),
        output_path=destination,
    )
    assert state.issues() == ()
    assert state.warnings() == ()

    state.inputs.auth_text_file = Path("auth.txt")
    state.allow_unsigned = True
    assert state.issues() == ()
    assert [warning.code for warning in state.warnings()] == ["RESTORE_UNSIGNED_ALLOWED"]

    state.inputs.auth_payloads_file = Path("auth-payloads.json")
    (issue,) = state.issues()
    assert issue.code == "RESTORE_SIGNATURE_SOURCE_CONFLICT"
    with pytest.raises(JobValidationError) as refused:
        restore(state)
    assert (refused.value.code, refused.value.section) == (issue.code, "source")
    assert not destination.exists()


def test_print_kit_task_is_ready_with_default_output() -> None:
    state = KitRequest()

    assert check_kit(state) is None
    assert str(state.output_path) == "recovery_kit_qr.pdf"


def test_print_kit_task_rejects_invalid_chunk_size() -> None:
    with pytest.raises(ValidationError):
        KitRequest(chunk_size=0)


def test_add_files_task_reports_missing_required_sections() -> None:
    state = AddFilesRequest()

    assert [issue.code for issue in state.issues()] == [
        "ADD_FILES_SOURCE_REQUIRED",
        "ADD_FILES_INPUT_REQUIRED",
        "ADD_FILES_UNLOCK_REQUIRED",
    ]


def test_add_files_task_rejects_removed_folder_identity_field() -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        AddFilesRequest(backup_folder=Path("backup-out"))


def test_a_refused_add_files_task_does_not_repeat_what_it_was_given() -> None:
    with pytest.raises(ValidationError) as refused:
        AddFilesRequest(inputs=RecoveryInputs(passphrase="s3cret"), recovery_threshold=4)

    assert "s3cret" not in str(refused.value)


@pytest.mark.parametrize(
    "source",
    [
        {"source_paths": [Path("renamed.pdf")]},
        {"recovery_text_file": Path("transcribed.txt")},
        {"payloads_file": Path("collected-payloads.txt")},
    ],
)
def test_add_files_requires_freshness_for_every_document_source(source) -> None:
    state = AddFilesRequest(
        inputs=RecoveryInputs(passphrase="secret", **source),
        input_paths=[Path("new-file.txt")],
        output_dir=Path("update-out"),
    )

    assert [issue.code for issue in state.issues()] == ["ADD_FILES_HEAD_TRUST_REQUIRED"]

    state.allow_stale_head = True
    assert state.issues() == ()
    assert [warning.code for warning in state.warnings()] == ["ADD_FILES_STALE_SOURCE_ACCEPTED"]
    assert state.resolved_output_dir() == Path("update-out")
    assert state.new_files == (Path("new-file.txt"),)

    state.allow_stale_head = False
    state.expected_head_doc_hash = "ab" * 32
    assert state.issues() == ()


def test_add_files_automatic_destination_is_deferred_until_verified_review() -> None:
    state = AddFilesRequest(
        inputs=RecoveryInputs(source_paths=[Path("documents")], passphrase="secret"),
        input_paths=[Path("new-file.txt")],
        allow_stale_head=True,
    )

    assert state.issues() == ()
    assert state.resolved_output_dir() is None
    assert state.output_dir is None


def test_add_files_task_decodes_pasted_text_and_forwards_signature_source() -> None:
    state = AddFilesRequest(
        inputs=RecoveryInputs(
            recovery_text=_fallback_text_frame(),
            auth_text_file=Path("signature.txt"),
            passphrase="secret",
        ),
        input_paths=[Path("new-file.txt")],
        output_dir=Path("update-out"),
        allow_stale_head=True,
    )

    assert state.issues() == ()
    selection = state.source_selection()
    assert selection is not None
    (frame,) = selection.inputs.parsed_recovery_text().require_frames()
    assert frame.frame_type == FrameType.MAIN_DOCUMENT
    assert selection.inputs.auth_text_file == Path("signature.txt")
    assert not selection.inputs.source_paths
    assert selection.inputs.recovery_text_file is None


def test_add_files_task_preserves_mixed_document_carriers() -> None:
    state = AddFilesRequest(
        inputs=RecoveryInputs(
            source_paths=[Path("renamed-root.pdf"), Path("scanned-update.png")],
            recovery_text=_fallback_text_frame(),
            recovery_text_file=Path("transcribed.txt"),
            payloads_file=Path("payloads.txt"),
            passphrase="secret",
        ),
        input_paths=[Path("new-file.txt")],
        output_dir=Path("update-out"),
        expected_head_doc_hash="ab" * 32,
    )

    assert state.issues() == ()
    source = state.source_selection()
    assert source is not None and source.source_kind == "recovery_inputs"
    assert source.inputs.source_paths == [Path("renamed-root.pdf"), Path("scanned-update.png")]
    assert len(source.inputs.parsed_recovery_text().require_frames()) == 1
    assert source.inputs.recovery_text_file == Path("transcribed.txt")
    assert source.inputs.payloads_file == Path("payloads.txt")


def test_add_files_task_exposes_advanced_update_options() -> None:
    state = AddFilesRequest(
        inputs=RecoveryInputs(source_paths=[Path("backup-out")], passphrase="secret"),
        output_dir=Path("update-out"),
        input_paths=[Path("new-file.txt")],
        base_dir=Path("."),
        expected_head_doc_hash="ab" * 32,
        qr_chunk_size=384,
    )

    assert state.issues() == ()
    assert [warning.code for warning in state.warnings()] == ["ADD_FILES_CUSTOM_QR_DENSITY"]
    assert state.new_sheets is None
    assert state.resolved_base_dir() == Path(".")


def test_add_files_task_rejects_invalid_qr_chunk_size() -> None:
    with pytest.raises(ValidationError):
        AddFilesRequest(qr_chunk_size=0)


def test_add_files_task_rejects_invalid_recovery_sheet_quorum() -> None:
    with pytest.raises(ValidationError):
        AddFilesRequest(
            create_recovery_sheets=True,
            recovery_threshold=4,
            recovery_sheet_count=3,
        )


def test_rebuild_task_reports_missing_required_sections() -> None:
    state = RebuildRequest()

    assert [issue.code for issue in state.issues()] == [
        "REBUILD_SOURCE_REQUIRED",
        "REBUILD_UNLOCK_REQUIRED",
        "REBUILD_OUTPUT_REQUIRED",
    ]


def test_rebuild_checks_folder_freshness_and_signatures() -> None:
    state = RebuildRequest(
        inputs=RecoveryInputs(passphrase="secret"),
        backup_folder=Path("renamed-documents"),
        output_dir=Path("rebuilt"),
    )

    assert [issue.code for issue in state.issues()] == ["REBUILD_HEAD_TRUST_REQUIRED"]

    state.expected_head_doc_hash = "ab" * 32
    assert state.issues() == ()
    state.expected_head_doc_hash = None
    state.allow_stale_head = True
    assert state.issues() == ()

    state.inputs.auth_payloads_file = Path("auth-payloads.json")
    state.qr_chunk_size = 384
    assert state.issues() == ()
    assert [warning.code for warning in state.warnings()] == [
        "REBUILD_STALE_SOURCE_ACCEPTED",
        "REBUILD_CUSTOM_QR_DENSITY",
    ]
    source = state.source_selection()
    assert source is not None
    assert source.source_kind == "backup_folder"
    assert source.inputs.source_paths == [Path("renamed-documents")]
    assert source.inputs.auth_text_file is None
    assert source.inputs.auth_payloads_file == Path("auth-payloads.json")

    state.inputs.auth_text_file = Path("auth.txt")
    assert [issue.code for issue in state.issues()] == ["REBUILD_SIGNATURE_SOURCE_CONFLICT"]


def test_rebuild_task_rejects_invalid_qr_chunk_size() -> None:
    with pytest.raises(ValidationError):
        RebuildRequest(qr_chunk_size=0)


def test_replace_recovery_docs_task_reports_missing_required_sections() -> None:
    state = ReplacementRecoveryRequest()

    assert [issue.code for issue in state.issues()] == [
        "REPLACE_RECOVERY_SOURCE_REQUIRED",
        "REPLACE_RECOVERY_UNLOCK_REQUIRED",
        "REPLACE_RECOVERY_OUTPUT_REQUIRED",
    ]


def test_replace_recovery_docs_task_ready_with_scan_passphrase_and_output() -> None:
    state = ReplacementRecoveryRequest(
        inputs=RecoveryInputs(source_paths=[Path("scans")], passphrase="secret"),
        output_dir=Path("replacement-docs"),
        allow_stale_head=True,
    )

    assert state.issues() == ()
    assert [warning.code for warning in state.warnings()] == [
        "REPLACE_RECOVERY_STALE_SOURCE_ACCEPTED",
        "REPLACE_RECOVERY_SIGNING_KEY_RECOVERY_OFF",
    ]
    assert (state.recovery_threshold, state.recovery_document_count) == (2, 3)
    assert state.create_passphrase_recovery
    assert not state.makes_signing_key_sheets


def test_replace_recovery_docs_signing_key_count_enables_signing_key_replacements() -> None:
    state = ReplacementRecoveryRequest(
        inputs=RecoveryInputs(
            payloads_file=Path("main_payloads.txt"),
            recovery_payload_files=[Path("recovery_payloads.txt")],
        ),
        signing_key_recovery_payload_files=[Path("signing_payloads.txt")],
        output_dir=Path("replacement-docs"),
        create_passphrase_recovery=False,
        signing_key_replacement_count=1,
    )

    assert state.issues() == ()
    assert state.makes_signing_key_sheets


def test_replace_recovery_docs_accepts_pasted_recovery_text() -> None:
    state = ReplacementRecoveryRequest(
        inputs=RecoveryInputs(recovery_text=_fallback_text_frame(), passphrase="secret"),
        output_dir=Path("replacement-docs"),
    )

    assert state.issues() == ()
    source = state.source_selection()
    assert source is not None and source.source_kind == "recovery_text"
    assert source.inputs.recovery_text_file is None
    assert len(source.inputs.parsed_recovery_text().require_frames()) == 1


def test_replace_recovery_docs_uses_the_chosen_signing_key_quorum() -> None:
    state = ReplacementRecoveryRequest(
        inputs=RecoveryInputs(
            payloads_file=Path("main_payloads.txt"),
            recovery_payload_files=[Path("recovery_payloads.txt")],
        ),
        output_dir=Path("replacement-docs"),
        create_signing_key_recovery=True,
        signing_key_recovery_threshold=3,
        signing_key_recovery_count=5,
    )

    assert state.issues() == ()
    assert state.makes_signing_key_sheets
    assert state.signing_key_recovery_quorum() == (3, 5)


def test_settings_task_reports_unsupported_design() -> None:
    snapshot = get_config_snapshot(DEFAULT_CONFIG_PATH)
    values = copy.deepcopy(snapshot.values)
    values["render"]["style"] = "unknown"
    state = SettingsTaskState(
        values=values,
        options={"render_styles": ("sentinel",)},
    )

    assert [issue.code for issue in state.errors()] == ["SETTINGS_UNSUPPORTED_VALUE"]


def test_settings_descriptors_cover_config_snapshot() -> None:
    snapshot = get_config_snapshot(DEFAULT_CONFIG_PATH)

    descriptor_paths = {setting.path for setting in SETTINGS.values()}

    assert descriptor_paths == _leaf_paths(snapshot.values)


def test_settings_task_saves_a_custom_extension_chunking_profile(tmp_path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_bytes(DEFAULT_CONFIG_PATH.read_bytes())
    state = SettingsTaskState.from_current(config_path)
    state.set_setting_value("extension_chunk_target", 32 * 1024)
    state.set_setting_value("extension_chunk_max", 128 * 1024)
    state.set_setting_value("extension_chunk_min", 64 * 1024)
    assert [issue.code for issue in state.errors()] == ["SETTINGS_EXTENSION_CHUNKING_INVALID"]

    state.set_setting_value("extension_chunk_min", 8 * 1024)
    assert not state.errors()
    assert save_settings(state).problem is None
    assert get_config_snapshot(config_path).values["extension"] == state.values["extension"]


def test_settings_task_writes_common_defaults(tmp_path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    state = SettingsTaskState.from_current(config_path)
    state.set_setting_value("render_style", "sentinel")
    state.set_setting_value("page_size", "LETTER")
    state.set_setting_value("backup_output_dir", "backup-out")

    result = save_settings(state)
    snapshot = get_config_snapshot(config_path)

    assert result.problem is None
    assert not result.settings.save_pending
    assert result.settings.file_path == config_path
    assert snapshot.values["page"]["size"] == "LETTER"
    assert snapshot.values["defaults"]["backup"]["output_dir"] == "backup-out"


def _leaf_paths(value: object, prefix: tuple[str, ...] = ()) -> set[tuple[str, ...]]:
    if isinstance(value, dict):
        paths: set[tuple[str, ...]] = set()
        for key, child in value.items():
            paths.update(_leaf_paths(child, (*prefix, str(key))))
        return paths
    return {prefix}


def _choices(state: BackupRequest) -> tuple[dict[str, object], set[str]]:
    return state.model_dump(), set(state.model_fields_set)


@pytest.mark.parametrize(
    "change",
    [
        lambda state: BackupEdits().set_sheet_count(state, -1),
        lambda state: BackupEdits().set_sheet_count(state, 256),
        lambda state: BackupEdits().set_needed(state, 0),
        lambda state: BackupEdits().set_needed(state, 6),
        lambda state: set_passphrase_words(state, 13),
        lambda state: set_own_passphrase(state, ""),
    ],
)
def test_a_refused_choice_leaves_the_backup_as_it_was(change) -> None:
    state = BackupRequest()
    BackupEdits().set_sheet_count(state, 5)
    set_own_passphrase(state, "private words")
    before = _choices(state)

    issue = change(state)

    assert issue is not None
    assert issue.severity == "error"
    assert "private words" not in repr(issue)
    assert _choices(state) == before


CHOICES = st.one_of(
    st.tuples(st.just("set_sheet_count"), st.integers(-1, 6) | st.sampled_from([255, 256])),
    st.tuples(st.just("set_needed"), st.integers(-1, 7)),
    st.tuples(st.just("set_passphrase_words"), st.sampled_from([0, 12, 13, 24])),
    st.tuples(
        st.just("set_own_passphrase"), st.sampled_from([None, "", "private", "private\nwords"])
    ),
    st.tuples(st.just("set_signing_key"), st.sampled_from(["embedded", "sharded"])),
)
STEPS = st.tuples(
    st.sampled_from(
        ["sheets", "needed", "passphrase", "signing_key", "signing_sheets", "signing_needed"]
    ),
    st.sampled_from([-2, -1, 1, 2]),
)


@given(st.lists(CHOICES | STEPS, max_size=12))
@example([("set_own_passphrase", "private"), ("passphrase", 1)])
@example([("set_own_passphrase", "private\nwords"), ("sheets", -1), ("set_sheet_count", 0)])
@settings(deadline=None)
def test_no_order_of_choices_gives_a_backup_that_can_not_be_made(choices) -> None:
    edits = BackupEdits()
    state = BackupRequest(input_paths=[Path("note.txt")])

    defaults = SettingsTaskState()
    actions = {
        action.__name__: action
        for action in (
            set_own_passphrase,
            set_passphrase_words,
            edits.set_sheet_count,
            edits.set_needed,
            edits.set_signing_key,
        )
    }
    for name, value in choices:
        before = _choices(state)
        if name in actions:
            issue = actions[name](state, value)
        else:
            issue = step_choice(state, edits, name, value, defaults)

        assert issue is None or _choices(state) == before
        assert "private" not in repr(issue)
        assert "private" not in repr(key_rows(state, defaults))
        assert "private" not in repr(held_work({"backup": state}, defaults))
        assert state.issues() == ()
        assert BackupRequest.model_validate(state.model_dump()).model_dump() == state.model_dump()


def test_choices_that_need_sheets_are_refused_without_them() -> None:
    edits = BackupEdits()
    state = BackupRequest()
    edits.set_sheet_count(state, 0)
    before = _choices(state)

    assert edits.set_needed(state, 1) is not None
    assert edits.set_signing_key(state, "sharded") is not None
    assert _choices(state) == before


@pytest.mark.parametrize(
    ("count", "method", "needed"),
    [(3, "recommended_shards", 2), (1, "custom_shards", 1), (12, "custom_shards", 2)],
)
def test_choosing_a_number_of_sheets_sets_everything_that_goes_with_it(
    count: int, method: str, needed: int
) -> None:
    edits = BackupEdits()
    state = BackupRequest(input_paths=[Path("note.txt")])
    edits.set_sheet_count(state, 7)
    assert edits.set_sheet_count(state, count) is None

    recovery = state.facts().recovery
    assert recovery is not None
    assert (state.recovery_method, recovery.total, recovery.required) == (method, count, needed)
    assert (state.shard_count, state.issues()) == (count, ())


def _quorum(state: BackupRequest) -> tuple[int, int]:
    recovery = state.facts().recovery
    return (recovery.required, recovery.total) if recovery else (0, 0)


def _step(state: BackupRequest, edits: BackupEdits, key: str, *steps: int) -> None:
    for step in steps:
        assert step_choice(state, edits, key, step, SettingsTaskState()) is None


def test_more_sheets_bring_back_the_number_needed_that_was_chosen() -> None:
    edits = BackupEdits()
    state = BackupRequest()
    edits.set_sheet_count(state, 5)
    edits.set_needed(state, 4)

    edits.set_sheet_count(state, 0)
    edits.set_sheet_count(state, 2)
    assert _quorum(state) == (2, 2)
    edits.set_sheet_count(state, 8)

    assert _quorum(state) == (4, 8)


def test_only_the_unfinished_backup_remembers_its_reduced_threshold() -> None:
    tasks = TaskModels.fresh(SettingsTaskState())
    tasks.backup_edits.set_sheet_count(tasks.backup, 5)
    tasks.backup_edits.set_needed(tasks.backup, 4)
    tasks.backup_edits.set_sheet_count(tasks.backup, 1)

    job_copy = tasks.backup.model_copy(deep=True)
    assert job_copy == BackupRequest.model_validate(job_copy.model_dump())
    assert _quorum(job_copy) == (1, 1)

    tasks.apply_defaults(SettingsTaskState())
    tasks.backup_edits.set_sheet_count(tasks.backup, 5)
    assert _quorum(tasks.backup) == (4, 5)

    tasks.backup_edits.set_sheet_count(tasks.backup, 1)
    tasks.reset("backup")
    tasks.backup_edits.set_sheet_count(tasks.backup, 5)
    assert _quorum(tasks.backup) == (2, 5)


def test_a_new_choice_of_how_many_are_needed_replaces_the_one_before() -> None:
    edits = BackupEdits()
    state = BackupRequest()
    _step(state, edits, "sheets", -1, -1, 1)
    edits.set_needed(state, 1)

    _step(state, edits, "sheets", 1)

    assert _quorum(state) == (1, 3)


def test_a_refused_number_needed_forgets_nothing() -> None:
    edits = BackupEdits()
    state = BackupRequest()
    _step(state, edits, "sheets", -1, -1, -1, 1)
    assert edits.set_needed(state, 2) is not None

    _step(state, edits, "sheets", 1, 1)
    assert _quorum(state) == (2, 3)


def test_fewer_signing_key_sheets_and_then_more_need_as_many_as_before() -> None:
    edits = BackupEdits()
    state = BackupRequest()
    edits.set_signing_key(state, "sharded")

    _step(state, edits, "signing_sheets", -1, -1, 1, 1)
    assert state.facts().signing_recovery == SheetQuorum(2, 3)

    _step(state, edits, "signing_needed", -1)
    _step(state, edits, "signing_sheets", 1)
    assert state.facts().signing_recovery == SheetQuorum(1, 4)


def test_signing_key_moves_inside_the_backup_until_recovery_sheets_return() -> None:
    edits = BackupEdits()
    state = BackupRequest(input_paths=[Path("note.txt")])
    edits.set_signing_key(state, "sharded")
    state.signing_key_shard_threshold = 2
    state.signing_key_shard_count = 5

    _step(state, edits, "sheets", -3)
    assert state.facts().recovery is None
    assert state.facts().signing_recovery is None
    assert state.signing_key_mode == "embedded"
    assert state.issues() == ()

    copy = state.model_copy(deep=True)
    _step(copy, edits, "sheets", 3)

    assert copy.facts().signing_recovery == SheetQuorum(2, 5)
    assert copy.issues() == ()


def test_a_signing_key_in_the_backup_stays_there_when_sheets_come_back() -> None:
    edits = BackupEdits()
    state = BackupRequest()
    edits.set_signing_key(state, "sharded")
    edits.set_signing_key(state, "embedded")

    _step(state, edits, "sheets", -3, 3)

    assert state.facts().signing_recovery is None

    edits.set_signing_key(state, "sharded")
    edits.set_sheet_count(state, 0)
    assert edits.set_signing_key(state, "embedded") is None
    edits.set_sheet_count(state, 3)

    assert state.facts().signing_recovery is None


def test_the_signing_key_keeps_the_numbers_of_its_own_sheets() -> None:
    edits = BackupEdits()
    state = BackupRequest(
        signing_key_mode="sharded", signing_key_shard_threshold=2, signing_key_shard_count=5
    )

    _step(state, edits, "signing_key", -1, 1)
    assert state.facts().signing_recovery == SheetQuorum(2, 5)

    assert edits.set_signing_key(state, "sharded") is None
    assert state.facts().signing_recovery == SheetQuorum(2, 5)


@pytest.mark.parametrize("phrase", ["private\udcff", "private\nlines"])
def test_without_sheets_unprintable_passphrases_are_refused(phrase: str) -> None:
    state = BackupRequest()
    BackupEdits().set_sheet_count(state, 0)
    before = _choices(state)

    issue = set_own_passphrase(state, phrase)

    assert issue is not None
    assert "private" not in repr(issue)
    assert _choices(state) == before


def test_a_path_that_no_disk_can_have_can_be_unmarked() -> None:
    state = BackupRequest()
    folder = Path("/bad\0name")
    edit_files(state, (folder,), True)

    assert edit_files(state, (folder / "inside",), False) is not None
    assert edit_files(state, (folder,), False) is None

    assert state.marked == ()


def test_a_passphrase_that_can_not_be_printed_keeps_its_sheets() -> None:
    state = BackupRequest()
    assert set_own_passphrase(state, "two\nlines") is None
    before = _choices(state)

    issue = BackupEdits().set_sheet_count(state, 0)

    assert issue is not None
    assert "two" not in issue.message
    assert "print" in issue.message
    assert _choices(state) == before


def test_your_own_passphrase_and_a_made_up_one_replace_each_other() -> None:
    state = BackupRequest()
    assert set_passphrase_words(state, 12) is None
    assert set_own_passphrase(state, "private words") is None
    assert (state.passphrase, state.passphrase_words) == ("private words", None)

    assert set_passphrase_words(state, 15) is None
    assert (state.passphrase, state.passphrase_words) == (None, 15)

    set_own_passphrase(state, "private words")
    assert set_own_passphrase(state, None) is None
    assert (state.passphrase, state.passphrase_words) == (None, None)


def test_a_chosen_number_of_sheets_survives_changed_settings() -> None:
    settings = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)
    before = settings.model_copy(deep=True)
    settings.set_setting_value("backup_shard_count", 9)
    settings.set_setting_value("backup_shard_threshold", 8)
    state = BackupRequest()
    BackupEdits().set_sheet_count(state, 5)

    recovery = follow_saved_settings(state, before, settings).facts().recovery

    assert recovery is not None
    assert (recovery.required, recovery.total) == (2, 5)


def test_a_backup_is_saved_in_a_new_folder_with_a_full_path(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    state = BackupRequest()
    assert state.destination() == BackupDestination(Path.cwd(), "backup-<id>")

    state.output_dir = Path("papers")

    assert state.destination().parent == Path.cwd() / "papers"


@pytest.fixture
def legal(tmp_path) -> Path:
    folder = tmp_path / "legal"
    folder.mkdir()
    for name in ("deed.pdf", "will.pdf"):
        (folder / name).write_text(name)
    (tmp_path / "codes.txt").write_text("codes")
    return folder


def _stored(state: BackupRequest) -> tuple[list[str], tuple[str, ...]]:
    prepared = prepare_backup_run(state)
    return [item.relative_path for item in prepared.input_files], prepared.input_roots


def test_files_marked_one_by_one_lose_the_name_of_their_folder(legal) -> None:
    state = BackupRequest()
    edit_files(state, (legal / "deed.pdf",), True)
    edit_files(state, (legal / "will.pdf",), True)

    assert _stored(state) == (["deed.pdf", "will.pdf"], ())


def test_a_folder_includes_hidden_files_and_keeps_its_name_beside_another_file(legal) -> None:
    (legal / ".notes").write_text("hidden")
    state = BackupRequest()
    edit_files(state, (legal,), True)
    edit_files(state, (legal.parent / "codes.txt",), True)

    assert _stored(state)[0] == ["codes.txt", "legal/.notes", "legal/deed.pdf", "legal/will.pdf"]


@pytest.mark.parametrize("order", [("", "deed.pdf"), ("deed.pdf", "")])
def test_a_file_inside_a_marked_folder_is_never_taken_twice(legal, order) -> None:
    state = BackupRequest()
    for name in order:
        edit_files(state, (legal / name,), True)

    assert (state.input_paths, state.input_dirs) == ([], [legal])
    assert file_scan.mark_state(legal / "deed.pdf", state.marked) == "yes"
    assert _stored(state) == (["deed.pdf", "will.pdf"], ("legal",))


def test_unmarking_one_file_keeps_the_rest_of_its_folder(legal) -> None:
    (legal / "old").mkdir()
    (legal / "old" / "draft.pdf").write_text("draft")
    state = BackupRequest()
    edit_files(state, (legal,), True)

    assert edit_files(state, (legal / "deed.pdf",), False) is None

    assert (state.input_paths, state.input_dirs) == ([legal / "will.pdf"], [legal / "old"])
    assert file_scan.mark_state(legal / "deed.pdf", state.marked) == "no"
    assert file_scan.mark_state(legal, state.marked) == "part"
    lookup = file_scan.MarkLookup(state.marked)
    assert [lookup.state(path) for path in (legal, legal / "deed.pdf")] == ["part", "no"]
    assert _stored(state)[0] == ["old/draft.pdf", "will.pdf"]


def test_unmarking_a_folder_takes_off_all_marks_in_it(legal) -> None:
    state = BackupRequest()
    edit_files(state, (legal / "deed.pdf",), True)
    edit_files(state, (legal.parent / "codes.txt",), True)

    assert edit_files(state, (legal,), False) is None

    assert (state.input_paths, state.input_dirs) == ([legal.parent / "codes.txt"], [])


def test_unmarking_in_a_folder_that_is_gone_changes_nothing(tmp_path) -> None:
    gone = tmp_path / "gone"
    state = BackupRequest(input_dirs=[gone])

    issue = edit_files(state, (gone / "deed.pdf",), False)

    assert issue is not None
    assert state.input_dirs == [gone]
    assert edit_files(state, (gone,), False) is None
    assert state.input_dirs == []
