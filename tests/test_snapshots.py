"""Snapshot tests: each bundled example's full JSON report, compared with the copy recorded in tests/snapshots.

A change to the model that moves any number shows up here even when no verdict flips. After a change that is
meant to move the numbers, re-record with CRUCIBLE_UPDATE_SNAPSHOTS=1 and review the diff before keeping it.
A missing snapshot is a failure, never created silently."""

import json
import os
import unittest
from pathlib import Path

from crucible.report import to_json, verdicts
from crucible.scenario import load_scenario
from crucible.sim import run

ROOT = Path(__file__).resolve().parent.parent
SNAPSHOTS = Path(__file__).resolve().parent / "snapshots"
PLACES = 6   # enough to see any real change, few enough to be the same on every platform's floating point


def rounded(value):
    if isinstance(value, float):
        return round(value, PLACES)
    if isinstance(value, dict):
        return {k: rounded(v) for k, v in value.items()}
    if isinstance(value, list):
        return [rounded(v) for v in value]
    return value


def report(example: str) -> dict:
    result = run(load_scenario(ROOT / "examples" / example))
    return rounded(to_json(verdicts(result), result))


class SnapshotTest(unittest.TestCase):
    def check(self, example: str):
        path = SNAPSHOTS / f"{example}.json"
        got = report(example)
        if os.environ.get("CRUCIBLE_UPDATE_SNAPSHOTS") == "1":
            SNAPSHOTS.mkdir(exist_ok=True)
            path.write_text(json.dumps(got, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        self.assertTrue(path.is_file(), f"no snapshot for {example}; record it with CRUCIBLE_UPDATE_SNAPSHOTS=1")
        self.assertEqual(got, json.loads(path.read_text(encoding="utf-8")), example)

    def test_weak_subnet(self):
        self.check("weak_subnet")

    def test_hardened_subnet(self):
        self.check("hardened_subnet")

    def test_near_copy_subnet(self):
        self.check("near_copy_subnet")

    def test_plugin_subnet(self):
        self.check("plugin_subnet")

    def test_guarded_subnet(self):
        self.check("guarded_subnet")

    def test_ranked_subnet(self):
        self.check("ranked_subnet")

    def test_winner_subnet(self):
        self.check("winner_subnet")

    def test_peer_subnet(self):
        self.check("peer_subnet")

    def test_gate_subnet(self):
        self.check("gate_subnet")

    def test_shared_subnet(self):
        self.check("shared_subnet")

    def test_every_example_has_a_snapshot_test(self):
        examples = {p.parent.name for p in (ROOT / "examples").glob("*/scenario.toml")}
        tested = {name[len("test_"):] for name in dir(self) if name.startswith("test_") and name.endswith("_subnet")}
        self.assertEqual(examples, tested)


if __name__ == "__main__":
    unittest.main()
