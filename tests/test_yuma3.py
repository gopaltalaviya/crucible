"""Yuma 3 and liquid alpha, against values worked out by hand from subtensor's epoch."""
import math
import unittest
from dataclasses import replace

import numpy as np

from crucible.yuma import YumaParams, epoch

STAKE = np.array([3.0, 1.0])
FIRST = np.array([[1.0, 0.0], [0.5, 0.5]])     # consensus (1, 0): only the first miner is backed
SECOND = np.array([[1.0, 0.0], [1.0, 0.0]])


class Yuma3Test(unittest.TestCase):
    def test_bonds_are_each_validators_own_moving_average(self):
        params = YumaParams(version=3)
        one = epoch(FIRST, STAKE, None, params)
        # B = alpha * clipped weights, with no stake in it and no normalising.
        np.testing.assert_allclose(one.bonds, [[0.1, 0.0], [0.05, 0.0]], atol=1e-12)
        two = epoch(SECOND, STAKE, one.bonds, params)
        np.testing.assert_allclose(two.bonds, [[0.19, 0.0], [0.145, 0.0]], atol=1e-12)

    def test_dividends_are_stake_times_share_of_bonds(self):
        params = YumaParams(version=3)
        one = epoch(FIRST, STAKE, None, params)
        np.testing.assert_allclose(one.dividends, [6 / 7, 1 / 7], atol=1e-12)
        two = epoch(SECOND, STAKE, one.bonds, params)
        raw = np.array([0.75 * 0.19 / 0.335, 0.25 * 0.145 / 0.335])
        np.testing.assert_allclose(two.dividends, raw / raw.sum(), atol=1e-12)

    def test_it_differs_from_classic_yuma_once_weights_change(self):
        classic, three = YumaParams(), YumaParams(version=3)
        c = epoch(SECOND, STAKE, epoch(FIRST, STAKE, None, classic).bonds, classic)
        t = epoch(SECOND, STAKE, epoch(FIRST, STAKE, None, three).bonds, three)
        np.testing.assert_allclose(c.incentive, t.incentive, atol=1e-12)      # miners are paid the same
        np.testing.assert_allclose(c.dividends, [0.1 * 0.75 + 0.9 * 6 / 7, 0.1 * 0.25 + 0.9 / 7], atol=1e-12)
        self.assertGreater(t.dividends[1], c.dividends[1] + 0.04)             # the late validator catches up faster

    def test_a_validator_with_bonds_but_no_stake_earns_nothing(self):
        params = YumaParams(version=3)
        one = epoch(FIRST, STAKE, None, params)
        two = epoch(SECOND, np.array([3.0, 0.0]), one.bonds, params)
        np.testing.assert_allclose(two.dividends, [1.0, 0.0], atol=1e-12)

    def test_bonds_are_shared_out_per_miner_before_they_are_paid(self):
        # Two paid miners whose columns of bonds have different totals.
        w = np.array([[0.5, 0.5], [0.9, 0.1]])
        r = epoch(w, np.array([1.0, 1.0]), None, YumaParams(version=3, bonds_penalty=0.0, kappa=0.4))
        share = r.bonds / r.bonds.sum(axis=0)
        raw = 0.5 * (share @ r.incentive)
        np.testing.assert_allclose(r.dividends, raw / raw.sum(), atol=1e-12)
        self.assertGreater(abs(r.dividends[0] - (r.bonds @ r.incentive)[0] / (r.bonds @ r.incentive).sum()), 0.01)

    def test_classic_is_still_the_default(self):
        self.assertEqual(YumaParams().version, 2)
        np.testing.assert_allclose(epoch(FIRST, STAKE, None, YumaParams()).bonds[:, 0], [6 / 7, 1 / 7], atol=1e-12)

    def test_parameters_are_checked(self):
        for bad in (dict(version=1), dict(version=4), dict(liquid_alpha=True), dict(version=3, alpha_low=0.9, alpha_high=0.7),
                    dict(version=3, alpha_high=1.5), dict(version=3, alpha_steepness=float("nan"))):
            with self.assertRaises(ValueError, msg=bad):
                YumaParams(**bad)


def sigmoid_alpha(diff, low=0.7, high=0.9, steepness=1000):
    return low + (high - low) / (1 + math.exp(-steepness / 100 * (diff - 0.5)))


class LiquidAlphaTest(unittest.TestCase):
    PARAMS = YumaParams(version=3, liquid_alpha=True, bonds_penalty=0.0)   # bonds from raw weights, current consensus

    def test_each_bond_moves_at_its_own_rate(self):
        one = epoch(FIRST, STAKE, None, self.PARAMS)
        # Buying (weight above bond): the rate depends on how far the weight is above consensus (1, 0).
        expected = np.array([[sigmoid_alpha(0.0) * 1.0, 0.0],
                             [sigmoid_alpha(0.0) * 0.5, sigmoid_alpha(0.5) * 0.5]])
        np.testing.assert_allclose(one.bonds, expected, atol=1e-12)
        self.assertAlmostEqual(sigmoid_alpha(0.0), 0.7 + 0.2 / (1 + math.e ** 5))
        self.assertAlmostEqual(sigmoid_alpha(0.5), 0.8)

    def test_selling_uses_the_distance_from_bond_to_weight(self):
        one = epoch(FIRST, STAKE, None, self.PARAMS)
        lower = np.array([[1.0, 0.0], [0.9, 0.1]])                         # validator 1 moves away from miner 1
        two = epoch(lower, STAKE, one.bonds, self.PARAMS, prev_consensus=one.consensus)
        bond = one.bonds[1, 1]
        rate = sigmoid_alpha(bond - 0.1)
        self.assertAlmostEqual(two.bonds[1, 1], (1 - rate) * bond + rate * 0.1, places=12)

    def test_a_bond_without_a_weight_is_dropped_at_once(self):
        # The chain's sparse moving average only writes entries that have a weight this epoch.
        one = epoch(FIRST, STAKE, None, self.PARAMS)
        two = epoch(SECOND, STAKE, one.bonds, self.PARAMS, prev_consensus=one.consensus)
        self.assertGreater(one.bonds[1, 1], 0.3)
        self.assertEqual(two.bonds[1, 1], 0.0)
        fixed = YumaParams(version=3, bonds_penalty=0.0)
        kept = epoch(SECOND, STAKE, epoch(FIRST, STAKE, None, fixed).bonds, fixed)
        self.assertAlmostEqual(kept.bonds[1, 1], 0.9 * 0.05, places=12)   # without liquid alpha it decays

    def test_full_penalty_uses_the_previous_consensus(self):
        params = YumaParams(version=3, liquid_alpha=True)                  # bonds_penalty 1: the chain's "auto" picks previous
        one = epoch(FIRST, STAKE, None, params)
        split = np.array([[0.5, 0.5], [0.5, 0.5]])                         # now both miners have consensus 0.5
        two = epoch(split, STAKE, one.bonds, params, prev_consensus=one.consensus)
        # Miner 1: weight 0.5 against the previous consensus 0, so the distance is 0.5 and the rate 0.8.
        self.assertAlmostEqual(two.bonds[0, 1], 0.8 * 0.5, places=12)
        current = epoch(split, STAKE, one.bonds, params)                   # nothing stored yet: the current one is used
        self.assertAlmostEqual(current.bonds[0, 1], sigmoid_alpha(0.0) * 0.5, places=12)

    def test_selling_rate_grows_with_the_distance_to_fall(self):
        params = replace(self.PARAMS, alpha_low=0.1, alpha_high=0.9)
        w = np.array([[0.2, 0.8], [0.6, 0.4]])
        bonds = np.array([[0.2, 0.8], [0.9, 0.4]])                         # validator 1 holds more of miner 0 than it weights
        r = epoch(w, np.array([1.0, 1.0]), bonds, params)
        sell = 0.1 + 0.8 / (1 + math.exp(-10 * (0.3 - 0.5)))
        self.assertAlmostEqual(r.bonds[1, 0], (1 - sell) * 0.9 + sell * 0.6, places=12)
        np.testing.assert_allclose(r.bonds[0], w[0], atol=1e-12)           # a bond equal to its weight stays put

    def test_below_full_penalty_the_current_consensus_is_used(self):
        one = epoch(FIRST, STAKE, None, self.PARAMS)
        other = np.array([0.0, 1.0])                                       # a stored consensus that would change the rates
        with_stored = epoch(FIRST, STAKE, one.bonds * 0.5, self.PARAMS, prev_consensus=other)
        without = epoch(FIRST, STAKE, one.bonds * 0.5, self.PARAMS)
        np.testing.assert_allclose(with_stored.bonds, without.bonds, atol=1e-15)
        full = replace(self.PARAMS, bonds_penalty=1.0)
        self.assertFalse(np.allclose(epoch(FIRST, STAKE, one.bonds * 0.5, full, prev_consensus=other).bonds,
                                     epoch(FIRST, STAKE, one.bonds * 0.5, full).bonds))

    def test_a_stored_consensus_of_all_zeros_falls_back_to_the_fixed_rate(self):
        params = YumaParams(version=3, liquid_alpha=True)
        r = epoch(FIRST, STAKE, None, params, prev_consensus=np.zeros(2))
        np.testing.assert_allclose(r.bonds, [[0.1, 0.0], [0.05, 0.0]], atol=1e-12)

    def test_the_simulator_carries_consensus_from_one_epoch_to_the_next(self):
        from pathlib import Path
        from unittest import mock
        import crucible.sim as sim
        from crucible.scenario import load_scenario, override
        weak = Path(__file__).resolve().parent.parent / "examples" / "weak_subnet" / "scenario.toml"
        seen = []

        def spy(weights, stake, bonds, params, prev_consensus=None):
            result = epoch(weights, stake, bonds, params, prev_consensus=prev_consensus)
            seen.append((prev_consensus, result.consensus))
            return result
        with mock.patch.object(sim, "epoch", spy):
            sim.run(override(load_scenario(weak), "run.epochs", 3))
        self.assertIsNone(seen[0][0])
        np.testing.assert_array_equal(seen[1][0], seen[0][1])
        np.testing.assert_array_equal(seen[2][0], seen[1][1])

    def test_bonds_stay_between_zero_and_one(self):
        rng = np.random.default_rng(3)
        bonds, cons = None, None
        for _ in range(30):
            r = epoch(rng.random((4, 6)), rng.random(4) + 0.1, bonds, self.PARAMS, prev_consensus=cons)
            bonds, cons = r.bonds, r.consensus
            self.assertTrue(((bonds >= 0) & (bonds <= 1)).all())
            self.assertAlmostEqual(r.dividends.sum(), 1.0, places=9)


if __name__ == "__main__":
    unittest.main()
