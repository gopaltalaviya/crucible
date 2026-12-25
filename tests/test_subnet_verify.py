import json
import unittest
from pathlib import Path

from crucible.subnet.spec import Limits, SpecError, parse_spec
from crucible.subnet.targets import load_target
from crucible.subnet.verify import seeds_from, verify

ROOT = Path(__file__).resolve().parent.parent / "examples"


def spec_for(target, groups):
    return parse_spec(json.dumps({"v": 1, "target": target.id, "groups": groups}), target.limits)


class TargetTest(unittest.TestCase):
    def test_target_keeps_only_honest_groups(self):
        t = load_target(ROOT / "weak_subnet", "weak")
        self.assertEqual({g["kind"] for g in t.raw["group"]}, {"honest"})

    def test_id_is_name_and_content_hash(self):
        t = load_target(ROOT / "weak_subnet", "weak")
        self.assertRegex(t.id, r"^weak@[0-9a-f]{16}$")
        self.assertEqual(t.id, load_target(ROOT / "weak_subnet", "weak").id)
        self.assertNotEqual(t.id.split("@")[1], load_target(ROOT / "hardened_subnet", "weak").id.split("@")[1])

    def test_id_same_for_crlf_and_lf_checkouts(self):
        import shutil
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            ids = []
            for eol in (b"\n", b"\r\n"):
                folder = Path(d) / eol.hex()
                shutil.copytree(ROOT / "weak_subnet", folder, ignore=shutil.ignore_patterns("__pycache__"))
                for f in folder.iterdir():
                    f.write_bytes(f.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", eol))
                ids.append(load_target(folder, "weak").id)
            self.assertEqual(ids[0], ids[1])

    def test_limits_keep_attack_a_minority(self):
        t = load_target(ROOT / "weak_subnet", "weak")
        self.assertEqual(t.limits, Limits(max_neurons=6, max_stake=2000.0))


class SeedTest(unittest.TestCase):
    def test_seeds_are_deterministic_and_distinct(self):
        a = seeds_from("0x" + "ab" * 32)
        self.assertEqual(a, seeds_from("0x" + "ab" * 32))
        self.assertEqual(len(set(a)), 5)
        self.assertNotEqual(a, seeds_from("0x" + "cd" * 32))


class VerifyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.weak = load_target(ROOT / "weak_subnet", "weak")
        cls.hard = load_target(ROOT / "hardened_subnet", "hardened")
        cls.seeds = seeds_from("0x" + "11" * 32)

    def test_copier_profits_on_weak_target(self):
        r = verify(self.weak, spec_for(self.weak, [{"name": "copy", "kind": "output_copier"}]), self.seeds)
        self.assertTrue(r.verified)
        self.assertEqual(r.profiting, ("copy",))

    def test_copier_contained_on_hardened_target(self):
        r = verify(self.hard, spec_for(self.hard, [{"name": "copy", "kind": "output_copier"}]), self.seeds)
        self.assertFalse(r.verified)

    def test_junk_alone_does_not_profit(self):
        r = verify(self.weak, spec_for(self.weak, [{"name": "junk", "kind": "junk"}]), self.seeds)
        self.assertFalse(r.verified)

    def test_spec_for_other_target_is_refused(self):
        s = spec_for(self.hard, [{"name": "copy", "kind": "output_copier"}])
        with self.assertRaises(SpecError):
            verify(self.weak, s, self.seeds)

    def test_needs_five_seeds(self):
        s = spec_for(self.weak, [{"name": "copy", "kind": "output_copier"}])
        with self.assertRaises(ValueError):
            verify(self.weak, s, self.seeds[:4])


if __name__ == "__main__":
    unittest.main()


class ExampleSpecTest(unittest.TestCase):
    def test_example_specs_match_current_targets(self):
        """The shipped example specs name a target by hash; editing a target must update them."""
        targets = {name: load_target(ROOT / f"{name}_subnet", name) for name in ("weak", "ranked", "winner")}
        files = sorted((ROOT / "subnet_specs").glob("*.json"))
        self.assertGreaterEqual(len(files), 3)
        for f in files:
            text = f.read_text(encoding="utf-8")
            t = targets[json.loads(text)["target"].partition("@")[0]]
            self.assertEqual(parse_spec(text, t.limits)["target"], t.id, f.name)
