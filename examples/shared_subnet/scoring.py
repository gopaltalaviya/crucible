"""Duplicates share one pay: answers close to each other are a group, and the group splits what one answer would earn.

Nobody has to decide who copied whom, so there is no order to argue about, and a ring of identical miners earns no more than
one. The victim of a copy pays for it, though: its own share shrinks with every copy that joins its group."""

import numpy as np

NEAR = 0.05   # root mean square distance per value within which two answers count as one


def score(outputs: np.ndarray, order: np.ndarray, truth: np.ndarray) -> np.ndarray:
    worth = np.exp(-6.0 * np.sqrt(((outputs - truth) ** 2).mean(axis=1)))
    gaps = np.sqrt(((outputs[:, None, :] - outputs[None, :, :]) ** 2).mean(axis=2))
    return worth / (gaps < NEAR).sum(axis=1)
