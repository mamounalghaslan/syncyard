"""Everything the page can do, and the one-second tick that keeps it all in step."""
import copy
import os
import re
import shlex
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from . import kinds
from . import scan as scanner
from .command import CommandError, build, errors, home, progress_pattern
from .config import Broken, Store
from .memory import Memory, Renamed
from .pi import Entry, HarnessError, Pi, Wanted, chosen
from .ratings import HUB, Ratings
from . import theme
from .runner import (Runner, RunnerError, Unit, commands, file_read, find_program, gpu_memory, listeners, listening, processes, ram, ready, served_efforts,
                     served_name, share, soon_served_name, vram)

GPU_EVERY = 2  # seconds between looks at the GPU
PORTS_EVERY = 2  # seconds between looks for servers on other ports


class Refused(RuntimeError):
    """Why something can't be done; the message is shown to the user."""


class App:
    def __init__(self, store: Store, runner: Runner, page: bool = True, hub: str = HUB, theme: Path | None = None):
        self.store, self.runner = store, runner
        self.ratings = Ratings(store.state / "ratings.json", hub)
        self.memory = Memory(store.state / "memory.json")
        self._renamed = Renamed(store.state / "running.json")
        self.page = page  # whether Syncyard serves its own page
        self.theme = theme  # the file with the colours it follows
        self._starting = threading.Lock()  # held while a start is being handled, so a second one is refused
        self._turn = threading.Lock()  # held while looking at the running model or changing it
        self._run: Unit | None = None  # the run being followed
        self._ready = ""  # the ID of the run that has finished loading
        self._exited: Unit | None = None  # a run that ended before it was ready
        self._loaded: tuple[str, float] = ("", 0)  # the run that loads, and the largest share seen of it
        self._notice: str | None = None
        self._scan = scanner.Scan([], 0, 0)
        self._gpu: tuple[float, tuple[int, int] | None] = (-GPU_EVERY, None)
        self._other_port: tuple[float, dict | None] = (-PORTS_EVERY, None)
        self._looking = threading.Lock()  # held while looking at other ports, so only one request waits for that
        self._version_texts: dict[tuple, str] = {}
        self._revision, self._shown = time.time_ns() // 1_000_000, None  # higher than before a restart, so the page notices
        self._revision_lock = threading.Lock()

    # ---- Looking things up

    @property
    def pi(self) -> Pi:
        return Pi(Path(home(self.store.data["harnesses"].get("pi", {}).get("file", "~/.pi/agent/models.json"))), self.store.state)

    def _model(self, name: str, data: dict | None = None) -> dict:
        try:
            return (data or self.store.data)["models"][name]
        except KeyError:
            raise Refused(f"There is no model called {name}.") from None

    def _version(self, model: str, name: str, data: dict | None = None) -> dict:
        for version in self._model(model, data)["versions"]:
            if version["name"] == name:
                return version
        raise Refused(f"{model} has no version called {name}.")

    def _runtime(self, name: str, data: dict | None = None) -> dict:
        try:
            return (data or self.store.data)["runtimes"][name]
        except KeyError:
            raise Refused(f"There is no runtime called {name}.") from None

    @contextmanager
    def _edit(self) -> Iterator[dict]:
        try:
            with self.store.edit() as data:
                yield data
        except ValueError as e:
            # "place: problem" on each line; whoever pressed the button knows the place
            raise Refused("\n".join(line.partition(": ")[2] or line for line in str(e).splitlines())) from None

    @staticmethod
    def _split(extra: str) -> list[str]:
        try:
            return shlex.split(extra)
        except ValueError:
            raise Refused("A quote isn't closed") from None

    # ---- Starting and stopping

    def start(self, model: str, version: str) -> None:
        if not self._starting.acquire(blocking=False):
            raise Refused("A model is already loading. Unload it first, or wait until it's ready.")
        try:
            self.store.refresh()
            self.rescan()
            with self._turn:
                self._start(model, version)
        finally:
            self._starting.release()

    def _start(self, model: str, version: str) -> None:
        data, unit = self.store.data, self.runner.status()
        if unit.state == "on" and not self._is_ready(unit):
            raise Refused("A model is already loading. Unload it first, or wait until it's ready.")
        saved = self._version(model, version, data)
        command = build(data, model, saved["runtime"], saved["settings"], saved.get("extraArguments", []))
        if not os.path.exists(self._path(data, model)):
            if folder := self._away(data, model):
                raise Refused(f"{model}'s folder isn't connected: {folder}")
            raise Refused(f"{model}'s file is missing: {data['models'][model]['file']}")
        if not find_program(command.argv[0]):
            raise Refused(f"{command.argv[0]} wasn't found. Check the program on the Runtimes page.")
        if outside := self._outside(unit):
            raise Refused(f"{outside['model'] or 'Something'} is already running on port {outside['port']}, and Syncyard "
                          "didn't start it. Stop it where you started it, then try again.")
        self._notice = self._exited = self._run = None
        if unit.state != "off":
            self._measure(unit, last=True)
            self.runner.stop()
        invocation = self.runner.start(command, model, version, saved["runtime"])
        self._run = Unit("on", model, version, saved["runtime"], command.port, command.digest, time.time(), invocation)

    def stop(self) -> None:
        with self._turn:
            self._measure(self.runner.status(), last=True)
            self._notice = self._exited = self._run = None
            self.runner.stop()

    def tick(self) -> None:
        """Pick up edits to the setup file, and follow the model from loading to ready."""
        self.store.refresh()
        if not self._turn.acquire(blocking=False):
            return
        try:
            unit = self.runner.status()
            if unit.state == "on":
                self._run = unit
                if not self._is_ready(unit) and ready(unit.port, self._ready_address(unit)):
                    self._finish(unit)
                    self._measure(unit)
            elif unit.state == "off" and self._run:
                if self._run.invocation != self._ready:
                    self._exited = self._run
                self._run = None
        finally:
            self._turn.release()

    def _is_ready(self, unit: Unit) -> bool:
        return unit.invocation == self._ready

    def _ready_address(self, unit: Unit) -> str:
        return self.store.data["runtimes"].get(unit.runtime, {}).get("ready", "/health")

    def _finish(self, unit: Unit) -> None:
        """The model answers: this version is now the one harnesses are told about."""
        self._ready = unit.invocation
        try:
            with self._edit() as data:
                entry, version = data["models"].get(unit.model), self._running_version(unit, data)
                if not entry or not version:
                    return
                entry["current"] = version["name"]
                # Edited since it started: the server doesn't have these settings, so Pi isn't told
                same = self._digest(data, unit.model, version) == unit.digest
                if same and unit.model in data["harnesses"].get("pi", {}).get("models", []):
                    try:
                        self._tell(data, unit.model, running=unit)
                    except HarnessError as e:
                        self._notice = f"The model runs, but Pi wasn't updated. {e}"
        except (Refused, Broken, OSError) as e:
            self._notice = f"The model runs, but that couldn't be saved. {e}"

    def _measure(self, unit: Unit, last: bool = False) -> None:
        """Remember what a model that is ready holds in memory. Trouble with that never keeps one from starting or stopping."""
        if unit.state != "on" or not self._is_ready(unit):
            return
        try:
            pids = processes(unit.group)
            held, on_gpu = ram(pids), vram(pids)
            # The next model has the same unit: what was read belongs to this run only if it is still there
            if held and self.runner.status().invocation == unit.invocation:
                version = self._running_version(unit, self.store.data)
                self.memory.note(unit.model, version["name"] if version else unit.version, unit.runtime, unit.invocation, held, on_gpu, last)
        except (OSError, ValueError):
            pass

    def _progress(self, unit: Unit, data: dict) -> float | None:
        """How much of a model has loaded, if that can be told. It never goes back, and only an answer means all of it."""
        try:
            described = data["runtimes"].get(unit.runtime)
            if described and (pattern := progress_pattern(unit.runtime, described)):
                seen = share(pattern, self.runner.log(unit.invocation, 50))
            else:
                pids, size = processes(unit.group), self._disk(data, unit.model)
                if size:
                    size -= scanner.on_demand(self._path(data, unit.model), commands(pids))
                seen = file_read(pids) / size if size > 0 else None
        except (OSError, ValueError):
            seen = None
        run, most = self._loaded
        if seen is None:
            return most if run == unit.invocation else None
        self._loaded = unit.invocation, max(0, min(seen, 0.99), most if run == unit.invocation else 0)
        return self._loaded[1]

    def _disk(self, data: dict, model: str) -> int:
        """The size of a model on disk, with all its parts."""
        if model not in data["models"]:
            return 0
        place = scanner.real(data["models"][model]["file"])
        seen = next((m.size for m in self._scan.models if scanner.real(m.file) == place), 0)
        return seen or self._size(self._path(data, model)) or 0

    def _running_version(self, unit: Unit, data: dict) -> dict | None:
        """The saved version that runs, also after it was renamed."""
        versions = data["models"].get(unit.model, {}).get("versions", [])
        name = self._renamed.name(unit.invocation, unit.version)
        return next((v for v in versions if v["name"] == name), None) or next(
            (v for v in versions if self._digest(data, unit.model, v) == unit.digest), None)

    @staticmethod
    def _digest(data: dict, model: str, version: dict) -> str:
        try:
            return build(data, model, version["runtime"], version["settings"], version.get("extraArguments", [])).digest
        except CommandError:
            return ""

    def _outside(self, unit: Unit) -> dict | None:
        """A server on one of the described ports that Syncyard didn't start."""
        for name, runtime in self.store.data["runtimes"].items():
            port = runtime["port"]
            if not (unit.state == "on" and unit.port == port) and listening(port):
                return {"model": served_name(port) or "", "runtime": name, "port": port}
        return None

    def _elsewhere(self, unit: Unit) -> dict | None:
        """A model server on any other port that Syncyard didn't start. It's only shown, and never blocks a start."""
        if self._looking.acquire(blocking=False):  # or else the last answer will do
            try:
                now = time.monotonic()
                if now - self._other_port[0] >= PORTS_EVERY:
                    self._other_port = (now, self._look_elsewhere(unit))
            finally:
                self._looking.release()
        return self._other_port[1]

    def _look_elsewhere(self, unit: Unit) -> dict | None:
        runtimes = self.store.data["runtimes"]
        programs: dict[str, str] = {}
        for name, runtime in runtimes.items():
            for program in runtime.get("programs", [Path(runtime["command"][0]).name]):
                programs.setdefault(program, name)
        known = {unit.port, *(runtime["port"] for runtime in runtimes.values())}  # Syncyard's own run, and what _outside looks at
        for program, port in listeners(set(programs)):
            if port not in known and (model := soon_served_name(port)):
                return {"model": model, "runtime": programs[program], "port": port}
        return None

    # ---- What the page shows

    def state(self, gpu: bool = True) -> dict:
        data, unit = self.store.data, self.runner.status()
        shown = {"state": "off", "model": "", "title": "", "version": "", "runtime": "", "port": 0, "page": "/", "since": 0,
                 "older": False, "canRestart": False, "log": [], "context": 0, "progress": None, "frontend": self.page}
        run = unit if unit.state != "off" else self._exited
        if run:
            version = self._running_version(run, data)
            shown |= {"model": run.model, "title": data["models"].get(run.model, {}).get("title") or run.model, "runtime": run.runtime,
                      "version": version["name"] if version else run.version, "port": run.port, "since": run.since}
        if unit.state == "on":
            older = self._waits(data, run.model, unit)
            # An edited version doesn't say what the server was started with
            if not older and "context" not in (told := self._told(data, run.model, version))["guessed"]:
                shown["context"] = told["context"]
            loads = not self._is_ready(unit)
            shown |= {"state": "loading" if loads else "running", "older": older, "canRestart": older and bool(version) and not loads,
                      "progress": self._progress(unit, data) if loads else None}
        elif run:
            shown |= {"state": "failed", "log": self.runner.log(run.invocation), "canRestart": bool(version)}
        elif outside := self._outside(unit) or self._elsewhere(unit):
            shown |= {"state": "outside", "title": outside["model"]} | outside
        shown["page"] = data["runtimes"].get(shown["runtime"], {}).get("page", "/")
        memory = self._gpu_memory(unit) if gpu else None
        return shown | {"gpu": {"used": memory[0], "total": memory[1]} if memory else None, "notice": self._notice, "theme": theme.stamp(self.theme),
                        "configError": self.store.error, "canRestore": self.store.restorable, "ratings": self.ratings.progress(), "revision": self._current_revision()}

    def _gpu_memory(self, unit: Unit) -> tuple[int, int] | None:
        if time.monotonic() - self._gpu[0] >= GPU_EVERY:
            self._gpu = (time.monotonic(), gpu_memory())
            self._measure(unit)
        return self._gpu[1]

    def _current_revision(self) -> int:
        def stamp(path: Path):
            try:
                s = path.stat()
                return s.st_mtime_ns, s.st_size, s.st_ino
            except OSError:
                return None
        file = self.pi.file
        with self._revision_lock:
            programs = [find_program(home(r["command"][0])) for r in self.store.data["runtimes"].values()]
            ratings, memory = self.ratings.models, self.memory.models
            shown = (programs, id(self.store.data), self.store.error, id(self._scan), id(ratings), id(memory), stamp(file), stamp(file.with_name("settings.json")))
            if shown != self._shown:
                # Keep what was compared, so its id can't be given to something new
                self._shown, self._kept = shown, (self.store.data, self._scan, ratings, memory)
                self._revision += 1
            return self._revision

    @staticmethod
    def _cards(data: dict) -> Iterator[tuple[str, dict, str]]:
        """The models that are shown, each with its listed folder: not the hidden ones, nor those under no listed folder."""
        for name, entry in data["models"].items():
            if not entry.get("hidden") and (folder := scanner.holder(entry["file"], data["modelDirectories"])):
                yield name, entry, folder

    def overview(self) -> dict:
        data, found = self.store.data, {scanner.real(m.file): m for m in self._scan.models}
        try:
            entries, error = self.pi.entries(), None
        except HarnessError as e:
            entries, error = [], str(e)
        linked = data["harnesses"].get("pi", {}).get("models", [])
        by_name = {name: e for name in data["models"] if (e := self._chosen(data, entries, name))}
        models, ratings, memory = [], self.ratings.models, self.memory.models
        for name, entry, folder in self._cards(data):
            size, seen = self._size(self._path(data, name)), found.get(scanner.real(entry["file"]))
            versions = [{"extraArguments": [], "favorite": False} | v | {"told": self._told(data, name, v)} for v in entry["versions"]]
            kind = entry.get("type") or self._type(entry, seen, folder, versions)
            models.append({
                "name": name, "title": self._title(name, entry), "file": entry["file"], "missing": size is None,
                "folder": folder, "away": size is None and bool(self._away(data, name)),
                "family": family.parts[0] if (family := scanner.below(entry["file"], folder)) and len(family.parts) > 1 else "",
                "size": seen.size if seen else size or 0, "favorite": entry.get("favorite", False),
                "rating": {key: ratings[name][key] for key in ("page", "likes")} if name in ratings else None,
                "memory": {key: memory[name][key] for key in ("ram", "vram", "version", "runtime", "measured")} if name in memory else None,
                "new": "current" not in entry, "thinking": entry.get("thinking", False), "companions": entry.get("companions", {}),
                "type": kind, "context": seen.context if seen and type(seen.context) is int else None,
                "tools": bool(seen and seen.tools) and kind in ("llm", "vlm"),  # only a model that chats calls them
                "runtimes": scanner.openers(Path(entry["file"]), data["runtimes"]), "current": entry.get("current"),
                "versions": versions,
                "harness": {"in": name in by_name, "linked": name in linked,
                            "differences": self._differences(data, name, by_name[name]) if name in by_name else []}})
        default, lost = self.pi.default(), self.pi.lost_default()
        pi = {"file": str(self.pi.file), "error": error,
              "lostDefault": f"Pi's default model, {lost[1]}, isn't in its provider {lost[0]} any more. Pick a default again in Pi: "
                             "until then it uses any other model it has a key for, also one in the cloud." if lost else "",
              "entries": [self._row(data, e, linked, by_name.get(e.name)) | {"isDefault": e.name == default[1] and default[0] in ("", e.provider)} for e in entries]
              + [{"name": name, "provider": "", "model": name, "runtime": self._told_version(data, name)["runtime"], "context": 0, "state": "not in Pi yet",
                  "differences": [], "note": "", "isDefault": False} for name in linked if name not in by_name and not error]}
        runtimes = {name: r | {"program": self._lead_text(r["command"]), "programFound": bool(find_program(home(r["command"][0]))),
                               "versionText": self._version_text(r)} for name, r in data["runtimes"].items()}
        return {"configFile": str(self.store.path),
                "modelDirectories": [{"path": path, "error": self._scan.errors.get(path, ""),
                                      "drive": asdict(drive) if (drive := self._scan.drives.get(path)) else None} for path in data["modelDirectories"]],
                "unopened": self._scan.unopened, "downloading": self._scan.downloading, "runtimes": runtimes, "models": models,
                "others": [asdict(other) for other in self._scan.others], "harnesses": {"pi": pi}}

    @staticmethod
    def _type(entry: dict, seen: scanner.Found | None, folder: str, versions: list[dict]) -> str:
        """The type of a model whose entry doesn't say: what the scan found, or what its name gives away while its file can't be seen."""
        kind = seen.type if seen else kinds.named(str(scanner.below(entry["file"], folder))) or "llm"
        sees = entry.get("companions", {}).get("mmproj") or any(v["told"]["images"] for v in versions)
        return "vlm" if kind == "llm" and sees else kind

    def _version_text(self, runtime: dict) -> str:
        command = [home(item) for item in runtime.get("versionCommand", [])]
        # The program being run is the one the command names, wherever it was pointed at
        if command and runtime["versionCommand"][0] == Path(runtime["command"][0]).name:
            command[0] = home(runtime["command"][0])
        program = find_program(command[0]) if command else None
        if not program:
            return ""
        key = (program, os.stat(program).st_mtime_ns, *command[1:])
        if key not in self._version_texts:
            environment = os.environ | {k: home(v) for k, v in runtime.get("environment", {}).items()}
            try:
                done = subprocess.run([program, *command[1:]], capture_output=True, text=True, timeout=5, env=environment)
                lines = (done.stdout.strip() or done.stderr.strip()).splitlines()
            except (OSError, subprocess.TimeoutExpired):
                lines = []
            self._version_texts[key] = lines[0][:100] if lines else ""
        return self._version_texts[key]

    # ---- Versions

    def preview(self, model: str, runtime: str, settings: dict, extra: str) -> dict:
        data = self.store.data
        self._model(model, data), self._runtime(runtime, data)
        problems = {}
        try:
            arguments = self._split(extra)
        except Refused as e:
            arguments, problems = [], {"extraArguments": str(e)}
        problems = errors(data, model, runtime, settings, arguments) | problems
        good = {k: v for k, v in settings.items() if k not in problems}
        return {"command": build(data, model, runtime, good, [] if "extraArguments" in problems else arguments).argv, "errors": problems}

    def _given(self, data: dict, model: str, runtime: str, settings: dict, arguments: list[str]) -> dict:
        """The settings without the empty ones, if they make a command."""
        self._runtime(runtime, data)
        settings = {k: v for k, v in settings.items() if v != "" and v is not None}
        try:
            build(data, model, runtime, settings, arguments)
        except CommandError as e:
            raise Refused(str(e)) from None
        return settings

    def save_version(self, model: str, name: str, runtime: str, settings: dict, extra: str) -> str:
        """Save settings as a new version."""
        arguments = self._split(extra)
        with self._edit() as data:
            entry = self._model(model, data)
            settings = self._given(data, model, runtime, settings, arguments)
            taken, name, n = {v["name"].casefold() for v in entry["versions"]}, name.strip(), len(entry["versions"]) + 1
            if not name:
                while f"version {n}" in taken:
                    n += 1
                name = f"Version {n}"
            entry["versions"].append({"name": name, "runtime": runtime, "settings": settings, "extraArguments": arguments})
        return name

    def update_version(self, model: str, name: str, runtime: str, settings: dict, extra: str) -> None:
        """Change a version in place. A server that runs with it isn't touched."""
        arguments = self._split(extra)
        with self._edit() as data:
            version = self._version(model, name, data)
            settings = self._given(data, model, runtime, settings, arguments)
            if version["runtime"] != runtime:
                raise Refused(f"{name} is for {version['runtime']}, not for {runtime}. Save these settings as a new version.")
            version["settings"], version["extraArguments"] = settings, arguments

    def delete_version(self, model: str, name: str) -> None:
        with self._turn, self._edit() as data:  # so that it isn't started meanwhile
            entry, version, unit = self._model(model, data), self._version(model, name, data), self.runner.status()
            if len(entry["versions"]) == 1:
                raise Refused(f"{name} is the only version of this model, and a model needs one.")
            if unit.state == "on" and unit.model == model and self._running_version(unit, data) is version:
                raise Refused(f"{name} is in use. Unload it first, then delete it.")
            entry["versions"].remove(version)
            if entry.get("current") == name:
                entry["current"] = entry["versions"][-1]["name"]

    def rename_version(self, model: str, old: str, new: str) -> None:
        with self._turn:  # so that it isn't started meanwhile
            unit = self.runner.status()
            run = unit if unit.state != "off" else self._exited
            with self._edit() as data:
                version = self._version(model, old, data)
                runs = run and run.model == model and self._running_version(run, data) is version
                version["name"] = new.strip()
                if data["models"][model].get("current") == old:
                    data["models"][model]["current"] = new.strip()
            if runs:
                self._renamed.note(run.invocation, new.strip())
        self.memory.renamed(model, old, new.strip())

    def set_favorite(self, model: str, version: str, favorite: bool) -> None:
        """Star a version or, without one, the model: every file that is shown under its title."""
        with self._edit() as data:
            if version:
                starred = [self._version(model, version, data)]
            else:
                title = self._title(model, self._model(model, data))
                starred = [entry for name, entry in data["models"].items() if self._title(name, entry) == title and not entry.get("hidden")]
            for item in starred:
                item.pop("favorite", None)
                if favorite:
                    item["favorite"] = True

    @staticmethod
    def _title(name: str, entry: dict) -> str:
        return entry.get("title") or name

    def refresh_ratings(self) -> None:
        """Ask Hugging Face how many likes the models' pages have. Nothing else in Syncyard goes online."""
        data = self.store.data
        if not self.ratings.refresh([(name, self._path(data, name), Path(home(folder))) for name, _, folder in self._cards(data)]):
            raise Refused("Ratings are being checked already.")

    # ---- Harnesses

    def _told_version(self, data: dict, model: str) -> dict:
        """The version harnesses are told about: the one last started, or else the newest."""
        versions = data["models"][model]["versions"]
        return next((v for v in versions if v["name"] == data["models"][model].get("current")), versions[-1])

    def _told(self, data: dict, model: str, version: dict) -> dict:
        """What a harness would be told about this version."""
        described = data["runtimes"][version["runtime"]]
        context = version["settings"].get("context")
        guessed = {key for key in ("context", "images") if key not in described["settings"]}
        if not context:  # left to the runtime, which then uses the model's own
            path = self._path(data, model)
            context = scanner.own_context(path) or described["settings"].get("context", {}).get("default") or 32768
            if not os.path.exists(path):  # such as on a drive that isn't connected: the file can't say, so what Pi has stays
                guessed.add("context")
        return {"port": described["port"], "context": int(context), "images": version["settings"].get("images", "off") not in ("off", ""),
                "guessed": tuple(sorted(guessed))}

    def _port(self, data: dict, model: str) -> int:
        return data["runtimes"][self._told_version(data, model)["runtime"]]["port"]

    def _tell(self, data: dict, *models: str, running: Unit | None = None) -> None:
        self.pi.put(*(self._wanted(data, model, running) for model in models), ports={model: self._port(data, model) for model in data["models"]},
                    used=[r["port"] for r in data["runtimes"].values()])

    def _wanted(self, data: dict, model: str, running: Unit | None = None) -> Wanted:
        version, entry = self._told_version(data, model), data["models"][model]
        how = scanner.thinking(self._path(data, model))
        if not how and running and (running.state, running.model, running.runtime) == ("on", model, version["runtime"]) and self._is_ready(running):
            efforts = served_efforts(running.port, model)  # the file doesn't say, but its server may
            how = scanner.Thinking(False, efforts) if efforts else None
        return Wanted(name=model, title=entry.get("title") or model, runtime=version["runtime"], thinking=entry.get("thinking", False),
                      how=how, options=data["runtimes"][version["runtime"]].get("pi", {}), **self._told(data, model, version))

    def _chosen(self, data: dict, entries: list[Entry], model: str) -> Entry | None:
        return chosen(entries, model, self._port(data, model))

    def _differences(self, data: dict, model: str, entry: Entry) -> list[dict]:
        told = self._told(data, model, self._told_version(data, model))
        return [{"field": label, "from": getattr(entry, key), "to": told[key]}
                for key, label in (("port", "Port"), ("context", "Context"), ("images", "Images")) if key not in told["guessed"] and getattr(entry, key) != told[key]]

    def _row(self, data: dict, entry: Entry, linked: list[str], counts: Entry | None) -> dict:
        runtime = next((name for name, r in data["runtimes"].items() if r["port"] == entry.port), f"port {entry.port}")
        row = {"name": entry.name, "provider": entry.provider, "model": None, "runtime": runtime, "context": entry.context, "state": "no model file", "differences": [], "note": ""}
        if entry.name not in data["models"]:
            return row
        if entry != counts:
            return row | {"state": "another copy", "note": f"In Pi's provider {entry.provider}; Syncyard looks after the one in {counts.provider}"}
        differences = self._differences(data, entry.name, entry)
        told = self._told(data, entry.name, self._told_version(data, entry.name))
        context = entry.context if "context" in told["guessed"] else told["context"]
        if context and entry.max_tokens > context:
            row["note"] = f"Pi's output limit for it, {entry.max_tokens:,}, is larger than the context"
        return row | {"model": entry.name, "differences": differences,
                      "state": "not synced" if entry.name not in linked else "out of date" if differences else "matches"}

    def _waits(self, data: dict, model: str, unit: Unit) -> bool:
        """Whether the model runs on other settings than the saved ones, which are what Pi would be told."""
        if unit.state != "on" or unit.model != model:
            return False
        version = self._running_version(unit, data)
        return not version or self._digest(data, model, version) != unit.digest

    def harness_put(self, model: str) -> None:
        with self._edit() as data:
            self._model(model, data)
            unit = self.runner.status()
            if self._waits(data, model, unit):
                raise Refused(f"{model} still runs on older settings, and Pi would be told the new ones. Restart it first.")
            self._tell(data, model, running=unit)
            models = data["harnesses"].setdefault("pi", {"file": "~/.pi/agent/models.json", "models": []})["models"]
            if model not in models:
                models.append(model)

    def harness_update_all(self) -> None:
        """Bring every linked model up to date, but not one that still runs on older settings: a restart does that."""
        with self._edit() as data:
            unit = self.runner.status()
            self._tell(data, *(name for name in data["harnesses"].get("pi", {}).get("models", []) if not self._waits(data, name, unit)))

    def harness_remove(self, name: str, provider: str) -> None:
        """Remove one entry; without a provider, only stop looking after the model."""
        with self._edit() as data:
            entries, models = self.pi.entries(), data["harnesses"].get("pi", {}).get("models", [])
            counts = self._chosen(data, entries, name) if name in data["models"] else None
            if provider:
                gone = next((e for e in entries if (e.name, e.provider) == (name, provider)), None)
                self.pi.remove(name, provider, leftover=name not in models or bool(counts and gone) and (gone != counts or gone.port != self._port(data, name)))
            if name in models and (not counts or counts.provider == provider):
                models.remove(name)

    # ---- Setup

    def save_runtime(self, name: str, program: str, port: int) -> None:
        with self._edit() as data:
            runtime = self._runtime(name, data)
            if program.strip() != self._lead_text(runtime["command"]):
                runtime["command"] = self._program(program) + runtime["command"][len(self._lead(runtime["command"])):]
            self.pi.see([runtime["port"]])
            runtime["port"] = port

    @staticmethod
    def _lead(command: list[str]) -> list[str]:
        """The program and what belongs to it, such as `llama serve`: everything before the first option."""
        end = next((i for i, item in enumerate(command) if i and (item.startswith("-") or "{" in item)), len(command))
        return command[:end]

    def _lead_text(self, command: list[str]) -> str:
        return " ".join(item if re.fullmatch(r"[\w@%+=:,./~-]+", item) else shlex.quote(item) for item in self._lead(command))

    def _program(self, text: str) -> list[str]:
        whole = text.strip()
        if find_program(home(whole)):
            return [whole]  # a path may have spaces in it
        parts = self._split(whole) or [""]
        if self._lead(parts) != parts:
            raise Refused("Only the program goes here, without options. Those are in the setup file, or use Add runtime.")
        if len(parts) > 1 and whole.startswith(("/", "~/")) and not find_program(home(parts[0])):
            raise Refused(f"{parts[0]} wasn't found. If the path has a space in it, put the path in quotes.")
        return parts

    def add_runtime(self, name: str, command: str, port: int, opens: str, ready: str) -> None:
        name, parts = name.strip(), self._split(command)
        if not name:
            raise Refused("The runtime needs a name.")
        with self._edit() as data:
            if name.casefold() in (n.casefold() for n in data["runtimes"]):
                raise Refused(f"There is already a runtime called {name}.")
            data["runtimes"][name] = {"command": parts, "environment": {}, "port": port, "opens": opens.replace(",", " ").split(),
                                      "ready": ready.strip() or "/health", "page": "/", "settings": {}}
        self.rescan()

    @staticmethod
    def _directory(path: str) -> str:
        """A full path to a directory on this PC, as written, without a slash at the end."""
        path = path.strip()
        if path and not Path(home(path)).is_absolute():
            raise Refused("Write the full path, starting with / or ~/.")
        if not path or not Path(home(path)).is_dir():
            raise Refused(f"{path or 'That'} isn't a folder on this PC.")
        return path.rstrip("/") or "/"

    def add_model_directory(self, path: str) -> None:
        path = self._directory(path)
        with self._edit() as data:
            if scanner.real(path) in map(scanner.real, data["modelDirectories"]):
                raise Refused(f"{path} is already one of your model folders.")
            data["modelDirectories"].append(path)
        self.rescan()

    def change_model_directory(self, old: str, new: str) -> None:
        """Say where a folder is now: the model files at or below it get the new start. No file is touched."""
        old = old.strip()
        with self._edit() as data:
            listed = data["modelDirectories"]
            if not Path(home(old)).is_absolute() or all(scanner.below(old, folder) is None for folder in listed):
                raise Refused(f"{old or 'That'} isn't one of your model folders.")
            new = self._directory(new)

            def moved(file: str) -> str:
                below = scanner.below(file, old)
                return file if below is None else str(Path(new) / below)

            models = data["models"]
            places = {name: scanner.real(entry["file"]) for name, entry in models.items()}
            files = {name: moved(entry["file"]) for name, entry in models.items()}
            # Every refusal comes before anything is changed: a model must keep its own file
            replaced = set()  # entries a scan made for files that were moved already
            for name, file in files.items():
                target, was = scanner.real(file), models[name]["file"]
                if name in replaced or target == places[name]:
                    continue
                for other in [n for n, place in places.items() if place == target]:
                    if os.path.exists(home(was)):
                        raise Refused(f"{file} already belongs to {other}, and {was} is still there too. "
                                      "Move that one somewhere else first, then change the folder again.")
                    if not self._untouched(data, other):
                        raise Refused(f"{file} already belongs to {other}, which has been used or set up already. "
                                      f"Remove {name} or {other} from the setup file, then change the folder again.")
                    replaced.add(other)
            for name, file in files.items():
                was = models[name]["file"]
                if name not in replaced and file != was and os.path.exists(home(was)) and not os.path.exists(home(file)):
                    raise Refused(f"{was} is still in {old}, and not in {new}. Move the folder first, then change it here.")
            for name, entry in models.items():
                if name in replaced:
                    entry["hidden"] = True  # its file is another entry's now, and entries are never removed
                    continue
                entry["file"] = files[name]
                if companions := entry.get("companions"):
                    entry["companions"] = {key: moved(image) for key, image in companions.items()}
            already = any(self._same(folder, new) and not self._same(folder, old) for folder in listed)
            kept = []
            for folder in listed:
                if not self._same(folder, old):
                    kept.append(folder)
                elif not already and new not in kept:
                    kept.append(new)
            data["modelDirectories"] = kept
        self.rescan()

    def remove_model_directory(self, path: str) -> None:
        """Stop looking in a folder. Its models keep their entries."""
        path = path.strip()
        with self._edit() as data:
            kept = [folder for folder in data["modelDirectories"] if Path(home(folder)) != Path(home(path))]
            if len(kept) == len(data["modelDirectories"]):
                raise Refused(f"{path or 'That'} isn't one of your model folders.")
            data["modelDirectories"] = kept
        self.rescan()

    def restore_config(self) -> None:
        self.store.restore()

    def rescan(self) -> None:
        data = self.store.data
        found = scanner.scan_all(data["modelDirectories"], data["runtimes"], time.time())
        if found != self._scan:
            self._scan = found
        if not self.store.error and scanner.adopt(copy.deepcopy(data), found):
            try:
                with self._edit() as latest:
                    scanner.adopt(latest, found)
            except Broken:
                pass  # the file was changed meanwhile; the next scan tries again
            except Refused as e:
                self._notice = f"New models couldn't be added. {e}"

    @staticmethod
    def _size(path: Path) -> int | None:
        try:
            return path.stat().st_size
        except OSError:
            return None

    @staticmethod
    def _path(data: dict, model: str) -> Path:
        return Path(home(data["models"][model]["file"]))

    @staticmethod
    def _same(folder: str, other: str) -> bool:
        """Whether two paths name one folder, as written or through links."""
        return Path(home(folder)) == Path(home(other)) or scanner.real(folder) == scanner.real(other)

    @staticmethod
    def _untouched(data: dict, model: str) -> bool:
        """Whether an entry is as a scan made it: only the starting settings, never run, no star, and linked to no harness."""
        entry = data["models"][model]
        first = entry["versions"][0]
        made = scanner.starting(data, model, first["runtime"], scanner.own_context(Path(home(entry["file"]))))
        if (first["settings"], first.get("extraArguments", [])) != (made["settings"], made["extraArguments"]):
            return False
        linked = any(model in (harness.get("models") or []) for harness in data["harnesses"].values() if isinstance(harness, dict))
        starred = any(item.get("favorite") for item in (entry, *entry["versions"]))
        return [version["name"] for version in entry["versions"]] == [scanner.STARTING] and "current" not in entry and not linked and not starred

    def _away(self, data: dict, model: str) -> str:
        """The listed folder that isn't connected and keeps the model's file from being seen, or nothing."""
        return scanner.away(data["models"][model]["file"], data["modelDirectories"], self._scan.errors)
