"""Almost everything to the best answer: miners are compared in pairs, and the share of pairs won decides the pay.

This is a common rule for subnets that want one best entry. Its usual guard against copies is an edge for whoever
submitted first: a later answer must beat an earlier one by more than the edge. The size of that edge decides what it
stops. A small one stops exact copies only, because a near copy can still win by luck."""

import numpy as np

TEMPERATURE = 0.01   # small, so the miner with the best share of wins takes nearly everything


def _score(outputs: np.ndarray, order: np.ndarray, truth: np.ndarray, edge: float) -> np.ndarray:
    error = np.linalg.norm(outputs - truth, axis=1) / np.sqrt(truth.size)
    if len(error) < 2:
        return np.ones(len(error))
    wins = np.zeros(len(error))
    for i in range(len(error)):
        other = np.arange(len(error)) != i
        mine = np.where(order[i] < order[other], (1 - edge) * error[i], error[i])
        theirs = np.where(order[other] < order[i], (1 - edge) * error[other], error[other])
        wins[i] = (mine < theirs).mean()
    return np.exp((wins - wins.max()) / TEMPERATURE)


def score_no_edge(outputs: np.ndarray, order: np.ndarray, truth: np.ndarray) -> np.ndarray:
    return _score(outputs, order, truth, 0.0)


def score_small_edge(outputs: np.ndarray, order: np.ndarray, truth: np.ndarray) -> np.ndarray:
    """Half a percent, enough against an exact copy."""
    return _score(outputs, order, truth, 0.005)


def score_wide_edge(outputs: np.ndarray, order: np.ndarray, truth: np.ndarray) -> np.ndarray:
    """Twenty percent, wider than the luck in one round. A newcomer must now be clearly better to win."""
    return _score(outputs, order, truth, 0.20)
