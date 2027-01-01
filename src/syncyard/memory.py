"""What is remembered about runs: how much RAM and VRAM each model held, and the new name of a version that was renamed while it ran."""
import json
import threading
import time
from pathlib import Path

from .files import write_atomic

WORTH = 1.01  # how much a figure has to grow before it is shown and saved


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _good(entry: object) -> bool:
    return (isinstance(entry, dict) and _whole(entry.get("ram")) and (entry.get("vram") is None or _whole(entry["vram"]))
            and all(isinstance(entry.get(key), str) for key in ("version", "runtime", "run")) and isinstance(entry.get("measured"), int | float))


def _read(file: Path) -> dict:
    try:
        read = json.loads(file.read_text("utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return read if isinstance(read, dict) else {}


def _save(file: Path, data: dict) -> None:
    try:
        write_atomic(file, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    except OSError:
        pass  # then it is known until Syncyard stops


class Renamed:
    """The name a run's version has now, if that isn't the one it was started with. Only the last run counts."""

    def __init__(self, file: Path):
        self._file, read = file, _read(file)
        self._run, self._name = (read["run"], read["version"]) if all(isinstance(read.get(k), str) for k in ("run", "version")) else ("", "")

    def name(self, run: str, started: str) -> str:
        return self._name if run and run == self._run else started

    def note(self, run: str, name: str) -> None:
        self._run, self._name = run, name
        _save(self._file, {"run": run, "version": name})


class Memory:
    """The largest figures of each model's last run, in bytes. `models` is never changed, only replaced."""

    def __init__(self, file: Path):
        self._file = file
        self._lock = threading.Lock()
        self.models: dict[str, dict] = {name: e for name, e in _read(file).items() if _good(e)}

    def note(self, model: str, version: str, runtime: str, run: str, ram: int, vram: int | None, last: bool = False) -> None:
        """What a model holds now. After the last look at a run, no later one picks up what grew only a little."""
        with self._lock:
            before = self.models.get(model)
            if before and before["run"] == run:
                now = {"ram": max(ram, before["ram"]), "vram": max((v for v in (vram, before["vram"]) if v is not None), default=None)}
                if not any((now[key] or 0) > (before[key] or 0) * (1 if last else WORTH) for key in now):
                    return
            else:
                now = {"ram": ram, "vram": vram}
            self._keep(model, now | {"version": version, "runtime": runtime, "run": run, "measured": time.time()})

    def renamed(self, model: str, old: str, new: str) -> None:
        with self._lock:
            if (entry := self.models.get(model)) and entry["version"] == old:
                self._keep(model, entry | {"version": new})

    def _keep(self, model: str, entry: dict) -> None:
        self.models = self.models | {model: entry}
        _save(self._file, self.models)
