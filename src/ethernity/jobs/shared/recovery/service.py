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

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from ethernity.core.execution_control import cancellation_point
from ethernity.crypto.age_policy import recovery_kdf_budget
from ethernity.extensions.errors import ExtensionRecoveryError
from ethernity.jobs.shared.events import CommandError, Phase, report
from ethernity.jobs.shared.outputs import write_recovered_outputs
from ethernity.jobs.shared.recovery.planning import RecoveryPlan, plan_from_request
from ethernity.jobs.shared.recovery.session import RecoverySession
from ethernity.jobs.shared.requests import RecoveryRequest

TrustBasis = Literal["matched_expected_head", "internally_consistent", "unauthenticated"]


@dataclass(frozen=True, slots=True)
class RestoreResult:
    """Files written and the trust established when opening the selected backup."""

    output_paths: tuple[Path, ...]
    trust_basis: TrustBasis
    signing_key_verified: bool = False
    files: tuple[tuple[str, int], ...] = field(default=(), repr=False)


def prepare_recover_plan(
    args: RecoveryRequest,
    *,
    session: RecoverySession | None = None,
) -> RecoveryPlan:
    with recovery_kdf_budget():
        report(Phase.PLAN)
        plan = plan_from_request(args, session=session)
        cancellation_point()
        return plan


def execute_recover_plan(
    plan: RecoveryPlan,
    *,
    session: RecoverySession | None = None,
) -> RestoreResult:
    with recovery_kdf_budget():
        report(Phase.DECRYPT)
        try:
            decrypted = (session or RecoverySession()).recover_chain(plan)
        except ExtensionRecoveryError as exc:
            raise CommandError(code=exc.code, message=str(exc), details=dict(exc.details)) from exc
        manifest, extracted = decrypted.manifest, decrypted.extracted
        trust_basis: TrustBasis
        if plan.auth_status != "verified" or plan.auth_payload is None:
            trust_basis = "unauthenticated"
        elif plan.expected_head_doc_hash is not None:
            trust_basis = "matched_expected_head"
        else:
            trust_basis = "internally_consistent"
        cancellation_point()
        report(Phase.WRITE)
        written_paths = write_recovered_outputs(
            plan.output_path,
            extracted,
            single_entry_output_is_directory=(
                plan.output_is_directory or manifest.input_origin in {"directory", "mixed"}
            ),
        )
        return RestoreResult(
            output_paths=written_paths,
            files=tuple((entry.path, len(data)) for entry, data in extracted),
            trust_basis=trust_basis,
            signing_key_verified=trust_basis == "matched_expected_head"
            and manifest.signing_seed is not None,
        )


__all__ = ["RestoreResult", "TrustBasis", "execute_recover_plan", "prepare_recover_plan"]
