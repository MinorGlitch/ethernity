"""Which verified shards a rebuilt backup inherits."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ethernity.jobs.shared.backup_facts import SheetKind, SheetQuorum


@dataclass(frozen=True, slots=True)
class RebuildSheets:
    recovery: SheetQuorum | None = None
    signing_key: SheetQuorum | None = None

    @property
    def passphrase_is_printed(self) -> bool:
        return self.recovery is None

    @classmethod
    def inherit(
        cls,
        original: str,
        newest: str | None,
        *,
        sealed: bool,
        quorum: Callable[[str, SheetKind], SheetQuorum | None],
    ) -> RebuildSheets:
        """Check both root sets even when a newer set or a new signing key supersedes one."""
        recovery = quorum(original, "passphrase")
        signing = quorum(original, "signing_key")
        if newest and newest != original:
            recovery = quorum(newest, "passphrase") or recovery
        return cls(recovery, None if sealed else signing)
