import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

from syncyard import drives
from syncyard.app import App
from syncyard.config import Store
from syncyard.runner import Runner
from syncyard.web import serve

FAKE_SERVER = str(Path(__file__).with_name("fake_server.py"))
NO_HUB = "http://127.0.0.1:9"  # nobody answers there, so no test can go online


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait(condition, seconds: float = 10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if result := condition():
            return result
        time.sleep(0.05)
    raise AssertionError("waited too long")


def number(label: str, flag: str, low: float, high: float, **more) -> dict:
    return {"label": label, "group": "loading", "type": "number", "min": low, "max": high, "arguments": [flag, "{value}"], **more}


@pytest.fixture(autouse=True)
def no_drives(tmp_path_factory, monkeypatch):
    """No test sees the drives of the PC it runs on."""
    folder = tmp_path_factory.mktemp("drives")
    for name in ("MOUNTS", "EXPECTED"):
        (folder / name).touch()
        monkeypatch.setattr(drives, name, folder / name)


@pytest.fixture
def config(tmp_path) -> dict:
    models = tmp_path / "models"
    models.mkdir()
    for name in ("a.fake", "b.fake"):
        (models / name).touch()

    def model(name: str) -> dict:
        return {"title": name.upper(), "file": f"{models}/{name}.fake", "companions": {}, "thinking": False,
                "versions": [{"name": "First", "runtime": "fake", "settings": {"context": 2048}, "extraArguments": []}]}

    return {
        "schemaVersion": 2,
        "modelDirectories": [str(models)],
        "runtimes": {"fake": {
            "command": [sys.executable, FAKE_SERVER, "--file", "{file}", "--name", "{name}", "--port", "{port}"],
            "programs": ["fake_server.py"],
            "environment": {}, "port": free_port(), "opens": ["*.fake"], "ready": "/health", "page": "/",
            "settings": {
                "context": number("Context", "--context", 512, 1048576, whole=True, default=2048),
                "images": {"label": "Images", "group": "loading", "type": "choice", "default": "off",
                           "choices": {"off": [], "on": ["--file", "{mmproj}"]}},
                "delay": number("Delay", "--delay", 0, 100),
                "fail": number("Fail", "--fail", 0, 255, whole=True),
            }}},
        "models": {"a": model("a"), "b": model("b")},
        "harnesses": {"pi": {"file": str(tmp_path / "pi" / "models.json"), "models": []}},
    }


def put(path: Path, text: str) -> None:
    """Change a file the way an editor would."""
    path.write_text(text)
    later = time.time_ns() + 10**9
    os.utime(path, ns=(later, later))


@pytest.fixture
def store(config, tmp_path) -> Store:
    path = tmp_path / "config" / "syncyard.json"
    path.parent.mkdir()
    path.write_text(json.dumps(config))
    return Store(path, tmp_path / "state")


@pytest.fixture
def web(store):
    runner = Runner(f"syncyard-test-{os.getpid()}.service")
    server = serve(App(store, runner, hub=NO_HUB), 0)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()
    runner.stop()
