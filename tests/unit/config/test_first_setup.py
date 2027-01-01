"""The first setup: who gets it, what its answers save, and what it counts pages for."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from random import Random

import pytest

from ethernity.app.desk.defaults import load_saved_settings_or_problem
from ethernity.app.desk.first_setup import (
    SETUP_STEPS,
    SetupAnswers,
    SetupStep,
    first_setup_is_due,
)
from ethernity.app.desk.pictures.fan import SheetRow
from ethernity.app.desk.preferences import SettingsTaskState, read_settings_file, save_settings
from ethernity.app.desk.printing import page_plan
from ethernity.app.desk.printing.page_plan import EXAMPLE_KB, count_backup, count_example_backup
from ethernity.app.desk.setup import _picture
from ethernity.app.desk.task_story import sheet_papers
from ethernity.config import (
    first_run_onboarding_configured_fields,
    first_run_onboarding_marker_path,
    first_run_onboarding_needed,
    get_config_snapshot,
    init_user_config,
    mark_first_run_onboarding_complete,
    migrate_existing_user_config,
)
from ethernity.config.editing import service
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.core.app_paths import DEFAULT_CONFIG_FILENAME, user_config_file_path
from ethernity.jobs.shared.backup_facts import RECOMMENDED_RECOVERY, SUGGESTED_RECOVERY, SheetQuorum
from ethernity.jobs.shared.issues import TaskIssue

BUILT_IN = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def settings_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Where the settings are, in a folder that is not there yet."""

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    return user_config_file_path(DEFAULT_CONFIG_FILENAME)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _usual() -> SetupAnswers:
    return SetupAnswers.usual_ones(read_settings_file().settings)


def _to_save(answers: SetupAnswers, *answered: SetupStep) -> SettingsTaskState:
    settings = answers.to_save(frozenset(answered))
    assert isinstance(settings, SettingsTaskState), settings
    return settings


# Who gets it


def _is_due() -> bool:
    """Ask as the app does, which also has no saved settings while the file can't be used."""

    settings, _ = load_saved_settings_or_problem()
    return first_setup_is_due(settings)


def test_a_new_user_gets_it_and_looking_writes_nothing(settings_file: Path) -> None:
    assert _is_due()
    assert not settings_file.parent.exists()


def test_a_user_who_changed_nothing_gets_it(settings_file: Path) -> None:
    init_user_config()
    assert settings_file.read_text(encoding="utf-8") == BUILT_IN
    assert _is_due()


def test_an_old_file_that_nobody_changed_counts_as_unchanged(settings_file: Path) -> None:
    # A file from before the options for new versions were added, with a comment of its own.
    before, _, after = BUILT_IN.partition("[updates]")
    old = "# mine\n" + before + "[" + after.partition("\n[")[2]
    _write(settings_file, old)
    migrate_existing_user_config()
    assert settings_file.read_text(encoding="utf-8") != old
    assert _is_due()


@pytest.mark.parametrize(
    ("built_in", "changed"),
    [
        ('size = "A4"', 'size = "A5"'),
        ("no_animations = false", "no_animations = true"),
        # The app has no setting for these. They can be changed in the file.
        ("\nborder = 4", "\nborder = 2"),
        ('kind = "png"', 'kind = "svg"'),
        ('dark = "#000000"', 'dark = "#101010"'),
    ],
)
def test_a_user_who_changed_any_setting_does_not_get_it(
    settings_file: Path, built_in: str, changed: str
) -> None:
    assert BUILT_IN.count(built_in) == 1
    _write(settings_file, BUILT_IN.replace(built_in, changed))
    assert not _is_due()


def test_the_border_of_older_versions_counts_as_unchanged(settings_file: Path) -> None:
    _write(settings_file, BUILT_IN.replace("\nborder = 4", "\nborder = 0"))
    assert _is_due()


def test_another_settings_file_gets_no_setup(tmp_path: Path) -> None:
    """Its answers would go to a file that the app was not opened with."""

    other = tmp_path / "other.toml"
    _write(other, BUILT_IN)
    assert not first_setup_is_due(read_settings_file(other).settings)


@pytest.mark.parametrize("answered", [set(), {"page_size"}])
def test_it_comes_only_once(answered: set[str]) -> None:
    mark_first_run_onboarding_complete(configured_fields=answered)
    assert not _is_due()


@pytest.mark.parametrize("text", ["this is = = no settings file", '[page]\nsize = "A99"\n'])
def test_nobody_is_asked_while_the_file_has_a_mistake(settings_file: Path, text: str) -> None:
    _write(settings_file, text)
    assert not _is_due()


def test_nobody_is_asked_while_the_file_cannot_be_read(settings_file: Path) -> None:
    settings_file.mkdir(parents=True)
    assert not _is_due()


# The answers


def test_the_usual_answers_are_the_built_in_settings() -> None:
    answers = _usual()
    built_in = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)
    assert (answers.paper, answers.design) == (built_in.paper_size, built_in.design)
    assert answers.sheets == RECOMMENDED_RECOVERY
    assert answers.papers == built_in.options["page_sizes"]
    assert answers.designs[0] == built_in.design
    assert sorted(answers.designs) == sorted(built_in.available_designs)
    assert answers.sheet_numbers == SUGGESTED_RECOVERY


def test_numbers_that_are_saved_already_come_first() -> None:
    settings = read_settings_file().settings
    for key, number in (("backup_shard_count", "7"), ("backup_shard_threshold", "4")):
        changed = settings.with_number(key, number)
        assert isinstance(changed, SettingsTaskState)
        settings = changed
    answers = SetupAnswers.usual_ones(settings)
    assert answers.sheets == SheetQuorum(4, 7)
    assert answers.sheet_numbers == (SheetQuorum(4, 7), *SUGGESTED_RECOVERY)

    # Choosing the suggested ones over them counts.
    chosen = _to_save(replace(answers, sheets=RECOMMENDED_RECOVERY), *SETUP_STEPS)
    assert chosen.setting_value("backup_shard_count") == RECOMMENDED_RECOVERY.total
    assert chosen.setting_value("backup_shard_threshold") == RECOMMENDED_RECOVERY.required


def test_finishing_with_the_usual_answers_changes_no_setting() -> None:
    answers = _usual()
    assert _to_save(answers, *SETUP_STEPS).values == answers.usual.values


def test_only_questions_that_were_answered_are_saved() -> None:
    answers = replace(_usual(), paper="A5", design="forge", sheets=SheetQuorum(3, 5))
    kept = _to_save(answers, "paper")
    assert (kept.paper_size, kept.design) == ("A5", answers.usual.design)
    assert kept.setting_value("backup_shard_count") is None
    assert _to_save(answers).values == answers.usual.values
    # Nothing of this has touched the settings that it started from.
    assert answers.usual == read_settings_file().settings


def test_an_answer_that_cannot_be_used_is_refused() -> None:
    assert isinstance(replace(_usual(), paper="A99").to_save(frozenset(SETUP_STEPS)), TaskIssue)


# Saving them


def test_saving_writes_the_answers_and_says_that_the_setup_is_done(settings_file: Path) -> None:
    answers = replace(_usual(), paper="LETTER", design="ledger", sheets=SheetQuorum(3, 5))
    saved = save_settings(_to_save(answers, *SETUP_STEPS))

    assert saved.problem is None
    read = read_settings_file().settings
    assert (read.paper_size, read.design) == ("LETTER", "ledger")
    assert read.setting_value("backup_shard_count") == 5
    assert read.setting_value("backup_shard_threshold") == 3
    assert first_run_onboarding_configured_fields() == {"page_size", "render_style", "sharding"}
    # It is said once. The next save is about the settings alone.
    assert saved.settings.setup_answers is None
    first_run_onboarding_marker_path().unlink()
    assert save_settings(saved.settings).problem is None
    assert first_run_onboarding_needed()


def test_skipping_leaves_the_same_file_as_the_usual_answers(settings_file: Path) -> None:
    assert save_settings(_to_save(_usual())).problem is None
    skipped = settings_file.read_bytes()
    assert not first_run_onboarding_needed()
    assert first_run_onboarding_configured_fields() == set()
    assert get_config_snapshot().values == get_config_snapshot(DEFAULT_CONFIG_PATH).values

    settings_file.unlink()
    first_run_onboarding_marker_path().unlink()
    assert save_settings(_to_save(_usual(), *SETUP_STEPS)).problem is None
    assert settings_file.read_bytes() == skipped


def test_a_failed_save_does_not_say_that_the_setup_is_done(
    settings_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    answers = _to_save(replace(_usual(), paper="A5"), *SETUP_STEPS)
    with monkeypatch.context() as full:
        full.setattr(service, "write_text_atomic", fail)
        failed = save_settings(answers)
    assert failed.problem is not None
    assert first_run_onboarding_needed()
    assert _is_due()

    # The answers wait. The next save has them, and says it then.
    assert save_settings(failed.settings).problem is None
    assert read_settings_file().settings.paper_size == "A5"
    assert not first_run_onboarding_needed()


def test_settings_that_the_setup_has_not_answered_say_nothing_about_it() -> None:
    assert save_settings(read_settings_file().settings).problem is None
    assert first_run_onboarding_needed()


# What it shows


def test_every_sheet_is_dealt() -> None:
    answers = replace(_usual(), sheets=SheetQuorum(3, 5))
    row = _picture("sheets", answers)
    assert isinstance(row, SheetRow)
    assert row.needed == 3
    assert [sheet.name for sheet in row.sheets] == [f"SHARD {number}" for number in range(1, 6)]
    sheets = sheet_papers(answers.sheets, "backup", most=5)
    places = [sheet.document.sheet for sheet in sheets]
    assert [(place.index, place.total, place.threshold) for place in places if place] == [
        (number, 5, 3) for number in range(1, 6)
    ]


def test_the_example_is_counted_like_a_real_backup(tmp_path: Path) -> None:
    """New backup, with one file of that size that can't be packed smaller."""

    answers = replace(_usual(), paper="A5")
    backup = answers.example_backup("ledger")
    assert (backup.paper_size, backup.design) == ("A5", "ledger")
    assert backup.facts().recovery == RECOMMENDED_RECOVERY

    photo = tmp_path.resolve() / "photo.jpg"
    photo.write_bytes(Random("any photo").randbytes(EXAMPLE_KB * 1000))
    plan = count_backup(backup.model_copy(update={"input_paths": [photo]})).plan
    assert plan is not None
    assert count_example_backup(backup) == plan.pages


def test_counting_writes_no_settings(settings_file: Path) -> None:
    backup = _usual().example_backup("archive")
    assert not settings_file.parent.exists()
    assert count_example_backup(backup) is not None
    assert not settings_file.parent.exists()


def test_there_is_no_count_when_the_example_cannot_be_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_folder() -> None:
        raise PermissionError

    monkeypatch.setattr(page_plan, "TemporaryDirectory", no_folder)
    assert count_example_backup(_usual().example_backup("sentinel")) is None
