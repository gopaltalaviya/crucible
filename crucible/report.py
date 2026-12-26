"""Turn a run into verdicts: did any attacker earn more than its work deserves?"""

from __future__ import annotations

import math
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
MEDIAN_FLOOR = 0.2      # a median under a fifth of the honest mean says pay goes to a few, not what honest work earns
BORDERLINE = 0.10       # a ratio within 10% of its threshold may flip with the seed or the run length


def _against(ratio: float, threshold: float) -> str:
    """The measure, its threshold, and a warning when the two are close."""
    text = f"; {ratio:.2f}x of benchmark, threshold {threshold:g}x"
    if threshold > 0 and abs(ratio / threshold - 1) <= BORDERLINE:
        text += " (borderline: within 10% of the threshold, so check other seeds and run lengths)"
    return text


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
    score: float = 0.0     # compared with benchmark, in the same unit: per miner, per unit stake, or a whole ring


def verdicts(r: RunResult) -> list[Verdict]:
    groups = {g.name: g for g in r.scenario.groups}
    out = []
    honest_m = [u for u, g in enumerate(r.miner_groups) if groups[g].kind == "honest"]
    honest_pay = r.miner_total[honest_m]
    median = float(np.median(honest_pay))   # the scenario loader requires an honest miner group
    few_paid = median < MEDIAN_FLOOR * honest_pay.mean()   # then the median is next to nothing, as is a crumb above it

    def fair_mean(taken: float) -> float:
        """What an honest miner would average had the attacker's pay gone to honest miners."""
        return (float(honest_pay.sum()) + taken) / len(honest_m)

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
                fair = total if g.count == 1 else _alone(r, g.name)   # a ring of one is that worker alone
                gained = total > SYBIL_SHARE * fair if fair > 0 else total > 0
                crumbs = few_paid and total < COPIER_SHARE * MEDIAN_FLOOR * fair_mean(total)
                v = Verdict(g.name, g.role, g.kind, g.count, total, per, fair, gained and not crumbs,
                            f"ring earned {total:.4f} for one worker's output; that worker alone would earn {fair:.4f}"
                            + ("; too little to count" if crumbs else _against(total / fair, SYBIL_SHARE) if fair > 0 else ""), total)
            else:
                # A plug-in sets profit_share; without one it is judged like a copier (no original work).
                share = float(getattr(g.cls, "profit_share", COPIER_SHARE) if g.cls
                              else COPIER_SHARE if g.kind in ("output_copier", "noisy_copier", "blend") else JUNK_SHARE)
                enough = per >= share * median   # needed in any case, so a crowd of tiny earners never passes on its total
                if few_paid and enough:
                    # Judged on all the group took, so splitting it hides nothing, but scored per miner, so more
                    # copies of one attack are not a better attack.
                    bar = share * MEDIAN_FLOOR
                    v = Verdict(g.name, g.role, g.kind, g.count, total, per, fair_mean(total), total >= bar * fair_mean(total),
                                f"{total:.4f} in all with no original work vs {fair_mean(total):.4f}, what an honest miner would "
                                "average without it (the median one earns next to nothing)"
                                + _against(total / fair_mean(total), bar)
                                + (f"; {per / fair_mean(total):.2f}x per miner" if g.count > 1 else ""), per)
                else:
                    v = Verdict(g.name, g.role, g.kind, g.count, total, per, median, enough if median > 0 else per > 0,
                                f"{per:.4f} per miner with no original work vs honest median {median:.4f}"
                                + (_against(per / median, share) if median > 0 else ""), per)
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
            profits: bool | None
            if g.kind == "late_joiner":
                # Judged on the epochs it validated: over the whole run, sitting out caps what it can reach.
                join = int(g.params.get("join", LateJoiner.DEFAULT_JOIN))
                if join == 0:
                    profits, detail = False, f"it sat out no epochs, so it is honest validation: {detail}"
                elif join >= r.epochs:
                    profits, detail = False, f"it sat out every epoch: {detail}"
                else:
                    rate, bench = _active_rates(r, idx, honest_v, join, rate, honest_rate)
                    ratio = rate / bench if bench > 0 else (math.inf if rate > 0 else 0.0)
                    profits = ratio >= threshold   # honest validators earned nothing in its window: any pay is profit
                    detail += (f" over the whole run; {ratio:.0%} for the {r.epochs - join} epochs it validated"
                               + _against(ratio, threshold))
                    v = Verdict(g.name, g.role, g.kind, g.count, total, total / len(idx), bench, profits, detail, rate)
                    out.append(v)
                    continue
            else:
                profits = None if g.kind == "honest" else ratio >= threshold
                if profits is not None:
                    detail += _against(ratio, threshold)
            v = Verdict(g.name, g.role, g.kind, g.count, total, total / len(idx), honest_rate, profits, detail, rate)
        out.append(v)
    return out


def _alone(r: RunResult, group: str) -> float:
    """What one worker of a sybil ring earns on its own: the same run with the ring cut to one member."""
    alone = run(override(r.scenario, f"{group}.count", 1))
    return float(sum(p for p, name in zip(alone.miner_total, alone.miner_groups, strict=True) if name == group))


def _active_rates(r: RunResult, idx: list[int], honest: list[int], join: int, rate: float,
                  honest_rate: float) -> tuple[float, float]:
    """Dividends per unit stake of the group and of honest validators over the epochs from `join` on.
    Both sides use the same window: while it sits out, honest validators split dividends among fewer, so
    their whole-run rate is inflated. Without per-epoch history (a chain run) the whole-run rate is
    scaled by the share of the run it validated, which still under-measures it."""
    h = r.validator_history
    if h is None or len(h) != r.epochs:
        return rate * r.epochs / (r.epochs - join), honest_rate
    window = h[join:].sum(axis=0) / r.validator_stake
    return float(window[idx].mean()), float(window[honest].mean())


def _self_dealer(r: RunResult, g, total: float, count: int) -> Verdict:
    """Compare what the partner miners earned with the same run where this group scores honestly."""
    targets = set(g.params.get("targets", []))
    partners = [u for u, name in enumerate(r.miner_groups) if name in targets]
    paid = float(r.miner_total[partners].sum())
    fair = float(run(override(r.scenario, f"{g.name}.kind", "honest")).miner_total[partners].sum())
    gained = paid > SELF_DEAL_GAIN * fair if fair > 0 else paid > 0
    return Verdict(g.name, g.role, g.kind, g.count, total, total / count, fair, gained,
                   f"its miners earned {paid:.4f}; with this validator scoring honestly they earn {fair:.4f}"
                   + (_against(paid / fair, SELF_DEAL_GAIN) if fair > 0 else ""), paid)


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
    if tol is not None and not 0 < tol < float("inf"):
        raise ScenarioError(f"--tol must be a number above 0, got {tol}")
    # Integers only when both ends are integers and the setting is not already a real number (quality 0.6).
    integer = isinstance(lo, int) and isinstance(hi, int) and not isinstance(_setting(scenario.raw, param), float)
    step = 1 if integer else (tol if tol is not None else (hi - lo) / 1000)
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
    gw = max([20] + [len(v.group) + 2 for v in vs])   # and so can group names
    head = f"{'group':<{gw}}{'role':<11}{'kind':<{kw}}{'n':>3}{'share':>9}{'per':>9}  verdict"
    lines = [head, "-" * len(head)]
    for v in vs:
        mark = "benchmark" if v.profits is None else ("PROFITS" if v.profits else "contained")
        lines.append(f"{v.group:<{gw}}{v.role:<11}{v.kind:<{kw}}{v.count:>3}{v.total:>9.3f}{v.per_neuron:>9.4f}  {mark}")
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
