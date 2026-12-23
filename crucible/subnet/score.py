"""Scoring: who found what first, and how emission is split.

A finding is keyed by the target and the kind that profits, so renaming groups, adding counts, or weakening an
attack until it needs help never makes a new finding. Only the first commit on a key, or a later one that beats
its severity with no more help, is paid, and only for the improvement."""

from __future__ import annotations

import hashlib
import json
import math

IMPROVE = 0.10   # a later commit must beat the best severity by more than this share to count as better


def finding_key(target_id: str, profiting_kind: str) -> str:
    body = json.dumps([target_id, profiting_kind], separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


class Ledger:
    """The judged findings of every commitment that counts. Pay is recomputed from all of them in
    (block, hotkey) order, so the order in which validators happen to judge never changes who is paid."""

    def __init__(self) -> None:
        # (block, hotkey, key) -> severity, and the other attacker kinds it needed
        self._entries: dict[tuple[int, str, str], tuple[float, tuple[str, ...]]] = {}

    def add(self, key: str, hotkey: str, severity: float, block: int, helpers: tuple[str, ...] = ()) -> None:
        if not (math.isfinite(severity) and severity > 0):
            return
        sev = round(severity, 6)   # equal on every platform before the improvement test compares it
        at = (block, hotkey, key)
        if at not in self._entries or sev > self._entries[at][0]:
            self._entries[at] = (sev, tuple(sorted(set(helpers))))

    def credits(self) -> list[tuple[int, str, float]]:
        """(block, hotkey, credit) per entry: the first on a key earns its severity, a later one only
        what it adds beyond the best before it, and nothing when it is within seed noise of that best or
        needs help that some paid finding on the key did without: a helper makes most attacks look worse."""
        best: dict[str, float] = {}
        paid: dict[str, list[set[str]]] = {}
        out = []
        for (block, hotkey, key), (sev, helpers) in sorted(self._entries.items()):
            prior = best.get(key)
            if prior is None:
                credit = sev
            elif sev > prior * (1 + IMPROVE) and all(set(helpers) <= p for p in paid[key]):
                credit = sev - prior
            else:
                credit = 0.0
            if credit > 0:
                best[key] = sev
                paid.setdefault(key, []).append(set(helpers))
            out.append((block, hotkey, credit))
        return out

    def credit(self, key: str, hotkey: str, severity: float, block: int, helpers: tuple[str, ...] = ()) -> float:
        """Add an entry and return what it earns given everything in the ledger now."""
        self.add(key, hotkey, severity, block, helpers)
        return sum(c for b, h, c in self.credits() if b == block and h == hotkey) if severity > 0 else 0.0

    def best(self, key: str) -> tuple[float, str] | None:
        rows = [(sev, -b, h) for (b, h, k), (sev, _) in self._entries.items() if k == key]
        if not rows:
            return None
        sev, _, hotkey = max(rows, key=lambda r: (r[0], r[1]))
        return sev, hotkey

    def to_list(self) -> list:
        return [[b, h, k, sev, list(helpers)] for (b, h, k), (sev, helpers) in sorted(self._entries.items())]

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.to_list(), separators=(",", ":")).encode()).hexdigest()


def weights(scores: dict[int, float], cap: float, burn_uid: int) -> dict[int, float]:
    """w_i = score_i / max(sum, cap). What is left goes to the burn uid, so an idle subnet emits nothing."""
    good = {u: s for u, s in scores.items() if math.isfinite(s) and s > 0}
    total = sum(good.values())
    w = {u: s / max(total, cap) for u, s in good.items()}
    rest = 1.0 - sum(w.values())
    if rest > 1e-12:
        w[burn_uid] = w.get(burn_uid, 0.0) + rest
    return w
