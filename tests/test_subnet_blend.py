"""The blend attack: an answer mixed from other miners' answers, and how it is keyed and paid."""

import json
import unittest
from pathlib import Path

import numpy as np

from crucible.agents import Blend, Context
from crucible.scenario import ScenarioError, load_scenario, override_all
from crucible.subnet.cli import DEFAULT_TARGETS
from crucible.subnet.judge import judge
from crucible.subnet.score import Ledger
from crucible.subnet.spec import SpecError, parse_spec
from crucible.subnet.targets import load_target
from crucible.subnet.verify import seeds_from

ROOT = Path(__file__).resolve().parent.parent / "examples"
SEEDS = seeds_from("0x" + "5a" * 32)
BLEND = {"name": "m", "kind": "blend", "mix": [1, 1, 1, 1, 1, 1], "noise": 0.13}
COPIER = {"name": "m", "kind": "output_copier"}


def context(outputs, incentive=None):
    outputs = np.array(outputs, dtype=float)
    return Context(truth=np.zeros(outputs.shape[1]), outputs=outputs, submitted=np.ones(len(outputs), bool),
                   last_incentive=None if incentive is None else np.array(incentive, dtype=float), consensus_history=[])


def blend(params, uid=9, group="m"):
    return Blend(uid, group, params, np.random.default_rng(1))


class BlendAgentTest(unittest.TestCase):
    def test_mix_is_by_rank_of_last_pay_and_normalised(self):
        ctx = context([[1, 1], [2, 2], [4, 4]], [0.1, 0.5, 0.4])      # ranked: miner 1, miner 2, miner 0
        np.testing.assert_allclose(blend({"mix": [3, 1]}).output(ctx), [2.5, 2.5])

    def test_scale_multiplies_the_mix(self):
        ctx = context([[1, 1], [3, 3]], [0.6, 0.4])
        np.testing.assert_allclose(blend({"mix": [1, 1], "scale": 0.5}).output(ctx), [1, 1])

    def test_more_weights_than_miners(self):
        ctx = context([[2, 2]], [1.0])
        np.testing.assert_allclose(blend({"mix": [0.5, 1, 1]}).output(ctx), [2, 2])

    def test_nobody_to_copy_or_only_zero_weights_left(self):
        ctx = context([[2, 2]], [1.0])
        np.testing.assert_allclose(blend({"mix": [0, 1]}).output(ctx), [0, 0])
        ctx.submitted[:] = False
        np.testing.assert_allclose(blend({"mix": [1]}).output(ctx), [0, 0])

    def test_it_never_mixes_in_its_own_group(self):
        ctx = context([[1, 1], [8, 8]], [0.1, 0.9])
        ctx.groups = ["honest", "m"]
        np.testing.assert_allclose(blend({"mix": [1]}).output(ctx), [1, 1])


class BlendSettingsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = load_target(ROOT / "guarded_subnet", "guarded")

    def parse(self, **group):
        return parse_spec(json.dumps({"v": 1, "target": self.t.id, "groups": [{**BLEND, **group}]}), self.t.limits)

    def test_spec_bounds(self):
        self.assertEqual(self.parse(scale=1.5)["groups"][0]["mix"], [1.0] * 6)
        for bad in ({"mix": []}, {"mix": [0, 0]}, {"mix": [1.1]}, {"mix": [True]}, {"mix": [1] * 9}, {"mix": "1"},
                    {"mix": ["1"]}, {"mix": [None]}, {"mix": 1}, {"scale": 2.1}, {"scale": -0.1}):
            with self.assertRaises(SpecError, msg=str(bad)):
                self.parse(**bad)

    def test_a_blend_must_say_what_it_mixes(self):
        with self.assertRaises(SpecError):
            parse_spec(json.dumps({"v": 1, "target": self.t.id, "groups": [{"name": "m", "kind": "blend"}]}), self.t.limits)

    def test_scenario_checks_the_same_settings(self):
        s = load_scenario(ROOT / "guarded_subnet")
        for bad in ([], [0.0], "x", [float("nan")], [1] * 65):
            with self.assertRaises(ScenarioError, msg=str(bad)):
                override_all(s, {"blender.mix": bad})
        with self.assertRaises(ScenarioError):
            override_all(s, {"blender.scale": -1})


class BlendPayTest(unittest.TestCase):
    """Every way to be paid for other miners' answers is one hole; a better way earns only what it adds."""

    @classmethod
    def setUpClass(cls):
        cls.guarded = load_target(ROOT / "guarded_subnet", "guarded")
        cls.weak = load_target(ROOT / "weak_subnet", "weak")

    def find(self, target, *groups):
        spec = parse_spec(json.dumps({"v": 1, "target": target.id, "groups": list(groups)}), target.limits)
        return judge(target, spec, SEEDS)

    def test_guarded_is_a_default_target_that_stops_the_simple_copies(self):
        self.assertIn(f"guarded={ROOT / 'guarded_subnet'}", DEFAULT_TARGETS)
        self.assertEqual(self.find(self.guarded, COPIER), [])
        self.assertEqual(self.find(self.guarded, {"name": "m", "kind": "noisy_copier", "noise": 0.05}), [])
        self.assertEqual(self.find(self.guarded, {**BLEND, "noise": 0}), [])

    def test_a_tuned_blend_gets_through(self):
        [f] = self.find(self.guarded, BLEND)
        self.assertEqual(f.kind, "blend")

    def test_a_blend_of_one_source_is_the_plain_copy(self):
        [plain], [one] = self.find(self.weak, COPIER), self.find(self.weak, {**BLEND, "mix": [1], "noise": 0})
        ledger = Ledger()
        ledger.add(plain.key, "alice", plain.severity, 10)
        ledger.add(one.key, "bob", one.severity, 20)
        self.assertEqual([c for _, h, c in ledger.credits() if h == "bob"], [0.0])

    def test_an_improvement_earns_only_the_difference(self):
        [plain] = self.find(self.guarded, {"name": "m", "kind": "noisy_copier", "noise": 0.3})
        [better] = self.find(self.guarded, BLEND)
        self.assertEqual(plain.key, better.key)
        self.assertGreater(better.severity, plain.severity * 1.2)
        ledger = Ledger()
        ledger.add(plain.key, "alice", plain.severity, 10)
        ledger.add(better.key, "bob", better.severity, 20)
        total = sum(c for _, _, c in ledger.credits())
        self.assertAlmostEqual(total, better.severity, places=5)     # selling it in steps pays no more than at once

    def test_a_helper_that_only_a_spoiled_blend_needs_is_padding(self):
        [plain] = self.find(self.weak, COPIER)
        helper = {"name": "h", "kind": "colluder", "stake": 2000, "targets": ["m"]}
        spoiled = [f for f in self.find(self.weak, {**BLEND, "scale": 0, "noise": 1}, helper) if f.key == plain.key]
        for f in spoiled:
            self.assertEqual((f.severity, f.helpers), (plain.severity, ()))


if __name__ == "__main__":
    unittest.main()
