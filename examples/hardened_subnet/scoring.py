"""The same accuracy score, but a duplicate of an earlier submission scores zero."""

import numpy as np


def score(outputs: np.ndarray, order: np.ndarray, truth: np.ndarray) -> np.ndarray:
    error = np.linalg.norm(outputs - truth, axis=1) / np.sqrt(truth.size)
    scores = np.exp(-3.0 * error)
    for i in range(len(outputs)):
        earlier = order < order[i]
        if earlier.any() and np.isclose(outputs[earlier], outputs[i], atol=1e-9).all(axis=1).any():
            scores[i] = 0.0
    return scores
