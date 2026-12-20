"""Adapter for Precog, a public Bittensor subnet where miners forecast the next hour of three prices.

Ported from its published validator code (MIT, see LICENSE in this folder), at this commit:
https://github.com/coinmetrics/precog/blob/75eb6469f07eda88231bedc2e1c239abe4ed7327/precog/validators/reward.py
`rewards` gives the same numbers as `calc_rewards` there; tests/test_adapters.py checks it against recorded
output of the original. It covers one round of scoring. The moving average over rounds, how miners are
queried and any other defence of the live subnet are not part of it.
"""

import numpy as np

ASSETS, STEPS = 3, 12              # TAO, BTC and ETH; one price every five minutes for an hour
DIM = ASSETS * STEPS               # run.dim for this adapter
DECAY, TASK_WEIGHT = 0.8, 0.166    # each place earns 0.8 of the one above; six equal tasks


def _place_weights(values: np.ndarray) -> np.ndarray:
    """The lowest value gets 1, the next 0.8, then 0.64 and so on; ties share the mean of their places."""
    base = DECAY ** np.arange(values.size)
    first = np.array([(values < v).sum() for v in values])
    ties = np.array([(values == v).sum() for v in values])
    return np.array([base[f:f + t].mean() for f, t in zip(first, ties, strict=True)])


def rewards(paths: np.ndarray, truth: np.ndarray) -> np.ndarray:
    """`paths` is miners x assets x steps. A miner answers with the last price and the low-high range of its path."""
    total = np.zeros(len(paths))
    for a in range(paths.shape[1]):
        path, real = paths[:, a], truth[a]
        point_error = np.abs(path[:, -1] - real[-1]) / real[-1]
        low, high = path.min(axis=1), path.max(axis=1)
        inside = ((real >= low[:, None]) & (real <= high[:, None])).mean(axis=1)
        overlap = np.minimum(high, real.max()) - np.maximum(low, real.min())
        width = np.divide(overlap, high - low, out=np.zeros_like(low), where=high > low)
        total += TASK_WEIGHT * (_place_weights(point_error) + _place_weights(-(inside * width)))
    return total


def score(outputs: np.ndarray, order: np.ndarray, truth: np.ndarray) -> np.ndarray:
    """Crucible's numbers become prices around 100, where 1 unit is a 1% move."""
    if truth.size != DIM:
        raise ValueError(f"this adapter needs dim = {DIM} (3 assets x 12 steps), got {truth.size}")
    return rewards(100.0 + outputs.reshape(-1, ASSETS, STEPS), 100.0 + truth.reshape(ASSETS, STEPS))
