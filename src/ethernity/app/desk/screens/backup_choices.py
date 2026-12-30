"""Choices on the key panel and in More options for a new backup."""

from __future__ import annotations

from collections.abc import Mapping

from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.qr_density import density_row, step_density
from ethernity.app.desk.shown_text import shown_text
from ethernity.app.desk.widgets.choices import CANNOT_STEP, ChoiceRow, ChoiceSteps
from ethernity.crypto.passphrases import DEFAULT_PASSPHRASE_WORDS, MNEMONIC_WORD_COUNTS
from ethernity.crypto.sharding import MAX_SHARES
from ethernity.jobs.backup.request import BackupRequest, full_path
from ethernity.jobs.shared.backup_facts import RECOMMENDED_RECOVERY, SheetQuorum
from ethernity.jobs.shared.issues import TaskIssue


def step_choice(
    state: BackupRequest, key: str, step: int, settings: SettingsTaskState
) -> TaskIssue | None:
    if key == "qr_chunk_size":
        return step_density(state, step, settings)
    steps = _steps(state).get(key)
    return CANNOT_STEP if steps is None else steps.go(step)


def _steps(state: BackupRequest) -> dict[str, ChoiceSteps]:
    facts = state.facts()
    recovery = facts.recovery or SheetQuorum(0, 0)
    signing = facts.signing_recovery
    steps = {
        "sheets": ChoiceSteps(range(MAX_SHARES + 1), recovery.total, state.set_sheet_count),
        "needed": ChoiceSteps(range(1, recovery.total + 1), recovery.required, state.set_needed),
        "passphrase": ChoiceSteps(
            MNEMONIC_WORD_COUNTS if state.passphrase is None else (),
            state.words_to_make,
            state.set_passphrase_words,
        ),
        "signing_key": ChoiceSteps(
            (0, 1) if facts.recovery else (0,),
            int(signing is not None),
            lambda own: state.set_signing_key("sharded" if own else "embedded"),
        ),
    }
    if signing is not None:
        steps["signing_sheets"] = ChoiceSteps(
            range(1, MAX_SHARES + 1), signing.total, state.set_signing_sheet_count
        )
        steps["signing_needed"] = ChoiceSteps(
            range(1, signing.total + 1), signing.required, state.set_signing_needed
        )
    return steps


def _row(
    steps: Mapping[str, ChoiceSteps],
    key: str,
    label: str,
    initial: int | None,
    value: str | None = None,
    hint: str | None = None,
) -> ChoiceRow:
    choice = steps[key]
    return ChoiceRow(
        key=key,
        label=label,
        value=str(choice.current or "none") if value is None else value,
        hint=hint,
        changed=choice.current != initial,
        can_go_down=choice.can_go(-1),
        can_go_up=choice.can_go(1),
    )


def _saved_number(settings: SettingsTaskState, key: str, usual: int) -> int:
    value = settings.setting_value(key)
    return value if isinstance(value, int) and value > 0 else usual


def key_rows(state: BackupRequest, settings: SettingsTaskState) -> tuple[ChoiceRow, ...]:
    steps = _steps(state)
    count = _saved_number(settings, "backup_shard_count", RECOMMENDED_RECOVERY.total)
    threshold = _saved_number(settings, "backup_shard_threshold", RECOMMENDED_RECOVERY.required)
    own = state.passphrase is not None
    return (
        _row(steps, "sheets", "Shards", count),
        _row(steps, "needed", "Needed", threshold),
        _row(
            steps,
            "passphrase",
            "Passphrase",
            None if own else DEFAULT_PASSPHRASE_WORDS,
            "your own" if own else f"{state.words_to_make} words",
            "Lives in the shards, never shown"
            if steps["sheets"].current
            else "Printed in the recovery guide",
        ),
        _row(
            steps,
            "signing_key",
            "Signing key",
            int(settings.setting_value("backup_signing_key_mode") == "sharded"),
            "own shards" if steps["signing_key"].current else "in the backup",
        ),
    )


def option_rows(state: BackupRequest, settings: SettingsTaskState) -> tuple[ChoiceRow, ...]:
    steps = _steps(state)
    folder = state.base_dir
    rows = [
        ChoiceRow(
            key="base_dir",
            label="Keep paths from",
            value="automatic" if folder is None else shown_text(folder.name or str(folder)),
            hint="How names look after a restore",
            changed=full_path(folder) != full_path(settings.path_value("backup_base_dir")),
            can_go_down=False,
            can_go_up=False,
            kind="pick",
        ),
        density_row(state, settings),
    ]
    if "signing_sheets" in steps:
        for key, name, label, fallback in (
            ("signing_sheets", "count", "Signing key shards", "sheets"),
            ("signing_needed", "threshold", "Signing key shards needed", "needed"),
        ):
            initial = _saved_number(
                settings, f"backup_signing_key_shard_{name}", steps[fallback].current
            )
            rows.append(_row(steps, key, label, initial))
    return tuple(rows)
