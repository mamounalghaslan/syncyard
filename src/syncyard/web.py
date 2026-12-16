"""Serves the page and its API, to this PC's own browser only."""
import json
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources

from .app import App, Refused
from .command import CommandError
from .config import Broken
from .pi import HarnessError
from .runner import RunnerError

HOST = "127.0.0.1"
LARGEST_BODY = 1_000_000
TYPES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml"}
EXPECTED = (Refused, CommandError, Broken, HarnessError, RunnerError, OSError)

# path: (what to do, the fields it takes and their types)
TEXT = str
ACTIONS = {
    "/api/start": ("start", {"model": TEXT, "version": TEXT}),
    "/api/stop": ("stop", {}),
    "/api/rescan": ("rescan", {}),
    "/api/preview": ("preview", {"model": TEXT, "runtime": TEXT, "settings": dict, "extra": TEXT}),
    "/api/versions": ("save_version", {"model": TEXT, "name": TEXT, "runtime": TEXT, "settings": dict, "extra": TEXT}),
    "/api/versions/rename": ("rename_version", {"model": TEXT, "old": TEXT, "new": TEXT}),
    "/api/harness/put": ("harness_put", {"model": TEXT}),
    "/api/harness/remove": ("harness_remove", {"name": TEXT, "provider": TEXT}),
    "/api/harness/update-all": ("harness_update_all", {}),
    "/api/runtimes": ("save_runtime", {"name": TEXT, "program": TEXT, "port": int}),
    "/api/runtimes/add": ("add_runtime", {"name": TEXT, "command": TEXT, "port": int, "opens": TEXT, "ready": TEXT}),
    "/api/model-directory": ("set_model_directory", {"path": TEXT}),
    "/api/config/restore": ("restore_config", {}),
}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    app: App
    files: dict[str, tuple[str, bytes]]

    def __init__(self, *arguments) -> None:
        self.stopped = threading.Event()  # first: a busy port closes the server from inside
        super().__init__(*arguments)

    def server_close(self) -> None:
        self.stopped.set()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    server: Server
    protocol_version = "HTTP/1.1"
    timeout = 60

    def _foreign(self) -> bool:
        """Other websites can make the browser send requests here, so only this page's own are answered."""
        own = [f"{name}:{self.server.server_address[1]}" for name in (HOST, "localhost")]
        origin = self.headers.get("Origin")
        return self.headers.get("Host") not in own or origin is not None and origin not in [f"http://{name}" for name in own]

    def _send(self, status: int, kind: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, status: int = 200) -> None:
        self._send(status, "application/json", json.dumps(data).encode())

    def _refuse(self, status: int, message: str) -> None:
        self.close_connection = True  # part of the request may be unread
        self._json({"error": message}, status)

    def do_GET(self) -> None:
        if self._foreign():
            return self._refuse(403, "Only the Syncyard page on this PC can use this address.")
        path = self.path.split("?")[0]
        if path == "/api/state":
            return self._act(self.server.app.state)
        if path == "/api/overview":
            return self._act(self.server.app.overview)
        if path in self.server.files:
            return self._send(200, *self.server.files[path])
        self._refuse(404, "There is nothing here.")

    def do_POST(self) -> None:
        if self._foreign() or not self.headers.get("X-Syncyard"):
            return self._refuse(403, "Only the Syncyard page on this PC can use this address.")
        if self.path not in ACTIONS:
            return self._refuse(404, "There is nothing here.")
        name, fields = ACTIONS[self.path]
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            return self._refuse(400, "The request wasn't understood.")
        if length > LARGEST_BODY:
            return self._refuse(413, "The request is too large.")
        try:
            body = json.loads(self.rfile.read(max(length, 0)) or b"{}")
            given = {key: body[key] for key in fields}
            if not all(isinstance(given[key], kind) and not isinstance(given[key], bool) for key, kind in fields.items()):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            return self._refuse(400, "The request wasn't understood.")
        result = {"save_version": "name"}.get(name)
        self._act(lambda: self._named(getattr(self.server.app, name)(**given), result))

    @staticmethod
    def _named(answer, key: str | None):
        return {key: answer} if key else answer or {}

    def _act(self, action) -> None:
        try:
            answer = action()
        except EXPECTED as e:
            return self._json({"error": str(e)}, 400)
        except Exception:
            traceback.print_exc()
            return self._json({"error": "Something unexpected went wrong. Syncyard's log has the details."}, 500)
        self._json(answer)

    def log_message(self, *_) -> None:
        pass


def _tick(server: Server) -> None:
    last = None
    while not server.stopped.wait(1):
        try:
            server.app.tick()
            last = None
        except Exception as e:
            if repr(e) != last:  # once, not every second
                traceback.print_exc(file=sys.stderr)
            last = repr(e)


def serve(app: App, port: int) -> Server:
    """A server that is ready to run; the model is already being followed."""
    server = Server((HOST, port), Handler)
    server.app = app
    server.files = {f"/{f.name}": (TYPES[f.name[f.name.rindex("."):]], f.read_bytes())
                    for f in resources.files("syncyard").joinpath("web").iterdir() if f.name.endswith(tuple(TYPES))}
    if "/index.html" in server.files:
        server.files["/"] = server.files["/index.html"]
    threading.Thread(target=_tick, args=(server,), daemon=True).start()
    return server
