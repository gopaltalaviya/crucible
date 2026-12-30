"""Check a validator from the outside: its published evidence against the chain.

After each round a validator writes what it judged: every commitment it settled, with the spec and nonce the miner
handed over, and the weights it set. The commitments, their order and the seeds are on chain, so anyone can replay
each spec and work out the same weights. The rules (cap and burn uid) come from the checker, never from the evidence.

What only the validator saw cannot be proven, so it is never called ok: a miner it calls silent, or a commitment it had not judged
yet. Those rows say whether the miner answers now, and the result is "unproven" until somebody settles them."""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from functools import partial

from .isolate import checked
from .judge import Unjudged
from .protocol import DELAY, RULES, commit_text, counted, history
from .spec import commitment, parse_spec
from .targets import Target
from .validator import CLAIM_RE, Judging, fetch, findings_of, payout
from .verify import seeds_from

VERSION = 1
CLOSE = 1e-5            # two computations of the same number, on two machines
MAX_AGE = 1200          # blocks (four hours): older evidence says nothing about the weights set now
LEFT_READS = 1000        # claims of hotkeys that left which are looked up, at most: each is one question to the node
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
        if not all(math.isfinite(float(w)) for _, w in [(int(u), w) for u, w in e["weights"].items()]):
            return "a weight is not a number"
    except (TypeError, ValueError, OverflowError):
        return "the weights are not numbers per uid"
    for name in e["claims"]:
        if not CLAIM_RE.fullmatch(name) or int(name.split(":")[1]) > e["block"]:
            return f"a claim is not named hotkey:block:hash, with a block up to the evidence's: {name[:150]}"
    return None


def _listed(e: dict) -> list[tuple[int, dict[int, float]]] | None:
    """The validator's own list of the weights it set, oldest first, or None when it is broken or does not end with those it published."""
    try:
        rounds = [(int(at), {int(u): float(w) for u, w in row.items()}) for at, row in e["rounds"]]
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return None
    blocks = [at for at, _ in rounds]
    good = rounds and blocks == sorted(set(blocks)) and blocks[-1] <= e["block"] and _same(
        rounds[-1][1], {int(u): float(w) for u, w in e["weights"].items()}, CLOSE)
    return rounds if good else None


def _hidden(rounds: list[tuple[int, dict[int, float]]], on_chain: dict[int, float], since: int, rules: Callable[[int], dict[int, float]]) -> Row:
    """What to make of other weights on chain, on a subnet that hides them for a while. An honest validator's row is one it
    set itself and that was still in force at block `since`, the oldest that may be showing. The list is the validator's own
    word, so a row on it is never called ok."""
    if not on_chain:
        return Row("unproven", "weights on chain: none shown yet. This subnet hides weights for a while: check again later")
    for i, (at, row) in enumerate(rounds):
        until = rounds[i + 1][0] if i + 1 < len(rounds) else None
        if (until is None or until >= since) and _same(row, on_chain, CLOSE_ON_CHAIN):
            then = rules(at)
            agree = "the rules give the same for that block" if _same(then, on_chain, CLOSE_ON_CHAIN) else (
                f"with all it knows now, the rules give {then} for that block, so ask the validator why")
            return Row("unproven", f"weights on chain: {on_chain}, which the validator lists for block {at}; {agree}. "
                                   "This subnet hides weights for a while: check again later")
    if rounds[0][0] > since:
        # A validator that has just started looks like this once. One that keeps starting its list anew hides what it set.
        return Row("unproven", f"weights on chain: {on_chain}, and the validator's list starts at block {rounds[0][0]}, too late to compare. "
                               f"The rules give {rules(since)} for block {since}. Check again later: a validator whose list still starts too late "
                               "then is hiding what it set")
    return Row("problem", f"weights on chain: {on_chain}, which the validator never listed")


def _open(chain, targets: dict[str, Target], uid: int, hotkey: str, digest: str, allow_private: bool) -> dict | None:
    """The committed spec, when the miner hands it over now."""
    try:
        reply = fetch(chain.endpoint(uid), digest, allow_private)
        spec = parse_spec(reply["spec"], targets[json.loads(reply["spec"])["target"]].limits)
        return spec if commitment(spec, hotkey, bytes.fromhex(reply["nonce"])) == digest else None
    except Exception:
        return None


def _bound(targets: dict[str, Target], name: str, claim) -> tuple[Target, dict] | None:
    """The target and spec a claim publishes, when they are what its commitment holds."""
    try:
        target = targets[json.loads(claim["spec"])["target"]]
        spec = parse_spec(claim["spec"], target.limits)
        same = commitment(spec, name.partition(":")[0], bytes.fromhex(claim["nonce"])) == name.rpartition(":")[2]
    except Exception:
        return None
    return (target, spec) if same else None


def check(chain, targets: dict[str, Target], evidence, *, cap: float, burn_uid: int, on_chain: dict[int, float] | None = None,
          lag: int = 0, allow_private: bool = False, max_age: int = MAX_AGE, judging: Judging | None = None) -> list[Row]:
    """`on_chain` is the validator's row on chain; `lag` is how many blocks commit-reveal may keep a newer one hidden."""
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
        return rows     # nothing to read on chain: the node may have dropped the block
    listed = _listed(evidence)
    if listed is None:
        rows.append(Row("problem", "the list of weights this validator set is missing, broken, or does not end with the published ones"))
    names: dict[str, tuple[int | None, str, int]] = {}
    shown = set()
    for uid, hotkey, block, text in chain.commitments(now):
        shown.add(hotkey)
        for b, digest in counted(history(block, text, partial(lambda h, at: chain.commitment(h, at - 1), hotkey))):
            names[f"{hotkey}:{b}:{digest}"] = (uid, hotkey, b)
    # A hotkey that left the subnet still counts as first finder. Only the evidence names it, so it may be invented, and the node
    # may have no answer for it. That must not end the check: it would hide everything else that is wrong.
    unread: dict[str, tuple[int | None, str, int]] = {}
    left = sorted((n for n in claims.keys() - names.keys() if n.partition(":")[0] not in shown), key=lambda n: (claims[n] is None, n))
    for i, name in enumerate(left):      # those with a verdict first: only they can change the weights
        hotkey, at, digest = name.split(":")
        entry = (None, hotkey, int(at))
        if i >= LEFT_READS:
            unread[name] = entry
            continue
        try:
            if chain.commitment(hotkey, int(at)) == (int(at), commit_text(digest)):
                names[name] = entry
        except Exception as e:
            unread[name] = entry
            rows.append(Row("unproven", f"{name}: this hotkey is not on the subnet now, and the chain could not be read for it: {e}"))
    if len(left) > LEFT_READS:
        rows.append(Row("unproven", f"{len(left) - LEFT_READS} more claims of hotkeys that are not on the subnet now were not looked up"))
    settled, tried = {}, set()
    for name, claim in claims.items():
        if name in unread:
            continue
        if name not in names:
            rows.append(Row("problem", f"{name}: the chain shows no such commitment"))
        elif claim is None:
            tried.add(name)
        else:
            _, hotkey, block = names[name]
            bound = _bound(targets, name, claim)
            if bound is None:
                rows.append(Row("problem", f"{name}: the published spec is not the one committed"))
                continue
            target, spec = bound
            if block + DELAY > now:
                rows.append(Row("problem", f"{name}: the validator published a verdict before its seeds existed"))
                continue
            seeds = seeds_from(chain.block_hash(block + DELAY))
            try:
                found = (judging or findings_of)(target, spec, seeds)
            except Unjudged as e:
                rows.append(Row("unproven", f"{name}: could not be replayed here: {e}. The weights below are worked out from "
                                            "what the validator published for it"))
                try:        # the weights must follow from what the validator published, even if that cannot be confirmed
                    settled[name] = checked(claim.get("findings"), target, spec)
                except Unjudged as wrong_claim:
                    rows.append(Row("problem", f"{name}: the validator published {claim.get('findings')}: {wrong_claim}"))
                continue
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
        said = "the validator has no verdict: the miner was silent or judging did not finish" if name in claims else "the validator had not judged this yet"
        uid = today.get(hotkey)
        now_open = None if uid is None else _open(chain, targets, uid, hotkey, name.rpartition(":")[2], allow_private)
        rows.append(Row("unproven", f"{name}: {said}; " + (
            "the miner does not answer now either" if now_open is None else "the miner answers now, so ask the validator why")))
    expected, _ = payout(names, settled, tried, now, cap, burn_uid)
    published = {int(u): float(w) for u, w in evidence["weights"].items()}
    # The same with the findings the validator published for claims the chain could not be read for. When only these explain
    # the weights, the validator is neither confirmed nor caught.
    assumed = {}
    for name in unread:
        bound = _bound(targets, name, claims[name])
        if bound is not None:
            with suppress(Unjudged):        # findings this spec cannot have explain nothing
                assumed[name] = checked(claims[name].get("findings"), *bound)
    with_unread, _ = payout({**names, **unread}, {**settled, **assumed}, tried, now, cap, burn_uid)
    if assumed and not _same(expected, published, CLOSE) and _same(with_unread, published, CLOSE):
        names, settled, expected = {**names, **unread}, {**settled, **assumed}, with_unread
        rows.append(Row("unproven", f"weights: they follow only if {len(assumed)} finding{'' if len(assumed) == 1 else 's'} of hotkeys that "
                                    "left, which the chain could not be read for, are real. Use an archive node to settle this"))
    elif _same(expected, published, CLOSE):
        rows.append(Row("ok", f"weights: recomputed and equal ({len(published)} uids)"))
    else:
        rows.append(Row("problem", f"weights: the rules give {expected}, the validator published {published}"))
    if on_chain is None:
        rows.append(Row("unproven", "weights on chain: not compared (give the validator's uid)"))
    elif _same(expected, on_chain, CLOSE_ON_CHAIN):
        rows.append(Row("ok", "weights on chain: the same"))
    else:
        def rules(at: int) -> dict[int, float]:
            then = {name: v for name, v in names.items() if v[2] + DELAY <= at}
            return payout(then, settled, then.keys() - settled.keys(), at, cap, burn_uid)[0]
        rows.append(_hidden(listed, on_chain, chain.current_block() - lag, rules) if lag and listed else
                    Row("problem", f"weights on chain: {on_chain}, the rules give {expected}"))
    return rows


def report(rows: list[Row]) -> int:
    """Print the rows. 0 when everything was replayed and equal, 1 when something is wrong, 3 when something is unproven."""
    for r in rows:
        # part of the text is the validator's: no escape codes, no line breaks that would look like another row
        print(f"{r.level:<9} " + "".join(c if c.isprintable() else f"<{ord(c):x}>" for c in r.text))
    bad, open_ = (sum(r.level == level for r in rows) for level in ("problem", "unproven"))
    print(f"{bad} wrong, {open_} unproven, {len(rows) - bad - open_} ok")
    return 1 if bad else 3 if open_ else 0
