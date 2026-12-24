"""Printable recovery fields shared by document designs."""

from __future__ import annotations

from dataclasses import dataclass

from ethernity.render.recovery_meta import PASSPHRASE_PRINT_MODE_JSON_PARTS, RecoveryMeta
from ethernity.render.types import RenderTextMetadata


@dataclass(frozen=True)
class RecoveryField:
    label: str
    value_lines: tuple[str, ...]
    guidance: str
    text_metadata: RenderTextMetadata

    @property
    def visible(self) -> bool:
        return bool(self.value_lines)


@dataclass(frozen=True)
class RecoveryFields:
    quorum: RecoveryField
    passphrase: RecoveryField
    signing_key: RecoveryField

    def values(self) -> dict[str, str | int]:
        """Return what a template can bind: each value, its label and the passphrase guidance.

        A field that is not printed has an empty value, which ``visible`` reads as hidden.
        """
        values: dict[str, str | int] = {
            "passphrase": "\n".join(self.passphrase.value_lines),
            "passphrase_label": self.passphrase.label,
            "passphrase_guidance": self.passphrase.guidance,
            "quorum": "\n".join(self.quorum.value_lines),
            "quorum_label": self.quorum.label,
            "signing_public_key": "\n".join(self.signing_key.value_lines),
            "signing_public_key_inline": " ".join(self.signing_key.value_lines),
        }
        for name in ("passphrase_label", "quorum_label"):
            values[name + "_upper"] = str(values[name]).upper()
        return values


def recovery_fields(
    meta: RecoveryMeta,
    *,
    single_line_passphrase: bool = False,
) -> RecoveryFields:
    """Choose field content once; designs own order, labels, and placement."""

    lines = meta.passphrase_lines
    if (
        single_line_passphrase
        and lines
        and meta.passphrase_print_mode != PASSPHRASE_PRINT_MODE_JSON_PARTS
    ):
        lines = (" ".join(lines),)
    return RecoveryFields(
        quorum=RecoveryField(
            meta.quorum_label,
            (meta.quorum_value,) if meta.quorum_value else (),
            "",
            RenderTextMetadata("recovery_quorum"),
        ),
        passphrase=RecoveryField(
            meta.passphrase_label,
            lines,
            meta.passphrase_instructions,
            RenderTextMetadata("recovery_passphrase", meta.passphrase_print_mode),
        ),
        signing_key=RecoveryField(
            "Master Signing Public Key",
            meta.signing_pub_lines,
            "",
            RenderTextMetadata("recovery_signing_public_key"),
        ),
    )
