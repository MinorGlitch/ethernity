"""New backup: how it is printed."""

from __future__ import annotations

from pathlib import Path

from tests.support.desk_backup import Elsewhere, on_the_desk, open_new_backup
from tests.support.desk_dialogs import some_records


@on_the_desk
async def test_design_and_paper_change_and_survive_a_visit_elsewhere(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        before = backup.state.design, backup.state.paper_size
        await backup.press("shift+tab", "shift+tab", "right", "s")
        await backup.desk.until(
            lambda: (
                backup.state.design != before[0]
                and backup.state.paper_size != before[1]
                and backup.sees(backup.state.design.title())
            ),
            "another design and paper",
        )
        chosen = backup.state.design, backup.state.paper_size
        await backup.go_to(Elsewhere())
        await backup.press("escape")
        await backup.wait_to_see(chosen[0].title(), chosen[1].title())
        assert (backup.state.design, backup.state.paper_size) == chosen


@on_the_desk
async def test_the_design_before_the_first_is_the_last(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        designs = backup.host.tasks.settings.available_designs
        assert len(designs) > 2
        start = designs.index(backup.state.design)
        after = designs[(start + 1) % len(designs)]
        back_to_the_first = reversed(designs[: start + 1])
        await backup.press("shift+tab", "shift+tab")
        for key, design in (
            ("right", after),
            *(("left", design) for design in back_to_the_first),
            ("left", designs[-1]),
            ("right", designs[0]),
        ):
            await backup.press(key)
            await backup.desk.until(
                lambda design=design: backup.state.design == design, f"the design {design}"
            )


@on_the_desk
async def test_the_page_is_of_the_lit_document(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    async with open_new_backup(records, marked=[records / "notes.txt"]) as backup:
        await backup.wait_to_see("MAIN DOCUMENT", "about 14")
        await backup.press("shift+tab", "shift+tab", "down")
        await backup.wait_until_gone("MAIN DOCUMENT")
        await backup.press("down", "down")
        await backup.wait_to_see("SHARD")


@on_the_desk
async def test_the_list_keeps_the_focus_when_it_gets_other_documents(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        await backup.press("shift+tab", "shift+tab")
        # Not every design makes an inventory, so the list has other rows on the way round.
        for _ in range(3):
            design = backup.state.design
            await backup.press("right")
            await backup.desk.until(
                lambda design=design: backup.state.design != design, "the next design"
            )
        await backup.wait_to_see("paper size")


@on_the_desk
async def test_a_sample_is_made_and_opened(tmp_path: Path) -> None:
    opened: list[Path] = []
    async with open_new_backup(some_records(tmp_path), open_pdfs=opened.extend) as backup:
        await backup.press("shift+tab", "shift+tab", "o")
        await backup.desk.until(lambda: bool(opened), "the sample")
        assert opened[0].read_bytes().startswith(b"%PDF")


@on_the_desk
async def test_a_sample_that_can_not_be_opened_says_so(tmp_path: Path) -> None:
    def refuse(_paths: tuple[Path, ...]) -> None:
        raise OSError("no viewer")

    async with open_new_backup(some_records(tmp_path), open_pdfs=refuse) as backup:
        await backup.press("shift+tab", "shift+tab", "o")
        await backup.wait_to_see("The sample can't be opened.")
