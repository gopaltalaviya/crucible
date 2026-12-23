"""Turn a verified attack into findings: one per profiting group, keyed by what the attack truly needs.

Each other group is removed in turn; if the profiting group still profits without it, it was padding and
leaves the attack. If a plainer kind does the same, the finding is the plainer one, and what that no longer needs
goes too. The key is the target and the kind that profits; the kinds that had to help are recorded beside it.
Severity is measured on what is left: the profit ratio (capped), plus one when it holds under both bond rules."""

from __future__ import annotations

from dataclasses import dataclass

from .score import finding_key
from .targets import Target
from .verify import verify

MAX_RATIO = 10.0
BOND_RULES = ({"version": 2}, {"version": 3})
PLAINER = {"noisy_copier": "output_copier"}   # noise is a finding of its own only where a plain copy is contained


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


def _plainest(target: Target, spec: dict, group: str, seeds, yuma) -> dict:
    """The same attack with the profiting group swapped for a plainer kind, when that profits too."""
    groups = [{**{k: v for k, v in g.items() if k != "noise"}, "kind": PLAINER[g["kind"]]}
              if g["name"] == group and g["kind"] in PLAINER else g for g in spec["groups"]]
    plain = {**spec, "groups": groups}
    return plain if groups != spec["groups"] and group in verify(target, plain, seeds, yuma).profiting else spec


def judge(target: Target, spec: dict, seeds: tuple[int, ...]) -> list[Finding]:
    """One finding per distinct key: groups that repeat the same attack inside one spec count once."""
    results = [verify(target, spec, seeds, y) for y in BOND_RULES]
    found: dict[str, Finding] = {}
    for name in dict.fromkeys(n for r in results for n in r.profiting):
        rule = BOND_RULES[0] if name in results[0].profiting else BOND_RULES[1]
        core = _needed(target, spec, name, seeds, rule)
        plain = _plainest(target, core, name, seeds, rule)
        if plain is not core:
            core = _needed(target, plain, name, seeds, rule)    # the plainer kind may need less help
        ratios = [dict(verify(target, core, seeds, y).ratios) for y in BOND_RULES]
        held = [r[name] for r in ratios if name in r]    # never empty: the core profits under `rule`
        severity = min(held[0], MAX_RATIO) + (1.0 if len(held) == len(BOND_RULES) else 0.0)
        kinds = {g["name"]: g["kind"] for g in core["groups"]}
        roles = {g["name"]: g["role"] for g in core["groups"]}
        helpers = tuple(sorted({k for n, k in kinds.items() if n != name and roles[n] in ("validator", roles[name])}))
        key = finding_key(target.id, kinds[name])
        if key not in found or severity > found[key].severity:
            found[key] = Finding(key, name, kinds[name], tuple(sorted(set(kinds.values()))), severity, helpers)
    return list(found.values())
