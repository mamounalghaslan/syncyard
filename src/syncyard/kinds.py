"""Says what type of model something is: from its name, the README beside it, or its image file."""
import re

TYPES = ("llm", "vlm", "asr", "clip", "ocr", "tts", "embedding", "image")

# What a README's pipeline_tag means here. OCR has no tag of its own: those models call themselves a VLM.
TAGS = {
    "text-generation": "llm", "text2text-generation": "llm",
    "image-text-to-text": "vlm", "image-to-text": "vlm", "visual-question-answering": "vlm", "any-to-any": "vlm",
    "automatic-speech-recognition": "asr", "text-to-speech": "tts", "text-to-audio": "tts",
    "feature-extraction": "embedding", "sentence-similarity": "embedding",
    "zero-shot-image-classification": "clip", "text-to-image": "image", "image-to-image": "image",
}
# The words that give a type away, in the order they are looked for. An OCR model is also a VLM, so it comes first;
# what makes images comes with a CLIP for its text, and may come with embeddings, so it comes before those.
WORDS = (
    ("ocr", re.compile(r"ocr.*|.*ocr")),
    ("asr", re.compile(r".*asr|stt|(whisper|transcri|parakeet).*")),
    ("tts", re.compile(r"tts.*|.*tts|(talker|kokoro).*")),
    ("image", re.compile(r"(flux|krea|sdxl|diffus).*")),
    ("embedding", re.compile(r"bge|embed.*")),
    ("clip", re.compile(r".*clip|siglip.*")),
)
TAG = re.compile(r"^pipeline_tag:\s*[\"']?([\w-]+)", re.M)


def named(path: str) -> str:
    """The type the words of a path give away, or nothing."""
    words = re.findall(r"[a-z0-9]+", path.lower())
    for kind, pattern in WORDS:
        if any(pattern.fullmatch(word) for word in words):
            return kind
        if kind == "image" and any(first in ("qwen", "z") and second == "image" for first, second in zip(words, words[1:])):
            return kind
    return ""


def tagged(readme: str, cut: bool = False) -> str:
    """The type a README's front matter gives, or nothing. `cut` says the text is only the start of the file: front matter may go on past it."""
    lines = readme.removeprefix("\ufeff").splitlines()
    if not lines or lines[0].strip() != "---":
        return ""
    end = next((i for i, line in enumerate(lines[1:], 1) if line.strip() == "---"), len(lines) if cut else 0)
    tag = TAG.search("\n".join(lines[1:end]))
    return TAGS.get(tag[1], "") if tag else ""


def built(image: dict | None) -> str:
    """The type a model's image file makes it: one that only hears is for speech. Nothing without one."""
    if image is None:
        return ""
    return "asr" if image.get("clip.has_audio_encoder") and not image.get("clip.has_vision_encoder") else "vlm"
