"""Anyone can check a validator: its published evidence against the chain, with the validator's own judge."""

import copy
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from crucible.subnet import validator
from crucible.subnet.judge import Unjudged
from crucible.subnet.check import check, report
from crucible.subnet.validator import Validator
from tests.test_subnet_node import COPY, JUNK, NodeCase

RULES = {"cap": 5.0, "burn_uid": 0, "allow_private": True}
RING = [{"name": "r", "kind": "sybil", "count": 3}]


JUDGED: dict = {}


def judge_once(target, spec, seeds, real=validator.judge):
    """The real judge, remembering its answers: these tests replay the same few specs again and again."""
    key = (target.id, json.dumps(spec, sort_keys=True), seeds)
    if key not in JUDGED:
        JUDGED[key] = real(target, spec, seeds)
    return JUDGED[key]


class CheckTest(NodeCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(validator, "judge", judge_once)
        patch.start()
        self.addCleanup(patch.stop)
        self.miner(1, "alice", COPY, block=10)
        self.miner(2, "bob", COPY, block=20)
        self.miner(3, "carol", JUNK, block=30)
        self.v = self.validator()
        self.v.step()
        self.evidence = json.loads(Path(self.v.evidence).read_text(encoding="utf-8"))

    def problems(self, evidence):
        return [r.text for r in check(self.chain, {self.t.id: self.t}, evidence, **RULES) if r.level == "problem"]

    def edited(self, change):
        e = copy.deepcopy(self.evidence)
        change(e)
        return self.problems(e)

    def claim(self, e, hotkey):
        return next(c for name, c in e["claims"].items() if name.startswith(hotkey + ":"))

    def test_an_honest_validator_checks_out(self):
        self.assertEqual(self.problems(self.evidence), [])
        self.assertEqual({int(u): w for u, w in self.evidence["weights"].items()}, self.chain.weights)

    def test_no_verdict_is_neither_a_refusal_nor_a_lie(self):
        """The judging process can fail on one machine and not on another, so a failure must not decide anything."""
        def fails(target, spec, seeds):
            raise Unjudged("took too long")
        rows = check(self.chain, {self.t.id: self.t}, self.evidence, judging=fails, **RULES)
        self.assertEqual([r.text for r in rows if r.level == "problem"], [])
        self.assertEqual(sum("could not be replayed here" in r.text for r in rows if r.level == "unproven"), 3)
        self.assertEqual([r.text for r in rows if r.level == "ok"], ["weights: recomputed and equal (2 uids)"])
        self.assertEqual(sum("what the validator published" in r.text for r in rows if r.level == "unproven"), 3)

        v = Validator(self.chain, {self.t.id: self.t}, Path(self.dir.name) / "fails.json", burn_uid=0, cap=5.0,
                      allow_private=True, judging=fails)
        self.assertEqual(v.step(), {0: 1.0})
        self.assertEqual((v.settled, v.specs, len(v.tried)), ({}, {}, 3))
        v.judging = None      # the next round can: nothing was lost
        self.chain.block += 1
        self.assertEqual(v.step(), self.chain.weights)
        self.assertEqual({n: f for n, f in v.settled.items()}, self.v.settled)

    def test_a_spec_without_a_verdict_is_kept_when_its_miner_goes_silent(self):
        """The miner did its part. A failure on this machine must not cost it the finding, not even over a restart."""
        def fails(target, spec, seeds):
            raise Unjudged("took too long")
        file = Path(self.dir.name) / "kept.json"

        def node(judging):
            return Validator(self.chain, {self.t.id: self.t}, file, burn_uid=0, cap=5.0, allow_private=True, judging=judging)
        node(fails).step()
        self.chain.urls[1] = "http://127.0.0.1:9"        # nothing listens there
        self.chain.block += 1
        v = node(None)
        w = v.step()
        self.assertIn(1, w)
        self.assertNotIn(2, w)
        self.assertEqual(v.pending, {})

    def test_a_lie_about_weights_is_caught_without_a_replay(self):
        """The weights must follow from the findings the validator itself published, replayed or not."""
        def fails(target, spec, seeds):
            raise Unjudged("took too long")

        def problems(change):
            e = copy.deepcopy(self.evidence)
            change(e)
            return [r.text for r in check(self.chain, {self.t.id: self.t}, e, judging=fails, **RULES) if r.level == "problem"]

        def move(e):
            e["weights"]["2"] = e["weights"].pop("1")
            e["rounds"][-1][1] = dict(e["weights"])
        self.assertIn("weights: the rules give", " ".join(problems(move)))
        self.assertIn("not findings this spec can have", " ".join(problems(lambda e: self.claim(e, "alice").update(findings=[["x", 1, []]]))))

    def test_a_first_finder_judged_late_still_takes_the_pay_back(self):
        failed = []

        def first_fails(target, spec, seeds):
            if not failed:
                failed.append(1)
                raise Unjudged("took too long")
            return validator.findings_of(target, spec, seeds)
        v = Validator(self.chain, {self.t.id: self.t}, Path(self.dir.name) / "late.json", burn_uid=0, cap=5.0,
                      allow_private=True, judging=first_fails)
        self.assertIn(2, v.step())      # alice's try gave no verdict, so for now bob looks first
        self.chain.block += 1
        w = v.step()
        self.assertIn(1, w)
        self.assertNotIn(2, w)

    def test_moving_weight_is_caught(self):
        def move(e):
            e["weights"]["2"] = e["weights"].pop("1")
        self.assertTrue(any("weights" in p for p in self.edited(move)))

    def test_an_invented_finding_is_caught(self):
        def invent(e):
            self.claim(e, "carol")["findings"] = self.claim(e, "alice")["findings"]
        self.assertTrue(any("carol" in p for p in self.edited(invent)))

    def test_a_denied_finding_is_caught_even_with_matching_weights(self):
        def deny(e):
            self.claim(e, "alice")["findings"] = []
            e["weights"] = {"0": e["weights"]["0"], "2": e["weights"]["1"]}
        self.assertTrue(any("alice" in p for p in self.edited(deny)))

    def test_a_swapped_spec_is_caught(self):
        def swap(e):
            self.claim(e, "alice")["spec"] = self.claim(e, "carol")["spec"]
        self.assertTrue(any("alice" in p and "commit" in p for p in self.edited(swap)))

    def test_a_dropped_commitment_is_caught(self):
        def drop(e):
            e["claims"] = {n: c for n, c in e["claims"].items() if not n.startswith("alice:")}
            e["weights"] = {"0": e["weights"]["0"], "2": e["weights"]["1"]}
        self.assertTrue(any("weights" in p for p in self.edited(drop)))     # nothing newer than alice may be paid

    def test_an_invented_commitment_is_caught(self):
        def add(e):
            e["claims"]["mallory:5:" + "a" * 64] = self.claim(e, "alice")
        self.assertTrue(any("mallory" in p for p in self.edited(add)))

    def test_a_miner_called_silent_is_named_because_only_the_validator_saw_it(self):
        self.chain.urls[1] = "http://127.0.0.1:9"
        v = Validator(self.chain, {self.t.id: self.t}, Path(self.dir.name) / "other.json", burn_uid=0, cap=5.0,
                      allow_private=True)
        v.step()
        self.assertIn(2, self.chain.weights)
        e = json.loads(v.evidence.read_text(encoding="utf-8"))
        rows = check(self.chain, {self.t.id: self.t}, e, **RULES)
        self.assertEqual([r.text for r in rows if r.level == "problem"], [])
        self.assertTrue(any("alice" in r.text for r in rows if r.level == "unproven"))

    def test_damaged_evidence_is_a_problem_not_a_crash(self):
        for change in (lambda e: e.pop("claims"), lambda e: e.update(claims=[]), lambda e: e.update(block="x"),
                       lambda e: e.update(weights={"a": 1}), lambda e: e.update(cap=0),
                       lambda e: self.claim(e, "alice").update(nonce="zz"), lambda e: self.claim(e, "alice").update(spec=3),
                       lambda e: self.claim(e, "alice").update(findings=[["k"]])):
            self.assertTrue(self.edited(change))
        self.assertTrue(self.problems([]))

    def test_report_exit_code(self):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(report(check(self.chain, {self.t.id: self.t}, self.evidence, on_chain=self.chain.weights, **RULES)), 0)
            bad = {**self.evidence, "weights": {"2": 1.0}}
            self.assertEqual(report(check(self.chain, {self.t.id: self.t}, bad, **RULES)), 1)
        self.assertIn("problem", out.getvalue())

    def test_a_silent_miner_is_asked_at_its_address_of_today(self):
        self.miner(4, "dave", RING, block=5)
        today, read = dict(self.chain.urls), self.chain.commitments

        def commitments(block):          # the address moved after the evidence was written
            self.chain.urls = today if block > self.evidence["block"] else {**today, 4: "http://127.0.0.1:9"}
            return read(block)
        self.chain.commitments = commitments
        self.chain.block += 5
        rows = check(self.chain, {self.t.id: self.t}, self.evidence, **RULES)
        self.assertTrue(any("dave" in r.text and "answers now" in r.text for r in rows))

    def test_a_commitment_the_validator_had_not_judged_holds_back_what_is_newer(self):
        self.miner(4, "dave", RING, block=5)
        rows = check(self.chain, {self.t.id: self.t}, self.evidence, **RULES)
        self.assertTrue(any(r.level == "unproven" and "dave" in r.text for r in rows))
        self.assertTrue(any(r.level == "problem" and "weights" in r.text for r in rows))


if __name__ == "__main__":
    unittest.main()
