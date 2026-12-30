#!/usr/bin/env python3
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

import copy
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field

from ethernity.app.desk import palettes
from ethernity.app.desk.shown_text import shown_text
from ethernity.app.desk.widgets.choices import CANNOT_STEP, ChoiceRow, ChoiceSteps
from ethernity.config import ConfigSnapshot, apply_config_patch, get_config_snapshot
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.config.types import DEFAULT_EXTENSION_CHUNKING_PROFILE
from ethernity.config.validation import ConfigIssue, assess_config_values
from ethernity.core.app_paths import user_config_file_path
from ethernity.crypto.sharding import MAX_SHARES
from ethernity.encoding.chunking import DEFAULT_CHUNK_SIZE
from ethernity.formats.extension_constants import MIN_EXTENSION_CHUNK_SIZE
from ethernity.jobs.shared.backup_facts import RECOMMENDED_RECOVERY
from ethernity.jobs.shared.file_summary import display_path
from ethernity.jobs.shared.issues import TaskIssue
from ethernity.jobs.shared.page_layout import (
    BACKUP_RENDER_DOC_TYPES,
    KIT_RENDER_DOC_TYPES,
    require_workflow_page_size,
)
from ethernity.page_sizes import (
    DEFAULT_PAPER_SIZE_NAME,
    PaperSizeName,
    paper_size_display_name,
    resolve_paper_size,
)


@dataclass(frozen=True, slots=True)
class Setting:
    path: tuple[str, ...]
    title: str
    default: object = None
    choices: str | None = None
    label: str | None = None
    hint: str | None = None
    folder: tuple[str, str] | None = None
    numbers: Sequence[int] = ()
    inverted: bool = False
    switch_words: tuple[str, str] = ("off", "on")


_SOLID, _SEE_THROUGH = "solid", "see-through"
QR_DENSITIES = range(128, 1537, 128)
_SHARD_COUNTS = range(1, MAX_SHARES + 1)
_CHUNK_SIZES = tuple(2**power for power in range(12, 21))

# A problem with a whole section belongs to its first setting here, independent of screen order.
SETTINGS = {
    "render_style": Setting(
        ("render", "style"), "Print design", "sentinel", choices="render_styles", label="Design"
    ),
    "page_size": Setting(
        ("page", "size"), "Paper size", DEFAULT_PAPER_SIZE_NAME, choices="page_sizes"
    ),
    "qr_error": Setting(
        ("qr", "error"),
        "QR correction",
        "M",
        choices="qr_error_correction",
        hint="Higher: survives more, takes more codes",
    ),
    "qr_chunk_size": Setting(
        ("qr", "chunk_size"),
        "QR density",
        DEFAULT_CHUNK_SIZE,
        label="QR code density",
        hint="Bigger: fewer pages, finer codes",
        numbers=QR_DENSITIES,
    ),
    "extension_chunk_target": Setting(
        ("extension", "chunking", "target_size"),
        "Update chunk target",
        DEFAULT_EXTENSION_CHUNKING_PROFILE.target_size,
        label="Typical chunk",
        hint="For the first update of a backup",
        numbers=_CHUNK_SIZES,
    ),
    "extension_chunk_min": Setting(
        ("extension", "chunking", "min_size"),
        "Update chunk minimum",
        DEFAULT_EXTENSION_CHUNKING_PROFILE.min_size,
        label="Smallest chunk",
        hint="For the first update of a backup",
        numbers=_CHUNK_SIZES,
    ),
    "extension_chunk_max": Setting(
        ("extension", "chunking", "max_size"),
        "Update chunk maximum",
        DEFAULT_EXTENSION_CHUNKING_PROFILE.max_size,
        label="Largest chunk",
        hint="For the first update of a backup",
        numbers=_CHUNK_SIZES,
    ),
    "backup_base_dir": Setting(
        ("defaults", "backup", "base_dir"),
        "Input base folder",
        label="Keep paths from",
        hint="How names look after a restore",
        folder=("Keep the paths of a backup from", "automatic"),
    ),
    "backup_output_dir": Setting(
        ("defaults", "backup", "output_dir"),
        "Backup parent folder",
        label="Save in",
        hint="Each backup gets its own folder in it",
        folder=("Save new backups in", "the current folder"),
    ),
    "backup_shard_threshold": Setting(
        ("defaults", "backup", "shard_threshold"),
        "Backup: shards required",
        label="Shards needed",
        hint="This many together open the backup",
        numbers=_SHARD_COUNTS,
    ),
    "backup_shard_count": Setting(
        ("defaults", "backup", "shard_count"),
        "Backup: shards created",
        label="Shards",
        numbers=_SHARD_COUNTS,
    ),
    "backup_signing_key_mode": Setting(
        ("defaults", "backup", "signing_key_mode"),
        "Backup signing key",
        choices="signing_key_modes",
        label="Signing key",
        hint="Adding files and new shards need it",
    ),
    "backup_signing_key_shard_threshold": Setting(
        ("defaults", "backup", "signing_key_shard_threshold"),
        "Backup key shards required",
        label="Key shards needed",
        numbers=_SHARD_COUNTS,
    ),
    "backup_signing_key_shard_count": Setting(
        ("defaults", "backup", "signing_key_shard_count"),
        "Backup key shards created",
        label="Signing key shards",
        numbers=_SHARD_COUNTS,
    ),
    "backup_payload_codec": Setting(
        ("defaults", "backup", "payload_codec"),
        "Backup compression",
        "auto",
        choices="payload_codecs",
        label="Compression",
        hint="Automatic: only when it saves space",
    ),
    "backup_qr_payload_codec": Setting(
        ("defaults", "backup", "qr_payload_codec"),
        "Backup QR encoding",
        "raw",
        choices="qr_payload_codecs",
        label="Backup QR codes",
        hint="Base64 only for a scanner that needs it",
    ),
    "recover_output": Setting(
        ("defaults", "recover", "output"),
        "Restore output folder",
        label="Restore to",
        folder=("Restore to", "ask every time"),
    ),
    "add_files_base_dir": Setting(
        ("defaults", "add_files", "base_dir"),
        "Update base folder",
        label="Update paths from",
        hint="The same for the files of an update",
        folder=("Keep the paths of an update from", "automatic"),
    ),
    "add_files_qr_payload_codec": Setting(
        ("defaults", "add_files", "qr_payload_codec"),
        "Update QR encoding",
        "raw",
        choices="qr_payload_codecs",
        label="Update QR codes",
        hint="Base64 only for a scanner that needs it",
    ),
    "ui_quiet": Setting(("ui", "quiet"), "Quiet output", False, label="Quiet"),
    "ui_no_color": Setting(
        ("ui", "no_color"), "Disable color", False, label="Colour", inverted=True
    ),
    "ui_no_animations": Setting(
        ("ui", "no_animations"), "Disable animations", False, label="Animations", inverted=True
    ),
    "ui_show_internals": Setting(
        ("ui", "show_internals"),
        "Show backup diagnostics",
        False,
        label="Diagnostics",
        hint="On: ctrl+p shows what a new backup holds",
    ),
    "ui_theme": Setting(("ui", "theme"), "Theme", palettes.USUAL, choices="themes"),
    "ui_see_through": Setting(
        ("ui", "see_through"),
        "Background",
        False,
        hint="Shows what is behind the terminal",
        switch_words=(_SOLID, _SEE_THROUGH),
    ),
    "check_for_updates": Setting(
        ("updates", "check"),
        "Look for new versions",
        False,
        label="New versions",
        hint="Asks GitHub for the version number",
        switch_words=("don't look", "look once a day"),
    ),
    "debug_max_bytes": Setting(
        ("debug", "max_bytes"),
        "Payload preview limit",
        1024,
        label="Preview limit",
        hint="How much a command shows of what it packs",
        numbers=tuple(2**power for power in range(8, 17)),
    ),
}

# Screen order
_ROW_GROUPS = {
    "Paper": ("render_style", "page_size", "qr_chunk_size", "qr_error"),
    "New backups": (
        "backup_shard_count",
        "backup_shard_threshold",
        "backup_signing_key_mode",
        "backup_signing_key_shard_count",
        "backup_signing_key_shard_threshold",
        "backup_output_dir",
    ),
    "This app": (
        "recover_output",
        "ui_theme",
        "ui_see_through",
        "ui_no_animations",
        "check_for_updates",
    ),
    "Rarely changed": (
        "backup_base_dir",
        "add_files_base_dir",
        "backup_payload_codec",
        "backup_qr_payload_codec",
        "add_files_qr_payload_codec",
        "extension_chunk_min",
        "extension_chunk_target",
        "extension_chunk_max",
        "ui_show_internals",
        "debug_max_bytes",
    ),
    "In scripts, ethernity run": ("ui_quiet", "ui_no_color"),
}
_CHOICE_WORDS = {
    "qr_error_correction": {"L": "low", "M": "medium", "Q": "high", "H": "highest"},
    "signing_key_modes": {"embedded": "in the backup", "sharded": "own shards"},
    "payload_codecs": {"auto": "automatic", "raw": "none", "gzip": "always"},
    "qr_payload_codecs": {"raw": "raw", "base64": "Base64"},
}
_SHEETS = ("backup_shard_threshold", "backup_shard_count")
_KEY_SHEETS = ("backup_signing_key_shard_threshold", "backup_signing_key_shard_count")
_CHUNKS = ("extension_chunk_min", "extension_chunk_target", "extension_chunk_max")
# Values that only make sense together go back to their defaults together.
_SAVED_TOGETHER = (_SHEETS, ("backup_signing_key_mode", *_KEY_SHEETS), _CHUNKS)

_THEME_WORDS = {
    "ethernity": "Ethernity",
    "catppuccin": "Catppuccin",
    "catppuccin-latte": "Catppuccin Latte",
    "gruvbox": "Gruvbox",
    "nord": "Nord",
    "tokyo-night": "Tokyo Night",
    "terminal": "like this terminal",
}


def themes_folder(config_path: Path | None = None) -> Path:
    """Where the user keeps own themes, beside the settings file."""

    file = config_path or user_config_file_path()
    return file.parent / "themes"


class SettingsTaskState(BaseModel):
    """User-facing settings state backed by the config editing service."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    config_path: Path | None = None
    values: dict[str, object] = Field(default_factory=dict)
    options: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    save_pending: bool = False
    # The questions of the first setup that these settings answer, by the names that its file uses.
    # Saving them then also says that the setup is done. None while there is nothing to say.
    setup_answers: frozenset[str] | None = None

    @classmethod
    def from_current(cls, config_path: Path | None = None) -> SettingsTaskState:
        return cls.from_snapshot(get_config_snapshot(config_path), config_path=config_path)

    @classmethod
    def from_snapshot(
        cls,
        snapshot: ConfigSnapshot,
        *,
        config_path: Path | None = None,
    ) -> SettingsTaskState:
        return cls(
            config_path=config_path,
            values=copy.deepcopy(snapshot.values),
            options={**_snapshot_options(snapshot.options), **_look_options()},
        )

    @property
    def design(self) -> str:
        return str(self.setting_value("render_style") or "sentinel")

    @property
    def theme(self) -> str:
        """The name of the theme. That of one of ours counts in capitals too."""

        name = str(self.setting_value("ui_theme") or palettes.USUAL)
        return name.lower() if name.lower() in palettes.names() else name

    @property
    def paper_size(self) -> PaperSizeName:
        return resolve_paper_size(
            str(self.setting_value("page_size") or DEFAULT_PAPER_SIZE_NAME)
        ).name

    @property
    def available_designs(self) -> tuple[str, ...]:
        return self.options.get("render_styles", ())

    def designs_for(self, paper: str) -> tuple[str, ...]:
        """The designs that can be printed on this paper."""

        return tuple(design for design in self.available_designs if _can_print(design, paper))

    def setting_value(self, key: str) -> object:
        setting = SETTINGS.get(key)
        return _nested_value(self.values, setting.path) if setting else None

    def set_setting_value(self, key: str, value: object) -> None:
        if setting := SETTINGS.get(key):
            _set_nested_value(self.values, setting.path, value)

    def clear_setting(self, key: str) -> None:
        if setting := SETTINGS.get(key):
            _set_nested_value(self.values, setting.path, setting.default)

    def edit_value(self, key: str) -> str:
        value = self.setting_value(key)
        if value is None:
            return ""
        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value)

    def path_value(self, key: str) -> Path | None:
        return _path_or_none(self.setting_value(key))

    @property
    def file_path(self) -> Path:
        """Where the settings are saved."""

        return self.config_path or user_config_file_path()

    def errors(self) -> tuple[TaskIssue, ...]:
        """What can't be used in here. While there is anything, nothing can be saved."""

        _, errors = assess_config_values(self.values)
        return tuple(_setting_issue(error) for error in errors)

    def not_saved_yet(self) -> Self:
        """A copy that counts as unsaved."""

        return self.model_copy(deep=True, update={"save_pending": True})

    def choice_rows(self) -> tuple[ChoiceRow | str, ...]:
        """List every setting under the name of its group, with "" between the groups."""

        wrong = self._wrong_keys()
        rows: list[ChoiceRow | str] = []
        for group, names in _ROW_GROUPS.items():
            rows += ["", group] if rows else [group]
            for key in names:
                steps = self._steps(key)
                if steps is not None or SETTINGS[key].folder:
                    rows.append(self._choice_row(key, steps, wrong=key in wrong))
        return tuple(rows)

    def changed_groups(self) -> tuple[str, ...]:
        """Name the groups in which something differs from the built-in settings."""

        return tuple(
            group for group, names in _ROW_GROUPS.items() if any(map(self._is_changed, names))
        )

    def changed_count(self) -> int:
        return sum(map(self._is_changed, SETTINGS))

    def number_words(self, key: str) -> str:
        """Which numbers can be typed for this setting."""

        lowest, highest = self._number_limits(key)
        if highest is None:
            return f"Type a whole number, {lowest} or more."
        return f"Type a whole number from {lowest} to {highest}."

    # Each of these gives changed settings that can be saved, or why there are none.

    def stepped(self, key: str, step: int) -> Self | TaskIssue:
        """Go to a value after (1) or before (-1) the one that ``key`` has."""

        changed = self.model_copy(deep=True)
        steps = changed._steps(key)
        issue = CANNOT_STEP if steps is None else steps.go(step)
        return issue or changed._if_usable()

    def with_words(self, words: Mapping[str, str]) -> Self | TaskIssue:
        """Take values that are chosen from a list, all of them together."""

        changed = self.model_copy(deep=True)
        for key, word in words.items():
            choices = SETTINGS[key].choices
            if choices is None or word not in self.options.get(choices, ()):
                return _refused(f"{shown_text(word)} is not one of the choices.", key)
            changed.set_setting_value(key, word)
        return changed._if_usable()

    def with_number(self, key: str, typed: str) -> Self | TaskIssue:
        """Take a number that the user typed."""

        lowest, highest = self._number_limits(key)
        words = typed.strip()
        # More digits than this are no size of anything, and Python refuses very long ones.
        number = int(words) if words.isascii() and words.isdecimal() and len(words) < 12 else 0
        if number < lowest or (highest is not None and number > highest):
            return _refused(self.number_words(key), key)
        changed = self.model_copy(deep=True)
        changed._set_number(key, number)
        return changed._if_usable()

    def with_folder(self, key: str, folder: Path | None) -> Self | TaskIssue:
        """Take a folder, which need not exist yet. None goes back to having none."""

        changed = self.model_copy(deep=True)
        changed.set_setting_value(key, None if folder is None else str(folder))
        return changed._if_usable()

    def with_group_back(self, group: str) -> Self | TaskIssue:
        """Put one group of rows back to the built-in settings."""

        return self._with_defaults(_ROW_GROUPS[group])

    def with_everything_back(self) -> Self | TaskIssue:
        return self._with_defaults(SETTINGS)

    def with_wrong_values_back(self) -> Self | TaskIssue:
        """Put back only what can't be used, and what makes sense only together with it."""

        changed = self.model_copy(deep=True)
        # Putting one value back can show that another one was wrong too.
        for _ in SETTINGS:
            wrong_keys = changed._wrong_keys()
            if not wrong_keys:
                return changed._if_printable()
            for wrong in wrong_keys:
                together = next((keys for keys in _SAVED_TOGETHER if wrong in keys), (wrong,))
                for key in together:
                    changed.clear_setting(key)
        return changed._if_usable()

    def _with_defaults(self, keys: Iterable[str]) -> Self | TaskIssue:
        changed = self.model_copy(deep=True)
        for key in keys:
            changed.clear_setting(key)
        return changed._if_usable()

    def _if_usable(self) -> Self | TaskIssue:
        if errors := self.errors():
            return errors[0]
        return self._if_printable()

    def _if_printable(self) -> Self | TaskIssue:
        if not _can_print(self.design, self.paper_size):
            return _refused("This design can't be printed on this paper.", "page_size")
        return self

    def _wrong_keys(self) -> tuple[str, ...]:
        return tuple(issue.section or "" for issue in self.errors())

    def _choice_row(self, key: str, steps: ChoiceSteps | None, *, wrong: bool) -> ChoiceRow:
        setting = SETTINGS[key]
        return ChoiceRow(
            key=key,
            label=setting.label or setting.title,
            value=shown_text(str(self.setting_value(key))) if wrong else self._row_words(key),
            hint="this can't be used" if wrong else self._row_hint(key) or setting.hint,
            changed=wrong or self._is_changed(key),
            can_go_down=steps is not None and steps.can_go(-1),
            can_go_up=steps is not None and steps.can_go(1),
            kind="step" if steps is not None else "pick",
        )

    def _row_words(self, key: str) -> str:
        value = self.setting_value(key)
        setting = SETTINGS[key]
        if setting.folder:
            folder = self.path_value(key)
            return setting.folder[1] if folder is None else shown_text(display_path(folder))
        if isinstance(setting.default, bool):
            return setting.switch_words[self._is_on(key)]
        if key == "ui_theme":
            return _THEME_WORDS.get(self.theme, shown_text(self.theme))
        if key == "render_style":
            return self.design.title()
        if key == "page_size":
            return paper_size_display_name(self.paper_size)
        if choices := SETTINGS[key].choices:
            return _CHOICE_WORDS[choices][str(value or "embedded")]
        if key == "debug_max_bytes" and not value:
            return "no limit"
        number = self._number(key)
        if key in _CHUNKS and number % 1024 == 0:
            return f"{number // 1024} KB"
        return str(number) if key in (*_SHEETS, *_KEY_SHEETS) else f"{number} bytes"

    def _row_hint(self, key: str) -> str | None:
        if key == "qr_error" and self.setting_value(key) in ("Q", "H"):
            return "Recovery kits can't be printed with this setting"
        if key == "qr_chunk_size" and self._number(key) > DEFAULT_CHUNK_SIZE:
            return "Harder to scan. Test a printed page"
        like_terminal = self.theme == palettes.TERMINAL
        if key == "ui_theme" and like_terminal and not self._in_terminal:
            return "Only in a terminal. Here it is the usual look"
        if key == "ui_theme" and like_terminal and not self._terminal_theme:
            return "Not on Windows. Here it is the usual look"
        if key == "ui_see_through" and like_terminal and self._terminal_theme:
            return "This theme always shows the terminal"
        if key == "ui_see_through" and self._is_on(key):
            return "For a terminal as dark or light as the theme"
        return None

    def _is_changed(self, key: str) -> bool:
        if key in _SHEETS:
            return self._number(key) != _usual_sheets(key)
        if key in _KEY_SHEETS:
            return self._own_key_sheets and self._number(key) != self._number(_sheets_like(key))
        if key == "backup_signing_key_mode":
            return self.setting_value(key) not in (None, "", "embedded")
        return self.setting_value(key) != SETTINGS[key].default

    @property
    def _in_terminal(self) -> bool:
        """Whether a terminal could show behind the app."""

        return _SEE_THROUGH in self.options.get("grounds", ())

    @property
    def _terminal_theme(self) -> bool:
        return palettes.TERMINAL in self.options.get("themes", ())

    @property
    def _own_key_sheets(self) -> bool:
        return self.setting_value("backup_signing_key_mode") == "sharded"

    def _number(self, key: str) -> int:
        """The number that counts: the saved one, or what holds when none is saved."""

        value = self.setting_value(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
        if key in _SHEETS:
            return _usual_sheets(key)
        if key in _KEY_SHEETS:
            return self._number(_sheets_like(key))
        default = SETTINGS[key].default
        return default if isinstance(default, int) else 1

    def _number_limits(self, key: str) -> tuple[int, int | None]:
        if key in (*_SHEETS, *_KEY_SHEETS):
            needed, count = _SHEETS if key in _SHEETS else _KEY_SHEETS
            return 1, self._number(count) if key == needed else MAX_SHARES
        if key in _CHUNKS:
            smallest, typical, largest = map(self._number, _CHUNKS)
            return {
                "extension_chunk_min": (MIN_EXTENSION_CHUNK_SIZE, typical),
                "extension_chunk_target": (smallest, largest),
                "extension_chunk_max": (typical, None),
            }[key]
        return 1, None

    def _set_number(self, key: str, number: int) -> None:
        """Store a number. Those of the sheets are only ever saved all together."""

        if key not in (*_SHEETS, *_KEY_SHEETS):
            self.set_setting_value(key, number)
            return
        needed, count = _SHEETS if key in _SHEETS else _KEY_SHEETS
        numbers = {needed: self._number(needed), count: self._number(count), key: number}
        self.set_setting_value(count, numbers[count])
        self.set_setting_value(needed, min(numbers[needed], numbers[count]))

    def _set_signing_key(self, mode: str) -> None:
        own_sheets = mode == "sharded"
        if own_sheets:
            # They can only be made beside recovery sheets, so the numbers of those are saved too.
            self._set_number(_SHEETS[0], self._number(_SHEETS[0]))
        sheets = [self._number(key) if own_sheets else None for key in _SHEETS]
        self.set_setting_value("backup_signing_key_mode", mode if own_sheets else None)
        for key, number in zip(_KEY_SHEETS, sheets, strict=True):
            self.set_setting_value(key, number)

    def _is_on(self, key: str) -> bool:
        return (self.setting_value(key) is True) != SETTINGS[key].inverted

    def _switch(self, key: str, on: int) -> None:
        self.set_setting_value(key, bool(on) != SETTINGS[key].inverted)

    def _steps(self, key: str) -> ChoiceSteps | None:
        """Folders and hidden settings have no steps."""

        if (setting := SETTINGS.get(key)) is None:
            return None
        if setting.choices:
            return self._word_steps(key, setting.choices)
        if isinstance(setting.default, bool) and (key != "ui_see_through" or self._in_terminal):
            return ChoiceSteps((0, 1), int(self._is_on(key)), partial(self._switch, key))
        if setting.numbers and (key not in _KEY_SHEETS or self._own_key_sheets):
            return self._number_steps(key)
        return None

    def _word_steps(self, key: str, choices: str) -> ChoiceSteps:
        words = [word for word in self.options.get(choices, ()) if self._fits(key, word)]
        saved = self.theme if key == "ui_theme" else self.setting_value(key)
        current = saved or SETTINGS[key].default or "embedded"

        def store(place: int) -> None:
            if key == "backup_signing_key_mode":
                self._set_signing_key(words[place])
            else:
                self.set_setting_value(key, words[place])

        place = words.index(str(current)) if current in words else 0
        return ChoiceSteps(range(len(words)), place, store)

    def _fits(self, key: str, word: str) -> bool:
        """Leave out a design that the paper can't have, and the other way round."""

        if key == "render_style":
            return _can_print(word, self._word("page_size"))
        return key != "page_size" or _can_print(self._word("render_style"), word)

    def _word(self, key: str) -> str:
        return str(self.setting_value(key) or SETTINGS[key].default)

    def _number_steps(self, key: str) -> ChoiceSteps:
        lowest, highest = self._number_limits(key)
        values = [
            number
            for number in SETTINGS[key].numbers
            if number >= lowest and (highest is None or number <= highest)
        ]
        no_limit = key == "debug_max_bytes" and self.setting_value(key) is None
        current = SETTINGS[key].numbers[-1] + 1 if no_limit else self._number(key)
        return ChoiceSteps(values, current, partial(self._set_number, key))


@dataclass(frozen=True, slots=True)
class SettingsFile:
    """The settings as the file has them.

    ``problem`` says what is wrong with the file. ``settings`` then hold what could be read of it,
    also the values that can't be used.
    """

    settings: SettingsTaskState
    problem: TaskIssue | None = None


def read_settings_file(
    config_path: Path | None = None, *, in_terminal: bool = True, terminal_theme: bool = True
) -> SettingsFile:
    """Read the settings to change them, also from a file that no task can use.

    The user's own themes are only looked for here, because no task needs them. Without
    ``in_terminal`` the settings don't offer what only a terminal can show. ``terminal_theme`` is
    False where a terminal can't be asked for its colours.
    """

    file = _read_settings(config_path)
    file.settings.options |= _look_options(
        themes_folder(config_path),
        in_terminal=in_terminal,
        terminal_theme=in_terminal and terminal_theme,
    )
    return file


def _look_options(
    folder: Path | None = None, *, in_terminal: bool = True, terminal_theme: bool = True
) -> dict[str, tuple[str, ...]]:
    return {
        "themes": palettes.names(folder, terminal_theme=terminal_theme),
        "grounds": (_SOLID, _SEE_THROUGH) if in_terminal else (_SOLID,),
    }


def _read_settings(config_path: Path | None) -> SettingsFile:
    unreadable = "The settings file can't be read, so these are the built-in settings."
    try:
        snapshot = get_config_snapshot(config_path)
    except (OSError, RuntimeError, ValueError) as error:
        return _built_in_settings(config_path, f"{unreadable} {_reason(error)}")
    if snapshot.status == "invalid_toml":
        next_time = "The next change writes a new file and keeps the old one beside it."
        return _built_in_settings(config_path, f"{unreadable} {next_time}")
    settings = SettingsTaskState.from_snapshot(snapshot, config_path=config_path)
    if snapshot.status == "valid":
        return SettingsFile(settings)
    errors = settings.errors()
    if errors:
        words = " ".join(issue.message for issue in errors)
        problem = f"The settings file has a mistake, so nothing can be saved. {words}"
    else:
        words = "; ".join(str(error.get("message", "")) for error in snapshot.errors)
        problem = f"The settings file has a mistake that can only be mended in the file: {words}"
    return SettingsFile(settings, _refused(problem, errors[0].section if errors else "config"))


@dataclass(frozen=True, slots=True)
class SavedSettings:
    """How saving went. After a ``problem`` the ``settings`` still wait to be saved."""

    settings: SettingsTaskState
    notes: tuple[str, ...] = ()
    problem: TaskIssue | None = None


def save_settings(settings: SettingsTaskState) -> SavedSettings:
    """Write settings to their file. The answer has a copy of them."""

    try:
        if errors := settings.errors():
            raise ValueError(errors[0].message)
        patch: dict[str, object] = {"values": copy.deepcopy(settings.values)}
        if settings.setup_answers is not None:
            patch["onboarding"] = {
                "mark_complete": True,
                "configured_fields": sorted(settings.setup_answers),
            }
        snapshot = apply_config_patch(settings.config_path, patch)
    except (OSError, RuntimeError, ValueError) as error:
        problem = _refused(f"The settings could not be saved: {_reason(error)}.", "config")
        return SavedSettings(settings.not_saved_yet(), problem=problem)
    saved = {"save_pending": False, "setup_answers": None}
    return SavedSettings(
        settings.model_copy(deep=True, update=saved), notes=_kept_invalid_file_notes(snapshot)
    )


def _built_in_settings(config_path: Path | None, problem: str) -> SettingsFile:
    built_in = get_config_snapshot(DEFAULT_CONFIG_PATH)
    settings = SettingsTaskState.from_snapshot(built_in, config_path=config_path)
    return SettingsFile(settings, _refused(problem, "config"))


def _reason(error: Exception) -> str:
    return (error.strerror if isinstance(error, OSError) else None) or str(error)


def _refused(words: str, key: str | None) -> TaskIssue:
    return TaskIssue(code="SETTINGS_CHANGE_REFUSED", message=words, section=key)


def _can_print(design: str, paper_size: str) -> bool:
    try:
        for documents in (BACKUP_RENDER_DOC_TYPES, KIT_RENDER_DOC_TYPES):
            require_workflow_page_size(design, paper_size, candidate_doc_types=documents)
    except ValueError:
        return False
    return True


def _usual_sheets(key: str) -> int:
    usual = RECOMMENDED_RECOVERY
    return usual.required if key == _SHEETS[0] else usual.total


def _sheets_like(key: str) -> str:
    """The number of the recovery sheets that is like this one of the signing key's sheets."""

    return _SHEETS[_KEY_SHEETS.index(key)]


def _kept_invalid_file_notes(snapshot: ConfigSnapshot) -> tuple[str, ...]:
    if snapshot.kept_invalid_path is None:
        return ()
    return (
        "The previous settings file could not be read, so settings were saved over the defaults. "
        f"Your old file was kept as {snapshot.kept_invalid_path}.",
    )


def _snapshot_options(options: dict[str, object]) -> dict[str, tuple[str, ...]]:
    result: dict[str, tuple[str, ...]] = {}
    for key, value in options.items():
        if isinstance(value, list):
            result[key] = tuple(str(item) for item in value)
    return result


def _nested_value(values: dict[str, object], path: tuple[str, ...]) -> object:
    current: object = values
    for key in path:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _set_nested_value(values: dict[str, object], path: tuple[str, ...], value: object) -> None:
    current = values
    for key in path[:-1]:
        next_value = current.get(key)
        if not isinstance(next_value, dict):
            next_value = {}
            current[key] = next_value
        current = next_value
    current[path[-1]] = value


def _path_or_none(value: object) -> Path | None:
    if isinstance(value, str) and value:
        return Path(value)
    return None


def _setting_issue(issue: ConfigIssue) -> TaskIssue:
    path = tuple(issue.field.split("."))
    key = next(
        (key for key, setting in SETTINGS.items() if setting.path[: len(path)] == path), None
    )
    codes = {
        "choice": "SETTINGS_UNSUPPORTED_VALUE",
        "integer": "SETTINGS_POSITIVE_INTEGER_REQUIRED",
        "positive": "SETTINGS_POSITIVE_INTEGER_REQUIRED",
        "paired_count": "SETTINGS_PAIRED_COUNT_REQUIRED",
        "count_below_threshold": "SETTINGS_COUNT_BELOW_THRESHOLD",
        "chunking": "SETTINGS_EXTENSION_CHUNKING_INVALID",
    }
    title = SETTINGS[key].title if key else "Settings"
    return TaskIssue(
        code=codes.get(issue.reason, "SETTINGS_INVALID_VALUE"),
        message=f"{title} {issue.message}.",
        section=key or "config",
    )
