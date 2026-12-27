"""The syncyard command."""
import argparse
import errno
import os
import subprocess
import sys
import time
from pathlib import Path

from . import theme
from .app import App
from .config import OWN_PORT, Store
from .runner import Runner, listening, ready
from .web import HOST, serve

SERVICE = "syncyard.service"
PATIENCE = 15  # seconds for the service to answer


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def _systemctl(*arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *arguments], capture_output=True, text=True)


def _must(*arguments: str) -> None:
    done = _systemctl(*arguments)
    if done.returncode:
        sys.exit(f"systemctl --user {arguments[0]} didn't work: {done.stderr.strip()}")


def _unit() -> Path:
    return _config_home() / "systemd/user" / SERVICE


def install(page: bool = True) -> None:
    program = os.path.abspath(sys.argv[0]).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    unit = _unit()
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(f"""[Unit]
Description=Syncyard: local models, runtimes and harnesses in agreement

[Service]
ExecStart="{program}"{"" if page else " --no-page"}
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
""")
    _must("daemon-reload")
    _systemctl("stop", SERVICE)  # an earlier one; a running model is a service of its own and goes on
    if listening(OWN_PORT):
        sys.exit(f"Port {OWN_PORT} is already in use, perhaps by Syncyard in a terminal. Stop it there, then run this again.")
    _must("enable", SERVICE)
    _must("restart", SERVICE)
    end = time.monotonic() + PATIENCE
    while not ready(OWN_PORT, "/" if page else "/api/state"):
        if time.monotonic() > end:
            sys.exit("Syncyard was installed, but it doesn't answer. To see why: journalctl --user -u syncyard")
        time.sleep(0.1)
    print(f"Syncyard is running at http://{HOST}:{OWN_PORT} and starts when you log in. It loads no model by itself.")


def uninstall() -> None:
    if not _unit().exists():
        sys.exit("Syncyard isn't installed as a service.")
    _must("disable", "--now", SERVICE)
    _unit().unlink()
    _must("daemon-reload")
    print("Syncyard no longer starts when you log in. A running model keeps running, and your setup file is still there.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="syncyard", description="Keeps your local models, runtimes and harnesses in agreement.")
    parser.add_argument("action", nargs="?", choices=["run", "install", "uninstall"], default="run",
                        help="run it here (the default), or make it a service that starts when you log in")
    parser.add_argument("--port", type=int, default=OWN_PORT)
    parser.add_argument("--config", type=Path, default=_config_home() / "syncyard/syncyard.json", help="the setup file")
    parser.add_argument("--state", type=Path, default=Path.home() / ".local/state/syncyard", help="where backups go")
    parser.add_argument("--unit", default="syncyard-model.service", help="the name of the service a model runs as")
    parser.add_argument("--no-page", action="store_true", help="don't serve the page; the /api addresses still work")
    options = parser.parse_args()
    takes = {"action", "no_page"} if options.action == "install" else {"action"}
    if options.action != "run" and (given := [f"--{k.replace('_', '-')}" for k, v in vars(options).items() if k not in takes and v != parser.get_default(k)]):
        parser.error(f"{', '.join(given)} can't be used with {options.action}")
    if options.action == "install":
        return install(page=not options.no_page)
    if options.action == "uninstall":
        return uninstall()
    app = App(Store(options.config, options.state), Runner(options.unit), page=not options.no_page, theme=theme.omarchy())
    try:
        server = serve(app, options.port)
    except OSError as e:
        if e.errno != errno.EADDRINUSE:
            raise
        sys.exit(f"Port {options.port} is already in use. Syncyard may be running already: http://{HOST}:{options.port}")
    print(f"Syncyard is at http://{HOST}:{server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
