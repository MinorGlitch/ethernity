"""The choices of a new backup, changed the way the key panel and "More options" change them."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TypeAlias

import pytest

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.tasks.backup import BackupTaskState, passphrase_problem
from ethernity.tasks.choices import ChoiceRow, step_through
from ethernity.tasks.models import TaskIssue
from ethernity.tasks.saved_defaults import (
    follow_saved_settings,
    state_from_saved_defaults,
    with_saved_defaults,
)
from ethernity.tasks.settings import SettingsTaskState

Follow: TypeAlias = Callable[
    [BackupTaskState, SettingsTaskState, SettingsTaskState], BackupTaskState
]


def _with_saved_defaults(
    state: BackupTaskState, _before: SettingsTaskState, after: SettingsTaskState
) -> BackupTaskState:
    return with_saved_defaults(state, after)


def _row(state: BackupTaskState, key: str, settings: SettingsTaskState | None = None) -> ChoiceRow:
    rows = (*state.choice_rows("key", settings), *state.choice_rows("options", settings))
    return next(row for row in rows if row.key == key)


def _shown(state: BackupTaskState, key: str) -> tuple[str, bool, bool, bool]:
    row = _row(state, key)
    return row.value, row.can_go_down, row.can_go_up, row.changed


@pytest.mark.parametrize(
    ("value", "step", "expected"),
    [(15, 1, 18), (15, -1, 12), (12, -1, None), (24, 1, None), (13, 1, 15), (13, -1, 12)],
)
def test_stepping_goes_to_the_next_allowed_value(value: int, step: int, expected) -> None:
    assert step_through((12, 15, 18, 21, 24), value, step) == expected


def test_a_new_backup_shows_the_recommended_key() -> None:
    rows = BackupTaskState().choice_rows("key")

    assert [(row.key, row.label, row.value) for row in rows] == [
        ("sheets", "Sheets", "3"),
        ("needed", "Needed", "2"),
        ("passphrase", "Passphrase", "24 words"),
        ("signing_key", "Signing key", "in the backup"),
    ]
    assert not any(row.changed for row in rows)


def test_a_new_backup_has_two_more_options() -> None:
    folder, density = BackupTaskState().choice_rows("options")

    assert (folder.key, folder.label, folder.value, folder.kind) == (
        "base_dir",
        "Keep paths from",
        "automatic",
        "pick",
    )
    assert (folder.can_go_down, folder.can_go_up) == (False, False)
    assert (density.key, density.label, density.value) == (
        "qr_chunk_size",
        "QR code density",
        "512 bytes",
    )


def test_fewer_sheets_than_needed_lowers_the_number_needed() -> None:
    state = BackupTaskState()

    assert state.step_choice("sheets", -2) is None

    assert _shown(state, "sheets") == ("1", True, True, True)
    assert _shown(state, "needed") == ("1", False, False, True)


def test_without_sheets_the_guide_prints_the_passphrase() -> None:
    state = BackupTaskState()
    assert _row(state, "passphrase").hint == "Lives in the sheets, never shown"

    assert state.set_sheet_count(0) is None

    assert _shown(state, "sheets") == ("none", False, True, True)
    assert _shown(state, "needed") == ("none", False, False, True)
    assert _row(state, "passphrase").hint == "Printed in the recovery guide"
    assert not _row(state, "signing_key").can_go_up


def test_the_most_sheets_there_can_be() -> None:
    state = BackupTaskState()
    assert state.set_sheet_count(255) is None

    assert not _row(state, "sheets").can_go_up
    refused = state.step_choice("sheets", 1)

    assert refused is not None
    assert _row(state, "sheets").value == "255"


def test_a_step_back_to_the_start_is_no_change() -> None:
    state = BackupTaskState()
    state.step_choice("sheets", 1)
    state.step_choice("needed", 1)
    state.step_choice("passphrase", -1)
    assert [row.changed for row in state.choice_rows("key")] == [True, True, True, False]

    state.step_choice("needed", -1)
    state.step_choice("sheets", -1)
    state.step_choice("passphrase", 1)

    assert [row.changed for row in state.choice_rows("key")] == [False] * 4


def test_your_own_passphrase_is_never_shown_nor_stepped_away() -> None:
    state = BackupTaskState()
    state.set_own_passphrase("correct horse battery")

    assert _shown(state, "passphrase") == ("your own", False, False, True)
    refused = state.step_choice("passphrase", -1)

    assert refused is not None
    assert state.passphrase == "correct horse battery"


@pytest.mark.parametrize(
    ("typed", "problem"),
    [
        ("", "Type a passphrase first."),
        ("\udcff", "This passphrase has a character that can't be used."),
        (" ", None),
        ("correct horse battery", None),
    ],
)
def test_what_a_passphrase_may_be_is_told_before_it_is_stored(
    typed: str, problem: str | None
) -> None:
    assert passphrase_problem(typed) == problem
    state = BackupTaskState()
    issue = state.set_own_passphrase(typed)
    assert (issue.message if issue else None) == problem
    assert state.passphrase == (None if problem else typed)


def test_own_sheets_for_the_signing_key_have_their_own_numbers() -> None:
    state = BackupTaskState(input_paths=[Path("note.txt")])
    state.set_sheet_count(5)

    assert state.step_choice("signing_key", 1) is None

    assert _shown(state, "signing_key") == ("own sheets", True, False, True)
    assert _shown(state, "signing_sheets") == ("5", True, True, False)
    assert state.step_choice("signing_sheets", -4) is None
    assert _shown(state, "signing_sheets") == ("1", False, True, True)
    assert _shown(state, "signing_needed") == ("1", False, False, True)
    assert not state.recoverable_errors()


def test_saved_settings_are_the_start_not_a_change() -> None:
    settings = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)
    settings.set_setting_value("backup_shard_count", 5)
    settings.set_setting_value("backup_shard_threshold", 3)
    settings.set_setting_value("qr_chunk_size", 700)
    settings.set_setting_value("backup_base_dir", "/records")
    state = BackupTaskState(
        recovery_method="custom_shards",
        shard_threshold=3,
        shard_count=5,
        base_dir=Path("/records"),
    )

    assert not any(row.changed for row in state.choice_rows("key", settings))
    assert not any(row.changed for row in state.choice_rows("options", settings))
    assert _row(state, "qr_chunk_size", settings).value == "700 bytes"


def test_density_steps_and_comes_back_to_the_saved_one() -> None:
    settings = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)
    state = BackupTaskState()

    state.step_choice("qr_chunk_size", 1, settings)
    denser = _row(state, "qr_chunk_size", settings)
    state.step_choice("qr_chunk_size", -1, settings)

    assert (denser.value, denser.changed) == ("640 bytes", True)
    assert denser.hint == "Fewer pages, harder to scan"
    assert state.qr_chunk_size is None


def test_a_folder_to_keep_paths_from_is_shown_by_its_name(tmp_path: Path) -> None:
    state = BackupTaskState()

    state.set_base_dir(tmp_path / "records")
    row = _row(state, "base_dir")
    state.set_base_dir(None)

    assert (row.value, row.changed) == ("records", True)
    assert _row(state, "base_dir").value == "automatic"


def test_a_folder_is_picked_not_stepped() -> None:
    refused = BackupTaskState().step_choice("base_dir", 1)

    assert isinstance(refused, TaskIssue)


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("tax\x1b]0;hi\x1b\\es", "tax\ufffd]0;hi\ufffd\\es"),
        ("two\nlines", "two\ufffdlines"),
        ("[red]Facture\u00a02026", "[red]Facture\u00a02026"),
    ],
    ids=ascii,
)
def test_the_name_of_a_folder_can_not_steer_the_terminal(name: str, shown: str) -> None:
    state = BackupTaskState()

    state.set_base_dir(Path("/records") / name)

    assert _row(state, "base_dir").value == shown
    assert state.base_dir is not None
    assert state.base_dir.name == name


def _signing_settings(mode: str, needed: int | None = None, count: int | None = None):
    settings = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)
    settings.set_setting_value("backup_signing_key_mode", mode)
    settings.set_setting_value("backup_signing_key_shard_threshold", needed)
    settings.set_setting_value("backup_signing_key_shard_count", count)
    return settings


@pytest.mark.parametrize("follow", [_with_saved_defaults, follow_saved_settings])
@pytest.mark.parametrize("numbers", [(None, None), (2, 5)])
@pytest.mark.parametrize("started_with", ["embedded", "sharded"])
def test_without_sheets_the_signing_key_stays_in_the_backup_when_settings_change(
    started_with: str, numbers: tuple[int | None, int | None], follow: Follow
) -> None:
    before, after = _signing_settings(started_with), _signing_settings("sharded", *numbers)
    state = state_from_saved_defaults(BackupTaskState, {"input_paths": [Path("note.txt")]}, before)
    assert state.set_sheet_count(0) is None

    state = follow(state, before, after)

    assert state.signing_key_mode == "embedded"
    assert _row(state, "signing_key", after).value == "in the backup"
    assert state.facts().signing_recovery is None
    assert not state.recoverable_errors()


def test_without_sheets_a_backup_without_a_choice_for_the_signing_key_keeps_it_inside() -> None:
    state = BackupTaskState(input_paths=[Path("note.txt")], signing_key_mode=None)

    assert state.set_sheet_count(0) is None

    assert state.signing_key_mode == "embedded"


@pytest.mark.parametrize("follow", [_with_saved_defaults, follow_saved_settings])
@pytest.mark.parametrize("started_with", ["embedded", "sharded"])
def test_a_signing_key_that_only_the_sheets_moved_still_follows_the_settings(
    started_with: str, follow: Follow
) -> None:
    before = _signing_settings(started_with)
    after = _signing_settings("sharded" if started_with == "embedded" else "embedded")
    state = state_from_saved_defaults(BackupTaskState, {"input_paths": [Path("note.txt")]}, before)
    state.set_sheet_count(0)
    state.set_sheet_count(0)
    state.set_sheet_count(3)
    assert state.signing_key_mode == started_with

    state = follow(state, before, after)

    assert state.signing_key_mode == after.setting_value("backup_signing_key_mode")


@pytest.mark.parametrize("follow", [_with_saved_defaults, follow_saved_settings])
def test_a_signing_key_that_the_user_moved_stays_there_when_settings_change(
    follow: Follow,
) -> None:
    before, after = _signing_settings("sharded"), _signing_settings("sharded", 2, 5)
    state = state_from_saved_defaults(BackupTaskState, {"input_paths": [Path("note.txt")]}, before)
    state.set_signing_key("embedded")
    state.set_sheet_count(0)
    state.set_sheet_count(3)

    state = follow(state, before, after)

    assert state.signing_key_mode == "embedded"
    assert not state.recoverable_errors()
