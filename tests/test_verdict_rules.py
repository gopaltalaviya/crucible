"""Verdict rules that must not call a profitable attack "contained" (a false safe is the worst result)."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import numpy as np

from crucible.audit import HONEST, _worst, audit
from crucible.report import Verdict, verdicts
from crucible.scenario import build
from crucible.sim import run

WEAK_SCORING = Path(__file__).resolve().parent.parent / "examples" / "weak_subnet" / "scoring.py"

# Winner takes all, exact ties go to the lower uid: a common way to write a scoring function.
FIRST_WINS = '''import numpy as np


def score(outputs, order, truth):
    error = np.linalg.norm(outputs - truth, axis=1)
    out = np.zeros(len(outputs))
    out[int(np.argmin(error))] = 1.0
    return out
'''


WINNER = Path(__file__).resolve().parent.parent / "examples" / "winner_subnet" / "scoring.py"


def winner_run(func, groups, seed=7):
    raw = {"run": {"epochs": 40, "seed": seed, "scoring": f"scoring.py:{func}"},
           "yuma": {"kappa": 0.5, "alpha": 0.1}, "group": [dict(g) for g in HONEST] + groups}
    result = run(build(raw, WINNER.parent / "test.toml"))
    return result, {v.group: v for v in verdicts(result)}


def weak_run(groups, epochs=40, run_extra=None, **yuma):
    raw = {"run": {"epochs": epochs, "seed": 7, "scoring": "scoring.py:score", **(run_extra or {})},
           "yuma": {"kappa": 0.5, "alpha": 0.1, **yuma}, "group": [dict(g) for g in HONEST] + groups}
    return {v.group: v for v in verdicts(run(build(raw, WEAK_SCORING.parent / "test.toml")))}


class NearlyAllToOneWinner(unittest.TestCase):
    """The median honest miner earns next to nothing here, so it says nothing about what profit is."""

    COPY = [{"name": "copycat", "kind": "output_copier"}]
    NEAR = [{"name": "near", "kind": "noisy_copier", "noise": 0.02}]

    def test_crumbs_are_not_profit(self):
        ring = [{"name": "ring", "kind": "sybil", "count": 3, "quality": 0.6}]
        for name, groups in (("copycat", self.COPY), ("ring", ring)):
            for seed in (7, 8):
                with self.subTest(name, seed=seed):
                    r, v = winner_run("score_small_edge", groups, seed)
                    self.assertLess(v[name].total / r.miner_total.sum(), 0.001)
                    self.assertFalse(v[name].profits, v[name].detail)
        self.assertIn("too little to count", v["ring"].detail)

    def test_a_real_share_is_profit_and_has_a_benchmark_to_rank_it_by(self):
        for func, groups, name in (("score_no_edge", self.COPY, "copycat"), ("score_small_edge", self.NEAR, "near")):
            with self.subTest(func):
                r, v = winner_run(func, groups)
                self.assertGreater(v[name].total / r.miner_total.sum(), 0.2)
                self.assertTrue(v[name].profits, v[name].detail)
                whole = v["honest-miners"].total + v[name].total
                self.assertAlmostEqual(v[name].benchmark, whole / 8)   # what the 8 honest miners would average without it
                self.assertAlmostEqual(v[name].score, v[name].per_neuron)

    def test_splitting_the_pay_over_many_copies_does_not_hide_it(self):
        r, v = winner_run("score_no_edge", [{"name": "crowd", "kind": "output_copier", "count": 40}])
        self.assertGreater(v["crowd"].total / r.miner_total.sum(), 0.2)
        self.assertTrue(v["crowd"].profits, v["crowd"].detail)
        self.assertIn(f"{v['crowd'].score / v['crowd'].benchmark:.2f}x per miner", v["crowd"].detail)   # what it is scored on

    def test_a_crowd_does_not_pass_on_its_total_where_the_median_still_counts(self):
        r, _ = winner_run("score_no_edge", [{"name": "crowd", "kind": "output_copier", "count": 40}])
        pay = np.array([1.0] * 7 + [40.0] + [0.1] * 40)   # each of the crowd earns a tenth of the honest median
        v = {x.group: x for x in verdicts(replace(r, miner_total=pay))}
        self.assertFalse(v["crowd"].profits, v["crowd"].detail)
        self.assertIn("0.10x of benchmark, threshold 0.25x", v["crowd"].detail)   # the measure that decided


class VerdictRulesTest(unittest.TestCase):
    def test_a_copier_is_caught_whatever_its_uid(self):
        # the copier ties the miner it copies; listed after it, argmin always picks the original
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "first_wins.py"
            path.write_text(FIRST_WINS, encoding="utf-8")
            result = audit(f"{path}:score", epochs=20)
        self.assertIn("copycat", result.profiting)

    def test_a_late_joiner_is_judged_on_the_epochs_it_validated(self):
        # with alpha = 1 bonds form at once, so after joining it earns what honest validators earn
        late = {"name": "late", "kind": "late_joiner", "stake": 1000, "join": 10}
        v = weak_run([late], alpha=1.0)["late"]
        self.assertTrue(v.profits, v.detail)
        # sitting out the whole run earns nothing and is not profit
        self.assertFalse(weak_run([dict(late, join=40)], alpha=1.0)["late"].profits)

    def test_a_sybil_ring_below_the_honest_quality_range_is_caught(self):
        # two payouts for one worker of quality 0.05, below every honest miner (0.3 to 0.9)
        v = weak_run([{"name": "ring", "kind": "sybil", "count": 2, "quality": 0.05}])["ring"]
        self.assertTrue(v.profits, v.detail)

    def test_every_verdict_states_its_threshold(self):
        vs = weak_run([{"name": "copy", "kind": "weight_copier", "stake": 1000, "lag": 1},
                       {"name": "ring", "kind": "sybil", "count": 3, "quality": 0.6},
                       {"name": "cat", "kind": "output_copier"}])
        for name in ("copy", "ring", "cat"):
            self.assertIn("threshold", vs[name].detail, vs[name].detail)

    def test_a_verdict_near_its_threshold_is_marked_borderline(self):
        # classic Yuma, seed 7, 40 epochs: the weight copier keeps about 0.9 of honest dividends
        v = weak_run([{"name": "copy", "kind": "weight_copier", "stake": 1000, "lag": 1}], version=2)["copy"]
        self.assertIn("borderline", v.detail, v.detail)

    def test_a_late_joiner_is_caught_on_short_runs_and_with_heavy_stake(self):
        # while it sits out, honest validators split dividends among fewer: comparing it with their
        # whole-run rate under-measures it, most on short runs and when its stake is large
        for epochs, join, stake in ((20, 10, 1000), (40, 20, 1000), (40, 10, 4000)):
            with self.subTest(epochs=epochs, join=join, stake=stake):
                late = {"name": "late", "kind": "late_joiner", "stake": stake, "join": join}
                v = weak_run([late], epochs=epochs, alpha=1.0)["late"]
                self.assertTrue(v.profits, v.detail)
                # the score and benchmark shown are the ones the verdict was taken on
                self.assertGreaterEqual(v.score / v.benchmark, 0.9, v.detail)

    def test_a_low_quality_sybil_ring_is_caught_when_honest_qualities_cluster(self):
        # with reshuffling, honest mean qualities bunch together and their pay line is noisy:
        # extending it down to quality 0.05 must not credit one worker with more than honest pay
        v = weak_run([{"name": "ring", "kind": "sybil", "count": 3, "quality": 0.05}],
                     run_extra={"reshuffle_every": 5})["ring"]
        self.assertTrue(v.profits, v.detail)

    def test_the_worst_order_is_taken_per_group_not_per_position(self):
        def verdict(group, profits):
            return Verdict(group, "miner", "output_copier", 1, 1.0, 1.0, 1.0, profits, "d", 1.0)
        first = [verdict("a", False), verdict("b", False)]
        second = [verdict("b", True), verdict("a", False)]   # the same groups, listed in another order
        worst = {v.group: v.profits for v in _worst([first, second])}
        self.assertEqual(worst, {"a": False, "b": True})


    def test_a_ring_of_one_needs_no_second_run(self):
        from unittest import mock
        with mock.patch("crucible.report._alone", side_effect=AssertionError("re-ran a ring of one")):
            v = weak_run([{"name": "ring", "kind": "sybil", "count": 1, "quality": 0.6}])["ring"]
        self.assertFalse(v.profits, v.detail)


if __name__ == "__main__":
    unittest.main()
