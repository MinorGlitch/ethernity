from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TypeVar

import click
from pydantic import BaseModel, ValidationError

from ethernity.crypto.age_runtime import AgeError
from ethernity.jobs.add_files.errors import AddFilesWorkflowError
from ethernity.jobs.shared.defaults import state_from_saved_defaults
from ethernity.qr.scan import QrScanError
from ethernity.run.context import RunContext
from ethernity.security.resource_worker import DisposableWorkerError

Request = TypeVar("Request", bound=BaseModel)


def request_with_defaults(
    run: RunContext, request_type: type[Request], **options: object
) -> Request:
    """Use saved settings for omitted options, validating the combined request once."""

    if isinstance(run.settings, Exception):
        raise run.settings
    explicit = {name: value for name, value in options.items() if value is not None}
    explicit["config_path"] = run.config_path
    return state_from_saved_defaults(request_type, explicit, run.settings.values, run.config_path)


@contextmanager
def command_errors() -> Iterator[None]:
    try:
        yield
    except ValidationError as exc:
        # Keep rejected values (including passphrases) out of the error.
        messages = [str(item["msg"]).removeprefix("Value error, ") for item in exc.errors()]
        raise click.ClickException("; ".join(dict.fromkeys(messages))) from exc
    except (
        ValueError,
        OSError,
        AddFilesWorkflowError,
        AgeError,
        QrScanError,
        DisposableWorkerError,
    ) as exc:
        raise click.ClickException(str(exc)) from exc
