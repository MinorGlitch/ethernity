"""Export the application icons, the tray animation and the README logo.

Run with: uv run python scripts/build_icons.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from ethernity.app.desk.pictures.dots import LOGO_CELLS, Cell, cells_of, logo_moment

ROOT = Path(__file__).resolve().parents[1]
IMAGES = ROOT / "images"
ICONS = ROOT / "src/ethernity/resources/icons"

# The logo blurs below 48 pixels, so smaller icons use this simpler loop.
SMALL_LOGO = """\
..###....##...
.##.##..##..#.
##...##.#.....
##....##....##
##....###...##
.##.##..##.#..
..###....##...
""".splitlines()
SMALL_CELLS = cells_of(SMALL_LOGO)

DARK_PAGE = {"start": "#8FA8FF", "end": "#BDA2FF", "deep": "#3F50C8", "light": "#F6F3EC"}
LIGHT_PAGE = {"start": "#4A62E8", "end": "#8B5BE8", "deep": "#2330A0", "light": "#C9D2FF"}
TILE_START, TILE_END = "#4A62E8", "#8B5BE8"
CREAM = "#F6F3EC"
CREAM_TONES = ("#C3C6F6", CREAM, "#FFFFFF")

APP_SIZE = 1024
APP_MARGIN = 32
APP_RADIUS = 208
APP_CELL = 20
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)

README_FRAMES = 36
README_FRAME_MS = 50
README_GRID = (54, 23)
README_ORIGIN = (4, 3)
README_CELL = 12
# The tray shows a new frame every 80 ms, which keeps the README's 1.8-second cycle.
TRAY_FRAMES = 22
# Four times the 22-pixel macOS menu bar icon.
TRAY_SIZE = 88
TRAY_CELL = 2
TRAY_ORIGIN = (5, 27)

Cells = dict[Cell, str]


def mix(start: str, end: str, amount: float) -> str:
    pairs = zip(bytes.fromhex(start[1:]), bytes.fromhex(end[1:]), strict=True)
    return "#" + bytes(round(a * (1 - amount) + b * amount) for a, b in pairs).hex()


def rgba(color: str) -> tuple[int, ...]:
    return (*bytes.fromhex(color[1:]), 255)


def page_color(x: int, palette: dict[str, str]) -> str:
    return mix(palette["start"], palette["end"], min(41, max(0, x)) / 41)


def tone_color(x: int, tone: int, palette: dict[str, str] | None) -> str:
    """Pick one of three flat tones. Without a palette, use the app icon's cream tones."""
    if palette is None:
        return CREAM_TONES[tone]
    color = page_color(x, palette)
    return (mix(color, palette["deep"], 0.32), color, mix(color, palette["light"], 0.5))[tone]


def animation_frame(phase: float, palette: dict[str, str] | None) -> Cells:
    """Colour one moment of the repeating cycle, with phase running from 0 to 1."""
    return {(x, y): tone_color(x, tone, palette) for (x, y), tone in logo_moment(phase).items()}


def tile(size: int, margin: int, radius: float) -> Image.Image:
    mask = Image.new("L", (size * 4, size * 4))
    ImageDraw.Draw(mask).rounded_rectangle(
        (margin * 4, margin * 4, (size - margin) * 4 - 1, (size - margin) * 4 - 1),
        radius * 4,
        fill=255,
    )
    image = Image.new("RGBA", (size, size))
    image.putdata(
        [
            rgba(mix(TILE_START, TILE_END, (x + y) / (2 * size)))
            for y in range(size)
            for x in range(size)
        ]
    )
    image.putalpha(mask.resize((size, size), Image.Resampling.LANCZOS))
    return image


def draw_cells(image: Image.Image, cells: Cells, origin: Cell, size: int) -> None:
    draw = ImageDraw.Draw(image)
    for (x, y), color in cells.items():
        left, top = origin[0] + x * size, origin[1] + y * size
        draw.rectangle((left, top, left + size - 1, top + size - 1), fill=rgba(color))


def draw_logo(image: Image.Image, cells: set[Cell], size: int) -> Image.Image:
    width, height = (max(cell[axis] for cell in cells) + 1 for axis in (0, 1))
    origin = ((image.width - width * size) // 2, (image.height - height * size) // 2)
    draw_cells(image, dict.fromkeys(cells, CREAM), origin, size)
    return image


def app_icon(size: int) -> Image.Image:
    """Draw an icon for its exact size, keeping logo squares on whole pixels when small."""
    if size == APP_SIZE:
        return draw_logo(tile(size, APP_MARGIN, APP_RADIUS), LOGO_CELLS, APP_CELL)
    if size == 24:
        return app_icon_small(96).resize((24, 24), Image.Resampling.LANCZOS)
    if size < 48:
        return app_icon_small(size)
    if size == 48:
        return draw_logo(tile(size, 0, size * 0.21), LOGO_CELLS, 1)
    return app_icon(APP_SIZE).resize((size, size), Image.Resampling.LANCZOS)


def app_icon_small(size: int) -> Image.Image:
    return draw_logo(tile(size, 0, size * 0.21), SMALL_CELLS, size // 16)


def tray_frame(phase: float) -> Image.Image:
    image = tile(TRAY_SIZE, 0, 19)
    outline = image.getchannel("A")
    # Keep swells off the left edge of the tile. Squares leave through the right edge.
    cells = {cell: color for cell, color in animation_frame(phase, None).items() if cell[0] >= 0}
    draw_cells(image, cells, TRAY_ORIGIN, TRAY_CELL)
    image.putalpha(outline)
    return image


def app_svg() -> str:
    size, radius = APP_SIZE - 2 * APP_MARGIN, APP_RADIUS
    left, top = (APP_SIZE - 42 * APP_CELL) // 2, (APP_SIZE - 17 * APP_CELL) // 2
    squares = "".join(f"M{x} {y}h1v1h-1z" for x, y in sorted(LOGO_CELLS, key=lambda c: c[::-1]))
    return f"""\
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {APP_SIZE} {APP_SIZE}">
  <title>Ethernity pixel infinity</title>
  <defs>
    <linearGradient id="tile" x1="0" y1="0" x2="1" y2="1">
      <stop stop-color="{TILE_START}" />
      <stop offset="1" stop-color="{TILE_END}" />
    </linearGradient>
  </defs>
  <rect x="{APP_MARGIN}" y="{APP_MARGIN}" width="{size}" height="{size}" rx="{radius}" \
fill="url(#tile)" />
  <path transform="translate({left} {top}) scale({APP_CELL})" fill="{CREAM}" \
shape-rendering="crispEdges" d="{squares}" />
</svg>
"""


def readme_logo(palette: dict[str, str]) -> list[Image.Image]:
    size = (README_GRID[0] * README_CELL, README_GRID[1] * README_CELL)
    origin = (README_ORIGIN[0] * README_CELL, README_ORIGIN[1] * README_CELL)
    frames = []
    for index in range(README_FRAMES):
        image = Image.new("RGBA", size)
        draw_cells(image, animation_frame(index / README_FRAMES, palette), origin, README_CELL)
        frames.append(image)
    return frames


def main() -> None:
    ICONS.mkdir(parents=True, exist_ok=True)
    (IMAGES / "ethernity-app.svg").write_text(app_svg(), encoding="utf-8")
    app_icon(APP_SIZE).save(ICONS / "app.png")
    app_icon(32).save(ICONS / "small.png")

    icons = [app_icon(size) for size in ICO_SIZES]
    icons[-1].save(
        IMAGES / "ethernity.ico",
        sizes=[(size, size) for size in ICO_SIZES],
        append_images=icons[:-1],
    )

    activity = Image.new("RGBA", (TRAY_SIZE * TRAY_FRAMES, TRAY_SIZE))
    for index in range(TRAY_FRAMES):
        activity.paste(tray_frame(index / TRAY_FRAMES), (TRAY_SIZE * index, 0))
    activity.save(ICONS / "activity.png", optimize=True)

    for name, palette in (("dark", DARK_PAGE), ("light", LIGHT_PAGE)):
        first, *rest = readme_logo(palette)
        first.save(
            IMAGES / "readme" / f"logo-{name}.png",
            save_all=True,
            append_images=rest,
            duration=README_FRAME_MS,
            loop=0,
            disposal=0,
            blend=0,
            optimize=True,
        )


if __name__ == "__main__":
    main()
