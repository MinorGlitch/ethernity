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
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field

from ethernity.config import ConfigSnapshot, apply_config_patch, get_config_snapshot
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.config.types import DEFAULT_EXTENSION_CHUNKING_PROFILE
from ethernity.config.validation import ConfigIssue, assess_config_values
from ethernity.core.app_paths import DEFAULT_CONFIG_FILENAME, user_config_file_path
from ethernity.crypto.sharding import MAX_SHARES
from ethernity.encoding.chunking import DEFAULT_CHUNK_SIZE
from ethernity.formats.extension_constants import MIN_EXTENSION_CHUNK_SIZE
from ethernity.page_sizes import (
    DEFAULT_PAPER_SIZE_NAME,
    PaperSizeName,
    paper_size_display_name,
    resolve_paper_size,
)
from ethernity.tasks.backup_facts import RECOMMENDED_RECOVERY
from ethernity.tasks.choices import CANNOT_STEP, ChoiceRow, ChoiceSteps
from ethernity.tasks.file_summary import display_path
from ethernity.tasks.models import (
    PreviewItem,
    TaskExecutionPlan,
    TaskExecutionResult,
    TaskIssue,
    TaskPreview,
    TaskSection,
    TaskValidation,
)
from ethernity.tasks.page_layout import (
    BACKUP_RENDER_DOC_TYPES,
    KIT_RENDER_DOC_TYPES,
    require_workflow_page_size,
)
from ethernity.tasks.shown_text import shown_text

SettingKind = Literal["enum", "int", "optional_int", "path", "save_path", "bool"]


@dataclass(frozen=True)
class SettingDescriptor:
    key: str
    path: tuple[str, ...]
    group: str
    title: str
    kind: SettingKind
    action_label: str
    prompt: str
    default: object
    option_key: str | None = None
    placeholder: str = ""
    empty_label: str = "Automatic"


SETTING_DESCRIPTORS: tuple[SettingDescriptor, ...] = (
    SettingDescriptor(
        "render_style",
        ("render", "style"),
        "Printing",
        "Print design",
        "enum",
        "Change",
        "Visual style for new backup and recovery PDFs.",
        "sentinel",
        "render_styles",
        "sentinel",
    ),
    SettingDescriptor(
        "page_size",
        ("page", "size"),
        "Printing",
        "Paper size",
        "enum",
        "Change",
        "Page size for new backup and recovery PDFs.",
        DEFAULT_PAPER_SIZE_NAME,
        "page_sizes",
        DEFAULT_PAPER_SIZE_NAME,
    ),
    SettingDescriptor(
        "qr_error",
        ("qr", "error"),
        "Advanced",
        "QR correction",
        "enum",
        "Change",
        "Higher correction tolerates more damage but may add QR codes.",
        "M",
        "qr_error_correction",
        "M",
    ),
    SettingDescriptor(
        "qr_chunk_size",
        ("qr", "chunk_size"),
        "Advanced",
        "QR density",
        "int",
        "Change",
        "More bytes can reduce page count but make QR codes harder to scan.",
        DEFAULT_CHUNK_SIZE,
        placeholder=str(DEFAULT_CHUNK_SIZE),
    ),
    SettingDescriptor(
        "extension_chunk_target",
        ("extension", "chunking", "target_size"),
        "Advanced",
        "Update chunk target",
        "int",
        "Change",
        "Typical chunk size for the first update in a new backup chain, in bytes.",
        DEFAULT_EXTENSION_CHUNKING_PROFILE.target_size,
        placeholder="16384",
    ),
    SettingDescriptor(
        "extension_chunk_min",
        ("extension", "chunking", "min_size"),
        "Advanced",
        "Update chunk minimum",
        "int",
        "Change",
        "Smallest chunk for the first update in a new backup chain, in bytes.",
        DEFAULT_EXTENSION_CHUNKING_PROFILE.min_size,
        placeholder="4096",
    ),
    SettingDescriptor(
        "extension_chunk_max",
        ("extension", "chunking", "max_size"),
        "Advanced",
        "Update chunk maximum",
        "int",
        "Change",
        "Largest chunk for the first update in a new backup chain, in bytes.",
        DEFAULT_EXTENSION_CHUNKING_PROFILE.max_size,
        placeholder="65536",
    ),
    SettingDescriptor(
        "backup_base_dir",
        ("defaults", "backup", "base_dir"),
        "Backup defaults",
        "Input base folder",
        "path",
        "Choose folder...",
        "Automatic uses the common parent of the selected files.",
        None,
        empty_label="Automatic",
    ),
    SettingDescriptor(
        "backup_output_dir",
        ("defaults", "backup", "output_dir"),
        "Backup defaults",
        "Backup parent folder",
        "save_path",
        "Choose folder...",
        "Each backup gets a new backup-<id> folder inside this destination.",
        None,
        placeholder="parent-folder",
        empty_label="Current folder",
    ),
    SettingDescriptor(
        "backup_shard_threshold",
        ("defaults", "backup", "shard_threshold"),
        "Recovery defaults",
        "Backup: sheets required",
        "optional_int",
        "Change",
        "Sheets needed to restore a new backup.",
        None,
        placeholder="2",
    ),
    SettingDescriptor(
        "backup_shard_count",
        ("defaults", "backup", "shard_count"),
        "Recovery defaults",
        "Backup: sheets created",
        "optional_int",
        "Change",
        "Recovery sheets created for a new backup.",
        None,
        placeholder="3",
    ),
    SettingDescriptor(
        "backup_signing_key_mode",
        ("defaults", "backup", "signing_key_mode"),
        "Security defaults",
        "Backup signing key",
        "enum",
        "Change",
        "Encrypt the key in the backup, or protect it with separate recovery sheets.",
        None,
        "signing_key_modes",
        "embedded",
        empty_label="Default: embedded in backup",
    ),
    SettingDescriptor(
        "backup_signing_key_shard_threshold",
        ("defaults", "backup", "signing_key_shard_threshold"),
        "Security defaults",
        "Backup key sheets required",
        "optional_int",
        "Change",
        "Sheets needed to recover the backup signing key.",
        None,
        placeholder="2",
    ),
    SettingDescriptor(
        "backup_signing_key_shard_count",
        ("defaults", "backup", "signing_key_shard_count"),
        "Security defaults",
        "Backup key sheets created",
        "optional_int",
        "Change",
        "Sheets created for the backup signing key.",
        None,
        placeholder="3",
    ),
    SettingDescriptor(
        "backup_payload_codec",
        ("defaults", "backup", "payload_codec"),
        "Advanced",
        "Backup compression",
        "enum",
        "Change",
        "Automatic uses compression only when it makes the backup smaller.",
        "auto",
        "payload_codecs",
        "auto",
    ),
    SettingDescriptor(
        "backup_qr_payload_codec",
        ("defaults", "backup", "qr_payload_codec"),
        "Advanced",
        "Backup QR encoding",
        "enum",
        "Change",
        "Raw works with most scanners. Use Base64 only when required.",
        "raw",
        "qr_payload_codecs",
        "raw",
    ),
    SettingDescriptor(
        "recover_output",
        ("defaults", "recover", "output"),
        "Recovery defaults",
        "Restore output folder",
        "save_path",
        "Choose folder...",
        "When no folder is saved, each restore asks.",
        None,
        placeholder="recovered",
        empty_label="Ask every time",
    ),
    SettingDescriptor(
        "add_files_base_dir",
        ("defaults", "add_files", "base_dir"),
        "Backup defaults",
        "Update base folder",
        "path",
        "Choose folder...",
        "Automatic uses the common parent of the files being added.",
        None,
        empty_label="Automatic",
    ),
    SettingDescriptor(
        "add_files_qr_payload_codec",
        ("defaults", "add_files", "qr_payload_codec"),
        "Advanced",
        "Update QR encoding",
        "enum",
        "Change",
        "Raw works with most scanners. Use Base64 only when required.",
        "raw",
        "qr_payload_codecs",
        "raw",
    ),
    SettingDescriptor(
        "ui_quiet",
        ("ui", "quiet"),
        "Advanced",
        "Quiet output",
        "bool",
        "Toggle",
        "Suppress routine output from scriptable commands.",
        False,
    ),
    SettingDescriptor(
        "ui_no_color",
        ("ui", "no_color"),
        "Advanced",
        "Disable color",
        "bool",
        "Toggle",
        "Turn off color in scriptable command output.",
        False,
    ),
    SettingDescriptor(
        "ui_no_animations",
        ("ui", "no_animations"),
        "Advanced",
        "Disable animations",
        "bool",
        "Toggle",
        "Turn off terminal animations.",
        False,
    ),
    SettingDescriptor(
        "ui_show_internals",
        ("ui", "show_internals"),
        "Advanced",
        "Show backup diagnostics",
        "bool",
        "Toggle",
        "Show a Diagnostics action while creating a backup.",
        False,
    ),
    SettingDescriptor(
        "debug_max_bytes",
        ("debug", "max_bytes"),
        "Advanced",
        "Payload preview limit",
        "optional_int",
        "Change",
        "Maximum bytes shown in internal payload previews.",
        1024,
        placeholder="1024",
    ),
)

RISKY_CUSTOM_SETTING_MESSAGES: dict[str, str] = {
    "qr_chunk_size": (
        "A custom QR size changes page count and scan reliability. Test a printed code first."
    ),
    "extension_chunk_target": (
        "Chunk sizes apply to new update series. Existing series keep their original sizes."
    ),
}

# The rows of the settings in the app, by group: the key of each setting and its name there.
_ROW_GROUPS: dict[str, dict[str, str]] = {
    "Paper": {
        "render_style": "Design",
        "page_size": "Paper size",
        "qr_chunk_size": "QR code density",
        "qr_error": "QR correction",
    },
    "New backups": {
        "backup_shard_count": "Sheets",
        "backup_shard_threshold": "Sheets needed",
        "backup_signing_key_mode": "Signing key",
        "backup_signing_key_shard_count": "Signing key sheets",
        "backup_signing_key_shard_threshold": "Key sheets needed",
        "backup_output_dir": "Save in",
    },
    "This app": {
        "recover_output": "Restore to",
        "ui_no_animations": "Animations",
    },
    "Rarely changed": {
        "backup_base_dir": "Keep paths from",
        "add_files_base_dir": "Update paths from",
        "backup_payload_codec": "Compression",
        "backup_qr_payload_codec": "Backup QR codes",
        "add_files_qr_payload_codec": "Update QR codes",
        "extension_chunk_min": "Smallest chunk",
        "extension_chunk_target": "Typical chunk",
        "extension_chunk_max": "Largest chunk",
        "ui_show_internals": "Diagnostics",
        "debug_max_bytes": "Preview limit",
    },
    "In scripts, ethernity run": {
        "ui_quiet": "Quiet",
        "ui_no_color": "Colour",
    },
}
_ROW_HINTS = {
    "qr_chunk_size": "Bigger: fewer pages, finer codes",
    "qr_error": "Higher: survives more, takes more codes",
    "backup_shard_threshold": "This many together open the backup",
    "backup_signing_key_mode": "Adding files and new sheets need it",
    "backup_output_dir": "Each backup gets its own folder in it",
    "backup_base_dir": "How names look after a restore",
    "add_files_base_dir": "The same for the files of an update",
    "backup_payload_codec": "Automatic: only when it saves space",
    "backup_qr_payload_codec": "Base64 only for a scanner that needs it",
    "add_files_qr_payload_codec": "Base64 only for a scanner that needs it",
    "extension_chunk_min": "For the first update of a backup",
    "extension_chunk_target": "For the first update of a backup",
    "extension_chunk_max": "For the first update of a backup",
    "ui_show_internals": "On: ctrl+p shows what a new backup holds",
    "debug_max_bytes": "How much a command shows of what it packs",
}
_NO_FOLDER = {
    "backup_output_dir": "the current folder",
    "recover_output": "ask every time",
    "backup_base_dir": "automatic",
    "add_files_base_dir": "automatic",
}
_CHOICE_WORDS = {
    "qr_error": {"L": "low", "M": "medium", "Q": "high", "H": "highest"},
    "backup_signing_key_mode": {"embedded": "in the backup", "sharded": "own sheets"},
    "backup_payload_codec": {"auto": "automatic", "raw": "none", "gzip": "always"},
    "backup_qr_payload_codec": {"raw": "raw", "base64": "Base64"},
    "add_files_qr_payload_codec": {"raw": "raw", "base64": "Base64"},
}
_CHOSEN_FROM = {
    "render_style": "render_styles",
    "page_size": "page_sizes",
    "qr_error": "qr_error_correction",
    "backup_signing_key_mode": "signing_key_modes",
    "backup_payload_codec": "payload_codecs",
    "backup_qr_payload_codec": "qr_payload_codecs",
    "add_files_qr_payload_codec": "qr_payload_codecs",
}
# Whether the file says the opposite of the row.
_SWITCHES = {
    "ui_no_animations": True,
    "ui_no_color": True,
    "ui_quiet": False,
    "ui_show_internals": False,
}
_DEFAULTS = {descriptor.key: descriptor.default for descriptor in SETTING_DESCRIPTORS}
_SHEETS = ("backup_shard_threshold", "backup_shard_count")
_KEY_SHEETS = ("backup_signing_key_shard_threshold", "backup_signing_key_shard_count")
_CHUNKS = ("extension_chunk_min", "extension_chunk_target", "extension_chunk_max")
# Values that only make sense together go back to their defaults together.
_SAVED_TOGETHER = (_SHEETS, ("backup_signing_key_mode", *_KEY_SHEETS), _CHUNKS)

# What a step goes to. A number can also be typed.
_NUMBER_STEPS: dict[str, Sequence[int]] = {
    "qr_chunk_size": range(128, 1537, 128),
    "debug_max_bytes": [2**power for power in range(8, 17)],
    **dict.fromkeys(_CHUNKS, [2**power for power in range(12, 21)]),
    **dict.fromkeys((*_SHEETS, *_KEY_SHEETS), range(1, MAX_SHARES + 1)),
}
TYPED_SETTINGS = frozenset(_NUMBER_STEPS)
PICKED_SETTINGS = frozenset(_NO_FOLDER)


class SettingsTaskState(BaseModel):
    """User-facing settings state backed by the config editing service."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    config_path: Path | None = None
    values: dict[str, object] = Field(default_factory=dict)
    options: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    save_status: str = "Saved"
    save_pending: bool = False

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
            options=_snapshot_options(snapshot.options),
        )

    @property
    def design(self) -> str:
        return str(self.setting_value("render_style") or "sentinel")

    @property
    def paper_size(self) -> PaperSizeName:
        return resolve_paper_size(
            str(self.setting_value("page_size") or DEFAULT_PAPER_SIZE_NAME)
        ).name

    @property
    def backup_output_dir(self) -> Path | None:
        return _path_or_none(self.setting_value("backup_output_dir"))

    @backup_output_dir.setter
    def backup_output_dir(self, value: Path | None) -> None:
        self.set_setting_value("backup_output_dir", str(value) if value is not None else None)

    @property
    def available_designs(self) -> tuple[str, ...]:
        return self.options.get("render_styles", ())

    def descriptors(self) -> tuple[SettingDescriptor, ...]:
        return SETTING_DESCRIPTORS

    def descriptor(self, key: str) -> SettingDescriptor | None:
        return next(
            (descriptor for descriptor in SETTING_DESCRIPTORS if descriptor.key == key), None
        )

    def setting_value(self, key: str) -> object:
        descriptor = self.descriptor(key)
        if descriptor is None:
            return None
        return _nested_value(self.values, descriptor.path)

    def set_setting_value(self, key: str, value: object) -> None:
        descriptor = self.descriptor(key)
        if descriptor is None:
            return
        _set_nested_value(self.values, descriptor.path, value)

    def clear_setting(self, key: str) -> None:
        descriptor = self.descriptor(key)
        if descriptor is not None:
            self.set_setting_value(key, descriptor.default)

    def setting_is_default(self, key: str) -> bool:
        descriptor = self.descriptor(key)
        if descriptor is None:
            return True
        return self.setting_value(key) == descriptor.default

    def setting_is_risky_custom(self, key: str) -> bool:
        if key == "extension_chunk_target":
            return any(
                not self.setting_is_default(chunk_key)
                for chunk_key in (
                    "extension_chunk_target",
                    "extension_chunk_min",
                    "extension_chunk_max",
                )
            )
        return key in RISKY_CUSTOM_SETTING_MESSAGES and not self.setting_is_default(key)

    def reset_group(self, group: str) -> bool:
        matched = False
        for descriptor in SETTING_DESCRIPTORS:
            if descriptor.group != group:
                continue
            self.clear_setting(descriptor.key)
            matched = True
        return matched

    def reset_all(self) -> None:
        for descriptor in SETTING_DESCRIPTORS:
            self.clear_setting(descriptor.key)

    def display_value(self, key: str) -> str:
        descriptor = self.descriptor(key)
        value = self.setting_value(key)
        if descriptor is None:
            return ""
        if value is None or value == "":
            return descriptor.empty_label
        if descriptor.kind == "bool" and isinstance(value, bool):
            return "On" if value is True else "Off"
        if str(value) == "auto":
            return "Automatic"
        return str(value)

    def edit_value(self, key: str) -> str:
        value = self.setting_value(key)
        if value is None:
            return ""
        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value)

    def path_value(self, key: str) -> Path | None:
        return _path_or_none(self.setting_value(key))

    def sections(self) -> tuple[TaskSection, ...]:
        sections = [
            TaskSection(
                key=descriptor.key,
                title=descriptor.title,
                status="warning" if self.setting_is_risky_custom(descriptor.key) else "ready",
                summary=self.display_value(descriptor.key),
                action_label=descriptor.action_label,
                detail=descriptor.group,
            )
            for descriptor in SETTING_DESCRIPTORS
        ]
        sections.append(
            TaskSection(
                key="config",
                title="Settings file",
                status="ready",
                summary=self._config_summary(),
                detail="Storage",
            )
        )
        return tuple(sections)

    def validate_task(self) -> TaskValidation:
        issues = list(self._local_issues())
        return TaskValidation(sections=self.sections(), issues=tuple(issues))

    def preview(self) -> TaskPreview:
        return TaskPreview(
            title=self.save_status,
            items=(PreviewItem(label="Settings file", detail=self._config_summary()),),
        )

    def execution_plan(self) -> TaskExecutionPlan:
        return TaskExecutionPlan(
            summary=f"Save settings to {self._config_summary()}",
            output_paths=(Path(self._config_summary()),),
            writes_files=True,
        )

    def execute(self) -> TaskExecutionResult:
        validation = self.validate_task()
        validation.require_ready("Settings are not ready.")

        snapshot = apply_config_patch(self.config_path, self._config_patch())
        return TaskExecutionResult(
            status="succeeded",
            message="Settings saved.",
            output_paths=(Path(snapshot.path),),
            next_steps=_kept_invalid_file_notes(snapshot),
        )

    def recoverable_errors(self) -> tuple[TaskIssue, ...]:
        return self.validate_task().issues

    # The rows of the app. ``ethernity run`` asks for none of this.

    @property
    def file_path(self) -> Path:
        """Where the settings are saved."""

        return Path(self._config_summary())

    def errors(self) -> tuple[TaskIssue, ...]:
        """What can't be used in here. While there is anything, nothing can be saved."""

        return tuple(issue for issue in self.validate_task().issues if issue.severity == "error")

    def not_saved_yet(self) -> Self:
        """A copy that counts as unsaved."""

        changes = {"save_pending": True, "save_status": "Not saved"}
        return self.model_copy(deep=True, update=changes)

    def choice_rows(self) -> tuple[ChoiceRow | str, ...]:
        """List every setting under the name of its group, with "" between the groups."""

        steps, wrong = self._choice_steps(), self._wrong_keys()
        rows: list[ChoiceRow | str] = []
        for group, names in _ROW_GROUPS.items():
            rows += ["", group] if rows else [group]
            rows += [
                self._choice_row(key, name, steps.get(key), wrong=key in wrong)
                for key, name in names.items()
                if key not in _KEY_SHEETS or key in steps
            ]
        return tuple(rows)

    def changed_groups(self) -> tuple[str, ...]:
        """Name the groups in which something differs from the built-in settings."""

        return tuple(
            group for group, names in _ROW_GROUPS.items() if any(map(self._is_changed, names))
        )

    def changed_count(self) -> int:
        return sum(self._is_changed(key) for names in _ROW_GROUPS.values() for key in names)

    def folder_words(self, key: str) -> str:
        """What a folder setting is called while no folder is saved."""

        return _NO_FOLDER[key]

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
        steps = changed._choice_steps().get(key)
        issue = CANNOT_STEP if steps is None else steps.go(step)
        return issue or changed._if_usable()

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
        return self._with_defaults(descriptor.key for descriptor in SETTING_DESCRIPTORS)

    def with_wrong_values_back(self) -> Self | TaskIssue:
        """Put back only what can't be used, and what makes sense only together with it."""

        changed = self.model_copy(deep=True)
        # Putting one value back can show that another one was wrong too.
        for _ in SETTING_DESCRIPTORS:
            for wrong in changed._wrong_keys():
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
        if not _can_print(self.design, self.paper_size):
            return _refused("This design can't be printed on this paper.", "page_size")
        return self

    def _wrong_keys(self) -> tuple[str, ...]:
        return tuple(issue.section or "" for issue in self.errors())

    def _choice_row(
        self, key: str, name: str, steps: ChoiceSteps | None, *, wrong: bool
    ) -> ChoiceRow:
        return ChoiceRow(
            key=key,
            label=name,
            value=shown_text(str(self.setting_value(key))) if wrong else self._row_words(key),
            hint="this can't be used" if wrong else self._row_hint(key),
            changed=wrong or self._is_changed(key),
            can_go_down=steps is not None and steps.can_go(-1),
            can_go_up=steps is not None and steps.can_go(1),
            kind="step" if steps is not None else "pick",
        )

    def _row_words(self, key: str) -> str:
        value = self.setting_value(key)
        if key in _NO_FOLDER:
            folder = self.path_value(key)
            return _NO_FOLDER[key] if folder is None else shown_text(display_path(folder))
        if key in _SWITCHES:
            return "on" if self._is_on(key) else "off"
        if key == "render_style":
            return self.design.title()
        if key == "page_size":
            return paper_size_display_name(self.paper_size)
        if key in _CHOICE_WORDS:
            return _CHOICE_WORDS[key][str(value or "embedded")]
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
        return _ROW_HINTS.get(key)

    def _is_changed(self, key: str) -> bool:
        if key in _SHEETS:
            return self._number(key) != _usual_sheets(key)
        if key in _KEY_SHEETS:
            return self._own_key_sheets and self._number(key) != self._number(_sheets_like(key))
        if key == "backup_signing_key_mode":
            return self.setting_value(key) not in (None, "", "embedded")
        return not self.setting_is_default(key)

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
        default = _DEFAULTS[key]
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
        return (self.setting_value(key) is True) != _SWITCHES[key]

    def _switch(self, key: str, on: int) -> None:
        self.set_setting_value(key, bool(on) != _SWITCHES[key])

    def _choice_steps(self) -> dict[str, ChoiceSteps]:
        """How each row goes up and down. The folders are not in here."""

        return {
            **{key: self._word_steps(key) for key in _CHOSEN_FROM},
            **{
                key: ChoiceSteps((0, 1), int(self._is_on(key)), partial(self._switch, key))
                for key in _SWITCHES
            },
            **{
                key: self._number_steps(key)
                for key in _NUMBER_STEPS
                if key not in _KEY_SHEETS or self._own_key_sheets
            },
        }

    def _word_steps(self, key: str) -> ChoiceSteps:
        words = [word for word in self.options.get(_CHOSEN_FROM[key], ()) if self._fits(key, word)]
        current = self.setting_value(key) or _DEFAULTS[key] or "embedded"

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
        return str(self.setting_value(key) or _DEFAULTS[key])

    def _number_steps(self, key: str) -> ChoiceSteps:
        lowest, highest = self._number_limits(key)
        values = [
            number
            for number in _NUMBER_STEPS[key]
            if number >= lowest and (highest is None or number <= highest)
        ]
        no_limit = key == "debug_max_bytes" and self.setting_value(key) is None
        current = _NUMBER_STEPS[key][-1] + 1 if no_limit else self._number(key)
        return ChoiceSteps(values, current, partial(self._set_number, key))

    def _config_patch(self) -> dict[str, object]:
        return {"values": copy.deepcopy(self.values)}

    def _config_summary(self) -> str:
        if self.config_path is not None:
            return str(self.config_path)
        return str(user_config_file_path(DEFAULT_CONFIG_FILENAME))

    def _local_issues(self) -> tuple[TaskIssue, ...]:
        _, config_issues = assess_config_values(self.values)
        issues = [_setting_issue(issue) for issue in config_issues]
        error_sections = {issue.section for issue in issues if issue.severity == "error"}
        for key, message in RISKY_CUSTOM_SETTING_MESSAGES.items():
            if key in error_sections or not self.setting_is_risky_custom(key):
                continue
            issues.append(
                TaskIssue(
                    code="SETTINGS_RISKY_CUSTOM_VALUE",
                    message=message,
                    severity="warning",
                    section=key,
                )
            )
        return tuple(issues)


@dataclass(frozen=True, slots=True)
class SettingsFile:
    """The settings as the file has them.

    ``problem`` says what is wrong with the file. ``settings`` then hold what could be read of it,
    also the values that can't be used.
    """

    settings: SettingsTaskState
    problem: TaskIssue | None = None


def read_settings_file(config_path: Path | None = None) -> SettingsFile:
    """Read the settings to change them, also from a file that no task can use."""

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
        result = settings.execute()
    except (OSError, RuntimeError, ValueError) as error:
        problem = _refused(f"The settings could not be saved: {_reason(error)}.", "config")
        return SavedSettings(settings.not_saved_yet(), problem=problem)
    saved = {"save_pending": False, "save_status": "Saved"}
    return SavedSettings(
        settings.model_copy(deep=True, update=saved), notes=tuple(result.next_steps)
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
    descriptor = next((item for item in SETTING_DESCRIPTORS if item.path == path), None)
    if descriptor is None:
        descriptor = next(
            (item for item in SETTING_DESCRIPTORS if item.path[: len(path)] == path), None
        )
    codes = {
        "choice": "SETTINGS_UNSUPPORTED_VALUE",
        "integer": "SETTINGS_POSITIVE_INTEGER_REQUIRED",
        "positive": "SETTINGS_POSITIVE_INTEGER_REQUIRED",
        "paired_count": "SETTINGS_PAIRED_COUNT_REQUIRED",
        "count_below_threshold": "SETTINGS_COUNT_BELOW_THRESHOLD",
        "chunking": "SETTINGS_EXTENSION_CHUNKING_INVALID",
    }
    title = descriptor.title if descriptor is not None else "Settings"
    return TaskIssue(
        code=codes.get(issue.reason, "SETTINGS_INVALID_VALUE"),
        message=f"{title} {issue.message}.",
        section=descriptor.key if descriptor is not None else "config",
    )
