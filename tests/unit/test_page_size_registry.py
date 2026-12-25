from __future__ import annotations

import click

from ethernity.page_sizes import paper_size_names
from ethernity.run.commands.add_files import add_files
from ethernity.run.commands.backup import backup
from ethernity.run.commands.kit import print_kit
from ethernity.run.commands.rebuild import rebuild
from ethernity.run.commands.replace_recovery_docs import replace_recovery_docs


def _paper_choices(command: click.Command) -> tuple[str, ...]:
    option = next(parameter for parameter in command.params if parameter.name == "paper_size")
    assert isinstance(option.type, click.Choice)
    return tuple(str(choice) for choice in option.type.choices)


def test_run_commands_expose_registered_paper_sizes_in_registry_order() -> None:
    expected = paper_size_names()

    for command in (backup, add_files, rebuild, replace_recovery_docs, print_kit):
        assert _paper_choices(command) == expected
