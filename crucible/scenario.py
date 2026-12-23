"""Scenario files (TOML): the population, the run settings and the subnet's scoring function."""

from __future__ import annotations

import copy
import importlib.util
import math
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from collections.abc import Callable

from .agents import MINER_KINDS, VALIDATOR_KINDS, Miner, Validator
from .yuma import YumaParams


class ScenarioError(ValueError):
    pass


SECTIONS = {"run", "yuma", "group"}
RUN_KEYS = {"epochs", "seed", "dim", "reshuffle_every", "scoring", "max_scoring_ms", "allow_nondeterministic"}
# Every setting a group may carry. Each kind reads only some of them; the rest are kept, so a group
# can switch kind with --set and keep its other settings.
GROUP_KEYS = {"name", "kind", "role", "count", "stake", "quality", "quality_from", "quality_to",
              "noise", "lag", "join", "targets", "boost", "mix", "scale"}
NEEDS_TARGETS = {"colluder", "self_dealer"}
MAX_MIX = 64
EPOCH_LIMIT = 100_000


@dataclass(frozen=True)
class Group:
    name: str
    role: str        # "miner" or "validator"
    kind: str
    count: int
    stake: float
    params: dict
    cls: type | None = None   # a plug-in's class when kind is 'file.py:Class'; None for a built-in kind


@dataclass(frozen=True)
class Scenario:
    path: Path
    raw: dict
    epochs: int
    seed: int
    dim: int
    reshuffle_every: int
    scoring: Callable
    yuma: YumaParams
    groups: tuple[Group, ...]
    max_scoring_ms: int = 2000           # a slower scoring call stops the run (measured after the call)
    allow_nondeterministic: bool = False  # skip the check that scoring gives the same scores twice


def _int(raw: dict, key: str, default: int, lo: int, hi: int) -> int:
    value = raw.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
        raise ScenarioError(f"{key} must be an integer in [{lo}, {hi}], got {value!r}")
    return value


def _bool(raw: dict, key: str, default: bool) -> bool:
    value = raw.get(key, default)
    if not isinstance(value, bool):
        raise ScenarioError(f"{key} must be true or false, got {value!r}")
    return value


def _real(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _check_params(name: str, raw: dict, extra: frozenset[str] = frozenset()) -> None:
    for key in raw:
        if key not in GROUP_KEYS | extra:
            raise ScenarioError(f"group {name}: unknown setting {key!r} (known: {sorted(GROUP_KEYS | extra)})")
    for key in ("quality", "quality_from", "quality_to"):
        if key in raw and not (_real(raw[key]) and 0.0 <= raw[key] <= 1.0):
            raise ScenarioError(f"group {name}: {key} must be a number in [0, 1], got {raw[key]!r}")
    if "quality_from" in raw and "quality_to" in raw and raw["quality_from"] > raw["quality_to"]:
        raise ScenarioError(f"group {name}: quality_from must not be above quality_to")
    for key in ("noise", "boost", "scale"):
        if key in raw and not (_real(raw[key]) and raw[key] >= 0):
            raise ScenarioError(f"group {name}: {key} must be a finite number of at least 0, got {raw[key]!r}")
    mix = raw.get("mix", [1])
    if not (isinstance(mix, list) and 1 <= len(mix) <= MAX_MIX and all(_real(w) for w in mix) and any(mix)):
        raise ScenarioError(f"group {name}: mix must be a list of 1 to {MAX_MIX} numbers, not all zero, got {mix!r}")
    for key, lo in (("lag", 1), ("join", 0)):
        if key in raw:
            try:
                _int(raw, key, lo, lo, EPOCH_LIMIT)
            except ScenarioError as e:
                raise ScenarioError(f"group {name}: {e}") from None


def _check_targets(g: Group, miner_names: set[str]) -> None:
    targets = g.params.get("targets")
    if targets is None and g.kind not in NEEDS_TARGETS:
        return
    if not (isinstance(targets, list) and targets and all(isinstance(t, str) and t in miner_names for t in targets)):
        raise ScenarioError(f"group {g.name}: targets must be a non-empty list of miner group names "
                            f"({sorted(miner_names)}), got {targets!r}")


def _load_scoring(ref: str, base: Path) -> Callable:
    file, _, func = ref.partition(":")
    if not file or not func:
        raise ScenarioError(f"scoring must look like 'file.py:function', got {ref!r}")
    fn = _load_attr(file, func, base)
    if not callable(fn):
        raise ScenarioError(f"{file} has no function {func!r}")
    return fn


def _load_attr(file: str, name: str, base: Path, what: str = "scoring") -> Any:
    """Import a .py file, relative to the scenario's folder, and return one of its names (or None).

    This runs the file: a scenario is code, like a test suite, and must come from someone you trust."""
    path = (base / file).resolve()
    if not path.is_file():
        raise ScenarioError(f"{what} file not found: {file}")
    module_name = f"crucible_user_{abs(hash(path))}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:   # importlib only loads files with a Python suffix
        raise ScenarioError(f"{what} file must be a .py file, got {file}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module   # dataclasses and pickling look the module up by name
    try:
        spec.loader.exec_module(module)
    except Exception as e:
        sys.modules.pop(module_name, None)
        raise ScenarioError(f"{file} could not be loaded: {type(e).__name__}: {e}") from e
    return getattr(module, name, None)


def _plugin(name: str, kind: str, base: Path) -> type:
    file, _, cls_name = kind.partition(":")
    cls = _load_attr(file, cls_name, base, "plug-in")
    if cls is None:
        raise ScenarioError(f"group {name}: {file} has no class {cls_name!r}")
    if not (isinstance(cls, type) and issubclass(cls, (Miner, Validator)) and cls not in (Miner, Validator)):
        raise ScenarioError(f"group {name}: {kind} must subclass crucible.agents.Miner or Validator")
    if issubclass(cls, Miner) and getattr(cls, "phase", 0) not in (0, 1):
        raise ScenarioError(f"group {name}: {kind}.phase must be 0 (original work) or 1 (after the others), "
                            f"got {getattr(cls, 'phase', None)!r}")
    if hasattr(cls, "profit_share") and not (_real(cls.profit_share) and cls.profit_share >= 0):
        raise ScenarioError(f"group {name}: {kind}.profit_share must be a finite number of at least 0, "
                            f"got {cls.profit_share!r}")
    extra = getattr(cls, "extra_settings", ())
    if not (isinstance(extra, (tuple, list)) and all(isinstance(k, str) for k in extra)):
        raise ScenarioError(f"group {name}: {kind}.extra_settings must be a tuple or list of names, got {extra!r}")
    return cls


def _group(raw: dict, base: Path) -> Group:
    name = raw.get("name")
    if not isinstance(name, str) or not name or "." in name:
        raise ScenarioError(f"every group needs a name without dots, got {name!r}")
    kind = raw.get("kind")
    cls = _plugin(name, kind, base) if isinstance(kind, str) and ":" in kind else None
    _check_params(name, raw, frozenset(getattr(cls, "extra_settings", ())))
    if cls is not None:
        role = "miner" if issubclass(cls, Miner) else "validator"
        if raw.get("role", role) != role:
            raise ScenarioError(f"group {name}: {kind} is a {role} class, but the group says role = {raw['role']!r}")
        if role == "miner" and "stake" in raw:
            raise ScenarioError(f"group {name}: {kind} is a miner class; miners have no stake")
    elif kind in MINER_KINDS and raw.get("role", "miner") == "miner" and "stake" not in raw:
        role = "miner"
    elif kind in VALIDATOR_KINDS and raw.get("role", "validator") == "validator":
        role = "validator"
    else:
        raise ScenarioError(f"group {name}: unknown kind {kind!r} (miners: {sorted(MINER_KINDS)}, "
                            f"validators with a stake: {sorted(VALIDATOR_KINDS)})")
    count = _int(raw, "count", 1, 1, 4096)
    stake = raw.get("stake", 0.0)
    if role == "validator" and not (_real(stake) and stake > 0):
        raise ScenarioError(f"group {name}: validators need a positive, finite stake")
    params = {k: v for k, v in raw.items() if k not in {"name", "kind", "role", "count", "stake"}}
    return Group(name, role, str(kind), count, float(stake), params, cls)


MAX_NEURONS = 4096   # a real subnet holds 256 uids; this bounds memory, not realism


def build(raw: dict, path: Path) -> Scenario:
    for section in raw:
        if section not in SECTIONS:
            raise ScenarioError(f"unknown section {section!r} (known: {sorted(SECTIONS)})")
    run = raw.get("run", {})
    for key in run:
        if key not in RUN_KEYS:
            raise ScenarioError(f"unknown setting in [run]: {key!r} (known: {sorted(RUN_KEYS)})")
    groups = tuple(_group(g, path.parent) for g in raw.get("group", []))
    names = [g.name for g in groups]
    if len(set(names)) != len(names):
        raise ScenarioError("group names must be unique")
    if sum(g.count for g in groups) > MAX_NEURONS:   # each count is bounded; many groups together must be too
        raise ScenarioError(f"a scenario holds at most {MAX_NEURONS} neurons in all, got {sum(g.count for g in groups)}")
    if not any(g.role == "miner" for g in groups) or not any(g.role == "validator" for g in groups):
        raise ScenarioError("a scenario needs at least one miner group and one validator group")
    # Every verdict is measured against honest work, so both honest groups must be there.
    for role in ("miner", "validator"):
        if not any(g.role == role and g.kind == "honest" for g in groups):
            raise ScenarioError(f"a scenario needs an honest {role} group: attacks are measured against it")
    miner_names = {g.name for g in groups if g.role == "miner"}
    for g in groups:
        _check_targets(g, miner_names)
    try:
        yuma = YumaParams(**raw.get("yuma", {}))
    except (TypeError, ValueError) as e:
        raise ScenarioError(f"[yuma]: {e}") from None
    if "scoring" not in run:
        raise ScenarioError("[run] needs scoring = 'file.py:function'")
    return Scenario(
        path=path, raw=raw,
        epochs=_int(run, "epochs", 50, 1, EPOCH_LIMIT),
        seed=_int(run, "seed", 0, 0, 2**32 - 1),
        dim=_int(run, "dim", 16, 1, 4096),
        reshuffle_every=_int(run, "reshuffle_every", 0, 0, EPOCH_LIMIT),
        scoring=_load_scoring(run["scoring"], path.parent),
        yuma=yuma, groups=groups,
        max_scoring_ms=_int(run, "max_scoring_ms", 2000, 1, 600_000),
        allow_nondeterministic=_bool(run, "allow_nondeterministic", False),
    )


def load_scenario(path: str | Path) -> Scenario:
    path = Path(path)
    if path.is_dir():
        path = path / "scenario.toml"
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ScenarioError(f"scenario not found: {path}") from None
    except UnicodeDecodeError:
        raise ScenarioError(f"cannot read {path.name}: it is not UTF-8 text") from None
    except OSError as e:  # the system's message without the path it adds
        raise ScenarioError(f"cannot read {path.name}: {e.strerror or type(e).__name__}") from None
    except tomllib.TOMLDecodeError as e:
        raise ScenarioError(f"{path.name}: {e}") from None
    return build(raw, path)


def override(scenario: Scenario, key: str, value: Any) -> Scenario:
    """Return a copy with one setting changed: 'run.seed', 'yuma.kappa' or '<group>.<field>'."""
    return override_all(scenario, {key: value})


def override_all(scenario: Scenario, changes: dict[str, Any]) -> Scenario:
    """Return a copy with several settings changed together, so their order does not matter."""
    raw = copy.deepcopy(scenario.raw)
    for key, value in changes.items():
        section, _, field = key.partition(".")
        if not field:
            raise ScenarioError(f"override key must look like 'section.field', got {key!r}")
        if section in ("run", "yuma"):
            raw.setdefault(section, {})[field] = value
        else:
            group = next((g for g in raw.get("group", []) if g.get("name") == section), None)
            if group is None:
                raise ScenarioError(f"no group named {section!r}")
            group[field] = value
    return build(raw, scenario.path)
