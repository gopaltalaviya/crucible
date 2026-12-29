"""What a validator shows the world, over plain HTTP and read-only: the subnet's state and the evidence for its weights.

Anyone can then run `crucible subnet check http://.../evidence/<name>.json` without an account on the machine. The server
answers a fixed list of addresses from files named when it starts; nothing a request sends is used as a path."""

from __future__ import annotations

import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ..fetch import get
from ..live import validator
from .miner import IDLE, _Server
from .score import Ledger

MAX_EVIDENCE = 64 << 20     # bytes: above what a full subnet of miners can fill in practice
MAX_CLAIMS = 200            # the newest ones a status lists; the evidence file has them all
MAX_FILES = 16              # evidence files one server shows
FETCH_SECONDS = 60.0        # for one evidence file, however slowly it is sent
CHUNK = 64 << 10            # bytes a reader must take within IDLE seconds


def load_evidence(where: str) -> bytes:
    """An evidence file's bytes, from a path or an http(s) address."""
    if where.startswith(("http://", "https://")):
        return get(where, MAX_EVIDENCE, FETCH_SECONDS)
    with open(where, "rb") as f:
        raw = f.read(MAX_EVIDENCE + 1)
    if len(raw) > MAX_EVIDENCE:
        raise ValueError(f"larger than {MAX_EVIDENCE >> 20} MB")
    return raw


def _summary(name: str, raw: bytes) -> dict:
    """What the evidence says, in short. Whether an attack is new is what the pay rules credit, not a rule of its own."""
    e = json.loads(raw)
    ledger = Ledger()
    parts = []
    for key, judged in e["claims"].items():
        hotkey, block, _ = key.split(":")
        parts.append((int(block), hotkey, judged))
        for hole, severity, helpers in judged["findings"] if judged else ():
            ledger.add(hole, hotkey, severity, int(block), tuple(helpers))
    credited = {(block, hotkey) for block, hotkey, credit in ledger.credits() if credit > 0}
    claims = [{"hotkey": hotkey, "block": block, "state": "no answer" if judged is None else "contained" if not judged["findings"]
               else "finding" if (block, hotkey) in credited else "known"}
              for block, hotkey, judged in sorted(parts, key=lambda p: p[:2])]
    return validator({"name": name, "block": e["block"], "weights": e["weights"], "claims": claims[-MAX_CLAIMS:]})


class Board:
    """The last state read from the chain, joined with the evidence files as they were then. Every reader gets the same bytes,
    so many slow readers cost connections, not copies of a large file."""

    def __init__(self, chain, network: str, netuid: int, evidence: dict[str, Path], labels: dict[int, str], burn_uid: int):
        self.chain, self.network, self.netuid, self.burn_uid = chain, network, netuid, burn_uid
        self.evidence, self.labels = evidence, labels
        self.body: bytes | None = None
        self.files: dict[str, bytes] = {}

    def refresh(self) -> None:
        """Read again. When the node does not answer, the last state stays, with the time it was read."""
        files, validators = {}, []
        for name, path in self.evidence.items():
            try:
                raw = load_evidence(str(path))
                validators.append(_summary(name, raw))
                files[name] = raw
            except (OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RecursionError):
                continue    # not written yet, or not evidence: the others are still shown
        self.files = files
        try:
            state = self.chain.state()
        except Exception as e:
            print(f"crucible: cannot read the chain, trying again: {e}", file=sys.stderr, flush=True)
            return
        neurons = [{**n, "label": self.labels.get(n["uid"], "")} for n in state["neurons"]]
        self.body = json.dumps({"v": 1, "network": self.network, "netuid": self.netuid, "at": int(time.time()), "block": state["block"],
                                "tempo": state["tempo"], "burn_uid": self.burn_uid, "neurons": neurons, "validators": validators}).encode()


def make_server(board: Board, host: str, port: int) -> ThreadingHTTPServer:
    names = {f"/evidence/{name}.json": name for name in board.evidence}

    class Handler(BaseHTTPRequestHandler):
        timeout = IDLE
        server_version, sys_version = "crucible", ""

        def do_GET(self):  # noqa: N802
            if self.requestline.split(" ")[1] != self.path:     # the standard library turns //x into /x
                return self.send_error(404)
            if self.path == "/status.json":
                body = board.body
                if body is None:
                    return self.send_error(503, "the chain has not been read yet")
            else:
                body = board.files.get(names.get(self.path, ""))
                if body is None:
                    return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            for i in range(0, len(body), CHUNK):        # the timeout is for one write: a slow reader has it for each part
                self.wfile.write(body[i:i + CHUNK])

        def log_message(self, *args):
            pass

    return _Server((host, port), Handler)
