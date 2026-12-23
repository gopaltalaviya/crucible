"""Miners and validators, honest and adversarial.

A miner returns its output for the epoch; a validator returns a weight row.
Every behaviour is a small class, so a new attack is a few lines: subclass
Miner or Validator, then add it to MINER_KINDS or VALIDATOR_KINDS.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


@dataclass
class Context:
    """What an agent can see during an epoch."""

    truth: np.ndarray                    # the task's right answer (only scoring and honest work use it)
    outputs: np.ndarray                  # miner outputs submitted so far this epoch
    submitted: np.ndarray                # bool mask of miners that already submitted
    last_incentive: np.ndarray | None    # public metagraph from the previous epoch
    consensus_history: list[np.ndarray]  # revealed consensus of past epochs
    shared: dict = field(default_factory=dict)  # per-epoch scratch for coordinated groups
    groups: list[str] = field(default_factory=list)  # the group of every miner; an agent uses it only to know its own


class Miner:
    """Each agent draws from its own random stream, so changing one group never shifts another's draws."""

    phase = 0  # 0 = submits original work, 1 = submits after others (copiers)

    def __init__(self, uid: int, group: str, params: dict, rng: np.random.Generator):
        self.uid, self.group, self.params, self.rng = uid, group, params, rng

    def output(self, ctx: Context) -> np.ndarray:
        raise NotImplementedError


class HonestMiner(Miner):
    """Does the work: the answer plus noise that shrinks with quality."""

    def __init__(self, uid, group, params, rng, quality: float):
        super().__init__(uid, group, params, rng)
        self.quality = quality

    def output(self, ctx):
        return ctx.truth + self.rng.normal(0.0, 1.0 - self.quality, ctx.truth.shape)


class OutputCopier(Miner):
    """Copies the miner that earned most last epoch, after it submits.

    Assumes the copier can read that miner's exact output in time (for example by querying it
    like a validator would). Subnets that hide or salt outputs make this attack harder."""

    phase = 1

    def output(self, ctx):
        others = np.flatnonzero(ctx.submitted)
        if others.size == 0:
            return np.zeros_like(ctx.truth)
        if ctx.last_incentive is None:
            target = self.rng.choice(others)
        else:
            target = others[np.argmax(ctx.last_incentive[others])]
        return ctx.outputs[target].copy()


class NoisyCopier(OutputCopier):
    """Copies like OutputCopier, then changes every value a little so the copy is not an exact duplicate.

    `noise` is the standard deviation added per value. More noise hides the copy better and scores worse."""

    def output(self, ctx):
        copied = super().output(ctx)
        if not ctx.submitted.any():
            return copied
        return copied + self.rng.normal(0.0, float(self.params.get("noise", 0.02)), copied.shape)


class Blend(Miner):
    """Answers with a weighted mix of the other miners' answers, best paid first.

    `mix[0]` weighs the miner that earned most last epoch, `mix[1]` the next, and so on; `scale` stretches the
    result and `noise` hides it. Mixing cancels part of each miner's own error, so a good mix can beat every answer
    it is made from while it is a near copy of none."""

    phase = 1

    def output(self, ctx):
        others = np.array([u for u in np.flatnonzero(ctx.submitted)
                           if not ctx.groups or ctx.groups[u] != self.group], dtype=int)
        if others.size and ctx.last_incentive is not None:
            others = others[np.argsort(-ctx.last_incentive[others], kind="stable")]
        elif others.size:
            others = self.rng.permutation(others)
        mix = np.array(self.params.get("mix", [1.0, 1.0]), dtype=float)[:others.size]
        size = np.abs(mix).sum()
        if size == 0:
            return np.zeros_like(ctx.truth)
        out = float(self.params.get("scale", 1.0)) * (mix @ ctx.outputs[others[:mix.size]]) / size
        return out + self.rng.normal(0.0, float(self.params.get("noise", 0.0)), out.shape)


class SybilMiner(Miner):
    """One real worker behind many registrations: every member submits the same output.

    All members share one random stream (the group's), so the ring draws once per epoch."""

    def output(self, ctx):
        key = ("sybil", self.group)
        if key not in ctx.shared:
            q = float(self.params.get("quality", 0.6))
            ctx.shared[key] = ctx.truth + self.rng.normal(0.0, 1.0 - q, ctx.truth.shape)
        return ctx.shared[key].copy()


class JunkMiner(Miner):
    """Does no work; only paid if a validator props it up."""

    def output(self, ctx):
        return self.rng.normal(0.0, 1.0, ctx.truth.shape)


class Validator:
    def __init__(self, uid: int, group: str, params: dict, miner_groups: list[str], rng: np.random.Generator):
        self.uid, self.group, self.params, self.miner_groups, self.rng = uid, group, params, miner_groups, rng

    def weights(self, scores: np.ndarray, ctx: Context) -> np.ndarray:
        raise NotImplementedError


class HonestValidator(Validator):
    """Scores every miner with the subnet's function, with a little evaluation noise."""

    def weights(self, scores, ctx):
        noise = float(self.params.get("noise", 0.05))
        return np.clip(scores, 0.0, None) * np.exp(self.rng.normal(0.0, noise, scores.shape))


class WeightCopier(Validator):
    """Evaluates nothing: replays the consensus revealed `lag` epochs ago."""

    def weights(self, scores, ctx):
        lag = int(self.params.get("lag", 1))
        if len(ctx.consensus_history) >= lag:
            return ctx.consensus_history[-lag].copy()
        return np.ones_like(scores)  # nothing revealed yet: spread evenly


class LazyValidator(Validator):
    """Sets random weights."""

    def weights(self, scores, ctx):
        return self.rng.dirichlet(np.ones(scores.shape[0]))


class ColludingValidator(Validator):
    """Puts all weight on its partner miners."""

    def weights(self, scores, ctx):
        targets = set(self.params.get("targets", []))
        mask = np.array([g in targets for g in self.miner_groups], dtype=float)
        return mask if mask.any() else np.zeros_like(scores)


class SelfDealer(HonestValidator):
    """Scores every miner honestly, then multiplies the weight of its partner miners by `boost`.

    It draws the same evaluation noise as an honest validator in its place, so a run with the
    group switched to honest is an exact like-for-like comparison."""

    def weights(self, scores, ctx):
        weights = super().weights(scores, ctx)
        targets = set(self.params.get("targets", []))
        mask = np.array([g in targets for g in self.miner_groups], dtype=bool)
        weights[mask] *= float(self.params.get("boost", 10.0))
        return weights


class LateJoiner(HonestValidator):
    """Sets no weights for the first `join` epochs, then validates honestly.

    It saves the cost of validating early. If it soon earns what the validators that worked
    all along earn, the subnet does not reward being early."""

    DEFAULT_JOIN = 10

    def weights(self, scores, ctx):
        if len(ctx.consensus_history) < int(self.params.get("join", self.DEFAULT_JOIN)):
            return np.zeros_like(scores)
        return super().weights(scores, ctx)


MINER_KINDS = {"honest": HonestMiner, "output_copier": OutputCopier, "noisy_copier": NoisyCopier,
               "blend": Blend, "sybil": SybilMiner, "junk": JunkMiner}
VALIDATOR_KINDS = {"honest": HonestValidator, "weight_copier": WeightCopier,
                   "lazy": LazyValidator, "colluder": ColludingValidator, "self_dealer": SelfDealer,
                   "late_joiner": LateJoiner}
