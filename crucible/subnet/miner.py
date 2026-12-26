"""The miner: prepare a spec (nonce, hash, commitment text) and serve it over plain HTTP.

The server only reads prepared files from one folder and answers GET /spec/<hash>; nothing a request
sends is executed or written. A running miner serves a spec only once its commitment is DELAY blocks deep: before
that, a rival could read it and commit the same attack in the same block."""

from __future__ import annotations

import json
import secrets
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .protocol import DELAY, HASH_RE, commit_text, history
from .spec import NONCE_BYTES, Limits, commitment, parse_spec

MAX_OPEN = 256      # connections at once; one more closes the oldest
IDLE = 10.0         # seconds a connection may say nothing


def prepare(folder: str | Path, spec_text: str, hotkey: str, limits: Limits) -> str:
    """Check the spec, store it with a fresh nonce, and return the text to commit on chain."""
    spec = parse_spec(spec_text, limits)
    nonce = secrets.token_bytes(NONCE_BYTES)
    digest = commitment(spec, hotkey, nonce)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{digest}.json").write_text(json.dumps({"spec": spec_text, "nonce": nonce.hex()}), encoding="utf-8")
    return commit_text(digest)


def on_chain(chain, hotkey: str, known: dict) -> Iterator[str]:
    """The hashes this hotkey has on chain that are old enough to serve, newest first, so a node that cannot read
    old blocks still releases the newest. `known` keeps what was read between calls."""
    now = chain.current_block()
    at = chain.commitment(hotkey, now)
    if at is None:
        return

    def before(block: int):
        if block not in known:
            known[block] = chain.commitment(hotkey, block - 1)
        return known[block]
    for block, digest in history(at[0], at[1], before):
        if block + DELAY <= now:
            yield digest


class _Server(ThreadingHTTPServer):
    """When it is full, the oldest connection makes room. A validator's request is done in moments, so the oldest one is idle. Refusing
    the newest instead would let anyone hold every place and make this miner look silent."""
    daemon_threads = True
    request_queue_size = 128

    def server_activate(self):
        self.open: dict[socket.socket, None] = {}       # oldest first
        self.lock = threading.Lock()
        super().server_activate()

    def process_request(self, request, client_address):
        with self.lock:
            self.open[request] = None
            if len(self.open) > MAX_OPEN:
                oldest = next(iter(self.open))
                del self.open[oldest]
                try:
                    oldest.shutdown(socket.SHUT_RDWR)       # its thread wakes up and closes it
                except OSError:
                    pass
        super().process_request(request, client_address)

    def shutdown_request(self, request):
        with self.lock:
            self.open.pop(request, None)
        super().shutdown_request(request)

    def handle_error(self, request, client_address):
        pass        # a client that hung up


def make_server(folder: str | Path, host: str, port: int, released: set[str] | None = None) -> ThreadingHTTPServer:
    """Serve the folder's specs; with `released`, only the hashes in it, which the caller may add to at any time."""
    root = Path(folder)

    class Handler(BaseHTTPRequestHandler):
        timeout = IDLE
        server_version, sys_version = "crucible", ""

        def do_GET(self):  # noqa: N802
            name = self.path.removeprefix("/spec/")
            path = root / f"{name}.json"
            if not self.path.startswith("/spec/") or not HASH_RE.fullmatch(name) or not path.is_file() \
                    or (released is not None and name not in released):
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

    return _Server((host, port), Handler)
