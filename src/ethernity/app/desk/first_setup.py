"""The setup for someone who opens the app for the first time: who gets it, and what it answers."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal, Self

from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.config import (
    ONBOARDING_FIELD_PAGE_SIZE,
    ONBOARDING_FIELD_RENDER_STYLE,
    ONBOARDING_FIELD_SHARDING,
    AppConfig,
    first_run_onboarding_needed,
    load_app_config,
    resolve_config_snapshot_path,
)
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.backup_facts import RECOMMENDED_RECOVERY, SUGGESTED_RECOVERY, SheetQuorum
from ethernity.jobs.shared.defaults import state_from_saved_defaults
from ethernity.jobs.shared.issues import TaskIssue

# Keeps the setup away for one start. Programs that drive the app set it.
NO_SETUP_ENV = "ETHERNITY_NO_SETUP"

SetupStep = Literal["paper", "design", "sheets"]
SETUP_STEPS: tuple[SetupStep, ...] = ("paper", "design", "sheets")

# The QR border of every settings file that was shipped before the border became 4.
_OLD_QR_BORDER = 0

# How the file that says the setup is done names the questions.
_SAVED_NAMES: dict[SetupStep, str] = {
    "paper": ONBOARDING_FIELD_PAGE_SIZE,
    "design": ONBOARDING_FIELD_RENDER_STYLE,
    "sheets": ONBOARDING_FIELD_SHARDING,
}


def first_setup_is_due(settings: SettingsTaskState) -> bool:
    """Whether to show the setup: it was never finished or skipped, and nothing was changed yet.

    The values are compared, not the text of the file, because a new version adds options to an
    old file. Someone whose settings can't be read or used is never asked, nor is someone who opened
    the app with another settings file: the answers go to the user's own.
    """

    if settings.config_path is not None or not first_run_onboarding_needed():
        return False
    try:
        return _shipped_values(resolve_config_snapshot_path()) == _shipped_values(
            DEFAULT_CONFIG_PATH
        )
    except (OSError, RuntimeError, ValueError):
        return False


def _shipped_values(path: Path) -> AppConfig:
    """What a settings file says. The border of an older version counts as that of today."""

    config = load_app_config(path)
    if config.qr_config.border != _OLD_QR_BORDER:
        return config
    border = load_app_config(DEFAULT_CONFIG_PATH).qr_config.border
    return replace(config, qr_config=config.qr_config.model_copy(update={"border": border}))


@dataclass(frozen=True, slots=True)
class SetupAnswers:
    """What the setup would save. ``usual`` are the settings that it started from.

    It starts with the usual answers. Each change gives new answers.
    """

    usual: SettingsTaskState
    paper: str
    design: str
    sheets: SheetQuorum

    @classmethod
    def usual_ones(cls, settings: SettingsTaskState) -> Self:
        return cls(settings, settings.paper_size, settings.design, _usual_sheets(settings))

    # What there is to choose from. The usual answer is one of them.

    @property
    def papers(self) -> tuple[str, ...]:
        return self.usual.options["page_sizes"]

    @property
    def designs(self) -> tuple[str, ...]:
        """The usual one first. One that can't be printed on all of the papers is left out."""

        names = [
            name
            for name in self.usual.available_designs
            if all(name in self.usual.designs_for(paper) for paper in self.papers)
        ]
        return tuple(sorted(names, key=lambda name: name != self.usual.design))

    @property
    def sheet_numbers(self) -> tuple[SheetQuorum, ...]:
        """The suggested ones, after other numbers that are already saved."""

        usual = _usual_sheets(self.usual)
        return usual, *(suggested for suggested in SUGGESTED_RECOVERY if suggested != usual)

    def example_backup(self, design: str) -> BackupRequest:
        """A new backup on the chosen paper, in one of the designs, with nothing in it yet."""

        backup = state_from_saved_defaults(
            BackupRequest, {}, self.usual.values, self.usual.config_path
        )
        return backup.model_copy(update={"paper_size": self.paper, "design": design})

    def to_save(self, answered: frozenset[SetupStep]) -> SettingsTaskState | TaskIssue:
        """The settings with these answers in them. The other questions keep the usual answer.

        Saving them also says that the setup is done.
        """

        words = {}
        if "paper" in answered:
            words["page_size"] = self.paper
        if "design" in answered:
            words["render_style"] = self.design
        settings = self.usual.with_words(words)
        # The usual sheets need no numbers of their own, just as after a skip.
        if "sheets" in answered and self.sheets != _usual_sheets(self.usual):
            if not isinstance(settings, TaskIssue):
                settings = settings.with_number("backup_shard_count", str(self.sheets.total))
            if not isinstance(settings, TaskIssue):
                settings = settings.with_number("backup_shard_threshold", str(self.sheets.required))
        if isinstance(settings, TaskIssue):
            return settings
        names = frozenset(_SAVED_NAMES[step] for step in answered)
        return settings.model_copy(update={"setup_answers": names})


def _usual_sheets(settings: SettingsTaskState) -> SheetQuorum:
    backup = state_from_saved_defaults(BackupRequest, {}, settings.values, settings.config_path)
    return backup.facts().recovery or RECOMMENDED_RECOVERY


__all__ = [
    "NO_SETUP_ENV",
    "SETUP_STEPS",
    "SetupAnswers",
    "SetupStep",
    "first_setup_is_due",
]
