"""The adapters for public subnets score exactly as the subnets' own published code does.

tests/fixtures/upstream_scores.json holds inputs and what the original functions returned for them, run
unmodified at the commits named in each adapter. If a port drifts from the original, it fails here."""

import importlib.util
import json
import re
import unittest
from pathlib import Path

import numpy as np

from crucible.report import verdicts
from crucible.scenario import load_scenario, override_all
from crucible.sim import run

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"
UPSTREAM = json.loads((Path(__file__).resolve().parent / "fixtures" / "upstream_scores.json").read_text(encoding="utf-8"))


def adapter(example: str):
    spec = importlib.util.spec_from_file_location(f"adapter_{example}", EXAMPLES / example / "scoring.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PrecogAdapterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.precog = adapter("precog_subnet")

    def test_rewards_equal_the_original_code(self):
        self.assertEqual(len(UPSTREAM["precog"]), 3)
        for case in UPSTREAM["precog"]:
            got = self.precog.rewards(np.array(case["paths"]), np.array(case["truth"]))
            np.testing.assert_allclose(got, case["rewards"], rtol=0, atol=1e-12)

    def test_identical_forecasts_share_their_places(self):
        truth = np.zeros((1, self.precog.DIM))
        outputs = np.vstack([truth + 0.1, truth + 0.1, truth + 2.0])
        got = self.precog.score(outputs, np.arange(3), truth[0])
        self.assertEqual(got[0], got[1])
        self.assertGreater(got[0], got[2])


class SynthAdapterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.synth = adapter("synth_subnet")

    def test_crps_equals_the_original_code(self):
        self.assertEqual(len(UPSTREAM["synth_crps"]), 2)
        for case in UPSTREAM["synth_crps"]:
            got = self.synth.crps_total(np.array(case["simulations"]), np.array(case["real"]))
            self.assertAlmostEqual(got / case["crps"], 1.0, places=10)

    def test_rewards_equal_the_original_code(self):
        self.assertEqual(len(UPSTREAM["synth_rewards"]), 3)
        for case in UPSTREAM["synth_rewards"]:
            np.testing.assert_allclose(self.synth.rewards(np.array([case["crps"]])), case["rewards"], rtol=0, atol=1e-12)

    def test_the_field_is_graded_not_winner_takes_all(self):
        # SKILL is the adapter's own choice; this is what it was chosen for.
        r = run(load_scenario(EXAMPLES / "synth_subnet"))
        honest = [r.miner_total[i] for i, g in enumerate(r.miner_groups) if g == "honest-miners"]
        self.assertGreater(min(honest), 0.01 * max(honest))
        self.assertGreater(honest[-1], honest[0])


class PublicSubnetExamplesTest(unittest.TestCase):
    def test_both_name_their_source_commit_and_carry_its_licence(self):
        for example in ("precog_subnet", "synth_subnet"):
            text = (EXAMPLES / example / "scoring.py").read_text(encoding="utf-8")
            self.assertRegex(text, r"https://github\.com/[\w./-]+/blob/[0-9a-f]{40}/")
            licence = (EXAMPLES / example / "LICENSE").read_text(encoding="utf-8")
            self.assertIn("MIT License", licence)
            self.assertTrue(re.search(r"Copyright \(c\) \d{4}", licence))

    def test_copying_pays_and_junk_does_not_on_every_seed(self):
        for example in ("precog_subnet", "synth_subnet"):
            for seed in (1, 2, 3):
                r = run(override_all(load_scenario(EXAMPLES / example), {"run.seed": seed, "run.epochs": 30}))
                got = {v.group: v.profits for v in verdicts(r)}
                self.assertEqual((got["copycat"], got["sybil-ring"], got["junk-miners"]), (True, True, False), (example, seed))


if __name__ == "__main__":
    unittest.main()
