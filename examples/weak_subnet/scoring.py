"""A subnet that scores accuracy only. Looks fair; pays copies in full."""

import numpy as np


def score(outputs: np.ndarray, order: np.ndarray, truth: np.ndarray) -> np.ndarray:
    error = np.linalg.norm(outputs - truth, axis=1) / np.sqrt(truth.size)
    return np.exp(-3.0 * error)
