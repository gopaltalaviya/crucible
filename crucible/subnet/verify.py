"""Replay a spec against its target and decide whether the attack is real.

An attack counts only when it profits on every one of five seeds, is not borderline on any, and is measured against
a benchmark that is not zero. Seeds come from a block hash after the commit, so a miner cannot pick them."""

from __future__ import annotations

import copy
import hashlib
import math
from dataclasses import dataclass

from ..report import verdicts
from ..scenario import build
from ..sim import run
from .spec import SpecError
from .targets import Target

SEEDS = 5   # every seed must agree, so luck on a few seeds is not enough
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


def _clean_profit(v) -> bool:
    return bool(v.profits) and v.benchmark > EPS and "borderline" not in v.detail


def verify(target: Target, spec: dict, seeds: tuple[int, ...], yuma: dict | None = None) -> Result:
    if spec["target"] != target.id:
        raise SpecError(f"spec is for {spec['target']}, not {target.id}")
    if len(seeds) < SEEDS or len(set(seeds)) != len(seeds):
        raise ValueError(f"need {SEEDS} distinct seeds")
    names = [g["name"] for g in spec["groups"]]
    passed = set(names)
    low: dict[str, float] = {}
    for seed in seeds:
        raw = copy.deepcopy(target.raw)
        raw["run"]["seed"] = seed
        raw["yuma"].update(yuma or {})
        raw["group"] += [{k: v for k, v in g.items() if k != "role"} for g in spec["groups"]]
        vs = {v.group: v for v in verdicts(run(build(raw, target.path)))}
        passed &= {n for n in names if n in vs and _clean_profit(vs[n])}
        for n in passed:
            low[n] = min(low.get(n, math.inf), vs[n].score / vs[n].benchmark)
        if not passed:
            break
    keep = tuple(n for n in names if n in passed)
    return Result(target.id, tuple(seeds), keep, tuple((n, low[n]) for n in keep))
