"""`crucible subnet ...`: run a miner or validator of the red-team subnet, or prepare a spec."""

from __future__ import annotations

import json
import re
import sys
import threading
import time
from pathlib import Path

from .spec import SpecError
from .targets import load_target

DEFAULT_TARGETS = ("weak=examples/weak_subnet", "hardened=examples/hardened_subnet")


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
    text = Path(args.spec).read_text(encoding="utf-8")
    try:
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
            print(f"weights {w}" if w else "catching up on older commitments, no weights set yet", flush=True)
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
    chain = BittensorChain(args.network, args.netuid, args.wallet, args.hotkey)
    v = Validator(chain, _targets(args.target), args.state, burn_uid=args.burn_uid, cap=args.cap,
                  allow_private=args.allow_private)
    return run_rounds(v, args.interval, 1 if args.once else 0)


def _node(p, wallet: bool = True):
    p.add_argument("--network", default="test")
    p.add_argument("--netuid", type=int, required=True)
    p.add_argument("--wallet", required=wallet)
    p.add_argument("--hotkey", required=wallet)


def add_parser(sub) -> None:
    n = sub.add_parser("subnet", help="run a miner or validator of the red-team subnet")
    s = n.add_subparsers(dest="subnet_command", required=True)
    t = s.add_parser("targets", help="list the targets, their ids and attack limits")
    t.add_argument("--json", action="store_true")
    p = s.add_parser("prepare", help="check a spec, store it with a nonce, print the text to commit")
    p.add_argument("spec")
    p.add_argument("--hotkey", required=True, help="the miner's hotkey address (ss58)")
    p.add_argument("--specs", required=True, help="folder the miner serves")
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
    v.add_argument("--cap", type=float, default=10.0, help="score that earns the whole emission (default 10)")
    v.add_argument("--interval", type=int, default=360, help="seconds between rounds (default 360)")
    v.add_argument("--once", action="store_true")
    v.add_argument("--allow-private", action="store_true", help="accept miners on private addresses (local chains only)")
    for parser, func in ((t, cmd_targets), (p, cmd_prepare), (c, cmd_commit), (m, cmd_miner), (v, cmd_validator)):
        if parser in (t, p, v):
            parser.add_argument("--target", action="append", metavar="NAME=DIR",
                                help="a target scenario folder (default: the weak and hardened examples)")
        parser.set_defaults(func=func)
