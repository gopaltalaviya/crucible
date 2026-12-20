"""Two duplicate checks. The exact one looks safe and is not; the distance one holds."""

import numpy as np


def _accuracy(outputs: np.ndarray, truth: np.ndarray) -> np.ndarray:
    error = np.linalg.norm(outputs - truth, axis=1) / np.sqrt(truth.size)
    return np.exp(-3.0 * error)


def score_exact(outputs: np.ndarray, order: np.ndarray, truth: np.ndarray) -> np.ndarray:
    """A duplicate of an earlier submission scores zero, if it is an exact duplicate."""
    scores = _accuracy(outputs, truth)
    for i in range(len(outputs)):
        earlier = order < order[i]
        if earlier.any() and np.isclose(outputs[earlier], outputs[i], atol=1e-9).all(axis=1).any():
            scores[i] = 0.0
    return scores


def score_near(outputs: np.ndarray, order: np.ndarray, truth: np.ndarray, tolerance: float = 0.05) -> np.ndarray:
    """A submission within `tolerance` (root mean square per value) of an earlier one scores zero."""
    scores = _accuracy(outputs, truth)
    for i in range(len(outputs)):
        earlier = order < order[i]
        if earlier.any():
            gap = np.linalg.norm(outputs[earlier] - outputs[i], axis=1) / np.sqrt(truth.size)
            if (gap < tolerance).any():
                scores[i] = 0.0
    return scores
