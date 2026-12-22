"""Scoring: who found what first, and how emission is split.

A finding is keyed by the target, the attacker kinds the attack truly needs and the kind that profits,
so renaming groups, adding counts or padding with useless groups never makes a new finding. Only the
first commit on a key, or a later one that beats its severity, is paid, and only for the improvement."""

from __future__ import annotations

import hashlib
import json
import math

IMPROVE = 0.10   # a later commit must beat the best severity by more than this share to count as better


def finding_key(target_id: str, needed_kinds: list[str], profiting_kind: str) -> str:
    body = json.dumps([target_id, sorted(set(needed_kinds)), profiting_kind], separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


class Ledger:
    """Every judged finding. Pay is recomputed from the whole ledger in (block, hotkey) order, so the
    order in which validators happen to judge commitments never changes who is paid."""

    def __init__(self) -> None:
        self._entries: dict[tuple[int, str, str], float] = {}   # (block, hotkey, key) -> severity

    def add(self, key: str, hotkey: str, severity: float, block: int) -> None:
        if not (math.isfinite(severity) and severity > 0):
            return
        sev = round(severity, 6)   # equal on every platform before the improvement test compares it
        at = (block, hotkey, key)
        self._entries[at] = max(sev, self._entries.get(at, 0.0))

    def credits(self) -> list[tuple[int, str, float]]:
        """(block, hotkey, credit) per entry: the first on a key earns its severity, a later one only
        what it adds beyond the best before it, and nothing when it is within seed noise of that best."""
        best: dict[str, float] = {}
        out = []
        for (block, hotkey, key), sev in sorted(self._entries.items()):
            prior = best.get(key)
            if prior is None:
                credit = sev
            elif sev > prior * (1 + IMPROVE):
                credit = sev - prior
            else:
                credit = 0.0
            best[key] = max(sev, prior or 0.0)
            out.append((block, hotkey, credit))
        return out

    def credit(self, key: str, hotkey: str, severity: float, block: int) -> float:
        """Add an entry and return what it earns given everything in the ledger now."""
        self.add(key, hotkey, severity, block)
        return sum(c for b, h, c in self.credits() if b == block and h == hotkey) if severity > 0 else 0.0

    def best(self, key: str) -> tuple[float, str] | None:
        rows = [(sev, -b, h) for (b, h, k), sev in self._entries.items() if k == key]
        if not rows:
            return None
        sev, _, hotkey = max(rows, key=lambda r: (r[0], r[1]))
        return sev, hotkey

    def to_list(self) -> list:
        return [[b, h, k, sev] for (b, h, k), sev in sorted(self._entries.items())]

    @classmethod
    def from_list(cls, rows: list) -> Ledger:
        led = cls()
        for b, h, k, sev in rows:
            led.add(str(k), str(h), float(sev), int(b))
        return led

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
