"""A computer on which the app is opened for the first time, for tests and pictures."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path

from textual.message import Message

from ethernity.app.desk.app import DeskApp
from ethernity.config import (
    first_run_onboarding_configured_fields,
    first_run_onboarding_marker_path,
)
from ethernity.core.app_paths import DEFAULT_CONFIG_FILENAME, user_config_file_path
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.first_setup import FirstSetup
from ethernity.tasks.settings import read_settings_file
from ethernity.tasks.update_check import UpdateCheck
from tests.support.desk import Desk, open_desk, quick_clock

# Made up, so that no change of the pages changes a test or a picture. Every number is another one.
PAGES = {
    "A4": {"sentinel": 31, "archive": 7, "forge": 32, "ledger": 8, "maritime": 9},
    "LETTER": {"sentinel": 41, "archive": 17, "forge": 42, "ledger": 18, "maritime": 19},
    "A5": {"sentinel": 51, "archive": 27, "forge": 52, "ledger": 28, "maritime": 29},
}

PAPER = "What paper do you print on?"
DESIGN = "How should the pages look?"
SHEETS = "How many sheets hold the key?"


def made_up_pages(backup: BackupTaskState) -> int | None:
    return PAGES[backup.paper_size][backup.design]


# The setup as it is, but without real counting.
MADE_UP = FirstSetup(count_pages=made_up_pages)


class NewComputer:
    """The settings folder of the user of this process, which the test must have moved away."""

    @property
    def settings_file(self) -> Path:
        return user_config_file_path(DEFAULT_CONFIG_FILENAME)

    @property
    def values(self) -> Mapping[str, object]:
        """What the settings file says about the three questions."""

        settings = read_settings_file().settings
        names = ("page_size", "render_style", "backup_shard_count", "backup_shard_threshold")
        return {name: settings.setting_value(name) for name in names}

    @property
    def answered(self) -> frozenset[str] | None:
        """What the file for a finished setup names. None while there is no such file."""

        if not first_run_onboarding_marker_path().exists():
            return None
        return first_run_onboarding_configured_fields()

    @asynccontextmanager
    async def start(
        self,
        size: tuple[int, int] = (120, 36),
        *,
        setup: FirstSetup | None = MADE_UP,
        updates: UpdateCheck | None = None,
        watch: Callable[[Message], None] = lambda _message: None,
    ) -> AsyncIterator[Desk]:
        app = DeskApp(clock=quick_clock(), setup=setup, updates=updates)
        async with open_desk(app, size=size, watch=watch) as opened:
            yield opened


async def see(opened: Desk, *words: str) -> None:
    await opened.until(lambda: opened.sees(*words), " and ".join(words))


__all__ = ["DESIGN", "MADE_UP", "PAGES", "PAPER", "SHEETS", "NewComputer", "made_up_pages", "see"]
