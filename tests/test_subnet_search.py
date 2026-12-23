"""The miner's reference search: it only proposes specs, and the judge has the last word."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from crucible.cli import main
from crucible.subnet.search import KINDS, search
from crucible.subnet.spec import ATTACK_MINER_KINDS, parse_spec
from crucible.subnet.targets import load_target

ROOT = Path(__file__).resolve().parent.parent / "examples"


class SearchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.guarded = load_target(ROOT / "guarded_subnet", "guarded")
        cls.weak = load_target(ROOT / "weak_subnet", "weak")

    def test_it_covers_every_kind_a_miner_can_be(self):
        self.assertEqual(set(KINDS), set(ATTACK_MINER_KINDS))

    def test_same_seed_same_result(self):
        a, b = (search(self.weak, "noisy_copier", tries=6, seed=3) for _ in range(2))
        self.assertEqual((a.spec, a.curve), (b.spec, b.curve))
        self.assertNotEqual(a.spec, search(self.weak, "noisy_copier", tries=6, seed=4).spec)

    def test_every_proposal_is_a_valid_spec_and_the_curve_never_falls(self):
        for kind in KINDS:
            r = search(self.weak, kind, tries=8, seed=1)
            self.assertEqual(parse_spec(json.dumps(r.spec), self.weak.limits)["target"], self.weak.id)
            values = [v for _, v in r.curve]
            self.assertEqual(values, sorted(values))
            self.assertEqual(r.curve[-1][0], 8)

    def test_climbing_beats_guessing_on_the_guarded_target(self):
        climb, guess = (search(self.guarded, "blend", tries=60, seed=3, climb=c, helpers=False).curve[-1][1]
                        for c in (True, False))
        self.assertGreater(climb, guess)


class SearchCommandTest(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["subnet", "search", *argv])
        return code, out.getvalue(), err.getvalue()

    def test_a_finding_is_judged_on_fresh_seeds_and_saved(self):
        with tempfile.TemporaryDirectory() as d:
            file = Path(d) / "found.json"
            code, out, _ = self.run_cli("weak", "--kind", "output_copier", "--tries", "3", "--out", str(file),
                                        "--target", f"weak={ROOT / 'weak_subnet'}")
            self.assertEqual(code, 0)
            self.assertIn("on 5 fresh seeds", out)
            t = load_target(ROOT / "weak_subnet", "weak")
            self.assertEqual(parse_spec(file.read_text(encoding="utf-8"), t.limits)["target"], t.id)

    def test_nothing_found_saves_nothing_and_exits_1(self):
        with tempfile.TemporaryDirectory() as d:
            file = Path(d) / "found.json"
            code, out, _ = self.run_cli("hardened", "--kind", "output_copier", "--tries", "2", "--no-helpers",
                                        "--out", str(file), "--target", f"hardened={ROOT / 'hardened_subnet'}")
            self.assertEqual(code, 1)
            self.assertIn("nothing reproduced", out)
            self.assertFalse(file.exists())

    def test_unknown_target(self):
        code, _, err = self.run_cli("nope", "--target", f"weak={ROOT / 'weak_subnet'}")
        self.assertEqual(code, 2)
        self.assertIn("weak", err)


if __name__ == "__main__":
    unittest.main()
