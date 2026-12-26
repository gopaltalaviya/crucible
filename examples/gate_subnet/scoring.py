"""Pass or fail: every answer that is good enough earns the same, and an exact repeat of an earlier answer fails.

A gate is easy to explain and leaves no room for tiny differences. It also throws away how good an answer is, so an
answer made a little worse on purpose, to look new, costs its sender nothing."""

import numpy as np

GOOD_ENOUGH = 0.75   # root mean square error per value that still passes


def score(outputs: np.ndarray, order: np.ndarray, truth: np.ndarray) -> np.ndarray:
    passed = (np.sqrt(((outputs - truth) ** 2).mean(axis=1)) < GOOD_ENOUGH).astype(float)
    for i in range(len(outputs)):
        if (outputs[order < order[i]] == outputs[i]).all(axis=1).any():
            passed[i] = 0.0
    return passed
