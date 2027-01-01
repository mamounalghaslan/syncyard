"""Turns a runtime's description and a version's settings into the command that runs a model."""
import functools
import hashlib
import json
import math
import re
from dataclasses import dataclass
from importlib import resources
from pathlib import Path


class CommandError(ValueError):
    """Why no command can be built; the message is shown to the user."""


@dataclass(frozen=True)
class Command:
    argv: list[str]
    environment: dict[str, str]
    port: int
    ready: str

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps([self.argv, sorted(self.environment.items())]).encode()).hexdigest()


def shipped() -> dict[str, dict]:
    files = [f for f in resources.files("syncyard").joinpath("runtimes").iterdir() if f.name.endswith(".json")]
    found = {f.name.removesuffix(".json"): json.loads(f.read_text("utf-8")) for f in files}
    return dict(sorted(found.items(), key=lambda item: item[1]["port"]))


@functools.cache
def _shipped_patterns() -> dict[tuple[str, str], str]:
    return {(name, Path(r["command"][0]).name): r["progress"] for name, r in shipped().items() if "progress" in r}


def progress_pattern(name: str, runtime: dict) -> str | None:
    """What finds the progress in a runtime's log. A setup made before there was such a thing gets the included one."""
    return runtime.get("progress") or _shipped_patterns().get((name, Path(runtime["command"][0]).name))


def home(text: str) -> str:
    return str(Path(text).expanduser()) if text == "~" or text.startswith("~/") else text


def _arguments(setting: dict, value) -> list[str]:
    choices = setting.get("choices")
    return choices[value] if isinstance(choices, dict) else setting["arguments"]


def _flags(runtime: dict) -> set[str]:
    items = list(runtime["command"])
    for setting in runtime["settings"].values():
        items += setting.get("arguments", [])
        if isinstance(setting.get("choices"), dict):
            items += [a for arguments in setting["choices"].values() for a in arguments]
    return {item for item in items if item.startswith("-")}


def finite(value: object) -> bool:
    """Whether it is a number that can be counted with."""
    try:
        return not isinstance(value, bool) and isinstance(value, int | float) and math.isfinite(value)
    except OverflowError:
        return False


def _problem(setting: dict, value, companions: dict) -> str:
    if value is None or value == "":
        return ""
    if setting["type"] == "number":
        if not finite(value):
            return "Must be a number"
        if setting.get("whole") and value != int(value):
            return "Must be a whole number"
        low, high = setting.get("min", -math.inf), setting.get("max", math.inf)
        if low <= value <= high:
            return ""
        if high == math.inf:
            return f"At least {low:,}"
        return f"At most {high:,}" if low == -math.inf else f"Between {low:,} and {high:,}"
    if setting["type"] == "choice":
        if not isinstance(value, str) or value not in setting["choices"]:
            return "Must be one of: " + ", ".join(setting["choices"])
        if any("{mmproj}" in item for item in _arguments(setting, value)) and not companions.get("mmproj"):
            return "This model has no image file"
        return ""
    return "" if isinstance(value, str) else "Must be text"


def errors(config: dict, model: str, runtime: str, settings: dict, extra: list[str]) -> dict[str, str]:
    """What is wrong, by setting; "extraArguments" for the rest of the command line."""
    described = config["runtimes"][runtime]
    companions = config["models"][model].get("companions", {})
    found = {}
    for key, value in settings.items():
        if key not in described["settings"]:
            found[key] = f"{runtime} has no such setting"
        elif problem := _problem(described["settings"][key], value, companions):
            found[key] = problem
    flags = _flags(described)
    if taken := next((f for item in extra if (f := item.split("=")[0]) in flags), None):
        found["extraArguments"] = f"{taken} is already set by the app"
    return found


def build(config: dict, model: str, runtime: str, settings: dict, extra: list[str]) -> Command:
    described, entry = config["runtimes"][runtime], config["models"][model]
    for key, problem in errors(config, model, runtime, settings, extra).items():
        label = described["settings"].get(key, {}).get("label", "Extra arguments" if key == "extraArguments" else key)
        raise CommandError(f"{label}: {problem}")
    file = Path(home(entry["file"]))
    image = entry.get("companions", {}).get("mmproj")
    places = {"file": str(file), "folder": str(file.parent), "name": model, "port": str(described["port"]),
              "mmproj": str(Path(home(image))) if image else ""}

    def fill(item: str, **more: str) -> str:
        return re.sub(r"\{(\w+)\}", lambda m: (places | more).get(m[1], m[0]), item)

    argv = [fill(home(item)) for item in described["command"]]
    for key, setting in described["settings"].items():
        value = settings.get(key)
        if value is not None and value != "":
            text = str(int(value)) if isinstance(value, float) and value == int(value) else str(value)
            argv += [fill(item, value=text) for item in _arguments(setting, value)]
    return Command(argv + list(extra), {k: home(v) for k, v in described.get("environment", {}).items()},
                   described["port"], described["ready"])
