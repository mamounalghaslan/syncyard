"""Finds the models in the model folders. Only ever reads."""
import os
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from fnmatch import fnmatch
from pathlib import Path

from . import drives, gguf, kinds
from .command import errors, home
from .drives import Drive

WEIGHTS = (".gguf", ".safetensors", ".onnx", ".pt", ".pth", ".ckpt", ".bin")
UNFINISHED = (".incomplete", ".part", ".crdownload")
SETTLED = 10  # seconds without a change before a file counts as complete
LAZY = 4 * 2**30  # bytes of a table that llama.cpp no longer loads
STARTING = "Starting settings"  # the version a new model gets
PART = re.compile(r"-(\d{5})-of-(\d{5})$")
ENDING = re.compile(r"\*(\.[\w*]+)*")  # a pattern that says only how a file's name ends, such as *.gguf
EFFORT_NAMES = ("none", "off", "minimal", "low", "medium", "high", "xhigh", "max")
_NAME = f"[\"']({'|'.join(EFFORT_NAMES)})[\"']"
# How a chat template names the efforts it takes: all of them in `effort not in ('high', 'low')`, or else here and there
ALL_EFFORTS = re.compile(r"effort\w*\s+not\s+in\s*[\[(]([^\])]*)[\])]")
SOME_EFFORTS = re.compile(r"effort\w*\s+in\s*[\[(]([^\])]*)[\])]|effort\w*\s*[!=]=\s*(\S+)|effort\w*\s*=\s*\{([^}]*)\}")
# What file names say besides which model it is
NOISE = re.compile(r"(?<![a-z0-9])(?:i?q\d\w*|b?f\d\d\w*|fp\d\d?|int\d|ud|i1|imatrix|mmproj|gguf|model)(?![a-z0-9])")

@dataclass(frozen=True)
class Thinking:
    """How a model's thinking is controlled, as its chat template says."""
    switch: bool  # it can be turned on and off
    efforts: tuple[str, ...]  # the efforts it takes by name


@dataclass
class Found:
    file: str
    size: int
    title: str
    name: str
    runtimes: list[str]
    companions: dict[str, str]
    thinking: bool
    context: int | None
    type: str = "llm"  # one of kinds.TYPES
    tools: bool = False  # it can call tools


@dataclass
class Other:
    """A folder or file that no runtime opens."""
    folder: str
    title: str
    size: int
    files: int
    type: str = ""  # one of kinds.TYPES, or nothing when neither a name nor a README says
    root: str = ""  # the listed folder it is under, as written


@dataclass
class Scan:
    models: list[Found]
    downloading: int
    unopened: int
    errors: dict[str, str] = field(default_factory=dict)  # by folder, for those that can't be read
    others: list[Other] = field(default_factory=list)
    drives: dict[str, Drive] = field(default_factory=dict)  # by folder, for those on another drive than the PC's own


_headers: dict[tuple, dict | None] = {}


def _header(path: Path, stat: os.stat_result) -> dict:
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    if key not in _headers:
        _headers[key] = gguf.header(path)
    return _headers[key] or {}


_tables: dict[tuple, list[tuple[str, int]]] = {}


def _embeddings(path: Path) -> list[tuple[str, int]]:
    """The names and sizes of the tables that a server can read by the row."""
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    if key not in _tables:
        _tables[key] = [(name, size) for name, size in gguf.sizes(path).items() if name.endswith("token_embd.weight")]
    return _tables[key]


def _option(words: list[str], names: tuple[str, ...]) -> str:
    """What the last of these options says, or nothing."""
    said = ""
    for word, after in zip(words, [*words[1:], ""]):
        name, equals, value = word.partition("=")
        if name in names:
            said = value if equals else after
    return said


def on_demand(file: Path, commands: list[list[str]]) -> int:
    """How much of a model stays on the disk until it is needed, with the commands of the processes that run it.
    llama.cpp leaves tables of over 4 GiB there, such as per-layer embeddings, if nothing tells it otherwise."""
    words = next((words for words in commands if words and words[0].rpartition("/")[2] == "llama-server"), None)
    if not words or file.suffix != ".gguf":
        return 0
    mode = _option(words, ("--lazy-mode", "-lzm"))
    if mode == "off" or "--no-mmap" in words or _option(words, ("--load-mode", "-lm")) in ("none", "mlock", "dio"):
        return 0
    part = PART.search(file.stem)
    files = [file.with_name(f"{file.stem[:part.start()]}-{n:05}-of-{part[2]}{file.suffix}") for n in range(1, int(part[2]) + 1)] if part else [file]
    try:
        tables = [table for path in files for table in _embeddings(path)]
    except OSError:
        return 0
    return sum(size for name, size in tables if size > LAZY or mode == "on" and name.startswith("per_layer"))


_readmes: dict[tuple, str] = {}


def _readme(path: Path, stat: os.stat_result) -> str:
    """The type a README gives. Only its start is read."""
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    if key not in _readmes:
        try:
            with path.open("rb") as f:
                start = f.read(8192)
            _readmes[key] = kinds.tagged(start.decode("utf-8", "replace"), cut=len(start) == 8192)
        except OSError:
            return ""  # and not kept: it may be readable the next time
    return _readmes[key]


def _told(path: Path, directory: Path, files: dict[Path, os.stat_result]) -> str:
    """The type the nearest README gives a file: beside it or above it, but below the model folder, where one is about everything."""
    for folder in path.parents:
        if directory not in folder.parents:
            break
        readme = folder / "README.md"
        if readme in files and (kind := _readme(readme, files[readme])):
            return kind
    return ""


def _files(directory: Path) -> tuple[dict[Path, os.stat_result], list[Path]]:
    """Every file, and the weights with a name that isn't text, which nothing could save."""
    found, seen, unnamed = {}, set(), []
    tops = [directory]
    for top in tops:  # links to folders are added at the end, so a folder is found at its own place if it has one here
        for folder, folders, files in os.walk(top):
            real = os.path.realpath(folder)
            if real in seen:
                folders.clear()
                continue
            seen.add(real)
            folders[:] = sorted(f for f in folders if not f.startswith("."))
            tops += [path for f in folders if (path := Path(folder, f)).is_symlink()]
            for name in files:
                if name.startswith("."):
                    continue
                path = Path(folder, name)
                try:
                    str(path).encode()
                    found[path] = os.stat(path)
                except UnicodeEncodeError:
                    if path.suffix in WEIGHTS:
                        unnamed.append(path)
                except OSError:
                    pass  # gone, or a link to nothing
    return found, unnamed


def _kind(about: dict) -> str:
    """What a GGUF file holds; older ones don't say."""
    return about.get("general.type") or ("mmproj" if about.get("general.architecture") == "clip" else "model")


def _words(path: Path) -> frozenset[str]:
    return frozenset(re.findall(r"[^\W_]+", NOISE.sub(" ", PART.sub("", path.stem).lower())))


def _image_for(model: Path, models: list[Path], images: list[Path], settled: bool) -> Path | None:
    """The image file named after the model, or the only one if it can't belong to another model, also not to one still arriving."""
    named = [image for image in images if _words(image) and _words(image) <= _words(model)]
    if named:
        return max(named, key=lambda image: len(_words(image)))
    alone = settled and len({_words(m) for m in models}) == 1 and len({_words(i) for i in images}) == 1
    return images[0] if alone else None


def real(file: str) -> str:
    """Where a file really is, whatever links its path goes through."""
    return os.path.realpath(home(file))


def below(file: str, folder: str) -> Path | None:
    """The part of a path below a folder, as written or else through links; None if it isn't under it."""
    path, top = Path(home(file)), real(folder)
    if path.is_relative_to(home(folder)):
        return path.relative_to(home(folder))
    # The file may itself be a link to somewhere else, so first see whether one of its folders is this one
    for parent in path.parents:
        if os.path.realpath(parent) == top:
            return path.relative_to(parent)
    place = Path(real(file))
    return place.relative_to(top) if place.is_relative_to(top) else None


def holder(file: str, folders: list[str]) -> str:
    """The folder a file is under, or nothing. The innermost one, if one is inside another."""
    around = {folder: inside for folder in folders if (inside := below(file, folder)) is not None}
    # A folder that holds the path as written counts before one reached through links
    written = [folder for folder in around if Path(home(file)).is_relative_to(home(folder))]
    return min(written or around, key=lambda folder: len(around[folder].parts), default="")


def away(file: str, folders: list[str], errors: dict[str, str]) -> str:
    """The listed folder that can't be read and holds a file that can't be seen now, as written or through links; or nothing."""
    return "" if os.path.exists(home(file)) else holder(file, [folder for folder in folders if folder in errors])


def scan(directory: Path, runtimes: dict, now: float) -> Scan:
    return _scan(directory, runtimes, now)[0]


def scan_all(directories: list[str], runtimes: dict, now: float) -> Scan:
    """Scan folders as written in the setup file, giving full paths. A file counts once, where it is found first."""
    models, errors, images, on = [], {}, {}, {}
    listed, downloading, unopened, places = set(), set(), {}, []
    for written in directories:
        root = Path(home(written))
        found, arriving, unused, files = _scan(root, runtimes, now)
        for problem in found.errors.values():
            errors[written] = problem
        if drive := drives.look(str(root)):  # only now, because looking into a folder can mount its drive
            on[written] = drive
            if not drive.mounted and not files:
                errors[written] = f"Its drive isn't mounted: {drive.point}"
        downloading.update(map(os.path.realpath, arriving))
        top = written.rstrip("/")
        for path in unused:
            unopened.setdefault(os.path.realpath(path), (path, root, top, files, written))
        for model in found.models:
            places.append(root / model.file)
            file = f"{top}/{model.file}"
            if real(file) in listed:
                continue
            listed.add(real(file))
            companions = {}
            for key, inside in model.companions.items():
                image = f"{top}/{inside}"
                companions[key] = images.setdefault(real(image), image)
            models.append(replace(model, file=file, companions=companions))
    others = _others(unopened.values(), places, {real(written) for written in directories}, directories)
    return Scan(models, len(downloading), len(unopened), errors, others, on)


def _others(unopened, models: list[Path], listed: set[str], directories: list[str]) -> list[Other]:
    """The files nothing opens, as one item for each topmost folder that holds no runnable model."""
    own = {model.parent for model in models if os.path.realpath(model.parent) not in listed}
    holding = {folder for model in models for folder in model.parents}
    items: dict[Path, tuple] = {}
    for path, root, top, files, written in unopened:
        if own.intersection(path.parents):
            continue
        below = reversed(path.relative_to(root).parents[:-1])  # the folders on the way down to it
        item = next((root / folder for folder in below if root / folder not in holding), path)
        items.setdefault(item, (root, top, files, [], written))[3].append(path)
    sizes = _sizes(items)
    others = []
    for item, (root, top, files, unused, written) in items.items():
        folder = f"{top}/{item.relative_to(root)}"
        try:
            folder.encode()
        except UnicodeEncodeError:
            continue  # a name that isn't text can't be shown
        for path in unused:
            if path not in files and os.path.exists(path):  # one whose name isn't text
                sizes[item][os.path.realpath(path)] = os.path.getsize(path)
        title = item.stem if item == unused[0] else item.name
        told = Counter(kind for path in unused if (kind := _told(path, root, files)))
        kind = kinds.named(" ".join(str(path.relative_to(root)) for path in unused)) or next(iter(told.most_common(1)), ("",))[0]
        others.append(Other(folder, title, sum(sizes[item].values()), len(unused), kind, holder(folder, directories) or written))
    return sorted(others, key=lambda other: other.title.casefold())


def _sizes(items: dict[Path, tuple]) -> dict[Path, dict[str, int]]:
    """Each item's files by real path, from one pass over the files of each listed folder."""
    sizes: dict[Path, dict[str, int]] = {item: {} for item in items}
    for files in {id(item[2]): item[2] for item in items.values()}.values():
        for path, stat in files.items():
            inside = [p for p in (path, *path.parents) if p in items and items[p][2] is files]
            if inside:
                place = os.path.realpath(path)
                for item in inside:
                    sizes[item][place] = stat.st_size
    return sizes


def _scan(directory: Path, runtimes: dict, now: float) -> tuple[Scan, set[Path], list[Path], dict[Path, os.stat_result]]:
    """One folder's scan, with the files that are downloading, those nothing opens and all of them."""
    try:
        os.listdir(directory)
    except OSError as e:
        return Scan([], 0, 0, {str(directory): f"The model folder can't be read: {e.strerror}"}), set(), [], {}
    files, unnamed = _files(directory)
    downloading = {p for p, s in files.items() if p.suffix in UNFINISHED or 0 <= now - s.st_mtime < SETTLED}
    downloading = {p for p in downloading if p.suffix in UNFINISHED + WEIGHTS or openers(p, runtimes)}
    facts = {p: _header(p, s) for p, s in files.items() if p.suffix == ".gguf" and p not in downloading}
    images = sorted(p for p in facts if _kind(facts[p]) == "mmproj")
    used, models, places = set(images), [], []

    for path in sorted(files):
        runs_on = openers(path, runtimes)
        if not runs_on or path in downloading or path in used:
            continue
        parts, part = [path], PART.search(path.stem)
        if part:
            if int(part[1]) != 1:
                continue
            parts = [path.with_name(f"{path.stem[:part.start()]}-{n:05}-of-{part[2]}{path.suffix}") for n in range(1, int(part[2]) + 1)]
            if any(p not in files or p in downloading for p in parts):
                downloading.add(path)
                continue
        about = facts.get(path, {})
        chat = _kind(about) == "model" and "tokenizer.chat_template" in about
        if path.suffix == ".gguf" and not (chat or about and _named_by(path, runtimes)):
            continue
        if any(_opens_folder(runtimes[r]["command"]) for r in runs_on):
            parts = [p for p in files if path.parent in p.parents]
        used.update(parts)
        template = about.get("tokenizer.chat_template")
        stem = PART.sub("", path.stem)
        if stem.lower() in ("config", "model"):
            stem = path.parent.name
        places.append(path)
        models.append(Found(
            file=str(path.relative_to(directory)), size=sum(files[p].st_size for p in parts),
            title=stem.replace("-", " "), name=re.sub(r"[^\w.]+", "-", stem.lower()).strip("-") or "model",
            runtimes=runs_on, companions={},
            thinking=path.suffix != ".gguf" if template is None else "enable_thinking" in template or "reasoning_effort" in template,
            context=about.get(f"{about.get('general.architecture')}.context_length"),
            tools=template is not None and "tools" in template))

    for model, path in zip(models, places):
        for folder in [path.parent] + [path.parent.parent] * (path.parent != directory):
            near = [p for p in places if folder == p.parent or folder == p.parent.parent and folder != directory]
            image = _image_for(path, near, [i for i in images if i.parent == folder],
                               settled=not any(folder in (p.parent, p.parent.parent) for p in downloading))
            if image:
                model.companions["mmproj"] = str(image.relative_to(directory))
                break
        image = model.companions.get("mmproj")
        model.type = kinds.named(model.file) or _told(path, directory, files) or "llm"
        if model.type == "llm" and image:  # many a README calls a model that sees or hears "text generation"
            model.type = kinds.built(facts.get(directory / image, {}))
        if path.suffix != ".gguf":  # it has no template to say it doesn't
            model.tools = True

    unopened = [p for p in files if p.suffix in WEIGHTS and p not in used and p not in downloading
                and not (PART.search(p.stem) and any(p.parent == d.parent for d in downloading))]
    unopened += unnamed
    return Scan(models, len(downloading), len(unopened)), downloading, unopened, files


def _opens_folder(command: list[str]) -> bool:
    """Whether a runtime is given the whole folder, and not one file that needs others beside it."""
    return any("{folder}" in item for item in command) and not any("{file}" in item for item in command)


def _named_by(path: Path, runtimes: dict) -> list[str]:
    """The runtimes with a pattern for this very kind of name, not only for its ending."""
    return [name for name, r in runtimes.items()
            if any(fnmatch(path.name, pattern) and not ENDING.fullmatch(pattern) for pattern in r["opens"])]


def openers(path: Path, runtimes: dict) -> list[str]:
    """The runtimes that open a file. Those that know it by more than its ending come instead of the others."""
    return _named_by(path, runtimes) or [
        name for name, r in runtimes.items() if any(fnmatch(path.name, pattern) for pattern in r["opens"])]


def starting_settings(runtime: dict, context: int | None) -> dict:
    settings = {key: s["default"] for key, s in runtime["settings"].items() if "default" in s}
    if context and isinstance(settings.get("context"), int):
        settings["context"] = max(min(settings["context"], context), runtime["settings"]["context"].get("min", 1))
    return settings


def starting(data: dict, name: str, runtime: str, context: int | None) -> dict:
    """The version a new model gets."""
    settings = starting_settings(data["runtimes"][runtime], context)
    for key in errors(data, name, runtime, settings, []):
        del settings[key]  # a default this model can't use, such as images without an image file
    return {"name": STARTING, "runtime": runtime, "extraArguments": [], "settings": settings}


def own_context(path: Path) -> int | None:
    """The largest context the model was made for, if its file says so."""
    try:
        about = _header(path, path.stat()) if path.suffix == ".gguf" else {}
    except OSError:
        return None
    context = about.get(f"{about.get('general.architecture')}.context_length")
    return context if isinstance(context, int) else None


def thinking(path: Path) -> Thinking | None:
    """How thinking is controlled, or None if the file doesn't say."""
    try:
        template = _header(path, path.stat()).get("tokenizer.chat_template") if path.suffix == ".gguf" else None
    except OSError:
        return None
    if not isinstance(template, str):
        return None
    found, little = re.findall(_NAME, " ".join(ALL_EFFORTS.findall(template))), {"none", "off", "minimal"}
    if not set(found) - little:  # nothing, or only what it leaves out
        for listed, compared, mapped in SOME_EFFORTS.findall(template):
            found += re.findall(_NAME, listed + compared) + re.findall(_NAME + r"\s*:", mapped)
        if "reasoning_effort" in template and not set(found) - little:
            found += ["low", "medium", "high"]  # it takes any word, and these are the usual ones
    efforts = tuple(dict.fromkeys(found))
    switch = "enable_thinking" in template
    return Thinking(switch, efforts) if switch or efforts else None


def adopt(data: dict, found: Scan) -> bool:
    """Give every new file an entry, and known ones an image file that arrived later. Entries are never removed."""
    changed, scanned = False, {real(model.file): model for model in found.models}
    known = {real(entry["file"]) for entry in data["models"].values()}
    for entry in data["models"].values():
        model = scanned.get(real(entry["file"]))
        image = model.companions.get("mmproj") if model else None
        if image and "mmproj" not in entry.get("companions", {}):
            entry.setdefault("companions", {})["mmproj"] = image
            changed = True
    # While a folder is away, a link through it can't be followed: a file with the same name may be the one it leads to
    unsure = {Path(entry["file"]).name for entry in data["models"].values() if away(entry["file"], data["modelDirectories"], found.errors)}
    new = [model for place, model in scanned.items() if place not in known and Path(model.file).name not in unsure]
    for model in new:
        name, n = model.name, 1
        while name in data["models"]:
            n += 1
            name = f"{model.name}-{n}"
        data["models"][name] = {"title": model.title, "file": model.file, "companions": model.companions, "thinking": model.thinking}
        data["models"][name]["versions"] = [starting(data, name, model.runtimes[0], model.context)]
    return changed or bool(new)
