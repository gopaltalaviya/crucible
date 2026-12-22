"""The validator: read commitments, fetch each spec, check it, replay it, record findings, set weights.

Hostile miners are expected. A miner's reply can never stop a round: each commitment is judged on its
own, a bad reply settles it as refused, and only chain or network errors leave it to retry. Pay is
recomputed from the whole ledger every round, so the order of judging never changes who is paid."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import time
from pathlib import Path
from urllib.parse import urlsplit

from .judge import judge
from .protocol import DELAY, MAX_REPLY, ProtocolError, parse_commit
from .score import Ledger, weights
from .spec import commitment, parse_spec
from .targets import Target
from .verify import seeds_from

WINDOW = 7200 * 5   # blocks of credit that count towards weights (about five days)
COOLDOWN = 360      # blocks after a hotkey's judged commitment before its next one is judged (one tempo)
BUDGET = 8          # commitments judged per round, at most; the rest wait for the next round
DEADLINE = 10.0     # seconds for a whole fetch: connect, send, and read every byte
STATUS_RE = re.compile(rb"HTTP/1\.[01] 200 ")


def _address(url: str, allow_private: bool) -> tuple[str, str, int]:
    parts = urlsplit(url)
    if parts.scheme != "http" or not parts.hostname:
        raise ProtocolError("miner address must be http://host:port")
    port = parts.port or 80
    try:
        infos = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as e:
        raise ProtocolError(f"cannot resolve miner address: {e}") from None
    ip = str(infos[0][4][0])
    if not allow_private and not ipaddress.ip_address(ip.split("%")[0]).is_global:
        raise ProtocolError("miner address is not a public address")
    return parts.hostname, ip, port


def fetch(url: str, digest: str, allow_private: bool = False, deadline: float = DEADLINE) -> dict:
    """GET /spec/<digest> with one deadline for everything, no redirects, and a size cap.
    Connects to the address it checked, so a second DNS answer cannot point it elsewhere."""
    host, ip, port = _address(url, allow_private)
    end = time.monotonic() + deadline
    data = b""
    with socket.create_connection((ip, port), timeout=deadline) as s:
        s.sendall(f"GET /spec/{digest} HTTP/1.0\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise TimeoutError("miner reply took too long")
            s.settimeout(left)
            chunk = s.recv(8192)
            if not chunk:
                break
            data += chunk
            if len(data) > MAX_REPLY + 8192:
                raise ProtocolError("reply too large")
    head, sep, body = data.partition(b"\r\n\r\n")
    if not sep or not STATUS_RE.match(head):
        raise ProtocolError("miner did not answer 200 OK")
    try:
        reply = json.loads(body)
    except (ValueError, RecursionError):
        raise ProtocolError("reply is not JSON") from None
    if not (isinstance(reply, dict) and isinstance(reply.get("spec"), str) and isinstance(reply.get("nonce"), str)):
        raise ProtocolError("bad reply")
    return reply


class Validator:
    def __init__(self, chain, targets: dict[str, Target], state: str | Path, burn_uid: int, cap: float,
                 allow_private: bool = False):
        self.chain, self.targets, self.state = chain, targets, Path(state)
        self.burn_uid, self.cap, self.allow_private = burn_uid, cap, allow_private
        self.ledger = Ledger()
        self.done: set[str] = set()
        self.last: dict[str, int] = {}    # hotkey -> block of its last commitment that was judged or tried
        if self.state.is_file():
            s = json.loads(self.state.read_text(encoding="utf-8"))
            self.ledger = Ledger.from_list(s["ledger"])
            self.done, self.last = set(s["done"]), {k: int(v) for k, v in s["last"].items()}

    def _save(self) -> None:
        tmp = self.state.with_suffix(".tmp")
        tmp.write_text(json.dumps({"ledger": self.ledger.to_list(), "done": sorted(self.done), "last": self.last}),
                       encoding="utf-8")
        tmp.replace(self.state)

    def _judge(self, uid: int, hotkey: str, block: int, text: str) -> bool:
        """True when the commitment is settled (recorded or refused); False to retry it next round."""
        try:
            digest = parse_commit(text)
        except ProtocolError:
            return True
        try:
            url = self.chain.endpoint(uid)
            seeds = seeds_from(self.chain.block_hash(block + DELAY))
        except Exception:   # the chain, not the miner: try again later
            return False
        if not url:
            return False
        try:
            reply = fetch(url, digest, self.allow_private)
        except ProtocolError:
            return True
        except OSError:     # unreachable or too slow: the miner may be down for a moment
            return False
        try:
            head = json.loads(reply["spec"])
            tid = head.get("target") if isinstance(head, dict) else None
            target = self.targets.get(tid) if isinstance(tid, str) else None
            if target is None:
                return True
            spec = parse_spec(reply["spec"], target.limits)
            if commitment(spec, hotkey, bytes.fromhex(reply["nonce"])) != digest:
                return True
            for f in judge(target, spec, seeds):
                self.ledger.add(f.key, hotkey, f.severity, block)
        except Exception:   # anything a miner's spec can provoke is that miner's loss, never the round's
            return True
        return True

    def step(self) -> dict[int, float]:
        now = self.chain.current_block()
        commits = sorted(self.chain.commitments(), key=lambda c: (c[2], c[1]))
        uids = {hotkey: uid for uid, hotkey, _, _ in commits}
        live = {f"{hotkey}:{block}:{text}" for _, hotkey, block, text in commits}
        self.done &= live
        budget = BUDGET
        for uid, hotkey, block, text in commits:
            key = f"{hotkey}:{block}:{text}"
            if key in self.done or block + DELAY > now or budget == 0:
                continue
            prev = self.last.get(hotkey)
            if prev is not None and prev != block and block < prev + COOLDOWN:
                self.done.add(key)      # recommitted too soon after a judged commitment: ignored
                continue
            self.last[hotkey] = block
            budget -= 1
            if self._judge(uid, hotkey, block, text):
                self.done.add(key)
        scores: dict[int, float] = {}
        for block, hotkey, credit in self.ledger.credits():
            if credit > 0 and block >= now - WINDOW and hotkey in uids:
                scores[uids[hotkey]] = scores.get(uids[hotkey], 0.0) + credit
        self._save()
        w = weights(scores, self.cap, self.burn_uid)
        self.chain.set_weights(w)
        return w
