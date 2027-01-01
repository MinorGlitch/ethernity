"""What would be lost by leaving, and which tasks nobody has touched yet."""

from __future__ import annotations

from pathlib import Path

import pytest
from hypothesis import example, given, settings as run_settings, strategies as st

from ethernity.app.desk.backup_edits import BackupEdits, edit_files, set_own_passphrase
from ethernity.app.desk.defaults import changed_fields, follow_saved_settings
from ethernity.app.desk.held_work import HeldWork, held_work
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.page_plan import backup_count_key
from ethernity.app.desk.screens.backup_choices import key_rows, option_rows, step_choice
from ethernity.app.desk.task_types import TaskKey, TaskModels, TaskState
from ethernity.app.desk.widgets.choices import CANNOT_STEP
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.defaults import request_from_saved_defaults
from ethernity.jobs.shared import page_layout


@pytest.fixture
def settings() -> SettingsTaskState:
    settings = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)
    settings.set_setting_value("backup_shard_count", 5)
    settings.set_setting_value("backup_output_dir", "/papers")
    settings.set_setting_value("render_style", "forge")
    return settings


@pytest.fixture
def states(settings: SettingsTaskState) -> dict[TaskKey, TaskState]:
    return TaskModels.fresh(settings).by_key()


def test_a_fresh_start_holds_nothing_whatever_the_settings_are(states, settings) -> None:
    # Looking at a blank input can populate the parser cache, but it isn't an edit.
    states["restore"].inputs.parsed_recovery_text()
    assert held_work(states, settings) == ()


def test_a_marked_folder_is_not_called_a_file(states, settings, tmp_path: Path) -> None:
    (tmp_path / "legal").mkdir()
    edit_files(states["backup"], (tmp_path / "legal",), True)
    edit_files(states["backup"], (tmp_path / "codes.txt",), True)

    assert held_work(states, settings) == (
        HeldWork("backup", ("1 marked folder", "1 marked file")),
    )


def test_each_task_says_what_it_holds_in_the_order_given(states, settings) -> None:
    states["add_files"].input_paths = [Path("one"), Path("two")]
    states["add_files"].inputs.passphrase = "private words"
    set_own_passphrase(states["backup"], "private words")

    held = held_work(states, settings)

    assert held == (
        HeldWork("backup", ("a typed passphrase",)),
        HeldWork("add_files", ("2 new files", "a typed passphrase")),
    )

    assert held[1].words == "2 new files, a typed passphrase"


def test_open_work_across_tasks_is_reported_in_home_order(states, settings) -> None:
    BackupEdits().set_sheet_count(states["backup"], 9)
    states["restore"].inputs.source_paths = [Path("scan.pdf")]
    states["restore"].inputs.recovery_documents = [Path("sheet.pdf")]
    states["replace_recovery_docs"].signing_key_recovery_payload_files = [Path("sheet.txt")]
    states["rebuild"].backup_folder = Path("backup-8d44f129")
    states["kit"].design = "maritime"

    assert held_work(states, settings) == (
        HeldWork("backup", ("changed choices",)),
        HeldWork("restore", ("an opened backup", "loaded shards")),
        HeldWork("replace_recovery_docs", ("loaded shards",)),
        HeldWork("rebuild", ("an opened backup",)),
        HeldWork("kit", ("changed choices",)),
    )


def test_what_was_cleared_again_is_not_held(states, settings, tmp_path: Path) -> None:
    edits = BackupEdits()
    backup = states["backup"]
    edit_files(backup, (tmp_path / "note.txt",), True)
    set_own_passphrase(backup, "private words")
    edits.set_sheet_count(backup, 2)

    edit_files(backup, (tmp_path / "note.txt",), False)
    set_own_passphrase(backup, None)
    edits.set_sheet_count(backup, 5)

    assert held_work(states, settings) == ()


SAVED_CHOICES: tuple[dict[str, object], ...] = (
    {},
    {"backup_shard_threshold": 3, "backup_shard_count": 5},
    {"backup_signing_key_mode": "sharded"},
    {
        "backup_signing_key_mode": "sharded",
        "backup_signing_key_shard_threshold": 2,
        "backup_signing_key_shard_count": 5,
    },
    {
        "backup_signing_key_mode": "sharded",
        "backup_signing_key_shard_threshold": 2,
        "backup_signing_key_shard_count": 3,
    },
    {"backup_signing_key_mode": "sharded", "backup_signing_key_shard_count": 5},
    {"qr_chunk_size": 700},
)
STEPS = st.tuples(
    st.sampled_from(
        [
            "sheets",
            "needed",
            "passphrase",
            "signing_key",
            "signing_sheets",
            "signing_needed",
            "qr_chunk_size",
        ]
    ),
    st.sampled_from([-3, -1, 1, 3]),
)
AWAY = st.lists(STEPS, max_size=4)


def _saved(choices: dict[str, object]) -> SettingsTaskState:
    saved = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)
    for key, value in choices.items():
        saved.set_setting_value(key, value)
    return saved


def _changed(backup: BackupRequest, saved: SettingsTaskState) -> list[str]:
    rows = (*key_rows(backup, saved), *option_rows(backup, saved))
    return [row.key for row in rows if row.changed]


@pytest.mark.parametrize("field", ["signing_sheets", "signing_needed"])
def test_embedded_key_refuses_signing_shard_edits(field: str) -> None:
    saved = _saved({"backup_signing_key_mode": "embedded"})
    backup = request_from_saved_defaults(BackupRequest, {}, saved.values, saved.config_path)
    before = backup.model_copy(deep=True)
    assert step_choice(backup, BackupEdits(), field, 1, saved) == CANNOT_STEP
    assert backup == before
    assert not held_work({"backup": backup}, saved)


@pytest.mark.parametrize(
    ("field", "step", "choices"),
    [
        ("passphrase", -1, {}),
        ("sheets", -3, {}),
        ("sheets", 1, {"backup_shard_threshold": 3, "backup_shard_count": 5}),
        ("signing_key", 1, {}),
        ("signing_key", -1, {"backup_signing_key_mode": "sharded"}),
        ("signing_sheets", 1, {"backup_signing_key_mode": "sharded"}),
        ("signing_needed", -1, {"backup_signing_key_mode": "sharded"}),
        ("qr_chunk_size", 1, {"qr_chunk_size": 700}),
    ],
)
def test_restoring_a_setting_releases_the_task_and_restores_the_count_key(
    field: str, step: int, choices: dict[str, object]
) -> None:
    saved = _saved(choices)
    backup = request_from_saved_defaults(BackupRequest, {}, saved.values, saved.config_path)
    edits = BackupEdits()
    key = backup_count_key(backup)
    assert step_choice(backup, edits, field, step, saved) is None
    assert _changed(backup, saved)
    assert held_work({"backup": backup}, saved)
    assert step_choice(backup, edits, field, -step, saved) is None
    assert not _changed(backup, saved)
    assert not held_work({"backup": backup}, saved)
    assert backup_count_key(backup) == key


@given(AWAY, st.permutations(range(4)), st.sampled_from(SAVED_CHOICES))
@example(
    [("sheets", 1), ("signing_sheets", -1)],
    (0, 1, 2, 3),
    {"backup_signing_key_mode": "sharded"},
)
@run_settings(deadline=None)
def test_choices_are_held_exactly_when_a_row_says_that_they_changed(steps, order, choices) -> None:
    edits = BackupEdits()
    saved = _saved(choices)
    backup = request_from_saved_defaults(BackupRequest, {}, saved.values, saved.config_path)
    key = backup_count_key(backup)
    back = [(name, -step) for name, step in steps]

    for name, step in (*steps, *(back[place] for place in order if place < len(back))):
        step_choice(backup, edits, name, step, saved)

        untouched = not _changed(backup, saved)
        assert (held_work({"backup": backup}, saved) == ()) == untouched
        assert not untouched or backup_count_key(backup) == key


def test_picking_the_folders_from_the_settings_again_is_not_held(tmp_path: Path) -> None:
    saved = _saved({"backup_base_dir": "~/records", "backup_output_dir": "~/papers"})
    backup = request_from_saved_defaults(BackupRequest, {}, saved.values, saved.config_path)

    backup.base_dir = Path.home() / "records"
    backup.output_dir = Path.home() / "papers"

    assert _changed(backup, saved) == []
    assert held_work({"backup": backup}, saved) == ()

    backup.output_dir = tmp_path
    assert held_work({"backup": backup}, saved) == (HeldWork("backup", ("changed choices",)),)


def test_a_changed_setting_does_not_touch_the_tasks_that_still_have_the_old_one(
    states, settings
) -> None:
    settings.set_setting_value("render_style", "ledger")
    settings.set_setting_value("backup_shard_count", 7)

    assert not any(
        changed_fields(state, settings) for state in states.values() if state is not settings
    )


def test_settings_that_are_not_saved_yet_are_held(states, settings) -> None:
    settings.save_pending = True

    assert held_work(states, settings) == (HeldWork("settings", ("unsaved settings",)),)


@pytest.mark.parametrize("density", [None, 512, 640, 700])
def test_the_density_that_becomes_the_saved_one_is_no_longer_a_change(
    density: int | None,
) -> None:
    before = _saved({})
    backup = request_from_saved_defaults(BackupRequest, {}, before.values, before.config_path)
    assert step_choice(backup, BackupEdits(), "qr_chunk_size", 1, before) is None
    assert _changed(backup, before) == ["qr_chunk_size"]

    after = _saved({"qr_chunk_size": density})

    changed = _changed(backup, after)
    assert changed == ([] if density == 640 else ["qr_chunk_size"])
    assert (held_work({"backup": backup}, after) == ()) == (density == 640)


def test_a_backup_that_leaves_the_density_open_holds_nothing_when_the_saved_one_changes() -> None:
    backup = request_from_saved_defaults(BackupRequest, {}, _saved({}).values, None)

    assert held_work({"backup": backup}, _saved({"qr_chunk_size": 640})) == ()


# Following changed settings


def test_a_choice_that_was_put_back_follows_changed_settings() -> None:
    before, after = _saved({}), _saved({"page_size": "LETTER"})
    backup = request_from_saved_defaults(BackupRequest, {}, before.values, before.config_path)
    backup.paper_size = before.paper_size

    assert follow_saved_settings(backup, before, after).paper_size == "LETTER"


def test_what_the_user_chose_stays_and_the_rest_follows(tmp_path: Path) -> None:
    before = _saved({})
    after = _saved({"page_size": "LETTER", "render_style": "forge", "backup_shard_count": 5})
    backup = request_from_saved_defaults(BackupRequest, {}, before.values, before.config_path)
    edit_files(backup, (tmp_path / "will.pdf",), True)
    set_own_passphrase(backup, "private words")
    backup.design = "ledger"

    followed = follow_saved_settings(backup, before, after)

    assert followed.input_paths == [tmp_path / "will.pdf"]
    assert followed.passphrase == "private words"
    assert (followed.design, followed.paper_size, followed.shard_count) == ("ledger", "LETTER", 5)
    assert backup.paper_size == "A4"

    again = follow_saved_settings(followed, after, before)
    assert (again.design, again.paper_size, again.shard_count) == ("ledger", "A4", 3)


def test_settings_that_do_not_go_with_a_choice_give_way_to_it() -> None:
    before = _saved({})
    after = _saved(
        {"backup_shard_threshold": 4, "backup_shard_count": 5, "backup_output_dir": "/new"}
    )
    backup = request_from_saved_defaults(BackupRequest, {}, before.values, before.config_path)
    backup.shard_count = 2

    followed = follow_saved_settings(backup, before, after)

    assert (followed.shard_threshold, followed.shard_count) == (2, 2)
    # Only what does not go together stays behind.
    assert followed.output_dir == Path("/new")
    assert followed.model_fields_set == {"shard_count"}


def test_a_paper_size_that_the_chosen_design_does_not_have_gives_way(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def only_on_a4(design: str, paper: str, **_kwargs: object) -> None:
        if (design, paper) == ("archive", "LETTER"):
            raise ValueError("This design has no pages of this size")

    monkeypatch.setattr(page_layout, "require_workflow_page_size", only_on_a4)
    before, after = _saved({}), _saved({"page_size": "LETTER", "backup_base_dir": "/records"})
    backup = request_from_saved_defaults(BackupRequest, {}, before.values, before.config_path)
    backup.design = "archive"

    followed = follow_saved_settings(backup, before, after)

    assert (followed.design, followed.paper_size) == ("archive", "A4")
    assert followed.base_dir == Path("/records")


def test_settings_that_are_being_edited_are_not_replaced() -> None:
    before, after = _saved({}), _saved({"page_size": "LETTER"})

    assert follow_saved_settings(before, before, after) is before
