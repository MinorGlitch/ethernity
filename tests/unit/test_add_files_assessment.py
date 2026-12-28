from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

from ethernity.workflows.add_files.execution import (
    AssessedAddFilesRun,
    execute_assessed_add_files,
)
from ethernity.workflows.add_files.request import AddFilesRequest


@dataclass(frozen=True)
class _PreparedRequest:
    request: AddFilesRequest


def test_assessed_execution_publishes_the_exact_reviewed_payload(monkeypatch) -> None:
    prepared = _PreparedRequest(request=AddFilesRequest(config_path="mutable-config.toml"))
    output_settings = SimpleNamespace()
    encrypted = SimpleNamespace(ciphertext=b"reviewed", built=object())
    assessed = AssessedAddFilesRun(
        prepared=prepared,
        output_settings=output_settings,
        encrypted=encrypted,
    )
    calls: list[tuple[str, object]] = []
    executed = SimpleNamespace(result=SimpleNamespace())

    monkeypatch.setattr(
        "ethernity.workflows.add_files.execution._preflight_prepared_extension_publish_target",
        lambda value: calls.append(("preflight", value)),
    )
    monkeypatch.setattr(
        "ethernity.workflows.add_files.execution.require_rebuildable_result",
        lambda value, candidate: calls.append(("capacity", (value, candidate))),
    )

    def fake_execute(value, **kwargs):
        calls.append(("execute", (value, kwargs)))
        return executed

    monkeypatch.setattr(
        "ethernity.workflows.add_files.execution._execute_resolved_add_files",
        fake_execute,
    )

    result = execute_assessed_add_files(
        assessed,
        config_path="reviewed-config.toml",
        nonce="nonce",
    )

    assert result is executed
    preflight_prepared = calls[0][1]
    assert preflight_prepared.request.config_path == "reviewed-config.toml"
    assert calls[1] == ("capacity", (preflight_prepared, encrypted.built))
    value, kwargs = calls[2][1]
    assert value is preflight_prepared
    assert kwargs["output_settings"] is output_settings
    assert kwargs["encrypted"] is encrypted
    assert "chunker" not in kwargs
    assert kwargs["nonce"] == "nonce"
