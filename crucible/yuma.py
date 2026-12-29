"""A small reference model of Yuma Consensus, for testing incentive designs offline.

This follows the steps of subtensor's epoch (stake permits, row-normalised
weights, a stake-weighted median per miner at kappa, clipping, ranks and
incentive, bonds, dividends from bonds), as documented in the README. Both of
the chain's bond rules are here: classic Yuma (version 2: a column-normalised
moving average of stake-scaled weights) and Yuma 3 (version 3: each validator's
own moving average of its weights, with stake applied when dividends are paid),
and Yuma 3's liquid alpha, where every bond moves at its own rate.

It is a model, not the chain: the stake threshold and fixed-point rounding are
not modelled, and constants such as the default kappa are parameters because
their on-chain defaults can change per subnet.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

_EPS = 1e-12


@dataclass(frozen=True)
class YumaParams:
    kappa: float = 32767 / 65535  # share of stake that must back a weight (chain default, u16)
    alpha: float = 0.1           # bond EMA step (1 - bonds_moving_average)
    bonds_penalty: float = 1.0   # 1 = bonds from clipped weights, 0 = from raw weights
    max_validators: int = 128    # top-k stake holders that get a validator permit
    validator_share: float = 0.5  # share of emission paid as dividends
    version: int = 2             # 2 = classic Yuma, 3 = Yuma 3
    liquid_alpha: bool = False   # Yuma 3 only: a bond EMA step per validator and miner, between the two below
    alpha_low: float = 0.7
    alpha_high: float = 0.9
    alpha_steepness: float = 1000.0  # as stored on chain; the sigmoid uses a hundredth of it

    def __post_init__(self) -> None:
        for name in ("kappa", "alpha", "bonds_penalty", "validator_share", "alpha_low", "alpha_high"):
            value = getattr(self, name)
            if not 0.0 <= value <= 1.0:
                raise ValueError(f"{name} must be in [0, 1], got {value}")
        if not isinstance(self.max_validators, int) or isinstance(self.max_validators, bool):
            raise ValueError(f"max_validators must be an integer, got {self.max_validators!r}")
        if self.max_validators < 1:
            raise ValueError("max_validators must be at least 1")
        if self.version not in (2, 3):
            raise ValueError(f"version must be 2 (classic Yuma) or 3 (Yuma 3), got {self.version}")
        if self.liquid_alpha and self.version != 3:
            raise ValueError("liquid_alpha needs version = 3; the chain ignores it under classic Yuma")
        if self.alpha_low > self.alpha_high:
            raise ValueError("alpha_low must not be above alpha_high")
        if not math.isfinite(self.alpha_steepness):
            raise ValueError("alpha_steepness must be a number")


@dataclass(frozen=True)
class EpochResult:
    stake: np.ndarray             # permitted, normalised stake per validator
    weights: np.ndarray           # row-normalised weights (validators x miners)
    consensus: np.ndarray         # per miner
    clipped: np.ndarray
    incentive: np.ndarray         # per miner, sums to 1 (or 0 if nothing is backed)
    validator_trust: np.ndarray   # per validator
    bonds: np.ndarray             # validators x miners; column-normalised under classic Yuma, raw under Yuma 3
    dividends: np.ndarray         # per validator, sums to 1 (or 0)
    miner_emission: np.ndarray    # share of this epoch's emission
    validator_emission: np.ndarray


def _normalise(v: np.ndarray) -> np.ndarray:
    total = v.sum()
    return v / total if total > _EPS else np.zeros_like(v)


def _col_normalise(m: np.ndarray) -> np.ndarray:
    col = m.sum(axis=0, keepdims=True)
    return np.divide(m, col, out=np.zeros_like(m), where=col > _EPS)


def permitted_stake(stake: np.ndarray, max_validators: int) -> np.ndarray:
    """Keep the top-k non-zero stakes, then normalise. Ties keep the higher uid, as on chain."""
    stake = np.asarray(stake, dtype=float)
    keep = np.zeros_like(stake, dtype=bool)
    order = np.lexsort((-np.arange(stake.size), -stake))[:max_validators]
    keep[order] = stake[order] > 0
    return _normalise(np.where(keep, stake, 0.0))


def consensus(weights: np.ndarray, stake: np.ndarray, kappa: float) -> np.ndarray:
    """Per column, the largest weight w such that stake with W_ij >= w is at least kappa."""
    weights = np.asarray(weights, dtype=float)
    stake = np.asarray(stake, dtype=float)
    if stake.sum() <= _EPS:
        return np.zeros(weights.shape[1])
    order = np.argsort(-weights, axis=0, kind="stable")
    sorted_w = np.take_along_axis(weights, order, axis=0)
    backing = np.cumsum(stake[order], axis=0)
    reached = backing >= kappa - _EPS
    first = np.argmax(reached, axis=0)
    values = sorted_w[first, np.arange(weights.shape[1])]
    return np.where(reached.any(axis=0), values, 0.0)


def _liquid_rates(for_bonds: np.ndarray, bonds: np.ndarray, reference: np.ndarray, p: YumaParams) -> np.ndarray:
    """The chain's alpha_sigmoid: a bond that is being raised moves faster the further the weight is
    above consensus; one that is being lowered moves faster the further it has to fall."""
    buy = np.clip(for_bonds - reference, 0.0, 1.0)
    sell = np.clip(bonds - for_bonds, 0.0, 1.0)
    diff = np.where(for_bonds >= bonds, buy, sell)
    exponent = np.clip(-p.alpha_steepness / 100.0 * (diff - 0.5), -700.0, 700.0)
    return np.clip(p.alpha_low + (p.alpha_high - p.alpha_low) / (1.0 + np.exp(exponent)), p.alpha_low, p.alpha_high)


def _yuma3_bonds(for_bonds: np.ndarray, prev: np.ndarray | None, c: np.ndarray,
                 prev_consensus: np.ndarray | None, p: YumaParams) -> np.ndarray:
    bonds = np.zeros_like(for_bonds) if prev is None else np.asarray(prev, dtype=float)
    if p.liquid_alpha:
        # The chain's "auto" mode: at full bonds penalty the weights are already clipped to this
        # epoch's consensus, so the previous epoch's is used when one is stored.
        reference = prev_consensus if p.bonds_penalty >= 1.0 and prev_consensus is not None else c
        if np.any(reference != 0):
            rates = _liquid_rates(for_bonds, bonds, reference, p)
            moved = np.minimum((1.0 - rates) * bonds + rates * for_bonds, 1.0)
            # As on chain (the sparse moving average): only bonds that have a weight this epoch are written.
            return np.where(for_bonds > 0, moved, 0.0)
    return p.alpha * for_bonds + (1.0 - p.alpha) * bonds


def epoch(weights: np.ndarray, stake: np.ndarray, prev_bonds: np.ndarray | None,
          params: YumaParams, prev_consensus: np.ndarray | None = None) -> EpochResult:
    weights = np.asarray(weights, dtype=float)
    stake = np.asarray(stake, dtype=float)
    if weights.ndim != 2 or stake.shape != (weights.shape[0],):
        raise ValueError(f"weights {weights.shape} and stake {stake.shape} do not match")
    if (weights < 0).any() or (stake < 0).any() or not np.isfinite(weights).all():
        raise ValueError("weights and stake must be finite and non-negative")
    if prev_bonds is not None and np.shape(prev_bonds) != weights.shape:
        raise ValueError("prev_bonds must have the same shape as weights")

    s = permitted_stake(stake, params.max_validators)
    row = weights.sum(axis=1, keepdims=True)
    w = np.divide(weights, row, out=np.zeros_like(weights), where=row > _EPS)
    w[s == 0] = 0.0  # validators without a permit have no say

    c = consensus(w, s, params.kappa)
    clipped = np.minimum(w, c)
    incentive = _normalise(s @ clipped)
    trust = clipped.sum(axis=1)

    if prev_consensus is not None and np.shape(prev_consensus) != c.shape:
        raise ValueError("prev_consensus must have one value per miner")

    for_bonds = (1 - params.bonds_penalty) * w + params.bonds_penalty * clipped
    if params.version == 3:
        bonds = _yuma3_bonds(for_bonds, prev_bonds, c, prev_consensus, params)
        dividends = _normalise(s * (_col_normalise(bonds) @ incentive))
    else:
        delta = _col_normalise(s[:, None] * for_bonds)
        if prev_bonds is None:
            bonds = delta
        else:
            # The chain normalises stored bonds, the new delta and the EMA result by column.
            bonds = _col_normalise(params.alpha * delta + (1 - params.alpha) * _col_normalise(prev_bonds))
        dividends = _normalise(bonds @ incentive)
    miner_emission = (1 - params.validator_share) * incentive
    validator_emission = params.validator_share * dividends
    if float(incentive.sum()) + float(dividends.sum()) <= _EPS:
        # Nobody earned anything (no weights): the chain pays the whole emission to validators by stake
        # (subtensor run_epoch.rs, "If emission is zero, replace emission with normalized stake").
        miner_emission, validator_emission = np.zeros_like(incentive), s.copy()
    return EpochResult(
        stake=s, weights=w, consensus=c, clipped=clipped, incentive=incentive,
        validator_trust=trust, bonds=bonds, dividends=dividends,
        miner_emission=miner_emission, validator_emission=validator_emission,
    )
