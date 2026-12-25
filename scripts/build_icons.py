"""Export the application icons, the tray animation and the README logo.

Run with: uv run python scripts/build_icons.py
"""

from __future__ import annotations

import heapq
import math
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
IMAGES = ROOT / "images"
ICONS = ROOT / "src/ethernity/resources/icons"

# The same drawing as the Home screen logo in src/ethernity/app/desk/pictures.py.
LOGO = """\
.......#####..................##..##......
.....##########..........###..##..##......
...##############......#####..##..##......
..################....#######.............
.######......######..######...###.##..##..
.#####........#####.######....###.##..##..
#####...........##.######.........##..##..
#####.............#####...................
####.............#####.............###.###
####............######.#...........###.###
#####..........######.###..........###.###
#####.........######.#####......##........
.#####.......######..######.....##..##....
..################....############..##....
...##############......#########..........
....###########..........#######.##.......
......######................####..#.......
"""
# The logo blurs below 48 pixels, so smaller icons use this simpler loop.
SMALL_LOGO = """\
..###....##...
.##.##..##..#.
##...##.#.....
##....##....##
##....###...##
.##.##..##.#..
..###....##...
"""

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

SWELL_LENGTH = 21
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

Cell = tuple[int, int]
Cells = dict[Cell, str]
SIDES = ((1, 0), (-1, 0), (0, 1), (0, -1))
AROUND = tuple((x, y) for x in (-1, 0, 1) for y in (-1, 0, 1) if x or y)


def cells_of(drawing: str) -> set[Cell]:
    return {
        (x, y)
        for y, row in enumerate(drawing.splitlines())
        for x, dot in enumerate(row)
        if dot == "#"
    }


def mix(start: str, end: str, amount: float) -> str:
    pairs = zip(bytes.fromhex(start[1:]), bytes.fromhex(end[1:]), strict=True)
    return "#" + bytes(round(a * (1 - amount) + b * amount) for a, b in pairs).hex()


def rgba(color: str) -> tuple[int, ...]:
    return (*bytes.fromhex(color[1:]), 255)


def spread(cells: set[Cell], start: Cell, distance: float) -> dict[Cell, float]:
    """Measure how far along the strand each connected cell is from the start."""
    distances = {start: distance}
    queue = [(distance, start)]
    while queue:
        travelled, (x, y) = heapq.heappop(queue)
        if travelled > distances[x, y]:
            continue
        for dx, dy in AROUND:
            cell = (x + dx, y + dy)
            corner = dx and dy and (x + dx, y) not in cells and (x, y + dy) not in cells
            if cell not in cells or corner:
                continue
            reached = travelled + (1.41 if dx and dy else 1)
            if reached < distances.get(cell, math.inf):
                distances[cell] = reached
                heapq.heappush(queue, (reached, cell))
    return distances


def strand_distances(cells: set[Cell]) -> dict[Cell, float]:
    """Follow the loop from its left end, continuing where it ducks under the crossing."""
    over = spread(cells, (0, 8), 0)
    under_start = min(
        (cell for cell in cells - set(over) if 22 <= cell[0] <= 25), key=lambda cell: cell[::-1]
    )
    raw = over | spread(cells - set(over), under_start, over[17, 6] + 7)

    smoothed = {}
    for x, y in raw:
        nearby = [
            raw[x + dx, y + dy]
            for dx in range(-3, 4)
            for dy in range(-3, 4)
            if dx * dx + dy * dy < 11
            and (x + dx, y + dy) in raw
            and abs(raw[x + dx, y + dy] - raw[x, y]) < 6
        ]
        smoothed[x, y] = sum(nearby) / len(nearby)
    return smoothed


def rim_distances(strand: dict[Cell, float]) -> dict[Cell, float]:
    """Find the empty cells a swell can grow into, leaving the gaps at the crossing open."""
    rim = {}
    for x in range(-1, 32):
        for y in range(-1, 18):
            if (x, y) in LOGO_CELLS:
                continue
            touching = [strand[x + dx, y + dy] for dx, dy in SIDES if (x + dx, y + dy) in strand]
            nearby = [
                strand[x + dx, y + dy]
                for dx in range(-2, 3)
                for dy in range(-2, 3)
                if (x + dx, y + dy) in strand
            ]
            if touching and max(nearby) - min(nearby) < 9:
                rim[x, y] = sum(touching) / len(touching)
    return rim


def loose_squares(cells: set[Cell]) -> list[set[Cell]]:
    remaining = set(cells)
    squares = []
    while remaining:
        stack = [remaining.pop()]
        square = set(stack)
        while stack:
            x, y = stack.pop()
            touching = {(x + dx, y + dy) for dx, dy in SIDES} & remaining
            remaining -= touching
            square |= touching
            stack.extend(touching)
        squares.append(square)
    return sorted(squares, key=min)


LOGO_CELLS = cells_of(LOGO)
SMALL_CELLS = cells_of(SMALL_LOGO)
STRAND = strand_distances(LOGO_CELLS)
RIM = rim_distances(STRAND)
LOOSE = loose_squares(LOGO_CELLS - set(STRAND))


def page_color(x: int, palette: dict[str, str]) -> str:
    return mix(palette["start"], palette["end"], min(41, max(0, x)) / 41)


def swell_color(x: int, swell: float, palette: dict[str, str] | None) -> str:
    """Pick one of three flat tones. Without a palette, use the app icon's cream tones."""
    tone = 0 if swell < 0.22 else 1 if swell < 0.84 else 2
    if palette is None:
        return CREAM_TONES[tone]
    color = page_color(x, palette)
    return (mix(color, palette["deep"], 0.32), color, mix(color, palette["light"], 0.5))[tone]


def moving_square(
    square: set[Cell], progress: float, palette: dict[str, str] | None
) -> dict[Cell, str]:
    """Move a square from the open end to its place (0 to 1), then away while shrinking (to 2)."""
    left, top = min(x for x, _ in square), min(y for _, y in square)
    width = max(x for x, _ in square) - left + 1
    height = max(y for _, y in square) - top + 1
    middle = sum(y for _, y in square) / len(square)

    if progress < 1:
        start_x, start_y = (23, 3) if middle < 8 else (25, 13)
        x, y = start_x + (left - start_x) * progress, start_y + (top - start_y) * progress
        scale = 1.0
    else:
        away = progress - 1
        x, y = left + 10 * away, top + (middle - 8) * 0.45 * away
        scale = 1 - away * away
    if scale < 0.08:
        return {}

    swell = 1 if progress < 0.35 else 0.5
    return {
        (round(x) + dx, round(y) + dy): swell_color(round(x) + dx, swell, palette)
        for dx in range(max(1, math.ceil(width * scale - 0.2)))
        for dy in range(max(1, math.ceil(height * scale - 0.2)))
    }


def animation_frame(phase: float, palette: dict[str, str] | None) -> Cells:
    """Draw one moment of the repeating cycle, with phase running from 0 to 1."""
    frame: Cells = {}
    for index, square in enumerate(LOOSE):
        progress = (phase + index * 0.618) % 1
        frame |= moving_square(square, progress + 1, palette)
        frame |= moving_square(square, progress, palette)

    for cells, threshold in ((STRAND, -1), (RIM, 0.7)):
        for (x, y), distance in cells.items():
            swell = 0.5 + 0.5 * math.cos(2 * math.pi * (distance / SWELL_LENGTH - phase))
            if swell > threshold:
                frame[x, y] = swell_color(x, swell, palette)
    return frame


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
