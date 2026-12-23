"""The validator: read commitments, fetch each spec, check it, replay it, record findings, set weights.

Hostile miners are expected. A miner's reply can never stop a round: each commitment is judged on its own, and
only the committed spec itself settles it; anything else is asked for again later. An error from the chain ends the
round with no weights set. Pay is recomputed every round from the chain's own history, never from what this
validator happened to see earlier, and a finding waits until every older commitment has had a try, so neither the
order of judging nor the time a validator joined changes who is paid. A new validator sets no weights until it has
tried every commitment that was there when it started."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import time
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

from .judge import judge
from .protocol import DELAY, MAX_REPLY, ProtocolError, history
from .score import Ledger, weights
from .spec import commitment, parse_spec
from .targets import Target
from .verify import seeds_from

WINDOW = 7200 * 5   # blocks of credit that count towards weights (about five days)
BUDGET = 8          # commitments judged per round, at most; the rest wait for the next round
DEADLINE = 10.0     # seconds for a whole fetch: connect, send, and read every byte
STATUS_RE = re.compile(rb"HTTP/1\.[01] 200 ")


def _address(url: str, allow_private: bool) -> tuple[str, str, int]:
    try:
        parts = urlsplit(url)
        port = parts.port or 80
    except ValueError as e:
        raise ProtocolError(f"bad miner address: {e}") from None
    if parts.scheme != "http" or not parts.hostname:
        raise ProtocolError("miner address must be http://host:port")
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
        self.settled: dict[str, list] = {}   # hotkey:block:hash -> its findings; an empty list was refused
        self.before: dict[str, list | None] = {}     # hotkey:block -> the [block, text] it replaced, if any
        self.last: dict[str, int] = {}       # hotkey -> block at which this validator last spent a try on it
        self.tried: dict[str, int] = {}      # the same for each claim that is not settled yet
        self.seen: dict[str, int] = {}       # hotkey -> block at which the chain last showed a commitment of it
        self.since: int | None = None        # the block of this validator's first round
        if self.state.is_file():
            s = json.loads(self.state.read_text(encoding="utf-8"))
            self.settled = s.get("settled", {})      # a file from before this format: judge everything again
            self.last, self.tried, self.before = s.get("last", {}), s.get("tried", {}), s.get("before", {})
            self.seen, self.since = s.get("seen", {}), s.get("since")

    def _save(self) -> None:
        tmp = self.state.with_suffix(".tmp")
        tmp.write_text(json.dumps({"settled": self.settled, "before": self.before, "last": self.last,
                                   "tried": self.tried, "seen": self.seen, "since": self.since}), encoding="utf-8")
        tmp.replace(self.state)

    def _judge(self, uid: int, hotkey: str, block: int, digest: str) -> list | None:
        """The findings of one commitment as [key, severity, helpers], empty when the committed spec earns nothing;
        None when the miner did not hand over that spec, to ask again later."""
        seeds = seeds_from(self.chain.block_hash(block + DELAY))
        url = self.chain.endpoint(uid)
        if not url:
            return None
        try:
            reply = fetch(url, digest, self.allow_private)
            target = self.targets[json.loads(reply["spec"])["target"]]
            spec = parse_spec(reply["spec"], target.limits)
            if commitment(spec, hotkey, bytes.fromhex(reply["nonce"])) != digest:
                return None
        except Exception:   # down, slow, or not the committed spec
            return None
        try:
            return [[f.key, f.severity, list(f.helpers)] for f in judge(target, spec, seeds)]
        except Exception:   # anything a miner's spec can provoke is that miner's loss, never the round's
            return []

    def _replaced(self, hotkey: str, block: int) -> tuple[int, str] | None:
        """What the hotkey had on chain just before `block`. It never changes, so each is read once."""
        name = f"{hotkey}:{block}"
        if name not in self.before:
            at = self.chain.commitment(hotkey, block - 1)
            self.before[name] = None if at is None else list(at)
        was = self.before[name]
        return None if was is None else (was[0], was[1])

    def step(self) -> dict[int, float]:
        """One round. Returns the weights it set, or nothing while a new validator is still catching up."""
        now = self.chain.current_block()
        if self.since is None:
            self.since = now
        claims = []     # (uid, hotkey, block, hash)
        shown: set[str] = set()
        try:
            for uid, hotkey, block, text in self.chain.commitments(now):
                shown.add(hotkey)
                claims += [(uid, hotkey, b, d) for b, d in history(block, text, partial(self._replaced, hotkey))]
        except Exception:
            self._save()    # nodes limit reads of old blocks: keep what was read, so the next round gets further
            raise
        names = {f"{hotkey}:{block}:{digest}": (uid, hotkey, block) for uid, hotkey, block, digest in claims}
        # What is known about a hotkey that left is kept for a while: if it returns, nobody waits for it again.
        self.seen = {h: b for h, b in self.seen.items() if b >= now - WINDOW} | dict.fromkeys(shown, now)
        away = self.seen.keys() - shown
        self.settled = {k: v for k, v in self.settled.items() if k in names or k.split(":")[0] in away}
        self.tried = {k: v for k, v in self.tried.items() if k in names or k.split(":")[0] in away}
        self.last = {h: b for h, b in self.last.items() if h in self.seen}
        self.before = {k: v for k, v in self.before.items() if k.split(":")[0] in self.seen}
        # Hotkeys take turns, longest since their last try first, one claim each, so neither miners that never
        # answer, nor miners that recommit every round, nor miners with many commitments can use up the
        # budget. Within a hotkey its commitments take turns too. Who is paid does not depend on this order.
        turn: dict[str, tuple] = {}
        for uid, hotkey, block, digest in claims:
            name = f"{hotkey}:{block}:{digest}"
            if name in self.settled or block + DELAY > now:
                continue
            place = (self.last.get(hotkey, -1), self.tried.get(name, -1), block, hotkey)
            if hotkey not in turn or place < turn[hotkey][0]:
                turn[hotkey] = (place, name, (uid, hotkey, block, digest))
        for _, name, claim in sorted(turn.values(), key=lambda t: (t[0][0], t[0][2], t[0][3]))[:BUDGET]:
            self.last[claim[1]] = self.tried[name] = now
            found = self._judge(*claim)
            if found is not None:
                self.settled[name] = found
                del self.tried[name]
        # An older commitment not tried yet may hold the same finding, so nothing after it is paid this round.
        # Only commitments older than a finding can hold it back, and no miner can add to those.
        waiting = min(((block, hotkey) for name, (_, hotkey, block) in names.items()
                       if name not in self.settled and name not in self.tried and block + DELAY <= now),
                      default=(now, ""))
        if waiting[0] < self.since:
            self._save()
            return {}
        ledger, uids = Ledger(), {}
        for name, found in self.settled.items():
            if name not in names:
                continue
            uid, hotkey, block = names[name]
            uids[hotkey] = uid
            for key, severity, helpers in found:
                ledger.add(key, hotkey, severity, block, tuple(helpers))
        scores: dict[int, float] = {}
        for block, hotkey, credit in ledger.credits():
            if credit > 0 and block >= now - WINDOW and (block, hotkey) < waiting:
                scores[uids[hotkey]] = scores.get(uids[hotkey], 0.0) + credit
        self._save()
        w = weights(scores, self.cap, self.burn_uid)
        self.chain.set_weights(w)
        return w
