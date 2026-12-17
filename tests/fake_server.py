"""A stand-in for a model server: loads for a while, then answers; or fails."""
import argparse
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

parser = argparse.ArgumentParser()
parser.add_argument("--file", action="append")
parser.add_argument("--name")
parser.add_argument("--port", type=int)
parser.add_argument("--context")
parser.add_argument("--delay", type=float, default=0)
parser.add_argument("--fail", type=int)
parser.add_argument("--efforts")
options = parser.parse_args()
print("file:", options.file[0], flush=True)
if options.fail is not None:
    print("boom", flush=True)
    sys.exit(options.fail)
start = time.monotonic()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        loaded = time.monotonic() - start >= options.delay
        status = 503 if self.path == "/health" and not loaded else 200
        about = {"id": options.name}
        if options.efforts is not None:
            about["reasoning"] = {"supported_efforts": json.loads(options.efforts)}
        body = json.dumps({"data": [about]}).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


ThreadingHTTPServer(("127.0.0.1", options.port), Handler).serve_forever()
