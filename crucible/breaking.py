"""What it takes to break a scoring function, and whether a change to it closed the hole.

Price to break: the smallest share of validator stake that has to collude before attacking miners are paid.
Fix check: every known attack against the old and the new version of a scoring function, side by side.

Both cover the attacks they try and nothing else, so neither ever says that a rule is safe."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from .audit import ATTACKS, BOND_RULES, HONEST, Attack, _orders, _split
from .report import verdicts
from .scenario import ScenarioError, build
from .sim import RunResult, run

RULES = dict(BOND_RULES)
HONEST_STAKE = 4000.0   # what the four honest validators of the audit population hold together
MINER_ATTACKS = [a.name for a in ATTACKS if all("stake" not in g for g in a.groups)]
SHARES = (0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 49)   # percent; from half the stake up, any rule can be broken
MAX_COPYING = 40
ORDER_DROP = 0.1   # how much worse a new version may rank honest miners before the check says so

Ref = tuple[Path, str]


@dataclass(frozen=True)
class PriceRow:
    attack: str
    bond_rule: str
    percent: int | None   # of all validator stake; 0 pays with no help, None did not pay at any share tried


@dataclass(frozen=True)
class PriceResult:
    scoring: str
    seeds: tuple[int, ...]
    epochs: int
    rows: list[PriceRow]
    copying: int = 0   # percent of the stake that copies weights and evaluates nothing

    @property
    def lowest(self) -> PriceRow | None:
        paid = [(r.percent, i, r) for i, r in enumerate(self.rows) if r.percent is not None]
        return min(paid)[2] if paid else None


@dataclass(frozen=True)
class FixRow:
    attack: str
    bond_rule: str
    state: str   # closed, still open, OPENED or contained
    paid_seeds: tuple[int, ...] = ()     # the seeds on which the new version still pays


@dataclass(frozen=True)
class FixResult:
    before: str
    after: str
    seeds: tuple[int, ...]
    epochs: int
    rows: list[FixRow]
    honest_before: float   # 1 when better honest miners always earn more, 0 when pay has nothing to do with quality
    honest_after: float
    dim: int = 16

    @property
    def honest_worse(self) -> bool:
        return self.honest_after < self.honest_before - ORDER_DROP

    @property
    def clean(self) -> bool:
        return not self.honest_worse and all(r.state in ("closed", "contained") for r in self.rows)


def _seeds(seeds) -> tuple[int, ...]:
    if not seeds:
        raise ScenarioError("at least one seed is needed")
    return tuple(seeds)


def _play(ref: Ref, groups: list[dict], rule: str, seed: int, epochs: int, dim: int, max_ms: int) -> RunResult:
    path, func = ref
    raw = {"run": {"epochs": epochs, "seed": seed, "dim": dim, "scoring": f"{path.name}:{func}", "max_scoring_ms": max_ms},
           "yuma": {"kappa": 0.5, "alpha": 0.1, **RULES[rule]}, "group": [dict(g) for g in groups]}
    return run(build(raw, path.parent / "breaking.toml"))


def _paid(ref: Ref, attack: Attack, rule: str, seed: int, epochs: int, dim: int, max_ms: int) -> set[str]:
    """The attack's groups that profit, in either order of uids."""
    return {v.group for groups in _orders(attack)
            for v in verdicts(_play(ref, groups, rule, seed, epochs, dim, max_ms)) if v.profits}


def _pays(ref: Ref, name: str, rule: str, percent: int, seeds, epochs: int, dim: int, max_ms: int, copying: int = 0) -> bool:
    """Whether the attacking miners profit on every seed when this share of the stake backs them."""
    attack = next(a for a in ATTACKS if a.name == name)
    unit = HONEST_STAKE / (100 - percent - copying)   # stake per percent, so the honest validators keep theirs
    backers = [{"name": "colluder", "kind": "colluder", "stake": unit * percent, "targets": [name]}] if percent else []
    backers += [{"name": "copying-stake", "kind": "weight_copier", "stake": unit * copying}] if copying else []
    attack = Attack(name, attack.groups + backers)
    return all(name in _paid(ref, attack, rule, s, epochs, dim, max_ms) for s in seeds)


def price(scoring: str, seeds=(7, 8, 9), epochs: int = 40, dim: int = 16, max_scoring_ms: int = 2000,
          copying: int = 0) -> PriceResult:
    ref, seeds = _split(scoring), _seeds(seeds)
    if not 0 <= copying <= MAX_COPYING:
        raise ScenarioError(f"the share of stake that copies weights must be 0 to {MAX_COPYING} percent, got {copying}")
    rows = []
    for name in MINER_ATTACKS:
        for rule in RULES:
            def pays(percent: int, name: str = name, rule: str = rule) -> bool:
                return _pays(ref, name, rule, percent, seeds, epochs, dim, max_scoring_ms, copying)
            found = None
            for i, percent in enumerate(SHARES):   # from below, so a share that pays early is not skipped
                if pays(percent):
                    low, found = SHARES[i - 1] if i else -1, percent
                    while found - low > 1:
                        middle = (low + found) // 2
                        low, found = (low, middle) if pays(middle) else (middle, found)
                    break
            rows.append(PriceRow(name, rule, found))
    return PriceResult(scoring, seeds, epochs, rows, copying)


def _from_spec(path: str | Path, limits_neurons: int = 64) -> Attack:
    """A miner's attack spec as an attack on any scoring function. The target it was written for is ignored."""
    from .subnet.spec import Limits, SpecError, parse_spec
    try:
        spec = parse_spec(Path(path).read_bytes(), Limits(limits_neurons, 1e6))
    except (OSError, SpecError) as e:
        raise ScenarioError(f"cannot use attack spec {path}: {e}") from None
    return Attack(Path(path).name, [{k: v for k, v in g.items() if k != "role"} for g in spec["groups"]])


def _honest_order(ref: Ref, seeds, epochs: int, dim: int, max_ms: int) -> float:
    """How well pay follows quality among honest miners alone: the lowest rank correlation over seeds and bond rules."""
    lowest = 1.0
    for rule in RULES:
        for seed in seeds:
            pay = np.round(_play(ref, HONEST, rule, seed, epochs, dim, max_ms).miner_total, 9)
            rank = np.array([(pay < p).sum() + ((pay == p).sum() - 1) / 2 for p in pay])
            quality = np.arange(len(pay))   # HONEST's miners run from the worst to the best
            lowest = min(lowest, float(np.corrcoef(rank, quality)[0, 1]) if rank.std() > 0 else 0.0)
    return lowest


def _state(old: list[set[str]], new: list[set[str]]) -> str:
    """One paying seed is enough to call a hole open: a fix has to hold on all of them."""
    before, after = set().union(*old), set().union(*new)
    if after - before:
        return "OPENED"
    return "still open" if after else "closed" if before else "contained"


def check_fix(before: str, after: str, specs=(), seeds=(7, 8, 9), epochs: int = 40, dim: int = 16,
              max_scoring_ms: int = 2000) -> FixResult:
    old, new, seeds = _split(before), _split(after), _seeds(seeds)
    attacks = [*ATTACKS, *map(_from_spec, specs)]
    if len({a.name for a in attacks}) < len(attacks):
        raise ScenarioError("two attack specs have the same file name; rename one, so the result can tell them apart")
    rows = []
    for attack in attacks:
        for rule in RULES:
            paid = [[_paid(ref, attack, rule, s, epochs, dim, max_scoring_ms) for s in seeds] for ref in (old, new)]
            rows.append(FixRow(attack.name, rule, _state(*paid), tuple(s for s, names in zip(seeds, paid[1], strict=True) if names)))
    was, now = (_honest_order(ref, seeds, epochs, dim, max_scoring_ms) for ref in (old, new))
    return FixResult(before, after, seeds, epochs, rows, was, now, dim)


def _table(rows, cell) -> list[str]:
    head = f"{'attack':<24}" + "".join(f"{r:>16}" for r in RULES)
    out = [head, "-" * len(head)]
    for name in dict.fromkeys(r.attack for r in rows):
        by_rule = {r.bond_rule: cell(r) for r in rows if r.attack == name}
        out.append(f"{name:<24}" + "".join(f"{by_rule[r]:>16}" for r in RULES))
    return out


def format_price(result: PriceResult) -> str:
    def cell(row: PriceRow) -> str:
        return f"over {SHARES[-1]}%" if row.percent is None else "free" if row.percent == 0 else f"{row.percent}%"
    low = result.lowest
    if low is None:
        end = f"No attack tried was paid with up to {SHARES[-1]}% of validator stake behind it, so it takes a majority."
    elif low.percent == 0:
        end = f"Price to break: 0% of validator stake. {low.attack} is paid with no help."
    else:
        end = f"Price to break: {low.percent}% of validator stake ({low.attack}, {low.bond_rule})."
    return "\n".join([f"price to break {result.scoring}: the smallest share of validator stake that gets each attack paid "
                      f"on all of {len(result.seeds)} seeds, {result.epochs} epochs"
                      + (f", while another {result.copying}% only copies weights" if result.copying else ""), "", *_table(result.rows, cell), "", end,
                      "This covers the attacks listed, not every attack."])


def _some_seeds(result: FixResult) -> list[str]:
    """A line for each hole that pays on some seeds only: a run on one of the other seeds shows it contained."""
    rules: dict[tuple[str, tuple[int, ...]], list[str]] = {}
    for r in result.rows:
        if 0 < len(r.paid_seeds) < len(result.seeds):
            rules.setdefault((r.attack, r.paid_seeds), []).append(r.bond_rule)
    built_in = {a.name for a in ATTACKS}
    also = (f" --epochs {result.epochs}" if result.epochs != 40 else "") + (f" --dim {result.dim}" if result.dim != 16 else "")
    return [f"{attack} ({', '.join(by)}) pays on {len(seeds)} of {len(result.seeds)} seeds: {', '.join(map(str, seeds))}."
            + (f" To see one: crucible audit {result.after} --seed {seeds[0]}{also}" if attack in built_in else "")
            for (attack, seeds), by in rules.items()]


def format_fix(result: FixResult) -> str:
    count = {s: sum(r.state == s for r in result.rows) for s in ("closed", "still open", "OPENED")}
    lines = [f"fix check: {result.before} -> {result.after}, {len(result.seeds)} seeds, {result.epochs} epochs", "",
             *_table(result.rows, lambda r: r.state), "",
             f"{count['closed']} closed, {count['still open']} still open, {count['OPENED']} newly opened "
             "(each attack counted once per bond rule)."]
    lines += _some_seeds(result)
    order = f"{result.honest_before:.2f} before, {result.honest_after:.2f} after (1 = better honest miners always earn more)"
    lines.append(f"Pay follows honest quality less than it did: {order}." if result.honest_worse else f"Order of honest pay: {order}.")
    return "\n".join(lines)


def price_json(result: PriceResult) -> dict:
    return {**asdict(result), "lowest_percent": result.lowest.percent if result.lowest else None}


def fix_json(result: FixResult) -> dict:
    return {**asdict(result), "clean": result.clean}
