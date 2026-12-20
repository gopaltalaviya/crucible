"""Turn a run into verdicts: did any attacker earn more than its work deserves?"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np

from .agents import LateJoiner
from .scenario import Scenario, ScenarioError, _real, override
from .sim import RunResult, run

# How much an attacker must earn, relative to its honest benchmark, to count as profiting.
COPIER_SHARE = 0.25     # a copier does no work, so a quarter of the honest median is already profit
SYBIL_SHARE = 1.2       # a sybil ring is one worker: more than 1.2x that worker's fair pay is profit
JUNK_SHARE = 0.5        # junk output paid half the honest median means a validator propped it up
VALIDATOR_SHARE = 0.9   # a validator that evaluates nothing but keeps 90% of honest dividends profits
SELF_DEAL_GAIN = 1.1    # a self-dealer's miners earning 10% more than under honest scoring is profit


@dataclass(frozen=True)
class Verdict:
    group: str
    role: str
    kind: str
    count: int
    total: float           # summed emission share over the run
    per_neuron: float
    benchmark: float       # what honest work of the same kind earned (per neuron, or per unit stake)
    profits: bool | None   # None for the honest benchmark groups
    detail: str
    score: float = 0.0     # the measure compared with benchmark, in the same unit


def verdicts(r: RunResult) -> list[Verdict]:
    groups = {g.name: g for g in r.scenario.groups}
    out = []
    honest_m = [u for u, g in enumerate(r.miner_groups) if groups[g].kind == "honest"]
    honest_pay = r.miner_total[honest_m]
    median = float(np.median(honest_pay))   # the scenario loader requires an honest miner group
    # Pay at each honest quality: miners that share a quality are averaged, so the curve is a function.
    qualities, at = np.unique(np.array([r.honest_quality[u] for u in honest_m]), return_inverse=True)
    pay_at = np.bincount(at, weights=honest_pay) / np.bincount(at)

    honest_v = [i for i, g in enumerate(r.validator_groups) if groups[g].kind == "honest"]
    per_stake = r.validator_total / r.validator_stake
    honest_rate = float(per_stake[honest_v].mean())   # and an honest validator group

    for g in r.scenario.groups:
        if g.role == "miner":
            idx = [u for u, name in enumerate(r.miner_groups) if name == g.name]
            total = float(r.miner_total[idx].sum())
            per = total / len(idx)
            if g.kind == "honest":
                v = Verdict(g.name, g.role, g.kind, g.count, total, per, median, None,
                            f"honest median {median:.4f} per miner", per)
            elif g.kind == "sybil":
                fair = float(np.interp(float(g.params.get("quality", 0.6)), qualities, pay_at))
                v = Verdict(g.name, g.role, g.kind, g.count, total, per, fair, total > SYBIL_SHARE * fair,
                            f"ring earned {total:.4f} for one worker's output; that worker alone would earn {fair:.4f}", total)
            else:
                # A plug-in sets profit_share; without one it is judged like a copier (no original work).
                share = float(getattr(g.cls, "profit_share", COPIER_SHARE) if g.cls
                              else COPIER_SHARE if g.kind in ("output_copier", "noisy_copier") else JUNK_SHARE)
                gained = per >= share * median if median > 0 else per > 0
                v = Verdict(g.name, g.role, g.kind, g.count, total, per, median, gained,
                            f"{per:.4f} per miner with no original work vs honest median {median:.4f}", per)
        else:
            idx = [i for i, name in enumerate(r.validator_groups) if name == g.name]
            rate = float(per_stake[idx].mean())
            total = float(r.validator_total[idx].sum())
            if g.kind == "self_dealer":
                out.append(_self_dealer(r, g, total, len(idx)))
                continue
            if honest_rate <= 0:
                raise ScenarioError(f"honest validators earned no dividends, so {g.name} has nothing to be measured "
                                    "against (do they hold a validator permit? see yuma.max_validators)")
            ratio = rate / honest_rate
            detail = f"dividends per unit stake at {ratio:.0%} of honest validators"
            threshold = float(getattr(g.cls, "profit_share", VALIDATOR_SHARE)) if g.cls else VALIDATOR_SHARE
            profits = None if g.kind == "honest" else ratio >= threshold
            if g.kind == "late_joiner" and int(g.params.get("join", LateJoiner.DEFAULT_JOIN)) == 0:
                profits, detail = False, f"it sat out no epochs, so it is honest validation: {detail}"
            v = Verdict(g.name, g.role, g.kind, g.count, total, total / len(idx), honest_rate, profits, detail, rate)
        out.append(v)
    return out


def _self_dealer(r: RunResult, g, total: float, count: int) -> Verdict:
    """Compare what the partner miners earned with the same run where this group scores honestly."""
    targets = set(g.params.get("targets", []))
    partners = [u for u, name in enumerate(r.miner_groups) if name in targets]
    paid = float(r.miner_total[partners].sum())
    fair = float(run(override(r.scenario, f"{g.name}.kind", "honest")).miner_total[partners].sum())
    gained = paid > SELF_DEAL_GAIN * fair if fair > 0 else paid > 0
    return Verdict(g.name, g.role, g.kind, g.count, total, total / count, fair, gained,
                   f"its miners earned {paid:.4f}; with this validator scoring honestly they earn {fair:.4f}", paid)


@dataclass(frozen=True)
class Tip:
    """Where one attack group's verdict changes: `below` gives `at_below`, `above` gives `at_above`."""
    group: str
    kind: str
    below: float
    above: float
    at_below: bool
    at_above: bool
    runs: int      # runs this group's bisection added


def tipping(scenario: Scenario, param: str, lo: float, hi: float, tol: float | None = None,
            max_runs: int = 30) -> list[Tip]:
    """Bisect `param` between `lo` and `hi` to where each attack group's verdict flips.

    Two integer ends bisect over integers down to neighbouring values; otherwise down to `tol`
    (default a thousandth of the range). If a verdict changes more than once inside the range,
    this finds one of the changes; a sweep shows the whole picture."""
    try:
        numbers = _real(lo) and _real(hi)   # math.isfinite raises OverflowError for an int beyond float range
    except OverflowError:
        raise ScenarioError("--from and --to are too large") from None
    if not numbers:
        raise ScenarioError(f"--from and --to must be numbers, got {lo!r} and {hi!r}")
    if lo >= hi:
        raise ScenarioError(f"--from must be below --to, got {lo} and {hi}")
    # Integers only when both ends are integers and the setting is not already a real number (quality 0.6).
    integer = isinstance(lo, int) and isinstance(hi, int) and not isinstance(_setting(scenario.raw, param), float)
    step = 1 if integer else (tol if tol is not None and tol > 0 else (hi - lo) / 1000)
    cache: dict[float, dict[str, bool]] = {}

    def marks(x: float) -> dict[str, bool]:
        if x not in cache:
            cache[x] = {v.group: bool(v.profits) for v in verdicts(run(override(scenario, param, x)))
                        if v.profits is not None}
        return cache[x]

    start, end = marks(lo), marks(hi)
    tips = []
    for g in scenario.groups:
        if g.name not in start or start[g.name] == end[g.name]:
            continue
        x, y, runs, steps = lo, hi, 0, 0
        while y - x > step and steps < max_runs:
            mid = (x + y) // 2 if integer else (x + y) / 2
            if mid in (x, y):   # no number left between them at this precision
                break
            steps += 1
            runs += mid not in cache
            if marks(mid)[g.name] == start[g.name]:
                x = mid
            else:
                y = mid
        tips.append(Tip(g.name, g.kind, x, y, start[g.name], end[g.name], runs))
    return tips


def _setting(raw: dict, key: str):
    """The current value of 'section.field' or '<group>.<field>' in a scenario's raw settings, or None."""
    section, _, name = key.partition(".")
    if section in ("run", "yuma"):
        return raw.get(section, {}).get(name)
    group = next((g for g in raw.get("group", []) if g.get("name") == section), None)
    return None if group is None else group.get(name)


def timeline(r: RunResult) -> dict:
    """Pay per epoch for every group: per miner for miner groups, per unit stake for validator groups."""
    if r.miner_history is None or r.validator_history is None:
        raise ValueError("this run keeps only the totals (a chain run), so it has no pay per epoch")
    miners: dict[str, list[float]] = {}
    validators: dict[str, list[float]] = {}
    for g in r.scenario.groups:
        if g.role == "miner":
            idx = [u for u, name in enumerate(r.miner_groups) if name == g.name]
            miners[g.name] = [round(float(x), 6) for x in r.miner_history[:, idx].mean(axis=1)]
        else:
            idx = [i for i, name in enumerate(r.validator_groups) if name == g.name]
            rate = (r.validator_history[:, idx] / r.validator_stake[idx]).mean(axis=1)
            validators[g.name] = [round(float(x), 9) for x in rate]
    return {"miners": miners, "validators": validators}


def format_table(vs: list[Verdict]) -> str:
    kw = max([15] + [len(v.kind) + 2 for v in vs])   # plug-in kinds ('file.py:Class') can be long
    head = f"{'group':<20}{'role':<11}{'kind':<{kw}}{'n':>3}{'share':>9}{'per':>9}  verdict"
    lines = [head, "-" * len(head)]
    for v in vs:
        mark = "benchmark" if v.profits is None else ("PROFITS" if v.profits else "contained")
        lines.append(f"{v.group:<20}{v.role:<11}{v.kind:<{kw}}{v.count:>3}{v.total:>9.3f}{v.per_neuron:>9.4f}  {mark}")
    found = [v for v in vs if v.profits]
    lines.append("")
    lines += [f"! {v.group} ({v.kind}) profits: {v.detail}" for v in found] or ["No attack profits in this scenario."]
    return "\n".join(lines)


def to_json(vs: list[Verdict], r: RunResult) -> dict:
    return {
        "scenario": r.scenario.path.name,
        "epochs": r.epochs,
        "seed": r.scenario.seed,
        "yuma": asdict(r.scenario.yuma),
        "verdicts": [asdict(v) for v in vs],
        "profiting": [v.group for v in vs if v.profits],
    }
