"""Fill task fields the user has not set from saved settings.

The Textual app and ``ethernity run`` both resolve their defaults here, so a saved setting means
the same thing in either one.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TypeVar, cast

from pydantic import BaseModel

from ethernity.config import ConfigSnapshot, get_config_snapshot
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.kit.service import KitRequest
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.restore.service import RestoreRequest
from ethernity.jobs.shared.backup_facts import RECOMMENDED_RECOVERY
from ethernity.page_sizes import DEFAULT_PAPER_SIZE_NAME

RequestModel = TypeVar("RequestModel", bound=BaseModel)


def load_saved_settings(config_path: Path | None = None) -> ConfigSnapshot:
    """Read saved settings, refusing a config file that cannot be used as written."""

    snapshot = get_config_snapshot(config_path)
    if snapshot.status != "valid":
        reasons = "; ".join(str(error.get("message", "")) for error in snapshot.errors)
        raise ValueError(f"config file {snapshot.path} is not usable: {reasons}")
    return snapshot


def saved_default_values(
    request_type: type[BaseModel], values: Mapping[str, object], config_path: Path | None
) -> dict[str, object]:
    """Take the same fields from the configuration for the desk and the command."""

    defaults = _section(values, "defaults")
    if request_type is RestoreRequest:
        return {
            "config_path": config_path,
            "output_path": _section(defaults, "recover").get("output") or None,
        }
    if request_type not in (
        BackupRequest,
        AddFilesRequest,
        RebuildRequest,
        ReplacementRecoveryRequest,
        KitRequest,
    ):
        return {}
    result: dict[str, object] = {
        "config_path": config_path,
        "paper_size": _section(values, "page").get("size") or DEFAULT_PAPER_SIZE_NAME,
        "design": _section(values, "render").get("style") or "sentinel",
    }
    if request_type is AddFilesRequest:
        result["base_dir"] = _section(defaults, "add_files").get("base_dir") or None
    if request_type is BackupRequest:
        backup = _section(defaults, "backup")
        threshold = _optional_positive_int(backup.get("shard_threshold")) or 2
        count = _optional_positive_int(backup.get("shard_count")) or 3
        recommended = (RECOMMENDED_RECOVERY.required, RECOMMENDED_RECOVERY.total)
        result.update(
            base_dir=backup.get("base_dir") or None,
            output_dir=backup.get("output_dir") or None,
            recovery_method="recommended_shards"
            if (threshold, count) == recommended
            else "custom_shards",
            shard_threshold=threshold,
            shard_count=count,
            signing_key_mode=backup.get("signing_key_mode") or "embedded",
            signing_key_shard_threshold=_optional_positive_int(
                backup.get("signing_key_shard_threshold")
            ),
            signing_key_shard_count=_optional_positive_int(backup.get("signing_key_shard_count")),
        )
    return result


def _section(values: Mapping[str, object], key: str) -> Mapping[str, object]:
    section = values.get(key)
    return section if isinstance(section, dict) else {}


def _optional_positive_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def request_from_saved_defaults(
    request_type: type[RequestModel],
    explicit_values: Mapping[str, object],
    settings: Mapping[str, object],
    config_path: Path | None,
) -> RequestModel:
    """Build a request from explicit values, taking everything else from saved settings.

    Explicit and saved values are validated together, so an explicit threshold is checked
    against the saved count rather than against the built-in one.
    """

    values = saved_default_values(request_type, settings, config_path)
    values.update(explicit_values)
    return validated_request(request_type, values, set(explicit_values))


def validated_request(
    request_type: type[RequestModel],
    values: Mapping[str, object],
    explicit_fields: set[str],
) -> RequestModel:
    state = cast(RequestModel, request_type.model_validate(values))

    # Inherited values stay eligible for future settings changes. Any later assignment is added
    # to this set by Pydantic and becomes an explicit override.
    state.model_fields_set.clear()
    state.model_fields_set.update(explicit_fields)
    return state
