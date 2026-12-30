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

from typing import Literal

from pydantic import BaseModel, ConfigDict

TaskIssueSeverity = Literal["info", "warning", "error"]


class TaskIssue(BaseModel):
    model_config = ConfigDict(frozen=True)

    code: str
    message: str
    severity: TaskIssueSeverity = "error"
    section: str | None = None


class TaskValidationError(ValueError):
    """A task issue with an explicit editing destination."""

    def __init__(self, issue: TaskIssue) -> None:
        super().__init__(issue.message)
        self.code = issue.code
        self.section = issue.section


def qr_density_warnings(chunk_size: int | None, code: str) -> tuple[TaskIssue, ...]:
    if chunk_size is None:
        return ()
    return (
        TaskIssue(
            code=code,
            message="Custom QR density can change page count and make codes harder to scan.",
            severity="warning",
            section="advanced",
        ),
    )


def stale_source_warnings(accepted: bool, code: str) -> tuple[TaskIssue, ...]:
    if not accepted:
        return ()
    return (
        TaskIssue(
            code=code,
            message="The loaded documents may omit a newer backup version.",
            severity="warning",
            section="freshness",
        ),
    )
