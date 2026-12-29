from pathlib import Path

import pytest

from syncyard.command import CommandError, build, errors, shipped
from syncyard.scan import openers, starting_settings


def test_settings_become_arguments(config):
    c = build(config, "a", "fake", {"context": 4096}, ["--note", "0"])
    assert c.argv[-4:] == ["--context", "4096", "--note", "0"]
    assert c.argv[c.argv.index("--file") + 1] == config["modelDirectories"][0] + "/a.fake"
    assert c.argv[c.argv.index("--name") + 1] == "a"


def test_empty_setting_adds_nothing(config):
    assert "--context" not in build(config, "a", "fake", {"context": ""}, []).argv


def test_choice_with_its_own_arguments(config):
    config["models"]["a"]["companions"] = {"mmproj": "/else/where/eye.gguf"}
    c = build(config, "a", "fake", {"images": "on"}, [])
    assert c.argv[-2:] == ["--file", "/else/where/eye.gguf"]
    assert build(config, "a", "fake", {"images": "off"}, []).argv[-2:] != c.argv[-2:]


def test_folder_and_home(config, monkeypatch):
    monkeypatch.setenv("HOME", "/h")
    config["runtimes"]["fake"] |= {"command": ["~/x", "{folder}", "{file}"], "environment": {"P": "~/lib"}}
    config["runtimes"]["fake"]["settings"]["images"]["choices"]["on"] = ["{mmproj}"]
    config["models"]["a"] |= {"file": "~/m/sub/a.fake", "companions": {"mmproj": "~/m/eye.gguf"}}
    c = build(config, "a", "fake", {"images": "on"}, [])
    assert c.argv == ["/h/x", "/h/m/sub", "/h/m/sub/a.fake", "/h/m/eye.gguf"] and c.environment == {"P": "/h/lib"}


@pytest.mark.parametrize("value,message", [
    ("abc", "Must be a number"), (True, "Must be a number"), (float("nan"), "Must be a number"),
    (1.5, "Must be a whole number"), (1, "Between 512 and 1,048,576")])
def test_bad_number(config, value, message):
    assert errors(config, "a", "fake", {"context": value}, []) == {"context": message}


def test_bad_choice(config):
    assert errors(config, "a", "fake", {"images": "maybe"}, []) == {"images": "Must be one of: off, on"}


def test_images_need_an_image_file(config):
    assert errors(config, "a", "fake", {"images": "on"}, []) == {"images": "This model has no image file"}


def test_image_file_inside_an_argument(config):
    config["runtimes"]["fake"]["settings"]["images"]["choices"]["on"] = ["--eye={mmproj}"]
    assert errors(config, "a", "fake", {"images": "on"}, []) == {"images": "This model has no image file"}


@pytest.mark.parametrize("extra", [["--port", "1"], ["--port=1"]])
def test_extra_cannot_repeat_the_app(config, extra):
    assert errors(config, "a", "fake", {}, extra) == {"extraArguments": "--port is already set by the app"}


def test_unknown_setting_is_an_error(config):
    assert "colour" in errors(config, "a", "fake", {"colour": 1}, [])


def test_build_refuses_errors(config):
    with pytest.raises(CommandError, match="Context: Must be a number"):
        build(config, "a", "fake", {"context": "x"}, [])


def test_digest_changes_with_settings(config):
    one, two = (build(config, "a", "fake", {"context": n}, []).digest for n in (2048, 4096))
    assert one != two


def test_shipped_descriptions_build():
    assert list(shipped()) == ["llama.cpp", "basalt", "qwentts.cpp"]
    for name, r in shipped().items():
        cfg = {"modelDirectories": ["/m"], "runtimes": {name: r},
               "models": {"x": {"file": "/m/x", "companions": {"mmproj": "/m/p"}, "versions": []}}}
        settings = {k: s["default"] for k, s in r["settings"].items() if "default" in s}
        assert errors(cfg, "x", name, settings, []) == {}
        assert ("32768" in build(cfg, "x", name, settings, []).argv) == ("context" in r["settings"])


def test_the_shipped_speech_runtime_finds_its_tokenizer_beside_the_model():
    cfg = {"runtimes": shipped(), "models": {"x": {"file": "/m/v/qwen-talker-a.gguf", "versions": []}}}
    argv = build(cfg, "x", "qwentts.cpp", starting_settings(cfg["runtimes"]["qwentts.cpp"], None), []).argv
    assert argv[argv.index("--codec") + 1] == "/m/v/qwen-tokenizer-12hz-Q8_0.gguf"
    assert openers(Path("qwen-talker-a.gguf"), cfg["runtimes"]) == ["qwentts.cpp"]
