import unittest

from crucible.subnet.score import Ledger, finding_key, weights


class KeyTest(unittest.TestCase):
    def test_key_ignores_names_counts_and_padding(self):
        a = finding_key("t@1", ["colluder", "junk"], "colluder")
        b = finding_key("t@1", ["junk", "colluder"], "colluder")
        self.assertEqual(a, b)
        self.assertNotEqual(a, finding_key("t@2", ["colluder", "junk"], "colluder"))
        self.assertNotEqual(a, finding_key("t@1", ["colluder", "junk"], "junk"))


class LedgerTest(unittest.TestCase):
    def test_first_finder_gets_full_severity(self):
        led = Ledger()
        self.assertEqual(led.credit("k", "alice", 2.0, block=10), 2.0)

    def test_copier_of_same_key_gets_nothing(self):
        led = Ledger()
        led.credit("k", "alice", 2.0, block=10)
        self.assertEqual(led.credit("k", "bob", 2.0, block=11), 0.0)
        self.assertEqual(led.credit("k", "bob", 1.0, block=12), 0.0)

    def test_only_improvement_is_paid(self):
        led = Ledger()
        led.credit("k", "alice", 2.0, block=10)
        self.assertEqual(led.credit("k", "bob", 3.5, block=11), 1.5)
        self.assertEqual(led.best("k"), (3.5, "bob"))

    def test_seed_luck_is_not_an_improvement(self):
        led = Ledger()
        led.credit("k", "alice", 2.0, block=10)
        self.assertEqual(led.credit("k", "bob", 2.15, block=11), 0.0)

    def test_earlier_commit_wins_regardless_of_arrival(self):
        led = Ledger()
        led.credit("k", "bob", 2.0, block=20)
        led.credit("k", "alice", 2.0, block=10)
        self.assertEqual(led.best("k")[1], "alice")

    def test_ledger_digest_changes_with_entries(self):
        led = Ledger()
        d0 = led.digest()
        led.credit("k", "alice", 1.0, block=1)
        self.assertNotEqual(d0, led.digest())


class WeightTest(unittest.TestCase):
    def test_idle_subnet_burns_everything(self):
        self.assertEqual(weights({}, cap=10.0, burn_uid=0), {0: 1.0})

    def test_small_scores_leave_remainder_to_burn(self):
        w = weights({3: 2.0, 4: 3.0}, cap=10.0, burn_uid=0)
        self.assertAlmostEqual(w[3], 0.2)
        self.assertAlmostEqual(w[4], 0.3)
        self.assertAlmostEqual(w[0], 0.5)

    def test_large_scores_are_normalised(self):
        w = weights({3: 20.0, 4: 20.0}, cap=10.0, burn_uid=0)
        self.assertAlmostEqual(w[3], 0.5)
        self.assertNotIn(0, w)
        self.assertAlmostEqual(sum(w.values()), 1.0)

    def test_negative_or_bad_scores_ignored(self):
        w = weights({3: -1.0, 4: float("nan"), 5: 1.0}, cap=1.0, burn_uid=0)
        self.assertEqual(w, {5: 1.0})


if __name__ == "__main__":
    unittest.main()
