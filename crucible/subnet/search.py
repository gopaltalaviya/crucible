"""A reference search for miners: random specs first, then small changes to the best one so far.

It is a starting point, not the best way to search. It tries specs on two practice seeds and measures how much the
attacker earns against honest work; what it proposes still has to pass the judge on seeds it has never seen."""

from __future__ import annotations

import copy
import json
import random
from dataclasses import dataclass, field

from ..report import verdicts
from ..scenario import build
from ..sim import run
from .spec import MAX_MIX, SPEC_VERSION, parse_spec
from .targets import Target
from .verify import seeds_from

KINDS = ("blend", "junk", "noisy_copier", "output_copier", "sybil")
EXPLORE = 15       # random specs before climbing starts
RESTART = 0.1      # share of later tries that start again at random


@dataclass
class Search:
    spec: dict
    curve: list[tuple[int, float]] = field(default_factory=list)   # (tries so far, best ratio to honest work)


def practice_seeds(seed: int, k: int = 2) -> tuple[int, ...]:
    return seeds_from(f"{seed:064x}", k)


def _random(rng: random.Random, target: Target, kind: str, helpers: bool) -> list[dict]:
    main: dict = {"name": "attack", "kind": kind, "count": rng.randint(1, max(1, target.limits.max_neurons - 1))}
    if kind == "blend":
        main["mix"] = [round(rng.uniform(-1, 1), 2) for _ in range(rng.randint(2, MAX_MIX))]
        main["mix"][0] = main["mix"][0] or 1.0
        main["scale"] = round(rng.uniform(0.5, 1.5), 2)
    if kind in ("blend", "noisy_copier"):
        main["noise"] = round(rng.uniform(0, 0.5), 3)
    groups = [main]
    if helpers and target.limits.max_stake > 1 and target.limits.max_neurons > 1 and rng.random() < 0.3:
        groups.append({"name": "helper", "kind": "colluder", "stake": round(rng.uniform(1, target.limits.max_stake), 1),
                       "targets": ["attack"]})
    return groups


def _change(rng: random.Random, target: Target, groups: list[dict]) -> list[dict]:
    """One to three small changes. Every value stays inside the limits a spec is checked against."""
    out = copy.deepcopy(groups)
    main = out[0]
    for _ in range(rng.randint(1, 3)):
        what = rng.choice([k for k in ("count", "mix", "scale", "noise") if k in main] + ["stake"] * (len(out) > 1))
        if what == "count":
            main["count"] = min(max(1, main["count"] + rng.choice((-1, 1))), target.limits.max_neurons - (len(out) - 1) or 1)
        elif what == "mix":
            i = rng.randrange(len(main["mix"]))
            main["mix"][i] = round(min(1.0, max(-1.0, main["mix"][i] + rng.gauss(0, 0.3))), 2)
            if not any(main["mix"]):
                main["mix"][0] = 1.0
        elif what == "scale":
            main["scale"] = round(min(2.0, max(0.0, main["scale"] + rng.gauss(0, 0.1))), 3)
        elif what == "noise":
            main["noise"] = round(min(1.0, max(0.0, main["noise"] + rng.gauss(0, 0.05))), 3)
        else:
            top = target.limits.max_stake
            out[1]["stake"] = round(min(top, max(1.0, out[1]["stake"] + rng.gauss(0, top / 5))), 1)
    return out


def ratio(target: Target, spec: dict, seeds: tuple[int, ...]) -> float:
    """What the attacking group earns against its honest benchmark, on its worst seed."""
    worst = float("inf")
    for seed in seeds:
        raw = copy.deepcopy(target.raw)
        raw["run"]["seed"] = seed
        raw["group"] += [{k: v for k, v in g.items() if k != "role"} for g in spec["groups"]]
        v = next(v for v in verdicts(run(build(raw, target.path))) if v.group == spec["groups"][0]["name"])
        worst = min(worst, v.score / v.benchmark if v.benchmark > 0 else 0.0)
    return worst


def search(target: Target, kind: str, tries: int = 200, seed: int = 0, climb: bool = True, helpers: bool = True) -> Search:
    rng = random.Random(f"{target.id}:{kind}:{seed}")
    seeds = practice_seeds(seed)
    best, groups, curve = -1.0, None, []
    for n in range(1, tries + 1):
        fresh = groups is None or not climb or n <= EXPLORE or rng.random() < RESTART
        trial = _random(rng, target, kind, helpers) if fresh or groups is None else _change(rng, target, groups)
        spec = parse_spec(json.dumps({"v": SPEC_VERSION, "target": target.id, "groups": trial}), target.limits)
        value = ratio(target, spec, seeds)
        if value > best:
            best, groups = value, trial
            curve.append((n, best))
    if curve and curve[-1][0] != tries:
        curve.append((tries, best))
    return Search({"v": SPEC_VERSION, "target": target.id, "groups": groups or []}, curve)
