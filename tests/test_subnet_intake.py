"""`crucible subnet report`: whether a scoring rule can be a target, and what already gets past it."""

import contextlib
import io
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from crucible.cli import main
from crucible.subnet import intake
from crucible.subnet.cli import DEFAULT_TARGETS
from crucible.subnet.judge import Unjudged
from crucible.subnet.targets import load_target
from crucible.subnet.validator import findings_of

ROOT = Path(__file__).resolve().parent.parent / "examples"


class NewTargets(unittest.TestCase):
    """Three common rules, each with a different hole."""

    def test_what_each_one_stops(self):
        want = {"peer": {"copy", "near copy", "ring", "blend"}, "gate": {"near copy", "blend"}, "shared": {"copy", "near copy", "blend"}}
        for name, holes in want.items():
            with self.subTest(name):
                self.assertIn(f"{name}={ROOT / f'{name}_subnet'}", DEFAULT_TARGETS)
                r = intake.report(load_target(ROOT / f"{name}_subnet", name), findings_of)
                self.assertEqual({t.name for t in r.tries if t.severity}, holes)
                self.assertEqual(r.problems, [])


class Intake(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.folder = Path(self.dir.name) / "t"
        shutil.copytree(ROOT / "gate_subnet", self.folder)

    def problems(self, body, judging=findings_of):
        (self.folder / "scoring.py").write_text("import time\nimport numpy as np\n\n\ndef score(outputs, order, truth):\n    " + body + "\n", encoding="utf-8")
        return " | ".join(intake.report(load_target(self.folder, "t"), judging).problems)

    def test_a_rule_that_pays_junk_is_refused(self):
        self.assertIn("junk", self.problems("return np.ones(len(outputs))"))

    def test_a_rule_that_pays_nobody_is_refused(self):
        self.assertIn("honest", self.problems("return np.zeros(len(outputs))"))

    def test_a_slow_rule_is_refused(self):
        ticks = iter(range(0, 10_000, 9))
        with mock.patch.object(intake.time, "monotonic", lambda: next(ticks)):
            self.assertIn("9.0 s", self.problems("return np.exp(-((outputs - truth) ** 2).mean(axis=1))"))

    def test_a_rule_that_answers_differently_each_time_is_refused(self):
        answers = iter([[["k", 2.0, []]], [["k", 2.0, []], ["other", 1.0, []]]] * 10)
        self.assertIn("twice", self.problems("return np.exp(-((outputs - truth) ** 2).mean(axis=1))", lambda *a: next(answers)))

    def test_no_verdict_is_a_reason_not_a_crash(self):
        self.assertIn("took too long", self.problems("return np.ones(len(outputs))", mock.Mock(side_effect=Unjudged("took too long"))))

    def test_a_subnet_too_small_to_attack_is_refused(self):
        toml = (self.folder / "scenario.toml").read_text(encoding="utf-8")
        toml = toml.replace("count = 4", "count = 1").replace("count = 8", "count = 0")
        (self.folder / "scenario.toml").write_text(toml, encoding="utf-8")
        self.assertIn("too small", self.problems("return np.ones(len(outputs))"))


class Command(unittest.TestCase):
    def run_it(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["subnet", "report", *argv])
        return code, out.getvalue(), err.getvalue()

    def test_a_good_target(self):
        code, out, _ = self.run_it("gate")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"near copy +PAID +severity 1\.\d\d")
        self.assertRegex(out, r"\ncopy +contained")
        self.assertIn("can be a target", out)

    def test_an_unknown_name(self):
        code, _, err = self.run_it("nope")
        self.assertEqual(code, 2)
        self.assertIn("no target 'nope'", err)
