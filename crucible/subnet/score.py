"""Scoring: who found what first, and how emission is split.

A finding is keyed by the target and the hole it uses, so renaming groups, adding counts, or weakening an attack until it
needs help never makes a new finding. What a key pays in all is its best severity: first come first served, with
later finders paid for what they add, and an attack that needs less help put before one that needs more."""

from __future__ import annotations

import hashlib
import json
import math

CAP = 10.0       # the total score that earns the whole emission; below it the rest is burned
IMPROVE = 0.20   # a later commit must beat the best severity by more than this share to count as better


# Every way to be paid for other miners' answers is one hole in the target, so a cleverer copy is an improvement on the
# same key: it earns what it adds, and selling an attack in steps never pays more than selling the last step at once.
SAME_HOLE = {"noisy_copier": "output_copier", "blend": "output_copier"}


def finding_key(target_id: str, profiting_kind: str) -> str:
    body = json.dumps([target_id, SAME_HOLE.get(profiting_kind, profiting_kind)], separators=(",", ":"))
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
        """(block, hotkey, credit) per entry. Think of a key's severity as a height that is sold once, from the ground up.

        The first finding owns it up to its own severity. A later one that needs the same help owns what it adds on
        top, if it is more than IMPROVE higher. One that needs less help is the plainer attack: it owns everything up
        to its severity, and those that needed more keep only what they alone reach. More help, or other help, adds
        nothing. So what a key pays in all is its best severity, however it is split over commits and hotkeys."""
        owned: dict[str, list[list]] = {}    # key -> [from, to, helpers, index in out]
        out: list[tuple[int, str, float]] = []
        for (block, hotkey, key), (sev, helpers) in sorted(self._entries.items()):
            need, paid = set(helpers), owned.setdefault(key, [])
            top = max((p[1] for p in paid if p[2] == need), default=0.0)
            out.append((block, hotkey, 0.0))
            if any(not need <= p[2] for p in paid) or (top and sev <= top * (1 + IMPROVE)):
                continue
            for p in paid:
                if need < p[2]:
                    p[0] = max(p[0], sev)
            paid.append([top, sev, need, len(out) - 1])
        for paid in owned.values():
            for low, high, _, i in paid:
                out[i] = (*out[i][:2], max(0.0, high - low))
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
