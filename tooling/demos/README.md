# README media

## Backup demo

`images/readme/backup_flow.gif` is a 29-second recording of the real terminal app with synthetic
files. It marks four files, looks through the page designs, creates the PDFs, and tests that they
open the backup. The film never leaves the app: only camera moves, shorter processing waits, and
a fade at the loop are added. `images/readme/terminal_app_preview.png` is a still from the same
recording. The scripts that made it are not in the repository yet.

## Other README pictures

All of these come from the real app, its PDFs and its recovery kit, with synthetic files:

- `images/readme/restore.gif`: restoring with recovery sheets 1 and 3. The wait while the backup
  unlocks is shortened.
- `images/readme/themes.gif`: the home screen in each theme, for one round of the logo. The last one is
  a theme file with the see-through background, in a transparent terminal over a drawn wallpaper.
- `images/readme/add_files.png`: the app before it prints an update.
- `images/readme/recovery_kit.png`: the recovery kit in a browser after a restore.
- `images/readme/page_*.png`: a backup page, a recovery guide page and a recovery sheet.
- `images/readme/design_*.png`: a backup page in each of the five designs.

Replace them when the screens or page designs they show change.

### Earlier VHS demo

The scripts here make the previous, longer demo, which ends with a preview of the PDFs. Do not
copy its output over the README files above.

The demo runs the real terminal app through a [VHS](https://github.com/charmbracelet/vhs)
tape. It selects two synthetic files, keeps the default two-of-three recovery setup,
creates the PDFs, and runs the app's recovery check. The recording has no caption overlays;
pauses give viewers time to read each step. The terminal is 112 columns by 36 rows so the app
uses its desktop layout and full-height controls. The final six seconds show the encrypted
backup and all three recovery sheets from that run. The walkthrough takes about one minute.

### Record

Install VHS 0.12.1 or newer, `ttyd`, and FFmpeg. On macOS, `brew install vhs`
installs all three. Use the repository's Python environment with its locked dependencies.

From the repository root:

```sh
uv run python tooling/demos/record_backup.py
```

The recording uses a temporary folder, synthetic files, and a separate configuration.
It does not load your Ethernity settings or personal files. The runner restores the
generated backup through the CLI using exactly two recovery sheets and compares both
recovered files byte for byte. It rejects recordings that lack the UI's successful
recovery check or contain the operator's home directory.

Outputs are saved in `build/readme-demo/`:

- `backup_flow.gif` and `backup_flow.mp4`: the complete demo.
- `terminal_app_preview.png`: a static view of the recovery options.
- `ending.png` and `checked.png`: page previews and the successful recovery check.
- `terminal.ascii` and `verification.json`: text for review and verification results.

VHS uses Menlo, with DejaVu Sans Mono and the system monospace font as fallbacks.
The final frame uses the repository's Public Sans fonts. Processing waits are shortened;
the animation is an overview, not a timing benchmark. It checks generated PDFs, not
physical prints or camera scans.

Keep the video and verification intermediates in the ignored build directory.
Edit `backup.tape` for navigation and pacing; edit `record_backup.py` for sample files
and the final PDF preview. No application code or test fixtures are changed by recording.

## Logo

The README opens with the terminal app's pixel-art infinity loop. A `<picture>` element selects
`images/readme/logo-dark.png` for dark themes and `images/readme/logo-light.png` otherwise.
Both are transparent animated PNG files, 648 by 276 pixels, displayed at 324 by 138. Squares
stream off the open side of the loop in a 1.8-second cycle of 36 frames.

`scripts/build_icons.py` exports both, together with the desktop icons and tray animation:

```sh
uv run python scripts/build_icons.py
```

### Earlier paper logo

`images/ethernity-animated.png` is the previous README logo: a transparent, 640 by 338 pixel
animated PNG. The paper assembles into the infinity mark, holds, and folds away over ten seconds.
The first and last frames are blank. `images/ethernity-logo.svg` is its static counterpart.

The renderer draws at four times the output resolution, then downsamples with alpha-aware
filtering. Animated PNG preserves the partially transparent edge pixels; GIF would discard
them and leave jagged edges.

To rebuild, install the kit's Node dependencies and Playwright Chromium, plus FFmpeg
on your PATH. From the repository root:

```sh
node tooling/demos/render_logo.mjs
```

Inspect `build/readme-logo/paper-assembly/ribbon.png` on light and dark backgrounds, then
copy the reviewed output:

```sh
cp build/readme-logo/paper-assembly/ribbon.png images/ethernity-animated.png
```

Frames and intermediate files stay in the ignored build directory.
