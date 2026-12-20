"""Edge cases from the review of audit, tipping, plug-ins and the scoring checks: each was a wrong verdict,
a hang or a traceback before it was fixed."""

import contextlib
import copy
import io
import tempfile
import unittest
from pathlib import Path

import numpy as np

from crucible.audit import audit
from crucible.cli import main
from crucible.report import tipping, verdicts
from crucible.scenario import ScenarioError, build, load_scenario
from crucible.sim import run

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
WEAK = EXAMPLES / "weak_subnet" / "scenario.toml"

CODE = '''
from __future__ import annotations
from dataclasses import dataclass
import numpy as np
from crucible.agents import HonestMiner, Miner, OutputCopier, Validator

@dataclass
class Note:
    text: str

CALLS = {"n": 0}

def accurate(outputs, order, truth):
    return np.exp(-np.linalg.norm(outputs - truth, axis=1))

def random_later(outputs, order, truth):
    CALLS["n"] += 1
    base = np.exp(-np.linalg.norm(outputs - truth, axis=1))
    return base if CALLS["n"] <= 2 else base * np.random.default_rng().random(len(outputs))

def raises(outputs, order, truth):
    raise RuntimeError("model server down")

def words(outputs, order, truth):
    return ["high"] * len(outputs)

def masked(outputs, order, truth):
    return np.ma.masked_all(len(outputs))

def complex_scores(outputs, order, truth):
    return np.ones(len(outputs)) * (1 + 1j)

class LatePhase(OutputCopier):
    phase = 2

class NanShare(Miner):
    profit_share = float("nan")
    def output(self, ctx):
        return np.zeros_like(ctx.truth)

class WordShare(Miner):
    profit_share = "half"
    def output(self, ctx):
        return np.zeros_like(ctx.truth)

class LooseSettings(Miner):
    extra_settings = ("abc")
    def output(self, ctx):
        return np.zeros_like(ctx.truth)

class Wrong(Miner):
    def output(self, ctx):
        return np.zeros(3)

class Quiet(HonestMiner):
    """An honest-looking miner from a plug-in: it needs a quality, like the built-in one."""

class InPlace(Validator):
    def weights(self, scores, ctx):
        scores *= 0.0           # changes the array it was given
        return np.ones_like(scores)

class Clean(Validator):
    def weights(self, scores, ctx):
        return np.ones_like(scores)

class Negative(Validator):
    def weights(self, scores, ctx):
        return -np.ones_like(scores)

class NotANumber(Validator):
    def weights(self, scores, ctx):
        return np.full_like(scores, np.nan)

class Average(Miner):
    phase = 1
    def output(self, ctx):
        done = np.flatnonzero(ctx.submitted)
        return ctx.outputs[done].mean(axis=0) if done.size else np.zeros_like(ctx.truth)

class ModestAverage(Average):
    profit_share = 100.0        # only counts as profit at 100x the honest median

class Picky(Validator):
    profit_share = 2.0          # only counts as profit at twice honest dividends
    def weights(self, scores, ctx):
        return np.clip(scores, 0, None)
'''


def call(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main([str(a) for a in argv])
    return code, out.getvalue(), err.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.base = Path(self.folder.name)
        (self.base / "code.py").write_text(CODE, encoding="utf-8")

    def tearDown(self):
        self.folder.cleanup()

    def scenario(self, scoring="accurate", groups=(), first=False, **run_settings):
        raw = copy.deepcopy(load_scenario(WEAK).raw)
        raw["run"].update({"scoring": f"code.py:{scoring}", "epochs": 6, **run_settings})
        raw["group"] = list(groups) + raw["group"] if first else raw["group"] + list(groups)
        return build(raw, self.base / "scenario.toml")


class PluginEdgeTest(Base):
    def test_a_phase_other_than_0_or_1_is_refused(self):
        with self.assertRaisesRegex(ScenarioError, "phase must be 0 .* or 1"):
            self.scenario(groups=[{"name": "late", "kind": "code.py:LatePhase"}])

    def test_profit_share_must_be_a_finite_number(self):
        for cls in ("NanShare", "WordShare"):
            with self.subTest(cls=cls), self.assertRaisesRegex(ScenarioError, "profit_share must be a finite number"):
                self.scenario(groups=[{"name": "p", "kind": f"code.py:{cls}"}])

    def test_extra_settings_must_be_a_list_of_names(self):
        with self.assertRaisesRegex(ScenarioError, "extra_settings must be a tuple or list of names"):
            self.scenario(groups=[{"name": "p", "kind": "code.py:LooseSettings"}])

    def test_a_validator_cannot_change_the_scores_the_next_one_sees(self):
        def totals(cls):
            s = self.scenario(groups=[{"name": "first", "kind": f"code.py:{cls}", "stake": 10}], first=True)
            return run(s).miner_total
        np.testing.assert_array_equal(totals("InPlace"), totals("Clean"))

    def test_a_plugin_threshold_is_used(self):
        s = self.scenario(groups=[{"name": "picky", "kind": "code.py:Picky", "stake": 1000}])
        v = next(v for v in verdicts(run(s)) if v.group == "picky")
        self.assertGreater(v.score / v.benchmark, 0.9)   # would profit at the default 90%
        self.assertFalse(v.profits)                       # but not at its own 200%

    def test_a_plugin_miner_threshold_is_used(self):
        def verdict(cls):
            r = run(self.scenario(groups=[{"name": "avg", "kind": f"code.py:{cls}"}]))
            return next(v for v in verdicts(r) if v.group == "avg")
        self.assertTrue(verdict("Average").profits)          # judged like a copier by default
        modest = verdict("ModestAverage")
        self.assertLess(modest.score, 100 * modest.benchmark)
        self.assertFalse(modest.profits)

    def test_validator_weights_must_be_finite_and_not_negative(self):
        for cls in ("Negative", "NotANumber"):
            s = self.scenario(groups=[{"name": "bad", "kind": f"code.py:{cls}", "stake": 10}])
            with self.subTest(cls=cls), self.assertRaisesRegex(ScenarioError, "group bad .* finite weights of at least 0"):
                run(s)

    def test_a_plugin_honest_miner_runs_and_is_not_a_benchmark(self):
        r = run(self.scenario(groups=[{"name": "quiet", "kind": "code.py:Quiet", "quality": 0.5}]))
        vs = {v.group: v for v in verdicts(r)}
        self.assertIsNotNone(vs["quiet"].profits)
        honest = [u for u, g in enumerate(r.miner_groups) if g == "honest-miners"]
        self.assertEqual(vs["honest-miners"].benchmark, float(np.median(r.miner_total[honest])))
        self.assertEqual(set(r.honest_quality), set(honest))   # the plug-in is not part of the honest benchmark

    def test_a_wrong_shaped_plugin_output_names_the_group(self):
        s = self.scenario(groups=[{"name": "wrong", "kind": "code.py:Wrong"}])
        with self.assertRaisesRegex(ScenarioError, "group wrong .* returned an output of shape"):
            run(s)


class ScoringEdgeTest(Base):
    def test_a_module_with_dataclasses_and_future_annotations_loads(self):
        self.assertEqual(run(self.scenario()).epochs, 6)

    def test_scoring_that_turns_random_later_is_caught(self):
        with self.assertRaisesRegex(ScenarioError, "scoring is not deterministic"):
            run(self.scenario("random_later"))

    def test_scoring_errors_are_clear(self):
        for func, pattern in (("raises", "scoring raised RuntimeError: model server down"),
                              ("words", "scoring must return numbers"),
                              ("masked", "masked"),
                              ("complex_scores", "complex")):
            with self.subTest(func=func), self.assertRaisesRegex(ScenarioError, pattern):
                run(self.scenario(func))

    def test_a_file_that_does_not_compile_is_a_clear_error(self):
        (self.base / "broken.py").write_text("def score(:\n", encoding="utf-8")
        with self.assertRaisesRegex(ScenarioError, "broken.py could not be loaded: SyntaxError"):
            raw = copy.deepcopy(load_scenario(WEAK).raw)
            raw["run"]["scoring"] = "broken.py:score"
            build(raw, self.base / "scenario.toml")

    def test_the_time_budget_is_checked_on_a_real_run(self):
        self.assertEqual(run(self.scenario(max_scoring_ms=2000)).epochs, 6)


class TippingEdgeTest(unittest.TestCase):
    def test_a_tolerance_below_float_precision_still_ends(self):
        tips = tipping(load_scenario(WEAK), "colluder.stake", 2900.0, 3400.0, tol=1e-30)
        self.assertTrue(tips)

    def test_a_real_setting_is_bisected_as_real_even_with_integer_ends(self):
        tip = next(t for t in tipping(load_scenario(WEAK), "sybil-ring.quality", 0, 1) if t.group == "copy-validator")
        self.assertLess(tip.above - tip.below, 0.01)   # integer ends used to give "0, PROFITS from 1"
        self.assertTrue(0 < tip.below < 1)

    def test_a_huge_bound_is_a_clear_error(self):
        code, _, err = call("tipping", WEAK, "--param", "colluder.stake", "--from", "1", "--to", "1" + "0" * 400)
        self.assertEqual(code, 2)
        self.assertIn("too large", err)

    def test_same_verdict_at_both_ends_is_not_called_no_change(self):
        code, out, _ = call("tipping", WEAK, "--param", "colluder.stake", "--from", "1000", "--to", "1200")
        self.assertIn("Same verdicts at both ends", out)
        self.assertNotIn("No verdict changes", out)


class AuditEdgeTest(Base):
    def test_audit_can_allow_nondeterministic_scoring_and_says_how(self):
        ref = f"{self.base / 'code.py'}:random_later"
        with self.assertRaisesRegex(ScenarioError, "--allow-nondeterministic"):
            audit(ref, epochs=5)
        self.assertTrue(audit(ref, epochs=5, allow_nondeterministic=True).rows)


if __name__ == "__main__":
    unittest.main()
