from __future__ import annotations

import pytest

from ethernity.config.editing.models import ConfigPatchError
from ethernity.config.editing.service import apply_config_patch
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from tests.unit.config.editing._support import temporary_config_path


def test_patch_rejects_unknown_field() -> None:
    with temporary_config_path(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")) as path:
        with pytest.raises(ConfigPatchError) as raised:
            apply_config_patch(path, {"values": {"unknown": {"value": True}}})

    assert raised.value.code == "CONFIG_UNKNOWN_FIELD"


@pytest.mark.parametrize(
    "chunking",
    (
        pytest.param({"target_size": True}, id="no number"),
        pytest.param({"target_size": 131072, "max_size": 65536}, id="target above the largest"),
    ),
)
def test_patch_rejects_invalid_extension_chunking_settings(
    chunking: dict[str, object],
) -> None:
    with temporary_config_path(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")) as path:
        with pytest.raises(ConfigPatchError) as raised:
            apply_config_patch(
                path,
                {"values": {"extension": {"chunking": chunking}}},
            )

    assert raised.value.code == "CONFIG_INVALID_VALUE"


def test_patch_rejects_removed_add_files_policy_fields(subtests: pytest.Subtests) -> None:
    with temporary_config_path(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")) as path:
        for name in (
            "shard_threshold",
            "shard_count",
            "unlock_policy",
            "signing_key_mode",
            "signing_key_shard_threshold",
            "signing_key_shard_count",
        ):
            with subtests.test(name):
                with pytest.raises(ConfigPatchError) as raised:
                    apply_config_patch(path, {"values": {"defaults": {"add_files": {name: 2}}}})

                assert raised.value.code == "CONFIG_UNKNOWN_FIELD"
                assert raised.value.details["field"] == f"values.defaults.add_files.{name}"
