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
    assert list(shipped()) == ["llama.cpp", "basalt", "qwentts.cpp", "whisper.cpp", "llama.cpp embeddings", "CrispEmbed",
                               "stable-diffusion.cpp", "stable-diffusion.cpp checkpoint"]
    for name, r in shipped().items():
        cfg = {"modelDirectories": ["/m"], "runtimes": {name: r},
               "models": {"x": {"file": "/m/x", "companions": {"mmproj": "/m/p"}, "versions": []}}}
        settings = {k: s["default"] for k, s in r["settings"].items() if "default" in s}
        assert errors(cfg, "x", name, settings, []) == {}
        if "context" in r["settings"]:
            assert str(settings["context"]) in build(cfg, "x", name, settings, []).argv


def test_the_shipped_speech_runtime_finds_its_tokenizer_beside_the_model():
    cfg = {"runtimes": shipped(), "models": {"x": {"file": "/m/v/qwen-talker-a.gguf", "versions": []}}}
    argv = build(cfg, "x", "qwentts.cpp", starting_settings(cfg["runtimes"]["qwentts.cpp"], None), []).argv
    assert argv[argv.index("--codec") + 1] == "/m/v/qwen-tokenizer-12hz-Q8_0.gguf"
    assert openers(Path("qwen-talker-a.gguf"), cfg["runtimes"]) == ["qwentts.cpp"]


@pytest.mark.parametrize("file, runtime", [
    ("Qwen3.5-4B-Q4_K_M.gguf", "llama.cpp"),
    ("ggml-large-v3-turbo-q8_0.bin", "whisper.cpp"),
    ("embeddinggemma-2-Q8_0.gguf", "llama.cpp embeddings"),
    ("Qwen3-Embedding-0.6B-Q8_0.gguf", "llama.cpp embeddings"),
    ("bge-m3-Q8_0.gguf", "llama.cpp embeddings"),
    ("clip-vit-base-patch16.gguf", "CrispEmbed"),
    ("krea2_turbo_fp8_scaled.safetensors", "stable-diffusion.cpp"),
    ("qwen_image_2.1_int8_convrot.safetensors", "stable-diffusion.cpp"),
    ("flux1-schnell-fp8.safetensors", "stable-diffusion.cpp checkpoint"),
    ("sd_xl_base_1.0.safetensors", "stable-diffusion.cpp checkpoint"),
])
def test_each_shipped_runtime_takes_its_own_files(file, runtime):
    assert openers(Path(file), shipped()) == [runtime]


def test_a_flux_file_that_is_not_a_whole_checkpoint_is_left_alone():
    assert openers(Path("flux1-dev.safetensors"), shipped()) == []  # it needs its text encoders and VAE named


def shipped_argv(runtime: str, file: str, **settings) -> list[str]:
    cfg = {"runtimes": shipped(), "models": {"x": {"file": file, "versions": []}}}
    return build(cfg, "x", runtime, starting_settings(cfg["runtimes"][runtime], None) | settings, []).argv


def test_the_shipped_speech_to_text_runtime_answers_like_openai():
    argv = shipped_argv("whisper.cpp", "/m/w/ggml-base.bin", language="Arabic", translate="on")
    assert argv[:3] == ["whisper-server", "-m", "/m/w/ggml-base.bin"] and "--translate" in argv
    assert argv[argv.index("--inference-path") + 1] == "/v1/audio/transcriptions"
    assert argv[argv.index("-l") + 1] == "ar"


def test_the_shipped_embeddings_runtime_is_llama_server_with_embeddings():
    argv = shipped_argv("llama.cpp embeddings", "/m/e/bge-m3-Q8_0.gguf")
    assert argv[0] == "llama-server" and "--embeddings" in argv
    assert [argv[argv.index(flag) + 1] for flag in ("-c", "-b", "-ub")] == ["2048"] * 3  # a text is embedded in one batch


def test_the_shipped_clip_runtime_finds_its_text_encoder_beside_the_model():
    argv = shipped_argv("CrispEmbed", "/m/c/clip-vit-base-patch16.gguf")
    assert argv[argv.index("--vit") + 1] == "/m/c/clip-vit-base-patch16.gguf"
    assert argv[argv.index("--clip-text") + 1] == "/m/c/clip-text-base-q8_0.gguf"
    assert "--clip-text" not in shipped_argv("CrispEmbed", "/m/c/clip-vit-base-patch16.gguf", text="none")


def test_the_shipped_picture_runtime_takes_its_parts_from_the_folders_beside_the_model():
    file = "/m/krea/diffusion_models/krea2_turbo_fp8_scaled.safetensors"
    argv = shipped_argv("stable-diffusion.cpp", file, parts="Krea 2", steps=8, cfg=1)
    assert argv[argv.index("--diffusion-model") + 1] == file
    assert argv[argv.index("--llm") + 1] == "/m/krea/diffusion_models/../text_encoders/qwen3vl_4b_fp8_scaled.safetensors"
    assert argv[argv.index("--vae") + 1] == "/m/krea/diffusion_models/../vae/qwen_image_vae.safetensors"
    assert [argv[argv.index(flag) + 1] for flag in ("--steps", "--cfg-scale")] == ["8", "1"]
    assert argv[argv.index("--output-dir") + 1] == str(Path.home() / "Pictures" / "syncyard")
    assert "--llm" not in shipped_argv("stable-diffusion.cpp", file) and "--steps" not in shipped_argv("stable-diffusion.cpp", file)


def test_the_shipped_checkpoint_runtime_gives_the_one_file():
    argv = shipped_argv("stable-diffusion.cpp checkpoint", "/m/f/flux1-schnell-fp8.safetensors", steps=4, cfg=1)
    assert argv[:3] == ["sd-server", "-m", "/m/f/flux1-schnell-fp8.safetensors"]
    assert [argv[argv.index(flag) + 1] for flag in ("--steps", "--cfg-scale")] == ["4", "1"]
