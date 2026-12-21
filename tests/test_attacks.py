"""The near-duplicate copier and the self-dealing validator."""

import tempfile
import unittest
from pathlib import Path

import numpy as np

from crucible.report import verdicts
from crucible.scenario import load_scenario, override
from crucible.sim import run

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
WEAK = EXAMPLES / "weak_subnet" / "scenario.toml"
NEAR = EXAMPLES / "near_copy_subnet" / "scenario.toml"


def by_group(path, **changes):
    scenario = load_scenario(path)
    for key, value in changes.items():
        scenario = override(scenario, key.replace("__", "."), value)
    return {v.group: v for v in verdicts(run(scenario))}


class NoisyCopierTest(unittest.TestCase):
    def test_exact_duplicate_check_does_not_stop_a_near_copy(self):
        v = by_group(NEAR)
        self.assertTrue(v["paraphraser"].profits, v["paraphraser"].detail)

    def test_the_same_check_still_stops_an_exact_copy(self):
        v = by_group(NEAR, paraphraser__kind="output_copier")
        self.assertFalse(v["paraphraser"].profits, v["paraphraser"].detail)

    def test_a_distance_check_stops_the_near_copy(self):
        v = by_group(NEAR, run__scoring="scoring.py:score_near")
        self.assertFalse(v["paraphraser"].profits, v["paraphraser"].detail)

    def test_the_distance_check_leaves_honest_miners_paid(self):
        exact, near = by_group(NEAR), by_group(NEAR, run__scoring="scoring.py:score_near")
        self.assertGreater(near["honest-miners"].total, exact["honest-miners"].total)

    def test_the_copy_is_close_but_not_equal(self):
        r = run(load_scenario(NEAR))
        copier = r.miner_groups.index("paraphraser")
        gaps = np.linalg.norm(r.first_outputs - r.first_outputs[copier], axis=1)
        gaps[copier] = np.inf
        self.assertGreater(gaps.min(), 0.0)
        self.assertLess(gaps.min() / np.sqrt(r.scenario.dim), 0.05)


class SelfDealerTest(unittest.TestCase):
    """A validator that scores honestly but multiplies the weight of its own miners."""

    def dealer(self, stake):
        return by_group(WEAK, colluder__kind="self_dealer", colluder__boost=20, colluder__stake=stake)["colluder"]

    def test_minority_self_dealer_is_clipped(self):
        v = self.dealer(1500)
        self.assertFalse(v.profits, v.detail)

    def test_majority_self_dealer_pays_its_miners(self):
        v = self.dealer(6000)
        self.assertTrue(v.profits, v.detail)
        self.assertGreater(v.score, 1.1 * v.benchmark)

    def test_the_benchmark_is_the_same_run_scored_honestly(self):
        v = self.dealer(6000)
        honest = run(override(override(load_scenario(WEAK), "colluder.stake", 6000), "colluder.kind", "honest"))
        partners = [u for u, g in enumerate(honest.miner_groups) if g == "junk-miners"]
        self.assertAlmostEqual(v.benchmark, float(honest.miner_total[partners].sum()), places=9)

    def test_no_boost_means_no_gain(self):
        v = by_group(WEAK, colluder__kind="self_dealer", colluder__boost=1, colluder__stake=6000)["colluder"]
        self.assertFalse(v.profits, v.detail)
        self.assertAlmostEqual(v.score, v.benchmark, places=9)



class LateJoinerTest(unittest.TestCase):
    """A validator that sits out the first epochs, then validates honestly."""

    def late(self, join, epochs=40, **more):
        return by_group(WEAK, **{"copy-validator__kind": "late_joiner", "copy-validator__join": join}, run__epochs=epochs,
                        **{k.replace("copy_validator", "copy-validator"): v for k, v in more.items()})

    def test_it_earns_nothing_while_it_sits_out(self):
        self.assertEqual(self.late(join=5, epochs=5)["copy-validator"].total, 0.0)

    def test_joining_at_once_is_honest_validation(self):
        honest = by_group(WEAK, **{"copy-validator__kind": "honest"}, run__epochs=40)
        v = self.late(join=0)
        self.assertAlmostEqual(v["copy-validator"].total, honest["copy-validator"].total, places=12)

    def test_joining_at_once_is_not_called_an_attack(self):
        v = self.late(join=0)["copy-validator"]
        self.assertFalse(v.profits)   # it sat out nothing, so keeping honest pay is not a gain
        self.assertIn("sat out no epochs", v.detail)
        self.assertTrue(self.late(join=1, epochs=200)["copy-validator"].profits)   # one epoch out still counts

    def test_sitting_out_costs_at_least_the_epochs_missed(self):
        full, late = self.late(join=0)["copy-validator"], self.late(join=10)["copy-validator"]
        self.assertLess(late.total, full.total * 31 / 40)

    def test_it_is_judged_against_validators_that_worked_all_along(self):
        self.assertFalse(self.late(join=20)["copy-validator"].profits)
        self.assertTrue(self.late(join=1, epochs=200)["copy-validator"].profits)

    def test_how_long_the_penalty_lasts_depends_on_the_bond_rule(self):
        # Pay in the epochs after joining, as a share of what the same validator earns when it never sat out.
        def recovery(**yuma):
            late, full = self.late(join=10, epochs=14, **yuma), self.late(join=0, epochs=14, **yuma)
            before = self.late(join=0, epochs=10, **yuma)
            return late["copy-validator"].total / (full["copy-validator"].total - before["copy-validator"].total)
        classic, three = recovery(), recovery(yuma__version=3)
        self.assertLess(classic, 0.75)        # classic Yuma: bonds are a slow moving average shared by column
        self.assertGreater(three, classic)


class ScenarioPathTest(unittest.TestCase):
    def test_a_folder_loads_the_scenario_inside_it(self):
        self.assertEqual(load_scenario(WEAK.parent).path, WEAK)

    def test_a_folder_without_a_scenario_is_a_clear_error(self):
        from crucible.scenario import ScenarioError
        with self.assertRaisesRegex(ScenarioError, "scenario not found"):
            load_scenario(EXAMPLES)

    def test_a_file_that_is_not_text_is_a_clear_error(self):
        from crucible.scenario import ScenarioError
        with tempfile.TemporaryDirectory() as folder:
            bad = Path(folder) / "scenario.toml"
            bad.write_bytes(b"\xff\xfe\x00bad")
            with self.assertRaisesRegex(ScenarioError, "cannot read"):
                load_scenario(bad)
    def test_a_read_error_names_the_file_but_not_its_folder(self):
        from unittest import mock
        from crucible.scenario import ScenarioError
        with mock.patch("pathlib.Path.read_text", side_effect=PermissionError(13, "Permission denied", str(WEAK))):
            with self.assertRaises(ScenarioError) as caught:
                load_scenario(WEAK)
        self.assertIn("cannot read scenario.toml: Permission denied", str(caught.exception))
        self.assertNotIn(WEAK.parent.name, str(caught.exception))

    def test_a_scoring_file_that_is_not_python_is_a_clear_error(self):
        from crucible.scenario import ScenarioError
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder)
            (target / "score.txt").write_text((WEAK.parent / "scoring.py").read_text(encoding="utf-8"), encoding="utf-8")
            text = WEAK.read_text(encoding="utf-8")
            self.assertEqual(text.count('scoring = "scoring.py:score"'), 1)
            (target / "scenario.toml").write_text(text.replace('"scoring.py:score"', '"score.txt:score"'), encoding="utf-8")
            with self.assertRaisesRegex(ScenarioError, r"scoring file must be a \.py file, got score\.txt"):
                load_scenario(target / "scenario.toml")

    def test_no_dividends_for_honest_validators_is_an_error_not_a_verdict(self):
        from crucible.scenario import ScenarioError, override_all
        s = override_all(load_scenario(WEAK), {"yuma.max_validators": 1, "colluder.stake": 1_000_000})
        r = run(s)
        honest = [i for i, g in enumerate(r.validator_groups) if g == "honest-validators"]
        self.assertEqual(float(r.validator_total[honest].sum()), 0.0)   # only the colluder holds a permit
        with self.assertRaisesRegex(ScenarioError, "honest validators earned no dividends"):
            verdicts(r)

    def test_a_sybil_ring_is_measured_against_its_worker_registered_once(self):
        from crucible.scenario import override, override_all
        scenario = override_all(load_scenario(WEAK), {"honest-miners.quality": 0.6, "sybil-ring.quality": 0.6})
        alone = run(override(scenario, "sybil-ring.count", 1))
        expected = float(sum(p for p, g in zip(alone.miner_total, alone.miner_groups, strict=True) if g == "sybil-ring"))
        sybil = next(v for v in verdicts(run(scenario)) if v.group == "sybil-ring")
        self.assertAlmostEqual(sybil.benchmark, expected, places=12)

    def test_several_settings_are_applied_together(self):
        from crucible.scenario import override_all
        base = load_scenario(WEAK)
        s = override_all(base, {"yuma.liquid_alpha": True, "yuma.version": 3, "colluder.stake": 2000})
        self.assertEqual((s.yuma.version, s.yuma.liquid_alpha), (3, True))
        self.assertEqual(next(g.stake for g in s.groups if g.name == "colluder"), 2000)
        self.assertNotIn("version", base.raw["yuma"])   # the scenario it was made from is left alone
        self.assertEqual(next(g["stake"] for g in base.raw["group"] if g["name"] == "colluder"), 1500)


if __name__ == "__main__":
    unittest.main()
