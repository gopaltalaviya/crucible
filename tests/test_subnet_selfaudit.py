"""The subnet's own reward mechanism, attacked. Each test is one way a miner might be paid for nothing new.

The README's self-audit table lists these attacks; every row there has a test here."""

import json
import unittest
from pathlib import Path

from crucible.subnet.judge import judge
from crucible.subnet.spec import parse_spec
from crucible.subnet.targets import load_target
from crucible.subnet.validator import BUDGET, Validator
from crucible.subnet.verify import seeds_from
from tests.test_subnet_node import COPY, JUNK, NodeCase

ROOT = Path(__file__).resolve().parent.parent
SEEDS = seeds_from("0x" + "5a" * 32)
COPIER = {"name": "m", "kind": "output_copier"}
RING = {"name": "m", "kind": "sybil", "count": 3}
DEALER = {"name": "d", "kind": "self_dealer", "stake": 2000, "boost": 100, "targets": ["m"]}


def noisy(noise):
    return {"name": "m", "kind": "noisy_copier", "noise": noise}


class KeyTest(unittest.TestCase):
    """One hole in a target is one finding, however it is dressed up."""

    @classmethod
    def setUpClass(cls):
        cls.weak = load_target(ROOT / "examples" / "weak_subnet", "weak")
        cls.hard = load_target(ROOT / "examples" / "hardened_subnet", "hardened")

    def find(self, target, *groups):
        spec = parse_spec(json.dumps({"v": 1, "target": target.id, "groups": list(groups)}), target.limits)
        return {f.kind: f for f in judge(target, spec, SEEDS)}

    def test_relabelled_copier_is_the_same_finding(self):
        plain = self.find(self.weak, COPIER)["output_copier"]
        for noise in (0, 1e-9, 0.02):
            [again] = self.find(self.weak, noisy(noise)).values()
            self.assertEqual(again.key, plain.key, noise)

    def test_noise_is_its_own_finding_where_a_plain_copy_is_contained(self):
        self.assertEqual(self.find(self.hard, COPIER), {})
        self.assertEqual(list(self.find(self.hard, noisy(0.02))), ["noisy_copier"])

    def test_self_dealing_is_one_finding_whoever_the_partner_is(self):
        crowd = {"name": "m", "kind": "junk", "count": 3}
        for target, partners in ((self.weak, (COPIER, noisy(0), noisy(0.02), RING, crowd)),
                                 (self.hard, (noisy(0.02), RING, crowd))):
            keys = {self.find(target, p, DEALER)["self_dealer"].key for p in partners}
            self.assertEqual(len(keys), 1, target.name)

    def test_different_holes_stay_different_findings(self):
        copy = self.find(self.weak, COPIER)["output_copier"].key
        ring = self.find(self.weak, RING)["sybil"].key
        deal = self.find(self.weak, COPIER, DEALER)["self_dealer"].key
        self.assertEqual(len({copy, ring, deal}), 3)

    def test_helpers_the_attack_does_not_need_never_raise_its_severity(self):
        plain = self.find(self.weak, COPIER)["output_copier"].severity
        for helper in ({"name": "h", "kind": "colluder", "stake": 2000, "targets": ["m"]}, DEALER,
                       {"name": "h", "kind": "weight_copier", "stake": 1000}):
            padded = self.find(self.weak, COPIER, helper)["output_copier"].severity
            self.assertEqual(padded, plain, helper["kind"])


    def test_a_weakened_attack_that_needs_help_is_still_the_same_finding(self):
        helpers = ([{"name": "h", "kind": "colluder", "stake": 2000, "targets": ["m"]}], [DEALER],
                   [{**DEALER, "stake": 1000}, {"name": "z", "kind": "lazy", "stake": 1000}])
        for target, noise in ((self.weak, 0.9), (self.hard, 0.9)):
            plain = self.find(target, noisy(0.02))
            [kind] = plain
            for extra in helpers:
                for f in self.find(target, noisy(noise), *extra).values():
                    if f.kind in ("noisy_copier", "output_copier"):
                        self.assertEqual(f.key, plain[kind].key, (target.name, extra))
        dealer = self.find(self.weak, COPIER, DEALER)["self_dealer"].key
        weak_dealer = self.find(self.weak, noisy(0.3), {**DEALER, "stake": 1000},
                                {"name": "h", "kind": "colluder", "stake": 1000, "targets": ["m"]})
        self.assertEqual({f.key for f in weak_dealer.values() if f.kind == "self_dealer"} - {dealer}, set())

    def test_a_helper_needed_only_by_the_noisy_form_is_padding(self):
        plain = self.find(self.weak, COPIER)["output_copier"]
        helped = self.find(self.weak, noisy(0.9), {"name": "h", "kind": "colluder", "stake": 2000, "targets": ["m"]})
        self.assertEqual(helped["output_copier"].severity, plain.severity)


class PayTest(NodeCase):
    """The whole validator loop over HTTP, with attackers next to an honest finder."""

    def pay(self, rounds=1):
        v = self.validator()
        for _ in range(rounds):
            v.step()
            self.chain.block += 360
        return self.chain.weights

    def test_dead_miners_cannot_block_the_queue(self):
        for i in range(2 * BUDGET):
            self.miner(100 + i, f"dead{i}", COPY, block=5, serve=False)
        self.miner(1, "alice", COPY, block=10)
        self.assertGreater(self.pay(rounds=3).get(1, 0), 0)

    def test_a_miner_that_was_down_is_still_judged_later(self):
        self.miner(1, "alice", COPY, block=10)
        url, self.chain.urls[1] = self.chain.urls[1], "http://127.0.0.1:9"
        v = self.validator()
        v.step()
        self.assertEqual(self.chain.weights, {0: 1.0})
        self.chain.urls[1] = url
        v.step()
        self.assertGreater(self.chain.weights.get(1, 0), 0)

    def test_splitting_across_hotkeys_earns_nothing_extra(self):
        self.miner(1, "alice", COPY, block=10)
        alone = self.pay()[1]
        for i in range(4):
            self.miner(2 + i, f"ring{i}", COPY, block=11 + i)
        w = self.pay()
        self.assertEqual(sum(x for uid, x in w.items() if uid), alone)

    def test_padding_a_known_finding_earns_nothing(self):
        self.miner(1, "alice", COPY, block=10)
        self.miner(2, "bob", [*COPY, {"name": "h", "kind": "colluder", "stake": 2000, "targets": ["c"]}], block=20)
        self.assertNotIn(2, self.pay())

    def test_relabelling_a_known_finding_earns_nothing(self):
        self.miner(1, "alice", COPY, block=10)
        self.miner(2, "bob", [{"name": "n", "kind": "noisy_copier", "noise": 0}], block=20)
        self.assertNotIn(2, self.pay())

    def test_padding_a_weakened_attack_earns_nothing(self):
        self.t = load_target(ROOT / "examples" / "hardened_subnet", "hardened")
        self.miner(1, "alice", [noisy(0.02)], block=10)
        self.miner(2, "bob", [noisy(0.9), {"name": "h", "kind": "colluder", "stake": 2000, "targets": ["m"]}], block=20)
        w = self.pay()
        self.assertGreater(w.get(1, 0), 0)
        self.assertNotIn(2, w)

    def test_validators_agree_whenever_they_looked(self):
        early, late = self.validator(), Validator(self.chain, {self.t.id: self.t}, Path(self.dir.name) / "late.json",
                                                  burn_uid=0, cap=5.0, allow_private=True)
        self.chain.block = 120
        self.miner(1, "mallory", COPY, block=100)
        early.step()                                  # only this validator sees mallory's first commitment
        self.chain.commits.clear()
        self.miner(2, "alice", COPY, block=150)
        self.miner(1, "mallory", COPY, block=200)     # the chain now shows only this one
        self.chain.block = 300
        self.assertEqual(late.step(), {})             # still catching up: sets nothing
        self.assertEqual(early.step(), late.step())
        self.assertGreater(self.chain.weights.get(1, 0), 0)     # both know who was first
        self.assertNotIn(2, self.chain.weights)

    def test_recommitting_does_not_jump_the_queue(self):
        v = self.validator()
        order = []
        v._judge = lambda uid, hotkey, block, digest: order.append(hotkey)
        self.miner(1, "alice", COPY, block=10, serve=False)
        crowd = [f"s{i}" for i in range(BUDGET)]
        for turn in range(4):
            self.chain.commits = [c for c in self.chain.commits if c[1] == "alice"]
            for i, name in enumerate(crowd):          # every one of them recommits before every round
                self.chain.commits.append((50 + i, name, 20 + turn, f"crucible:1:{turn:064x}"))
            v.step()
            self.chain.block += 360
        self.assertGreaterEqual(order.count("alice"), 3)

    def test_the_queue_order_survives_a_restart(self):
        self.miner(1, "alice", COPY, block=10, serve=False)
        self.validator().step()
        self.assertEqual(self.validator().last, {"alice": 100})

    def test_junk_alone_burns_everything(self):
        self.miner(1, "alice", JUNK, block=10)
        self.assertEqual(self.pay(), {0: 1.0})


if __name__ == "__main__":
    unittest.main()
