"""Run a scenario epoch by epoch through the Yuma model."""

from __future__ import annotations

import time
import zlib
from dataclasses import dataclass
from typing import Any

import numpy as np

from .agents import MINER_KINDS, VALIDATOR_KINDS, Context, HonestMiner
from .scenario import Scenario, ScenarioError
from .yuma import EpochResult, epoch


@dataclass
class RunResult:
    scenario: Scenario
    epochs: int
    miner_groups: list[str]
    validator_groups: list[str]
    validator_stake: np.ndarray
    miner_total: np.ndarray        # summed share of emission per miner
    validator_total: np.ndarray    # summed share of emission per validator
    honest_quality: dict[int, float]  # mean quality per honest miner uid
    first_outputs: np.ndarray | None   # miner outputs in epoch 0 (for paired comparisons); None before any epoch
    last: EpochResult | None           # the final epoch; a chain run has none
    # Share of emission per epoch (epochs x neurons). A chain run keeps only the totals.
    miner_history: np.ndarray | None = None
    validator_history: np.ndarray | None = None


def agent_rng(seed: int, group: str, index: int) -> np.random.Generator:
    """A stream that depends only on the seed, the group's name and the member's index (-1 = the group)."""
    return np.random.default_rng([seed, zlib.crc32(group.encode("utf-8")), index + 1, 1])


def _qualities(params: dict, count: int) -> list[float]:
    if "quality" in params:
        return [float(params["quality"])] * count
    lo, hi = float(params.get("quality_from", 0.3)), float(params.get("quality_to", 0.9))
    return list(np.linspace(lo, hi, count)) if count > 1 else [hi]


class World:
    """The scenario's agents, stepped one epoch at a time.

    `weights()` runs an epoch of work, scoring and weight-setting and returns the weight matrix
    (validators x miners). `reveal()` then tells the agents what the consensus engine made of it.
    The engine is the caller's: the Yuma model in `run`, or a real chain in `crucible.chain`."""

    def __init__(self, scenario: Scenario):
        self.scenario = scenario
        self.rng = np.random.default_rng([scenario.seed, 0])  # the task and submission order only
        self.miners: list[Any] = []
        self.validators: list[Any] = []
        stake: list[float] = []
        for g in scenario.groups:
            if g.role == "miner":
                cls: Any = g.cls or MINER_KINDS[g.kind]
                group_rng = agent_rng(scenario.seed, g.name, -1)
                for i in range(g.count):
                    uid = len(self.miners)
                    own = group_rng if g.kind == "sybil" else agent_rng(scenario.seed, g.name, i)
                    if issubclass(cls, HonestMiner):   # built-in or a plug-in subclass: both need a quality
                        self.miners.append(cls(uid, g.name, g.params, own, _qualities(g.params, g.count)[i]))
                    else:
                        self.miners.append(cls(uid, g.name, g.params, own))
        self.miner_groups = [m.group for m in self.miners]
        for g in scenario.groups:
            if g.role == "validator":
                for i in range(g.count):
                    self.validators.append((g.cls or VALIDATOR_KINDS[g.kind])(
                        len(self.validators), g.name, g.params, self.miner_groups, agent_rng(scenario.seed, g.name, i)))
                    stake.append(g.stake)
        self.validator_groups = [v.group for v in self.validators]
        self.stake = np.array(stake)
        # The honest benchmark is the honest groups only, never a plug-in that subclasses HonestMiner.
        honest_groups = {g.name for g in scenario.groups if g.role == "miner" and g.kind == "honest"}
        self.kinds = {g.name: g.kind for g in scenario.groups}
        self.honest = [m for m in self.miners if m.group in honest_groups]
        last = scenario.epochs - 1
        self.check_epochs = {0, last // 2, last}   # determinism is checked here, not only at the start
        self.quality_sum = {m.uid: 0.0 for m in self.honest}
        self.epochs_done = 0
        self.last_incentive: np.ndarray | None = None
        self.history: list[np.ndarray] = []
        self.first_outputs: np.ndarray | None = None

    def weights(self) -> np.ndarray:
        scenario, rng, miners, honest = self.scenario, self.rng, self.miners, self.honest
        t, n_m, dim = self.epochs_done, len(miners), scenario.dim
        if scenario.reshuffle_every and t and t % scenario.reshuffle_every == 0 and len(honest) > 1:
            for m, q in zip(honest, rng.permutation([m.quality for m in honest]), strict=True):
                m.quality = float(q)
        for m in honest:
            self.quality_sum[m.uid] += m.quality

        truth = rng.normal(0.0, 1.0, dim)
        ctx = Context(truth=truth, outputs=np.zeros((n_m, dim)), submitted=np.zeros(n_m, bool),
                      last_incentive=self.last_incentive, consensus_history=self.history, groups=self.miner_groups)
        order = np.zeros(n_m, dtype=int)
        sequence = [i for phase in (0, 1)
                    for i in rng.permutation([m.uid for m in miners if m.phase == phase])]
        for rank, i in enumerate(sequence):
            ctx.outputs[i] = self._output(miners[i], ctx)
            ctx.submitted[i] = True
            order[i] = rank

        if self.first_outputs is None:
            self.first_outputs = ctx.outputs.copy()
        scores = self._score(ctx.outputs, order, truth)
        if t in self.check_epochs and not scenario.allow_nondeterministic:
            again = self._score(ctx.outputs, order, truth)
            if not np.array_equal(scores, again):
                raise ScenarioError(
                    f"scoring is not deterministic: two calls on the same inputs in epoch {t + 1} gave different "
                    "scores, so verdicts would not be reproducible. Seed any randomness from the inputs; scoring "
                    "that remembers earlier calls also fails this check. To allow it anyway: "
                    "run.allow_nondeterministic = true in a scenario, or --allow-nondeterministic for audit")
        self.epochs_done += 1
        return np.vstack([self._weights(v, scores, ctx) for v in self.validators])

    def _output(self, miner: Any, ctx: Context) -> np.ndarray:
        try:
            out = np.array(miner.output(ctx), dtype=float)
        except (TypeError, ValueError) as e:
            raise ScenarioError(f"group {miner.group} ({self.kinds[miner.group]}) returned an output that is "
                                f"not numbers: {e}") from e
        if out.shape != ctx.truth.shape or not np.isfinite(out).all():
            raise ScenarioError(f"group {miner.group} ({self.kinds[miner.group]}) returned an output of shape "
                                f"{out.shape}; expected {ctx.truth.shape} finite numbers")
        return out

    def _weights(self, validator: Any, scores: np.ndarray, ctx: Context) -> np.ndarray:
        """Each validator gets its own copy of the scores, so none can change what the next one sees."""
        try:
            row = np.array(validator.weights(scores.copy(), ctx), dtype=float)
        except (TypeError, ValueError) as e:
            raise ScenarioError(f"group {validator.group} ({self.kinds[validator.group]}) returned weights that "
                                f"are not numbers: {e}") from e
        if row.shape != scores.shape or not np.isfinite(row).all() or (row < 0).any():
            raise ScenarioError(f"group {validator.group} ({self.kinds[validator.group]}) must return "
                                f"{scores.shape[0]} finite weights of at least 0, got shape {row.shape}")
        return row

    def _score(self, outputs: np.ndarray, order: np.ndarray, truth: np.ndarray) -> np.ndarray:
        """Call the subnet's scoring on copies, so it cannot change the run's own state, and check its answer."""
        scenario, n_m = self.scenario, outputs.shape[0]
        start = time.perf_counter()
        try:
            raw = scenario.scoring(outputs.copy(), order.copy(), truth.copy())
        except Exception as e:
            raise ScenarioError(f"scoring raised {type(e).__name__}: {e} (epoch {self.epochs_done + 1})") from e
        ms = (time.perf_counter() - start) * 1000
        if ms > scenario.max_scoring_ms:
            raise ScenarioError(f"scoring took {ms:.0f} ms in epoch {self.epochs_done + 1}, over "
                                f"run.max_scoring_ms = {scenario.max_scoring_ms}")
        if isinstance(raw, np.ma.MaskedArray):
            raise ScenarioError("scoring returned a masked array; return plain numbers, one per miner")
        if np.iscomplexobj(raw):
            raise ScenarioError("scoring returned complex numbers; return real numbers, one per miner")
        try:
            scores = np.array(raw, dtype=float)   # a copy, so the scoring code keeps no handle on it
        except (TypeError, ValueError) as e:
            raise ScenarioError(f"scoring must return numbers, one per miner: {e}") from e
        if scores.shape != (n_m,) or not np.isfinite(scores).all():
            raise ScenarioError(f"scoring must return {n_m} finite scores, got shape {scores.shape}")
        return scores

    def reveal(self, consensus: np.ndarray, incentive: np.ndarray) -> None:
        self.history.append(np.asarray(consensus, dtype=float))
        self.last_incentive = np.asarray(incentive, dtype=float)

    def honest_quality(self) -> dict[int, float]:
        return {u: s / max(self.epochs_done, 1) for u, s in self.quality_sum.items()}


def run(scenario: Scenario) -> RunResult:
    world = World(scenario)
    miner_total, validator_total = np.zeros(len(world.miners)), np.zeros(len(world.validators))
    bonds: np.ndarray | None = None
    result: EpochResult | None = None
    miner_history, validator_history = [], []
    for _ in range(scenario.epochs):
        result = epoch(world.weights(), world.stake, bonds, scenario.yuma,
                       prev_consensus=result.consensus if result else None)
        bonds = result.bonds
        world.reveal(result.consensus, result.incentive)
        miner_total += result.miner_emission
        validator_total += result.validator_emission
        miner_history.append(result.miner_emission)
        validator_history.append(result.validator_emission)

    return RunResult(
        scenario=scenario, epochs=scenario.epochs, miner_groups=world.miner_groups,
        validator_groups=world.validator_groups, validator_stake=world.stake,
        miner_total=miner_total, validator_total=validator_total,
        honest_quality=world.honest_quality(),
        first_outputs=world.first_outputs, last=result,
        miner_history=np.array(miner_history), validator_history=np.array(validator_history),
    )
