"""Check a validator from the outside: its published evidence against the chain.

After each round a validator writes what it judged: every commitment it settled, with the spec and nonce the miner
handed over, and the weights it set. The commitments, their order and the seeds are on chain, so anyone can replay
each spec and work out the same weights. The rules (cap and burn uid) come from the checker, never from the evidence.

What only the validator saw cannot be proven, so it is never called ok: a miner it calls silent, or a commitment it had not judged
yet. Those rows say whether the miner answers now, and the result is "unproven" until somebody settles them."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import partial

from .protocol import DELAY, RULES, commit_text, history
from .spec import commitment, parse_spec
from .targets import Target
from .validator import fetch, findings_of, payout
from .verify import seeds_from

VERSION = 1
CLOSE = 1e-5            # two computations of the same number, on two machines
MAX_AGE = 1200          # blocks (four hours): older evidence says nothing about the weights set now
CLOSE_ON_CHAIN = 1e-3   # the chain rounds each weight to 1 in 65,535


@dataclass(frozen=True)
class Row:
    level: str   # "ok", "unproven" or "problem"
    text: str


def _same(a: dict[int, float], b: dict[int, float], within: float) -> bool:
    return all(abs(a.get(u, 0.0) - b.get(u, 0.0)) <= within for u in a.keys() | b.keys())


def _same_findings(a: list, b) -> bool:
    try:
        return len(a) == len(b) and all(x[0] == y[0] and abs(x[1] - y[1]) <= CLOSE and x[2] == y[2]
                                        for x, y in zip(a, b, strict=True))
    except (TypeError, IndexError, KeyError):
        return False


def _shape(e) -> str | None:
    """What is wrong with the evidence file itself, if anything."""
    if not isinstance(e, dict) or e.get("v") != VERSION:
        return f"this is not version {VERSION} evidence"
    if not (isinstance(e.get("block"), int) and isinstance(e.get("claims"), dict) and isinstance(e.get("weights"), dict)
            and isinstance(e.get("burn_uid"), int) and isinstance(e.get("cap"), (int, float))):
        return "the evidence is incomplete"
    try:
        if not all(math.isfinite(float(w)) for u, w in e["weights"].items() if int(u) >= 0):
            return "a weight is not a number"
    except (TypeError, ValueError):
        return "the weights are not numbers per uid"
    return None


def _open(chain, targets: dict[str, Target], uid: int, hotkey: str, digest: str, allow_private: bool) -> dict | None:
    """The committed spec, when the miner hands it over now."""
    try:
        reply = fetch(chain.endpoint(uid), digest, allow_private)
        spec = parse_spec(reply["spec"], targets[json.loads(reply["spec"])["target"]].limits)
        return spec if commitment(spec, hotkey, bytes.fromhex(reply["nonce"])) == digest else None
    except Exception:
        return None


def check(chain, targets: dict[str, Target], evidence, *, cap: float, burn_uid: int, on_chain: dict[int, float] | None = None,
          may_lag: bool = False, allow_private: bool = False, max_age: int = MAX_AGE) -> list[Row]:
    """`on_chain` is the validator's row on chain; `may_lag` says that commit-reveal may still show an older one."""
    wrong = _shape(evidence)
    if wrong:
        return [Row("problem", wrong)]
    now, claims, rows = evidence["block"], evidence["claims"], []
    if evidence.get("rules") != RULES:
        return [Row("problem", f"the evidence follows rules {evidence.get('rules')}, this checker has rules {RULES}")]
    if evidence["cap"] != cap or evidence["burn_uid"] != burn_uid:
        rows.append(Row("problem", f"the validator used cap {evidence['cap']} and burn uid {evidence['burn_uid']}, "
                                   f"the subnet's are {cap} and {burn_uid}"))
    age = chain.current_block() - now
    if not 0 <= age <= max_age:
        rows.append(Row("problem", f"the evidence is {age} blocks old, more than {max_age}" if age > 0 else
                        "the evidence is from a block that does not exist yet"))
        if age < 0:
            return rows
    names: dict[str, tuple[int | None, str, int]] = {}
    shown = set()
    for uid, hotkey, block, text in chain.commitments(now):
        shown.add(hotkey)
        for b, digest in history(block, text, partial(lambda h, at: chain.commitment(h, at - 1), hotkey)):
            names[f"{hotkey}:{b}:{digest}"] = (uid, hotkey, b)
    for name in claims.keys() - names.keys():       # a hotkey that left the subnet still counts as first finder
        hotkey, _, rest = name.partition(":")
        at, _, digest = rest.partition(":")
        if hotkey not in shown and at.isdecimal() and chain.commitment(hotkey, int(at)) == (int(at), commit_text(digest)):
            names[name] = (None, hotkey, int(at))
    settled, tried = {}, set()
    for name, claim in claims.items():
        if name not in names:
            rows.append(Row("problem", f"{name}: the chain shows no such commitment"))
        elif claim is None:
            tried.add(name)
        else:
            _, hotkey, block = names[name]
            try:
                target = targets[json.loads(claim["spec"])["target"]]
                spec = parse_spec(claim["spec"], target.limits)
                bound = commitment(spec, hotkey, bytes.fromhex(claim["nonce"])) == name.rpartition(":")[2]
            except Exception:
                bound = False
            if not bound:
                rows.append(Row("problem", f"{name}: the published spec is not the one committed"))
                continue
            found = findings_of(target, spec, seeds_from(chain.block_hash(block + DELAY)))
            if _same_findings(found, claim.get("findings")):
                rows.append(Row("ok", f"{name}: replayed, {len(found)} finding{'' if len(found) == 1 else 's'}"))
            else:
                rows.append(Row("problem", f"{name}: a replay gives {found}, the validator published {claim.get('findings')}"))
            settled[name] = found
    today = {hotkey: uid for uid, hotkey, _, _ in chain.commitments(chain.current_block())}    # and today's addresses
    for name, (uid, hotkey, block) in names.items():
        if name in settled or block + DELAY > now or claims.get(name) is not None:
            continue
        if uid is None:
            rows.append(Row("unproven", f"{name}: this hotkey left the subnet and the validator does not know its spec. If it "
                                        "found something first, a later finder may be paid for it"))
            continue
        said = "the validator says this miner was silent" if name in claims else "the validator had not judged this yet"
        uid = today.get(hotkey)
        now_open = None if uid is None else _open(chain, targets, uid, hotkey, name.rpartition(":")[2], allow_private)
        rows.append(Row("unproven", f"{name}: {said}; " + (
            "the miner does not answer now either" if now_open is None else "the miner answers now, so ask the validator why")))
    expected, _ = payout(names, settled, tried, now, cap, burn_uid)
    published = {int(u): float(w) for u, w in evidence["weights"].items()}
    if _same(expected, published, CLOSE):
        rows.append(Row("ok", f"weights: recomputed and equal ({len(published)} uids)"))
    else:
        rows.append(Row("problem", f"weights: the rules give {expected}, the validator published {published}"))
    if on_chain is None:
        rows.append(Row("unproven", "weights on chain: not compared (give the validator's uid)"))
    elif _same(expected, on_chain, CLOSE_ON_CHAIN):
        rows.append(Row("ok", "weights on chain: the same"))
    else:
        rows.append(Row("unproven" if may_lag else "problem", f"weights on chain: {on_chain}, the rules give {expected}" + (
            ". This subnet hides weights for a while, so the chain may show an older round: check again later" if may_lag else "")))
    return rows


def report(rows: list[Row]) -> int:
    """Print the rows. 0 when everything was replayed and equal, 1 when something is wrong, 3 when something is unproven."""
    for r in rows:
        print(f"{r.level:<9} {r.text}")
    bad, open_ = (sum(r.level == level for r in rows) for level in ("problem", "unproven"))
    print(f"{bad} wrong, {open_} unproven, {len(rows) - bad - open_} ok")
    return 1 if bad else 3 if open_ else 0
