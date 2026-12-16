"""The syncyard command."""
import argparse
import errno
import os
import subprocess
import sys
from pathlib import Path

from .app import App
from .config import OWN_PORT, Store
from .runner import Runner
from .web import HOST, serve

SERVICE = "syncyard.service"


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def _systemctl(*arguments: str) -> None:
    subprocess.run(["systemctl", "--user", *arguments], check=True)


def install() -> None:
    program = os.path.abspath(sys.argv[0]).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    unit = _config_home() / "systemd/user" / SERVICE
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(f"""[Unit]
Description=Syncyard: local models, runtimes and harnesses in agreement

[Service]
ExecStart="{program}"
Restart=on-failure

[Install]
WantedBy=default.target
""")
    _systemctl("daemon-reload")
    _systemctl("enable", SERVICE)
    _systemctl("restart", SERVICE)
    print(f"Syncyard is running at http://{HOST}:{OWN_PORT} and starts when you log in. It loads no model by itself.")


def uninstall() -> None:
    _systemctl("disable", "--now", SERVICE)
    (_config_home() / "systemd/user" / SERVICE).unlink(missing_ok=True)
    _systemctl("daemon-reload")
    print("Syncyard no longer starts when you log in. A running model keeps running, and your setup file is still there.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="syncyard", description="Keeps your local models, runtimes and harnesses in agreement.")
    parser.add_argument("action", nargs="?", choices=["run", "install", "uninstall"], default="run",
                        help="run it here (the default), or make it a service that starts when you log in")
    parser.add_argument("--port", type=int, default=OWN_PORT)
    parser.add_argument("--config", type=Path, default=_config_home() / "syncyard/syncyard.json", help="the setup file")
    parser.add_argument("--state", type=Path, default=Path.home() / ".local/state/syncyard", help="where backups go")
    parser.add_argument("--unit", default="syncyard-model.service", help="the name of the service a model runs as")
    options = parser.parse_args()
    if options.action == "install":
        return install()
    if options.action == "uninstall":
        return uninstall()
    app = App(Store(options.config, options.state), Runner(options.unit))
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
