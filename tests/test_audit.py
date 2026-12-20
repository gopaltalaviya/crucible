"""crucible audit: every built-in attack, one at a time, against a scoring function, with no scenario to write."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from crucible.audit import ATTACKS, BOND_RULES, audit
from crucible.cli import main
from crucible.scenario import ScenarioError

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
WEAK = f"{EXAMPLES / 'weak_subnet' / 'scoring.py'}:score"
HARDENED = f"{EXAMPLES / 'hardened_subnet' / 'scoring.py'}:score"


def call(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


def marks(result, group: str) -> dict:
    return {row.bond_rule: row.profits for row in result.rows if row.group == group}


class AuditTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.weak, cls.hardened = audit(WEAK, epochs=30), audit(HARDENED, epochs=30)

    def test_every_attack_runs_under_every_bond_rule(self):
        for result in (self.weak, self.hardened):
            seen = {(row.attack, row.bond_rule) for row in result.rows}
            self.assertEqual(seen, {(a.name, r) for a in ATTACKS for r, _ in BOND_RULES})

    def test_dim_sets_the_size_of_each_answer(self):
        precog = f"{EXAMPLES / 'precog_subnet' / 'scoring.py'}:score"
        code, _, err = call("audit", precog, "--epochs", "5")
        self.assertEqual(code, 2)
        self.assertIn("dim = 36", err)
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / "audit.json"
            code, out, err = call("audit", precog, "--epochs", "5", "--dim", "36", "--json", str(report))
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(report.read_text(encoding="utf-8"))["dim"], 36)
        self.assertEqual(call("audit", WEAK, "--dim", "0")[0], 2)

    def test_accuracy_only_scoring_pays_the_copier_and_the_sybil_ring(self):
        for rule, _ in BOND_RULES:
            self.assertTrue(marks(self.weak, "copycat")[rule], rule)
            self.assertTrue(marks(self.weak, "sybil-ring")[rule], rule)
        self.assertIn("copycat", self.weak.profiting)

    def test_a_duplicate_check_contains_them(self):
        for rule, _ in BOND_RULES:
            self.assertFalse(marks(self.hardened, "copycat")[rule], rule)
            self.assertFalse(marks(self.hardened, "sybil-ring")[rule], rule)
        self.assertNotIn("copycat", self.hardened.profiting)

    def test_honest_groups_are_benchmarks_not_rows(self):
        self.assertFalse([row for row in self.weak.rows if row.kind == "honest"])

    def test_a_bad_reference_is_a_clear_error(self):
        for ref, pattern in (("scoring.py", "FILE.py:function"), (f"{EXAMPLES}/missing.py:score", "not found"),
                             (f"{EXAMPLES / 'weak_subnet' / 'scoring.py'}:nope", "no function 'nope'")):
            with self.subTest(ref=ref), self.assertRaisesRegex(ScenarioError, pattern):
                audit(ref, epochs=2)


class AuditCliTest(unittest.TestCase):
    def test_scorecard_and_exit_codes(self):
        code, out, _ = call("audit", WEAK, "--epochs", "30")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"\d+ of 9 attacks profit")
        self.assertIn("copycat", out)
        self.assertEqual(call("audit", WEAK, "--epochs", "30", "--fail-on-profit")[0], 1)

    def test_json_and_html(self):
        with tempfile.TemporaryDirectory() as d:
            js, page = Path(d) / "audit.json", Path(d) / "audit.html"
            code, _, _ = call("audit", HARDENED, "--epochs", "30", "--json", str(js), "--html", str(page))
            data = json.loads(js.read_text(encoding="utf-8"))
            html = page.read_text(encoding="utf-8")
        self.assertEqual(code, 0)
        self.assertEqual(len({(r["attack"], r["bond_rule"]) for r in data["rows"]}), len(ATTACKS) * len(BOND_RULES))
        self.assertEqual({r["bond_rule"] for r in data["rows"]}, {r for r, _ in BOND_RULES})
        self.assertIn("Content-Security-Policy", html)
        self.assertIn("Crucible audit", html)

    def test_a_bad_reference_exits_2(self):
        code, _, err = call("audit", "nope.py:score")
        self.assertEqual(code, 2)
        self.assertIn("not found", err)


if __name__ == "__main__":
    unittest.main()
