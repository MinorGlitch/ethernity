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

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ethernity.core.validation import integer_text_or_default
from ethernity.render.doc_types import (
    DOC_TYPE_KIT,
    DOC_TYPE_KIT_INDEX,
    DOC_TYPE_MAIN,
    DOC_TYPE_RECOVERY,
    DOC_TYPE_SHARD,
    DOC_TYPE_SIGNING_KEY_SHARD,
)
from ethernity.render.recovery_meta import RecoveryMeta
from ethernity.render.types import ShardPosition

__all__ = ["InstructionCopy", "build_copy_bundle", "build_instruction_copy"]


_SCAN_ALL = "Scan every QR code, in any order. Check that no segment number is missing."
# Typed text holds the whole backup, so it replaces the scanned codes and cannot complete them.
_TYPE_INSTEAD = "If a code will not scan, start again and type every line of the recovery document."
# A main document and an update are printed without knowing whether shards exist.
_PASSPHRASE_SOURCE = "The recovery document says how to get it."
_UPDATE_PASSPHRASE_SOURCE = "The original backup says how to get it."
_SIGNING_KEY_PURPOSE = "The signing key signs new shards and updates. It cannot open your files."
_SHARDS_NEEDED_LABEL = "Shards needed"


@dataclass(frozen=True)
class InstructionCopy:
    """Instruction heading and lines for one rendered document type."""

    label: str
    lines: tuple[str, ...]


def build_copy_bundle(
    *,
    doc_type: str,
    context: Mapping[str, object],
    shard: ShardPosition | None = None,
    recovery_meta: RecoveryMeta | None = None,
) -> dict[str, object]:
    normalized_doc_type = doc_type.strip().lower()
    if normalized_doc_type == DOC_TYPE_MAIN:
        instructions = (
            _SCAN_ALL,
            _TYPE_INSTEAD,
            f"To restore, you also need the passphrase. {_PASSPHRASE_SOURCE}",
        )
        if _origin_kind(context) == "extension":
            instructions = (
                _extension_dependencies(context),
                _SCAN_ALL,
                _recovery_access(None, extension=True),
            )
        return {
            **_main_document_copy(context=context),
            "scan_instructions": "\n".join(instructions),
        }
    if normalized_doc_type == DOC_TYPE_RECOVERY:
        return _recovery_document_copy(context=context, meta=recovery_meta)
    if normalized_doc_type == DOC_TYPE_KIT:
        return {
            **_kit_document_copy(context=context),
            **_kit_guide_copy(),
            "segment_prefix": "Part",
            "scan_instructions": build_instruction_copy(doc_type=doc_type, context=context).lines[
                0
            ],
        }
    if normalized_doc_type == DOC_TYPE_SHARD:
        return _shard_document_copy(context=context, shard=_required_shard(shard, doc_type))
    if normalized_doc_type == DOC_TYPE_SIGNING_KEY_SHARD:
        return _signing_key_shard_document_copy(
            context=context, shard=_required_shard(shard, doc_type)
        )
    if normalized_doc_type == DOC_TYPE_KIT_INDEX:
        return _kit_index_document_copy(context=context)
    raise ValueError(f"unsupported render doc_type for copy bundle: {doc_type!r}")


def build_instruction_copy(
    *,
    doc_type: str,
    context: Mapping[str, object],
    shard: ShardPosition | None = None,
    recovery_meta: RecoveryMeta | None = None,
) -> InstructionCopy:
    """Build the instructions rendered for a document type."""

    normalized_doc_type = doc_type.strip().lower()
    if normalized_doc_type == DOC_TYPE_MAIN:
        lines = (
            "Scan every QR code, in any order.",
            "Check that no segment number is missing.",
            _TYPE_INSTEAD,
            f"Then enter the passphrase. {_PASSPHRASE_SOURCE}",
        )
        if _origin_kind(context) == "extension":
            lines = (
                _extension_dependencies(context),
                _SCAN_ALL,
                _TYPE_INSTEAD,
                f"Then enter the passphrase. {_UPDATE_PASSPHRASE_SOURCE}",
            )
    elif normalized_doc_type == DOC_TYPE_RECOVERY:
        extension = _origin_kind(context) == "extension"
        lines = (
            _extension_dependencies(context)
            if extension
            else "Type this text if the QR codes in the main document will not scan.",
            "Copy every line exactly, with the headings AUTH FRAME and MAIN FRAME.",
            _recovery_access(recovery_meta, extension=extension),
        )
    elif normalized_doc_type in {DOC_TYPE_KIT, DOC_TYPE_KIT_INDEX}:
        # The index also counts the codes of the main document, so it names the kit.
        # That kit may be an older print without spares.
        is_index = normalized_doc_type == DOC_TYPE_KIT_INDEX
        of_kit = " of the recovery kit" if is_index else ""
        spares = "" if is_index else " Any two can be missing."
        lines = (
            f"Copy START 01, then START 02{of_kit} into one plain-text file.",
            "Save as start.html and open it in a browser.",
            f"Paste the other codes into the page in any order.{spares}",
            "Choose Save recovery kit, then open the downloaded HTML.",
        )
    elif normalized_doc_type in {DOC_TYPE_SHARD, DOC_TYPE_SIGNING_KEY_SHARD}:
        position = _required_shard(shard, doc_type)
        shard_total, shard_threshold = position.total, position.threshold
        needed = _shards_needed(shard_threshold, shard_total)
        if normalized_doc_type == DOC_TYPE_SIGNING_KEY_SHARD:
            lines = (
                _shard_recovery_notice(shard_threshold, secret="signing key"),
                f"You can recover it with {needed}."
                + ("" if shard_total == 1 else " Keep them apart."),
                _SIGNING_KEY_PURPOSE,
            )
        else:
            lines = (
                _shard_recovery_notice(shard_threshold, secret="passphrase"),
                f"To restore without the passphrase, you need {needed} and the backup pages.",
                _keep_shard_apart(shard_total),
            )
    else:
        raise ValueError(f"unsupported render doc_type for instruction copy: {doc_type!r}")

    label = (
        "How to rebuild the recovery kit"
        if normalized_doc_type == DOC_TYPE_KIT_INDEX
        else "Instructions"
    )
    return InstructionCopy(label=label, lines=lines)


def _int_value(value: object, *, default: int) -> int:
    """Coerce a copy-context value to an integer or use its default."""

    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return integer_text_or_default(value, default)


def _origin_mapping(context: Mapping[str, object]) -> Mapping[str, object]:
    origin = context.get("origin")
    if isinstance(origin, Mapping):
        return origin
    return {}


def _origin_kind(context: Mapping[str, object]) -> str:
    origin = _origin_mapping(context)
    kind = origin.get("kind")
    if isinstance(kind, str) and kind:
        return kind
    return "root_backup"


def _origin_extension_index(context: Mapping[str, object]) -> int | None:
    origin = _origin_mapping(context)
    raw_value = origin.get("extension_index")
    value = _int_value(raw_value, default=0)
    return value if value > 0 else None


def _extension_label(index: int | None) -> str:
    if index is None:
        return "Update"
    return f"Update {index:02d}"


def _extension_subtitle(context: Mapping[str, object], *, fallback: str) -> str:
    root_doc_id = _origin_mapping(context).get("root_doc_id")
    index = _origin_extension_index(context)
    if isinstance(root_doc_id, str) and root_doc_id and index is not None:
        return f"Update {index:02d} | Original backup ID: {root_doc_id}"
    return fallback


def _extension_dependencies(context: Mapping[str, object], *, compact: bool = False) -> str:
    if _origin_mapping(context).get("update_mode") == "cumulative":
        if compact:
            return "Keep original + this update"
        return "Keep the original backup and this update. You need no earlier update."
    if compact:
        return "Keep original + all updates through this one"
    return "Keep the original backup and every update through this one."


def _extension_needs(context: Mapping[str, object]) -> str:
    """Name everything a restore needs besides this update."""

    cumulative = _origin_mapping(context).get("update_mode") == "cumulative"
    if cumulative or _origin_extension_index(context) == 1:
        return "the original backup and the passphrase"
    return "the original backup, every earlier update, and the passphrase"


def _recovery_access(meta: RecoveryMeta | None, *, extension: bool) -> str:
    """Say what a holder of the recovery document needs besides it."""

    if meta is not None and meta.passphrase_lines:
        if extension:
            return "Keep it safe: the passphrase is printed in it."
        return "Keep it safe: it holds the passphrase, so it can restore the backup by itself."
    if extension:
        return f"To restore, you also need the passphrase. {_UPDATE_PASSPHRASE_SOURCE}"
    return f"To restore, you also need {_passphrase_or_shards(meta)}. Keep them elsewhere."


def _passphrase_or_shards(meta: RecoveryMeta | None) -> str:
    """Name both ways to open a backup, because either one is enough."""

    if meta is not None and meta.quorum_value:
        if meta.quorum_value == "1 of 1":
            return "the passphrase or its only shard"
        return f"the passphrase, or {meta.quorum_value} shards"
    return "the passphrase or enough shards"


def _recovery_access_check(context: Mapping[str, object], meta: RecoveryMeta | None) -> str:
    if meta is not None and meta.passphrase_lines:
        return "[ ] All pages of this document. The passphrase is in it."
    if _origin_kind(context) != "extension":
        return f"[ ] {_passphrase_or_shards(meta).capitalize()}."
    return f"[ ] {_extension_needs(context).capitalize()}. {_UPDATE_PASSPHRASE_SOURCE}"


def _backup_strip_notice(context: Mapping[str, object], meta: RecoveryMeta | None = None) -> str:
    """Name what a backup sheet needs besides itself, for the strip along the page edge."""

    if _origin_kind(context) != "extension":
        return f"To restore, you also need {_passphrase_or_shards(meta)}"
    return f"To restore, you also need {_extension_needs(context)}"


def _guidance(text: str) -> dict[str, object]:
    """Print the same guidance above and below the page content."""

    return {"header_guidance": text, "footer_guidance": text}


def _main_document_copy(*, context: Mapping[str, object]) -> dict[str, object]:
    copy: dict[str, object] = {
        "title": "Main Document",
        "subtitle": "Your encrypted files as QR codes",
        "strip_notice": _backup_strip_notice(context)
        if _origin_kind(context) == "extension"
        else "To restore, you also need the passphrase: see the recovery document",
        **_guidance("Keep apart from the other backup documents"),
        "directives_label": "How to restore",
        "security_notice_label": "About this sheet",
        "security_notice_body": (
            "It holds your encrypted files. Nobody can read them with this sheet alone. "
            "The recovery document says what else you need."
        ),
        "continuation_hint": "More QR codes of this document. Scan them all, in any order.",
        "segment_prefix": "Segment",
    }
    origin_kind = _origin_kind(context)
    if origin_kind == "extension":
        label = _extension_label(_origin_extension_index(context))
        copy |= {
            "title": "Update Document",
            "subtitle": _extension_subtitle(
                context, fallback=f"{label} - Added and replaced files"
            ),
            **_guidance(_extension_dependencies(context, compact=True)),
            "security_notice_body": (
                "It holds changes to your backup, encrypted. It cannot restore your files by "
                "itself."
            ),
            "origin_badge": label,
        }
    elif origin_kind == "rebuilt_backup":
        copy |= {
            "title": "Rebuilt Backup Main Document",
            "subtitle": "Your complete backup, encrypted, as QR codes",
            "origin_badge": "Rebuilt Backup",
        }
    return copy


def _recovery_document_copy(
    *, context: Mapping[str, object], meta: RecoveryMeta | None
) -> dict[str, object]:
    extension = _origin_kind(context) == "extension"
    # The document with the same ID, whose QR codes hold the same files.
    scanned = "update" if extension else "main"
    passphrase_printed = meta is not None and bool(meta.passphrase_lines)
    copy: dict[str, object] = {
        "title": "Recovery Document",
        "strip_notice": "The passphrase is printed in this document"
        if passphrase_printed
        else _backup_strip_notice(context, meta),
        "subtitle": "Your encrypted files as text",
        **_guidance(f"Keep apart from main document{'' if passphrase_printed else ' and shards'}"),
        "warning_title": "Keep this document safe",
        "warning_body": (
            "The passphrase is printed in it. Anyone who has this document can read your files."
            if passphrase_printed and not extension
            else _recovery_access(meta, extension=extension)
        ),
        "session_log_label": "Before you type",
        "document_id_check": f"Check that this ID matches your {scanned} document.",
        "workspace_check_label": "Have these ready",
        "completion_check_label": "After you restore",
        "transcription_sequence_label": "Text to type",
        "transcription_guidance": "Copy every line exactly, with the section headings.",
        "continuation_hint": "Continue in numbered order. Copy every line exactly.",
        "completion_checklist": (
            "[ ] Open the restored files and check them.",
            "[ ] Delete any copies you no longer need.",
            "[ ] Put this document back in its safe place.",
        ),
        "restored_on_label": "Restored on (date):",
        "data_entry_label": "Text",
        "verify_label": "Checked",
        "index_label": "Line",
    }
    if meta is not None and meta.quorum_value:
        copy["shards_needed_label"] = _SHARDS_NEEDED_LABEL
    origin_kind = _origin_kind(context)
    if origin_kind == "extension":
        label = _extension_label(_origin_extension_index(context))
        copy |= {
            "subtitle": _extension_subtitle(context, fallback=f"{label} - Encrypted files as text"),
            **_guidance(_extension_dependencies(context, compact=True)),
            "warning_body": f"This is {label.lower()}. {_extension_dependencies(context)}",
            "origin_badge": label,
        }
    elif origin_kind == "rebuilt_backup":
        copy |= {
            "subtitle": "Rebuilt backup as ciphertext",
            "warning_body": f"This is the rebuilt backup. {copy['warning_body']}",
            "origin_badge": "Rebuilt Backup",
        }
    copy["workspace_checklist"] = (
        "[ ] A computer you trust, with the network off.",
        "[ ] The Ethernity app or the recovery kit.",
        _recovery_access_check(context, meta),
    )
    return copy


def _kit_guide_copy() -> dict[str, object]:
    scan = (
        "Scan START 01, then START 02. Both are printed twice.",
        "Copy both scans, in that order, into one plain-text file.",
        "Save as start.html and open it in a browser.",
        "Paste the other codes into the page in any order.",
    )
    open_steps = (
        "When the page says Ready to save, choose Save recovery kit.",
        "Open the downloaded HTML file.",
        "Disconnect before adding your backup and recovery secrets.",
    )
    help_steps = (
        "One or two codes will not scan: leave them out. The spares replace them.",
        "Startup fails: use the START COPY codes.",
        "Browser support error: try a newer browser.",
    )
    storage = (
        "Keep the HTML file to reuse the kit without scanning.",
        "Keep the printed kit in case the digital copy is lost.",
    )
    security = (
        "Disconnect before entering recovery secrets.",
        "Use a computer you trust.",
    )
    return {
        "guide_title": "REBUILD THE RECOVERY KIT",
        "guide_intro": "Rebuild the app from these QR pages, then use it to restore your backup.",
        "guide_scan_steps": scan,
        "guide_open_steps": open_steps,
        "guide_help_steps": help_steps,
        "guide_verify": (
            "The browser should show Ethernity Recovery Kit.",
            "Open it offline before relying on this copy.",
        ),
        "guide_storage": storage,
        "guide_security": security,
        "guide_checklist": (
            "Both startup codes saved in start.html.",
            "Assembly page says Ready to save.",
            "Recovery kit downloaded as HTML.",
            "Kit opens without errors.",
            "Kit works while offline.",
            "Recovered files saved and checked.",
        ),
        "guide_scan": scan[0],
        "guide_paste": " ".join(scan[1:3]),
        "guide_save": scan[3],
        "guide_open": " ".join(open_steps[:2]),
        "guide_offline": " ".join(security),
        "guide_help_text": help_steps[1],
        "guide_help_parts": help_steps[0],
        "guide_help_browser": help_steps[2],
        "guide_keep": " ".join(storage),
    }


def _kit_document_copy(*, context: Mapping[str, object]) -> dict[str, object]:
    copy: dict[str, object] = {
        "title": "Recovery Kit",
        "subtitle": "Browser app that restores your backup",
        "strip_notice": "This kit restores your backup. It holds none of your files",
        **_guidance("Any two PART codes can be missing"),
        "warning_title": "This kit holds no backup data",
        "warning_body": (
            "It holds only the app that restores your files. Keep it apart from your backup "
            "documents."
        ),
        "checklist_label": "Check your kit",
        "continuation_hint": "Create start.html from START 01 and 02; paste the rest into it.",
    }
    if _origin_kind(context) == "recovery_kit":
        copy["origin_badge"] = "Recovery Kit"
    return copy


def _shard_recovery_notice(threshold: int, *, secret: str) -> str:
    if threshold == 1:
        return f"This shard alone can recover the {secret}."
    return f"This shard alone cannot recover the {secret}."


def _shards_needed(threshold: int, total: int) -> str:
    if total == 1:
        return "only this shard"
    if threshold == total:
        return f"all {total} shards"
    if threshold == 1:
        return f"any one of the {total} shards"
    return f"any {threshold} of the {total} shards"


def _keep_shard_apart(total: int) -> str:
    others = "" if total == 1 else " and the other shards"
    return f"Keep it apart from the recovery document{others}."


def _required_shard(shard: ShardPosition | None, doc_type: str) -> ShardPosition:
    if shard is None:
        raise ValueError(f"shard position is required for {doc_type!r} copy")
    return shard


def _shard_set_prefix(context: Mapping[str, object]) -> str:
    return {
        "rebuilt_backup": "Rebuilt Backup ",
        "replacement_recovery": "Replacement ",
    }.get(_origin_kind(context), "")


def _only_shard(context: Mapping[str, object], secret: str) -> str:
    """Name the shard of a set of one. Counting it as 1 of 1 tells the holder nothing."""

    return f"The only {secret} shard" + {
        "rebuilt_backup": " of the rebuilt backup",
        "replacement_recovery": " of the replacement set",
    }.get(_origin_kind(context), "")


def _shard_sheet_copy(
    *,
    context: Mapping[str, object],
    shard: ShardPosition,
    secret: str,
    guidance: str,
    warning: str,
) -> dict[str, object]:
    """Build the wording shared by passphrase and signing-key shards."""

    handling = (
        f"it recovers the {secret} by itself"
        if shard.threshold == 1
        else "keep it apart from the other shards"
    )
    only = shard.total == 1
    position = f"{shard.index} of {shard.total}"
    name, caption = f"{secret.capitalize()} shard {position}", f"Shard {position}"
    heading = f"Shard {shard.index:02d}"
    if only:
        # Older shards can still work, so the one shard of a replacement set is not the only one.
        replacement = _origin_kind(context) == "replacement_recovery"
        name = f"{'Replacement' if replacement else 'The only'} {secret} shard"
        caption, heading = name, f"{secret.capitalize()} shard"
    copy: dict[str, object] = {
        # A number with a full stop starts a line of recovery text, so a colon stands here.
        "strip_notice": f"{name}: {handling}",
        "qr_caption": caption,
        "shard_heading": heading,
        "shards_needed_count": "Only this one" if only else f"{shard.threshold} of {shard.total}",
        "shards_needed_label": _SHARDS_NEEDED_LABEL,
        "shards_needed": "Needed: only this shard"
        if only
        else f"Needed: {shard.threshold} of {shard.total} shards",
        **_guidance(guidance),
        "warning_title": "Keep this shard safe",
        "warning_body": warning,
        "manual_transcription_label": "Type this if the code will not scan",
    }
    origin_kind = _origin_kind(context)
    if origin_kind == "rebuilt_backup":
        copy["origin_badge"] = "Rebuilt Backup"
    elif origin_kind == "replacement_recovery":
        copy["origin_badge"] = "Replacement Shard Set"
        # A replacement can be one missing shard, which works only together with older ones.
        tested = "restored" if secret == "passphrase" else f"recovered the {secret}"
        copy["replacement_warning"] = (
            f"Do not destroy any older shard until you have {tested} once with the shards you "
            "will keep."
        )
        copy["warning_body"] = f"{warning} {copy['replacement_warning']}"
    return copy


def _shard_document_copy(
    *, context: Mapping[str, object], shard: ShardPosition
) -> dict[str, object]:
    shard_index, shard_total, threshold = shard.index, shard.total, shard.threshold
    prefix = _shard_set_prefix(context)
    if shard_total == 1:
        subtitle = _only_shard(context, "passphrase")
        position = f"This is {subtitle.replace('The', 'the', 1)}. "
    else:
        subtitle = f"{prefix}Shard {shard_index} of {shard_total}"
        position = f"This is {prefix.lower()}shard {shard_index} of {shard_total}. "
    if _origin_kind(context) == "replacement_recovery":
        # A replacement needs this room for its warning, and its subtitle says the same.
        position = ""
    return {
        **_shard_sheet_copy(
            context=context,
            shard=shard,
            secret="passphrase",
            guidance=(
                "This shard alone recovers the passphrase"
                if threshold == 1
                else "One shard alone cannot recover the passphrase"
            ),
            warning=(
                f"{position}{_shard_recovery_notice(threshold, secret='passphrase')} To restore "
                f"without the passphrase, you need {_shards_needed(threshold, shard_total)} and "
                f"the backup pages. {_keep_shard_apart(shard_total)}"
            ),
        ),
        "title": f"{prefix}Shard Document",
        "subtitle": subtitle,
    }


def _signing_key_shard_document_copy(
    *, context: Mapping[str, object], shard: ShardPosition
) -> dict[str, object]:
    threshold = shard.threshold
    prefix = _shard_set_prefix(context)
    if shard.total == 1:
        subtitle = _only_shard(context, "signing key")
    else:
        origin = f"{prefix.rstrip()} - " if prefix else ""
        subtitle = f"{origin}Signing key shard {shard.index} of {shard.total}"
    return {
        **_shard_sheet_copy(
            context=context,
            shard=shard,
            secret="signing key",
            guidance=(
                "This shard alone recovers the signing key"
                if threshold == 1
                else "Keep apart from the other shards"
            ),
            warning=(
                f"{_shard_recovery_notice(threshold, secret='signing key')} {_SIGNING_KEY_PURPOSE}"
            ),
        ),
        "title": f"{prefix}Signing Key Shard",
        "subtitle": subtitle,
        "key_share_label": "Shard",
        "document_id_label": "Document ID",
    }


def _lists_shards(context: Mapping[str, object]) -> bool:
    """Say whether a kit index lists shards. Without a list it speaks of them."""

    rows = context.get("inventory_rows")
    if not isinstance(rows, Sequence) or not rows:
        return True
    return any(
        "SHARD-" in str(row.get("component_id", "")) for row in rows if isinstance(row, Mapping)
    )


def _kit_index_document_copy(*, context: Mapping[str, object]) -> dict[str, object]:
    shards = _lists_shards(context)
    copy: dict[str, object] = {
        "title": "Recovery Kit Index",
        "subtitle": "What was printed and where it is kept",
        "strip_notice": "This is a list of the printed sheets. It holds none of your files",
        **_guidance(f"Keep apart from recovery document{' and shards' if shards else ''}"),
        "warning_title": "This list shows where to find everything",
        "warning_body": (
            "Write down who keeps each document and where. Keep the list apart from "
            f"{'the shards and ' if shards else ''}the recovery document."
        ),
        "hardware_inventory_label": "Printed documents",
        "handling_log_label": "Handling Log",
    }
    if _origin_kind(context) == "rebuilt_backup":
        copy |= {
            "title": "Rebuilt Backup Recovery Kit Index",
            "warning_body": f"This is the list for the rebuilt backup. {copy['warning_body']}",
            "origin_badge": "Rebuilt Backup",
        }
    return copy
