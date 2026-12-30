"""Pay must not depend on luck, on order tricks or on who is still registered, and `check` must not take a validator's word."""

import copy
import json
import unittest
from pathlib import Path
from unittest import mock

from crucible.subnet.check import check
from crucible.subnet.judge import judge
from crucible.subnet.score import Ledger
from crucible.subnet.spec import MAX_GROUPS, SpecError, parse_spec
from crucible.subnet.targets import load_target
from crucible.subnet.validator import Validator
from crucible.subnet.verify import seeds_from
from tests.test_subnet_node import COPY, NodeCase

ROOT = Path(__file__).resolve().parent.parent / "examples"
BLEND = {"name": "m", "kind": "blend", "mix": [1, 1, 1, 1, 1, 1], "noise": 0.13}
HELP = {"name": "h", "kind": "colluder", "stake": 2000, "targets": ["m"]}


def noisy(noise):
    return {"name": "m", "kind": "noisy_copier", "noise": noise}


def spec(t, *groups):
    return parse_spec(json.dumps({"v": 1, "target": t.id, "groups": list(groups)}), t.limits)


def block(n):
    return seeds_from(f"{n:064x}")


class LuckTest(unittest.TestCase):
    def test_the_same_attack_has_the_same_severity_at_every_block(self):
        t = load_target(ROOT / "guarded_subnet", "guarded")
        found = {tuple((f.key, f.severity, f.helpers) for f in judge(t, spec(t, BLEND), block(n))) for n in range(20, 26)}
        self.assertEqual(len(found - {()}), 1)

    def test_names_and_order_change_nothing(self):
        """Names feed the random draws of a simulation, so without care a miner could try names until one is lucky."""
        t = load_target(ROOT / "ranked_subnet", "ranked")
        found = set()
        for name in ("a", "zz-9"):
            groups = [{"name": name, "kind": "junk"}, {"name": name + "y", "kind": "output_copier"},
                      {"name": name + "x", "kind": "self_dealer", "stake": 2000, "boost": 100, "targets": [name, name + "y"]}]
            for order in (groups, groups[::-1]):
                rows = judge(t, spec(t, *order), block(1))
                self.assertTrue({f.group for f in rows} <= {name, name + "x", name + "y"})
                found.add(tuple(sorted((f.key, f.severity, f.helpers) for f in rows)))
        self.assertEqual(len(found), 1)
        self.assertTrue(all(found))

    def test_a_group_alone_replays_as_it_did_beside_one_that_was_removed(self):
        t = load_target(ROOT / "ranked_subnet", "ranked")
        junk = {"name": "m", "kind": "junk"}
        idle = {"name": "a", "kind": "colluder", "stake": 0.001, "targets": ["m"]}
        self.assertEqual({f.key for f in judge(t, spec(t, junk), block(50))},
                         {f.key for f in judge(t, spec(t, junk, idle), block(50))})

    def test_junk_alone_is_never_a_finding_on_a_default_target(self):
        for name in ("weak", "hardened", "guarded", "ranked", "winner", "peer", "gate", "shared"):
            t = load_target(ROOT / f"{name}_subnet", name)
            for n in range(6):
                self.assertEqual(judge(t, spec(t, {"name": "m", "kind": "junk"}), block(n)), [], (name, n))


class LedgerTest(unittest.TestCase):
    def pay(self, *entries):
        ledger = Ledger()
        for b, (who, severity, helpers) in enumerate(entries):
            ledger.add("k", who, severity, b, helpers)
        out = {}
        for _, who, credit in ledger.credits():
            out[who] = round(out.get(who, 0) + credit, 6)
        return out

    def test_an_attack_that_needs_less_help_takes_over(self):
        self.assertEqual(self.pay(("mallory", 1.3, ("colluder",)), ("finder", 3.3, ())), {"mallory": 0, "finder": 3.3})

    def test_what_only_the_helped_attack_reaches_stays_with_its_finder(self):
        self.assertEqual(self.pay(("a", 5, ("colluder",)), ("b", 1.5, ())), {"a": 3.5, "b": 1.5})

    def test_a_ladder_is_taken_over_from_the_bottom(self):
        self.assertEqual(self.pay(("a", 2, ("x",)), ("b", 5, ("x",)), ("c", 3, ())), {"a": 0, "b": 2, "c": 3})

    def test_total_pay_is_the_best_severity_whatever_is_sold(self):
        steps = (("a", 1.0, ("x", "y")), ("a", 2.0, ("x",)), ("a", 1.5, ()), ("a", 1.7, ()), ("a", 4.0, ("x",)))
        self.assertEqual(self.pay(*steps), {"a": 2.0})      # 4.0 came last with more help: not an improvement

    def test_more_or_other_help_never_improves(self):
        self.assertEqual(self.pay(("a", 1.5, ("x",)), ("b", 9, ("y",)), ("c", 9, ("x", "y"))), {"a": 1.5, "b": 0, "c": 0})


class SpoiledFirstTest(NodeCase):
    def test_a_spoiled_copy_committed_first_takes_nothing_from_the_finder(self):
        self.t = load_target(ROOT / "hardened_subnet", "hardened")
        self.miner(2, "finder", [noisy(0.02)], block=20)
        self.validator().step()
        alone = self.chain.weights[2]
        self.miner(1, "mallory", [noisy(0.9), HELP], block=10)
        self.validator().step()
        self.assertEqual(self.chain.weights.get(2), alone)
        self.assertNotIn(1, self.chain.weights)

    def test_a_copy_is_not_paid_when_the_finder_is_deregistered(self):
        self.miner(1, "finder", COPY, block=10)
        self.miner(2, "mallory", COPY, block=20)
        v = self.validator()
        v.step()
        self.chain.commits = [c for c in self.chain.commits if c[1] != "finder"]
        self.chain.block += 10
        v.step()
        self.assertEqual(self.chain.weights, {0: 1.0})
        e = json.loads(v.evidence.read_text(encoding="utf-8"))
        rows = check(self.chain, {self.t.id: self.t}, e, cap=5.0, burn_uid=0, allow_private=True)
        self.assertEqual([r.text for r in rows if r.level == "problem"], [])


class LeftTheSubnetTest(NodeCase):
    """The chain still shows the commitment of a hotkey that lost its place, so nobody has to remember it."""

    def setUp(self):
        super().setUp()
        self.miner(1, "finder", COPY, block=10)
        self.miner(2, "mallory", COPY, block=20)
        self.old = self.validator()
        self.old.step()
        self.chain.commits = [(None if h == "finder" else u, h, b, t) for u, h, b, t in self.chain.commits]
        self.chain.urls.pop(1)

    def late(self, *peers):
        return Validator(self.chain, {self.t.id: self.t}, Path(self.dir.name) / "late.json", burn_uid=0, cap=5.0,
                         allow_private=True, peers=peers)

    def levels(self, v):
        e = json.loads(v.evidence.read_text(encoding="utf-8"))
        return [(r.level, r.text) for r in check(self.chain, {self.t.id: self.t}, e, cap=5.0, burn_uid=0, allow_private=True,
                                                 on_chain=self.chain.weights)]

    def test_it_is_remembered_for_as_long_as_the_chain_shows_it(self):
        self.chain.block += 40000
        self.old.step()
        self.assertNotIn(2, self.chain.weights)

    def test_a_late_validator_learns_the_spec_from_another_ones_evidence(self):
        self.old.step()
        expected = self.chain.weights
        late = self.late(self.old.evidence)
        late.step()
        self.assertEqual(self.chain.weights, expected)
        self.assertEqual({level for level, _ in self.levels(late)}, {"ok"})

    def test_without_it_check_says_that_something_is_missing(self):
        late = self.late()
        late.step()
        self.assertTrue(any(level == "unproven" and "finder" in text for level, text in self.levels(late)))

    def test_a_peer_is_not_trusted(self):
        e = json.loads(self.old.evidence.read_text(encoding="utf-8"))
        name = next(n for n in e["claims"] if n.startswith("finder:"))
        e["claims"][name]["findings"] = [["invented", 9.0, []]]
        lie = Path(self.dir.name) / "lie.json"
        lie.write_text(json.dumps(e), encoding="utf-8")
        late = self.late(lie)
        late.step()
        self.assertEqual(late.settled[name], self.old.settled[name])         # judged here, not believed
        e["claims"][name]["nonce"] = "00" * 16
        lie.write_text(json.dumps(e), encoding="utf-8")
        (Path(self.dir.name) / "late.json").unlink()
        late.evidence.unlink()       # a new validator has neither file
        late = self.late(lie)
        late.step()
        self.assertNotIn(name, late.settled)

    def test_broken_peer_files_are_ignored(self):
        bad = Path(self.dir.name) / "bad.json"
        for text in ("", "[]", '{"claims": 3}', '{"claims": {"x": 1}}'):
            bad.write_text(text, encoding="utf-8")
            self.assertTrue(self.late(bad, Path(self.dir.name) / "missing.json").step())

    def test_a_bad_peer_does_not_hide_a_good_one(self):
        e = json.loads(self.old.evidence.read_text(encoding="utf-8"))
        name = next(n for n in e["claims"] if n.startswith("finder:"))
        e["claims"][name] = {"spec": "{}", "nonce": "00"}
        bad = Path(self.dir.name) / "bad.json"
        bad.write_text(json.dumps(e), encoding="utf-8")
        for order in ((bad, self.old.evidence), (self.old.evidence, bad)):
            (Path(self.dir.name) / "late.json").unlink(missing_ok=True)
            late = self.late(*order)
            late.step()
            self.assertIn(name, late.settled)

    def test_a_peer_file_over_the_limit_is_ignored(self):
        with mock.patch("crucible.subnet.validator.MAX_PEER", 10):
            late = self.late(self.old.evidence)
            late.step()
        self.assertFalse(any(n.startswith("finder:") for n in late.settled))

    def test_a_miner_that_answers_only_one_validator_is_judged_by_both(self):
        self.miner(3, "carol", [{"name": "r", "kind": "sybil", "count": 3}], block=30)
        self.old.step()
        self.chain.urls.pop(3)
        self.late(self.old.evidence).step()
        self.assertGreater(self.chain.weights.get(3, 0), 0)


class BoundsTest(NodeCase):
    def test_a_spec_is_small_enough_to_judge(self):
        self.assertEqual(MAX_GROUPS, 4)

    def test_a_huge_whole_number_is_refused_not_a_crash(self):
        with self.assertRaises(SpecError):
            parse_spec(json.dumps({"v": 1, "target": self.t.id, "groups": [noisy(10**400)]}), self.t.limits)

    def test_a_padded_nonce_or_spec_is_not_kept(self):
        self.miner(1, "alice", COPY, block=10)
        [file] = (Path(self.dir.name) / "alice").glob("*.json")
        reply = json.loads(file.read_text(encoding="utf-8"))
        file.write_text(json.dumps({**reply, "nonce": reply["nonce"] + " " * 9000}), encoding="utf-8")
        v = self.validator()
        v.step()
        self.assertEqual(v.specs, {})
        file.write_text(json.dumps({**reply, "spec": reply["spec"] + " " * 5000}), encoding="utf-8")
        v.step()
        [kept] = v.specs.values()
        self.assertLess(len(kept["spec"]), 500)

    def test_findings_from_other_rules_are_judged_again(self):
        self.miner(1, "alice", COPY, block=10)
        v = self.validator()
        v.step()
        s = json.loads(v.state.read_text(encoding="utf-8"))
        v.state.write_text(json.dumps({**s, "rules": s["rules"] - 1}), encoding="utf-8")
        self.assertEqual(self.validator().settled, {})


class CheckTrustsNobodyTest(NodeCase):
    def setUp(self):
        super().setUp()
        self.miner(1, "finder", COPY, block=10)
        self.miner(2, "mallory", COPY, block=20)
        v = self.validator()
        v.step()
        self.evidence = json.loads(v.evidence.read_text(encoding="utf-8"))

    def levels(self, evidence, **kw):
        rows = check(self.chain, {self.t.id: self.t}, evidence, **{"cap": 5.0, "burn_uid": 0, "allow_private": True, **kw})
        return {r.level for r in rows}

    def test_honest_evidence_is_only_ok(self):
        self.assertEqual(self.levels(self.evidence, on_chain=self.chain.weights), {"ok"})

    def test_the_validator_cannot_choose_the_rules(self):
        self.assertIn("problem", self.levels(self.evidence, cap=7.0))
        self.assertIn("problem", self.levels(self.evidence, burn_uid=3))

    def test_other_weights_on_chain_are_a_problem_unless_they_may_be_older(self):
        self.assertIn("problem", self.levels(self.evidence, on_chain={2: 1.0}))
        e = {**self.evidence, "rounds": [[40, {"2": 1.0}], *self.evidence["rounds"]]}
        self.assertNotIn("problem", self.levels(e, on_chain={2: 1.0}, lag=50))
        self.assertIn("unproven", self.levels(e, on_chain={2: 1.0}, lag=50))
        self.assertIn("unproven", self.levels(self.evidence))        # not compared at all

    def test_hidden_weights_must_be_ones_the_validator_listed(self):
        now = self.chain.block
        listed = [[now - 90, {"1": 1.0}], [now - 60, {"3": 1.0}], *self.evidence["rounds"]]
        e = {**self.evidence, "rounds": listed}

        def said(on_chain, evidence=e, lag=50):
            [row] = [r for r in check(self.chain, {self.t.id: self.t}, evidence, cap=5.0, burn_uid=0, allow_private=True,
                                      on_chain=on_chain, lag=lag) if r.text.startswith("weights on chain")]
            return row.level
        self.assertEqual(said(self.chain.weights), "ok")
        self.assertEqual(said({3: 1.0}), "unproven")            # still in force 50 blocks ago
        self.assertEqual(said({1: 1.0}), "problem")             # replaced before that
        self.assertEqual(said({2: 1.0}), "problem")             # never set by the rules
        self.assertEqual(said({}), "unproven")                  # nothing revealed yet
        self.assertEqual(said({2: 1.0}, self.evidence), "unproven")      # a new validator: its list is too short to tell

    def test_the_list_of_weights_must_be_there_and_end_with_the_published_ones(self):
        good = self.evidence["rounds"]
        for bad in (None, [], [[1]], "x", [[5, {"0": 1.0}]], [*good, [99, {"2": 1.0}]], [good[-1], good[-1]], [[10**9, good[-1][1]]]):
            self.assertIn("problem", self.levels({**self.evidence, "rounds": bad}), bad)

    def test_the_list_grows_only_when_the_weights_change_and_survives_a_restart(self):
        v = self.validator()
        v.step()
        self.assertEqual(len(v.rounds), 1)
        self.miner(3, "carol", [{"name": "r", "kind": "sybil", "count": 3}], block=30)
        self.chain.block += 1
        v.step()
        self.assertEqual([r[1] for r in self.validator().rounds][-1], {str(u): w for u, w in self.chain.weights.items()})
        self.assertEqual(len(v.rounds), 2)

    def test_two_rounds_at_one_block_are_no_fault(self):
        """After a quick restart, or while the chain finalizes nothing."""
        v = self.validator()
        self.chain.urls[3], self.chain.urls[1] = self.chain.urls[1], "http://127.0.0.1:9"
        v.settled.clear()
        v.rounds.clear()
        v.step()
        self.chain.urls[1] = self.chain.urls[3]
        v.step()
        e = json.loads(v.evidence.read_text(encoding="utf-8"))
        self.assertEqual(self.levels(e, on_chain=self.chain.weights), {"ok"})

    def test_weights_the_chain_refused_are_not_listed(self):
        v, take = self.validator(), self.chain.set_weights
        v.step()
        before = list(v.rounds)
        self.miner(3, "carol", [{"name": "r", "kind": "sybil", "count": 3}], block=30)
        self.chain.block += 1

        def refuse(w):
            raise ConnectionError("rate limit")
        self.chain.set_weights = refuse
        with self.assertRaises(ConnectionError):
            v.step()
        self.assertEqual(self.validator().rounds, before)
        self.chain.set_weights = take
        self.chain.block += 500
        v.step()
        self.assertEqual([at for at, _ in self.validator().rounds][-1], self.chain.block)

    def test_weights_that_come_too_soon_change_nothing_that_is_published(self):
        """Subnets let a validator set weights only every so many blocks. The evidence stays with what the chain holds."""
        v, take = self.validator(), self.chain.set_weights
        v.step()
        published, before = v.evidence.read_bytes(), list(v.rounds)
        self.miner(3, "carol", [{"name": "r", "kind": "sybil", "count": 3}], block=30)
        self.chain.block += 1
        self.chain.set_weights = lambda w: False
        self.assertIn(3, v.step())                      # judged all the same
        self.assertFalse(v.sent)
        self.assertEqual((v.evidence.read_bytes(), v.rounds), (published, before))
        self.chain.set_weights = take
        v.step()
        self.assertTrue(v.sent)
        self.assertEqual(len(v.rounds), 2)

    def test_a_listed_round_that_the_rules_do_not_give_is_named(self):
        e = {**self.evidence, "rounds": [[90, {"2": 1.0}], *self.evidence["rounds"]]}
        rows = check(self.chain, {self.t.id: self.t}, e, cap=5.0, burn_uid=0, allow_private=True, on_chain={2: 1.0}, lag=50)
        [row] = [r for r in rows if r.text.startswith("weights on chain")]
        self.assertEqual(row.level, "unproven")
        self.assertIn("the rules give", row.text)

    def test_old_evidence_is_a_problem(self):
        self.chain.block += 5000
        self.assertIn("problem", self.levels(self.evidence, on_chain=self.chain.weights))

    def test_a_finder_called_silent_or_left_out_is_never_fully_checked(self):
        name = next(n for n in self.evidence["claims"] if n.startswith("finder:"))
        silent = copy.deepcopy(self.evidence)
        silent["claims"][name] = None
        left_out = copy.deepcopy(self.evidence)
        del left_out["claims"][name]
        left_out["weights"] = {"0": 1.0}
        for e in (silent, left_out):
            rows = check(self.chain, {self.t.id: self.t}, e, cap=5.0, burn_uid=0, allow_private=True, on_chain=None)
            self.assertTrue(any(r.level == "unproven" and "answers now" in r.text and "finder" in r.text for r in rows), rows)


if __name__ == "__main__":
    unittest.main()
