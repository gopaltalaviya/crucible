"""Reference Yuma model: hand-computed cases."""

import unittest

import numpy as np

from crucible.yuma import YumaParams, consensus, epoch, permitted_stake


class ConsensusTest(unittest.TestCase):
    def test_stake_weighted_median_at_kappa(self):
        stake = np.array([0.5, 0.3, 0.2])
        weights = np.array([[0.6], [0.2], [0.1]])
        # 0.6 is backed by 0.5 of stake: enough at kappa 0.5, not at 0.51.
        self.assertAlmostEqual(consensus(weights, stake, 0.5)[0], 0.6)
        self.assertAlmostEqual(consensus(weights, stake, 0.51)[0], 0.2)
        # Everyone backs at least 0.1.
        self.assertAlmostEqual(consensus(weights, stake, 1.0)[0], 0.1)

    def test_columns_are_independent(self):
        stake = np.array([0.6, 0.4])
        weights = np.array([[0.9, 0.1], [0.0, 1.0]])
        np.testing.assert_allclose(consensus(weights, stake, 0.5), [0.9, 0.1])

    def test_no_stake_gives_zero_consensus(self):
        np.testing.assert_allclose(consensus(np.ones((2, 3)), np.zeros(2), 0.5), 0.0)


class PermitTest(unittest.TestCase):
    def test_top_k_by_stake_then_normalised(self):
        s = permitted_stake(np.array([10.0, 30.0, 20.0, 0.0]), max_validators=2)
        np.testing.assert_allclose(s, [0.0, 0.6, 0.4, 0.0])

    def test_ties_keep_the_higher_uid_like_the_chain(self):
        s = permitted_stake(np.array([10.0, 10.0, 10.0]), max_validators=2)
        np.testing.assert_allclose(s, [0.0, 0.5, 0.5])

    def test_defaults_match_the_chain(self):
        p = YumaParams()
        self.assertAlmostEqual(p.kappa, 32767 / 65535)
        self.assertAlmostEqual(p.alpha, 0.1)
        self.assertEqual(p.max_validators, 128)

    def test_zero_stake_never_permitted(self):
        np.testing.assert_allclose(permitted_stake(np.zeros(3), 2), 0.0)


class EpochTest(unittest.TestCase):
    def setUp(self):
        # Two honest validators agree; a minority colluder (stake 0.3) backs miner 2.
        self.stake = np.array([40.0, 30.0, 30.0])
        self.weights = np.array([
            [0.5, 0.5, 0.0],
            [0.5, 0.5, 0.0],
            [0.0, 0.0, 1.0],
        ])

    def test_minority_collusion_is_clipped(self):
        out = epoch(self.weights, self.stake, None, YumaParams(kappa=0.5))
        # Consensus for miner 2 is 0: only 0.3 of stake backs it.
        self.assertAlmostEqual(out.consensus[2], 0.0)
        self.assertAlmostEqual(out.incentive[2], 0.0)
        np.testing.assert_allclose(out.incentive[:2], [0.5, 0.5])
        # The colluder's weights are all clipped away.
        self.assertAlmostEqual(out.validator_trust[2], 0.0)

    def test_majority_collusion_is_not_clipped(self):
        stake = np.array([20.0, 20.0, 60.0])
        out = epoch(self.weights, stake, None, YumaParams(kappa=0.5))
        self.assertGreater(out.incentive[2], 0.5)

    def test_shares_are_normalised(self):
        out = epoch(self.weights, self.stake, None, YumaParams())
        self.assertAlmostEqual(out.incentive.sum(), 1.0)
        self.assertAlmostEqual(out.dividends.sum(), 1.0)
        self.assertAlmostEqual(out.miner_emission.sum() + out.validator_emission.sum(), 1.0)
        self.assertAlmostEqual(out.miner_emission.sum(), 0.5)

    def test_colluder_earns_no_dividends_when_clipped(self):
        out = epoch(self.weights, self.stake, None, YumaParams(kappa=0.5))
        self.assertAlmostEqual(out.dividends[2], 0.0)
        np.testing.assert_allclose(out.dividends[:2], [4 / 7, 3 / 7])

    def test_bonds_ema(self):
        p = YumaParams(alpha=0.25, bonds_penalty=1.0)
        first = epoch(self.weights, self.stake, None, p)
        # First epoch starts from the instant bonds.
        np.testing.assert_allclose(first.bonds[:, 0], [4 / 7, 3 / 7, 0.0])
        # The chain renormalises bond columns after the EMA, so a cold start converges at once.
        second = epoch(self.weights, self.stake, np.zeros_like(first.bonds), p)
        np.testing.assert_allclose(second.bonds, first.bonds)

    def test_bond_columns_stay_normalised_when_a_column_loses_support(self):
        p = YumaParams(alpha=0.1)
        prev = np.array([[0.2, 0.5, 0.0], [0.2, 0.5, 0.0], [0.6, 0.0, 1.0]])
        out = epoch(self.weights, self.stake, prev, p)
        # Miner 2 has consensus 0, so its new bonds are 0; old bonds decay but stay a distribution.
        np.testing.assert_allclose(out.bonds[:, 2], [0.0, 0.0, 1.0])
        np.testing.assert_allclose(out.bonds[:, :2].sum(axis=0), [1.0, 1.0])

    def test_with_no_incentive_and_no_dividends_the_whole_emission_goes_to_stake(self):
        # subtensor run_epoch.rs: when incentive + dividends sum to 0, validator emission is the normalised stake.
        # Measured on a local chain: an epoch with no weights paid validators 14.68 / 29.34 / 43.98 of 88.0
        # for stake 1 : 2 : 3, and the miners nothing.
        out = epoch(np.zeros((3, 3)), self.stake, None, YumaParams())
        self.assertAlmostEqual(out.dividends.sum(), 0.0)
        np.testing.assert_allclose(out.validator_emission, [0.4, 0.3, 0.3])
        np.testing.assert_allclose(out.miner_emission, [0.0, 0.0, 0.0])

    def test_bonds_penalty_zero_uses_raw_weights(self):
        out = epoch(self.weights, self.stake, None, YumaParams(bonds_penalty=0.0))
        # Raw weights put the colluder's bond on miner 2.
        self.assertAlmostEqual(out.bonds[2, 2], 1.0)

    def test_rows_are_normalised(self):
        scaled = self.weights * np.array([[3.0], [7.0], [2.0]])
        a = epoch(self.weights, self.stake, None, YumaParams())
        b = epoch(scaled, self.stake, None, YumaParams())
        np.testing.assert_allclose(a.incentive, b.incentive)

    def test_rejects_bad_shapes_and_values(self):
        with self.assertRaises(ValueError):
            epoch(np.ones((2, 2)), np.ones(3), None, YumaParams())
        with self.assertRaises(ValueError):
            epoch(-np.ones((2, 2)), np.ones(2), None, YumaParams())
        with self.assertRaises(ValueError):
            YumaParams(kappa=1.5)


if __name__ == "__main__":
    unittest.main()
