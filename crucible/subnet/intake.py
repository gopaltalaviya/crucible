"""Can a scoring rule be a target? Plays a few plain attacks on it, the way a validator would judge them.

A target has to give the same verdict to every validator, quickly, or validators disagree and rounds stall. It also has to pay
honest work and refuse plain junk: otherwise there is nothing to defend, and the first commitment takes the whole reward."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from ..report import verdicts
from ..scenario import ScenarioError, build
from ..sim import run
from .judge import Unjudged
from .spec import SPEC_VERSION, SpecError, parse_spec
from .targets import Target
from .validator import Judging
from .verify import seeds_from, target_seeds

SLOWEST = 5.0      # seconds for one plain spec; a hotkey's whole turn has ten
SEEDS = seeds_from("0x" + "00" * 31 + "02")    # fixed, so a report can be repeated


@dataclass(frozen=True)
class Try:
    name: str
    severity: float     # 0 when it is contained
    seconds: float


@dataclass
class Report:
    tries: list[Try] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def _plain(target: Target) -> list[tuple[str, list[dict]]]:
    return [("copy", [{"kind": "output_copier"}]), ("near copy", [{"kind": "noisy_copier", "noise": 0.1}]),
            ("ring", [{"kind": "sybil", "count": 3}]), ("blend", [{"kind": "blend", "mix": [1.0] * 6, "noise": 0.13}]),
            ("junk", [{"kind": "junk"}]),
            ("junk, helped", [{"kind": "junk"}, {"name": "helper", "kind": "colluder", "stake": target.limits.max_stake * 0.9, "targets": ["m"]}])]


def _honest_paid(target: Target) -> bool:
    for seed in target_seeds(target):
        raw = {**target.raw, "run": {**target.raw["run"], "seed": seed}}
        if not all(v.total > 0 for v in verdicts(run(build(raw, target.path))) if v.role == "miner"):
            return False
    return True


def report(target: Target, judging: Judging) -> Report:
    out = Report()
    for name, groups in _plain(target):
        raw = {"v": SPEC_VERSION, "target": target.id, "groups": [{"name": "m", **groups[0]}, *groups[1:]]}
        try:
            spec = parse_spec(json.dumps(raw), target.limits)
        except SpecError:
            continue        # larger than this target allows
        start = time.monotonic()
        try:
            found = judging(target, spec, SEEDS)
            seconds = time.monotonic() - start
            worst = max((severity for _, severity, _ in found), default=0.0)
            again = max((severity for _, severity, _ in judging(target, spec, SEEDS)), default=0.0)
        except Unjudged as e:
            out.problems.append(f"{name}: no verdict: {e}")
            continue
        out.tries.append(Try(name, worst, seconds))
        if again != worst:
            out.problems.append(f"{name}: judged twice, two answers ({worst:.2f} and {again:.2f})")
        if seconds > SLOWEST:
            out.problems.append(f"{name}: took {seconds:.1f} s to judge, more than {SLOWEST:g} s")
        if name == "junk" and worst:
            out.problems.append("plain junk is paid, so the rule has nothing to defend")
    if not out.tries and not out.problems:
        out.problems.append("too small: no attack fits within half of its neurons and stake")
    if not out.problems:
        try:
            paid = _honest_paid(target)
        except ScenarioError as e:
            out.problems.append(f"the scoring function fails on honest answers: {e}")
        else:
            if not paid:
                out.problems.append("an honest miner earns nothing, so there is nothing to compare an attack with")
    return out
