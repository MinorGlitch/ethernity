"""Replacement requests represented in the released mint snapshots."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs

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


def replacement_request(
    case: ReplacementFrozenCase, root: Path, passphrase: str, output: Path, config: Path
) -> ReplacementRecoveryRequest:
    sharded = root.name != "file_no_shard"
    request = ReplacementRecoveryRequest(
        inputs=RecoveryInputs(
            payloads_file=root / "main_payloads.txt",
            recovery_payload_files=[root / "shard_payloads_threshold.txt"] if sharded else [],
            passphrase=None if sharded else passphrase,
        ),
        output_dir=output,
        config_path=config,
        create_passphrase_recovery=case.recovery is not None,
        signing_key_recovery_payload_files=(
            [root / SIGNING_KEY_PAYLOADS_TEXT] if root.name == "sharded_signing_sharded" else []
        ),
    )
    if case.recovery:
        request.set_recovery_quorum(*case.recovery)
    if case.signing:
        request.set_signing_key_quorum(*case.signing)
    return request
