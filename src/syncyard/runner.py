"""Runs one model as a systemd user service, so it keeps going when Syncyard stops."""
import base64
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from .command import Command
from .scan import EFFORT_NAMES

LOCAL = "127.0.0.1"


LONGEST_LINE, LONGEST_NAME = 1000, 500  # characters; what other programs write can be any length


class RunnerError(RuntimeError):
    """Why a model can't be started or stopped; the message is shown to the user."""


@dataclass(frozen=True)
class Unit:
    state: str  # off, on or failed
    model: str = ""
    version: str = ""
    runtime: str = ""
    port: int = 0
    digest: str = ""
    since: float = 0
    invocation: str = ""
    group: str = ""  # the control group its processes are in


def find_program(name: str) -> str | None:
    path = os.pathsep.join([os.environ.get("PATH", os.defpath), str(Path.home() / ".local/bin")])
    return shutil.which(name, path=path)


def _systemctl(*arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *arguments], capture_output=True, text=True)


class Runner:
    """One fixed unit name means two models can't run at once."""

    def __init__(self, unit: str = "syncyard-model.service"):
        self.unit = unit

    def start(self, command: Command, model: str, version: str, runtime: str) -> str:
        """Start the server and return the ID of this run."""
        program = find_program(command.argv[0])
        if not program:
            raise RunnerError(f"{command.argv[0]} wasn't found. Check the program on the Runtimes page.")
        if self.status().state == "on":
            raise RunnerError("A model is already running.")
        _systemctl("reset-failed", self.unit)
        about = json.dumps({"model": model, "version": version, "runtime": runtime, "port": command.port, "digest": command.digest})
        environment = command.environment | {"SYNCYARD_RUN": base64.urlsafe_b64encode(about.encode()).decode()}
        done = subprocess.run(
            ["systemd-run", "--user", f"--unit={self.unit}", "--expand-environment=no", "--property=TimeoutStopSec=30",
             "--property=Restart=no", *(f"--setenv={k}={v}" for k, v in environment.items()), "--", program, *command.argv[1:]],
            capture_output=True, text=True)
        if done.returncode:
            raise RunnerError(f"The model couldn't be started: {done.stderr.strip()}")
        return done.stderr.rpartition("invocation ID: ")[2].strip() or self.status().invocation

    def stop(self) -> None:
        done = _systemctl("stop", self.unit)
        if done.returncode and self.status().state == "on":
            raise RunnerError(f"The model couldn't be stopped: {done.stderr.strip()}")
        _systemctl("reset-failed", self.unit)

    def status(self) -> Unit:
        shown = _systemctl("show", self.unit, "--timestamp=unix", "-p", "ActiveState,Environment,InvocationID,ExecMainStartTimestamp,ControlGroup").stdout
        facts = dict(line.split("=", 1) for line in shown.splitlines() if "=" in line)
        active = facts.get("ActiveState", "inactive")
        if active == "inactive":
            return Unit("off")
        packed = next((part[13:] for part in facts.get("Environment", "").split() if part.startswith("SYNCYARD_RUN=")), "")
        about = json.loads(base64.urlsafe_b64decode(packed)) if packed else {}
        since = facts.get("ExecMainStartTimestamp", "").removeprefix("@")
        return Unit("failed" if active == "failed" else "on", since=float(since or 0), invocation=facts.get("InvocationID", ""),
                    group=facts.get("ControlGroup", ""), **about)

    def log(self, invocation: str, lines: int = 20) -> list[str]:
        if not invocation:
            return []
        shown = subprocess.run(["journalctl", "--user", f"_SYSTEMD_INVOCATION_ID={invocation}", "-o", "cat", "-n", str(lines), "--no-pager", "-q"],
                               capture_output=True, text=True, errors="replace").stdout
        return [line[:LONGEST_LINE] for line in shown.splitlines()[-lines:]]


def _get(port: int, path: str, timeout: float = 2) -> tuple[int, bytes] | None:
    connection = http.client.HTTPConnection(LOCAL, port, timeout=timeout)
    try:
        connection.request("GET", path)
        answer = connection.getresponse()
        return answer.status, answer.read(1_000_000)
    except (OSError, http.client.HTTPException):
        return None
    finally:
        connection.close()


def ready(port: int, path: str) -> bool:
    answer = _get(port, path)
    return bool(answer) and answer[0] == 200


def listening(port: int) -> bool:
    try:
        socket.create_connection((LOCAL, port), timeout=0.5).close()
        return True
    except OSError:
        return False


def _listening_sockets(proc: Path) -> dict[str, int]:
    """The port of each TCP socket this account listens on, by what a link in a process's fd folder calls it."""
    ports = {}
    for table in ("tcp", "tcp6"):
        try:
            lines = (proc / "net" / table).read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            try:
                if fields[3] == "0A" and int(fields[7]) == os.getuid():
                    ports[f"socket:[{fields[9]}]"] = int(fields[1].rpartition(":")[2], 16)
            except (LookupError, ValueError):
                pass
    return ports


def _goes_by(process: Path) -> list[str]:
    """Its short name, which the kernel cuts to 15 characters, and the last part of its first three command words:
    the server in `python -m server` is only in the third."""
    words = (process / "cmdline").read_bytes().split(b"\0")[:3]
    return [(process / "comm").read_text(errors="replace").strip(), *(os.fsdecode(word).rpartition("/")[2] for word in words)]


def listeners(names: set[str], proc: Path = Path("/proc")) -> list[tuple[str, int]]:
    """The name and port of each server this account runs under one of these names. What can't be read is skipped."""
    ports, found = _listening_sockets(proc), set()
    try:
        processes = [p for p in proc.iterdir() if p.name.isdecimal()]
    except OSError:
        return []
    for process in processes:
        try:
            if process.stat().st_uid != os.getuid():
                continue
            name = next((n for n in _goes_by(process) if n and n in names), None)
            links = list((process / "fd").iterdir()) if name else []
        except OSError:  # it ended meanwhile, or doesn't let itself be read
            continue
        for link in links:
            try:
                port = ports.get(os.readlink(link))
            except OSError:
                continue
            if port:
                found.add((name, port))
    return sorted(found, key=lambda server: (server[1], server[0]))


def served_name(port: int, timeout: float = 2) -> str | None:
    answer = _get(port, "/v1/models", timeout)
    try:
        return str(json.loads(answer[1])["data"][0]["id"])[:LONGEST_NAME]
    except (TypeError, ValueError, LookupError):
        return None


def soon_served_name(port: int) -> str | None:
    """The same for a port that may be anything's, so a server that is slow to answer isn't waited for."""
    return served_name(port, timeout=0.5)


def served_efforts(port: int, name: str) -> tuple[str, ...] | None:
    """The thinking efforts this model takes, if its server lists them the way OpenRouter does."""
    answer = _get(port, "/v1/models")
    try:
        row = next(row for row in json.loads(answer[1])["data"] if row["id"] == name)
        return tuple(e for e in row["reasoning"]["supported_efforts"] if e in EFFORT_NAMES) or None
    except (TypeError, ValueError, LookupError, StopIteration):
        return None


def processes(group: str, root: Path = Path("/sys/fs/cgroup")) -> list[int]:
    """The processes of a control group. Without one there are none: the top folder holds every process of the PC."""
    try:
        return [int(line) for line in (root / group.lstrip("/") / "cgroup.procs").read_text().split()] if group.strip("/") else []
    except (OSError, ValueError):
        return []


def _facts(pids: list[int], file: str, proc: Path) -> Iterator[dict[str, int]]:
    """The first number of each line of a file about each process. One that has ended is skipped."""
    for pid in pids:
        try:
            lines = (proc / str(pid) / file).read_text(errors="replace").splitlines()
        except OSError:
            continue
        words = [line.replace(":", " ").split() for line in lines]
        yield {w[0]: int(w[1]) for w in words if len(w) > 1 and w[1].isdecimal()}


def ram(pids: list[int], proc: Path = Path("/proc")) -> int:
    """Bytes of RAM these processes hold, with the parts of files they have in it."""
    return 1024 * sum(facts.get(key, 0) for facts in _facts(pids, "status", proc) for key in ("RssAnon", "RssFile", "RssShmem"))


def file_read(pids: list[int], proc: Path = Path("/proc")) -> int:
    """Bytes these processes have read from files: into memory of their own, or as parts of files that they hold in RAM."""
    return max(1024 * sum(facts.get("RssFile", 0) for facts in _facts(pids, "status", proc)),
               sum(facts.get("rchar", 0) for facts in _facts(pids, "io", proc)))


def commands(pids: list[int], proc: Path = Path("/proc")) -> list[list[str]]:
    """The command line of each process. One that has ended is skipped."""
    found = []
    for pid in pids:
        try:
            found.append([os.fsdecode(word) for word in (proc / str(pid) / "cmdline").read_bytes().split(b"\0")[:-1]])
        except OSError:
            pass
    return found


def vram(pids: list[int]) -> int | None:
    """Bytes of GPU memory these processes hold, over all cards, or None if that can't be told."""
    if not pids:
        return None
    try:
        done = subprocess.run(["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"],
                              capture_output=True, text=True, timeout=5)
        rows = [line.split(",") for line in done.stdout.splitlines()]
        return None if done.returncode else 2**20 * sum(int(row[1]) for row in rows if int(row[0]) in pids)
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None


def share(pattern: str, lines: list[str]) -> float | None:
    """How much is done, by the last line that says so. The pattern finds the amount done and the whole."""
    for line in reversed(lines):
        if found := re.search(pattern, line):
            try:
                return float(found[1]) / float(found[2])
            except (TypeError, ValueError, ZeroDivisionError):
                return None
    return None


def gpu_memory() -> tuple[int, int] | None:
    """MiB used and in total, over all cards."""
    try:
        shown = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
                               capture_output=True, text=True, timeout=5).stdout
        cards = [[int(n) for n in line.split(",")] for line in shown.splitlines()]
        return (sum(c[0] for c in cards), sum(c[1] for c in cards)) if cards else None
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None
