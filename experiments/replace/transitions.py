"""Record each edit, including unavailable choices and attempts beyond a boundary."""

import hashlib
import json
from dataclasses import asdict, replace
from pathlib import Path
from random import Random
from types import SimpleNamespace

from tests.support.opened_backup import open_snapshot, sheet

from ethernity.app.desk.opening.open_backup import BackupSource
from ethernity.app.desk.panels.replace_facts import replace_choices, step_replace_choice
from ethernity.jobs.replace.request import ReplacementRecoveryRequest


def record(paper: int, keys: int) -> None:
    rng = Random(303)
    sheets = tuple(sheet(i, file=f"page{i}", total=5) for i in range(1, paper + 1))
    signing = tuple(
        replace(sheet(i, file=f"key{i}", total=5), kind="signing_key") for i in range(1, keys + 1)
    )
    opened = SimpleNamespace(
        source=BackupSource("folder", (Path("backup"),)),
        snapshot=open_snapshot(sheets=sheets + signing),
    )
    state = ReplacementRecoveryRequest(
        config_path=Path("src/ethernity/resources/config/config.toml")
    )
    if sheets:
        state.recovery_documents = [s.file for s in sheets]
    choices = ("print", "signing_key", "sheets", "needed", "signing_sheets", "signing_needed")
    for index in range(500):
        key = rng.choice(choices)
        step = rng.choice((-1, 1))
        issue = step_replace_choice(state, opened, key, step)
        result = (asdict(replace_choices(state, opened)), state.model_dump(mode="json"), str(issue))
        digest = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
        print(paper, keys, index, key, step, digest)


if __name__ == "__main__":
    for counts in [(0, 0), (1, 1), (2, 0), (0, 2), (2, 2), (4, 4), (5, 5)]:
        record(*counts)
