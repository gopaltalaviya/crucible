"""Checks on the subnet's own scoring function: reproducible, bounded in time, unable to corrupt the run."""

import copy
import tempfile
import unittest
from pathlib import Path

import numpy as np

from crucible.scenario import ScenarioError, build, load_scenario
from crucible.sim import run

WEAK = Path(__file__).resolve().parent.parent / "examples" / "weak_subnet" / "scenario.toml"

SCORING = """
import time
import numpy as np

def accurate(outputs, order, truth):
    return np.exp(-np.linalg.norm(outputs - truth, axis=1))

def unseeded(outputs, order, truth):
    return np.random.default_rng().random(len(outputs))

def slow(outputs, order, truth):
    time.sleep(0.05)
    return np.ones(len(outputs))

def vandal(outputs, order, truth):
    scores = np.exp(-np.linalg.norm(outputs - truth, axis=1))
    outputs[:] = 0.0
    truth[:] = 99.0
    order[:] = 0
    return scores
"""


class ScoringSafetyTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.base = Path(self.folder.name)
        (self.base / "scoring.py").write_text(SCORING, encoding="utf-8")

    def tearDown(self):
        self.folder.cleanup()

    def scenario(self, func: str, **run_settings):
        raw = copy.deepcopy(load_scenario(WEAK).raw)
        raw["run"].update({"scoring": f"scoring.py:{func}", "epochs": 3, **run_settings})
        return build(raw, self.base / "scenario.toml")

    def test_a_scoring_function_that_is_not_deterministic_is_refused(self):
        with self.assertRaisesRegex(ScenarioError, "scoring is not deterministic"):
            run(self.scenario("unseeded"))

    def test_the_determinism_check_can_be_turned_off(self):
        self.assertEqual(run(self.scenario("unseeded", allow_nondeterministic=True)).epochs, 3)

    def test_a_deterministic_scoring_function_passes(self):
        self.assertEqual(run(self.scenario("accurate")).epochs, 3)

    def test_a_scoring_call_over_the_time_budget_stops_the_run(self):
        with self.assertRaisesRegex(ScenarioError, r"scoring took \d+ ms in epoch 1, over run.max_scoring_ms = 10"):
            run(self.scenario("slow", max_scoring_ms=10))

    def test_the_default_budget_is_2000_ms_and_a_normal_function_runs_within_it(self):
        s = self.scenario("accurate")
        self.assertEqual(s.max_scoring_ms, 2000)
        self.assertEqual(run(s).epochs, 3)

    def test_scoring_that_overwrites_its_inputs_does_not_change_the_run(self):
        clean, vandal = run(self.scenario("accurate")), run(self.scenario("vandal"))
        np.testing.assert_array_equal(clean.miner_total, vandal.miner_total)
        np.testing.assert_array_equal(clean.validator_total, vandal.validator_total)

    def test_bad_settings_are_refused(self):
        for settings, pattern in (({"max_scoring_ms": 0}, "max_scoring_ms must be an integer"),
                                  ({"max_scoring_ms": True}, "max_scoring_ms must be an integer"),
                                  ({"allow_nondeterministic": "yes"}, "allow_nondeterministic must be true or false")):
            with self.subTest(settings=settings), self.assertRaisesRegex(ScenarioError, pattern):
                self.scenario("accurate", **settings)


if __name__ == "__main__":
    unittest.main()
