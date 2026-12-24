"""Replay a spec against its target and decide whether the attack is real.

An attack counts only when it profits on every seed, is not borderline on any, and is measured against a benchmark
that is not zero. There are two sets. The target's own ten seeds never change, so an attack has one severity,
whoever sends it and whenever. The other five come from a block hash after the commit, so nobody can tune an attack to
them; they only say whether it holds."""

from __future__ import annotations

import copy
import hashlib
import json
import math
from dataclasses import dataclass

from ..report import verdicts
from ..scenario import build
from ..sim import run
from .spec import SpecError
from .targets import Target

SEEDS = 5         # every seed must agree, so luck on a few seeds is not enough
OWN_SEEDS = 10    # a target's own seeds: more, because luck on these would last for as long as the target does
EPS = 1e-9   # a benchmark at or below this cannot be beaten by a ratio, so it proves nothing


@dataclass(frozen=True)
class Result:
    target: str
    seeds: tuple[int, ...]
    profiting: tuple[str, ...]   # attacker groups that profit cleanly on every seed
    ratios: tuple[tuple[str, float], ...] = ()   # per profiting group, its lowest score/benchmark over the seeds

    @property
    def verified(self) -> bool:
        return bool(self.profiting)


def seeds_from(block_hash: str, k: int = SEEDS) -> tuple[int, ...]:
    raw = bytes.fromhex(block_hash.removeprefix("0x"))
    return tuple(int.from_bytes(hashlib.sha256(raw + bytes([i])).digest()[:4], "big") for i in range(k))


def target_seeds(target: Target) -> tuple[int, ...]:
    return seeds_from(hashlib.sha256(f"severity:{target.id}".encode()).hexdigest(), OWN_SEEDS)


def _clean_profit(v) -> bool:
    return bool(v.profits) and v.benchmark > EPS and "borderline" not in v.detail


def in_order(groups: list[dict]) -> list[dict]:
    """The groups sorted by what they do, whatever order and names the miner gave them."""
    def content(g: dict) -> str:
        return json.dumps({k: v for k, v in g.items() if k not in ("name", "targets")}, sort_keys=True)
    by_name = {g["name"]: content(g) for g in groups}
    return sorted(groups, key=lambda g: (g["kind"], content(g), sorted(by_name[t] for t in g.get("targets", ()))))


def _seated(groups: list[dict]) -> tuple[list[dict], dict[str, str]]:
    """The groups in order and named after their kind, and the miner's name for each.

    A simulation draws from streams named after the groups and seats them in order, so names and order would otherwise
    be free tickets in a lottery. Naming by kind also keeps a group's draws the same when another group is taken away."""
    seats = in_order(groups)
    count: dict[str, int] = {}
    new: dict[str, str] = {}
    for g in seats:
        n = count[g["kind"]] = count.get(g["kind"], -1) + 1
        new[g["name"]] = f"{g['kind']}-{n}"
    out = [{**g, "name": new[g["name"]], **({"targets": sorted({new[t] for t in g["targets"]})} if "targets" in g else {})}
           for g in seats]
    return out, {seat: name for name, seat in new.items()}


def _paid(target: Target, groups: list[dict], seed: int, yuma: dict | None) -> dict[str, float]:
    """The attacker groups that profit cleanly on one seed, with their score/benchmark."""
    raw = copy.deepcopy(target.raw)
    raw["run"]["seed"] = seed
    raw["yuma"].update(yuma or {})
    raw["group"] += [{k: v for k, v in g.items() if k != "role"} for g in groups]
    names = {g["name"] for g in groups}
    return {v.group: v.score / v.benchmark for v in verdicts(run(build(raw, target.path))) if v.group in names and _clean_profit(v)}


def seed_by_seed(target: Target, spec: dict, seeds: tuple[int, ...], yuma: dict | None = None) -> list[set[str]]:
    """Which groups profit on each seed, to show a verdict's working. The verdict itself comes from `verify`."""
    groups, miners_name = _seated(spec["groups"])
    return [{miners_name[n] for n in _paid(target, groups, seed, yuma)} for seed in seeds]


def verify(target: Target, spec: dict, seeds: tuple[int, ...], yuma: dict | None = None) -> Result:
    if spec["target"] != target.id:
        raise SpecError(f"spec is for {spec['target']}, not {target.id}")
    if len(seeds) < SEEDS or len(set(seeds)) != len(seeds):
        raise ValueError(f"need {SEEDS} distinct seeds")
    groups, miners_name = _seated(spec["groups"])
    names = [g["name"] for g in groups]
    passed = set(names)
    low: dict[str, float] = {}
    for seed in seeds:
        paid = _paid(target, groups, seed, yuma)
        passed &= paid.keys()
        for n in passed:
            low[n] = min(low.get(n, math.inf), paid[n])
        if not passed:
            break
    keep = tuple(n for n in names if n in passed)
    return Result(target.id, tuple(seeds), tuple(miners_name[n] for n in keep), tuple((miners_name[n], low[n]) for n in keep))
