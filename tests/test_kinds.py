import pytest

from syncyard.kinds import TYPES, built, named, tagged


def test_the_eight_types():
    assert TYPES == ("llm", "vlm", "asr", "clip", "ocr", "tts", "embedding", "image")


@pytest.mark.parametrize("path, kind", [
    ("qwen/qwen3/Qwen3-ASR-1.7B-Q8_0.gguf", "asr"),
    ("FunASR/model.pt", "asr"),
    ("FireRedASR-AED-L-Q8_0.gguf", "asr"),
    ("OuteTTS-0.2-500M-Q8_0.gguf", "tts"),
    ("xtts/XTTS-v2.gguf", "tts"),
    ("MeloTTS-English/checkpoint.pth", "tts"),
    ("whisper/ggml-large-v3-turbo-q8_0.bin", "asr"),
    ("cohere/cohere-transcribe-2.0-Q8_0.gguf", "asr"),
    ("nuqta/nuqta-ocr-4b-Q4_K_M.gguf", "ocr"),
    ("x/olmOCR-7B.gguf", "ocr"),
    ("x/surya-ocr-asr.gguf", "ocr"),  # OCR is looked for first
    ("qwen3-tts-gguf/qwen-talker-1.7b-base-Q8_0.gguf", "tts"),
    ("gemma/embeddinggemma-2-Q8_0.gguf", "embedding"),
    ("granite/granite-embedding-311m/model.safetensors", "embedding"),
    ("clip/clip-vit-base-patch16.gguf", "clip"),
    ("siglip/siglip2-base/model.safetensors", "clip"),
    ("siglip/araclip/model.safetensors", "clip"),
    ("flux/flux.1-schnell/flux1-schnell-fp8.safetensors", "image"),
    ("krea/krea-2-turbo/text_encoders/qwen3vl_4b.safetensors", "image"),
    ("qwen/qwen-image/vae/x.safetensors", "image"),
    ("qwen/qwen3/Qwen3.5-4B-Q4_K_M.gguf", ""),
    ("x/ProLong-8B-CLIPPER.gguf", ""),
    ("x/mediocre-7b.gguf", ""),
    ("gemma/gemma-4-e2b-it/gemma-4-E2B-it-Q4_K_M.gguf", ""),
    ("", ""),
])
def test_what_a_name_says(path, kind):
    assert named(path) == kind


@pytest.mark.parametrize("tag, kind", [
    ("text-generation", "llm"), ("text2text-generation", "llm"),
    ("image-text-to-text", "vlm"), ("image-to-text", "vlm"), ("visual-question-answering", "vlm"), ("any-to-any", "vlm"),
    ("automatic-speech-recognition", "asr"), ("text-to-speech", "tts"), ("text-to-audio", "tts"),
    ("feature-extraction", "embedding"), ("sentence-similarity", "embedding"),
    ("zero-shot-image-classification", "clip"), ("text-to-image", "image"), ("image-to-image", "image"),
    ("fill-mask", ""),
])
def test_what_a_readme_says(tag, kind):
    assert tagged(f"---\nlicense: mit\npipeline_tag: {tag}\ntags:\n- x\n---\n# A model\n") == kind


@pytest.mark.parametrize("path", [
    "flux/flux.1-dev/flux1-dev.safetensors flux/flux.1-dev/text_encoders/clip_l.safetensors flux/flux.1-dev/vae/ae.safetensors",
    "qwen/qwen-image/text_encoders/clip_l.safetensors",
    "sdxl/sd_xl_base.safetensors sdxl/embeddings/EasyNegative.safetensors",
])
def test_what_makes_images_may_come_with_a_clip_or_an_embedding(path):
    assert named(path) == "image"


def test_a_clip_or_an_embedding_alone_stays_what_it_is():
    assert named("clip/clip-vit-base-patch16/clip-vit-base-patch16.gguf") == "clip"
    assert named("bge/bge-m3-Q8_0.gguf") == "embedding"


def test_a_readme_cut_off_in_its_front_matter_still_says_it():
    start = "---\npipeline_tag: feature-extraction\nmodel-index:\n" + "- name: x\n" * 50
    assert tagged(start, cut=True) == "embedding"
    assert tagged(start) == ""  # all of it, and never closed
    assert tagged("---\nmodel-index:\n- x\npipeline_tag: feature-extr", cut=True) == ""  # cut in the middle of the word


def test_a_readme_that_begins_with_a_byte_order_mark():
    assert tagged("\ufeff---\npipeline_tag: text-to-speech\n---\n") == "tts"


def test_a_readme_says_it_only_in_its_front_matter():
    assert tagged("# A model\n\npipeline_tag: text-to-speech\n") == ""
    assert tagged("---\nlicense: mit\n---\npipeline_tag: text-to-speech\n") == ""
    assert tagged("---\nlicense: mit\npipeline_tag: text-to-speech\n") == ""  # never closed
    assert tagged("") == ""


def test_a_readme_may_quote_its_tag():
    assert tagged('---\npipeline_tag: "text-to-speech"\n---\n') == "tts"
    assert tagged("---\r\npipeline_tag: 'text-to-image'  \r\n---\r\n") == "image"


def test_what_an_image_file_says():
    assert built(None) == ""
    assert built({"clip.has_vision_encoder": True, "clip.has_audio_encoder": True}) == "vlm"
    assert built({"clip.has_audio_encoder": True}) == "asr"
    assert built({"clip.has_audio_encoder": True, "clip.has_vision_encoder": False}) == "asr"
    assert built({}) == "vlm"  # an older file doesn't say what it holds
