# TUI visual regression tests

The visual tests follow Textual's [testing guidance](https://textual.textualize.io/guide/testing/)
and use its built-in `App.run_test()` and `App.export_screenshot()` APIs to render exact SVG
screenshots at fixed terminal sizes. The normal test run compares those renders against reviewed
files in `snapshots/`. The harness forces truecolor independently of the invoking terminal and
normalizes Rich's generated SVG IDs so local and CI renders remain comparable. UI interactions
use the driver in `tests/support/desk.py`. Animations are off, and a picture is taken once the
workers have finished and the screen has stopped changing.

## Review workflow

1. Run `uv run pytest tests/visual -n 2 -v`.
2. On a mismatch, open the reported `*.received.svg` next to its reviewed baseline and compare the
   complete terminal at the target size. A changed snapshot is not automatically an improvement.
3. Check hierarchy, focus, wrapping, clipping, horizontal overflow, sticky actions, and non-color
   status cues. Inspect every target size rather than approving from a diff alone.
4. Approve only the files you reviewed. In `tests/visual/snapshots/`, replace each approved
   baseline with the exact generated file, for example
   `mv desk-home-120x36.received.svg desk-home-120x36.svg`.
5. Run `uv run pytest tests/visual -n 2 -v` again to confirm the approved files match.

Each module in `scenes/` lists its `SCENES`. Open a scene at its first size and call
`scene.capture(desk)` to check the remaining sizes by resizing the mounted app. Give each
size its own scene when the initial layout or the setup steps depend on the terminal size.
For successive states at the same set of sizes, list the later names in `then`, return to
the initial size before continuing and append one capture per state in that order. The
runner checks that every approved file belongs to exactly one scene. To select a scene
by name, run `uv run pytest tests/visual -k desk-home`. The usual sizes are 116x34, 120x36
and 160x45.

Page counts, run results and folder names are made up, so that a change of the printed pages does
not change a picture. `check_scene` also fails when a picture shows the test passphrase.
