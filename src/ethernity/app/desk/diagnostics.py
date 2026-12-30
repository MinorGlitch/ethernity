"""Backup diagnostics: what the new backup will hold, for whoever looks for a mistake in it."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from functools import partial
from typing import NamedTuple

from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.reactive import reactive
from textual.widgets import Label

from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.shown_text import shown_lines
from ethernity.app.desk.widgets.dialogs import DeskScreen, Masthead
from ethernity.app.desk.widgets.key_row import KeyRow
from ethernity.core.execution_control import ExecutionControl
from ethernity.crypto import signing
from ethernity.formats import document_codec, payload_codec
from ethernity.formats.manifest import BackupFile
from ethernity.formats.manifest_debug import decode_manifest_debug_value, json_safe_debug_value
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.backup.service import PreparedBackupRun, prepare_backup_run
from ethernity.render.recovery_lines import format_hex_lines

_SCROLL = Binding.Group("scroll", compact=True)


def can_look_inside(backup: BackupRequest, settings: SettingsTaskState) -> bool:
    """Whether the settings allow it and there is something to look at. This reads no file."""

    return settings.setting_value("ui_show_internals") is True and bool(backup.marked)


class _Block(NamedTuple):
    title: str
    content: str


def _look_inside(backup: BackupRequest) -> tuple[_Block, ...]:
    """Build only the four blocks the desk displays. Error messages may contain secrets."""

    try:
        prepared = prepare_backup_run(backup)
    except FileNotFoundError:
        reason = "A file you marked is gone."
    except PermissionError:
        reason = "A file you marked can't be read."
    except (OSError, RuntimeError, ValueError) as error:
        reason = f"Preparing it failed. The error: {type(error).__name__}"
    else:
        return _blocks(prepared)
    return (_Block("The backup can't be prepared", reason),)


def _blocks(prepared: PreparedBackupRun) -> tuple[_Block, ...]:
    private, public = signing.generate_signing_keypair()
    parts = [
        BackupFile(path=item.relative_path, data=item.data, mtime=item.mtime)
        for item in prepared.input_files
    ]
    manifest, payload = document_codec.build_manifest_and_payload(
        parts,
        signing_seed=private,
        input_origin=prepared.input_origin,
        input_roots=prepared.input_roots,
    )
    _, codec = payload_codec.encode_payload_for_manifest(
        payload, mode=prepared.config.cli_defaults.backup.payload_codec
    )
    manifest = replace(manifest, payload_codec=codec)
    metadata = manifest.to_dict()
    encoded = document_codec.encode_manifest(manifest)
    decoded = decode_manifest_debug_value(encoded)

    digest = hashlib.blake2b(private, digest_size=8).hexdigest()
    masked = f"<masked bytes={len(private)} blake2b8={digest}>"
    metadata["signing_seed"] = masked
    if isinstance(decoded, dict):
        decoded["seed"] = masked
    else:
        decoded = "(unable to decode manifest CBOR map)"

    entries = [
        f"{i}. {item.relative_path} ({len(item.data)} bytes) <- {item.source_path or 'stdin'}"
        for i, item in enumerate(prepared.input_files, start=1)
    ]
    cbor = {"manifest_cbor_bytes": len(encoded), "cbor": decoded}
    return (
        _Block("Input entries", "\n".join(entries)),
        _Block(
            "Backup metadata (JSON)",
            json.dumps(json_safe_debug_value(metadata), indent=2, sort_keys=True),
        ),
        _Block("Backup metadata (CBOR)", json.dumps(cbor, indent=2, sort_keys=True)),
        _Block("Signing Public Key (hex)", "\n".join(format_hex_lines(public))),
    )


class ReadingPage(VerticalScroll):
    """A long text. The bottom line names the keys that move it."""

    BINDINGS = [
        Binding("up", "scroll_up", "up", group=_SCROLL),
        Binding("down", "scroll_down", "down", group=_SCROLL),
    ]


class DiagnosticText(ReadingPage):
    """The blocks, one below the other."""

    blocks: reactive[tuple[_Block, ...] | None] = reactive(None, recompose=True)

    def compose(self) -> ComposeResult:
        if self.blocks is None:
            yield Label("Reading the files…", classes="note")
            return
        for block in self.blocks:
            yield Label(block.title, classes="heading", markup=False)
            yield Label(shown_lines(block.content), classes="block", markup=False)


class Diagnostics(DeskScreen[None]):
    """What a new backup of these files would hold. It writes nothing and shows no secret.

    The files are read once, for a copy of the task as it was when this opened.
    """

    CSS_PATH = "styles/settings.tcss"
    AUTO_FOCUS = "DiagnosticText"
    BINDINGS = [Binding("escape", "dismiss", "back", key_display="esc")]

    blocks: reactive[tuple[_Block, ...] | None] = reactive(None)

    def __init__(self, backup: BackupRequest) -> None:
        super().__init__()
        self._backup = backup.model_copy(deep=True)

    def compose(self) -> ComposeResult:
        yield Masthead("Backup diagnostics")
        yield DiagnosticText(classes="page").data_bind(Diagnostics.blocks)
        yield KeyRow()

    def on_mount(self) -> None:
        self.read_files()

    @work(exclusive=True, description="Look into the new backup")
    async def read_files(self) -> None:
        self.blocks = await ExecutionControl().run_in_thread(partial(_look_inside, self._backup))


__all__ = ["Diagnostics", "can_look_inside"]
