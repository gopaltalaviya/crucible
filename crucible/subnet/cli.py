"""`crucible subnet ...`: run a miner or validator of the red-team subnet, or prepare a spec."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import threading
import time
from pathlib import Path

from .score import CAP
from .spec import SpecError, parse_spec
from .targets import load_target

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"      # beside the package, from whatever folder the command runs
DEFAULT_TARGETS = tuple(f"{name}={EXAMPLES / f'{name}_subnet'}" for name in ("weak", "hardened", "guarded", "ranked", "winner", "peer", "gate", "shared"))


NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,40}")
SS58_RE = re.compile(r"[1-9A-HJ-NP-Za-km-z]{47,48}")


def _targets(pairs):
    out = {}
    for pair in pairs or DEFAULT_TARGETS:
        name, _, folder = pair.partition("=")
        t = load_target(folder, name)
        out[t.id] = t
    return out


def cmd_targets(args) -> int:
    ts = _targets(args.target).values()
    if args.json:
        print(json.dumps([{"id": t.id, "max_neurons": t.limits.max_neurons, "max_stake": t.limits.max_stake}
                          for t in ts]))
    else:
        for t in ts:
            print(f"{t.id}  attack at most {t.limits.max_neurons} neurons, {t.limits.max_stake:g} stake")
    return 0


def cmd_prepare(args) -> int:
    from .miner import prepare
    try:
        text = Path(args.spec).read_text(encoding="utf-8")
        if not SS58_RE.fullmatch(args.hotkey):
            raise SpecError("--hotkey must be the hotkey's address (ss58), not its wallet name")
        head = json.loads(text)
        target = _targets(args.target).get(head.get("target") if isinstance(head, dict) else None)
        if target is None:
            raise SpecError("spec names no known target (see: crucible subnet targets)")
        print(prepare(args.specs, text, args.hotkey, target.limits))
    except (SpecError, ValueError) as e:
        print(f"crucible: {e}", file=sys.stderr)
        return 2
    return 0


def cmd_report(args) -> int:
    from .intake import report
    targets = {t.name: t for t in _targets(args.target).values()}
    if args.name not in targets:
        print(f"crucible: no target {args.name!r} (known: {', '.join(sorted(targets))})", file=sys.stderr)
        return 2
    target = targets[args.name]
    r = report(target, _apart)
    print(f"{target.id}: an attack may use {target.limits.max_neurons} neurons and {target.limits.max_stake:g} stake")
    for t in r.tries:
        print(f"{t.name:<13} {'PAID' if t.severity else 'contained':<10} {f'severity {t.severity:.2f}' if t.severity else '':<14} judged in {t.seconds:.1f} s")
    for p in r.problems:
        print(f"problem: {p}")
    print("cannot be a target yet" if r.problems else "can be a target: honest work is paid, junk is not, and verdicts are quick and repeatable")
    return 1 if r.problems else 0


def cmd_search(args) -> int:
    from .judge import judge
    from .search import practice_seeds, search
    from .verify import seeds_from
    targets = {t.name: t for t in _targets(args.target).values()}
    if args.name not in targets:
        print(f"crucible: no target {args.name!r} (known: {', '.join(sorted(targets))})", file=sys.stderr)
        return 2
    target = targets[args.name]
    found = search(target, args.kind, args.tries, args.seed, climb=not args.random, helpers=not args.no_helpers)
    print(f"{target.id}: {args.tries} tries of {args.kind}, practice seeds {practice_seeds(args.seed)}")
    for n, value in found.curve:
        print(f"  after {n:>5} tries  {value:.2f}x of honest pay")
    text = json.dumps(found.spec)
    spec = parse_spec(text, target.limits)
    findings = judge(target, spec, seeds_from(hashlib.sha256(f"fresh:{args.seed}".encode()).hexdigest()))
    if not findings:
        print("nothing reproduced on 5 fresh seeds")
        return 1
    for f in findings:
        print(f"on 5 fresh seeds: {f.kind} reproduces, severity {f.severity:.2f}, needs {' + '.join(f.needed)}")
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
        print(f"saved to {args.out}")
    else:
        print(text)
    return 0


def _tries(text: str) -> int:
    n = int(text)
    if not 1 <= n <= 100_000:
        raise argparse.ArgumentTypeError("must be from 1 to 100000")
    return n


def _apart(target, spec, seeds) -> list:
    """Judge in a process with limits, because it runs the target's code."""
    from .isolate import isolated
    from .judge import Unjudged
    try:
        return isolated(target, spec, seeds)
    except Unjudged as e:
        print(f"crucible: no verdict on a spec for {target.id}, it will be tried again: {e}", file=sys.stderr)
        raise


def _can_judge(targets) -> bool:
    """Judge one plain copier on every target. A validator that gets no verdicts would send everything to the burn uid."""
    from .judge import Unjudged
    from .verify import seeds_from
    for t in targets.values():
        try:
            spec = parse_spec(json.dumps({"v": 1, "target": t.id, "groups": [{"name": "copy", "kind": "output_copier"}]}), t.limits)
        except SpecError:
            continue        # too few neurons for any attack, so nothing on it will ever be judged
        try:
            _apart(t, spec, seeds_from("0x" + "00" * 32))
        except Unjudged:
            print(f"crucible: this machine cannot judge {t.id}, so the validator does not start", file=sys.stderr)
            return False
    return True


def cmd_check(args) -> int:
    from .btchain import BittensorChain
    from .check import check, report
    from .publish import load_evidence
    try:
        evidence = json.loads(load_evidence(args.evidence))
    except (OSError, ValueError, RecursionError) as e:
        print(f"crucible: cannot read {args.evidence}: {e}", file=sys.stderr)
        return 2
    targets = _targets(args.target)
    try:
        chain = BittensorChain(args.network, args.netuid)
        row = chain.weights_of(args.validator) if args.validator is not None else None
        rows = check(chain, targets, evidence, cap=args.cap, burn_uid=args.burn_uid, on_chain=row,
                     lag=chain.weights_lag() if row is not None else 0, allow_private=args.allow_private, judging=_apart)
    except Exception as e:   # the node, not the validator: no verdict
        print(f"crucible: cannot check, the chain did not answer: {e}\nA node drops old blocks. Use the validator's newest "
              "evidence file, or an archive node with --network.", file=sys.stderr)
        return 2
    return report(rows)


def cmd_selfaudit(args) -> int:
    from .selfaudit import run_all
    return run_all()


def cmd_commit(args) -> int:
    from .btchain import commit
    from .protocol import ProtocolError
    try:
        commit(args.network, args.netuid, args.wallet, args.hotkey, args.text)
    except ProtocolError as e:
        print(f"crucible: {e}", file=sys.stderr)
        return 2
    return 0


def cmd_miner(args) -> int:
    from .btchain import BittensorChain
    from .miner import make_server, on_chain
    if args.announce_ip:
        from .btchain import announce
        announce(args.network, args.netuid, args.wallet, args.hotkey, args.announce_ip, args.port)
    chain = BittensorChain(args.network, args.netuid, args.wallet, args.hotkey)
    address = chain.wallet.hotkey.ss58_address
    released: set[str] = set()
    known: dict = {}
    server = make_server(args.specs, args.host, args.port, released)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"serving specs from {args.specs} on {args.host}:{server.server_address[1]}", flush=True)
    while True:
        try:
            for digest in on_chain(chain, address, known):
                if digest not in released:
                    released.add(digest)
                    print(f"now serving {digest}", flush=True)
        except Exception as e:   # the node, not the specs: keep serving what is out already
            print(f"crucible: cannot read the chain, trying again: {e}", file=sys.stderr, flush=True)
        time.sleep(12)


def run_rounds(v, interval: float, limit: int = 0) -> int:
    """Run the validator, `limit` rounds or for ever. A round that fails is reported and the next one still runs.
    Returns 1 when the last round failed."""
    done = 0
    while True:
        wait = interval
        try:
            w = v.step()
            late = "" if getattr(v, "sent", True) else "  (not sent: the chain takes new weights later)"
            print(f"weights {w}{late}" if w else "catching up on older commitments, no weights set yet", flush=True)
            code = 0
            if not w:
                wait = min(1, interval)
        except Exception as e:
            print(f"crucible: round failed, no weights set: {e}", file=sys.stderr, flush=True)
            code = 1
        done += 1
        if done == limit:
            return code
        time.sleep(wait)


def cmd_validator(args) -> int:
    from .btchain import BittensorChain
    from .validator import Validator
    targets = _targets(args.target)
    if not _can_judge(targets):
        return 2
    chain = BittensorChain(args.network, args.netuid, args.wallet, args.hotkey)
    v = Validator(chain, targets, args.state, burn_uid=args.burn_uid, cap=args.cap,
                  allow_private=args.allow_private, peers=args.peer or (), judging=_apart)
    return run_rounds(v, args.interval, 1 if args.once else 0)


def _evidence(text: str) -> tuple[str, Path]:
    name, _, file = text.partition("=")
    if not NAME_RE.fullmatch(name) or not file:
        raise argparse.ArgumentTypeError("must be NAME=FILE, the name in letters, digits, - and _")
    return name, Path(file)


def _label(text: str) -> tuple[int, str]:
    uid, _, name = text.partition("=")
    if not (uid.isascii() and uid.isdecimal() and NAME_RE.fullmatch(name)):
        raise argparse.ArgumentTypeError("must be UID=NAME, the name in letters, digits, - and _")
    return int(uid), name


def _seconds(text: str) -> int:
    if not (text.isascii() and text.isdecimal() and 5 <= int(text) <= 300):       # the page calls a state of 10 minutes out of date
        raise argparse.ArgumentTypeError("must be 5 to 300 seconds")
    return int(text)


def cmd_publish(args) -> int:
    from .btchain import BittensorChain
    from .publish import MAX_FILES, Board, make_server
    if len(args.evidence) > MAX_FILES:
        print(f"crucible: at most {MAX_FILES} evidence files", file=sys.stderr)
        raise SystemExit(2)
    board = Board(BittensorChain(args.network, args.netuid), args.network, args.netuid, dict(args.evidence), dict(args.label), args.burn_uid)
    server = make_server(board, args.host, args.port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"publishing /status.json and {len(board.evidence)} evidence files on {args.host}:{server.server_address[1]}", flush=True)
    while True:
        board.refresh()
        time.sleep(args.interval)


def _node(p, wallet: bool = True):
    p.add_argument("--network", default="test")
    p.add_argument("--netuid", type=int, required=True)
    if wallet:
        p.add_argument("--wallet", required=True)
        p.add_argument("--hotkey", required=True)


def add_parser(sub) -> None:
    n = sub.add_parser("subnet", help="run a miner or validator of the red-team subnet")
    s = n.add_subparsers(dest="subnet_command", required=True)
    t = s.add_parser("targets", help="list the targets, their ids and attack limits")
    t.add_argument("--json", action="store_true")
    p = s.add_parser("prepare", help="check a spec, store it with a nonce, print the text to commit")
    p.add_argument("spec")
    p.add_argument("--hotkey", required=True, help="the miner's hotkey address (ss58)")
    p.add_argument("--specs", required=True, help="folder the miner serves")
    r = s.add_parser("report", help="play plain attacks on a target and say whether it can be one")
    r.add_argument("name", help="a target's name, for example gate, or the NAME of --target NAME=DIR")
    f = s.add_parser("search", help="look for an attack on a target, judge it on fresh seeds and save it")
    f.add_argument("name", help="a target's name, for example guarded")
    f.add_argument("--kind", choices=("blend", "junk", "noisy_copier", "output_copier", "sybil"), default="blend")
    f.add_argument("--tries", type=_tries, default=200)
    f.add_argument("--seed", type=int, default=0, help="another seed is another search")
    f.add_argument("--random", action="store_true", help="only guess, to compare with the search")
    f.add_argument("--no-helpers", action="store_true", help="never add a colluding validator")
    f.add_argument("--out", help="save the spec here when it reproduces")
    c = s.add_parser("commit", help="commit a prepared spec's text on chain")
    _node(c)
    c.add_argument("--text", required=True)
    m = s.add_parser("miner", help="serve prepared specs over HTTP")
    _node(m)
    m.add_argument("--specs", required=True)
    m.add_argument("--host", default="0.0.0.0")  # noqa: S104 (a miner must be reachable by validators)
    m.add_argument("--port", type=int, default=8091)
    m.add_argument("--announce-ip", help="publish this address on chain before serving")
    v = s.add_parser("validator", help="judge commitments and set weights")
    _node(v)
    v.add_argument("--state", default="crucible-validator.json")
    v.add_argument("--burn-uid", type=int, default=0)
    v.add_argument("--cap", type=float, default=CAP,
                   help=f"score that earns the whole emission; the same for every validator (default {CAP:g})")
    v.add_argument("--peer", action="append", metavar="FILE",
                   help="another validator's evidence file, read every round for specs a miner did not hand over here")
    v.add_argument("--interval", type=int, default=360, help="seconds between rounds (default 360)")
    v.add_argument("--once", action="store_true")
    v.add_argument("--allow-private", action="store_true", help="accept miners on private addresses (local chains only)")
    k = s.add_parser("check", help="replay a validator's evidence file against the chain; needs no wallet")
    _node(k, wallet=False)
    k.add_argument("evidence", help="the validator's .evidence.json file, or the http(s) address where it is published")
    k.add_argument("--validator", type=int, metavar="UID", help="also compare with this validator's weights on chain")
    k.add_argument("--burn-uid", type=int, default=0, help="the subnet's burn uid (default 0)")
    k.add_argument("--cap", type=float, default=CAP, help=f"the subnet's cap (default {CAP:g})")
    k.add_argument("--allow-private", action="store_true", help="ask miners on private addresses (local chains only)")
    b = s.add_parser("publish", help="serve the subnet's state and validators' evidence over HTTP, read-only; needs no wallet")
    _node(b, wallet=False)
    b.add_argument("--evidence", action="append", default=[], type=_evidence, metavar="NAME=FILE",
                   help="serve this evidence file as /evidence/NAME.json (repeat for more)")
    b.add_argument("--label", action="append", default=[], type=_label, metavar="UID=NAME", help="a name to show for a uid (repeat for more)")
    b.add_argument("--host", default="0.0.0.0")  # noqa: S104 (it is there to be read by others)
    b.add_argument("--port", type=int, default=8094)
    b.add_argument("--burn-uid", type=int, default=0, help="the subnet's burn uid (default 0)")
    b.add_argument("--interval", type=_seconds, default=60, help="seconds between reads of the chain (default 60)")
    a = s.add_parser("selfaudit", help="play every known attack on the subnet's own reward rules, on this machine")
    a.set_defaults(func=cmd_selfaudit)
    for parser, func in ((k, cmd_check), (t, cmd_targets), (p, cmd_prepare), (r, cmd_report), (f, cmd_search), (c, cmd_commit), (m, cmd_miner), (v, cmd_validator),
                         (b, cmd_publish)):
        if parser in (t, p, r, f, v, k):
            parser.add_argument("--target", action="append", metavar="NAME=DIR",
                                help="a target scenario folder (default: the bundled ones, see `crucible subnet targets`)")
        parser.set_defaults(func=func)
