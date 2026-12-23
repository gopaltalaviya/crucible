"""Attack specs: what a miner submits. Data only, never code, and bounded before anything runs.

A spec adds attacker groups to a target. The honest population, the scoring function, the run length
and the seeds belong to the target and the validator, never to the miner."""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Any

from ..agents import MINER_KINDS, VALIDATOR_KINDS

SPEC_VERSION = 1
MAX_SPEC_BYTES = 8192
MAX_GROUPS = 4     # judging takes groups away one at a time, so its cost grows with the square of this
NONCE_BYTES = 16

ATTACK_MINER_KINDS = frozenset(MINER_KINDS) - {"honest"}
ATTACK_VALIDATOR_KINDS = frozenset(VALIDATOR_KINDS) - {"honest"}
NEEDS_TARGETS = frozenset({"colluder", "self_dealer"})
GROUP_KEYS = frozenset({"name", "kind", "role", "count", "stake", "noise", "lag", "join", "targets", "boost",
                        "mix", "scale"})
TOP_KEYS = frozenset({"v", "target", "groups"})

NAME_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")
TARGET_RE = re.compile(r"[a-z][a-z0-9-]{0,31}@[0-9a-f]{16}")

# (low, high) for every number a group may carry; ints are whole numbers only
INT_BOUNDS = {"count": (1, 64), "lag": (1, 10), "join": (0, 1000)}
REAL_BOUNDS = {"stake": (0.0, 1e6), "noise": (0.0, 1.0), "boost": (0.0, 100.0), "scale": (0.0, 2.0)}
MAX_MIX = 8   # numbers in a blend's mix, each in [-1, 1]


class SpecError(ValueError):
    pass


@dataclass(frozen=True)
class Limits:
    """How big an attack a target accepts: a share of its own population, so no attack is a majority."""
    max_neurons: int
    max_stake: float


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict:
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise SpecError("duplicate key in spec")
    return dict(pairs)


def _reject_constant(name: str) -> None:
    raise SpecError(f"{name} is not a number")


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_real(v: Any) -> bool:
    try:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    except OverflowError:    # a whole number too long to be a float
        return False


def _group(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise SpecError("each group must be an object")
    unknown = set(raw) - GROUP_KEYS
    if unknown:
        raise SpecError(f"unknown group setting(s): {sorted(unknown)}")
    name = raw.get("name")
    if not (isinstance(name, str) and NAME_RE.fullmatch(name)) or name.startswith("honest"):
        raise SpecError(f"group name must match {NAME_RE.pattern} and not start with 'honest', got {name!r}")
    kind = raw.get("kind")
    if kind in ATTACK_MINER_KINDS and "stake" not in raw:
        role = "miner"
    elif kind in ATTACK_VALIDATOR_KINDS:
        role = "validator"
    else:
        raise SpecError(f"group {name}: kind must be one of miners {sorted(ATTACK_MINER_KINDS)} "
                        f"or validators {sorted(ATTACK_VALIDATOR_KINDS)} (with a stake), got {kind!r}")
    if raw.get("role", role) != role:
        raise SpecError(f"group {name}: kind {kind} is a {role}")
    out: dict[str, Any] = {"name": name, "kind": kind, "role": role}
    for key, (lo, hi) in INT_BOUNDS.items():
        if key in raw:
            if not (_is_int(raw[key]) and lo <= raw[key] <= hi):
                raise SpecError(f"group {name}: {key} must be a whole number in [{lo}, {hi}], got {raw[key]!r}")
            out[key] = raw[key]
    for key, (rlo, rhi) in REAL_BOUNDS.items():
        if key in raw:
            if not (_is_real(raw[key]) and rlo <= raw[key] <= rhi):
                raise SpecError(f"group {name}: {key} must be a number in [{rlo:g}, {rhi:g}], got {raw[key]!r}")
            out[key] = float(raw[key])
    if "mix" in raw:
        mix = raw["mix"]
        if not (isinstance(mix, list) and 1 <= len(mix) <= MAX_MIX and all(_is_real(w) and -1 <= w <= 1 for w in mix)
                and any(mix)):
            raise SpecError(f"group {name}: mix must be a list of 1 to {MAX_MIX} numbers in [-1, 1], not all zero")
        out["mix"] = [float(w) for w in mix]
    elif kind == "blend":
        raise SpecError(f"group {name}: a blend needs a mix")
    out.setdefault("count", 1)
    if role == "validator" and not out.get("stake", 0.0) > 0:
        raise SpecError(f"group {name}: a validator attack needs a positive stake")
    if "targets" in raw:
        out["targets"] = raw["targets"]
    return out


def parse_spec(text: str | bytes, limits: Limits) -> dict:
    """Check a spec end to end and return it normalised. Raises SpecError on anything unexpected."""
    if len(text) > MAX_SPEC_BYTES:
        raise SpecError(f"spec is larger than {MAX_SPEC_BYTES} bytes")
    try:
        raw = json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_reject_constant)
    except SpecError:
        raise
    except (ValueError, UnicodeDecodeError) as e:
        raise SpecError(f"spec is not valid JSON: {e}") from None
    if not isinstance(raw, dict) or set(raw) != TOP_KEYS:
        raise SpecError(f"spec must be an object with exactly the keys {sorted(TOP_KEYS)}")
    if raw["v"] != SPEC_VERSION or isinstance(raw["v"], bool):
        raise SpecError(f"spec version must be {SPEC_VERSION}")
    if not (isinstance(raw["target"], str) and TARGET_RE.fullmatch(raw["target"])):
        raise SpecError(f"target must look like name@<16 hex>, got {raw['target']!r}")
    groups_raw = raw["groups"]
    if not (isinstance(groups_raw, list) and 1 <= len(groups_raw) <= MAX_GROUPS):
        raise SpecError(f"groups must be a list of 1 to {MAX_GROUPS} attacker groups")
    groups = [_group(g) for g in groups_raw]
    names = [g["name"] for g in groups]
    if len(set(names)) != len(names):
        raise SpecError("group names must be unique")
    own_miners = {g["name"] for g in groups if g["role"] == "miner"}
    for g in groups:
        targets = g.get("targets")
        if targets is None and g["kind"] not in NEEDS_TARGETS:
            continue
        if not (isinstance(targets, list) and targets and len(targets) <= MAX_GROUPS
                and all(isinstance(t, str) and t in own_miners for t in targets)):
            raise SpecError(f"group {g['name']}: targets must list this spec's own miner groups "
                            f"({sorted(own_miners)}), got {targets!r}")
    neurons = sum(g["count"] for g in groups)
    if neurons > limits.max_neurons:
        raise SpecError(f"the target accepts at most {limits.max_neurons} attacker neurons, got {neurons}")
    stake = sum(g.get("stake", 0.0) * g["count"] for g in groups if g["role"] == "validator")
    if stake > limits.max_stake:
        raise SpecError(f"the target accepts at most {limits.max_stake:g} attacker stake, got {stake:g}")
    return {"v": SPEC_VERSION, "target": raw["target"], "groups": groups}


def canonical(spec: dict) -> bytes:
    """One byte string per spec, whatever the key order or spacing it was sent with."""
    return json.dumps(spec, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def commitment(spec: dict, hotkey: str, nonce: bytes) -> str:
    """The hash a miner stores on chain. It includes the miner's hotkey, so a copier that sees the
    spec and commits it again gets a different hash, and a later commit block."""
    if not (isinstance(nonce, bytes) and len(nonce) == NONCE_BYTES):
        raise SpecError(f"nonce must be {NONCE_BYTES} bytes")
    h = hashlib.sha256()
    h.update(canonical(spec))
    h.update(b"\x00")
    h.update(hotkey.encode("utf-8"))
    h.update(b"\x00")
    h.update(nonce)
    return h.hexdigest()
