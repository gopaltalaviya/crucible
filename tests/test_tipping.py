"""crucible tipping: bisect one setting to the exact value where an attack starts (or stops) paying."""

import contextlib
import io
import unittest
from pathlib import Path

from crucible.cli import main
from crucible.report import tipping, verdicts
from crucible.scenario import ScenarioError, load_scenario, override
from crucible.sim import run

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
WEAK = EXAMPLES / "weak_subnet" / "scenario.toml"
NEAR = EXAMPLES / "near_copy_subnet" / "scenario.toml"


def call(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main([str(a) for a in argv])
    return code, out.getvalue(), err.getvalue()


def profits(scenario, param, value, group):
    return next(v.profits for v in verdicts(run(override(scenario, param, value))) if v.group == group)


class TippingTest(unittest.TestCase):
    def test_integer_setting_is_bisected_to_neighbouring_values(self):
        s = load_scenario(WEAK)
        tips = {t.group: t for t in tipping(s, "colluder.stake", 2900, 3400)}
        junk = tips["junk-miners"]
        self.assertEqual(junk.above - junk.below, 1)
        self.assertTrue(2900 <= junk.below < junk.above <= 3400)
        # the two neighbours really do give different verdicts, as reported
        self.assertEqual(profits(s, "colluder.stake", junk.below, "junk-miners"), junk.at_below)
        self.assertEqual(profits(s, "colluder.stake", junk.above, "junk-miners"), junk.at_above)
        self.assertNotEqual(junk.at_below, junk.at_above)
        self.assertLessEqual(junk.runs, 12)

    def test_real_setting_is_bisected_to_the_tolerance(self):
        s = override(load_scenario(NEAR), "run.scoring", "scoring.py:score_near")
        tip = next(t for t in tipping(s, "paraphraser.noise", 0.01, 0.1, tol=0.001) if t.group == "paraphraser")
        self.assertTrue(0.04 <= tip.below < tip.above <= 0.06, tip)   # the README's sweep brackets it here
        self.assertLessEqual(tip.above - tip.below, 0.001)
        self.assertFalse(tip.at_below)
        self.assertTrue(tip.at_above)

    def test_groups_whose_verdict_does_not_change_are_not_reported(self):
        s = load_scenario(WEAK)
        reported = {t.group for t in tipping(s, "colluder.stake", 2900, 3400)}
        low, high = (verdicts(run(override(s, "colluder.stake", x))) for x in (2900, 3400))
        for a, b in zip(low, high, strict=True):
            if a.profits is not None:
                self.assertEqual(a.group in reported, a.profits != b.profits, a.group)
        self.assertNotIn("sybil-ring", reported)

    def test_bad_ranges_are_refused(self):
        s = load_scenario(WEAK)
        for lo, hi, pattern in ((3400, 2900, "--from must be below --to"), (1, "x", "numbers")):
            with self.subTest(lo=lo, hi=hi), self.assertRaisesRegex(ScenarioError, pattern):
                tipping(s, "colluder.stake", lo, hi)


class TippingCliTest(unittest.TestCase):
    def test_prints_each_flip_point(self):
        code, out, _ = call("tipping", WEAK, "--param", "colluder.stake", "--from", "2900", "--to", "3400")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"junk-miners: contained at colluder.stake = \d+, PROFITS from \d+")

    def test_reports_one_total_of_runs_not_a_count_per_group(self):
        # Groups share cached runs, so a per-group count read "(0 runs)" for a flip found for free.
        _, out, _ = call("tipping", WEAK, "--param", "colluder.stake", "--from", "2900", "--to", "3400")
        s = load_scenario(WEAK)
        tips = tipping(s, "colluder.stake", 2900, 3400)
        self.assertNotRegex(out, r"\(\d+ runs\)")
        self.assertIn(f"{2 + sum(t.runs for t in tips)} runs in all.", out)

    def test_says_so_when_nothing_flips(self):
        code, out, _ = call("tipping", WEAK, "--param", "colluder.stake", "--from", "1000", "--to", "1200")
        self.assertEqual(code, 0)
        self.assertIn("Same verdicts at both ends (colluder.stake = 1000 and 1200)", out)


if __name__ == "__main__":
    unittest.main()
