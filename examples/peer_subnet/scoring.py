"""Pay for agreement: no ground truth, so each answer is scored by how close it is to the middle of all answers.

This is common when a validator cannot check an answer itself. The middle value of each number is hard for one miner to
move. But the answers of copies count towards the middle too, and agreeing with others is exactly what a copy does."""

import numpy as np


def score(outputs: np.ndarray, order: np.ndarray, truth: np.ndarray) -> np.ndarray:
    middle = np.median(outputs, axis=0)
    return np.exp(-6.0 * np.sqrt(((outputs - middle) ** 2).mean(axis=1)))
