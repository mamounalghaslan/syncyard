"""The one JSON file: what may be in it, and reading and writing it safely."""
import copy
import json
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .command import errors, finite, home, shipped
from .kinds import TYPES
from .files import backup, write_atomic

OWN_PORT = 9930
FULL_PATH = "Must be a full path, starting with / or ~/"
SCHEMA = "https://raw.githubusercontent.com/mamounalghaslan/syncyard/main/src/syncyard/syncyard.schema.json"


def default() -> dict:
    return {"$schema": SCHEMA, "schemaVersion": 2, "modelDirectories": [], "runtimes": shipped(), "models": {},
            "harnesses": {"pi": {"file": "~/.pi/agent/models.json", "models": []}}}


def _full(directory: str, file: object) -> object:
    if not isinstance(file, str) or not file or Path(home(file)).is_absolute():
        return file
    return directory.rstrip("/") + "/" + file


def upgrade(data: object) -> bool:
    """Turn a version 1 setup, with one model directory, into version 2. True if it changed."""
    if not isinstance(data, dict) or data.get("schemaVersion") != 1 or isinstance(data.get("schemaVersion"), bool):
        return False
    directory = data.get("modelDirectory", "")
    directories = directory
    if isinstance(directory, str):
        directories = [directory.rstrip("/") or "/"] if directory else []
    entries = list(data.items())
    if "modelDirectory" not in data:
        entries.append(("modelDirectory", ""))
    data.clear()
    for key, value in entries:
        if key == "modelDirectory":
            data["modelDirectories"] = directories
        elif key != "modelDirectories":  # a stray one must not replace the real list
            data[key] = value
    data["schemaVersion"] = 2
    models = data.get("models")
    if isinstance(directory, str) and directory and isinstance(models, dict):
        for model in models.values():
            if not isinstance(model, dict):
                continue
            if "file" in model:
                model["file"] = _full(directory, model["file"])
            if isinstance(companions := model.get("companions"), dict):
                for key, file in companions.items():
                    companions[key] = _full(directory, file)
    return True


def _is_full(path: object) -> bool:
    return isinstance(path, str) and "\0" not in path and Path(home(path)).is_absolute()


def _texts(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _finds_two(pattern: object) -> bool:
    try:
        return isinstance(pattern, str) and re.compile(pattern).groups == 2
    except (re.error, OverflowError, RecursionError):
        return False


def _setting_problems(at: str, setting: object) -> Iterator[str]:
    if not isinstance(setting, dict):
        yield f"{at}: Must be an object"
        return
    if setting.get("type") not in ("number", "text", "choice"):
        yield f"{at}.type: Must be number, text or choice"
        return
    choices = setting.get("choices")
    own_arguments = isinstance(choices, dict)
    if setting["type"] == "choice":
        good = all(_texts(a) for a in choices.values()) if own_arguments else _texts(choices)
        if not choices or not good:
            yield f"{at}.choices: Must be a list of names, or an object giving each name its arguments"
            return
    if not isinstance(setting.get("label", ""), str):
        yield f"{at}.label: Must be text"
    if setting.get("group", "loading") not in ("loading", "answers"):
        yield f"{at}.group: Must be loading or answers"
    for bound in ("min", "max"):
        if bound in setting and not finite(setting[bound]):
            yield f"{at}.{bound}: Must be a number"
            return
    if not (setting["type"] == "choice" and own_arguments) and not _texts(setting.get("arguments")):
        yield f"{at}.arguments: Must be a list of texts, with {{value}} where the value goes"
        return
    if "default" in setting:
        probe = {"runtimes": {"r": {"command": [], "settings": {"s": setting}}}, "models": {"m": {"companions": {"mmproj": "x"}}}}
        if problem := errors(probe, "m", "r", {"s": setting["default"]}, []):
            yield f"{at}.default: {problem['s']}"


def _runtime_problems(at: str, runtime: object, ports: dict[int, str]) -> Iterator[str]:
    if not isinstance(runtime, dict):
        yield f"{at}: Must be an object"
        return
    command = runtime.get("command")
    if not _texts(command) or not command or not command[0].strip():
        yield f"{at}.command: Must be a list of texts, starting with the program"
    elif not any("{file}" in item or "{folder}" in item for item in command):
        yield f"{at}.command: Needs {{file}} or {{folder}}, so the runtime knows what to open"
    if "versionCommand" in runtime and not (_texts(runtime["versionCommand"]) and runtime["versionCommand"]):
        yield f"{at}.versionCommand: Must be a list of texts"
    if not _texts(runtime.get("programs", [])):
        yield f"{at}.programs: Must be a list of texts"
    environment = runtime.get("environment", {})
    if not isinstance(environment, dict) or not all(isinstance(v, str) for v in environment.values()):
        yield f"{at}.environment: Must be an object with text values"
    port = runtime.get("port")
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        yield f"{at}.port: Must be a whole number between 1024 and 65535"
    elif port == OWN_PORT:
        yield f"{at}.port: {OWN_PORT} is used by Syncyard itself"
    elif port in ports:
        yield f"{at}.port: {port} is already used by {ports[port]}"
    else:
        ports[port] = at.split(".", 1)[1]
    if not _texts(runtime.get("opens")) or not runtime["opens"]:
        yield f'{at}.opens: Must be a list of file patterns, such as "*.gguf"'
    if not isinstance(runtime.get("ready"), str) or not runtime["ready"].startswith("/"):
        yield f'{at}.ready: Must be an address starting with "/"'
    if not isinstance(runtime.get("page", "/"), str) or not runtime.get("page", "/").startswith("/"):
        yield f'{at}.page: Must be an address starting with "/"'
    if "progress" in runtime and not _finds_two(runtime["progress"]):
        yield f"{at}.progress: Must be a regular expression with two groups: how much is loaded, and how much there is"
    if not isinstance(runtime.get("pi", {}), dict):
        yield f"{at}.pi: Must be an object"
    if not isinstance(runtime.get("settings"), dict):
        yield f"{at}.settings: Must be an object"
    else:
        for key, setting in runtime["settings"].items():
            problems = list(_setting_problems(f"{at}.settings.{key}", setting))
            if key == "context" and not problems and setting["type"] != "number":
                problems = [f"{at}.settings.context.type: Must be number, because harnesses need the context"]
            yield from problems


def _version_problems(at: str, data: dict, model: str, version: object, names: set[str]) -> Iterator[str]:
    if not isinstance(version, dict):
        yield f"{at}: Must be an object"
        return
    name = version.get("name")
    if not isinstance(name, str) or not name.strip():
        yield f"{at}.name: Needs a name"
    elif name.casefold() in names:
        yield f'{at}.name: There is already a version called "{name}"'
    else:
        names.add(name.casefold())
    if not isinstance(version.get("favorite", False), bool):
        yield f"{at}.favorite: Must be true or false"
    runtime, settings, extra = version.get("runtime"), version.get("settings"), version.get("extraArguments", [])
    if not isinstance(settings, dict):
        yield f"{at}.settings: Must be an object"
    if not _texts(extra):
        yield f"{at}.extraArguments: Must be a list of texts"
    if not isinstance(runtime, str) or runtime not in data["runtimes"]:
        yield f"{at}.runtime: There is no runtime called {runtime!r}"
    elif isinstance(settings, dict) and _texts(extra):
        for key, problem in errors(data, model, runtime, settings, extra).items():
            yield f"{at}.{key if key == 'extraArguments' else 'settings.' + key}: {problem}"


def _model_problems(at: str, data: dict, name: str, model: object) -> Iterator[str]:
    if not re.fullmatch(r"[\w.:-]+", name):
        yield f"{at}: A model's name can only have letters, digits and . _ - :"
    if not isinstance(model, dict):
        yield f"{at}: Must be an object"
        return
    if not _is_full(model.get("file")):
        yield f"{at}.file: {FULL_PATH}"
    if not isinstance(model.get("title", ""), str):
        yield f"{at}.title: Must be text"
    for flag in ("thinking", "hidden", "favorite"):
        if not isinstance(model.get(flag, False), bool):
            yield f"{at}.{flag}: Must be true or false"
    if "type" in model and not (isinstance(model["type"], str) and model["type"] in TYPES):
        yield f"{at}.type: Must be one of: {', '.join(TYPES)}"
    companions = model.get("companions", {})
    if not isinstance(companions, dict) or not all(isinstance(v, str) for v in companions.values()):
        yield f"{at}.companions: Must be an object with file paths"
        return
    for key, file in companions.items():
        if file and not _is_full(file):
            yield f"{at}.companions.{key}: {FULL_PATH}"
    versions = model.get("versions")
    if not isinstance(versions, list) or not versions:
        yield f"{at}.versions: Needs at least one version"
        return
    names: set[str] = set()
    for i, version in enumerate(versions):
        yield from _version_problems(f"{at}.versions[{i}]", data, name, version, names)
    if "current" in model and model["current"] not in [v.get("name") for v in versions if isinstance(v, dict)]:
        yield f"{at}.current: There is no version called {model['current']!r}"


def _directory_problem(directories: object) -> str:
    if not isinstance(directories, list):
        return "Must be a list of full paths"
    seen = set()
    for directory in directories:
        if not _is_full(directory):
            return FULL_PATH
        if (path := Path(home(directory))) in seen:
            return f"{directory} is listed twice"
        seen.add(path)
    return ""


def check(data: object) -> list[str]:
    """Every problem, each starting with its place in the file."""
    if not isinstance(data, dict):
        return ["The file: Must hold one object"]
    found = []
    if data.get("schemaVersion") != 2:
        found.append("schemaVersion: Must be 2")
    if problem := _directory_problem(data.get("modelDirectories")):
        found.append(f"modelDirectories: {problem}")
    for part in ("runtimes", "models", "harnesses"):
        if not isinstance(data.get(part), dict):
            found.append(f"{part}: Must be an object")
    if found:
        return found
    ports: dict[int, str] = {}
    for name, runtime in data["runtimes"].items():
        found += _runtime_problems(f"runtimes.{name}", runtime, ports)
    if found:
        return found  # versions can only be checked against sound runtimes
    for name, model in data["models"].items():
        found += _model_problems(f"models.{name}", data, name, model)
    pi = data["harnesses"].get("pi", {"file": "models.json", "models": []})
    if not isinstance(pi, dict) or not isinstance(pi.get("file"), str) or not Path(pi["file"]).name or not _texts(pi.get("models")):
        found.append("harnesses.pi: Needs the path of Pi's models.json and a list of models. Without Pi, leave the path as it is")
    else:
        found += [f"harnesses.pi.models[{i}]: There is no model called {name!r}"
                  for i, name in enumerate(pi["models"]) if name not in data["models"]]
    return found


class Broken(RuntimeError):
    """The file on disk has a mistake, so nothing is saved over it."""


class Store:
    def __init__(self, path: Path, state: Path):
        self.path, self.state = path, state
        self._good = state / "last-good.json"
        self._lock = threading.RLock()
        self._seen: tuple | None = None
        self.error: str | None = None
        self.restorable = False  # whether there has been a setup that worked
        if not path.exists() and not path.is_symlink() and not self._good.exists():
            write_atomic(path, self._text(default()))
        self.data = self._last_good()
        self._seen = ()
        self.refresh()

    @staticmethod
    def _text(data: dict) -> str:
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"

    def _last_good(self) -> dict:
        try:
            data = json.loads(self._good.read_text("utf-8"))
            upgrade(data)
            self.restorable = not check(data)
            return data if self.restorable else default()
        except (OSError, ValueError):
            return default()

    def _signature(self) -> tuple | None:
        try:
            s = self.path.stat()
            return s.st_mtime_ns, s.st_size, s.st_ino
        except OSError:
            return None

    def _read(self) -> tuple[dict | None, str | None, bool]:
        """The setup, or what is wrong with it, and whether it was upgraded."""
        try:
            data = json.loads(self.path.read_text("utf-8"))
        except json.JSONDecodeError as e:
            return None, f"line {e.lineno}, column {e.colno}: {e.msg}", False
        except (OSError, ValueError) as e:
            return None, f"The file can't be read: {e}", False
        upgraded = upgrade(data)
        problems = check(data)
        try:
            self._text(data).encode()
        except UnicodeEncodeError:
            problems.append("The file: Has a character that can't be saved")
        return (None, "\n".join(problems), False) if problems else (data, None, upgraded)

    def refresh(self) -> bool:
        """Pick up a change made outside the app. True if the setup or its error changed."""
        with self._lock:
            seen = self._signature()
            if seen == self._seen:
                return False
            self._seen = seen
            data, error, upgraded = self._read()
            changed = error != self.error or data is not None and data != self.data
            if upgraded:
                try:
                    self._write(data)
                    return changed
                except OSError:
                    pass  # it can't be saved here, and is upgraded again next time
            self.error = error
            if data is not None:
                self.data = data
                self._remember()
            return changed

    def _remember(self) -> None:
        text = self._text(self.data)
        if not self._good.exists() or self._good.read_text("utf-8") != text:
            write_atomic(self._good, text)
        self.restorable = True

    def _write(self, data: dict) -> None:
        text = self._text(data)
        text.encode()  # fails here, before a backup takes the place of an older one
        backup(self.path, self.state / "backups")
        write_atomic(self.path, text)
        self.data, self.error, self._seen = data, None, self._signature()
        self._remember()

    @contextmanager
    def edit(self) -> Iterator[dict]:
        """Change the setup as it is on disk now; nothing is written if the result is wrong."""
        with self._lock:
            self.refresh()
            if self.error:
                raise Broken("The setup file has a mistake, so nothing was saved. Fix it or restore the last good one first.")
            data = copy.deepcopy(self.data)
            yield data
            if problems := check(data):
                raise ValueError("\n".join(problems))
            if data != self.data:
                self._write(data)

    def restore(self) -> None:
        with self._lock:
            if not self.restorable:
                raise Broken("There is no earlier setup that worked.")
            self._write(self.data)
