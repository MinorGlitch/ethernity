"""Read config snapshots and apply transactional patches."""

from __future__ import annotations

import copy
import dataclasses
import shutil
import tomllib
from pathlib import Path

from ethernity.config._toml_support import write_text_atomic
from ethernity.config.editing.models import ConfigPatchError, ConfigSnapshot, ConfigTargetSource
from ethernity.config.editing.onboarding import (
    apply_onboarding_plan,
    build_onboarding_patch_plan,
    read_marker_state,
    restore_marker_state,
)
from ethernity.config.editing.snapshots import snapshot_from_path
from ethernity.config.editing.toml_writer import update_config_toml
from ethernity.config.editing.validation import (
    merge_values_patch,
    validate_config_values,
    validate_patch_shape,
)
from ethernity.config.install import resolve_config_snapshot_path, resolve_writable_config_path
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.core.app_paths import user_config_file_path


def get_config_snapshot(path: str | Path | None = None) -> ConfigSnapshot:
    target_path = resolve_config_snapshot_path(path)
    source: ConfigTargetSource = "explicit" if path else "user"
    if not path and target_path == DEFAULT_CONFIG_PATH:
        source = "default"
    return snapshot_from_path(target_path, source=source)


def apply_config_patch(
    path: str | Path | None,
    patch: dict[str, object],
) -> ConfigSnapshot:
    validate_patch_shape(patch)
    source: ConfigTargetSource = "explicit" if path else "user"
    onboarding_plan = build_onboarding_patch_plan(patch.get("onboarding"), source=source)

    current = get_config_snapshot(path)
    replace_invalid_toml = current.status == "invalid_toml"
    validated_values = validate_config_values(_patched_values(current, patch))
    # Writable resolution can migrate an existing file. On first save let _ConfigWrite
    # create the file itself so a failed onboarding update can undo it.
    if current.source == "default":
        target_path = user_config_file_path()
        original_text = None
    else:
        target_path = resolve_writable_config_path(path)
        original_text = target_path.read_text(encoding="utf-8")
    updated = _prepare_config_text(
        original_text, validated_values, replace_invalid_toml=replace_invalid_toml
    )
    marker_state = read_marker_state() if onboarding_plan is not None else None
    write = _ConfigWrite(target_path, original_text, updated, keep_original=replace_invalid_toml)

    try:
        write.apply()
        if onboarding_plan is not None:
            apply_onboarding_plan(onboarding_plan)
    except Exception:
        if onboarding_plan is not None:
            restore_marker_state(marker_state)
        write.undo()
        raise

    snapshot = snapshot_from_path(target_path, source=source)
    return dataclasses.replace(snapshot, kept_invalid_path=write.kept_invalid_path)


def _patched_values(current: ConfigSnapshot, patch: dict[str, object]) -> dict[str, object]:
    values = copy.deepcopy(current.values)
    patch_values = patch.get("values")
    if patch_values is None:
        return values
    if not isinstance(patch_values, dict):
        raise ConfigPatchError(
            code="CONFIG_INVALID_VALUE",
            message="values must be an object",
            details={"field": "values"},
        )
    merge_values_patch(values, patch_values, prefix=("values",))
    return values


@dataclasses.dataclass
class _ConfigWrite:
    """One rewrite of the config file that can be undone if a later patch step fails."""

    path: Path
    original_text: str | None
    updated_text: str
    keep_original: bool
    kept_invalid_path: str | None = None

    @property
    def changes_file(self) -> bool:
        return self.original_text is None or self.updated_text != self.original_text

    def apply(self) -> None:
        if not self.changes_file:
            return
        if self.keep_original and self.original_text is not None:
            self.kept_invalid_path = str(_keep_invalid_config(self.path))
        write_text_atomic(self.path, self.updated_text)

    def undo(self) -> None:
        if not self.changes_file:
            return
        if self.original_text is None:
            self.path.unlink(missing_ok=True)
        else:
            write_text_atomic(self.path, self.original_text)
        if self.kept_invalid_path is not None:
            Path(self.kept_invalid_path).unlink(missing_ok=True)


def _keep_invalid_config(path: Path) -> Path:
    """Copy a config file that is not readable TOML aside before it is rewritten.

    The rewrite starts from the shipped defaults, so this copy is the only place the user's own
    values survive. Existing copies are never overwritten.
    """

    content = path.read_bytes()
    attempt = 1
    while True:
        suffix = ".invalid" if attempt == 1 else f".invalid-{attempt}"
        kept_path = path.with_name(f"{path.name}{suffix}")
        try:
            with kept_path.open("xb") as handle:
                handle.write(content)
        except FileExistsError:
            attempt += 1
            continue
        shutil.copymode(path, kept_path)
        return kept_path


def _prepare_config_text(
    original: str | None, values: dict[str, object], *, replace_invalid_toml: bool
) -> str:
    """Check the complete TOML write plan before changing a file or onboarding marker."""
    base = (
        DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
        if original is None or replace_invalid_toml
        else original
    )
    updated = update_config_toml(base, values)
    try:
        tomllib.loads(updated)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigPatchError(
            code="CONFIG_INVALID_VALUE",
            message="Repair the existing TOML structure before saving these settings.",
            details={"field": "values"},
        ) from exc
    return updated


__all__ = ["apply_config_patch", "get_config_snapshot"]
