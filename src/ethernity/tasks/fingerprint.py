"""Comparing a fingerprint that the user kept with the ones of an opened backup."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import takewhile
from typing import Literal, Protocol

from ethernity.crypto.document_identity import DOC_HASH_LEN

FINGERPRINT_LENGTH = DOC_HASH_LEN * 2
_GROUP_LENGTH = 4
_HEX = frozenset("0123456789abcdef")
_BETWEEN_GROUPS = str.maketrans("", "", "-:")

GroupState = Literal["match", "differs", "open"]
Verdict = Literal[
    "not_checked",
    "matches_so_far",
    "match",
    "older_version",
    "different",
    "not_a_fingerprint",
]


class KnownVersion(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def fingerprint(self) -> str | None: ...

    @property
    def is_newest(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class FingerprintGroup:
    """Four characters as they were typed. "open" is for the last ones while more can follow."""

    text: str
    state: GroupState


@dataclass(frozen=True, slots=True, kw_only=True)
class FingerprintMatch:
    """What a typed fingerprint says about the newest version that can be used.

    - ``matching`` is how many characters agree with it, up to the first wrong one.
    - ``version`` is the name of the version it belongs to, for "match" and "older_version".
    - ``fingerprint`` is the whole one, only for "match". That one answers "is this the newest".
    - ``words`` and ``detail`` never have the fingerprint of the backup in them, so nobody can
      copy it from the screen instead of from paper.
    """

    verdict: Verdict
    words: str
    detail: str = ""
    groups: tuple[FingerprintGroup, ...] = ()
    matching: int = 0
    version: str | None = None
    fingerprint: str | None = None

    @property
    def may_be_newer(self) -> bool:
        """Whether it is a whole fingerprint that no loaded version has. A newer one may have it."""

        typed = sum(len(group.text) for group in self.groups)
        return self.verdict == "different" and typed == FINGERPRINT_LENGTH


def in_groups(fingerprint: str) -> tuple[str, ...]:
    """Cut a fingerprint into groups of four, as it is printed."""

    starts = range(0, len(fingerprint), _GROUP_LENGTH)
    return tuple(fingerprint[start : start + _GROUP_LENGTH] for start in starts)


def compare_fingerprint(typed: str, versions: Sequence[KnownVersion]) -> FingerprintMatch:
    """Compare what was typed so far with the newest of ``versions`` that can be used.

    Spaces, line breaks, dashes, colons and capitals make no difference.
    """

    known = [version for version in versions if version.fingerprint is not None]
    newest = next((version for version in known if version.is_newest), None)
    if newest is None:
        return FingerprintMatch(verdict="not_checked", words="Open the backup first.")
    text = "".join(typed.split()).translate(_BETWEEN_GROUPS).lower()
    if not text:
        return FingerprintMatch(verdict="not_checked", words="Not checked yet.")

    if not _HEX.issuperset(text):
        return _not_a_fingerprint("A fingerprint has only 0 to 9 and a to f.")
    if len(text) > FINGERPRINT_LENGTH:
        return _not_a_fingerprint(f"This is too long: {len(text)} of {FINGERPRINT_LENGTH}.")

    before = takewhile(lambda version: not version.is_newest, known)
    older = next((version for version in before if version.fingerprint == text), None)
    if older is not None:
        return FingerprintMatch(
            verdict="older_version",
            words=f"This is {_the(older.name)}'s.",
            detail=f"You have loaded {_the(newest.name)}, which is newer.",
            groups=tuple(FingerprintGroup(group, "match") for group in in_groups(text)),
            matching=len(text),
            version=older.name,
        )
    return _compared_with(newest, text)


def _compared_with(newest: KnownVersion, text: str) -> FingerprintMatch:
    expected = newest.fingerprint or ""
    pairs = zip(text, expected, strict=False)
    matching = sum(1 for _ in takewhile(lambda pair: pair[0] == pair[1], pairs))
    groups = tuple(
        FingerprintGroup(group, _group_state(group, right))
        for group, right in zip(in_groups(text), in_groups(expected), strict=False)
    )
    if matching < len(text):
        return FingerprintMatch(
            verdict="different",
            words=f"This is not {_the(newest.name)}'s. Check your typing first.",
            detail="If it is right, look for a newer one.",
            groups=groups,
            matching=matching,
        )
    if len(text) < FINGERPRINT_LENGTH:
        return FingerprintMatch(
            verdict="matches_so_far",
            words=f"{matching} of {FINGERPRINT_LENGTH} match so far",
            groups=groups,
            matching=matching,
        )
    name = _the(newest.name)
    return FingerprintMatch(
        verdict="match",
        words="It matches.",
        detail=f"{name[0].upper()}{name[1:]} is the version you saved this for.",
        groups=groups,
        matching=matching,
        version=newest.name,
        fingerprint=text,
    )


def _group_state(group: str, right: str) -> GroupState:
    if group == right:
        return "match"
    return "open" if len(group) < _GROUP_LENGTH else "differs"


def _not_a_fingerprint(words: str) -> FingerprintMatch:
    return FingerprintMatch(verdict="not_a_fingerprint", words=words)


def _the(name: str) -> str:
    """The name of a version inside a sentence: "the original", but "update 02"."""

    return f"the {name}" if name == "original" else name


__all__ = [
    "FINGERPRINT_LENGTH",
    "FingerprintGroup",
    "FingerprintMatch",
    "GroupState",
    "KnownVersion",
    "Verdict",
    "compare_fingerprint",
    "in_groups",
]
