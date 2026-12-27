"""Stands in for Hugging Face: a few pages with likes, files and revisions."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        hub, address = self.server.hub, urlsplit(self.path)
        path = unquote(address.path)
        hub.asked.append(path)
        status = hub.status.pop(0) if isinstance(hub.status, list) and hub.status else hub.status or None
        if status not in (None, 200):
            return self.answer(status, {"error": "no"})
        if hub.gate:
            hub.gate.wait(10)
        if hub.says is not None:
            return self.answer(200, hub.says)
        if path == "/api/models":
            words = parse_qs(address.query)["search"][0].lower()
            return self.answer(200, [self.page(name) for name in hub.pages if words in name.lower()])
        name, _, revision = path.removeprefix("/api/models/").partition("/revision/")
        page = hub.pages.get(name)
        self.answer(200 if page and (not revision or revision in page["revisions"]) else 404, self.page(name) if page else {})

    def page(self, name):
        page = self.server.hub.pages[name]
        return {"id": name, "likes": page["likes"], "sha": (page["revisions"] or [""])[0], "siblings": [{"rfilename": file} for file in page["files"]]}

    def answer(self, status, data):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


class FakeHub:
    def __init__(self):
        self.asked: list[str] = []  # every path, without what is searched for
        self.pages: dict[str, dict] = {}  # {"likes": 1, "files": ["x.gguf"], "revisions": ["newest", "older"]}
        self.status: int | list[int] | None = None  # what every answer has, or the next ones have
        self.says = None  # what every answer says instead
        self.gate: threading.Event | None = None  # answers wait for it

    def __enter__(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.hub = self
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()
        return self

    def __exit__(self, *_):
        if self.gate:
            self.gate.set()
        self.server.shutdown()
        self.server.server_close()
