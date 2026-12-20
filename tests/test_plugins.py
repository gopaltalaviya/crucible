"""Attack plug-ins: a group's kind can name a class in the scenario's own Python file."""

import copy
import tempfile
import unittest
from pathlib import Path

from crucible.report import verdicts
from crucible.scenario import ScenarioError, build, load_scenario
from crucible.server import BadRequest, parse_run
from crucible.sim import run

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
PLUGIN = EXAMPLES / "plugin_subnet"
WEAK = EXAMPLES / "weak_subnet" / "scenario.toml"

ATTACKS = """
import numpy as np
from crucible.agents import Miner, Validator

class Echo(Validator):
    profit_share = 0.5
    extra_settings = ("favourite",)
    def weights(self, scores, ctx):
        return np.ones_like(scores)

class NotAnAgent:
    pass
"""


class PluginExampleTest(unittest.TestCase):
    def test_the_example_plugin_is_under_50_lines(self):
        lines = (PLUGIN / "attacks.py").read_text(encoding="utf-8").splitlines()
        self.assertLess(len(lines), 50)

    def test_the_example_runs_and_is_judged(self):
        s = load_scenario(PLUGIN)
        group = next(g for g in s.groups if g.name == "averager")
        self.assertEqual((group.role, group.kind), ("miner", "attacks.py:Averager"))
        v = next(v for v in verdicts(run(s)) if v.group == "averager")
        self.assertIsNotNone(v.profits)

    def test_the_averager_beats_the_distance_check(self):
        # Every single output it copies from is far away from its own, so score_near pays it.
        v = next(v for v in verdicts(run(load_scenario(PLUGIN))) if v.group == "averager")
        self.assertTrue(v.profits, v.detail)


class PluginLoadingTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.base = Path(self.folder.name)
        (self.base / "attacks.py").write_text(ATTACKS, encoding="utf-8")
        (self.base / "scoring.py").write_text((EXAMPLES / "weak_subnet" / "scoring.py").read_text(encoding="utf-8"),
                                              encoding="utf-8")

    def tearDown(self):
        self.folder.cleanup()

    def build_with(self, **group):
        raw = copy.deepcopy(load_scenario(WEAK).raw)
        raw["run"]["epochs"] = 5
        raw["group"].append({"name": "plugged", **group})
        return build(raw, self.base / "scenario.toml")

    def test_a_validator_plugin_takes_its_role_and_threshold_from_the_class(self):
        s = self.build_with(kind="attacks.py:Echo", stake=1000, favourite=3)
        self.assertEqual(next(g for g in s.groups if g.name == "plugged").role, "validator")
        v = next(v for v in verdicts(run(s)) if v.group == "plugged")
        self.assertIn("of honest validators", v.detail)

    def test_bad_plugins_are_refused(self):
        cases = [
            ({"kind": "attacks.py:Missing", "stake": 1}, "has no class 'Missing'"),
            ({"kind": "attacks.py:NotAnAgent", "stake": 1}, "must subclass crucible.agents.Miner or Validator"),
            ({"kind": "nope.py:Echo", "stake": 1}, "not found"),
            ({"kind": "attacks.py:Echo"}, "validators need a positive, finite stake"),
            ({"kind": "attacks.py:Echo", "stake": 1, "role": "miner"}, "is a validator class"),
            ({"kind": "attacks.py:Echo", "stake": 1, "colour": 2}, "unknown setting 'colour'"),
            ({"kind": "attacks.py:Miner", "stake": 1}, "must subclass"),
        ]
        for group, pattern in cases:
            with self.subTest(group=group), self.assertRaisesRegex(ScenarioError, pattern):
                self.build_with(**group)

    def test_the_web_app_never_accepts_a_plugin_or_the_new_run_settings(self):
        refused = [{"copycat.kind": "attacks.py:Echo"}, {"colluder.kind": "attacks.py:Echo"},
                   {"copy-validator.kind": "attacks.py:Echo"}, {"honest-miners.kind": "attacks.py:Echo"},
                   {"run.scoring": "attacks.py:Echo"}, {"run.scoring": "../plugin_subnet/attacks.py:Averager"},
                   {"run.max_scoring_ms": 600000}, {"run.allow_nondeterministic": True}]
        for setting in refused:
            for example in ("weak_subnet", "near_copy_subnet"):
                with self.subTest(setting=setting, example=example), self.assertRaises(BadRequest):
                    parse_run({"example": example, "set": setting})
        with self.assertRaises(BadRequest):
            parse_run({"example": "plugin_subnet", "set": {}})   # not one of the web app's examples


if __name__ == "__main__":
    unittest.main()
