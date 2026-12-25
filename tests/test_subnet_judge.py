import json
import unittest
from pathlib import Path

from crucible.subnet.judge import judge
from crucible.subnet.score import IMPROVE
from crucible.subnet.spec import parse_spec
from crucible.subnet.targets import load_target
from crucible.subnet.verify import seeds_from

ROOT = Path(__file__).resolve().parent.parent / "examples"


class JudgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = load_target(ROOT / "weak_subnet", "weak")
        cls.seeds = seeds_from("0x" + "22" * 32)

    def spec(self, groups):
        return parse_spec(json.dumps({"v": 1, "target": self.t.id, "groups": groups}), self.t.limits)

    def test_padding_does_not_change_the_key(self):
        plain = judge(self.t, self.spec([{"name": "c", "kind": "output_copier"}]), self.seeds)
        padded = judge(self.t, self.spec([{"name": "c", "kind": "output_copier"},
                                          {"name": "pad", "kind": "lazy", "stake": 10}]), self.seeds)
        self.assertEqual(len(plain), 1)
        self.assertEqual([f.key for f in plain], [f.key for f in padded])

    def test_severity_is_positive_and_bounded(self):
        [f] = judge(self.t, self.spec([{"name": "c", "kind": "output_copier"}]), self.seeds)
        self.assertGreater(f.severity, 0)
        self.assertLessEqual(f.severity, 11)

    def test_nothing_found_for_a_contained_attack(self):
        self.assertEqual(judge(self.t, self.spec([{"name": "j", "kind": "junk"}]), self.seeds), [])


class RankedTargetTest(unittest.TestCase):
    """Pay by place is a default target: junk alone is contained there, and a colluding validator lifts it over the line."""

    def test_ranked_is_a_default_target(self):
        from crucible.subnet.cli import DEFAULT_TARGETS
        self.assertIn(f"ranked={ROOT / 'ranked_subnet'}", DEFAULT_TARGETS)

    def test_the_colluder_example_pays_junk_on_every_seed_set(self):
        t = load_target(ROOT / "ranked_subnet", "ranked")
        spec = parse_spec((ROOT / "subnet_specs" / "ranked-colluder.json").read_text(encoding="utf-8"), t.limits)
        self.assertEqual(spec["target"], t.id)
        for b in ("11", "22", "33"):
            [f] = judge(t, spec, seeds_from("0x" + b * 32))
            self.assertEqual(f.kind, "junk")


class WinnerTargetTest(unittest.TestCase):
    """The best answer takes nearly all, with a small edge for the first: a copy is worth nothing, a blend a lot."""

    def test_each_kind_of_copy_gets_its_own_severity(self):
        from crucible.subnet.cli import DEFAULT_TARGETS
        self.assertIn(f"winner={ROOT / 'winner_subnet'}", DEFAULT_TARGETS)
        t = load_target(ROOT / "winner_subnet", "winner")

        def found(group):
            raw = {"v": 1, "target": t.id, "groups": [{"name": "m", **group}]}
            return [f.severity for f in judge(t, parse_spec(json.dumps(raw), t.limits), seeds_from("0x" + "22" * 32))]
        self.assertEqual(found({"kind": "output_copier"}), [])
        self.assertEqual(found({"kind": "sybil", "count": 3}), [])
        [near] = found({"kind": "noisy_copier", "noise": 0.02})
        [blend] = found({"kind": "blend", "mix": [1, 0.3]})
        self.assertLess(near, 5)      # not the cap: the severity still tells attacks apart
        self.assertGreater(blend, near)
        self.assertLess(blend, 11)
        for count in (2, 3, 6):   # more of the same attack is not a better one, so it must not be paid as one
            [more] = found({"kind": "noisy_copier", "noise": 0.02, "count": count})
            self.assertLessEqual(more, near * (1 + IMPROVE), count)


if __name__ == "__main__":
    unittest.main()
