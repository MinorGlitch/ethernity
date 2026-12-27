# Themes

A theme changes the colors of the app, not what it prints. Choose one under **Settings**, which
`,` opens from the first screen, in the row **Theme**. The row **Background** below it can let the
background of your terminal show behind the app.

Both are also in the settings file, `config.toml`:

```toml
[ui]
theme = "nord"
see_through = false
```

The settings file is in `~/.config/ethernity` on macOS and Linux and in `%LOCALAPPDATA%\ethernity`
on Windows. If `XDG_CONFIG_HOME` is set, it is in the folder `ethernity` there.

## Ready-made themes

| In Settings | `theme` in the file | Look |
| --- | --- | --- |
| Ethernity | `ethernity` | The usual look, blue and purple on dark |
| Catppuccin | `catppuccin` | Dark |
| Catppuccin Latte | `catppuccin-latte` | Light |
| Gruvbox | `gruvbox` | Dark |
| Nord | `nord` | Dark |
| Tokyo Night | `tokyo-night` | Dark |
| like this terminal | `terminal` | The colors of your terminal |

Printed pages in the app look like paper in every theme. The PDFs never change with the theme.

## Like this terminal

With this theme the app asks the terminal for its colors when it starts, and leaves the background
to the terminal. If you choose it in Settings, its colors show from the next start on. The app
asks once per start, so it does not follow a terminal that changes its colors later.

Some terminals don't tell their colors, or not all of them. The app then says so and shows the
usual look.

Windows and the browser and desktop versions don't offer it: the app can't ask a terminal there. If
it is saved in the settings all the same, they show the usual look.

## See-through background

Set **Background** to "see-through", or `see_through = true` in the file, to leave the background
to the terminal. If your terminal is transparent or has a picture, that shows behind the app.
Panels and pages stay solid.

The words keep the colors of the theme. Use a dark theme on a dark terminal and a light one on a
light terminal, or they can be hard to read. The browser and desktop versions have no such row and
always use a solid background.

## Your own theme

Put a file called `NAME.toml` in the folder `themes` beside the settings file, for example
`~/.config/ethernity/themes/mine.toml`. It then appears in the row **Theme** the next time you open
Settings. In the settings file, write its name without `.toml`: `theme = "mine"`.

A full example:

```toml
background = "#1b1d1e"
foreground = "#e6e1d6"
red = "#e06c75"
orange = "#e5a05c"
green = "#98c379"
cyan = "#66c2b8"
blue = "#6fa8dc"
magenta = "#d28ac0"
accent = "#7fb4ca"
second = "#a992d6"
key = "#d9c27e"
```

Only `background` and `foreground` are required. Write each color as `#` and six hex digits; short
forms such as `#fff` and color names don't work. The keys belong at the top of the file, not under
a heading such as `[colors]`.

| Key | What it colors | If it is missing |
| --- | --- | --- |
| `background` | The background. It also decides whether the theme is dark or light | The file can't be used |
| `foreground` | Text. The grays and the panels are mixed from it and the background | The file can't be used |
| `red` | Errors | `color1` |
| `orange` | Warnings | `yellow`, then `color3` |
| `green` | What went well | `color2` |
| `cyan` | The recovery guide | `color6` |
| `blue` | The backup document | `color4` |
| `magenta` | Recovery sheets | `color5` |
| `accent` | The chosen row, main buttons and the start of the logo | `blue`, then `color4` |
| `second` | The end of the logo | `purple`, `magenta`, then `color5` |
| `key` | Signing key sheets | `yellow`, `purple`, then `color3` |

The last column names the keys that stand in, in the order they are tried. `color1` to `color6` are
the numbered colors of a terminal. If none of them is there either, the color of the usual look is
used. All other keys are ignored, so a file made for another program can work as it is.

The app makes a color lighter or darker when it could not be read on its background, so a color on
screen can differ from the one in the file. It also moves an orange that is too close to the red.

Some names don't work:

- A file named like a theme in the list above, such as `nord.toml` or `Nord.toml`, is not used or
  listed. The ready-made theme is used.
- A file whose name starts with a dot is not used or listed.

The app reads the file when it starts, and when you change the theme or the background in Settings.
After editing the file you are using, start the app again.

## When a theme can't be used

If the file is missing or has a mistake, the app shows the usual look and tells you why, for
example: "The theme mine can't be used: red must look like #1e1e2e." It does not use a part of the
file. Your settings stay as they are, so the theme is back once the file is right. Files over 16 KB
are refused too. A link to a file somewhere else works.

## Themes made by other tools

These tools can write a theme file whenever they change your colors. Create the folder `themes`
first. The new colors show the next time Ethernity starts.

The templates were filled in with sample colors and loaded in Ethernity. None of them was tested
with a real setup of the tool, so check the paths against the tool's own documentation.

### matugen

Copy [matugen.toml](themes/matugen.toml) to `~/.config/matugen/templates/ethernity.toml` and add
this to `~/.config/matugen/config.toml`. Then choose the theme `matugen`.

```toml
[templates.ethernity]
input_path = "~/.config/matugen/templates/ethernity.toml"
output_path = "~/.config/ethernity/themes/matugen.toml"
```

Not tested with a real matugen setup.

### pywal

Copy [pywal.toml](themes/pywal.toml) to `~/.config/wal/templates/ethernity.toml`. pywal writes the
result to `~/.cache/wal/ethernity.toml` each time it runs. After the first run, link it once and
choose the theme `pywal`:

```sh
ln -s ~/.cache/wal/ethernity.toml ~/.config/ethernity/themes/pywal.toml
```

Not tested with a real pywal setup.

### wallust

For wallust 3, copy [wallust.toml](themes/wallust.toml) to
`~/.config/wallust/templates/ethernity.toml` and add this to `~/.config/wallust/wallust.toml`. If
the file already has a `[templates]` table, add only the second line to it. Then choose the theme
`wallust`.

```toml
[templates]
ethernity = { template = "ethernity.toml", target = "~/.config/ethernity/themes/wallust.toml" }
```

Not tested with a real wallust setup.

### Omarchy

Omarchy needs no template. The `colors.toml` of an Omarchy theme should already have names that
Ethernity reads, like these:

```toml
accent = "#7aa2f7"
foreground = "#a9b1d6"
background = "#1a1b26"
color1 = "#f7768e"
color2 = "#9ece6a"
color3 = "#e0af68"
color4 = "#7aa2f7"
color5 = "#ad8ee6"
color6 = "#449dab"
```

Link the file of the current theme, then choose the theme `omarchy`. Check first that the file is
at this path on your system:

```sh
ln -s ~/.config/omarchy/current/theme/colors.toml ~/.config/ethernity/themes/omarchy.toml
```

Not tested with a real Omarchy setup. The names and the path above are not checked either.
