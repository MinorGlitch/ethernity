# TUI visual regression tests

The visual tests follow Textual's [testing guidance](https://textual.textualize.io/guide/testing/)
and use its built-in `App.run_test()` and `App.export_screenshot()` APIs to render exact SVG
screenshots at fixed terminal sizes. The normal test run compares those renders against reviewed
files in `snapshots/`. The harness forces truecolor independently of the invoking terminal and
normalizes Rich's generated SVG IDs so local and CI renders remain comparable. UI interactions
use the driver in `tests/support/desk.py`. Animations are off, and a picture is taken once the
workers have finished and the screen has stopped changing.

The evaluated `pytest-textual-snapshot` version `1.1.0` pins
Syrupy 4.8, which requires pytest below 9, while this repository pins pytest 9.1.1. Keeping the
small comparator in `tests/support/pictures.py` avoids downgrading the repository's test runner or
adding an unsatisfiable dependency.

## Review workflow

1. Run `uv run pytest tests/visual -n 2 -v`.
2. On a mismatch, open the reported `*.received.svg` next to its reviewed baseline and compare the
   complete terminal at the target size. A changed snapshot is not automatically an improvement.
3. Check hierarchy, focus, wrapping, clipping, horizontal overflow, sticky actions, and non-color
   status cues. Inspect every target size rather than approving from a diff alone.
4. Only after that review, run
   `uv run pytest tests/visual -v --update-tui-snapshots` to replace the baselines.
5. Run `uv run pytest tests/visual -n 2 -v` again without the update flag.

Each `test_desk_<name>.py` lists its pictures in `PICTURES` and checks them with `check_picture`
from `tests/support/pictures.py`. `test_desk_pictures.py` reports a picture that is missing,
listed twice or listed nowhere. The usual sizes are `116x34`, the smallest window that shows the
app, `120x36` and `160x45`.

Page counts, run results and folder names are made up, so that a change of the printed pages does
not change a picture. `check_picture` also fails when a picture shows the test passphrase.
