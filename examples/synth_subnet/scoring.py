"""Adapter for Synth, a public Bittensor subnet where miners forecast a distribution of price paths.

Ported from its published validator code (MIT, see LICENSE in this folder), at this commit:
https://github.com/synthdataco/synth-subnet/blob/769abfd8e9041480647e48cfe09e27d53cbc2782/synth/validator/crps_calculation.py
https://github.com/synthdataco/synth-subnet/blob/769abfd8e9041480647e48cfe09e27d53cbc2782/synth/validator/reward.py
It is the "Crypto 24h" competition for one asset. `crps_total` and `rewards` give the same numbers as the
original; tests/test_adapters.py checks them against its recorded output. An epoch here averages a few rounds
where the subnet averages ten days of them. The other competitions, missing prices and any other defence of
the live subnet are not part of it.
"""

import numpy as np

STEPS = 288                      # 24 hours in five-minute steps
INTERVALS = {1: False, 6: False, 36: False, 288: True}   # steps per interval: is the price itself scored?
BETA, OUTLIER_MULTIPLE = -0.15, 10.0

# The adapter's own choices, not Synth's. Crucible's miners submit one path; a Synth miner submits many.
ROUNDS = 8                       # forecasts averaged per epoch; with one, lucky guesses beat good ones
DIM = ROUNDS * STEPS             # run.dim for this adapter
STEP = 0.001                     # one unit is a 0.1% move in five minutes
RUNS = 32                        # simulated paths per miner; every miner gets the same random spread
SKILL = 0.1                      # share of the real moves a perfect miner can foresee: prices are mostly noise
_SPREAD = np.random.default_rng(0).normal(0.0, 1.0, (ROUNDS, RUNS, STEPS))


def _crps(real: np.ndarray, simulated: np.ndarray) -> np.ndarray:
    """Continuous ranked probability score per column: mean |X - y| minus half the mean |X - X'|."""
    m = len(simulated)
    rank = 2 * np.arange(m) - m + 1
    return np.abs(simulated - real).mean(axis=0) - rank @ np.sort(simulated, axis=0) / m**2


def crps_total(simulations: np.ndarray, real: np.ndarray) -> float:
    """`simulations` is runs x prices, `real` the real prices. Lower is better."""
    total = 0.0
    for steps, absolute in INTERVALS.items():
        sim, path = simulations[:, ::steps], real[::steps]
        if absolute:
            total += (_crps(path[1:], sim[:, 1:]) / real[-1] * 10_000).sum()
        else:
            total += _crps(np.diff(path) / path[:-1] * 10_000, np.diff(sim, axis=1) / sim[:, :-1] * 10_000).sum()
    return float(total)


def rewards(crps: np.ndarray) -> np.ndarray:
    """`crps` is rounds x miners. Each round is capped at ten times its median and measured from its best
    miner; a softmax over each miner's average then shares out the reward."""
    median = np.median(crps, axis=1, keepdims=True)
    capped = np.where(median > 0, np.minimum(crps, OUTLIER_MULTIPLE * median), crps)
    scaled = BETA * (capped - capped.min(axis=1, keepdims=True)).mean(axis=0)
    shares = np.exp(scaled - scaled.max())
    return shares / shares.sum()


def score(outputs: np.ndarray, order: np.ndarray, truth: np.ndarray) -> np.ndarray:
    if truth.size != DIM:
        raise ValueError(f"this adapter needs dim = {DIM} ({ROUNDS} rounds of {STEPS} five-minute steps), got {truth.size}")
    crps = np.empty((ROUNDS, len(outputs)))
    for r, spread in enumerate(_SPREAD):
        here = slice(r * STEPS, (r + 1) * STEPS)
        real = 100.0 * np.cumprod(np.r_[1.0, 1.0 + STEP * truth[here]])
        for i, output in enumerate(outputs):
            # A miner's paths all lean the way its output points; the rest of each path is the shared spread.
            moves = 1.0 + STEP * (SKILL * output[here] + np.sqrt(1.0 - SKILL**2) * spread)
            crps[r, i] = crps_total(100.0 * np.cumprod(np.c_[np.ones(RUNS), moves], axis=1), real)
    return rewards(crps)
