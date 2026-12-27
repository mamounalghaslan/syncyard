from pathlib import Path

import pytest

from syncyard import theme

NIGHT = """# a comment
mode = "dark"
accent = "#7aa2f7"
background = "#121212"
foreground = "#d9dffa"
red = "#f7768e"
green = "#9ece6a"
magenta = "#ad8ee6"
"""


@pytest.fixture
def colours(tmp_path):
    def read(text: str) -> dict[str, str]:
        path = tmp_path / "colors.toml"
        path.write_text(text)
        css = theme.css(path)
        if not css:
            return {}
        assert css.startswith(":root {") and css.endswith("}\n") and css.count("{") == css.count("}") == 1
        return dict(line.strip().rstrip(";").split(": ") for line in css.splitlines()[1:-1])
    return read


def brightness(colour: str) -> int:
    return sum(bytes.fromhex(colour[1:]))


def test_colours(colours):
    found = colours(NIGHT)
    assert found["color-scheme"] == "dark"
    assert {k: found[k] for k in ("--bg", "--text", "--accent", "--bad", "--good", "--rt-0")} == {
        "--bg": "#121212", "--text": "#d9dffa", "--accent": "#7aa2f7", "--bad": "#f7768e", "--good": "#9ece6a", "--rt-0": "#ad8ee6"}


def test_shades_lie_between(colours):
    found = colours(NIGHT)
    steps = [brightness(found[k]) for k in ("--bg", "--panel", "--raised", "--line", "--faint", "--dim", "--text")]
    assert steps == sorted(set(steps))


def test_a_light_theme_is_light(colours):
    light = NIGHT.replace("dark", "light").replace("#121212", "#fafafa").replace("#d9dffa", "#202020")
    found = colours(light.replace("#7aa2f7", "#1040a0"))
    assert found["color-scheme"] == "light" and found["--on-accent"] == "#ffffff"
    assert brightness(found["--panel"]) < brightness(found["--bg"])
    assert colours(NIGHT)["--on-accent"] == "#0d0d0d"


@pytest.mark.parametrize("text", [
    "", "not toml [", 'background = "#121212"', NIGHT.replace("#121212", "red;}body{display:none"), NIGHT.replace('"#121212"', "7"),
    NIGHT.replace("#121212", "#121212\\n;}"), "x = 1\n" * 200_000 + NIGHT])
def test_no_usable_theme_changes_nothing(colours, text):
    assert colours(text) == {}


def test_an_odd_or_missing_colour_is_the_page_s_own(colours):
    found = colours(NIGHT.replace("#f7768e", "url(x)"))
    assert found["--bad"] == "#e07a7a" and found["--good"] == "#9ece6a" and found["--rt-5"] == "#ffb38a"


def contrast(a: str, b: str) -> float:
    def light(colour):
        parts = (p / 255 for p in bytes.fromhex(colour[1:]))
        return sum(share * (p / 12.92 if p <= .04045 else ((p + .055) / 1.055) ** 2.4) for share, p in zip((.2126, .7152, .0722), parts))
    low, high = sorted((light(a), light(b)))
    return (high + .05) / (low + .05)


PALE = NIGHT.replace("dark", "light").replace("#121212", "#eff1f5").replace("#d9dffa", "#4c4f69").replace("#ad8ee6", "#ea76cb").replace("#9ece6a", "#40a02b")
THEMES = {"night": NIGHT, "pale": PALE} | {p.parent.name: p.read_text() for p in Path("/usr/share/omarchy/themes").glob("*/colors.toml")}


@pytest.mark.parametrize("name", THEMES)
def test_text_can_be_read_in_every_theme(colours, name):
    found = colours(THEMES[name])
    for colour in ("--text", "--dim", "--accent", "--bad", "--good", *(f"--rt-{i}" for i in range(6))):
        assert contrast(found[colour], found["--panel"]) >= 4.5 <= contrast(found[colour], found["--bg"]), colour
    assert contrast(found["--on-accent"], found["--accent"]) >= 4.5


def test_missing(tmp_path):
    for path in (None, tmp_path / "nowhere", tmp_path):
        assert theme.css(path) == "" and theme.stamp(tmp_path / "nowhere") == theme.stamp(None) == ""


def test_not_text(tmp_path):
    (tmp_path / "colors.toml").write_bytes(b"\xff\xfe\x00")
    assert theme.css(tmp_path / "colors.toml") == ""


def test_where_omarchy_keeps_it(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert theme.omarchy() == tmp_path / "omarchy/current/theme/colors.toml"
    monkeypatch.delenv("XDG_STATE_HOME")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert theme.omarchy() == tmp_path / ".local/state/omarchy/current/theme/colors.toml"
