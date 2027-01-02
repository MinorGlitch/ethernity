# Ethernity icons

The icons and the README logo use the Home screen's pixel-art infinity loop.
`scripts/build_icons.py` holds the drawing and exports every file:

- `ethernity-app.svg`: vector copy of the desktop icon, a cream loop on a blue to purple tile.
- `src/ethernity/resources/icons/app.png`: 1024-pixel desktop icon.
- `src/ethernity/resources/icons/small.png`: 32-pixel icon for browser tabs and the idle tray.
- `src/ethernity/resources/icons/activity.png`: 22 frames at 88 pixels, for the active-task icon.
- `ethernity.ico`: Windows Setup icon, with sizes from 16 through 256 pixels.
- `readme/logo-dark.png` and `readme/logo-light.png`: animated README logos.

The logo's squares blur together below 48 pixels, so smaller icons use a simpler 14 by 7 loop.

The tray animation is the README animation on the app tile: swells run along the loop and squares
stream off its open side. It shows a new frame every 80 milliseconds, and only during an active
task in the desktop app; otherwise the tray shows `small.png`.

Run from the repository root:

```sh
uv run python scripts/build_icons.py
```

PyInstaller converts `app.png` to native icon formats while packaging.

`ethernity-mark.svg`, `ethernity-logo.svg` and `ethernity-animated.png` are the earlier folded-paper
logo and are no longer used. See the [README media guide](../tooling/demos/README.md#logo).
