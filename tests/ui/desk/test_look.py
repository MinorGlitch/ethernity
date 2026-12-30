"""The colours of the desk: the usual look, and the one that is made from a few colours."""

from collections.abc import Mapping
from itertools import product
from pathlib import Path

import pytest
from rich.color import Color as RichColor
from rich.segment import Segment
from rich.style import Style
from textual.color import Color
from textual.constants import DIM_FACTOR
from textual.strip import Strip
from textual.theme import Theme

from ethernity.app.desk import palettes
from ethernity.app.desk.look import (
    DESK_THEME,
    OWN_COLOURS,
    WithoutGround,
    contrast,
    theme_of,
)
from ethernity.app.desk.palettes import Palette

# Written out here so that no change of the code can move the look that everybody knows.
USUAL_LOOK = {
    "name": "ethernity-desk",
    "primary": "#8FA8FF",
    "secondary": "#BDA2FF",
    "warning": "#FF9A6C",
    "error": "#FF6B86",
    "success": "#7FE0B2",
    "accent": "#8FA8FF",
    "foreground": "#E9E7E1",
    "background": "#0E1017",
    "surface": "#161922",
    "panel": "#232838",
    "boost": None,
    "dark": True,
    "luminosity_spread": 0.15,
    "text_alpha": 0.95,
    "ansi": False,
}
USUAL_VARIABLES = {
    "slab-lit": "#1A1E2A",
    "raised": "#232838",
    "raised-quiet": "#1E222F",
    "line": "#2E3448",
    "muted": "#9BA1B8",
    "dim": "#7A819B",
    "ink": "#1D1F27",
    "ink-quiet": "#1D1F27 80%",
    "accent-quiet": "#8FA8FF 60%",
    "unchecked": "#1E222F",
    "unchecked-card": "#0E1017",
    "unread": "transparent",
    "given-up": "transparent",
    "help-ink": "transparent",
    "help-style": "dim not bold",
    "doc-backup": "#8FA8FF",
    "doc-guide": "#74DDC0",
    "doc-sheet": "#F59AC6",
    "doc-key": "#BDA2FF",
    "doc-inventory": "#A9B0CC",
    "file-new": "#7FE0B2",
    "file-changed": "#8FA8FF",
    "paper": "#F2EFE8",
    "paper-ink": "#1D1F27",
    "border": "#8FA8FF",
    "border-blurred": "#161922",
    "block-cursor-foreground": "#1D1F27",
    "block-cursor-background": "#8FA8FF",
    "block-cursor-text-style": "none",
    "block-cursor-blurred-foreground": "#E9E7E1",
    "block-cursor-blurred-background": "#232838",
    "block-cursor-blurred-text-style": "none",
    "block-hover-background": "#1E222F",
    "footer-foreground": "#7A819B",
    "footer-background": "#0E1017",
    "footer-item-background": "#0E1017",
    "footer-key-foreground": "#E9E7E1",
    "footer-key-background": "#0E1017",
    "footer-description-foreground": "#7A819B",
    "footer-description-background": "#0E1017",
    "input-cursor-foreground": "#1D1F27",
    "input-cursor-background": "#8FA8FF",
    "input-selection-background": "#8FA8FF 35%",
    "button-foreground": "#E9E7E1",
    "button-color-foreground": "#1D1F27",
    "button-focus-text-style": "bold",
    "scrollbar": "#9BA1B8",
    "scrollbar-hover": "#E9E7E1",
    "scrollbar-active": "#8FA8FF",
    "scrollbar-background": "#232838",
    "scrollbar-background-hover": "#232838",
    "scrollbar-background-active": "#232838",
    "scrollbar-corner-color": "#161922",
    "link-color": "#E9E7E1",
    "link-style": "none",
    "link-background-hover": "#8FA8FF",
}


def test_the_usual_look_is_as_it_always_was() -> None:
    given = {name: getattr(DESK_THEME, name) for name in USUAL_LOOK}

    assert given == USUAL_LOOK
    assert {key: DESK_THEME.variables[key] for key in USUAL_VARIABLES} == USUAL_VARIABLES
    # Every variable is written out above.
    assert DESK_THEME.variables.keys() == USUAL_VARIABLES.keys()
    assert OWN_COLOURS.items() <= DESK_THEME.variables.items()


READY_MADE = {name: palettes.find(name, Path("unused")) for name in palettes.READY_MADE}
# What people might really do, and what nobody should.
_GREYS = ("#000000", "#101010", "#555555", "#777777", "#808080", "#aaaaaa", "#ffffff")
AWKWARD = {
    **{f"{ground} and {text}": Palette(ground, text) for ground, text in product(_GREYS, _GREYS)},
    "all red": Palette(*["#ff0000"] * len(Palette._fields)),
    "all the ground": Palette(*["#1e1e2e"] * len(Palette._fields)),
    "bright on green": Palette("#00ff00", "#ffff00", red="#00ff00", accent="#ff00ff"),
    "dark accent, pale marks": Palette(
        "#202020", "#eeeeee", accent="#000060", red="#ffe0e0", green="#103010", orange="#ffffe0"
    ),
}
# What is written on what, and how well it has to be read at least.
_WRITTEN = [
    *(("foreground", ground, 4.5) for ground in ("background", "surface", "slab-lit", "raised")),
    *(("ink", ground, 4.5) for ground in ("accent", "warning", "success", "error", "muted")),
    *((mark, "slab-lit", 4.5) for mark in ("accent", "warning", "success", "error", "muted")),
    *(
        (words, ground, 4.5)
        for words in ("file-new", "file-changed")
        for ground in ("surface", "slab-lit", "raised-quiet", "raised")
    ),
    ("ink-quiet", "accent", 4.5),
    ("ink", "accent-quiet", 3.4),
    ("muted", "raised", 4.5),
    ("dim", "slab-lit", 4.2),
    ("dim", "line", 2.9),
    *((f"doc-{kind}", "slab-lit", 3) for kind in ("backup", "guide", "sheet", "key", "inventory")),
]


def _colours(theme: Theme) -> Mapping[str, str]:
    return theme.to_color_system().generate() | theme.variables


@pytest.mark.parametrize("name", [*READY_MADE, *AWKWARD])
def test_everything_can_be_read_in_every_theme(name: str) -> None:
    colours = _colours(theme_of({**READY_MADE, **AWKWARD}[name]))

    faint = {
        (words, ground): round(found, 1)
        for words, ground, needed in _WRITTEN
        if (found := contrast(Color.parse(colours[words]), Color.parse(colours[ground]))) < needed
    }
    assert faint == {}


@pytest.mark.parametrize("name", [*READY_MADE, *AWKWARD])
def test_quiet_words_can_be_read_on_the_ground_of_a_warning(name: str) -> None:
    theme = theme_of({**READY_MADE, **AWKWARD}[name])
    muted, orange = Color.parse(theme.variables["muted"]), Color.parse(theme.warning or "")

    # As in rebuild_panel.tcss and in run.tcss.
    for ground, share in ((theme.background, 0.2), (theme.surface, 0.15)):
        assert contrast(muted, Color.parse(ground or "").blend(orange, share)) >= 4.5


@pytest.mark.parametrize("name", READY_MADE)
def test_the_quiet_key_on_a_button_can_be_seen(name: str) -> None:
    theme = theme_of(READY_MADE[name])
    ink = Color.parse(theme.variables["ink"])

    for colour in (theme.accent, theme.success, theme.warning, theme.error):
        fill = Color.parse(colour or "")
        assert contrast(fill.blend(ink, DIM_FACTOR), fill) >= 3


@pytest.mark.parametrize("name", READY_MADE)
def test_a_ready_made_theme_keeps_its_own_colours(name: str) -> None:
    palette, theme = READY_MADE[name], theme_of(READY_MADE[name])

    assert theme.background == palette.background.upper()
    assert theme.dark == (name != "catppuccin-latte")
    # Paper is paper on every desk.
    assert (theme.variables["paper"], theme.variables["paper-ink"]) == ("#F2EFE8", "#1D1F27")
    shared = {"none", "bold", "transparent", "#F2EFE8", "#1D1F27"}
    usual = set(USUAL_VARIABLES.values()) - shared
    assert not usual & set(theme.variables.values())


@pytest.mark.parametrize("name", READY_MADE)
def test_red_orange_and_green_are_told_apart(name: str) -> None:
    theme = theme_of(READY_MADE[name])
    red, orange, green = (_hue(colour) for colour in (theme.error, theme.warning, theme.success))

    # Red lies at 0 on the circle of colours, orange before yellow, and green after it.
    assert -30 < red < 15
    assert 18 < orange < 50 and orange - red > 17
    assert green > 60


def _hue(colour: str | None) -> float:
    hue = Color.parse(colour or "").hsl.h * 360
    return hue if hue < 180 else hue - 360


def test_a_colour_that_is_missing_is_the_usual_one() -> None:
    theme = theme_of(Palette("#0e1017", "#e9e7e1"))

    assert (theme.primary, theme.warning, theme.error, theme.success) == (
        DESK_THEME.primary,
        DESK_THEME.warning,
        DESK_THEME.error,
        DESK_THEME.success,
    )
    assert theme.variables["doc-guide"] == OWN_COLOURS["doc-guide"]


def test_an_unchecked_page_can_be_seen_on_a_light_desk() -> None:
    theme = theme_of(READY_MADE["catppuccin-latte"])
    ground, white = Color.parse(theme.background), Color(255, 255, 255)
    not_drawn = Color.parse(theme.variables["unchecked"])
    drawn = not_drawn.blend(white, 0.3)

    assert contrast(not_drawn, ground) > contrast(drawn, ground) > 1.4
    assert contrast(white, drawn) > 1.4


@pytest.mark.parametrize("ground", ["#000000", "#ffffff"])
def test_the_ground_is_never_exactly_the_colour_of_paper_or_print(ground: str) -> None:
    theme = theme_of(Palette(ground, "#808080"))

    found = Color.parse(theme.background or "")
    assert found != Color.parse(ground)
    assert contrast(found, Color.parse(ground)) < 1.02


# The ground, left out


GROUND, RED = RichColor.parse("#101010"), RichColor.parse("#ff0000")
_LETTERS = Style(color=RED, bgcolor=GROUND)
_HIDDEN = Style(color=GROUND, bgcolor=GROUND)
_BLOCKS = Style(color=GROUND, bgcolor=RED, bold=True)


@pytest.mark.parametrize(
    "text,style,shown,colour,behind",
    [
        ("words", _LETTERS, "words", RED, "default"),
        # The terminal is behind it, so what could not be seen must not be seen now.
        ("\u258e\u4e2d", _HIDDEN, "   ", RichColor.parse("default"), "default"),
        # A block in the colour of the ground: the rest of the cell is drawn instead.
        (
            " \u2580\u2584\u2588\u258c\u2590",
            _BLOCKS,
            "\u2588\u2584\u2580 \u2590\u258c",
            RED,
            "default",
        ),
        ("on red", _BLOCKS, "on red", GROUND, "#ff0000"),
        ("   ", _BLOCKS, "   ", GROUND, "#ff0000"),
        ("plain", Style(color=RED), "plain", RED, None),
    ],
)
def test_the_ground_is_left_to_the_terminal(
    text: str, style: Style, shown: str, colour: RichColor, behind: str | None
) -> None:
    strip = Strip([Segment(text, style)]).apply_filter(WithoutGround(GROUND), Color(0, 0, 0))

    ((found, look, _),) = strip
    assert found == shown and look is not None
    assert look.color == colour
    assert look.bgcolor == (None if behind is None else RichColor.parse(behind))
    assert look.bold == style.bold


def test_a_segment_without_a_style_stays() -> None:
    strip = Strip([Segment("plain")]).apply_filter(WithoutGround(GROUND), Color(0, 0, 0))

    assert strip.text == "plain"
