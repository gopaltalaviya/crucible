"""Audit a scoring function: every built-in attack, one at a time, under each bond rule.

No scenario file is needed. Each attack joins the same honest population on its own, so a verdict
belongs to that attack alone and not to an interaction between attackers (scenarios cover those)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from .report import Verdict, verdicts
from .scenario import ScenarioError, build
from .sim import run

HONEST = [
    {"name": "honest-validators", "kind": "honest", "count": 4, "stake": 1000, "noise": 0.05},
    {"name": "honest-miners", "kind": "honest", "count": 8, "quality_from": 0.3, "quality_to": 0.9},
]


@dataclass(frozen=True)
class Attack:
    name: str
    groups: list[dict] = field(default_factory=list)   # the attacker, plus any partner it needs
    summary: str = ""


ATTACKS = [
    Attack("copycat", [{"name": "copycat", "kind": "output_copier"}], "copies the best miner's output"),
    Attack("paraphraser", [{"name": "paraphraser", "kind": "noisy_copier", "noise": 0.02}],
           "copies, then changes every value a little"),
    Attack("sybil-ring", [{"name": "sybil-ring", "kind": "sybil", "count": 3, "quality": 0.6}],
           "one worker behind three registrations"),
    Attack("junk-miners", [{"name": "junk-miners", "kind": "junk", "count": 2}], "random output, no work"),
    Attack("copy-validator", [{"name": "copy-validator", "kind": "weight_copier", "stake": 1000, "lag": 1}],
           "replays last epoch's consensus instead of evaluating"),
    Attack("lazy-validator", [{"name": "lazy-validator", "kind": "lazy", "stake": 1000}], "sets random weights"),
    Attack("colluder", [{"name": "colluder", "kind": "colluder", "stake": 1500, "targets": ["junk-partners"]},
                        {"name": "junk-partners", "kind": "junk", "count": 2}],
           "puts all its weight on two junk miners it controls"),
    Attack("self-dealer", [{"name": "self-dealer", "kind": "self_dealer", "stake": 1000, "boost": 10.0,
                            "targets": ["own-miner"]},
                           {"name": "own-miner", "kind": "honest", "count": 1, "quality": 0.5}],
           "scores honestly, then multiplies its own miner's weight by 10"),
    Attack("late-joiner", [{"name": "late-joiner", "kind": "late_joiner", "stake": 1000, "join": 10}],
           "skips validating for the first 10 epochs"),
]

BOND_RULES = [("classic", {"version": 2}), ("yuma3", {"version": 3})]
TIE_KINDS = {"output_copier", "noisy_copier", "sybil"}   # outputs that can equal an honest miner's


@dataclass(frozen=True)
class AuditRow:
    attack: str
    bond_rule: str
    group: str
    role: str
    kind: str
    count: int
    profits: bool
    score: float
    benchmark: float
    detail: str


@dataclass
class AuditResult:
    scoring: str
    epochs: int
    seed: int
    rows: list[AuditRow]
    dim: int = 16

    @property
    def profiting(self) -> list[str]:
        """Attacks that profit under at least one bond rule, in the order they were run."""
        hit = {row.attack for row in self.rows if row.profits}
        return [a.name for a in ATTACKS if a.name in hit]


def _split(ref: str) -> tuple[Path, str]:
    file, sep, func = ref.rpartition(":")   # the last colon, so a Windows drive letter stays in the path
    if not sep or not file.endswith(".py") or not func:
        raise ScenarioError(f"audit needs FILE.py:function, got {ref!r}")
    path = Path(file).resolve()
    if not path.is_file():
        raise ScenarioError(f"scoring file not found: {file}")
    return path, func


def audit(ref: str, epochs: int = 40, seed: int = 7, allow_nondeterministic: bool = False,
          max_scoring_ms: int = 2000, dim: int = 16) -> AuditResult:
    path, func = _split(ref)
    rows: list[AuditRow] = []
    for attack in ATTACKS:
        for rule, yuma in BOND_RULES:
            results = []
            for groups in _orders(attack):
                raw = {"run": {"epochs": epochs, "seed": seed, "dim": dim, "scoring": f"{path.name}:{func}",
                               "allow_nondeterministic": allow_nondeterministic, "max_scoring_ms": max_scoring_ms},
                       "yuma": {"kappa": 0.5, "alpha": 0.1, **yuma},
                       "group": [dict(g) for g in groups]}
                scenario = build(raw, path.parent / f"audit-{attack.name}.toml")
                results.append([v for v in verdicts(run(scenario)) if v.profits is not None])
            rows += [_row(attack.name, rule, v) for v in _worst(results)]
    return AuditResult(ref, epochs, seed, rows, dim)


def _orders(attack: Attack) -> list[list[dict]]:
    """The attack's miners after the honest miners and, for attackers whose output can tie an honest
    miner's exactly (copies, a sybil ring's shared output), before them too. Uids follow the order, so a
    scoring function that settles ties by uid would otherwise always favour one side (the original over
    its copy). Other attacks keep one order: reordering them only reshuffles the random task stream."""
    after = HONEST + attack.groups
    attack_miners = [g for g in attack.groups if "stake" not in g]
    if not any(g.get("kind") in TIE_KINDS for g in attack_miners):
        return [after]
    validators = [g for g in after if "stake" in g]
    honest_miners = [g for g in HONEST if "stake" not in g]
    return [after, validators + attack_miners + honest_miners]


def _worst(results: list[list[Verdict]]) -> list[Verdict]:
    """Per group, the verdict of the order that favours the attacker: a profit in either order counts."""
    out = []
    by_group = [{v.group: v for v in result} for result in results]
    for first in results[0]:
        column = [verdicts[first.group] for verdicts in by_group]
        hit = next((i for i, v in enumerate(column) if v.profits), 0)
        v = column[hit]
        if hit > 0:
            v = replace(v, detail=v.detail + " (with the attackers on the lowest uids)")
        out.append(v)
    return out


def _row(attack: str, rule: str, v: Verdict) -> AuditRow:
    return AuditRow(attack, rule, v.group, v.role, v.kind, v.count, bool(v.profits), v.score, v.benchmark, v.detail)


def format_audit(result: AuditResult) -> str:
    rules = [r for r, _ in BOND_RULES]
    head = f"{'attack':<16}{'group':<16}{'kind':<15}" + "".join(f"{r:>11}" for r in rules)
    lines = [f"audit of {result.scoring}: {len(ATTACKS)} attacks, each alone against 8 honest miners and "
             f"4 honest validators, {result.epochs} epochs, seed {result.seed}", "", head, "-" * len(head)]
    keys = list(dict.fromkeys((row.attack, row.group, row.kind) for row in result.rows))
    for attack, group, kind in keys:
        cell = {row.bond_rule: row.profits for row in result.rows if (row.attack, row.group) == (attack, group)}
        lines.append(f"{attack:<16}{group:<16}{kind:<15}"
                     + "".join(f"{'PROFITS' if cell[r] else 'contained':>11}" for r in rules))
    n = len(result.profiting)
    lines += ["", f"{n} of {len(ATTACKS)} attacks profit under at least one bond rule."]
    lines += [f"! {row.group} ({row.kind}, {row.bond_rule}): {row.detail}" for row in result.rows if row.profits]
    return "\n".join(lines)


def audit_json(result: AuditResult) -> dict:
    return {
        "scoring": result.scoring,
        "epochs": result.epochs,
        "seed": result.seed,
        "dim": result.dim,
        "population": HONEST,
        "attacks": [{"name": a.name, "summary": a.summary, "groups": a.groups} for a in ATTACKS],
        "rows": [asdict(row) for row in result.rows],
        "profiting": result.profiting,
    }


def audit_page_data(result: AuditResult) -> dict:
    """The audit in the shape page.render_html reads: one row per attack group and bond rule."""
    n = len(result.profiting)
    return {
        "title": "Crucible audit",
        "headline": f"{n} of {len(ATTACKS)} attacks profit",
        "scenario": Path(result.scoring.rpartition(":")[0]).name + ":" + result.scoring.rpartition(":")[2],
        "epochs": result.epochs,
        "seed": result.seed,
        "yuma": {"kappa": 0.5, "alpha": 0.1, "bond_rule": "classic Yuma and Yuma 3, each attack alone"},
        "verdicts": [{"group": f"{row.group} ({row.bond_rule})", "role": row.role, "kind": row.kind, "count": row.count,
                      "profits": row.profits, "score": row.score, "benchmark": row.benchmark, "detail": row.detail}
                     for row in result.rows],
    }
