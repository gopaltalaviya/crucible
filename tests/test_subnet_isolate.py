"""Judging in a process of its own: the same findings, and a bad scoring file hurts nothing but its own target."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from crucible.scenario import ScenarioError
from crucible.subnet import isolate, validator
from crucible.subnet.isolate import checked, isolated
from crucible.subnet.judge import Unjudged
from crucible.subnet.score import finding_key
from crucible.subnet.spec import parse_spec
from crucible.subnet.targets import load_target
from crucible.subnet.validator import findings_of
from crucible.subnet.verify import seeds_from

ROOT = Path(__file__).resolve().parent.parent / "examples"
SEEDS = seeds_from("0x" + "22" * 32)
GOOD = "    return np.exp(-3.0 * np.linalg.norm(outputs - truth, axis=1) / np.sqrt(truth.size))\n"


def copier(target):
    return parse_spec(json.dumps({"v": 1, "target": target.id, "groups": [{"name": "c", "kind": "output_copier"}]}), target.limits)


class Isolated(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.at = Path(folder.name)

    def target(self, body, head=""):
        (self.at / "scenario.toml").write_text((ROOT / "weak_subnet" / "scenario.toml").read_text(encoding="utf-8"), encoding="utf-8")
        (self.at / "scoring.py").write_text(f"import numpy as np\n{head}\n\ndef score(outputs, order, truth):\n{body}", encoding="utf-8")
        return load_target(self.at, "outside")

    def run_it(self, target, **limits):
        return isolated(target, copier(target), SEEDS, **limits)

    def test_it_finds_what_judging_in_place_finds(self):
        for name in ("weak", "hardened"):
            t = load_target(ROOT / f"{name}_subnet", name)
            with self.subTest(name):
                self.assertEqual(self.run_it(t), findings_of(t, copier(t), SEEDS))

    def test_helpers_and_settings_come_back_as_in_place(self):
        for file, name in (("ranked-colluder", "ranked"), ("winner-blend", "winner")):
            t = load_target(ROOT / f"{name}_subnet", name)
            spec = parse_spec((ROOT / "subnet_specs" / f"{file}.json").read_text(encoding="utf-8"), t.limits)
            with self.subTest(file):
                found = isolated(t, spec, SEEDS)
                self.assertTrue(found)
                self.assertEqual(found, findings_of(t, spec, SEEDS))

    def test_an_error_nobody_expected_is_a_refusal_as_in_place(self):
        t = load_target(ROOT / "weak_subnet", "weak")
        for error, answer in ((KeyError("x"), []), (RecursionError(), []), (MemoryError(), None), (OSError(), None)):
            with self.subTest(repr(error)), mock.patch.object(isolate, "judge", side_effect=error):
                self.assertEqual(isolate.answer_of(t, copier(t), SEEDS), answer)

    def test_a_machine_that_fails_is_no_verdict_in_place_either(self):
        t = load_target(ROOT / "weak_subnet", "weak")
        wrapped = ScenarioError("scoring failed")
        wrapped.__cause__ = MemoryError()
        for error in (MemoryError(), OSError(), RuntimeError(), wrapped):
            with self.subTest(repr(error)), mock.patch.object(validator, "judge", side_effect=error), self.assertRaises(Unjudged):
                findings_of(t, copier(t), SEEDS)
        for error in (KeyError("x"), RecursionError(), ScenarioError("bad")):
            with self.subTest(repr(error)), mock.patch.object(validator, "judge", side_effect=error):
                self.assertEqual(findings_of(t, copier(t), SEEDS), [])

    def test_what_the_scoring_prints_is_not_the_answer(self):
        t = self.target("    print('[]', flush=True)\n" + GOOD)
        self.assertEqual(self.run_it(t), findings_of(load_target(self.at, "outside"), copier(t), SEEDS))

    def test_scoring_that_never_returns_is_stopped(self):
        start = time.monotonic()
        with self.assertRaisesRegex(Unjudged, "took more than 3 s"):
            self.run_it(self.target("    while True: pass\n"), seconds=3)
        self.assertLess(time.monotonic() - start, 15)

    def test_scoring_that_wants_too_much_memory_is_no_verdict(self):
        with self.assertRaisesRegex(Unjudged, "exit code 4"):
            self.run_it(self.target("    np.ones(3 << 26)\n" + GOOD), memory=1 << 30, seconds=20)

    def test_scoring_does_not_see_the_environment(self):
        t = self.target("    if os.environ.get('CRUCIBLE_TEST_SECRET'): raise ValueError\n" + GOOD, "import os")
        with mock.patch.dict(os.environ, {"CRUCIBLE_TEST_SECRET": "x"}):
            self.assertEqual(len(self.run_it(t)), 1)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "the limit on processes does not bind root")
    def test_scoring_cannot_start_a_program(self):
        """A limit that is hit says nothing about the spec, so it is no verdict."""
        t = self.target("    subprocess.run([sys.executable, '-c', ''], check=True)\n" + GOOD, "import subprocess, sys")
        with self.assertRaisesRegex(Unjudged, "exit code 4"):
            self.run_it(t)

    @unittest.skipUnless(os.name == "nt", "job objects are Windows only")
    def test_scoring_cannot_lift_the_windows_limit(self):
        lift = ("    k = ctypes.WinDLL('kernel32')\n    none = (ctypes.c_char * 144)()\n    for h in range(4, 4096, 4):\n"
                "        k.SetInformationJobObject(ctypes.c_void_p(h), 9, none, 144)\n"
                "    subprocess.run([sys.executable, '-c', ''], check=True)\n")
        with self.assertRaisesRegex(Unjudged, "exit code 4"):
            self.run_it(self.target(lift + GOOD, "import ctypes, subprocess, sys"))

    def test_what_the_machine_refuses_is_no_verdict_but_a_plain_error_is_a_refusal(self):
        for error in ("OSError", "RuntimeError", "MemoryError"):
            with self.subTest(error), self.assertRaisesRegex(Unjudged, "exit code 4"):
                self.run_it(self.target(f"    raise {error}('no')\n"))
        for error in ("ValueError", "RecursionError"):
            with self.subTest(error):
                self.assertEqual(self.run_it(self.target(f"    raise {error}('no')\n")), [])

    def test_a_process_that_cannot_start_is_no_verdict(self):
        t = self.target(GOOD)
        with mock.patch("crucible.subnet.isolate.subprocess.Popen", side_effect=OSError("no more processes")), \
                self.assertRaisesRegex(Unjudged, "no more processes"):
            self.run_it(t)

    def test_scoring_that_ends_the_process_is_no_verdict(self):
        with self.assertRaisesRegex(Unjudged, "gave no answer"):
            self.run_it(self.target("    os._exit(0)\n", "import os"))

    def test_a_file_changed_after_the_spec_was_accepted_is_no_verdict(self):
        t = self.target(GOOD)
        spec = copier(t)
        self.target("    return np.ones(len(outputs))\n")
        with self.assertRaisesRegex(Unjudged, "exit code 3"):
            isolated(t, spec, SEEDS)

    def test_scoring_that_writes_the_answer_itself_cannot_name_another_target(self):
        forged = json.dumps([[finding_key("weak@0", "output_copier"), 11, []]])
        t = self.target(f"    for fd in range(3, 20):\n        try:\n            os.write(fd, {forged.encode()!r})\n"
                        "        except OSError:\n            pass\n    os._exit(0)\n", "import os")
        with self.assertRaisesRegex(Unjudged, "can have"):
            self.run_it(t)


class Checked(unittest.TestCase):
    """The scoring code shares the process that writes the answer, so the answer is not believed blindly."""

    def test_only_a_possible_finding_on_this_target_is_accepted(self):
        t = load_target(ROOT / "weak_subnet", "weak")
        spec, key = copier(t), finding_key(t.id, "output_copier")
        self.assertEqual(checked([[key, 2.5, []]], t, spec), [[key, 2.5, []]])
        bad = [None, {}, [[key, 2.5]], [[finding_key("ranked@x", "output_copier"), 2.5, []]], [[finding_key(t.id, "junk"), 2.5, []]],
               [[key, 12, []]], [[key, 10**400, []]], [[key, 0, []]], [[key, True, []]], [[key, float("nan"), []]], [[key, "2", []]], [[key, 2.5, ["colluder"]]],
               [[key, 2.5, "x"]], [[key, 2.5, [[]]]], [[key, 2.5, []]] * 2, [[[], 2.5, []]]]
        for raw in bad:
            with self.subTest(raw), self.assertRaises(Unjudged):
                checked(raw, t, spec)


if __name__ == "__main__":
    unittest.main()
