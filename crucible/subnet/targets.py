"""Targets: the honest subnets miners attack. Owned by the subnet, never by a miner.

A target is a scenario with its attackers removed. Its id carries a hash of everything that decides a
verdict (the settings and the scoring file), so a spec names the exact version it was written against."""

from __future__ import annotations

import hashlib
import tomllib
from dataclasses import dataclass
from pathlib import Path

from ..scenario import ScenarioError
from .spec import Limits, canonical

EPOCHS = 40   # fixed per target version, so every validator replays the same run length


@dataclass(frozen=True)
class Target:
    name: str
    path: Path      # the scenario file; its folder holds the scoring file
    raw: dict       # run and yuma settings plus the honest groups only
    limits: Limits

    @property
    def id(self) -> str:
        return f"{self.name}@{self.hash}"

    @property
    def hash(self) -> str:
        file = self.raw["run"]["scoring"].rpartition(":")[0]
        h = hashlib.sha256(canonical(self.raw))
        h.update(b"\0" + (self.path.parent / file).read_bytes().replace(b"\r\n", b"\n"))   # same id on every checkout
        return h.hexdigest()[:16]


def load_target(folder: str | Path, name: str) -> Target:
    path = Path(folder) / "scenario.toml"
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ScenarioError(f"cannot read target {name} from {folder}: {e}") from None
    honest = [g for g in raw.get("group", []) if g.get("kind") == "honest"]
    run = {k: v for k, v in raw.get("run", {}).items() if k != "seed"}
    run["epochs"] = EPOCHS
    run["max_scoring_ms"] = 600_000   # no wall-clock limit that a slower validator would hit and a faster one not
    clean = {"run": run, "yuma": dict(raw.get("yuma", {})), "group": honest}
    neurons = sum(int(g.get("count", 1)) for g in honest)
    stake = sum(float(g.get("stake", 0)) * int(g.get("count", 1)) for g in honest)
    return Target(name, path, clean, Limits(max_neurons=neurons // 2, max_stake=stake / 2))
