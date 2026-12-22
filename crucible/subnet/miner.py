"""The miner: prepare a spec (nonce, hash, commitment text) and serve it over plain HTTP.

The server only reads prepared files from one folder and answers GET /spec/<hash>; nothing a request
sends is executed or written."""

from __future__ import annotations

import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .protocol import HASH_RE, commit_text
from .spec import NONCE_BYTES, Limits, commitment, parse_spec


def prepare(folder: str | Path, spec_text: str, hotkey: str, limits: Limits) -> str:
    """Check the spec, store it with a fresh nonce, and return the text to commit on chain."""
    spec = parse_spec(spec_text, limits)
    nonce = secrets.token_bytes(NONCE_BYTES)
    digest = commitment(spec, hotkey, nonce)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{digest}.json").write_text(json.dumps({"spec": spec_text, "nonce": nonce.hex()}), encoding="utf-8")
    return commit_text(digest)


def make_server(folder: str | Path, host: str, port: int) -> ThreadingHTTPServer:
    root = Path(folder)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            name = self.path.removeprefix("/spec/")
            path = root / f"{name}.json"
            if not self.path.startswith("/spec/") or not HASH_RE.fullmatch(name) or not path.is_file():
                self.send_error(404)
                return
            body = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer((host, port), Handler)
