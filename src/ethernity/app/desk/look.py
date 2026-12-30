"""The colours of the desk, as one Textual theme, and that theme made from a few other colours."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from math import dist

from rich.color import Color as RichColor
from rich.segment import Segment
from rich.style import Style
from textual.color import Color, Lab, lab_to_rgb, rgb_to_lab
from textual.constants import DIM_FACTOR
from textual.filter import LineFilter
from textual.theme import Theme

from ethernity.app.desk.palettes import Palette

# Names that only our own stylesheets use. The app also offers them as defaults, so that the
# stylesheets still load when Textual runs with one of its built-in themes.
OWN_COLOURS = {
    "slab-lit": "#1A1E2A",
    "raised": "#232838",
    "raised-quiet": "#1E222F",
    "line": "#2E3448",
    "muted": "#9BA1B8",
    "dim": "#7A819B",
    "ink": "#1D1F27",
    # Fainter words on the accent, and an accent that is not the one with the focus.
    "ink-quiet": "#1D1F27 80%",
    "accent-quiet": "#8FA8FF 60%",
    "doc-backup": "#8FA8FF",
    "doc-guide": "#74DDC0",
    "doc-sheet": "#F59AC6",
    "doc-key": "#BDA2FF",
    "doc-inventory": "#A9B0CC",
    # Words about a file. They are read on the lit row too, which is paler than a slab.
    "file-new": "#7FE0B2",
    "file-changed": "#8FA8FF",
    "paper": "#F2EFE8",
    "paper-ink": "#1D1F27",
    # What lies over a printed page that nobody has checked yet.
    "unchecked": "#1E222F",
    # The same for a small card, which has less to be seen by.
    "unchecked-card": "#0E1017",
    # What paper that waits, and paper that is not kept, fades towards on a light desk. On a dark
    # one it fades towards what is behind it.
    "unread": "transparent",
    "given-up": "transparent",
    # The help below a command.
    "help-ink": "transparent",
    "help-style": "dim not bold",
}
_USUAL_COLOURS = {
    **OWN_COLOURS,
    "accent": "#8FA8FF",
    "second": "#BDA2FF",
    "orange": "#FF9A6C",
    "red": "#FF6B86",
    "green": "#7FE0B2",
    "text": "#E9E7E1",
    "ground": "#0E1017",
    "surface": "#161922",
}
# No theme is called this in Textual. The name of a user's file never gets there.
CHOSEN_THEME = "ethernity-chosen"


def _theme(name: str, colours: Mapping[str, str], *, dark: bool = True, **more: str) -> Theme:
    """Give each colour of the desk its places in Textual. ``more`` are further variables."""

    accent, ink, text = colours["accent"], colours["ink"], colours["text"]
    ground, surface, raised = colours["ground"], colours["surface"], colours["raised"]
    muted, dim = colours["muted"], colours["dim"]
    return Theme(
        name=name,
        dark=dark,
        primary=accent,
        secondary=colours["second"],
        accent=accent,
        warning=colours["orange"],
        error=colours["red"],
        success=colours["green"],
        foreground=text,
        background=ground,
        surface=surface,
        panel=raised,
        variables={
            **{own: colours[own] for own in OWN_COLOURS},
            "border": accent,
            "border-blurred": surface,
            "block-cursor-foreground": ink,
            "block-cursor-background": accent,
            "block-cursor-text-style": "none",
            "block-cursor-blurred-foreground": text,
            "block-cursor-blurred-background": raised,
            "block-cursor-blurred-text-style": "none",
            "block-hover-background": colours["raised-quiet"],
            "footer-foreground": dim,
            "footer-background": ground,
            "footer-item-background": ground,
            "footer-key-foreground": text,
            "footer-key-background": ground,
            "footer-description-foreground": dim,
            "footer-description-background": ground,
            "input-cursor-foreground": ink,
            "input-cursor-background": accent,
            "input-selection-background": f"{accent} 35%",
            "button-foreground": text,
            "button-color-foreground": ink,
            "button-focus-text-style": "bold",
            "scrollbar": muted,
            "scrollbar-hover": text,
            "scrollbar-active": accent,
            "scrollbar-background": raised,
            "scrollbar-background-hover": raised,
            "scrollbar-background-active": raised,
            "scrollbar-corner-color": surface,
            "link-color": text,
            "link-style": "none",
            "link-background-hover": accent,
            **more,
        },
    )


DESK_THEME = _theme("ethernity-desk", _USUAL_COLOURS)

_WHITE, _BLACK = Color(255, 255, 255), Color(0, 0, 0)
# From here on two colours can be told apart at a glance.
_FAR_APART = 28
_YELLOW_HUE = 48 / 360


def theme_of(palette: Palette) -> Theme:
    """Make every colour of the desk from a few.

    The steps between the ground and the text are as large as in the usual look. A colour that is
    too close to what it lies on gets lighter or darker until it can be read.
    """

    ground = _own_ground(Color.parse(palette.background))
    end = _most_readable((_WHITE, _BLACK), (ground,))
    dark = end == _WHITE
    # Nothing can be read well on a middle grey.
    ground = _readable(ground, end, 9, towards=_BLACK if dark else _WHITE)
    text = _readable(Color.parse(palette.foreground), ground, 7, towards=end)

    def step(share: float) -> Color:
        return ground.blend(text, share)

    surface, lit, quiet, raised, line = map(step, (0.04, 0.075, 0.09, 0.12, 0.18))

    def shown(value: str | None, usual: str, ratio: float = 4.5) -> Color:
        return _readable(Color.parse(value or _USUAL_COLOURS[usual]), lit, ratio, towards=end)

    accent, red = shown(palette.accent, "accent"), shown(palette.red, "red")
    green = shown(palette.green, "green")
    oranges = [
        shown(colour.hex, "orange")
        for colour in _more_and_more_yellow(palette.orange or _USUAL_COLOURS["orange"])
    ]
    orange = next(
        (colour for colour in oranges if _distance(colour, red) >= _FAR_APART),
        max(oranges, key=lambda colour: _distance(colour, red)),
    )
    muted = raised.blend(text, 0.55)
    # A warning has some orange over its ground, in rebuild_panel.tcss and in run.tcss.
    for place in (raised, ground.blend(orange, 0.2), surface.blend(orange, 0.15)):
        muted = _readable(muted, place, 4.5, towards=end)
    dim = _readable(surface.blend(text, 0.42), lit, 4.2, towards=end)
    marks = (accent, red, orange, green, muted)
    ink = _most_readable((ground, text), marks)
    if _least_contrast(ink, marks) < 4.5:
        ink = _most_readable((ground, text, _BLACK, _WHITE), marks)
    ink = _still_seen_when_dim(ink, marks)
    colours = {
        "ground": ground,
        "text": text,
        "surface": surface,
        "slab-lit": lit,
        "raised": raised,
        "raised-quiet": quiet,
        "line": line,
        "muted": muted,
        "dim": dim,
        "accent": accent,
        "second": shown(palette.second, "second", 3),
        "red": red,
        "orange": orange,
        "green": green,
        "ink": ink,
        "ink-quiet": _first_readable((accent.blend(ink, n / 10) for n in (8, 9, 10)), accent, 4.5),
        "accent-quiet": _first_readable(
            (lit.blend(accent, n / 10) for n in range(6, 11)), ink, 3.4
        ),
        "doc-backup": shown(palette.blue, "doc-backup", 3),
        "doc-guide": shown(palette.cyan, "doc-guide", 3),
        "doc-sheet": shown(palette.magenta, "doc-sheet", 3),
        "doc-key": shown(palette.key, "doc-key", 3),
        "doc-inventory": muted,
        "file-new": _readable(green, raised, 4.5, towards=end),
        "file-changed": _readable(accent, raised, 4.5, towards=end),
        # On a light desk a page that is as pale as the ground would not be seen at all.
        "unchecked": quiet if dark else step(0.45),
        "unchecked-card": ground if dark else step(0.45),
    }
    if not dark:
        colours |= {"unread": Color.parse(_USUAL_COLOURS["paper-ink"]), "given-up": step(0.45)}
    return _theme(
        CHOSEN_THEME,
        {**_USUAL_COLOURS, **{name: colour.hex for name, colour in colours.items()}},
        dark=dark,
        **{
            "input-selection-background": f"{accent.hex} 20%",
            "screen-selection-background": accent.hex,
            "screen-selection-foreground": ink.hex,
            "help-ink": muted.hex,
            "help-style": "not bold",
            # What Textual writes into an empty field, and over what can't be chosen.
            "text-disabled": dim.hex,
        },
    )


def _own_ground(ground: Color) -> Color:
    """A see-through ground is found by its colour, so no page should have exactly the same one.

    Most pages are white with black print. The few designs with paper of another colour are left:
    a theme with exactly that colour as its ground would show the terminal through them.
    """

    return {_WHITE: Color(254, 254, 254), _BLACK: Color(1, 1, 1)}.get(ground, ground)


def _more_and_more_yellow(colour: str) -> Iterable[Color]:
    hue, saturation, lightness = Color.parse(colour).hsl
    if hue > 0.5:
        # A red on the other side of the circle, where violet is.
        hue -= 1
    for step in range(13):
        yield Color.from_hsl((hue + (_YELLOW_HUE - hue) * step / 12) % 1, saturation, lightness)


def _distance(one: Color, other: Color) -> float:
    return dist(rgb_to_lab(one), rgb_to_lab(other))


def contrast(one: Color, other: Color) -> float:
    """How well one can be read on the other, from 1 to 21, as the rules for the web count it."""

    def light(colour: Color) -> float:
        parts = [
            part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4
            for part in colour.normalized
        ]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

    low, high = sorted((light(one), light(other)))
    return (high + 0.05) / (low + 0.05)


def _least_contrast(colour: Color, others: Iterable[Color]) -> float:
    return min(contrast(colour, other) for other in others)


def _most_readable(colours: Iterable[Color], on: Iterable[Color]) -> Color:
    places = tuple(on)
    return max(colours, key=lambda colour: _least_contrast(colour, places))


def _first_readable(colours: Iterable[Color], on: Color, ratio: float) -> Color:
    """The first with this contrast, or else the last one."""

    tried = list(colours)
    return next((colour for colour in tried if contrast(colour, on) >= ratio), tried[-1])


def _still_seen_when_dim(ink: Color, marks: Sequence[Color]) -> Color:
    """The ink, or a stronger one. The key on a button is dim, but it must be seen."""

    towards = _most_readable((_WHITE, _BLACK), marks)
    shades = [ink, *_shades(ink, towards)]
    return next(
        (
            shade
            for shade in shades
            if all(contrast(mark.blend(shade, DIM_FACTOR), mark) >= 3 for mark in marks)
        ),
        shades[-1],
    )


def _readable(colour: Color, on: Color, ratio: float, *, towards: Color) -> Color:
    """The colour itself, or the closest lighter or darker one that has this contrast.

    ``towards`` is white or black.
    """

    return _first_readable((colour, *_shades(colour, towards)), on, ratio)


def _shades(colour: Color, towards: Color) -> Iterable[Color]:
    """The same colour lighter and lighter, or darker and darker, up to white or black."""

    start = rgb_to_lab(colour)
    way = rgb_to_lab(towards).L - start.L
    return (_with_lightness(start, start.L + way * step / 50) for step in range(1, 51))


def _with_lightness(colour: Lab, lightness: float) -> Color:
    """As strong a colour of the same hue as there is, so that a red is still a red."""

    shades = (
        lab_to_rgb(Lab(lightness, colour.a * strength / 20, colour.b * strength / 20))
        for strength in range(20, 0, -1)
    )
    grey = lab_to_rgb(Lab(lightness, 0, 0)).clamped
    return next((shade for shade in shades if shade == shade.clamped), grey)


_BLOCKS = " \u2580\u2584\u2588\u258c\u2590"
# The same picture with its two colours swapped.
_SWAPPED = str.maketrans(_BLOCKS, "\u2588\u2584\u2580 \u2590\u258c")
_NO_GROUND = Style(bgcolor="default")
_NOTHING = Style(color="default", bgcolor="default")


@dataclass(unsafe_hash=True)
class WithoutGround(LineFilter):
    """Leave the ground of the desk to the terminal, whose own background may be see-through.

    Textual keeps the lines that a filter has made, so two filters for one ground are equal.
    """

    ground: RichColor
    enabled: bool = True

    def apply(self, segments: list[Segment], background: Color) -> list[Segment]:
        return [self._leave_out(segment) for segment in segments]

    def _leave_out(self, segment: Segment) -> Segment:
        text, style, control = segment
        if style is None:
            return segment
        drawn_in_it = style.color == self.ground
        if style.bgcolor == self.ground:
            if drawn_in_it:
                # It could not be seen on the ground, and must not be seen on the terminal.
                return Segment(" " * segment.cell_length, style + _NOTHING, control)
            return Segment(text, style + _NO_GROUND, control)
        if drawn_in_it and text.strip() and not text.strip(_BLOCKS):
            # A block can't be left out, but what is around it can be drawn instead.
            around = style + Style(color=style.bgcolor) + _NO_GROUND
            return Segment(text.translate(_SWAPPED), around, control)
        return segment
