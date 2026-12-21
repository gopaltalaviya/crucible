"""Scenario validation: every rule the loader enforces, and the run settings no other test reaches."""

import copy
import tempfile
import unittest
from pathlib import Path

import numpy as np

from crucible.cli import _value
from crucible.scenario import ScenarioError, build, load_scenario, override
from crucible.sim import World, run

WEAK = Path(__file__).resolve().parent.parent / "examples" / "weak_subnet" / "scenario.toml"


def weak_raw() -> dict:
    return copy.deepcopy(load_scenario(WEAK).raw)


def group(raw: dict, name: str) -> dict:
    return next(g for g in raw["group"] if g["name"] == name)


class ValidationTest(unittest.TestCase):
    def rejects(self, raw: dict, pattern: str, path: Path = WEAK):
        with self.assertRaisesRegex(ScenarioError, pattern):
            build(raw, path)

    def test_the_example_itself_is_valid(self):
        self.assertEqual(len(build(weak_raw(), WEAK).groups), 7)

    def test_integers_are_checked_for_type_and_range(self):
        for key, value in (("epochs", 0), ("epochs", 100_001), ("epochs", 2.5), ("epochs", "10"), ("epochs", True),
                           ("seed", -1), ("dim", 0), ("reshuffle_every", -1)):
            raw = weak_raw()
            raw["run"][key] = value
            self.rejects(raw, rf"{key} must be an integer in \[")

    def test_a_group_count_is_checked(self):
        raw = weak_raw()
        group(raw, "copycat")["count"] = 0
        self.rejects(raw, r"count must be an integer in \[1, 4096\]")

    def test_the_total_number_of_neurons_is_bounded(self):
        # each group may hold 4096, but twenty such groups would exhaust memory
        raw = weak_raw()
        group(raw, "copycat")["count"] = 4096
        self.rejects(raw, r"at most 4096 neurons in all")
        raw = weak_raw()
        group(raw, "copycat")["count"] = 4096 - sum(g.get("count", 1) for g in raw["group"] if g["name"] != "copycat")
        self.assertEqual(sum(g.count for g in build(raw, WEAK).groups), 4096)

    def test_scoring_must_name_a_file_and_a_function(self):
        for ref in ("scoring.py", "scoring.py:", ":score", ""):
            raw = weak_raw()
            raw["run"]["scoring"] = ref
            self.rejects(raw, "scoring must look like 'file.py:function'")

    def test_scoring_is_required(self):
        raw = weak_raw()
        del raw["run"]["scoring"]
        self.rejects(raw, r"\[run\] needs scoring")

    def test_a_missing_scoring_file_is_named(self):
        raw = weak_raw()
        raw["run"]["scoring"] = "nope.py:score"
        self.rejects(raw, "scoring file not found: nope.py")

    def test_a_scoring_path_that_is_a_folder_is_not_found(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "scoring.py").mkdir()
            raw = weak_raw()
            self.rejects(raw, "scoring file not found: scoring.py", Path(folder) / "scenario.toml")

    def test_a_scoring_name_that_is_not_a_function_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "scoring.py").write_text("score = 3\n", encoding="utf-8")
            self.rejects(weak_raw(), "scoring.py has no function 'score'", Path(folder) / "scenario.toml")

    def test_a_missing_scoring_function_is_named(self):
        raw = weak_raw()
        raw["run"]["scoring"] = "scoring.py:nope"
        self.rejects(raw, "scoring.py has no function 'nope'")

    def test_group_names_are_required_unique_and_without_dots(self):
        for bad in (None, "", "a.b", 7):
            raw = weak_raw()
            group(raw, "copycat")["name"] = bad
            self.rejects(raw, "every group needs a name without dots")
        raw = weak_raw()
        group(raw, "copycat")["name"] = "junk-miners"
        self.rejects(raw, "group names must be unique")

    def test_unknown_kinds_and_mixed_roles_are_refused(self):
        raw = weak_raw()
        group(raw, "copycat")["kind"] = "wizard"
        self.rejects(raw, "group copycat: unknown kind 'wizard'")
        raw = weak_raw()
        group(raw, "copycat")["stake"] = 100            # a miner kind with a stake is not a miner
        self.rejects(raw, "group copycat: unknown kind 'output_copier'")

    def test_validators_need_a_positive_numeric_stake(self):
        for stake in (0, -5, "1000", None, True, False, float("inf"), float("-inf"), float("nan")):
            raw = weak_raw()
            group(raw, "colluder")["stake"] = stake
            self.rejects(raw, "group colluder: validators need a positive, finite stake")

    def test_both_roles_are_required(self):
        raw = weak_raw()
        raw["group"] = [g for g in raw["group"] if g["kind"] not in ("honest", "weight_copier", "colluder")
                        or "stake" not in g]
        self.rejects(raw, "at least one miner group and one validator group")
        raw = weak_raw()
        raw["group"] = [g for g in raw["group"] if "stake" in g]
        self.rejects(raw, "at least one miner group and one validator group")

    def test_unknown_yuma_settings_are_refused(self):
        raw = weak_raw()
        raw["yuma"]["kapa"] = 0.5
        self.rejects(raw, r"\[yuma\]:")

    def test_toml_syntax_errors_name_the_file(self):
        with tempfile.TemporaryDirectory() as folder:
            bad = Path(folder) / "scenario.toml"
            bad.write_text("[run\nepochs = 1\n", encoding="utf-8")
            with self.assertRaisesRegex(ScenarioError, r"^scenario\.toml: "):
                load_scenario(bad)

    def test_override_keys_need_a_section(self):
        with self.assertRaisesRegex(ScenarioError, "override key must look like 'section.field'"):
            override(load_scenario(WEAK), "epochs", 5)
        with self.assertRaisesRegex(ScenarioError, "no group named 'ghost'"):
            override(load_scenario(WEAK), "ghost.count", 5)


class SettingsTest(unittest.TestCase):
    """Every setting is checked when the scenario loads: a bad value is a clear error, never a wrong verdict."""

    def rejects(self, raw: dict, pattern: str):
        with self.assertRaisesRegex(ScenarioError, pattern):
            build(raw, WEAK)

    def check(self, name: str, key: str, values, pattern: str, **first):
        for value in values:
            raw = weak_raw()
            group(raw, name).update(first)
            group(raw, name)[key] = value
            with self.subTest(group=name, key=key, value=value):
                self.rejects(raw, rf"group {name}: {pattern}")

    def test_unknown_run_settings_and_sections_are_refused(self):
        raw = weak_raw()
        raw["run"]["epoch"] = 7
        self.rejects(raw, r"unknown setting in \[run\]: 'epoch'")
        raw = weak_raw()
        raw["runs"] = {"epochs": 7}
        self.rejects(raw, r"unknown section 'runs'")

    def test_unknown_group_settings_are_refused(self):
        raw = weak_raw()
        group(raw, "honest-miners")["qualty"] = 0.5
        self.rejects(raw, r"group honest-miners: unknown setting 'qualty'")

    def test_a_setting_of_another_kind_is_kept_when_the_kind_changes(self):
        s = override(load_scenario(WEAK), "copy-validator.kind", "late_joiner")   # copy-validator keeps its lag
        self.assertEqual(next(g.kind for g in s.groups if g.name == "copy-validator"), "late_joiner")

    def test_qualities_are_numbers_from_0_to_1(self):
        bad = (-0.1, 1.5, float("nan"), "0.5", True)
        self.check("honest-miners", "quality_from", bad, r"quality_from must be a number in \[0, 1\]")
        self.check("honest-miners", "quality_to", bad, r"quality_to must be a number in \[0, 1\]")
        self.check("honest-miners", "quality", bad, r"quality must be a number in \[0, 1\]")
        self.check("sybil-ring", "quality", bad, r"quality must be a number in \[0, 1\]")
        self.check("honest-miners", "quality_from", (0.95,), "quality_from must not be above quality_to")

    def test_noise_and_boost_are_finite_and_not_negative(self):
        bad = (-0.01, float("inf"), float("nan"), "x", True)
        self.check("honest-validators", "noise", bad, "noise must be a finite number of at least 0")
        self.check("colluder", "boost", bad, "boost must be a finite number of at least 0", kind="self_dealer")

    def test_lag_and_join_are_whole_epochs(self):
        self.check("copy-validator", "lag", (0, -1, 1.5, True), r"lag must be an integer in \[1, 100000\]")
        self.check("copy-validator", "join", (-1, 2.5, True), r"join must be an integer in \[0, 100000\]",
                   kind="late_joiner")

    def test_targets_name_miner_groups(self):
        bad = ("junk-miners", [], ["jnk"], ["honest-validators"], [1])
        self.check("colluder", "targets", bad, "targets must be a non-empty list of miner group names")
        raw = weak_raw()
        del group(raw, "colluder")["targets"]
        self.rejects(raw, "group colluder: targets must be a non-empty list of miner group names")

    def test_max_validators_is_a_whole_number(self):
        for value in (1.5, True):
            raw = weak_raw()
            raw["yuma"]["max_validators"] = value
            with self.subTest(value=value):
                self.rejects(raw, r"\[yuma\]: max_validators must be an integer")

    def test_verdicts_need_honest_groups_to_measure_against(self):
        raw = weak_raw()
        group(raw, "honest-validators")["kind"] = "lazy"
        self.rejects(raw, "needs an honest validator group")
        raw = weak_raw()
        group(raw, "honest-miners")["kind"] = "junk"
        self.rejects(raw, "needs an honest miner group")


class RunSettingsTest(unittest.TestCase):
    def honest_qualities(self, world: World) -> list[float]:
        return [m.quality for m in world.honest]

    def test_reshuffle_every_permutes_honest_quality_on_schedule(self):
        s = override(override(load_scenario(WEAK), "run.reshuffle_every", 2), "run.epochs", 7)
        world = World(s)
        start = self.honest_qualities(world)
        seen = []
        for _ in range(7):
            world.weights()
            seen.append(self.honest_qualities(world))
            world.reveal(np.zeros(len(world.miners)), np.zeros(len(world.miners)))
        self.assertEqual(seen[0], start)                       # epoch 0 is never a reshuffle
        for t, q in enumerate(seen):
            self.assertEqual(sorted(q), sorted(start), t)        # the same qualities, handed out again
            if t % 2 == 1:                                     # epochs 1, 3, 5 keep what the one before had
                self.assertEqual(q, seen[t - 1], t)
        self.assertNotEqual(seen[2], seen[1])                  # epoch 2 is a reshuffle (seed 7)

    def test_no_reshuffle_keeps_every_quality(self):
        world = World(override(load_scenario(WEAK), "run.epochs", 5))
        start = self.honest_qualities(world)
        for _ in range(5):
            world.weights()
            world.reveal(np.zeros(len(world.miners)), np.zeros(len(world.miners)))
            self.assertEqual(self.honest_qualities(world), start)

    def test_a_fixed_quality_gives_every_honest_miner_the_same(self):
        s = override(load_scenario(WEAK), "honest-miners.quality", 0.7)
        self.assertEqual(set(self.honest_qualities(World(s))), {0.7})

    def test_scoring_that_returns_the_wrong_shape_or_nan_stops_the_run(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            (base / "scoring.py").write_text(
                "import numpy as np\n"
                "def short(outputs, order, truth):\n    return np.ones(len(outputs) - 1)\n"
                "def nan(outputs, order, truth):\n    s = np.ones(len(outputs)); s[0] = np.nan; return s\n",
                encoding="utf-8")
            for func, shape in (("short", r"\(13,\)"), ("nan", r"\(14,\)")):
                raw = weak_raw()
                raw["run"]["scoring"] = f"scoring.py:{func}"
                raw["run"]["epochs"] = 1
                with self.assertRaisesRegex(ValueError, rf"scoring must return 14 finite scores, got shape {shape}"):
                    run(build(raw, base / "scenario.toml"))


class CliValueTest(unittest.TestCase):
    def test_set_values_are_json_when_they_parse_and_text_otherwise(self):
        self.assertEqual(_value("4000"), 4000)
        self.assertEqual(_value("0.5"), 0.5)
        self.assertIs(_value("true"), True)
        self.assertEqual(_value('["junk-miners"]'), ["junk-miners"])
        self.assertEqual(_value("output_copier"), "output_copier")


if __name__ == "__main__":
    unittest.main()
