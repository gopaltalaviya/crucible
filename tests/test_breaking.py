"""Price to break and the fix check: what an attack costs, and what a changed rule closes or opens."""

import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from crucible import breaking
from crucible.breaking import check_fix, format_fix, format_price, price
from crucible.cli import main
from crucible.scenario import ScenarioError

EX = Path(__file__).parent.parent / "examples"
WEAK = f"{EX / 'weak_subnet' / 'scoring.py'}:score"
HARD = f"{EX / 'hardened_subnet' / 'scoring.py'}:score"
RANKED = f"{EX / 'ranked_subnet' / 'scoring.py'}:score"
SPECS = EX / "subnet_specs"


def cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


class Price(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.weak, cls.hard = price(WEAK, seeds=(7, 8)), price(HARD, seeds=(7, 8), copying=20)

    def row(self, result, attack, rule):
        return next(r for r in result.rows if (r.attack, r.bond_rule) == (attack, rule))

    def test_an_attack_that_pays_alone_is_free(self):
        self.assertEqual(self.row(self.weak, "copycat", "classic").percent, 0)
        self.assertEqual(self.weak.lowest.percent, 0)

    def test_a_contained_attack_needs_stake_and_the_step_below_does_not_pay(self):
        row = self.row(self.hard, "junk-miners", "classic")
        self.assertIsNotNone(row.percent)
        self.assertGreater(row.percent, 0)
        ref = breaking._split(HARD)
        self.assertTrue(breaking._pays(ref, row.attack, "classic", row.percent, (7, 8), 40, 16, 2000, 20))
        self.assertFalse(breaking._pays(ref, row.attack, "classic", row.percent - 1, (7, 8), 40, 16, 2000, 20))

    def test_stake_that_copies_weights_makes_the_attack_cheaper(self):
        self.assertIsNone(self.row(price(HARD, seeds=(7, 8)), "junk-miners", "classic").percent)
        self.assertLess(self.row(self.hard, "junk-miners", "classic").percent, 49)

    def test_the_copying_share_is_bounded(self):
        for bad in (-1, 41):
            with self.subTest(bad), self.assertRaises(ScenarioError):
                price(HARD, seeds=(7,), copying=bad)

    def test_an_attack_no_minority_can_pay_for_has_no_price(self):
        with mock.patch.object(breaking, "_pays", return_value=False):
            result = price(HARD, seeds=(7,))
        self.assertIsNone(result.lowest)
        self.assertIn("No attack tried", format_price(result))

    def test_a_dip_between_two_paying_shares_is_reported_from_the_lowest(self):
        with mock.patch.object(breaking, "_pays", side_effect=lambda ref, a, r, pct, *_: pct in (12, 13, 14, 15) or pct >= 40):
            self.assertEqual(price(HARD, seeds=(7,)).lowest.percent, 12)

    def test_the_text_says_what_was_tried_and_never_says_safe(self):
        text = format_price(self.hard)
        self.assertIn("% of validator stake", text)
        self.assertNotRegex(text.lower(), r"\bsafe\b|\bsecure\b")


class FixCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fix = check_fix(WEAK, HARD, seeds=(7, 8))

    def state(self, attack, rule="classic", fix=None):
        return next(r.state for r in (fix or self.fix).rows if (r.attack, r.bond_rule) == (attack, rule))

    def test_the_duplicate_check_closes_the_copier_and_leaves_the_near_copier(self):
        self.assertEqual(self.state("copycat"), "closed")
        self.assertEqual(self.state("sybil-ring"), "closed")
        self.assertEqual(self.state("paraphraser"), "still open")
        self.assertEqual(self.state("junk-miners"), "contained")
        self.assertFalse(self.fix.clean)

    def test_going_back_is_reported_as_newly_opened(self):
        self.assertEqual(self.state("copycat", fix=check_fix(HARD, WEAK, seeds=(7, 8))), "OPENED")

    def test_a_miners_spec_is_replayed_on_both_versions(self):
        fix = check_fix(WEAK, HARD, specs=[SPECS / "copier.json"], seeds=(7, 8))
        self.assertEqual(self.state("copier.json", fix=fix), "closed")

    def test_one_paying_seed_keeps_a_hole_open(self):
        def runs(ref, attack, rule, seed, *_):
            return {"x"} if ref == "new" and seed == 8 else {"x"} if ref == "old" else set()
        with mock.patch.object(breaking, "_split", side_effect=lambda r: r), mock.patch.object(breaking, "_paid", side_effect=runs), \
                mock.patch.object(breaking, "_honest_order", return_value=1.0):
            self.assertEqual({r.state for r in check_fix("old", "new", seeds=(7, 8)).rows}, {"still open"})

    def test_a_hole_that_pays_on_some_seeds_says_which(self):
        """`crucible audit` runs one seed, so without this line the two commands seem to disagree."""
        paid = {("new", 8): {"x"}, ("new", 9): {"x"}}
        with mock.patch.object(breaking, "_split", side_effect=lambda r: r), \
                mock.patch.object(breaking, "_paid", side_effect=lambda ref, attack, rule, seed, *_: paid.get((ref, seed), set())), \
                mock.patch.object(breaking, "_honest_order", return_value=1.0):
            some = check_fix("old", "new", seeds=(7, 8, 9))
            every = check_fix("old", "new", seeds=(8, 9))
            other = check_fix("old", "new", seeds=(7, 8), epochs=20, dim=36)
        self.assertEqual({r.paid_seeds for r in some.rows}, {(8, 9)})
        line = "copycat (classic, yuma3) pays on 2 of 3 seeds: 8, 9. To see one: crucible audit new --seed 8"
        self.assertIn(line, format_fix(some).splitlines())
        self.assertNotIn("pays on", format_fix(every))
        self.assertIn("crucible audit new --seed 8 --epochs 20 --dim 36", format_fix(other))

    def test_a_different_group_that_starts_to_pay_is_a_new_hole(self):
        paid = {"old": {"colluder"}, "new": {"junk-partners"}}
        with mock.patch.object(breaking, "_split", side_effect=lambda r: r), \
                mock.patch.object(breaking, "_paid", side_effect=lambda ref, *_: paid[ref]), \
                mock.patch.object(breaking, "_honest_order", return_value=1.0):
            self.assertEqual({r.state for r in check_fix("old", "new", seeds=(7,)).rows}, {"OPENED"})

    def test_a_rule_that_stops_paying_honest_work_in_order_is_called_out(self):
        with tempfile.TemporaryDirectory() as d:
            flat = Path(d) / "flat.py"
            flat.write_text("import numpy as np\n\n\ndef score(outputs, order, truth):\n    return np.ones(len(outputs))\n", encoding="utf-8")
            fix = check_fix(WEAK, f"{flat}:score", seeds=(7,))
        self.assertGreater(fix.honest_before, 0.8)
        self.assertLess(fix.honest_after, 0.5)
        self.assertFalse(fix.clean)
        self.assertIn("honest", format_fix(fix).splitlines()[-1])


class Commands(unittest.TestCase):
    def test_price_writes_json_and_can_fail_a_build(self):
        with tempfile.TemporaryDirectory() as d:
            code, out, err = cli("price", WEAK, "--seeds", "1", "--json", str(Path(d) / "p.json"), "--min", "10")
            self.assertEqual((code, err), (1, ""))
            self.assertEqual(json.loads((Path(d) / "p.json").read_text(encoding="utf-8"))["lowest_percent"], 0)

    def test_fix_check_exits_1_while_a_hole_is_open(self):
        code, out, err = cli("fix-check", WEAK, HARD, "--seeds", "1")
        self.assertEqual((code, err), (1, ""))
        self.assertIn("still open", out)

    def test_the_readme_quotes_real_output(self):
        readme = (EX.parent / "README.md").read_text(encoding="utf-8")
        blocks = re.findall(r"```\n\$ python -m crucible ((?:price|fix-check) [^\n]*)\n(.*?)```", readme, re.S)
        self.assertEqual(len(blocks), 5)
        for command, quoted in blocks:
            with self.subTest(command):
                argv = [str(EX.parent / a) if a.startswith("examples/") else a for a in command.split()]
                out = cli(*argv)[1].splitlines()
                for line in quoted.strip().splitlines():
                    self.assertIn(line, out)

    def test_two_specs_with_one_file_name_are_refused(self):
        with tempfile.TemporaryDirectory() as d:
            files = [Path(d) / n / "a.json" for n in ("one", "two")]
            for file in files:
                file.parent.mkdir()
                file.write_bytes((EX / "subnet_specs" / "copier.json").read_bytes())
            with self.assertRaises(ScenarioError):
                check_fix(WEAK, HARD, specs=files, seeds=(7,))

    def test_bad_input_is_a_message_not_a_traceback(self):
        for argv in (("price", "nope.py:score"), ("fix-check", WEAK, "nope.py:score"), ("price", WEAK, "--seeds", "0"),
                     ("fix-check", WEAK, HARD, "--spec", str(EX / "weak_subnet" / "scoring.py"))):
            with self.subTest(argv):
                code, _, err = cli(*argv)
                self.assertEqual(code, 2)
                self.assertTrue(err.startswith("crucible: "), err)

    def test_a_missing_spec_is_a_scenario_error(self):
        with self.assertRaises(ScenarioError):
            check_fix(WEAK, HARD, specs=[Path("missing.json")], seeds=(7,))


if __name__ == "__main__":
    unittest.main()
