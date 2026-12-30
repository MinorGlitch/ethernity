"""What would be lost by leaving, and which tasks nobody has touched yet."""

from __future__ import annotations

from pathlib import Path

import pytest
from hypothesis import example, given, settings as run_settings, strategies as st
from pydantic import BaseModel

from ethernity.app.desk.defaults import changed_fields, follow_saved_settings
from ethernity.app.desk.held_work import HeldWork, held_work
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.page_plan import backup_count_key
from ethernity.app.desk.screens.backup_choices import key_rows, option_rows, step_choice
from ethernity.app.desk.task_types import TaskKey, TaskState
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.kit.service import KitRequest
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.restore.service import RestoreRequest
from ethernity.jobs.shared import page_layout
from ethernity.jobs.shared.defaults import state_from_saved_defaults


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
        "backup": state_from_saved_defaults(
            BackupRequest, {}, settings.values, settings.config_path
        ),
        "restore": state_from_saved_defaults(
            RestoreRequest, {}, settings.values, settings.config_path
        ),
        "add_files": state_from_saved_defaults(
            AddFilesRequest, {}, settings.values, settings.config_path
        ),
        "rebuild": state_from_saved_defaults(
            RebuildRequest, {}, settings.values, settings.config_path
        ),
        "replace_recovery_docs": state_from_saved_defaults(
            ReplacementRecoveryRequest, {}, settings.values, settings.config_path
        ),
        "kit": state_from_saved_defaults(KitRequest, {}, settings.values, settings.config_path),
        "settings": settings,
    }


def test_a_fresh_start_holds_nothing_whatever_the_settings_are(states, settings) -> None:
    assert held_work(states, settings) == ()


def test_marked_files_are_held(states, settings, tmp_path: Path) -> None:
    for number in range(8):
        states["backup"].mark(tmp_path / f"{number}.txt")

    assert held_work(states, settings) == (HeldWork("backup", ("8 marked files",)),)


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
        HeldWork("restore", ("an opened backup", "loaded shards")),
        HeldWork("rebuild", ("an opened backup",)),
    )


def test_sheets_loaded_for_the_signing_key_are_held(states, settings) -> None:
    states["replace_recovery_docs"].signing_key_recovery_payload_files = [Path("sheet.txt")]

    assert held_work(states, settings) == (HeldWork("replace_recovery_docs", ("loaded shards",)),)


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


# Where the signing key has sheets of its own in the settings, and where it has none.
OWN_SHEETS, NO_OWN_SHEETS = {2, 3, 4, 5}, {0, 1, 6}


@pytest.mark.parametrize(
    ("steps", "refused_with"),
    [
        ([("passphrase", -1), ("passphrase", 1)], set()),
        ([("sheets", 1), ("sheets", -1)], set()),
        ([("sheets", -3), ("sheets", 3)], set()),
        ([("signing_sheets", 1), ("signing_sheets", -1)], NO_OWN_SHEETS),
        ([("signing_needed", -1), ("signing_needed", 1)], NO_OWN_SHEETS),
        ([("signing_key", 1), ("signing_key", -1)], OWN_SHEETS),
        ([("signing_key", -1), ("signing_key", 1)], NO_OWN_SHEETS),
        ([("qr_chunk_size", 1), ("qr_chunk_size", -1)], set()),
    ],
    ids=(
        "fewer words and back",
        "one shard more and back",
        "three shards fewer and back",
        "one signing shard more and back",
        "one signing shard needed less and back",
        "signing key one choice on and back",
        "signing key one choice back and on",
        "density up and back",
    ),
)
def test_a_choice_that_was_put_back_is_not_held(
    steps: list[tuple[str, int]], refused_with: set[int]
) -> None:
    """``refused_with`` are the places in SAVED_CHOICES with which there is no first step."""

    first, back = steps
    for place, choices in enumerate(SAVED_CHOICES):
        saved = _saved(choices)
        backup = state_from_saved_defaults(BackupRequest, {}, saved.values, saved.config_path)
        key = backup_count_key(backup)
        refused = step_choice(backup, *first, saved) is not None
        assert refused == (place in refused_with), choices
        if not refused:
            assert _changed(backup, saved), choices
            assert held_work({"backup": backup}, saved) != (), choices
            assert step_choice(backup, *back, saved) is None, choices

        assert _changed(backup, saved) == [], choices
        assert held_work({"backup": backup}, saved) == (), choices
        assert backup_count_key(backup) == key, choices


@given(AWAY, st.permutations(range(4)), st.sampled_from(SAVED_CHOICES))
@example(
    [("sheets", 1), ("signing_sheets", -1)],
    (0, 1, 2, 3),
    {"backup_signing_key_mode": "sharded"},
)
@run_settings(deadline=None)
def test_choices_are_held_exactly_when_a_row_says_that_they_changed(steps, order, choices) -> None:
    saved = _saved(choices)
    backup = state_from_saved_defaults(BackupRequest, {}, saved.values, saved.config_path)
    key = backup_count_key(backup)
    back = [(name, -step) for name, step in steps]

    for name, step in (*steps, *(back[place] for place in order if place < len(back))):
        step_choice(backup, name, step, saved)

        untouched = not _changed(backup, saved)
        assert (held_work({"backup": backup}, saved) == ()) == untouched
        assert not untouched or backup_count_key(backup) == key


def test_picking_the_folders_from_the_settings_again_is_not_held(tmp_path: Path) -> None:
    saved = _saved({"backup_base_dir": "~/records", "backup_output_dir": "~/papers"})
    backup = state_from_saved_defaults(BackupRequest, {}, saved.values, saved.config_path)

    backup.set_base_dir(Path.home() / "records")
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
    backup = state_from_saved_defaults(BackupRequest, {}, before.values, before.config_path)
    assert step_choice(backup, "qr_chunk_size", 1, before) is None
    assert _changed(backup, before) == ["qr_chunk_size"]

    after = _saved({"qr_chunk_size": density})

    changed = _changed(backup, after)
    assert changed == ([] if density == 640 else ["qr_chunk_size"])
    assert (held_work({"backup": backup}, after) == ()) == (density == 640)


def test_a_backup_that_leaves_the_density_open_holds_nothing_when_the_saved_one_changes() -> None:
    backup = state_from_saved_defaults(BackupRequest, {}, _saved({}).values, None)

    assert held_work({"backup": backup}, _saved({"qr_chunk_size": 640})) == ()


# Following changed settings

TASKS: tuple[type[BaseModel], ...] = (
    BackupRequest,
    RestoreRequest,
    AddFilesRequest,
    RebuildRequest,
    ReplacementRecoveryRequest,
    KitRequest,
)


@pytest.mark.parametrize("task", TASKS)
def test_an_untouched_task_follows_changed_settings_fully(task: type[BaseModel]) -> None:
    before, after = _saved({}), _saved({"page_size": "LETTER", "render_style": "forge"})
    state = state_from_saved_defaults(task, {}, before.values, before.config_path)

    followed = follow_saved_settings(state, before, after)

    assert (
        followed.model_dump()
        == state_from_saved_defaults(task, {}, after.values, after.config_path).model_dump()
    )
    assert followed.model_fields_set == set()


def test_a_choice_that_was_put_back_follows_changed_settings() -> None:
    before, after = _saved({}), _saved({"page_size": "LETTER"})
    backup = state_from_saved_defaults(BackupRequest, {}, before.values, before.config_path)
    backup.paper_size = before.paper_size

    assert follow_saved_settings(backup, before, after).paper_size == "LETTER"


def test_what_the_user_chose_stays_and_the_rest_follows(tmp_path: Path) -> None:
    before = _saved({})
    after = _saved({"page_size": "LETTER", "render_style": "forge", "backup_shard_count": 5})
    backup = state_from_saved_defaults(BackupRequest, {}, before.values, before.config_path)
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
    backup = state_from_saved_defaults(BackupRequest, {}, before.values, before.config_path)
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
    backup = state_from_saved_defaults(BackupRequest, {}, before.values, before.config_path)
    backup.design = "archive"

    followed = follow_saved_settings(backup, before, after)

    assert (followed.design, followed.paper_size) == ("archive", "A4")
    assert followed.base_dir == Path("/records")


def test_settings_that_are_being_edited_are_not_replaced() -> None:
    before, after = _saved({}), _saved({"page_size": "LETTER"})

    assert follow_saved_settings(before, before, after) is before
