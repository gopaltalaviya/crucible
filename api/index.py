"""Entry point for hosting the web app's API as a serverless function (Vercel's Python runtime).

The page itself is static (crucible/web). This serves only GET /api/examples, GET /api/live and the POST addresses
the page calls, with the same checks as `crucible serve`."""

import json
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from crucible.live import live_payload  # noqa: E402
from crucible.scenario import ScenarioError  # noqa: E402
from crucible.server import HEADERS, MAX_BODY, POSTS, BadRequest, examples_payload, parse_run, run_example  # noqa: E402


class handler(BaseHTTPRequestHandler):  # noqa: N801 (the runtime looks for this name)
    def _send(self, status: int, body: str) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in HEADERS.items():
            self.send_header(k, v)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _error(self, status: int, message: str) -> None:
        self._send(status, json.dumps({"error": message}))

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path not in ("/api/examples", "/api/live"):
            return self._error(404, "not found")
        try:
            self._send(200, examples_payload() if path == "/api/examples" else json.dumps(live_payload(), allow_nan=False))
        except BadRequest as e:
            self._error(e.status, str(e))
        except Exception:
            self._error(500, "internal error")

    def do_POST(self):  # noqa: N802
        length = self.headers.get("Content-Length", "")
        fits = length.isascii() and length.isdecimal() and len(length) <= 6 and int(length) <= MAX_BODY
        body = self.rfile.read(int(length)) if fits else b""    # before any refusal: unread data would reset the connection
        path = self.path.split("?")[0]
        if path != "/api/run" and path not in POSTS:
            return self._error(404, "not found")
        if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
            return self._error(415, "Content-Type must be application/json")
        if not fits:
            return self._error(413, f"body must have a Content-Length of at most {MAX_BODY} bytes")
        try:
            try:
                payload = json.loads(body or b"null")
            except (ValueError, RecursionError):
                return self._error(400, "body is not valid JSON")
            if path in POSTS:
                result = POSTS[path](payload)
            else:
                example, settings = parse_run(payload)
                result = run_example(example, settings)
            self._send(200, json.dumps(result, allow_nan=False))
        except BadRequest as e:
            self._error(e.status, str(e))
        except ScenarioError as e:
            self._error(400, str(e))
        except Exception:
            self._error(500, "internal error")

    def log_message(self, *args):
        pass
