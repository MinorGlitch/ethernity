"""The saved settings as rows to change: every change is a whole that the app can use."""

from __future__ import annotations

from itertools import product
from pathlib import Path
from unittest.mock import patch

import pytest

from ethernity.app.desk import preferences
from ethernity.app.desk.preferences import (
    SETTINGS,
    SettingsTaskState,
    read_settings_file,
    save_settings,
)
from ethernity.app.desk.task_types import TaskModels
from ethernity.app.desk.widgets.choices import CANNOT_STEP, ChoiceRow
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.jobs.shared.issues import JobIssue


@pytest.fixture
def config_file(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_bytes(DEFAULT_CONFIG_PATH.read_bytes())
    return path


def _built_in(**changes: object) -> SettingsTaskState:
    settings = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)
    for key, value in changes.items():
        settings.set_setting_value(key, value)
    return settings


def _rows(settings: SettingsTaskState) -> dict[str, ChoiceRow]:
    return {row.key: row for row in settings.choice_rows() if isinstance(row, ChoiceRow)}


def _can_go(row: ChoiceRow) -> bool:
    return row.can_go_down or row.can_go_up


def _changed(outcome: SettingsTaskState | JobIssue) -> SettingsTaskState:
    assert isinstance(outcome, SettingsTaskState), outcome
    assert not outcome.errors()
    return outcome


def _refusal(outcome: SettingsTaskState | JobIssue) -> str:
    assert isinstance(outcome, JobIssue)
    return outcome.message


def _sheets(settings: SettingsTaskState) -> tuple[object, ...]:
    return tuple(
        settings.setting_value(f"backup_{name}")
        for name in ("shard_threshold", "shard_count", "signing_key_shard_threshold")
    ) + (settings.setting_value("backup_signing_key_shard_count"),)


def test_every_saved_setting_has_exactly_one_row() -> None:
    settings = _changed(_built_in().stepped("backup_signing_key_mode", 1))
    keys = [row.key for row in settings.choice_rows() if isinstance(row, ChoiceRow)]

    assert len(keys) == len(set(keys))
    assert set(SETTINGS) == set(keys)


def test_a_broken_section_uses_its_first_setting_even_when_displayed_later() -> None:
    settings = _built_in()
    settings.values["defaults"] = "invalid"
    issue = settings.errors()[0]

    assert issue.section == "backup_base_dir"
    assert issue.message == "Input base folder must be an object."


def test_the_rows_say_the_values_in_words() -> None:
    values = {key: row.value for key, row in _rows(_built_in()).items()}

    assert values["render_style"] == "Sentinel"
    assert values["qr_chunk_size"] == "512 bytes"
    assert values["qr_error"] == "medium"
    assert (values["backup_shard_count"], values["backup_shard_threshold"]) == ("3", "2")
    assert values["backup_signing_key_mode"] == "in the backup"
    assert values["backup_output_dir"] == "the current folder"
    assert values["recover_output"] == "ask every time"
    assert values["extension_chunk_min"] == "4 KB"
    # Stored the other way round.
    assert values["ui_no_animations"] == values["ui_no_color"] == "on"
    assert values["check_for_updates"] == "don't look"
    assert not any(row.changed for row in _rows(_built_in()).values())
    looking = _rows(_changed(_built_in().stepped("check_for_updates", 1)))
    assert looking["check_for_updates"].value == "look once a day"


def test_every_choice_that_steps_has_another_value() -> None:
    rows = _rows(_built_in()).values()

    assert [row.label for row in rows if row.kind == "step" and not _can_go(row)] == []


def test_a_step_leaves_the_settings_it_started_from_as_they_were() -> None:
    before = _built_in()

    after = _changed(before.stepped("ui_no_animations", -1))

    assert after.setting_value("ui_no_animations") is True
    assert before.setting_value("ui_no_animations") is False
    assert _rows(after)["ui_no_animations"].changed


def test_sheets_and_needed_are_always_saved_together() -> None:
    more = _changed(_built_in().stepped("backup_shard_count", 1))
    assert _sheets(more)[:2] == (2, 4)

    all_needed = _changed(
        _changed(more.stepped("backup_shard_threshold", 1)).stepped("backup_shard_threshold", 1)
    )
    assert _sheets(all_needed)[:2] == (4, 4)
    fewer = _changed(all_needed.stepped("backup_shard_count", -1))
    assert _sheets(fewer)[:2] == (3, 3)


def test_there_is_no_way_to_save_no_sheets() -> None:
    one = _changed(_built_in().with_number("backup_shard_count", "1"))

    assert _sheets(one)[:2] == (1, 1)
    assert not _rows(one)["backup_shard_count"].can_go_down


def test_own_sheets_for_the_signing_key_bring_all_their_numbers_and_take_them_away() -> None:
    own = _changed(_built_in().stepped("backup_signing_key_mode", 1))
    assert _sheets(own) == (2, 3, 2, 3)
    assert _rows(own)["backup_signing_key_shard_count"].value == "3"

    more = _changed(own.stepped("backup_signing_key_shard_count", 1))
    assert _sheets(more) == (2, 3, 2, 4)

    back = _changed(more.stepped("backup_signing_key_mode", -1))
    assert _sheets(back) == (2, 3, None, None)
    assert "backup_signing_key_shard_count" not in _rows(back)


def test_all_design_and_paper_pairs_apply_to_tasks() -> None:
    options = _built_in().options
    for design, paper in product(options["render_styles"], options["page_sizes"]):
        TaskModels.fresh(_built_in(render_style=design, page_size=paper))


def test_design_and_paper_choices_stop_only_at_the_ends() -> None:
    options = _built_in().options
    for key, values in (
        ("render_style", options["render_styles"]),
        ("page_size", options["page_sizes"]),
    ):
        for place, value in enumerate(values):
            settings = _built_in(**{key: value})
            for step in (1, -1):
                stepped = settings.stepped(key, step)
                if place + step in range(len(values)):
                    assert _changed(stepped).setting_value(key) == values[place + step]
                else:
                    assert stepped == CANNOT_STEP


def test_a_typed_number_is_kept_as_it_is_and_steps_go_on_from_there() -> None:
    typed = _changed(_built_in().with_number("qr_chunk_size", " 700 "))

    assert _rows(typed)["qr_chunk_size"].value == "700 bytes"
    assert _changed(typed.stepped("qr_chunk_size", 1)).setting_value("qr_chunk_size") == 768


@pytest.mark.parametrize(
    ("key", "text", "reason"),
    [
        ("qr_chunk_size", "many", "Type a whole number, 1 or more."),
        ("qr_chunk_size", "0", "Type a whole number, 1 or more."),
        ("backup_shard_count", "256", "Type a whole number from 1 to 255."),
        ("backup_shard_threshold", "4", "Type a whole number from 1 to 3."),
        ("extension_chunk_target", "100", "Type a whole number from 4096 to 65536."),
    ],
)
def test_a_number_that_can_not_be_used_is_refused_with_the_reason(
    key: str, text: str, reason: str
) -> None:
    assert _refusal(_built_in().with_number(key, text)) == reason


def test_a_folder_is_saved_and_taken_away_again(tmp_path: Path) -> None:
    saved = _changed(_built_in().with_folder("backup_output_dir", tmp_path / "not there yet"))
    assert saved.path_value("backup_output_dir") == tmp_path / "not there yet"
    assert _rows(saved)["backup_output_dir"].changed

    assert not _rows(_changed(saved.with_folder("backup_output_dir", None)))[
        "backup_output_dir"
    ].changed


def test_high_correction_says_that_no_kit_can_be_printed() -> None:
    high = _changed(_built_in().stepped("qr_error", 1))

    assert "kits can't be printed" in (_rows(high)["qr_error"].hint or "")
    assert "kits" not in (_rows(_built_in())["qr_error"].hint or "")


def test_one_group_goes_back_and_the_others_stay() -> None:
    settings = _built_in(render_style="maritime", ui_quiet=True, backup_shard_count=5)
    settings.set_setting_value("backup_shard_threshold", 3)
    assert settings.changed_groups() == (
        "Paper",
        "New backups",
        "In scripts, ethernity run",
    )

    back = _changed(settings.with_group_back("New backups"))

    assert back.changed_groups() == ("Paper", "In scripts, ethernity run")
    assert _sheets(back) == (None, None, None, None)
    assert _changed(back.with_everything_back()).changed_groups() == ()


def test_a_wrong_value_blocks_other_changes_until_it_is_put_back(config_file: Path) -> None:
    words = config_file.read_text(encoding="utf-8")
    config_file.write_text(
        words.replace('style = "sentinel"', 'style = "forge"').replace(
            "chunk_size = 512", 'chunk_size = "x"', 1
        ),
        encoding="utf-8",
    )

    file = read_settings_file(config_file)

    assert file.problem is not None
    assert "QR density must be an integer" in file.problem.message
    assert file.settings.errors()
    assert _rows(file.settings)["qr_chunk_size"].value == "x"
    assert "QR density" in _refusal(file.settings.stepped("page_size", 1))
    # The good values of the file stay.
    right = _changed(file.settings.with_wrong_values_back())
    assert (right.design, right.setting_value("qr_chunk_size")) == ("forge", 512)


def test_values_that_contradict_each_other_can_be_put_back() -> None:
    wrong = _built_in(
        backup_signing_key_mode="sharded", backup_signing_key_shard_count=2, page_size="B0"
    )

    right = _changed(wrong.with_wrong_values_back())

    assert _sheets(right) == (None, None, None, None)
    assert right.paper_size == "A4"


def test_reset_follows_new_errors_and_stops_once_the_settings_are_valid() -> None:
    # Resetting contradictory shard counts leaves the signing key without recovery shards.
    wrong = _built_in(
        backup_shard_count=3,
        backup_shard_threshold=4,
        backup_signing_key_mode="sharded",
        backup_signing_key_shard_count=3,
        backup_signing_key_shard_threshold=2,
        ui_quiet=True,
    )
    assert [issue.section for issue in wrong.errors()] == ["backup_shard_count"]

    with patch.object(
        preferences, "assess_config_values", wraps=preferences.assess_config_values
    ) as assess:
        result = wrong.with_wrong_values_back()

    assert assess.call_count == 3
    right = _changed(result)
    assert _sheets(right) == (None, None, None, None)
    assert right.setting_value("backup_signing_key_mode") is None
    assert right.setting_value("ui_quiet") is True
    assert _sheets(wrong) == (4, 3, 2, 3)


def test_a_custom_density_keeps_the_scan_hint_and_allows_other_changes() -> None:
    settings = _changed(_built_in().with_number("qr_chunk_size", "9000"))

    assert _rows(settings)["qr_chunk_size"].hint == "Harder to scan. Test a printed page"
    assert isinstance(settings.stepped("page_size", 1), SettingsTaskState)


def test_a_file_that_is_no_toml_says_what_the_next_change_does(config_file: Path) -> None:
    config_file.write_text("this is [not toml", encoding="utf-8")

    file = read_settings_file(config_file)

    assert file.problem is not None
    assert "keeps the old one" in file.problem.message
    saved = save_settings(_changed(file.settings.stepped("qr_error", -1)))
    assert saved.problem is None
    assert saved.notes and "kept as" in saved.notes[0]
    assert read_settings_file(config_file).problem is None


def test_a_save_that_fails_says_so_and_stays_pending(config_file: Path) -> None:
    settings = _changed(read_settings_file(config_file).settings.stepped("qr_error", -1))
    away = config_file.rename(config_file.with_name("away.toml"))

    failed = save_settings(settings)

    assert failed.problem is not None and "could not be saved" in failed.problem.message
    assert failed.settings.save_pending
    away.rename(config_file)
    again = save_settings(failed.settings)
    assert again.problem is None
    assert not again.settings.save_pending
    assert read_settings_file(config_file).settings.setting_value("qr_error") == "L"


def test_a_file_that_is_gone_is_named_and_the_built_in_settings_are_shown(tmp_path: Path) -> None:
    file = read_settings_file(tmp_path / "gone.toml")

    assert file.problem is not None and "can't be read" in file.problem.message
    assert file.settings.design == "sentinel"


def _own_theme(config_file: Path, name: str) -> None:
    folder = config_file.parent / "themes"
    folder.mkdir(exist_ok=True)
    (folder / f"{name}.toml").write_text("", encoding="utf-8")


def _steps_through(settings: SettingsTaskState, key: str) -> list[str]:
    """What the row says at each step, from its first value to its last."""

    said = [_rows(settings)[key].value]
    while _rows(settings)[key].can_go_up:
        settings = _changed(settings.stepped(key, 1))
        said.append(_rows(settings)[key].value)
    return said


def test_the_themes_are_ours_that_of_the_terminal_and_those_of_the_user(config_file: Path) -> None:
    ours = ["Ethernity", "Catppuccin", "Catppuccin Latte", "Gruvbox", "Nord", "Tokyo Night"]
    assert _steps_through(_built_in(), "ui_theme") == [*ours, "like this terminal"]

    _own_theme(config_file, "zebra")
    own = read_settings_file(config_file).settings
    assert _steps_through(own, "ui_theme") == [*ours, "like this terminal", "zebra"]
    assert _steps_through(own, "ui_see_through") == ["solid", "see-through"]


def test_without_a_terminal_nothing_is_offered_that_only_it_can_show(config_file: Path) -> None:
    _own_theme(config_file, "zebra")
    settings = read_settings_file(config_file, in_terminal=False).settings

    assert "like this terminal" not in _steps_through(settings, "ui_theme")
    assert _steps_through(settings, "ui_theme")[-1] == "zebra"
    assert "ui_see_through" not in _rows(settings)


def test_a_terminal_that_cannot_be_asked_can_still_show_behind(config_file: Path) -> None:
    settings = read_settings_file(config_file, terminal_theme=False).settings

    assert "like this terminal" not in _steps_through(settings, "ui_theme")
    assert _steps_through(settings, "ui_see_through") == ["solid", "see-through"]

    settings.set_setting_value("ui_theme", "terminal")
    assert _rows(settings)["ui_theme"].hint == "Not on Windows. Here it is the usual look"
    # It is the usual look there, which the switch does change.
    assert _rows(settings)["ui_see_through"].hint != "This theme always shows the terminal"


def test_what_a_terminal_has_saved_is_kept_without_one(config_file: Path) -> None:
    words = config_file.read_text(encoding="utf-8")
    saved = words.replace('"ethernity"', '"Terminal"').replace("through = false", "through = true")
    config_file.write_text(saved, encoding="utf-8")

    settings = read_settings_file(config_file, in_terminal=False).settings
    row = _rows(settings)["ui_theme"]
    assert (row.value, row.hint) == (
        "like this terminal",
        "Only in a terminal. Here it is the usual look",
    )

    assert save_settings(_changed(settings.stepped("page_size", 1))).problem is None
    kept = read_settings_file(config_file).settings
    assert (kept.theme, kept.setting_value("ui_see_through")) == ("terminal", True)
    assert _rows(kept)["ui_see_through"].hint == "This theme always shows the terminal"


def test_a_theme_that_is_gone_still_has_its_name_in_the_row() -> None:
    gone = _built_in(ui_theme="gone\x1b[31m")

    assert _rows(gone)["ui_theme"].value == "gone\N{REPLACEMENT CHARACTER}[31m"
    assert _rows(_changed(gone.stepped("ui_theme", 1)))["ui_theme"].value == "Catppuccin"
