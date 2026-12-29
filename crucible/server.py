"""`crucible serve`: a local web app over the bundled example subnets.

It is meant to run on a developer machine, so it only binds to loopback and treats every request as hostile:
Host and Origin are checked (DNS rebinding, cross-site requests), only GET and JSON POST are accepted, sizes
are capped, a whole request must arrive within REQUEST_SECONDS, open connections are capped,
files come from a fixed allowlist, and a run can only use a bundled example with a small set of
bounded settings. Scenario files execute their scoring code, so arbitrary paths never reach the loader.
"""

from __future__ import annotations

import functools
import io
import json
import math
import socket
import sys
import threading
import time
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .agents import MINER_KINDS, VALIDATOR_KINDS
from .breaking import SHARES, check_fix, price
from .live import live_payload
from .report import format_table, timeline, to_json, verdicts
from .scenario import ScenarioError, load_scenario, override, override_all
from .sim import run
from .subnet.judge import BOND_RULES, judge
from .subnet.score import CAP, Ledger, weights
from .subnet.spec import SpecError, parse_spec
from .subnet.targets import load_target
from .subnet.verify import seed_by_seed, seeds_from, target_seeds

WEB = Path(__file__).resolve().parent / "web"
ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = {
    "weak_subnet": ("Weak subnet", "Validators score accuracy only, so copied output is paid."),
    "hardened_subnet": ("Hardened subnet", "Validators reject duplicates of earlier submissions."),
    "near_copy_subnet": ("Near-copy subnet", "Exact duplicates are rejected, so the copier changes its copy a little."),
}
# The settings a visitor may change, with their type and bounds.
SETTINGS = {
    "colluder.stake": (float, 100.0, 20000.0),
    "copy-validator.lag": (int, 1, 10),
    "sybil-ring.count": (int, 1, 16),
    "yuma.kappa": (float, 0.05, 0.95),
    "run.seed": (int, 0, 2**31 - 1),
    "run.epochs": (int, 5, 200),
}
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}
# Settings with a fixed list of values. A value must be one of these, with the same type.
CHOICES = {
    "copy-validator.kind": ("weight_copier", "late_joiner", "lazy"),
    "colluder.kind": ("colluder", "self_dealer"),
    "copycat.kind": ("output_copier", "noisy_copier"),
    "yuma.version": (2, 3),
    "yuma.liquid_alpha": (False, True),
    "run.scoring": ("scoring.py:score_exact", "scoring.py:score_near"),
}
ONLY_ON = {"run.scoring": "near_copy_subnet"}   # the scoring functions named above exist in this example only
SWEEP_PARAM, SWEEP_VALUES = "colluder.stake", (1500, 3000, 4500, 6000, 8000)
MAX_BODY = 4096
JUDGE_TARGETS = {"weak_subnet": "weak", "hardened_subnet": "hardened", "guarded_subnet": "guarded",
                 "ranked_subnet": "ranked", "winner_subnet": "winner",
                 "peer_subnet": "peer", "gate_subnet": "gate", "shared_subnet": "shared"}
# The scoring functions the owner tools may run, with the answer size each needs. Never a visitor's own code.
RULES = {
    "weak": ("examples/weak_subnet/scoring.py:score", 16),
    "hardened": ("examples/hardened_subnet/scoring.py:score", 16),
    "guarded": ("examples/guarded_subnet/scoring.py:score", 16),
    "ranked": ("examples/ranked_subnet/scoring.py:score", 36),
    "near_exact": ("examples/near_copy_subnet/scoring.py:score_exact", 16),
    "near_fixed": ("examples/near_copy_subnet/scoring.py:score_near", 16),
    "edge_none": ("examples/winner_subnet/scoring.py:score_no_edge", 16),
    "edge_small": ("examples/winner_subnet/scoring.py:score_small_edge", 16),
    "edge_wide": ("examples/winner_subnet/scoring.py:score_wide_edge", 16),
}
COPYING = (0, 10, 20, 30)   # percent of the stake that only copies weights
JUDGE_MAX_GROUPS = 4   # as on the subnet, so one request stays a few seconds
DEMO_SEEDS = seeds_from("0x" + "00" * 31 + "01")   # fixed, so the page gives the same answer every time
MAX_RESPONSE = 512 * 1024
LINGER_SECONDS, LINGER_BYTES = 1.0, 1 << 20
RUNS = threading.BoundedSemaphore(2)   # simulations at once; more get 503
REQUEST_SECONDS = 15.0   # a whole request (headers and body) must arrive within this
MAX_CONNECTIONS = 32    # open connections at once; more are closed straight away
_CACHE: dict = {}
_CACHE_LOCK = threading.RLock()   # the examples need a target, which is cached too
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class BadRequest(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _source_root() -> Path | None:
    """ROOT only when it is this project's source checkout. Installed from a wheel, ROOT is site-packages,
    where an examples/ folder would belong to some other package: its scoring.py must never be run."""
    try:
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None
    table = project.get("project")
    return ROOT if isinstance(table, dict) and table.get("name") == "crucible-subnet" else None


def _scenario(example: str):
    root = _source_root()
    path = root / "examples" / example / "scenario.toml" if root else None
    if path is None or not path.is_file():  # e.g. an installed package without the examples; never echo the path
        raise BadRequest(500, "example files not found: run crucible serve from a source checkout")
    return load_scenario(path)


def run_example(example: str, settings: dict) -> dict:
    result = run(override_all(_scenario(example), settings))
    vs = verdicts(result)
    return {"report": to_json(vs, result), "table": format_table(vs), "timeline": timeline(result)}


def examples_payload() -> str:
    with _CACHE_LOCK:  # computed once, even when the first requests arrive together
        if "examples" not in _CACHE:
            _CACHE["examples"] = _examples_payload()
        return _CACHE["examples"]


def _examples_payload() -> str:
    examples = [{"id": k, "title": t, "description": d, **run_example(k, {})} for k, (t, d) in EXAMPLES.items()]
    base = _scenario("weak_subnet")
    rows = []
    for value in SWEEP_VALUES:
        vs = verdicts(run(override(base, SWEEP_PARAM, value)))
        rows.append({"value": value, "profiting": [v.group for v in vs if v.profits]})
    root = _source_root()
    ci = (root / "action.yml").read_text(encoding="utf-8") if root and (root / "action.yml").is_file() else ""
    limits = {k: {"type": t.__name__, "min": lo, "max": hi} for k, (t, lo, hi) in SETTINGS.items()}
    return json.dumps({"examples": examples, "sweep": {"param": SWEEP_PARAM, "example": "weak_subnet", "rows": rows},
                       "ci": ci, "limits": limits, "choices": {k: list(v) for k, v in CHOICES.items()},
                       "seeds": len(target_seeds(_target("weak_subnet"))) + len(DEMO_SEEDS), "attacks": sorted(k for k in {**MINER_KINDS, **VALIDATOR_KINDS} if k != "honest")})


def _target(example: str):
    with _CACHE_LOCK:
        key = f"target:{example}"
        if key not in _CACHE:
            root = _source_root()
            folder = root / "examples" / example if root else None
            if folder is None or not (folder / "scenario.toml").is_file():
                raise BadRequest(500, "example files not found: run crucible serve from a source checkout")
            _CACHE[key] = load_target(folder, JUDGE_TARGETS[example])
        return _CACHE[key]


def judge_payload(payload) -> dict:
    """Replay an attack spec the way a subnet validator does, on fixed demo seeds."""
    if not isinstance(payload, dict) or set(payload) != {"target", "groups"}:
        raise BadRequest(400, 'body must be {"target": ..., "groups": [...]}')
    example, groups = payload["target"], payload["groups"]
    if not isinstance(example, str) or example not in JUDGE_TARGETS:
        raise BadRequest(400, f"target must be one of {sorted(JUDGE_TARGETS)}")
    if not isinstance(groups, list) or not 1 <= len(groups) <= JUDGE_MAX_GROUPS:
        raise BadRequest(400, f"groups must be a list of 1 to {JUDGE_MAX_GROUPS} attacker groups")
    target = _target(example)
    try:
        spec = parse_spec(json.dumps({"v": 1, "target": target.id, "groups": groups}), target.limits)
    except SpecError as e:
        raise BadRequest(400, str(e)) from None
    return _in_a_slot(functools.partial(_judged, target, spec))


def _judged(target, spec: dict) -> dict:
    findings = judge(target, spec, DEMO_SEEDS)
    return {"target": target.id, "seeds": list(DEMO_SEEDS), "replay": _replay(target, spec, findings), "pay": _pay(findings),
            "limits": {"max_neurons": target.limits.max_neurons, "max_stake": target.limits.max_stake},
            "findings": [{"group": f.group, "kind": f.kind, "needed": list(f.needed),
                          "severity": round(f.severity, 4), "key": f.key} for f in findings]}


def _replay(target, spec: dict, findings: list) -> list[dict]:
    """Seed by seed, whether the attack profits as it was sent: the group and bond rule where it does so most often."""
    own = target_seeds(target)
    runs = [seed_by_seed(target, spec, own + DEMO_SEEDS, y) for y in BOND_RULES]
    names = [findings[0].group] if findings else [g["name"] for g in spec["groups"]]
    best = max(([n in paid for paid in row] for row in runs for n in names), key=sum)
    return [{"seed": s, "fixed": i < len(own), "profits": hit} for i, (s, hit) in enumerate(zip(own + DEMO_SEEDS, best, strict=True))]


def _pay(findings: list) -> dict:
    """What the subnet's own rules pay the first miner to commit this, and one that commits the same later, in a round with no
    other finding. The rest is burned."""
    ledger = Ledger()
    for block, miner in ((1, "first"), (2, "copy")):
        for f in findings:
            ledger.add(f.key, miner, f.severity, block, f.helpers)
    score = {"first": 0.0, "copy": 0.0}
    for _, miner, credit in ledger.credits():
        score[miner] += credit
    w = weights({1: score["first"], 2: score["copy"]}, CAP, 0)
    return {"first": w.get(1, 0), "copy": w.get(2, 0), "burned": w.get(0, 0)}


def _rule(name) -> tuple[str, int]:
    if not isinstance(name, str) or name not in RULES:
        raise BadRequest(400, f"a rule must be one of {list(RULES)}")
    root = _source_root()
    if root is None or not (root / RULES[name][0].rpartition(":")[0]).is_file():
        raise BadRequest(500, "example files not found: run crucible serve from a source checkout")
    return str(root / RULES[name][0]), RULES[name][1]


def _in_a_slot(job) -> dict:
    """Run a simulation in one of the few slots, or refuse when all are taken."""
    if not RUNS.acquire(blocking=False):
        raise BadRequest(503, "busy: too many runs at once, try again")
    try:
        return job()
    finally:
        RUNS.release()


# On every answer. vercel.json repeats them for the hosted page, and a test compares the two.
HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
}


def _once(key: str, job) -> dict:
    """The answer for one of the few offered choices, computed the first time. A known answer needs no slot.
    Two first requests may both compute it."""
    if key not in _CACHE:
        _CACHE[key] = _in_a_slot(job)
    return _CACHE[key]


def price_payload(payload) -> dict:
    if not isinstance(payload, dict) or set(payload) != {"rule", "copying"}:
        raise BadRequest(400, 'body must be {"rule": ..., "copying": ...}')
    name, copying = payload["rule"], payload["copying"]
    path, dim = _rule(name)
    if type(copying) is not int or copying not in COPYING:
        raise BadRequest(400, f"copying must be one of {list(COPYING)}")

    def job() -> dict:
        result = price(path, dim=dim, copying=copying)
        low = result.lowest
        command = f"crucible price {RULES[name][0]}" + (f" --copying {copying}" if copying else "") + (f" --dim {dim}" if dim != 16 else "")
        return {"rule": name, "copying": copying, "percent": low.percent if low else None, "attack": low.attack if low else None,
                "rows": [{"attack": r.attack, "bond_rule": r.bond_rule, "percent": r.percent} for r in result.rows],
                "most": SHARES[-1], "seeds": len(result.seeds), "command": command}
    return _once(f"price:{name}:{copying}", job)


def fix_payload(payload) -> dict:
    if not isinstance(payload, dict) or set(payload) != {"before", "after"}:
        raise BadRequest(400, 'body must be {"before": ..., "after": ...}')
    before, after = payload["before"], payload["after"]
    (old, dim), (new, dim2) = _rule(before), _rule(after)
    if before == after:
        raise BadRequest(400, "choose two different rules")

    def job() -> dict:
        size = max(dim, dim2)
        result = check_fix(old, new, dim=size)
        command = f"crucible fix-check {RULES[before][0]} {RULES[after][0]}" + (f" --dim {size}" if size != 16 else "")
        return {"before": before, "after": after, "clean": result.clean, "seeds": len(result.seeds),
                "honest_before": round(result.honest_before, 4), "honest_after": round(result.honest_after, 4),
                "honest_worse": result.honest_worse, "command": command,
                "rows": [{"attack": r.attack, "bond_rule": r.bond_rule, "state": r.state} for r in result.rows]}
    return _once(f"fix:{before}:{after}", job)


POSTS = {"/api/judge": judge_payload, "/api/price": price_payload, "/api/fix-check": fix_payload}


def parse_run(payload) -> tuple[str, dict]:
    if not isinstance(payload, dict) or not set(payload) <= {"example", "set"} or "example" not in payload:
        raise BadRequest(400, "body must be {\"example\": ..., \"set\": {...}}")
    example = payload["example"]
    if not isinstance(example, str) or example not in EXAMPLES:
        raise BadRequest(400, f"example must be one of {sorted(EXAMPLES)}")
    settings = payload.get("set", {})
    if not isinstance(settings, dict) or len(settings) > len(SETTINGS) + len(CHOICES):
        raise BadRequest(400, "set must be an object of settings")
    clean = {}
    for key, value in settings.items():
        if key in CHOICES:
            if ONLY_ON.get(key, example) != example:
                raise BadRequest(400, f"{key} can only be changed on {ONLY_ON[key]}")
            if not any(type(value) is type(c) and value == c for c in CHOICES[key]):
                raise BadRequest(400, f"{key} must be one of {list(CHOICES[key])}")
            clean[key] = value
            continue
        if key not in SETTINGS:
            raise BadRequest(400, f"setting {key!r} cannot be changed here; allowed: {sorted([*SETTINGS, *CHOICES])}")
        kind, lo, hi = SETTINGS[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise BadRequest(400, f"{key} must be a number")
        if kind is int and not (isinstance(value, int) or (isinstance(value, float) and value.is_integer())):
            raise BadRequest(400, f"{key} must be a whole number")
        if not lo <= value <= hi or not math.isfinite(value):   # the range first: isfinite overflows on a huge int
            raise BadRequest(400, f"{key} must be between {lo} and {hi}")
        clean[key] = int(value) if kind is int else float(value)
    return example, clean


class _DeadlineReader(io.RawIOBase):
    """Socket reads that share one deadline per request: a client that sends a byte now and then,
    each inside the idle timeout, still cannot hold a thread longer than REQUEST_SECONDS."""

    def __init__(self, sock: socket.socket):
        self.sock, self.deadline = sock, math.inf

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("request not received in time")
        self.sock.settimeout(min(left, Handler.timeout))
        return self.sock.recv_into(buffer)


class Handler(BaseHTTPRequestHandler):
    server_version = "crucible"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 10  # seconds a connection may sit idle or trickle a body
    server: ThreadingHTTPServer   # always the _Server below, which has server_port

    def log_message(self, fmt, *args):  # keep the terminal quiet; requests are not logged
        pass

    def setup(self):
        super().setup()
        self._reader = _DeadlineReader(self.connection)
        self.rfile = io.BufferedReader(self._reader)

    def handle_one_request(self):
        self._reader.deadline = time.monotonic() + REQUEST_SECONDS   # counts the wait for the request too
        super().handle_one_request()

    # --- responses ------------------------------------------------------------------------
    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
        if len(body) > MAX_RESPONSE:
            status, body, ctype = 500, b'{"error": "response too large"}', "application/json"
        self.connection.settimeout(self.timeout)   # the read deadline does not shorten the reply
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in {**HEADERS, **(extra or {})}.items():
            self.send_header(k, v)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, data) -> None:
        self._send(status, data.encode() if isinstance(data, str) else json.dumps(data).encode(),
                   "application/json")

    def _error(self, status: int, message: str, extra: dict | None = None):
        self.close_connection = True   # a refused client gets no kept-alive slot to hold (MAX_CONNECTIONS)
        self._send(status, json.dumps({"error": message}).encode(), "application/json", extra)

    def finish(self):
        super().finish()
        if self.close_connection:
            self._linger()

    def _linger(self):
        # A request refused before its body was read leaves bytes in the socket; closing then makes Windows
        # reset the connection and the client loses the response. Drain a bounded amount first.
        try:
            self.connection.shutdown(socket.SHUT_WR)
            end, drained = time.monotonic() + LINGER_SECONDS, 0
            while drained < LINGER_BYTES:
                left = end - time.monotonic()   # one deadline for the whole drain, not one per read
                if left <= 0:
                    break
                self.connection.settimeout(left)
                chunk = self.connection.recv(65536)
                if not chunk:
                    break
                drained += len(chunk)
        except OSError:
            pass

    # --- guards ---------------------------------------------------------------------------
    def _allowed_hosts(self) -> set[str]:
        port = self.server.server_port   # set by HTTPServer.server_bind
        return {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _host_allowed(self) -> bool:
        return self.headers.get("Host", "") in self._allowed_hosts()

    def _origin_allowed(self, origin: str) -> bool:
        return origin in {f"http://{h}" for h in self._allowed_hosts()}

    def _guard(self) -> bool:
        parts = self.requestline.split(" ")
        if len(parts) != 3 or parts[1] != self.path:  # the stdlib rewrites '//x' to '/x'; match the raw path
            self._error(404, "not found")
            return False
        if not self._host_allowed():
            self._error(403, "bad Host header")
            return False
        origin = self.headers.get("Origin")
        if origin is not None and not self._origin_allowed(origin):
            self._error(403, "cross-origin request refused")
            return False
        # Opening the page from a link elsewhere is a cross-site navigation and harmless; the API is not.
        is_api = self.path.startswith("/api/") or self.command == "POST"
        if is_api and self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            self._error(403, "cross-site request refused")
            return False
        return True

    def _refuse_method(self):
        self.close_connection = True
        self._error(405, "method not allowed", {"Allow": "GET, POST"})

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_HEAD = do_TRACE = do_CONNECT = _refuse_method

    # --- routes ---------------------------------------------------------------------------
    def do_GET(self):
        if not self._guard():
            return
        if self.path == "/api/examples":
            try:
                return self._json(200, examples_payload())
            except BadRequest as e:
                return self._error(e.status, str(e))
            except Exception:
                return self._error(500, "internal error")
        if self.path == "/api/live":
            try:
                return self._json(200, live_payload())
            except BadRequest as e:
                return self._error(e.status, str(e))
            except Exception:
                return self._error(500, "internal error")
        if self.path == "/api/run" or self.path in POSTS:
            return self._refuse_method()
        entry = STATIC.get(self.path.partition("?")[0])    # a shared link may carry ?utm_source=...
        if entry is None:
            return self._error(404, "not found")
        self._send(200, (WEB / entry[0]).read_bytes(), entry[1])

    def do_POST(self):
        self.close_connection = True
        if not self._guard():
            return
        if self.path != "/api/run" and self.path not in POSTS:
            return self._error(404, "not found")
        ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if ctype != "application/json":
            return self._error(415, "Content-Type must be application/json")
        length = self.headers.get("Content-Length")
        if length is None:
            return self._error(411, "Content-Length required")
        if not (length.isascii() and length.isdecimal() and len(length) <= 6):
            return self._error(400, "bad Content-Length")
        if int(length) > MAX_BODY:
            return self._error(413, f"body over {MAX_BODY} bytes")
        try:
            try:
                payload = json.loads(self.rfile.read(int(length)) or b"null")
            except (ValueError, RecursionError):   # not JSON, not UTF-8, or nested too deep
                return self._error(400, "body is not valid JSON")
            if self.path in POSTS:
                job = functools.partial(POSTS[self.path], payload)
            else:
                example, settings = parse_run(payload)
                job = functools.partial(_in_a_slot, functools.partial(run_example, example, settings))
            data = json.dumps(job(), allow_nan=False)   # NaN is not JSON
        except BadRequest as e:
            return self._error(e.status, str(e))
        except ScenarioError as e:
            return self._error(400, str(e))
        except Exception:
            return self._error(500, "internal error")
        self._json(200, data)


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False  # SO_REUSEADDR would let another local process bind the same port
    daemon_threads = True

    def server_activate(self):
        super().server_activate()
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):   # full: close at once rather than start another thread
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], ConnectionError):   # the client hung up (e.g. a browser dropping a kept-alive connection): not a server fault
            return
        super().handle_error(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def server_bind(self):
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(host: str = "127.0.0.1", port: int = 8770) -> ThreadingHTTPServer:
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError("crucible serve only binds to loopback (127.0.0.1)")
    return _Server(("127.0.0.1", port), Handler)


def serve(port: int = 8770) -> None:
    serve_until_stopped(make_server(port=port))


def serve_until_stopped(httpd: ThreadingHTTPServer) -> None:
    """Serve an already bound server until Ctrl+C, then close it."""
    print(f"Crucible on http://127.0.0.1:{httpd.server_address[1]}/  (Ctrl+C to stop)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
