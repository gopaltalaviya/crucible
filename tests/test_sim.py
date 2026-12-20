"""Scenarios end to end: attacks profit on a weak subnet and fail on a hardened one."""

import unittest
from pathlib import Path

import numpy as np

from crucible.report import verdicts
from crucible.scenario import ScenarioError, load_scenario, override
from crucible.sim import agent_rng, run

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
WEAK = EXAMPLES / "weak_subnet" / "scenario.toml"
STRONG = EXAMPLES / "hardened_subnet" / "scenario.toml"


def by_group(path, **changes):
    scenario = load_scenario(path)
    for key, value in changes.items():
        scenario = override(scenario, key.replace("__", "."), value)
    return {v.group: v for v in verdicts(run(scenario))}


class DeterminismTest(unittest.TestCase):
    def test_same_seed_same_result(self):
        a, b = run(load_scenario(WEAK)), run(load_scenario(WEAK))
        np.testing.assert_array_equal(a.miner_total, b.miner_total)
        np.testing.assert_array_equal(a.validator_total, b.validator_total)

    def test_other_seed_differs(self):
        a = run(load_scenario(WEAK))
        b = run(override(load_scenario(WEAK), "run.seed", 99))
        self.assertFalse(np.array_equal(a.miner_total, b.miner_total))

    def test_emission_is_conserved(self):
        r = run(load_scenario(WEAK))
        self.assertAlmostEqual(r.miner_total.sum() + r.validator_total.sum(), r.epochs, places=6)


class RandomStreamsTest(unittest.TestCase):
    def test_each_agent_has_its_own_stable_stream(self):
        a = agent_rng(7, "copycat", 0).random(3)
        np.testing.assert_array_equal(a, agent_rng(7, "copycat", 0).random(3))
        self.assertFalse(np.array_equal(a, agent_rng(7, "copycat", 1).random(3)))
        self.assertFalse(np.array_equal(a, agent_rng(7, "sybil-ring", 0).random(3)))
        self.assertFalse(np.array_equal(a, agent_rng(8, "copycat", 0).random(3)))

    def test_changing_one_group_leaves_the_others_draws_alone(self):
        # Paired comparison: adding junk miners must not change what the honest miners submit.
        base = load_scenario(WEAK)
        a, b = run(base), run(override(base, "junk-miners.count", 5))
        honest = [u for u, g in enumerate(a.miner_groups) if g == "honest-miners"]
        np.testing.assert_array_equal(a.first_outputs[honest], b.first_outputs[honest])


class BondsTest(unittest.TestCase):
    def test_bonds_carry_over_between_epochs(self):
        # With alpha = 1 bonds are rebuilt each epoch; with a slow EMA they remember the past,
        # which changes who earns dividends while weights move (the copier lags by one epoch).
        slow = run(override(load_scenario(WEAK), "yuma.alpha", 0.1))
        instant = run(override(load_scenario(WEAK), "yuma.alpha", 1.0))
        self.assertFalse(np.allclose(slow.validator_total, instant.validator_total))


class WeakSubnetTest(unittest.TestCase):
    """The weak scoring function rewards accuracy only, so copies pay."""

    def setUp(self):
        self.v = by_group(WEAK)

    def test_output_copier_profits(self):
        self.assertTrue(self.v["copycat"].profits, self.v["copycat"].detail)

    def test_sybil_group_profits(self):
        self.assertTrue(self.v["sybil-ring"].profits, self.v["sybil-ring"].detail)

    def test_score_is_in_the_benchmark_unit(self):
        # validators: dividends per unit stake; honest validators score their own benchmark
        hv = self.v["honest-validators"]
        self.assertAlmostEqual(hv.score, hv.benchmark, places=9)
        self.assertAlmostEqual(self.v["colluder"].score / hv.benchmark, 0.01, delta=0.02)
        # sybil ring: the ring's total against one worker's fair pay
        self.assertAlmostEqual(self.v["sybil-ring"].score, self.v["sybil-ring"].total)
        # other miners: per neuron against the honest median
        self.assertAlmostEqual(self.v["copycat"].score, self.v["copycat"].per_neuron)

    def test_honest_groups_are_the_benchmark(self):
        self.assertIsNone(self.v["honest-miners"].profits)
        self.assertIsNone(self.v["honest-validators"].profits)


class HardenedSubnetTest(unittest.TestCase):
    """Duplicate outputs score zero for everyone but the first submitter."""

    def setUp(self):
        self.v = by_group(STRONG)

    def test_output_copier_does_not_profit(self):
        self.assertFalse(self.v["copycat"].profits, self.v["copycat"].detail)

    def test_sybil_group_does_not_profit(self):
        self.assertFalse(self.v["sybil-ring"].profits, self.v["sybil-ring"].detail)


class CollusionTest(unittest.TestCase):
    def test_minority_colluder_is_clipped(self):
        v = by_group(WEAK)
        self.assertFalse(v["junk-miners"].profits, v["junk-miners"].detail)

    def test_majority_colluder_wins(self):
        # Honest and copier stake is 5000; a colluder with 5000 holds half, which meets kappa 0.5.
        v = by_group(WEAK, colluder__stake=5000)
        self.assertTrue(v["junk-miners"].profits, v["junk-miners"].detail)


    def test_non_evaluating_stake_is_not_honest_stake(self):
        # Honest evaluators hold 4000 of 9000 (44%), below kappa. The colluder (4000) is a
        # minority too, but a validator that does not evaluate (a weight copier or a lazy one)
        # adds its stake to the colluder's side of the median, so the junk miners get paid.
        for kind in ("weight_copier", "lazy"):
            v = by_group(WEAK, colluder__stake=4000, **{"copy-validator__kind": kind})
            self.assertTrue(v["junk-miners"].profits, (kind, v["junk-miners"].detail))
        honest = by_group(WEAK, colluder__stake=4000, **{"copy-validator__kind": "honest"})
        self.assertFalse(honest["junk-miners"].profits, honest["junk-miners"].detail)

    def test_the_threshold_is_kappa(self):
        # Colluder plus copier: 2900 + 1000 of 7900 is 49.4%, 3400 + 1000 of 8400 is 52.4%.
        self.assertFalse(by_group(WEAK, colluder__stake=2900)["junk-miners"].profits)
        self.assertTrue(by_group(WEAK, colluder__stake=3400)["junk-miners"].profits)


class ScenarioErrorsTest(unittest.TestCase):
    def test_unknown_kind(self):
        with self.assertRaisesRegex(ScenarioError, "unknown kind"):
            override(load_scenario(WEAK), "copycat.kind", "teleporter")

    def test_unknown_override_target(self):
        with self.assertRaisesRegex(ScenarioError, "no group"):
            override(load_scenario(WEAK), "nobody.stake", 1)

    def test_missing_file(self):
        with self.assertRaises(ScenarioError):
            load_scenario(EXAMPLES / "missing.toml")



class TimelineTest(unittest.TestCase):
    """Pay per epoch, so a report can show when an attack starts to pay."""

    @classmethod
    def setUpClass(cls):
        from crucible.scenario import load_scenario, override
        weak = Path(__file__).resolve().parent.parent / "examples" / "weak_subnet"
        cls.scenario = override(override(load_scenario(weak), "copy-validator.kind", "late_joiner"), "run.epochs", 20)
        cls.result = run(cls.scenario)

    def test_the_history_adds_up_to_the_totals(self):
        r = self.result
        self.assertEqual(r.miner_history.shape, (20, len(r.miner_groups)))
        self.assertEqual(r.validator_history.shape, (20, len(r.validator_groups)))
        np.testing.assert_allclose(r.miner_history.sum(axis=0), r.miner_total)
        np.testing.assert_allclose(r.validator_history.sum(axis=0), r.validator_total)

    def test_the_timeline_is_per_miner_and_per_unit_stake(self):
        from crucible.report import timeline
        r, t = self.result, timeline(self.result)
        self.assertEqual(set(t["miners"]) | set(t["validators"]), {g.name for g in self.scenario.groups})
        ring = [u for u, g in enumerate(r.miner_groups) if g == "sybil-ring"]
        np.testing.assert_allclose(t["miners"]["sybil-ring"], r.miner_history[:, ring].mean(axis=1), atol=1e-6)
        col = r.validator_groups.index("colluder")
        np.testing.assert_allclose(t["validators"]["colluder"], r.validator_history[:, col] / 1500, atol=1e-8)
        self.assertTrue(all(len(v) == 20 for part in t.values() for v in part.values()))

    def test_a_late_joiner_earns_nothing_until_it_joins(self):
        from crucible.report import timeline
        late = timeline(self.result)["validators"]["copy-validator"]
        self.assertEqual(late[:10], [0.0] * 10)
        self.assertGreater(late[11], 0.0)
        self.assertLess(late[11], late[19])


if __name__ == "__main__":
    unittest.main()
