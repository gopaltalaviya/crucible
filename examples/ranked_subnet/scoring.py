"""Pay by place: three questions per round, and on each the closest answer earns most, the next a little less, and so on.

There is no duplicate check, and the last place still earns something. Junk alone stays under the line for a finding, but
one colluding validator can lift it over."""

import numpy as np

QUESTIONS, VALUES = 3, 12
DIM = QUESTIONS * VALUES
DECAY = 0.83   # what each place earns, as a share of the place above it


def _by_place(errors: np.ndarray) -> np.ndarray:
    """Equal errors share their places evenly."""
    pay = np.empty(len(errors))
    pay[np.argsort(errors, kind="stable")] = DECAY ** np.arange(len(errors))
    return np.array([pay[errors == e].mean() for e in errors])


def score(outputs: np.ndarray, order: np.ndarray, truth: np.ndarray) -> np.ndarray:
    if truth.size != DIM:
        raise ValueError(f"this scoring needs dim = {DIM} ({QUESTIONS} questions x {VALUES} values), got {truth.size}")
    errors = np.abs(outputs - truth).reshape(-1, QUESTIONS, VALUES).mean(axis=2)
    return np.mean([_by_place(errors[:, q]) for q in range(QUESTIONS)], axis=0)
