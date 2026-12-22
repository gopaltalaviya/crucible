import json
import unittest
from pathlib import Path

from crucible.subnet.judge import judge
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


if __name__ == "__main__":
    unittest.main()
