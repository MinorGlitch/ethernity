"""Replacement requests represented in the released mint snapshots."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

REPLACEMENT_SNAPSHOT_FILENAME = "mint_snapshot.json"
SIGNING_KEY_PAYLOADS_TEXT = "signing_key_shard_payloads_threshold.txt"
SIGNING_KEY_PAYLOADS_BINARY = "signing_key_shard_payloads_threshold.bin"


@dataclass(frozen=True)
class ReplacementFrozenCase:
    """Each requested set specifies its threshold and number of sheets."""

    case_id: str
    recovery: tuple[int, int] | None = None
    signing: tuple[int, int] | None = None


EMBEDDED = ReplacementFrozenCase(
    "embedded_from_passphrase_shards_both", recovery=(2, 4), signing=(2, 3)
)
EXTERNAL = ReplacementFrozenCase("external_signing_only", signing=(2, 3))

CASES = {
    "file_no_shard": (
        ReplacementFrozenCase("embedded_both", recovery=(2, 3), signing=(1, 2)),
        ReplacementFrozenCase("passphrase_only", recovery=(2, 4)),
        ReplacementFrozenCase("signing_only", signing=(2, 3)),
    ),
    "sharded_embedded": (EMBEDDED,),
    "sharded_signing_sharded": (
        ReplacementFrozenCase("external_signing_both", recovery=(2, 4), signing=(1, 3)),
        EXTERNAL,
    ),
}


def replacement_cli_args(
    case: ReplacementFrozenCase, scenario_root: Path, passphrase: str, output: Path
) -> list[object]:
    args: list[object] = [
        "replace-recovery-docs",
        "--payloads-file",
        scenario_root / "main_payloads.txt",
        "--output-dir",
        output,
    ]
    if scenario_root.name == "file_no_shard":
        args.extend(["--passphrase", passphrase])
    else:
        args.extend(["--recovery-payloads-file", scenario_root / "shard_payloads_threshold.txt"])
    if scenario_root.name == "sharded_signing_sharded":
        args.extend(["--signing-key-payloads-file", scenario_root / SIGNING_KEY_PAYLOADS_TEXT])
    if case.recovery is None:
        args.append("--no-passphrase-recovery")
    else:
        threshold, count = case.recovery
        args.extend(["--recovery-threshold", threshold, "--recovery-count", count])
    if case.signing is not None:
        threshold, count = case.signing
        args.extend(
            [
                "--signing-key-recovery",
                "--signing-key-threshold",
                threshold,
                "--signing-key-count",
                count,
            ]
        )
    return args
