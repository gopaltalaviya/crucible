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
import os
import re
import socket
import time
from collections.abc import Callable, Collection, Iterable
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

from .judge import Unjudged, judge, machine_failed
from .protocol import DELAY, MAX_REPLY, RULES, WINDOW, ProtocolError, counted, history
from .score import Ledger, weights
from .spec import NONCE_BYTES, canonical, commitment, parse_spec
from .targets import Target
from .verify import seeds_from

MAX_PEER = 16 << 20     # bytes of another validator's evidence that are read, at most
BUDGET = 8          # hotkeys that get a turn per round, at most; the rest wait for the next round
DEADLINE = 10.0     # seconds of one turn for all fetches (connect, send, and read every byte), and as many for judging
ROUNDS = 200        # changes of its own weights a validator remembers and publishes
CLAIM_RE = re.compile(r"[!-9;-~]{1,64}:(0|[1-9][0-9]{0,9}):[0-9a-f]{64}")     # hotkey:block:hash
STATUS_RE = re.compile(rb"HTTP/1\.[01] 200 ")


Judging = Callable[[Target, dict, tuple[int, ...]], list]


class Silent(Exception):
    """The miner cannot be reached at all, so asking for its other specs now is a waste of the round."""


HIDES_IPV4 = tuple(ipaddress.IPv6Network(n) for n in ("::/96", "64:ff9b::/96", "64:ff9b:1::/48", "2002::/16"))   # an IPv4 address inside, public or not
NOT_PUBLIC = tuple(ipaddress.ip_network(n) for n in ("fec0::/10", "5f00::/16", "192.88.99.0/24"))     # which Python calls global


def _public(ip: str) -> bool:
    a = ipaddress.ip_address(ip)
    if isinstance(a, ipaddress.IPv6Address):
        if a.ipv4_mapped is not None:
            a = a.ipv4_mapped
        elif any(a in n for n in HIDES_IPV4):
            return False
    return a.is_global and not a.is_multicast and not any(a in n for n in NOT_PUBLIC)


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
    if not allow_private and not _public(ip.split("%")[0]):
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


def findings_of(target: Target, spec: dict, seeds: tuple[int, ...]) -> list:
    """The findings of one spec as [key, severity, helpers]; empty when it earns nothing."""
    try:
        return [[f.key, round(f.severity, 6), list(f.helpers)] for f in judge(target, spec, seeds)]
    except Unjudged:
        raise
    except Exception as e:   # anything a miner's spec can provoke is that miner's loss, never the round's
        if machine_failed(e):
            raise Unjudged(f"the machine stopped the judging: {e!r}") from e
        return []


def payout(names: dict[str, tuple[int | None, str, int]], settled: dict[str, list], tried: Collection[str], now: int, cap: float,
           burn_uid: int) -> tuple[dict[int, float], tuple[int, str]]:
    """The weights that follow from what was judged, and the oldest commitment nobody has tried yet as (block, hotkey).
    `names` is what the chain shows: hotkey:block:hash -> (uid, hotkey, block). A hotkey that left the subnet has no uid:
    it is not paid, but it stays the first finder, so its finding does not pass to whoever copied it."""
    # An older commitment not tried yet may hold the same finding, so nothing after it is paid this round.
    # Only commitments older than a finding can hold it back, and no miner can add to those.
    waiting = min(((block, hotkey) for name, (uid, hotkey, block) in names.items()
                   if uid is not None and name not in settled and name not in tried and block + DELAY <= now), default=(now, ""))
    ledger = Ledger()
    uids: dict[str, int | None] = {}
    for name, found in settled.items():
        if name not in names:
            continue
        uid, hotkey, block = names[name]
        uids[hotkey] = uid
        for key, severity, helpers in found:
            ledger.add(key, hotkey, severity, block, tuple(helpers))
    scores: dict[int, float] = {}
    for block, hotkey, credit in ledger.credits():
        uid = uids[hotkey]
        if uid is not None and credit > 0 and block >= now - WINDOW and (block, hotkey) < waiting:
            scores[uid] = scores.get(uid, 0.0) + credit
    return weights(scores, cap, burn_uid), waiting


def _number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _finding(f) -> bool:
    return isinstance(f, list) and len(f) == 3 and isinstance(f[0], str) and _number(f[1]) and isinstance(f[2], list)


def _sound(s) -> bool:
    """Whether a saved state has the shape this validator writes, down to every value a round uses."""
    if not isinstance(s, dict) or not all(isinstance(s.get(k, {}), dict) for k in
                                          ("settled", "before", "last", "tried", "seen", "specs", "pending")):
        return False
    settled, specs, rounds = s.get("settled", {}), s.get("specs", {}), s.get("rounds", [])
    return (isinstance(s.get("since"), int | None)
            and all(isinstance(b, int) for k in ("last", "tried", "seen") for b in s.get(k, {}).values())
            and all(CLAIM_RE.fullmatch(n) and isinstance(v, list) and all(map(_finding, v)) for n, v in settled.items())
            and settled.keys() <= specs.keys()
            and all(isinstance(c, dict) and isinstance(c.get("spec"), str) and isinstance(c.get("nonce"), str)
                    for c in [*specs.values(), *s.get("pending", {}).values()])
            and all(b is None or isinstance(b, list) and len(b) == 2 and isinstance(b[0], int) and isinstance(b[1], str)
                    for b in s.get("before", {}).values())
            and isinstance(rounds, list)
            and all(isinstance(r, list) and len(r) == 2 and isinstance(r[0], int) and isinstance(r[1], dict)
                    and all(map(_number, r[1].values())) for r in rounds))


class Validator:
    def __init__(self, chain, targets: dict[str, Target], state: str | Path, burn_uid: int, cap: float,
                 allow_private: bool = False, peers: Iterable[str | Path] = (), judging: Judging | None = None):
        self.judging = judging      # how a spec is judged; in this process unless told otherwise
        self.chain, self.targets, self.state = chain, targets, Path(state)
        self.burn_uid, self.cap, self.allow_private = burn_uid, cap, allow_private
        self.peers = [Path(p) for p in peers]    # evidence files of other validators: a source of specs, never of verdicts
        self.shared: dict[str, list[dict]] = {}
        self.settled: dict[str, list] = {}   # hotkey:block:hash -> its findings; an empty list was refused
        self.before: dict[str, list | None] = {}     # hotkey:block -> the [block, text] it replaced, if any
        self.read: set[str] = set()          # the entries of `before` that this round used; the others are dropped
        self.last: dict[str, int] = {}       # hotkey -> block at which this validator last spent a try on it
        self.tried: dict[str, int] = {}      # the same for each claim that is not settled yet
        self.seen: dict[str, int] = {}       # hotkey -> block at which the chain last showed a commitment of it
        self.since: int | None = None        # the block of this validator's first round
        self.specs: dict[str, dict] = {}     # settled claim -> the spec and nonce its miner handed over
        self.pending: dict[str, dict] = {}   # the same for a claim still to be judged, or judged again: its miner need not answer again
        self.sent = False                    # whether the chain took the last round's weights
        self.rounds: list[list] = []         # [block, weights] each time the weights changed, oldest first
        self.evidence = self.state.with_suffix(".evidence.json")   # what `crucible subnet check` reads
        s = self._saved()
        if s:
            self.settled = s.get("settled", {})      # a file from before this format: judge everything again
            self.last, self.tried, self.before = s.get("last", {}), s.get("tried", {}), s.get("before", {})
            self.seen, self.since, self.specs = s.get("seen", {}), s.get("since"), s.get("specs", {})
            self.rounds, self.pending = s.get("rounds", []), s.get("pending", {})
            if s.get("rules") != RULES:      # judged by other rules: again, from the specs it has, so no miner needs to answer twice
                self.pending = {**self.specs, **self.pending}
                self.settled, self.specs = {}, {}

    def _saved(self) -> dict:
        """The state of the last run, or nothing. A file cut short by a crash is put aside: what decides pay is on chain, and a
        validator that starts anew sets no weights until it has tried every commitment again."""
        try:
            s = json.loads(self.state.read_text(encoding="utf-8"))
            if _sound(s):
                return s
        except FileNotFoundError:
            return {}
        except (ValueError, RecursionError):
            pass
        aside = self.state.with_suffix(".broken")
        self.state.replace(aside)
        print(f"{self.state} could not be read. It is now {aside.name}, and every commitment is judged again", flush=True)
        return {}

    def _save(self) -> None:
        self._write(self.state, {"settled": self.settled, "before": self.before, "last": self.last, "tried": self.tried,
                                 "seen": self.seen, "since": self.since, "specs": self.specs, "pending": self.pending,
                                 "rounds": self.rounds, "rules": RULES})

    @staticmethod
    def _write(path: Path, data: dict) -> None:
        tmp = path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            f.write(json.dumps(data))
            f.flush()
            os.fsync(f.fileno())    # on the disk before it takes the old file's place
        tmp.replace(path)

    def _read_peers(self, wanted: Collection[str]) -> None:
        """Specs that need no answer from a miner: those still pending here, and those in its own evidence and other validators'. Each is checked
        against the hash on chain before it is used. Only `wanted` claims are kept."""
        self.shared = {name: [held] for name, held in self.pending.items()}
        for path in (self.evidence, *self.peers):      # its own first: all that is left when its state file is broken
            try:
                with path.open("rb") as f:
                    raw = f.read(MAX_PEER + 1)
                if len(raw) > MAX_PEER:
                    continue
                for name, claim in json.loads(raw)["claims"].items():
                    if name in wanted and isinstance(claim, dict):
                        self.shared.setdefault(name, []).append(claim)     # every peer's, so a bad one hides nothing
            except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                continue    # missing, half copied or not evidence

    def _open(self, reply: dict, hotkey: str, digest: str) -> tuple[Target, dict, bytes] | None:
        """The target, spec and nonce of a reply, when it is what the hotkey committed."""
        try:
            target = self.targets[json.loads(reply["spec"])["target"]]
            spec = parse_spec(reply["spec"], target.limits)
            nonce = bytes.fromhex(reply["nonce"]) if len(reply["nonce"]) == 2 * NONCE_BYTES else b""
            bound = bool(nonce) and commitment(spec, hotkey, nonce) == digest
        except Exception:
            return None
        return (target, spec, nonce) if bound else None

    def _ask(self, name: str, uid: int | None, hotkey: str, digest: str, left: float) -> tuple[Target, dict, bytes] | None:
        """What a commitment holds: from a peer, or from its miner within `left` seconds. None when the miner answered something
        else, to ask again later. Silent when it did not answer at all."""
        opened = next(filter(None, (self._open(c, hotkey, digest) for c in self.shared.get(name, ()))), None)
        if opened is not None or uid is None:
            return opened
        url = self.chain.endpoint(uid)
        if not url or left <= 0:
            raise Silent
        try:
            return self._open(fetch(url, digest, self.allow_private, left), hotkey, digest)
        except OSError:     # down or slow
            raise Silent from None
        except Exception:   # an answer, but not one that helps
            return None

    def _turn(self, claims: list[tuple[str, tuple]], now: int) -> None:
        """Ask one hotkey for its specs and judge them, for DEADLINE seconds of waiting and DEADLINE seconds of judging at most;
        the last spec may run over. The rest waits for the next turn. A hotkey that cannot be reached, or answers so slowly that its waiting is used up,
        has had a try for all of them."""
        waited = worked = 0.0
        for name, (uid, hotkey, block, digest) in claims:
            if waited >= DEADLINE and name not in self.shared:
                continue
            seeds = seeds_from(self.chain.block_hash(block + DELAY))     # an error from the chain is not a try
            start = time.monotonic()
            try:
                opened = self._ask(name, uid, hotkey, digest, DEADLINE - waited)
            except Silent:
                opened, waited = None, DEADLINE     # what a peer handed over can still be judged
            else:
                waited += time.monotonic() - start
            self.last[hotkey] = self.tried[name] = now
            if waited >= DEADLINE:      # its waiting is used up, by silence or by slow answers: a try for everything it still has to answer
                self.tried.update({n: now for n, _ in claims if n not in self.shared and n not in self.settled})
            if opened is None:
                continue
            target, spec, nonce = opened
            held = {"spec": canonical(spec).decode(), "nonce": nonce.hex()}
            start = time.monotonic()
            try:
                self.settled[name] = (self.judging or findings_of)(target, spec, seeds)
            except Unjudged:
                self.pending[name] = held       # it stays tried but not settled, so it gets another turn
            else:
                self.specs[name] = held
                self.pending.pop(name, None)
                del self.tried[name]
            worked += time.monotonic() - start
            if worked >= DEADLINE:
                break

    def _replaced(self, hotkey: str, block: int) -> tuple[int, str] | None:
        """What the hotkey had on chain just before `block`. It never changes, so each is read once."""
        name = f"{hotkey}:{block}"
        self.read.add(name)
        if name not in self.before:
            at = self.chain.commitment(hotkey, block - 1)
            self.before[name] = None if at is None else list(at)
        was = self.before[name]
        return None if was is None else (was[0], was[1])

    def step(self) -> dict[int, float]:
        """One round. Returns the weights that follow, or nothing while a new validator is still catching up. `sent` says
        whether the chain took them."""
        now = self.chain.current_block()
        if self.since is None:
            self.since = now
        claims = []     # (uid, hotkey, block, hash)
        self.read.clear()
        shown: set[str] = set()
        try:
            for uid, hotkey, block, text in self.chain.commitments(now):
                shown.add(hotkey)
                claims += [(uid, hotkey, b, d) for b, d in counted(history(block, text, partial(self._replaced, hotkey)))]
        except Exception:
            self._save()    # nodes limit reads of old blocks: keep what was read, so the next round gets further
            raise
        names = {f"{hotkey}:{block}:{digest}": (uid, hotkey, block) for uid, hotkey, block, digest in claims}
        self._read_peers(names.keys() - self.settled.keys())
        # What is known about a hotkey that left is kept for a while: if it returns, nobody waits for it again.
        self.seen = {h: b for h, b in self.seen.items() if b >= now - WINDOW} | dict.fromkeys(shown, now)
        away = self.seen.keys() - shown
        self.settled = {k: v for k, v in self.settled.items() if k in names or k.split(":")[0] in away}
        self.tried = {k: v for k, v in self.tried.items() if k in names or k.split(":")[0] in away}
        self.specs = {k: v for k, v in self.specs.items() if k in self.settled}
        self.pending = {k: v for k, v in self.pending.items() if k not in self.settled and (k in names or k.split(":")[0] in away)}
        self.last = {h: b for h, b in self.last.items() if h in self.seen}
        self.before = {k: v for k, v in self.before.items() if k.split(":")[0] in away or k in self.read}
        # Hotkeys take turns, longest since their last try first, a fixed time each, so neither miners that never
        # answer, nor miners that recommit every round, nor miners with many commitments can use up the
        # budget. Within a hotkey its commitments take turns too.
        # Who is paid does not depend on this order.
        turns: dict[str, list[tuple]] = {}
        for uid, hotkey, block, digest in claims:
            name = f"{hotkey}:{block}:{digest}"
            if name in self.settled or block + DELAY > now or (uid is None and name not in self.shared):
                continue
            place = (self.last.get(hotkey, -1), self.tried.get(name, -1), block, hotkey)
            turns.setdefault(hotkey, []).append((place, name, (uid, hotkey, block, digest)))
        for turn in sorted((sorted(t) for t in turns.values()), key=lambda t: (t[0][0][0], t[0][0][2], t[0][0][3]))[:BUDGET]:
            self._turn([(name, claim) for _, name, claim in turn], now)
        known: dict[str, tuple[int | None, str, int]] = dict(names)
        for name in self.settled.keys() - names.keys():       # findings of hotkeys that left: known, not paid
            hotkey, at, _ = name.split(":")
            known[name] = (None, hotkey, int(at))
        w, waiting = payout(known, self.settled, self.tried, now, self.cap, self.burn_uid)
        self._save()
        if waiting[0] < self.since:
            return {}
        self.sent = self.chain.set_weights(w) is not False
        if not self.sent:
            return w        # too soon for the chain: the published evidence stays with the weights it holds
        row = {str(u): x for u, x in w.items()}
        if not self.rounds or self.rounds[-1][1] != row:
            # Two rounds can fall on one block, after a restart: the later weights replace the earlier ones there too.
            self.rounds = [*(r for r in self.rounds if r[0] < now), [now, row]][-ROUNDS:]
            self._save()
        judged = {n: {**self.specs[n], "findings": self.settled[n]} if n in self.settled else None
                  for n in known if n in self.settled or n in self.tried}
        self._write(self.evidence, {"v": 1, "rules": RULES, "block": now, "cap": self.cap, "burn_uid": self.burn_uid,
                                    "claims": judged, "weights": w, "rounds": self.rounds})
        return w
