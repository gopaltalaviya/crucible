"""Turn a verified attack into findings: one per profiting group, keyed by what the attack truly needs.

Each other group is removed in turn; if the profiting group still profits without it, it was padding and
leaves the attack. If a plainer kind of copy does the same with less help, the finding is the plainer one. The key is
the target and the hole: the kind that profits, with every kind of copy counted as one. The kinds that had to help are
recorded beside it. Severity is measured on what is left: the profit ratio (capped), plus one when it holds under both
bond rules."""

from __future__ import annotations

from dataclasses import dataclass

from ..scenario import ScenarioError
from .score import finding_key
from .spec import SpecError
from .targets import Target
from .verify import in_order, target_seeds, verify

MAX_RATIO = 10.0
BOND_RULES = ({"version": 2}, {"version": 3})
# Plainer kinds of copy, and the settings each does without. When one of them profits with less help, the help only
# made up for a spoiled copy, so the finding is the plainer one.
PLAINER = {"noisy_copier": (("output_copier", {"noise"}),),
           "blend": (("output_copier", {"noise", "mix", "scale"}), ("noisy_copier", {"mix", "scale"}))}
REFUSED = (MemoryError, OSError, RuntimeError)     # what scoring code raises when it runs into a limit, or the machine fails


class Unjudged(Exception):
    """Judging did not finish. That says nothing about the spec, so it is not a refusal: try again later."""


def machine_failed(e: Exception) -> bool:
    """Whether a limit or the machine stopped the judging. Any other error is the spec's, and its miner's loss."""
    cause = e.__cause__ if isinstance(e, (ScenarioError, SpecError)) else e
    return isinstance(cause, REFUSED) and not isinstance(cause, RecursionError)


@dataclass(frozen=True)
class Finding:
    key: str
    group: str
    kind: str
    needed: tuple[str, ...]
    severity: float
    helpers: tuple[str, ...] = ()   # kinds the attack needed besides its own; partners it pays do not count


def _without(spec: dict, name: str) -> dict:
    """The spec minus one group, with that group struck from every other group's targets.
    Empty when that leaves a colluder or self-dealer with nothing to target."""
    groups = []
    for g in spec["groups"]:
        if g["name"] == name:
            continue
        if "targets" in g:
            g = {**g, "targets": [t for t in g["targets"] if t != name]}
            if not g["targets"]:
                return {}
        groups.append(g)
    return {**spec, "groups": groups}


def _needed(target: Target, spec: dict, group: str, seeds, yuma) -> dict:
    """Drop groups the profiting group does not need, repeating until nothing more can go, so the
    order of the groups cannot shield padding."""
    changed = True
    while changed:
        changed = False
        for other in [g["name"] for g in spec["groups"] if g["name"] != group]:
            smaller = _without(spec, other)
            if smaller and group in verify(target, smaller, seeds, yuma).profiting:
                spec, changed = smaller, True
    return spec


def _plainer(spec: dict, group: str) -> list[dict]:
    """The same attack with the profiting group swapped for each plainer kind of copy."""
    kind = next(g["kind"] for g in spec["groups"] if g["name"] == group)
    return [{**spec, "groups": [{**{k: v for k, v in g.items() if k not in drop}, "kind": plain}
                                if g["name"] == group else g for g in spec["groups"]]}
            for plain, drop in PLAINER.get(kind, ())]


def _helpers(spec: dict, group: str) -> set[str]:
    """The kinds an attack needs besides its own; partners it pays do not count."""
    role = next(g["role"] for g in spec["groups"] if g["name"] == group)
    return {g["kind"] for g in spec["groups"] if g["name"] != group and g["role"] in ("validator", role)}


def judge(target: Target, spec: dict, seeds: tuple[int, ...]) -> list[Finding]:
    """One finding per distinct key: groups that repeat the same attack inside one spec count once.

    Everything but the last test is measured on the target's own seeds, so the same attack gives the same finding at
    every block, and sending it again until a block is kind to it changes nothing. `seeds` then decide whether it holds."""
    spec = {**spec, "groups": in_order(spec["groups"])}    # groups are taken away in this order
    own = target_seeds(target)
    results = [verify(target, spec, own, y) for y in BOND_RULES]
    found: dict[str, Finding] = {}
    for name in dict.fromkeys(n for r in results for n in r.profiting):
        rule = BOND_RULES[0] if name in results[0].profiting else BOND_RULES[1]
        core = _needed(target, spec, name, own, rule)
        for plain in _plainer(core, name) if _helpers(core, name) else ():
            if name in verify(target, plain, own, rule).profiting:
                plain = _needed(target, plain, name, own, rule)
                if _helpers(plain, name) < _helpers(core, name):
                    core = plain
        if name not in verify(target, core, seeds, rule).profiting:
            continue
        ratios = [dict(verify(target, core, own, y).ratios) for y in BOND_RULES]
        held = [r[name] for r in ratios if name in r]    # never empty: the core profits under `rule`
        severity = min(held[0], MAX_RATIO) + (1.0 if len(held) == len(BOND_RULES) else 0.0)
        kinds = {g["name"]: g["kind"] for g in core["groups"]}
        key = finding_key(target.id, kinds[name])
        if key not in found or severity > found[key].severity:
            found[key] = Finding(key, name, kinds[name], tuple(sorted(set(kinds.values()))), severity,
                                 tuple(sorted(_helpers(core, name))))
    return list(found.values())
