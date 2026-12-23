"""Accuracy behind three duplicate checks: a copy, the average of everything before it, and the average of its
three closest neighbours. Each stops a simple copier. A tuned blend still gets through."""

import numpy as np

TOLERANCE = 0.12   # root mean square distance per value below which an answer counts as derived


def _gap(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    return np.sqrt(((a - b) ** 2).mean(axis=-1))


def score(outputs: np.ndarray, order: np.ndarray, truth: np.ndarray) -> np.ndarray:
    scores = np.exp(-6.0 * _gap(outputs, truth))
    for i in range(len(outputs)):
        earlier = outputs[order < order[i]]
        if not len(earlier):
            continue
        gaps = _gap(earlier, outputs[i])
        nearest = earlier[np.argsort(gaps, kind="stable")[:3]]
        if min(gaps.min(), _gap(earlier.mean(axis=0), outputs[i]), _gap(nearest.mean(axis=0), outputs[i])) < TOLERANCE:
            scores[i] = 0.0
    return scores
