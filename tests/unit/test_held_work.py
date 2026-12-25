"""What would be lost by leaving, and which tasks nobody has touched yet."""

from __future__ import annotations

from pathlib import Path

import pytest
from hypothesis import example, given, settings as run_settings, strategies as st
from pydantic import BaseModel

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.tasks import backup as backup_task
from ethernity.tasks.add_files import AddFilesTaskState
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.held_work import HeldWork, held_work, is_untouched
from ethernity.tasks.kit import PrintKitTaskState
from ethernity.tasks.page_plan import backup_count_key
from ethernity.tasks.rebuild import RebuildTaskState
from ethernity.tasks.replace_recovery_docs import ReplaceRecoveryDocsTaskState
from ethernity.tasks.restore import RestoreTaskState
from ethernity.tasks.saved_defaults import follow_saved_settings, state_from_saved_defaults
from ethernity.tasks.settings import SettingsTaskState
from ethernity.tasks.task_types import TaskKey, TaskState


@pytest.fixture
def settings() -> SettingsTaskState:
    settings = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)
    settings.set_setting_value("backup_shard_count", 5)
    settings.set_setting_value("backup_output_dir", "/papers")
    settings.set_setting_value("render_style", "forge")
    return settings


@pytest.fixture
def states(settings: SettingsTaskState) -> dict[TaskKey, TaskState]:
    return {
        "backup": state_from_saved_defaults(BackupTaskState, {}, settings),
        "restore": state_from_saved_defaults(RestoreTaskState, {}, settings),
        "add_files": state_from_saved_defaults(AddFilesTaskState, {}, settings),
        "rebuild": state_from_saved_defaults(RebuildTaskState, {}, settings),
        "replace_recovery_docs": state_from_saved_defaults(
            ReplaceRecoveryDocsTaskState, {}, settings
        ),
        "kit": state_from_saved_defaults(PrintKitTaskState, {}, settings),
        "settings": settings,
    }


def test_a_fresh_start_holds_nothing_whatever_the_settings_are(states, settings) -> None:
    assert held_work(states, settings) == ()
    assert all(is_untouched(state, settings) for state in states.values())


def test_marked_files_are_held(states, settings, tmp_path: Path) -> None:
    for number in range(8):
        states["backup"].mark(tmp_path / f"{number}.txt")

    assert held_work(states, settings) == (HeldWork("backup", ("8 marked files",)),)
    assert not is_untouched(states["backup"], settings)


def test_a_marked_folder_is_not_called_a_file(states, settings, tmp_path: Path) -> None:
    (tmp_path / "legal").mkdir()
    states["backup"].mark(tmp_path / "legal")
    states["backup"].mark(tmp_path / "codes.txt")

    assert held_work(states, settings) == (
        HeldWork("backup", ("1 marked folder", "1 marked file")),
    )


def test_each_task_says_what_it_holds_in_the_order_given(states, settings) -> None:
    states["add_files"].input_paths = [Path("one"), Path("two")]
    states["add_files"].passphrase = "private words"
    states["backup"].set_own_passphrase("private words")

    held = held_work(states, settings)

    assert held == (
        HeldWork("backup", ("a typed passphrase",)),
        HeldWork("add_files", ("2 new files", "a typed passphrase")),
    )


def test_the_things_that_are_held_can_also_be_read_as_one_text(states, settings) -> None:
    states["add_files"].input_paths = [Path("one"), Path("two")]
    states["add_files"].passphrase = "private words"

    (work,) = held_work(states, settings)

    assert work.words == "2 new files, a typed passphrase"


def test_an_opened_backup_and_its_sheets_are_held(states, settings) -> None:
    states["rebuild"].backup_folder = Path("backup-8d44f129")
    states["restore"].source_paths = [Path("scan.pdf")]
    states["restore"].recovery_documents = [Path("sheet.pdf")]

    assert held_work(states, settings) == (
        HeldWork("restore", ("an opened backup", "loaded recovery sheets")),
        HeldWork("rebuild", ("an opened backup",)),
    )


def test_sheets_loaded_for_the_signing_key_are_held(states, settings) -> None:
    states["replace_recovery_docs"].signing_key_recovery_payload_files = [Path("sheet.txt")]

    assert held_work(states, settings) == (
        HeldWork("replace_recovery_docs", ("loaded recovery sheets",)),
    )


def test_a_changed_choice_is_held(states, settings) -> None:
    states["backup"].set_sheet_count(9)
    states["kit"].design = "maritime"

    assert held_work(states, settings) == (
        HeldWork("backup", ("changed choices",)),
        HeldWork("kit", ("changed choices",)),
    )


def test_what_was_cleared_again_is_not_held(states, settings, tmp_path: Path) -> None:
    backup = states["backup"]
    backup.mark(tmp_path / "note.txt")
    backup.set_own_passphrase("private words")
    backup.set_sheet_count(2)

    backup.unmark(tmp_path / "note.txt")
    backup.set_own_passphrase(None)
    backup.set_sheet_count(5)

    assert held_work(states, settings) == ()
    assert is_untouched(backup, settings)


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


def _changed(backup: BackupTaskState, saved: SettingsTaskState) -> list[str]:
    rows = (*backup.choice_rows("key", saved), *backup.choice_rows("options", saved))
    return [row.key for row in rows if row.changed]


@pytest.mark.parametrize("saved", [_saved(choices) for choices in SAVED_CHOICES])
@pytest.mark.parametrize(
    "steps",
    [
        [("passphrase", -1), ("passphrase", 1)],
        [("sheets", 1), ("sheets", -1)],
        [("sheets", -3), ("sheets", 3)],
        [("signing_sheets", 1), ("signing_sheets", -1)],
        [("signing_needed", -1), ("signing_needed", 1)],
        [("signing_key", 1), ("signing_key", -1)],
        [("signing_key", -1), ("signing_key", 1)],
        [("qr_chunk_size", 1), ("qr_chunk_size", -1)],
    ],
)
def test_a_choice_that_was_put_back_is_not_held(steps, saved: SettingsTaskState) -> None:
    backup = state_from_saved_defaults(BackupTaskState, {}, saved)
    key = backup_count_key(backup)
    first, back = steps
    if backup.step_choice(*first, saved) is None:
        assert _changed(backup, saved)
        assert not is_untouched(backup, saved)
        assert backup.step_choice(*back, saved) is None

    assert _changed(backup, saved) == []
    assert held_work({"backup": backup}, saved) == ()
    assert is_untouched(backup, saved)
    assert backup_count_key(backup) == key


@given(AWAY, st.permutations(range(4)), st.sampled_from(SAVED_CHOICES))
@example(
    [("sheets", 1), ("signing_sheets", -1)],
    (0, 1, 2, 3),
    {"backup_signing_key_mode": "sharded"},
)
@run_settings(deadline=None)
def test_choices_are_held_exactly_when_a_row_says_that_they_changed(steps, order, choices) -> None:
    saved = _saved(choices)
    backup = state_from_saved_defaults(BackupTaskState, {}, saved)
    key = backup_count_key(backup)
    back = [(name, -step) for name, step in steps]

    for name, step in (*steps, *(back[place] for place in order if place < len(back))):
        backup.step_choice(name, step, saved)

        untouched = not _changed(backup, saved)
        assert is_untouched(backup, saved) == untouched
        assert (held_work({"backup": backup}, saved) == ()) == untouched
        assert not untouched or backup_count_key(backup) == key


def test_picking_the_folders_from_the_settings_again_is_not_held(tmp_path: Path) -> None:
    saved = _saved({"backup_base_dir": "~/records", "backup_output_dir": "~/papers"})
    backup = state_from_saved_defaults(BackupTaskState, {}, saved)

    backup.set_base_dir(Path.home() / "records")
    backup.output_dir = Path.home() / "papers"

    assert _changed(backup, saved) == []
    assert is_untouched(backup, saved)

    backup.output_dir = tmp_path
    assert held_work({"backup": backup}, saved) == (HeldWork("backup", ("changed choices",)),)


def test_a_changed_setting_does_not_touch_the_tasks_that_still_have_the_old_one(
    states, settings
) -> None:
    settings.set_setting_value("render_style", "ledger")
    settings.set_setting_value("backup_shard_count", 7)

    assert all(is_untouched(state, settings) for state in states.values())


def test_settings_that_are_not_saved_yet_are_held(states, settings) -> None:
    settings.save_pending = True

    assert held_work(states, settings) == (HeldWork("settings", ("unsaved settings",)),)
    assert not is_untouched(settings, settings)


@pytest.mark.parametrize("density", [None, 512, 640, 700])
def test_the_density_that_becomes_the_saved_one_is_no_longer_a_change(
    density: int | None,
) -> None:
    before = _saved({})
    backup = state_from_saved_defaults(BackupTaskState, {}, before)
    assert backup.step_choice("qr_chunk_size", 1, before) is None
    assert _changed(backup, before) == ["qr_chunk_size"]

    after = _saved({"qr_chunk_size": density})

    changed = _changed(backup, after)
    assert changed == ([] if density == 640 else ["qr_chunk_size"])
    assert (held_work({"backup": backup}, after) == ()) == (density == 640)
    assert is_untouched(backup, after) == (density == 640)


def test_a_backup_that_leaves_the_density_open_holds_nothing_when_the_saved_one_changes() -> None:
    backup = state_from_saved_defaults(BackupTaskState, {}, _saved({}))

    assert held_work({"backup": backup}, _saved({"qr_chunk_size": 640})) == ()


# Following changed settings

TASKS: tuple[type[BaseModel], ...] = (
    BackupTaskState,
    RestoreTaskState,
    AddFilesTaskState,
    RebuildTaskState,
    ReplaceRecoveryDocsTaskState,
    PrintKitTaskState,
)


@pytest.mark.parametrize("task", TASKS)
def test_an_untouched_task_follows_changed_settings_fully(task: type[BaseModel]) -> None:
    before, after = _saved({}), _saved({"page_size": "LETTER", "render_style": "forge"})
    state = state_from_saved_defaults(task, {}, before)

    followed = follow_saved_settings(state, before, after)

    assert followed.model_dump() == state_from_saved_defaults(task, {}, after).model_dump()
    assert followed.model_fields_set == set()


def test_a_choice_that_was_put_back_follows_changed_settings() -> None:
    before, after = _saved({}), _saved({"page_size": "LETTER"})
    backup = state_from_saved_defaults(BackupTaskState, {}, before)
    backup.paper_size = before.paper_size

    assert follow_saved_settings(backup, before, after).paper_size == "LETTER"


def test_what_the_user_chose_stays_and_the_rest_follows(tmp_path: Path) -> None:
    before = _saved({})
    after = _saved({"page_size": "LETTER", "render_style": "forge", "backup_shard_count": 5})
    backup = state_from_saved_defaults(BackupTaskState, {}, before)
    backup.mark(tmp_path / "will.pdf")
    backup.set_own_passphrase("private words")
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
    backup = state_from_saved_defaults(BackupTaskState, {}, before)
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

    monkeypatch.setattr(backup_task, "require_workflow_page_size", only_on_a4)
    before, after = _saved({}), _saved({"page_size": "LETTER", "backup_base_dir": "/records"})
    backup = state_from_saved_defaults(BackupTaskState, {}, before)
    backup.design = "archive"

    followed = follow_saved_settings(backup, before, after)

    assert (followed.design, followed.paper_size) == ("archive", "A4")
    assert followed.base_dir == Path("/records")


def test_the_page_count_of_the_old_settings_is_not_kept(tmp_path: Path) -> None:
    before, after = _saved({}), _saved({"qr_chunk_size": 700})
    backup = state_from_saved_defaults(BackupTaskState, {}, before)
    backup.mark(tmp_path / "will.pdf")
    request = backup.estimate_request()
    assert request is not None
    assert backup.store_estimate(request, None, error="too large")

    assert follow_saved_settings(backup, before, after).estimate_error() is None


def test_settings_that_are_being_edited_are_not_replaced() -> None:
    before, after = _saved({}), _saved({"page_size": "LETTER"})

    assert follow_saved_settings(before, before, after) is before
