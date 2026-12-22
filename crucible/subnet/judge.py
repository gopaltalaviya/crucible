"""Turn a verified attack into findings: one per profiting group, keyed by what the attack truly needs.

Each other group is removed in turn; if the profiting group still profits without it, it was padding and
leaves the key. Severity is the profit ratio (capped), plus one when the attack holds under both bond rules."""

from __future__ import annotations

from dataclasses import dataclass

from .score import finding_key
from .targets import Target
from .verify import verify

MAX_RATIO = 10.0
BOND_RULES = ({"version": 2}, {"version": 3})


@dataclass(frozen=True)
class Finding:
    key: str
    group: str
    kind: str
    needed: tuple[str, ...]
    severity: float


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


def judge(target: Target, spec: dict, seeds: tuple[int, ...]) -> list[Finding]:
    """One finding per distinct key: groups that repeat the same attack inside one spec count once."""
    results = [verify(target, spec, seeds, y) for y in BOND_RULES]
    hits = dict(results[0].ratios)
    for name, ratio in results[1].ratios:
        hits.setdefault(name, ratio)
    found: dict[str, Finding] = {}
    for name, ratio in hits.items():
        rule = BOND_RULES[0] if name in dict(results[0].ratios) else BOND_RULES[1]
        core = _needed(target, spec, name, seeds, rule)
        kinds = {g["name"]: g["kind"] for g in core["groups"]}
        both = all(name in dict(r.ratios) for r in results)
        severity = min(ratio, MAX_RATIO) + (1.0 if both else 0.0)
        key = finding_key(target.id, list(kinds.values()), kinds[name])
        if key not in found or severity > found[key].severity:
            found[key] = Finding(key, name, kinds[name], tuple(sorted(set(kinds.values()))), severity)
    return list(found.values())
