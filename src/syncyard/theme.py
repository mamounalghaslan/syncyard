"""Puts the page in the colours of the Omarchy theme, if this PC has one."""
import os
import re
import tomllib
from pathlib import Path

LARGEST = 64_000  # bytes; a theme has about one
COLOUR = re.compile(r"#[0-9a-fA-F]{6}")
# How far each shade lies from the background towards the text
SHADES = {"--panel": .04, "--raised": .12, "--line": .17, "--faint": .33, "--hover": .44, "--dim": .65}
# What the theme calls each other colour, and the page's own for a theme without it, as in style.css
OTHERS = {"--bad": ("red", "#e07a7a"), "--good": ("green", "#2ee6c0"), "--rt-0": ("magenta", "#b9a6ff"), "--rt-1": ("cyan", "#2ee6c0"),
          "--rt-2": ("blue", "#7cc4ff"), "--rt-3": ("bright_magenta", "#f2a7d0"), "--rt-4": ("yellow", "#d5d36a"), "--rt-5": ("orange", "#ffb38a")}
READABLE = 4.5  # the contrast WCAG asks for; a terminal's colours often have less


def omarchy() -> Path:
    """Where Omarchy keeps the current theme's colours."""
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "omarchy/current/theme/colors.toml"


def stamp(path: Path | None) -> str:
    """Another text whenever the theme is another one; empty without a theme."""
    try:
        found = path.stat() if path else None
    except OSError:
        found = None
    return f"{found.st_mtime_ns}-{found.st_ino}-{found.st_size}" if found else ""


def css(path: Path | None) -> str:
    """The page's colours, or nothing when there is no theme that can be used: the page then keeps its own."""
    if not path:
        return ""
    try:
        with path.open("rb") as file:
            text = file.read(LARGEST + 1)
        data = tomllib.loads(text.decode()) if len(text) <= LARGEST else {}
    except (OSError, ValueError):
        return ""
    colours = {k: v for k, v in data.items() if isinstance(v, str) and COLOUR.fullmatch(v)}
    if not {"background", "foreground", "accent"} <= colours.keys():
        return ""
    back, text = colours["background"], colours["foreground"]
    shades = {name: _mix(back, text, part) for name, part in SHADES.items()}

    def readable(colour: str) -> str:
        """The colour, moved as little towards the text's as it takes to read it on the page and on its panels."""
        steps = (_mix(colour, text, step / 20) for step in range(21))
        return next((c for c in steps if min(_contrast(c, back), _contrast(c, shades["--panel"])) >= READABLE), text)

    accent = readable(colours["accent"])
    found = {"color-scheme": "light" if _brightness(back) > _brightness(text) else "dark", "--bg": back, "--text": text, "--accent": accent,
             "--on-accent": "#0d0d0d" if _brightness(accent) > .18 else "#ffffff", "--notice": _mix(back, accent, .15), "--on-notice": text}
    found |= shades | {"--dim": readable(shades["--dim"])}
    found |= {name: readable(colours.get(key, own)) for name, (key, own) in OTHERS.items()}
    return ":root {\n" + "".join(f"  {name}: {value};\n" for name, value in found.items()) + "}\n"


def _parts(colour: str) -> list[int]:
    return list(bytes.fromhex(colour[1:]))


def _mix(a: str, b: str, part: float) -> str:
    return "#" + "".join(f"{round(x + (y - x) * part):02x}" for x, y in zip(_parts(a), _parts(b)))


def _contrast(a: str, b: str) -> float:
    dark, light = sorted((_brightness(a), _brightness(b)))
    return (light + .05) / (dark + .05)


def _brightness(colour: str) -> float:
    """As WCAG counts it, from 0 to 1. Above 0.18 black is easier to read on it than white."""
    red, green, blue = (c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in (p / 255 for p in _parts(colour)))
    return .2126 * red + .7152 * green + .0722 * blue
