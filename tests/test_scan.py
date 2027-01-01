import copy
import os
import struct
import time
from pathlib import Path

import pytest

from syncyard import scan as scanner
from syncyard.config import check
from syncyard.gguf import sizes
from syncyard.scan import Found, Scan, Thinking, adopt, on_demand, scan, scan_all, thinking

NOW = time.time()
MODEL = {"general.type": "model", "general.architecture": "q", "q.context_length": 8192,
         "tokenizer.ggml.tokens": ["a", "b"], "tokenizer.chat_template": "{{ enable_thinking }}"}
RUNTIMES = {"r": {"opens": ["*.gguf"], "command": ["r", "{file}"]}}


def old(path: Path) -> None:
    os.utime(path, (NOW - 60, NOW - 60))


def gguf(path: Path, **keys) -> None:
    """The smallest file with a real header: numbers, texts and lists of texts."""
    def text(s: str) -> bytes:
        return struct.pack("<Q", len(s.encode())) + s.encode()
    body = b"GGUF" + struct.pack("<IQQ", 3, 0, len(keys))
    for key, value in keys.items():
        body += text(key)
        if isinstance(value, str):
            body += struct.pack("<I", 8) + text(value)
        elif isinstance(value, list):
            body += struct.pack("<IIQ", 9, 8, len(value)) + b"".join(map(text, value))
        else:
            body += struct.pack("<II", 4, value)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    old(path)


def tensors(path: Path, sizes: dict[str, int], alignment: int | None = None) -> None:
    """A GGUF file with these tensors, as large as they say, but taking no room on the disk."""
    def text(s: str) -> bytes:
        return struct.pack("<Q", len(s)) + s.encode()
    body = b"GGUF" + struct.pack("<IQQ", 3, len(sizes), 2 if alignment else 1) + text("general.name") + struct.pack("<I", 8) + text("x")
    if alignment:
        body += text("general.alignment") + struct.pack("<II", 4, alignment)
    at = 0
    for name, size in sizes.items():
        body += text(name) + struct.pack("<IQQIQ", 2, 128, size // 128, 0, at)
        at += size
    step = alignment or 32
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as f:
        f.write(body)
        f.truncate(-(-len(body) // step) * step + at)
    old(path)


@pytest.fixture
def models(tmp_path) -> Path:
    (tmp_path / "models").mkdir()
    return tmp_path / "models"


def run(models: Path) -> Scan:
    return scan(models, {"r": {"opens": ["*.gguf"], "command": ["r", "{file}"]}}, NOW)


def weights(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(size))
    old(path)


def names(s: Scan) -> list[str]:
    return [m.file for m in s.models]


def test_chat_models_only(models):
    gguf(models / "m.gguf", **MODEL)
    gguf(models / "speech.gguf", **{"general.architecture": "asr"})
    s = run(models)
    assert names(s) == ["m.gguf"] and s.unopened == 1
    assert s.models[0].context == 8192 and s.models[0].thinking and s.models[0].runtimes == ["r"]


def test_thinking_needs_a_switch(models):
    gguf(models / "m.gguf", **MODEL | {"tokenizer.chat_template": "plain"})
    gguf(models / "n.gguf", **MODEL | {"tokenizer.chat_template": "reasoning_effort"})
    assert [m.thinking for m in run(models).models] == [False, True]


def test_split_model_waits_for_every_part(models):
    gguf(models / "M-00001-of-00002.gguf", **MODEL)
    s = run(models)
    assert names(s) == [] and s.downloading == 1
    gguf(models / "M-00002-of-00002.gguf")
    s = run(models)
    assert names(s) == ["M-00001-of-00002.gguf"] and s.models[0].name == "m" and s.unopened == 0
    assert s.models[0].size == sum(f.stat().st_size for f in models.iterdir())


def test_image_file_from_same_folder_or_above(models):
    gguf(models / "a/mmproj-F16.gguf", **{"general.type": "mmproj"})
    gguf(models / "a/q4/m.gguf", **MODEL)
    gguf(models / "other.gguf", **MODEL)
    s = run(models)
    assert {m.file: m.companions for m in s.models} == {"a/q4/m.gguf": {"mmproj": "a/mmproj-F16.gguf"}, "other.gguf": {}}
    assert s.unopened == 0


def test_downloads_and_hidden_folders_are_skipped(models):
    gguf(models / ".cache/x.gguf", **MODEL)
    (models / "y.gguf.incomplete").write_bytes(b"")
    gguf(models / "fresh.gguf", **MODEL)
    os.utime(models / "fresh.gguf", (NOW - 2, NOW - 2))
    s = run(models)
    assert names(s) == [] and s.downloading == 2


@pytest.mark.parametrize("content", [b"", b"GGUF\x03", b"GGUF" + struct.pack("<IQQ", 3, 0, 1) + struct.pack("<Q", 2**60)])
def test_cut_short_file_is_not_a_crash(models, content):
    (models / "bad.gguf").write_bytes(content)
    old(models / "bad.gguf")
    s = run(models)
    assert names(s) == [] and s.unopened == 1


def test_linked_directory_is_followed_once(tmp_path, models):
    gguf(models / "m.gguf", **MODEL)
    (models / "loop").symlink_to(models)
    gguf(tmp_path / "elsewhere/n.gguf", **MODEL)
    (models / "more").symlink_to(tmp_path / "elsewhere")
    assert names(run(models)) == ["m.gguf", "more/n.gguf"]


def test_folder_runtime_uses_the_folder_name(models):
    folder = models / "Big-One"
    folder.mkdir()
    (folder / "config.json").write_text("{}")
    (folder / "w.safetensors").write_bytes(b"12345678")
    for f in folder.iterdir():
        old(f)
    s = scan(models, {"v": {"opens": ["config.json"], "command": ["v", "{folder}"]}}, NOW)
    assert s.models[0].title == "Big One" and s.models[0].name == "big-one" and s.models[0].size == 10
    assert s.models[0].thinking and s.unopened == 0


def test_names(models):
    gguf(models / "Qwen3.5-0.8B-Q8_0.gguf", **MODEL)
    gguf(models / "Größe (neu).gguf", **MODEL)
    assert [(m.name, m.title) for m in run(models).models] == [
        ("größe-neu", "Größe (neu)"), ("qwen3.5-0.8b-q8_0", "Qwen3.5 0.8B Q8_0")]


def test_missing_directory_changes_nothing(config, tmp_path):
    before = copy.deepcopy(config)
    s = scan(tmp_path / "gone", config["runtimes"], NOW)
    assert list(s.errors) == [str(tmp_path / "gone")] and s.models == [] and adopt(config, s) is False and config == before


def test_adopt(config):
    new = Found("/m/new.fake", 1, "New", "a", ["fake"], {}, True, 1024)
    s = Scan([new], 0, 0)
    assert adopt(config, s) and adopt(config, s) is False
    e = config["models"]["a-2"]
    assert "current" not in e and e["thinking"] is True and e["title"] == "New" and check(config) == []
    assert e["versions"] == [{"name": "Starting settings", "runtime": "fake",
                              "settings": {"context": 1024, "images": "off"}, "extraArguments": []}]


def test_adopt_keeps_the_default_context_of_a_large_model(config):
    adopt(config, Scan([Found("/m/n.fake", 1, "N", "n", ["fake"], {}, True, 10**6)], 0, 0))
    assert config["models"]["n"]["versions"][0]["settings"]["context"] == 2048


def test_adopt_knows_a_file_through_a_link(config, tmp_path):
    models = Path(config["modelDirectories"][0])
    (tmp_path / "link").symlink_to(models)
    config["models"]["a"]["file"] = f"{tmp_path}/link/a.fake"
    del config["models"]["a"]["companions"]
    s = Scan([Found(f"{models}/a.fake", 1, "A", "a", ["fake"], {"mmproj": f"{models}/eye.gguf"}, True, None)], 0, 0)
    assert adopt(config, s) and list(config["models"]) == ["a", "b"]
    assert config["models"]["a"]["companions"] == {"mmproj": f"{models}/eye.gguf"}
    assert config["models"]["a"]["file"] == f"{tmp_path}/link/a.fake" and adopt(config, s) is False


@pytest.mark.parametrize("template, how", [
    ("{% if enable_thinking %}{% if reasoning_effort is not none and reasoning_effort not in ('xhigh', 'high', 'low', 'off') %}", Thinking(True, ("xhigh", "high", "low", "off"))),
    ("{% set resolved_reasoning_effort = reasoning_effort|default('xhigh') %}{% if resolved_reasoning_effort not in ['xhigh', \"low\"] %}{{ enable_thinking }}", Thinking(True, ("xhigh", "low"))),
    ('{% set effort_map = {"none": 0.0, "low": 0.2, "max": 0.99} %}{{ reasoning_effort }}', Thinking(False, ("none", "low", "max"))),
    ("{{ enable_thinking }}", Thinking(True, ())),
    ("{{ enable_thinking }}{{ reasoning_effort }}", Thinking(True, ("low", "medium", "high"))),
    ("plain {% if role not in ('low', 'high') %}", None),
])
def test_thinking_levels_come_from_the_template(models, template, how):
    gguf(models / "m.gguf", **MODEL | {"tokenizer.chat_template": template})
    assert thinking(models / "m.gguf") == how


def test_thinking_of_other_files(models):
    (models / "m.other").touch()
    assert thinking(models / "m.other") is None and thinking(models / "missing.gguf") is None


IMAGE = {"general.type": "mmproj"}


def pairs(models: Path) -> dict[str, str]:
    return {m.file: m.companions.get("mmproj", "") for m in run(models).models}


def test_each_model_in_a_shared_folder_gets_its_own_image_file(models):
    for name in ("Gemma-3-4B-Q4_K_M", "Qwen3.5-4B-UD-IQ3_XXS", "Qwen3.5-4B-Q8_0", "Granite-4-350M"):
        gguf(models / f"{name}.gguf", **MODEL)
    gguf(models / "mmproj-Gemma-3-4B-F16.gguf", **IMAGE)
    gguf(models / "Qwen3.5-4B.mmproj-bf16.gguf", **IMAGE)
    assert pairs(models) == {"Gemma-3-4B-Q4_K_M.gguf": "mmproj-Gemma-3-4B-F16.gguf", "Granite-4-350M.gguf": "",
                             "Qwen3.5-4B-Q8_0.gguf": "Qwen3.5-4B.mmproj-bf16.gguf", "Qwen3.5-4B-UD-IQ3_XXS.gguf": "Qwen3.5-4B.mmproj-bf16.gguf"}


def test_an_image_file_without_a_name_goes_with_the_only_model(models):
    for name in ("q/Qwen-4B-Q4_K_M", "q/Qwen-4B-Q8_0", "mix/Qwen-4B", "mix/Gemma-4B"):
        gguf(models / f"{name}.gguf", **MODEL)
    for name in ("q/mmproj-F16", "q/mmproj-BF16", "mix/mmproj-F16"):
        gguf(models / f"{name}.gguf", **IMAGE)
    assert pairs(models) == {"mix/Gemma-4B.gguf": "", "mix/Qwen-4B.gguf": "",
                             "q/Qwen-4B-Q4_K_M.gguf": "q/mmproj-BF16.gguf", "q/Qwen-4B-Q8_0.gguf": "q/mmproj-BF16.gguf"}


def test_the_only_model_and_the_only_image_file_belong_together(models):
    gguf(models / "a/My-Tune.gguf", **MODEL)
    gguf(models / "a/mmproj-Base-Model.gguf", **IMAGE)
    assert pairs(models) == {"a/My-Tune.gguf": "a/mmproj-Base-Model.gguf"}


def test_no_image_file_is_guessed_while_a_model_downloads(models):
    gguf(models / "Llama-3-8B.gguf", **MODEL)
    gguf(models / "Gemma-4B.gguf", **MODEL)
    gguf(models / "mmproj-Gemma-4B-F16.gguf", **IMAGE)
    gguf(models / "q/Llama-3-8B.gguf", **MODEL)
    gguf(models / "q/mmproj-Qwen3-VL-8B-F16.gguf", **IMAGE)
    for folder in (models, models / "q"):
        (folder / "Qwen3-VL-8B.gguf.part").touch()
    assert pairs(models) == {"Gemma-4B.gguf": "mmproj-Gemma-4B-F16.gguf", "Llama-3-8B.gguf": "", "q/Llama-3-8B.gguf": ""}


def test_older_files_without_a_type(models):
    gguf(models / "a/m.gguf", **{k: v for k, v in MODEL.items() if k != "general.type"})
    gguf(models / "a/mmproj.gguf", **{"general.architecture": "clip"})
    s = run(models)
    assert pairs(models) == {"a/m.gguf": "a/mmproj.gguf"} and s.unopened == 0


def test_a_name_that_is_not_text_is_skipped(models):
    gguf(models / "m.gguf", **MODEL)
    for name in (b"caf\xe9.gguf", b"dir\xe9/n.gguf"):
        path = Path(os.fsdecode(os.fsencode(models) + b"/" + name))
        gguf(path, **MODEL)
    s = run(models)
    assert names(s) == ["m.gguf"] and s.unopened == 2


def test_a_link_to_a_folder_inside_adds_nothing_twice(models):
    gguf(models / "qwen/q4/m.gguf", **MODEL)
    (models / "fav").symlink_to(models / "qwen")
    (models / "best").symlink_to(models / "qwen/q4")
    assert names(run(models)) == ["qwen/q4/m.gguf"]


@pytest.mark.parametrize("template, how", [
    ("{{ 'Reasoning: ' + reasoning_effort }}", Thinking(False, ("low", "medium", "high"))),
    ("{% if reasoning_effort == 'none' %}{% endif %}{{ reasoning_effort }}", Thinking(False, ("none", "low", "medium", "high"))),
    ("{% if reasoning_effort in ['low', 'medium'] %}{% elif reasoning_effort == 'high' %}", Thinking(False, ("low", "medium", "high"))),
    ("{% set effort_map = {'low': 'low', 'high': 'max'} %}{{ reasoning_effort }}", Thinking(False, ("low", "high"))),
    ("{% if reasoning_effort == 'high' %}{% endif %}{% if reasoning_effort not in ('xhigh', 'low') %}", Thinking(False, ("xhigh", "low"))),
    ("{% if reasoning_effort not in ['none', 'minimal'] %}{% if reasoning_effort in ['low', 'high'] %}", Thinking(False, ("none", "minimal", "low", "high"))),
    ("{% if reasoning_effort not in ['none', 'minimal'] %}{{ reasoning_effort }}", Thinking(False, ("none", "minimal", "low", "medium", "high"))),
])
def test_other_ways_to_name_the_levels(models, template, how):
    gguf(models / "m.gguf", **MODEL | {"tokenizer.chat_template": template})
    assert thinking(models / "m.gguf") == how


def test_several_folders(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b b é"
    gguf(a / "one.gguf", **MODEL)
    gguf(b / "sub" / "two.gguf", **MODEL)
    gguf(b / "sub" / "mmproj-two.gguf", **{"general.type": "mmproj"})
    s = scan_all([str(a), f"{b}/"], RUNTIMES, NOW)
    assert [m.file for m in s.models] == [f"{a}/one.gguf", f"{b}/sub/two.gguf"] and s.errors == {}
    assert s.models[1].companions == {"mmproj": f"{b}/sub/mmproj-two.gguf"}


def test_a_folder_that_is_not_there_costs_only_itself(tmp_path):
    gguf(tmp_path / "a" / "one.gguf", **MODEL)
    gone = str(tmp_path / "gone")
    s = scan_all([gone, str(tmp_path / "a")], RUNTIMES, NOW)
    assert len(s.models) == 1 and list(s.errors) == [gone] and "can't be read" in s.errors[gone]


def test_a_home_nobody_has_costs_only_itself(tmp_path):
    gguf(tmp_path / "a" / "one.gguf", **MODEL)
    s = scan_all(["~nosuchuser/x", str(tmp_path / "a")], RUNTIMES, NOW)
    assert len(s.models) == 1 and list(s.errors) == ["~nosuchuser/x"]


def test_a_file_reached_twice_is_one_model(tmp_path):
    a = tmp_path / "a"
    gguf(a / "in" / "one.gguf", **MODEL)
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "link").symlink_to(a / "in")
    s = scan_all([str(a), str(a / "in"), str(tmp_path / "b")], RUNTIMES, NOW)
    assert [m.file for m in s.models] == [f"{a}/in/one.gguf"]


def test_home_stays_as_written(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    gguf(tmp_path / "m" / "one.gguf", **MODEL)
    assert [m.file for m in scan_all(["~/m"], RUNTIMES, NOW).models] == ["~/m/one.gguf"]


def test_counts_are_added(tmp_path):
    for folder in (tmp_path / "a", tmp_path / "b"):
        gguf(folder / "speech.gguf", **{"general.architecture": "asr"})
        (folder / "next.gguf.part").touch()
    s = scan_all([str(tmp_path / "a"), str(tmp_path / "b")], RUNTIMES, NOW)
    assert (s.unopened, s.downloading) == (2, 2)


def test_a_file_reached_twice_is_counted_once(tmp_path):
    a = tmp_path / "a"
    gguf(a / "in" / "speech.gguf", **{"general.architecture": "asr"})
    (a / "in" / "next.gguf.part").touch()
    gguf(Path(os.fsdecode(os.fsencode(a / "in") + b"/caf\xe9.gguf")), **MODEL)
    s = scan_all([str(a), str(a / "in")], RUNTIMES, NOW)
    assert (s.unopened, s.downloading) == (2, 1)


def test_an_image_file_reached_twice_stays_at_its_first_place(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    gguf(a / "one.gguf", **MODEL)
    gguf(a / "mmproj-F16.gguf", **{"general.type": "mmproj"})
    gguf(b / "two.gguf", **MODEL)
    (b / "mmproj-F16.gguf").symlink_to(a / "mmproj-F16.gguf")
    s = scan_all([str(a), str(b)], RUNTIMES, NOW)
    assert [m.companions for m in s.models] == [{"mmproj": f"{a}/mmproj-F16.gguf"}] * 2


def test_folders_nothing_opens_are_one_item_each(tmp_path):
    root = tmp_path / "m"
    gguf(root / "fam" / "chat" / "chat.gguf", **MODEL)
    gguf(root / "fam" / "chat" / "extra" / "side.gguf", **{"general.architecture": "x"})  # in a model's own folder: left out
    weights(root / "fam" / "image" / "vae" / "v.safetensors", 10)
    weights(root / "fam" / "image" / "unet" / "u.safetensors", 20)
    (root / "fam" / "image" / "notes.txt").write_text("12345")
    weights(root / "Voice" / "tts" / "t.pt", 1)
    weights(root / "Voice" / "tts" / "voices" / "a.pt", 1)
    weights(root / "loose.onnx", 7)
    s = scan_all([str(root)], RUNTIMES, NOW)
    assert [(o.title, o.files, o.size) for o in s.others] == [("image", 2, 35), ("loose", 1, 7), ("Voice", 2, 2)]
    assert [o.folder for o in s.others] == [f"{root}/fam/image", f"{root}/loose.onnx", f"{root}/Voice"]
    assert s.unopened == 6


def test_a_model_at_the_top_hides_nothing(tmp_path):
    root = tmp_path / "m"
    gguf(root / "m.gguf", **MODEL)
    weights(root / "other" / "x.pt", 1)
    assert [o.title for o in scan_all([str(root)], RUNTIMES, NOW).others] == ["other"]


def test_a_file_beside_a_model_folder_is_its_own_item(tmp_path):
    root = tmp_path / "m"
    gguf(root / "fam" / "chat" / "chat.gguf", **MODEL)
    weights(root / "fam" / "x.pt", 3)
    assert [(o.title, o.folder, o.size) for o in scan_all([str(root)], RUNTIMES, NOW).others] == [("x", f"{root}/fam/x.pt", 3)]


def test_a_listed_folder_is_no_models_own_folder(tmp_path):
    root = tmp_path / "m"
    gguf(root / "in" / "m.gguf", **MODEL)
    weights(root / "in" / "tts" / "t.pt", 1)
    s = scan_all([str(root), str(root / "in")], RUNTIMES, NOW)
    assert [o.folder for o in s.others] == [f"{root}/in/tts"] and s.unopened == 1


def test_a_linked_file_adds_its_size_once(tmp_path):
    root = tmp_path / "m"
    weights(root / "hub" / "blobs" / "data", 10)
    (root / "hub" / "snapshot").mkdir()
    (root / "hub" / "snapshot" / "w.safetensors").symlink_to(root / "hub" / "blobs" / "data")
    weights(root / "hub" / "blobs" / "w.pt", 5)
    (root / "hub" / "snapshot" / "again.pt").symlink_to(root / "hub" / "blobs" / "w.pt")
    s = scan_all([str(root)], RUNTIMES, NOW)
    assert [(o.title, o.files, o.size) for o in s.others] == [("hub", 2, 15)] and s.unopened == 2


def test_sizing_walks_the_files_once_however_many_items(tmp_path, monkeypatch):
    walks = []

    class Counted(dict):
        def __iter__(self):
            walks.append(1)
            return super().__iter__()

        def items(self):
            walks.append(1)
            return super().items()

    def counting(*args, real_scan=scanner._scan):
        *rest, files = real_scan(*args)
        return *rest, Counted(files)

    monkeypatch.setattr(scanner, "_scan", counting)
    for name in "abcde":
        weights(tmp_path / "m" / name / "w.pt", 1)
    s = scan_all([str(tmp_path / "m")], RUNTIMES, NOW)
    assert len(s.others) == 5 and len(walks) == 1


SPEECH = {"r": RUNTIMES["r"], "tts": {"opens": ["talker-*.gguf"], "command": ["tts", "{file}", "--codec", "{folder}/codec.gguf"]}}


def test_a_runtime_that_names_a_file_opens_it_without_a_chat_template(models):
    gguf(models / "talker-a.gguf", **{"general.architecture": "speech"})
    gguf(models / "codec.gguf", **{"general.architecture": "codec"})
    s = scan(models, SPEECH, NOW)
    assert [(m.file, m.runtimes, m.thinking) for m in s.models] == [("talker-a.gguf", ["tts"], False)]
    assert s.unopened == 1


def test_a_named_file_that_is_cut_short_is_no_model(models):
    weights(models / "talker-a.gguf", 3)
    assert names(scan(models, SPEECH, NOW)) == []


def test_a_named_file_is_not_offered_to_a_runtime_that_only_knows_the_ending():
    assert scanner.openers(Path("talker-a.gguf"), SPEECH) == ["tts"]
    assert scanner.openers(Path("chat.gguf"), SPEECH) == ["r"]


def test_a_file_runtime_that_also_uses_the_folder_leaves_the_other_models_in_it(models):
    for name, size in (("talker-a.gguf", 1), ("talker-b.gguf", 2)):
        gguf(models / "voices" / name, **{"general.architecture": "speech", "size": "x" * size})
    s = scan(models, SPEECH, NOW)
    assert names(s) == ["voices/talker-a.gguf", "voices/talker-b.gguf"]
    assert [m.size for m in s.models] == [(models / m.file).stat().st_size for m in s.models]


# ---- Types

VISION = {"general.type": "mmproj", "general.architecture": "clip", "clip.has_vision_encoder": 1}
HEARING = {"general.type": "mmproj", "general.architecture": "clip", "clip.has_audio_encoder": 1}


def readme(path: Path, tag: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nlicense: mit\npipeline_tag: {tag}\n---\n# A model\n")
    old(path)


def types(s: Scan) -> list[str]:
    return [m.type for m in s.models]


def test_a_chat_model_is_an_llm(models):
    gguf(models / "m.gguf", **MODEL)
    assert [(m.type, m.tools) for m in run(models).models] == [("llm", False)]


def test_a_template_that_takes_tools(models):
    gguf(models / "m.gguf", **MODEL | {"tokenizer.chat_template": "{% if tools %}{{ tools }}{% endif %}"})
    assert run(models).models[0].tools


@pytest.mark.parametrize("image, name, kind", [
    (VISION, "m", "vlm"), (HEARING, "m", "asr"), (VISION | HEARING, "m", "vlm"), ({"general.architecture": "clip"}, "m", "vlm"),
    (VISION, "nuqta-ocr-4b", "ocr"), (VISION, "embeddinggemma-2", "embedding")])
def test_an_image_file_gives_the_type_unless_the_name_does(models, image, name, kind):
    gguf(models / "a" / f"{name}.gguf", **MODEL)
    gguf(models / "a" / "mmproj.gguf", **image)
    s = run(models)
    assert types(s) == [kind] and s.models[0].companions == {"mmproj": "a/mmproj.gguf"}


def test_a_file_that_is_not_gguf_has_no_template_to_say_it_takes_no_tools(models):
    for name in ("chat.fake", "whisper-small.fake"):
        weights(models / name, 1)
    s = scan(models, {"r": {"opens": ["*.fake"], "command": ["r", "{file}"]}}, NOW)
    # whether its type calls tools at all is for who knows the type the setup file gives it
    assert [(m.file, m.type, m.tools) for m in s.models] == [("chat.fake", "llm", True), ("whisper-small.fake", "asr", True)]


def test_a_readme_beside_the_file_gives_the_type(models):
    gguf(models / "a" / "m.gguf", **MODEL)
    readme(models / "a" / "README.md", "text-to-speech")
    assert types(run(models)) == ["tts"]


def test_a_readme_with_more_front_matter_than_is_read(models):
    gguf(models / "e5" / "m.gguf", **MODEL)
    (models / "e5" / "README.md").write_text("---\npipeline_tag: feature-extraction\nmodel-index:\n" + "- name: a result\n" * 2000 + "---\n# A model\n")
    old(models / "e5" / "README.md")
    assert types(run(models)) == ["embedding"]


def test_a_readme_above_the_file_gives_the_type(models):
    gguf(models / "fam" / "a" / "q" / "m.gguf", **MODEL)
    readme(models / "fam" / "README.md", "text-to-speech")
    assert types(run(models)) == ["tts"]


def test_the_nearest_readme_counts(models):
    gguf(models / "fam" / "a" / "m.gguf", **MODEL)
    readme(models / "fam" / "README.md", "text-to-speech")
    readme(models / "fam" / "a" / "README.md", "automatic-speech-recognition")
    assert types(run(models)) == ["asr"]


def test_a_readme_in_the_model_folder_is_not_about_one_model(models):
    gguf(models / "a" / "m.gguf", **MODEL)
    readme(models / "README.md", "text-to-speech")
    assert types(run(models)) == ["llm"]


def test_a_name_counts_before_a_readme(models):
    gguf(models / "a" / "whisper-tiny.gguf", **MODEL)
    readme(models / "a" / "README.md", "text-generation")
    assert types(run(models)) == ["asr"]


def test_a_readme_counts_before_an_image_file(models):
    gguf(models / "a" / "m.gguf", **MODEL)
    gguf(models / "a" / "mmproj.gguf", **VISION)
    readme(models / "a" / "README.md", "feature-extraction")
    assert types(run(models)) == ["embedding"]


@pytest.mark.parametrize("content", [b"\xff\xfe\x00---\npipeline_tag: text-to-speech", b"x" * 5_000_000, b"", b"---\npipeline_tag: [\n"])
def test_a_readme_that_says_nothing_of_use(models, content):
    gguf(models / "a" / "m.gguf", **MODEL)
    (models / "a" / "README.md").write_bytes(content)
    old(models / "a" / "README.md")
    assert types(run(models)) == ["llm"]


def test_a_readme_that_cannot_be_read(models):
    gguf(models / "a" / "m.gguf", **MODEL)
    readme(models / "a" / "README.md", "text-to-speech")
    (models / "a" / "README.md").chmod(0)
    assert types(run(models)) == ["llm"]
    (models / "a" / "README.md").chmod(0o644)  # the same file, as old and as long: it is read again
    assert types(run(models)) == ["tts"]


def test_what_nothing_opens_in_a_listed_folder_inside_another(tmp_path):
    root = tmp_path / "models"
    gguf(root / "sub" / "m.gguf", **MODEL)
    weights(root / "sub" / "voices" / "kokoro.pt", 1)
    weights(root / "loose.onnx", 1)
    s = scan_all([str(root), str(root / "sub")], RUNTIMES, NOW)
    assert [(o.title, o.root) for o in s.others] == [("loose", str(root)), ("voices", str(root / "sub"))]  # the innermost, like a model's


def test_what_nothing_opens_has_a_type_and_its_listed_folder(tmp_path):
    root = tmp_path / "models"
    weights(root / "Voice" / "tts" / "t.pt", 1)
    weights(root / "x" / "model.safetensors", 1)
    readme(root / "x" / "README.md", "automatic-speech-recognition")
    weights(root / "loose.onnx", 1)
    s = scan_all([f"{root}/"], RUNTIMES, NOW)
    assert [(o.title, o.type, o.root) for o in s.others] == [("loose", "", f"{root}/"), ("Voice", "tts", f"{root}/"), ("x", "asr", f"{root}/")]


def test_most_readmes_decide_for_a_folder_of_several(tmp_path):
    root = tmp_path / "models"
    for below, tag in [("a", "automatic-speech-recognition"), ("b", "text-to-speech"), ("c", "text-to-speech"), ("d", "fill-mask")]:
        weights(root / "pack" / below / "model.safetensors", 1)
        readme(root / "pack" / below / "README.md", tag)
    assert [(o.title, o.type) for o in scan_all([str(root)], RUNTIMES, NOW).others] == [("pack", "tts")]


def test_a_readme_that_calls_it_text_generation_does_not_hide_an_image_file(models):
    for name, image in (("a", VISION), ("b", HEARING)):
        gguf(models / name / "m.gguf", **MODEL)
        gguf(models / name / "mmproj.gguf", **image)
        readme(models / name / "README.md", "text-generation")
    assert types(run(models)) == ["vlm", "asr"]


GIB = 2**30


@pytest.mark.parametrize("alignment", [None, 64])
def test_how_large_each_tensor_is(tmp_path, alignment):
    tensors(tmp_path / "m.gguf", {"b": 640, "a": 64, "c": 128}, alignment)
    assert sizes(tmp_path / "m.gguf") == {"b": 640, "a": 64, "c": 128}


def test_tensors_of_a_file_that_makes_no_sense(tmp_path):
    (tmp_path / "x.gguf").write_bytes(b"GGUF" + b"\xff" * 40)
    gguf(tmp_path / "none.gguf", **{"general.name": "x"})
    assert sizes(tmp_path / "x.gguf") == sizes(tmp_path / "none.gguf") == sizes(tmp_path / "gone.gguf") == {}


@pytest.mark.parametrize("words, left", [
    (["/usr/bin/llama-server", "-m", "x"], 5), (["llama-server", "--lazy-mode", "auto"], 5), (["llama-server", "--lazy-mode", "off"], 0),
    (["llama-server", "-lzm", "off"], 0), (["llama-server", "--lazy-mode=off"], 0), (["llama-server", "--lazy-mode", "on"], 5),
    (["llama-server", "--lazy-mode"], 5), (["llama-server", "--no-mmap"], 0), (["llama-server", "-lm", "none"], 0), (["llama-server", "--load-mode", "dio"], 0),
    (["llama-server", "--load-mode", "mmap+mlock"], 5), (["another-server"], 0), ([], 0)])
def test_what_llama_cpp_reads_only_when_it_needs_it(tmp_path, words, left):
    first, second = tmp_path / "m-00001-of-00002.gguf", tmp_path / "m-00002-of-00002.gguf"
    tensors(first, {"token_embd.weight": GIB, "blk.0.ffn_up_exps.weight": 5 * GIB})  # only tables that are read by the row
    tensors(second, {"per_layer_token_embd.weight": 5 * GIB})
    tensors(tmp_path / "small.gguf", {"per_layer_token_embd.weight": GIB})
    assert on_demand(first, [["sh", "-c"], words]) == left * GIB
    assert on_demand(tmp_path / "small.gguf", [words]) == (GIB if "on" in words else 0)


def test_nothing_on_demand_in_other_files(tmp_path):
    (tmp_path / "x.basalt").touch()
    assert on_demand(tmp_path / "x.basalt", [["llama-server"]]) == on_demand(tmp_path / "gone-00001-of-00002.gguf", [["llama-server"]]) == 0
